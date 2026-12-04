"""agent.py を偽 HTTP サーバ・偽 Termux コマンドで検証する。

リポジトリに入れる前の版 (独自の check() による 128 件) の確認内容は、次のクラスへ移した。
  頭脳の設定 → BrainConfigTests、Anthropic / OpenAI → BrainHTTPTests
  AmiVoice の multipart → AmiVoiceTests、録音 → RecordingTests
  耳の設定・stt_result → EarConfigTests / AndroidTests
  入力・EOF → InputTests、顔 POST・browser の待機 → FaceHTTPTests
  会話履歴・main のパイプ入力 → MainTests
旧チェックの名前はメソッドの説明や subTest に残している。
PortAndIntentTests は今回のポート設定・首の意図キューの検証。
"""

import contextlib
import copy
import email
import http.client
import io
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

AGENT_DIR = Path(__file__).resolve().parents[1] / "agent"
# パッケージ化せず、スマホへ渡す1ファイルをそのまま読み込む。
with patch.object(sys, "path", [str(AGENT_DIR), *sys.path]):
    import agent


class InputQueue(queue.Queue):
    """待機に入ったところで操作を届ける。開始前の先読み破棄とは分ける。"""

    def __init__(self, inputs):
        super().__init__()
        self.inputs = list(inputs)

    def get(self, block=True, timeout=None):
        if block and self.empty() and self.inputs:
            value = self.inputs.pop(0)
            if isinstance(value, BaseException):
                raise value
            self.put(value if isinstance(value, tuple) else ("key", value))
        return super().get(block, timeout)


class BrainHandler(BaseHTTPRequestHandler):
    """応答を順に返し、送られたヘッダと本文も記録する。"""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        self.server.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        try:
            status, data = self.server.replies.get_nowait()
        except queue.Empty:
            status, data = 500, {"error": "テスト用の応答が未設定です"}
        out = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_args):
        pass


class AgentCase(unittest.TestCase):
    """各テストの環境・キュー・差し替えを終了時に戻す。"""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"PATH": os.environ.get("PATH", os.defpath)}, clear=True))
        for name, value in (
            ("EVENTS", queue.Queue()), ("INTENTS", queue.Queue()),
            ("BROWSER_MODE", False), ("BROWSER_READY", threading.Event()),
            ("BROWSER_LOCK", threading.Lock()), ("HAS_TTS", False),
            ("ACTIVE_TURN", None), ("TURN_LOG", None),
        ):
            self.enterContext(patch.object(agent, name, value))
        # 実際の Termux コマンドや TTS の有無で結果を変えない。
        self.enterContext(patch.object(agent.shutil, "which", return_value=None))
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stdout))
        self.enterContext(contextlib.redirect_stderr(self.stderr))

    def start_server(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = False  # server_close() でリクエスト側のスレッドも回収する。
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()

        def stop():
            server.shutdown()
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), "HTTP サーバが終了しない")

        self.addCleanup(stop)
        return server

    def fake_command(self, name, source):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        command = root / name
        command.write_text(f"#!{sys.executable}\n" + source, encoding="utf-8")
        command.chmod(command.stat().st_mode | 0o111)
        self.enterContext(patch.dict(os.environ, {"PATH": f"{root}{os.pathsep}{os.environ['PATH']}"}))
        return root


class BrainFixture(AgentCase):
    def setUp(self):
        super().setUp()
        self.server = self.start_server(BrainHandler)
        self.server.seen = self.seen = []
        self.server.replies = self.replies = queue.Queue()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def reply(self, data, status=200):
        self.replies.put((status, data))

    def openai_reply(self, text, finish="stop"):
        self.reply({"choices": [{"message": {"content": text}, "finish_reason": finish}]})

    def brain(self, name="sakura", **env):
        return agent.brain_config({
            "AGENT_BRAIN": name, "SAKURA_AI_TOKEN": "uuid:secret", "ANTHROPIC_API_KEY": "KEY-A",
            "AGENT_BRAIN_URL": self.base + ("/v1/messages" if name == "claude" else "/v1/chat/completions"),
            **env,
        })


class BrainConfigTests(AgentCase):
    def test_presets(self):
        """既定は claude / 300、sakura の既定。BRAINS は書き換わっていない。"""
        presets = copy.deepcopy(agent.BRAINS)
        c = agent.brain_config({"ANTHROPIC_API_KEY": "k"})
        self.assertEqual((c["api"], c["model"], c["max_tokens"]), ("anthropic", "claude-haiku-4-5", 300))
        c = agent.brain_config({"AGENT_BRAIN": "sakura", "SAKURA_AI_TOKEN": "t"})
        self.assertEqual((c["model"], c["max_tokens"], c["extra"]),
                         ("gpt-oss-120b", 1000, {"reasoning_effort": "low"}))
        agent.brain_config({"AGENT_BRAIN": "sakura", "SAKURA_AI_TOKEN": "t", "AGENT_MODEL": "other"})
        self.assertEqual(agent.BRAINS, presets)

    def test_model_and_extra_overrides(self):
        base = {"AGENT_BRAIN": "sakura", "SAKURA_AI_TOKEN": "t"}
        with self.subTest("モデルを替えたら extra は送らない"):
            c = agent.brain_config({**base, "AGENT_MODEL": "preview/Qwen3-0.6B-cpu"})
            self.assertEqual((c["model"], c["extra"]), ("preview/Qwen3-0.6B-cpu", {}))
        with self.subTest("EXTRA と MAX_TOKENS の上書き"):
            c = agent.brain_config({**base, "AGENT_MODEL": "m", "AGENT_MAX_TOKENS": "50",
                                    "AGENT_BRAIN_EXTRA": '{"reasoning_effort": "none"}'})
            self.assertEqual((c["extra"], c["max_tokens"]), ({"reasoning_effort": "none"}, 50))
        with self.subTest("SETUP の例 (Qwen + none) は通る"):
            c = agent.brain_config({**base, "AGENT_MODEL": "preview/Qwen3.6-35B-A3B",
                                    "AGENT_BRAIN_EXTRA": '{"reasoning_effort": "none"}'})
            self.assertEqual(c["extra"], {"reasoning_effort": "none"})

    def test_missing_or_unknown_settings(self):
        cases = [
            ("キーなしは起動時に止まる", {}, "ANTHROPIC_API_KEY"),
            ("sakura のキーなし", {"AGENT_BRAIN": "sakura"}, "SAKURA_AI_TOKEN"),
            ("local はモデル必須", {"AGENT_BRAIN": "local"}, "AGENT_MODEL"),
            ("未知の brain", {"AGENT_BRAIN": "x"}, "未対応"),
        ]
        for label, env, message in cases:
            with self.subTest(label), self.assertRaisesRegex(SystemExit, message):
                agent.brain_config(env)

    def test_invalid_tokens_and_extra(self):
        cases = [
            ("MAX_TOKENS=0", {"AGENT_MAX_TOKENS": "0"}),
            ("MAX_TOKENS=-1", {"AGENT_MAX_TOKENS": "-1"}),
            ("MAX_TOKENS=abc", {"AGENT_MAX_TOKENS": "abc"}),
            ("EXTRA=[]", {"AGENT_BRAIN_EXTRA": "[]"}),
            ("EXTRA=null", {"AGENT_BRAIN_EXTRA": "null"}),
            ("EXTRA 不正な JSON", {"AGENT_BRAIN_EXTRA": "{oops"}),
        ]
        for key in ("model", "max_tokens", "messages", "system", "stream"):
            cases.append((f"EXTRA で {key} を上書き", {"AGENT_BRAIN_EXTRA": json.dumps({key: True})}))
        for label, env in cases:
            with self.subTest(label), self.assertRaisesRegex(SystemExit, "AGENT_"):
                agent.brain_config({"AGENT_BRAIN": "sakura", "SAKURA_AI_TOKEN": "t", **env})


class BrainHTTPTests(BrainFixture):
    history = [{"role": "user", "content": "こんにちは"}]

    def test_anthropic_reply_headers_and_body(self):
        """anthropic: 返事・ヘッダ・本文。"""
        self.reply({"content": [{"type": "text", "text": " やあ "}], "stop_reason": "end_turn"})
        self.assertEqual(agent.think(self.brain("claude"), self.history), "やあ")
        path, headers, body = self.seen[0]
        self.assertEqual(path, "/v1/messages")
        self.assertEqual(headers["x-api-key"], "KEY-A")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertEqual(json.loads(body), {"system": agent.SYSTEM, "messages": self.history,
                                         "max_tokens": 300, "model": "claude-haiku-4-5"})

    def test_openai_reply_bearer_and_body(self):
        """openai: 返事・Bearer・本文。"""
        self.reply({"choices": [{"message": {"content": "はい", "reasoning": "..."},
                                 "finish_reason": "stop"}]})
        self.assertEqual(agent.think(self.brain(), self.history), "はい")
        path, headers, body = self.seen[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["authorization"], "Bearer uuid:secret")
        self.assertEqual(json.loads(body), {
            "messages": [{"role": "system", "content": agent.SYSTEM}, *self.history],
            "reasoning_effort": "low", "max_tokens": 1000, "model": "gpt-oss-120b",
        })

    def test_null_body_raises(self):
        """openai: 本文 null は例外。"""
        self.reply({"choices": [{"message": {"content": None, "reasoning": "考え中"},
                                 "finish_reason": "length"}]})
        with self.assertRaisesRegex(RuntimeError, "空"):
            agent.think(self.brain(), self.history)

    def test_truncated_nonempty_body(self):
        """openai: 打ち切りでも本文があれば返す。"""
        self.openai_reply("途中まで", finish="length")
        self.assertEqual(agent.think(self.brain(), self.history), "途中まで")

    def test_http_errors(self):
        for status, label in ((429, "利用枠"), (401, "HTTP 401")):
            with self.subTest(status=status):
                self.reply({"error": "test error"}, status=status)
                with self.assertRaisesRegex(RuntimeError, label):
                    agent.think(self.brain(), self.history)

    def test_local_has_no_authorization_or_extra(self):
        self.openai_reply("ローカル")
        agent.think(self.brain("local", AGENT_MODEL="gemma"), self.history)
        _, headers, body = self.seen[0]
        self.assertNotIn("authorization", headers)
        self.assertNotIn("reasoning_effort", json.loads(body))


class AmiVoiceTests(BrainFixture):
    audio = b"OggS\x00\r\n--bin\xff\x00data\r\n"

    def config(self, **overrides):
        return {"url": self.base + "/v1/nolog/recognize", "key": "APPKEY", "engine": "-a-general",
                "words": "スマッホチャン すまっほちゃん", **overrides}

    def test_multipart(self):
        """amivoice: 結果・パートの順序 u,d,a・CRLF・音声バイト列・終端 boundary。"""
        self.reply({"text": " スマッホチャンおはよう ", "code": ""})
        self.assertEqual(agent.amivoice_recognize(self.config(), self.audio), "スマッホチャンおはよう")
        path, headers, body = self.seen[0]
        self.assertEqual(path, "/v1/nolog/recognize")
        message = email.message_from_bytes(b"Content-Type: " + headers["content-type"].encode()
                                           + b"\r\n\r\n" + body)
        parts = message.get_payload()
        self.assertEqual([p.get_param("name", header="content-disposition") for p in parts], ["u", "d", "a"])
        self.assertEqual(parts[0].get_payload(decode=True), b"APPKEY")
        self.assertEqual(parts[1].get_payload(decode=True).decode(),
                         "grammarFileNames=-a-general profileWords="
                         "%E3%82%B9%E3%83%9E%E3%83%83%E3%83%9B%E3%83%81%E3%83%A3%E3%83%B3"
                         "%20%E3%81%99%E3%81%BE%E3%81%A3%E3%81%BB%E3%81%A1%E3%82%83%E3%82%93")
        self.assertEqual(parts[2].get_payload(decode=True), self.audio)
        boundary = message.get_boundary().encode()
        self.assertTrue(body.startswith(b"--" + boundary + b'\r\nContent-Disposition: form-data; name="u"'
                                       + b"\r\n\r\nAPPKEY\r\n--" + boundary + b"\r\n"))
        self.assertTrue(body.endswith(self.audio + b"\r\n--" + boundary + b"--\r\n"))

    def test_rejected_and_error_codes(self):
        with self.subTest("amivoice: o は空文字"):
            self.reply({"text": "", "code": "o", "message": "confidence below threshold"})
            self.assertEqual(agent.amivoice_recognize(self.config(), self.audio), "")
        for code in ("-", "+"):
            with self.subTest(code=code):
                self.reply({"text": "", "code": code, "message": "test error"})
                with self.assertRaisesRegex(RuntimeError, "AmiVoice エラー " + (r"\+" if code == "+" else "-")):
                    agent.amivoice_recognize(self.config(), self.audio)

    def test_no_profile_words(self):
        """amivoice: 単語なしなら profileWords を付けない。"""
        self.reply({"text": "a", "code": ""})
        agent.amivoice_recognize(self.config(words=""), self.audio)
        self.assertNotIn(b"profileWords", self.seen[0][2])


class EarConfigTests(AgentCase):
    def test_default_and_explicit_browser_without_termux(self):
        for env in ({}, {"AGENT_EAR": "browser"}):
            with self.subTest(env=env):
                self.assertIs(agent.ear_config(env), agent.listen_browser)
        agent.shutil.which.assert_not_called()

    def test_keyboard(self):
        self.assertIs(agent.ear_config({"AGENT_EAR": "keyboard"}), agent.listen_keyboard)

    def test_android_warning(self):
        """ear: android 明示は注意を1行出す。"""
        with patch.object(agent.shutil, "which", return_value="/fake/stt"):
            self.assertIs(agent.ear_config({"AGENT_EAR": "android"}), agent.listen_android)
        self.assertIn("英語固定", self.stderr.getvalue())
        self.assertIn("日本語は聞き取れません", self.stderr.getvalue())
        self.assertEqual(len(self.stderr.getvalue().splitlines()), 1)

    def test_android_missing_command(self):
        with self.assertRaisesRegex(SystemExit, "AGENT_EAR=keyboard"):
            agent.ear_config({"AGENT_EAR": "android"})

    def test_amivoice_key_required(self):
        with self.assertRaisesRegex(SystemExit, "AMIVOICE_APPKEY"):
            agent.ear_config({"AGENT_EAR": "amivoice"})

    def test_amivoice_config(self):
        for overrides in ({}, {"AMIVOICE_ENGINE": "custom", "AMIVOICE_WORDS": ""}):
            with self.subTest(overrides=overrides), patch.object(agent, "listen_amivoice", return_value="声") as listen:
                ear = agent.ear_config({"AGENT_EAR": "amivoice", "AMIVOICE_APPKEY": "k", **overrides})
                self.assertEqual(ear(), "声")
                self.assertEqual(listen.call_args.args[0], {
                    "url": agent.AMIVOICE_URL, "key": "k",
                    "engine": overrides.get("AMIVOICE_ENGINE", "-a-general"),
                    "words": overrides.get("AMIVOICE_WORDS", "スマッホチャン すまっほちゃん"),
                })

    def test_unknown_ear(self):
        with self.assertRaisesRegex(SystemExit, "未対応"):
            agent.ear_config({"AGENT_EAR": "x"})


class InputTests(AgentCase):
    def test_keyboard_pipe_lines_then_eof(self):
        """keyboard: パイプの複数行を順番に返し、全行の後に EOF。"""
        with subprocess.Popen([sys.executable, "-c", "print('一行目'); print('二行目')"],
                              stdout=subprocess.PIPE, text=True, encoding="utf-8") as pipe:
            with patch.object(agent.sys, "stdin", pipe.stdout):
                reader = threading.Thread(target=agent.read_stdin, daemon=True)
                reader.start()
                reader.join(timeout=3)
                self.assertFalse(reader.is_alive())
            pipe.wait(timeout=3)
        self.assertEqual(agent.listen_keyboard(), "一行目")
        self.assertEqual(agent.listen_keyboard(), "二行目")
        with self.assertRaises(EOFError):
            agent.listen_keyboard()

    def test_keyboard_ignores_tap(self):
        agent.EVENTS.put(("tap", ""))
        agent.EVENTS.put(("key", " 文字\n"))
        self.assertEqual(agent.listen_keyboard(), "文字")

    def test_voice_preserves_pending_eof(self):
        """音声の開始待ち: 古い操作の後の EOF を捨てない。"""
        for ear in (agent.listen_android, lambda: agent.record_until_stop(Path("unused.ogg"))):
            with self.subTest(ear=ear), patch.object(agent.subprocess, "run") as run, \
                    patch.object(agent.subprocess, "Popen") as popen:
                agent.EVENTS.put(("tap", ""))
                agent.EVENTS.put(("eof", ""))
                with self.assertRaises(EOFError):
                    ear()
                run.assert_not_called()
                popen.assert_not_called()

    def test_start_discards_reply_time_tap_and_key(self):
        agent.EVENTS.put(("tap", ""))
        agent.EVENTS.put(("key", ""))
        self.assertFalse(agent.wait_go("", timeout=0.01, discard_pending=True))
        self.assertTrue(agent.EVENTS.empty())

    def test_stop_keeps_key_and_tap(self):
        for kind in ("key", "tap"):
            with self.subTest(kind=kind):
                agent.EVENTS.put((kind, ""))
                self.assertTrue(agent.wait_go("", timeout=0.01))


class RecordingTests(BrainFixture):
    def setUp(self):
        super().setUp()
        root = self.fake_command("termux-microphone-record", '''
import json
import os
import sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args[0] == "-q":
    print("Recording finished")
elif os.environ.get("FAKE_REC") == "fail":
    print("File already exists! Please specify a different filename")
else:
    path = Path(args[args.index("-f") + 1])
    if os.environ.get("FAKE_REC") != "nofile":
        path.write_bytes(b"OggSdata")
    print("Recording started:", path)
''')
        self.log = root / "calls.jsonl"
        self.enterContext(patch.dict(os.environ, {"FAKE_LOG": str(self.log), "FAKE_REC": ""}))
        # 通常のファイル確定待ちだけ短縮する。時限待ちそのものは Queue で検証する。
        self.enterContext(patch.object(agent, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: None)))
        self.cfg = {"url": self.base + "/v1/nolog/recognize", "key": "APPKEY", "engine": "-a-general", "words": ""}

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def listen(self, inputs, mode=""):
        with patch.dict(os.environ, {"FAKE_REC": mode}), patch.object(agent, "EVENTS", InputQueue(inputs)):
            return agent.listen_amivoice(self.cfg)

    def test_start_stop_upload_and_cleanup(self):
        """録音: 開始→停止→送信、送った音声は録音ファイル、一時ファイルは消える。"""
        self.reply({"text": "録音できた", "code": ""})
        self.assertEqual(self.listen(["", ""]), "録音できた")
        start, stop = self.calls()
        self.assertEqual(start[2:], ["-e", "opus", "-r", "16000", "-c", "1", "-l", "30"])
        self.assertEqual(stop, ["-q"])
        self.assertIn(b"OggSdata", self.seen[0][2])
        path = Path(start[1])
        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())

    def test_recording_marks_surround_command_requests(self):
        timing = agent.TurnTiming()
        seen = []
        real_run = subprocess.run

        def run(cmd, **kwargs):
            seen.append(dict(timing.marks))
            return real_run(cmd, **kwargs)

        self.reply({"text": "結果", "code": ""})
        with patch.object(agent, "ACTIVE_TURN", timing), \
                patch.object(agent.time, "time", time.time, create=True), \
                patch.object(agent.subprocess, "run", run):
            self.assertEqual(self.listen(["", ""]), "結果")
        self.assertIn("record_start_requested", seen[0])
        self.assertNotIn("record_stop_requested", seen[0])
        self.assertIn("record_stop_requested", seen[1])
        self.assertNotIn("speech_end", timing.marks)

    def test_start_failure_stops_without_upload(self):
        with self.assertRaisesRegex(RuntimeError, "録音を開始できません"):
            self.listen([""], mode="fail")
        self.assertEqual(self.calls()[-1], ["-q"])
        self.assertEqual(self.seen, [])

    def test_interrupt_after_start_command_stops(self):
        """録音: 開始コマンドの途中の Ctrl+C でも停止を呼ぶ。"""
        real_run = subprocess.run

        def interrupted(cmd, **kwargs):
            result = real_run(cmd, **kwargs)
            if "-f" in cmd:
                raise KeyboardInterrupt
            return result

        with patch.object(agent.subprocess, "run", interrupted), self.assertRaises(KeyboardInterrupt):
            self.listen([""])
        self.assertEqual(self.calls()[-1], ["-q"])
        self.assertEqual(self.seen, [])
        self.assertFalse(Path(self.calls()[0][1]).parent.exists())

    def test_start_and_stop_command_timeout_limits(self):
        self.reply({"text": "x", "code": ""})
        with patch.object(agent.subprocess, "run", wraps=subprocess.run) as run:
            self.listen(["", ""])
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [10, 10])

    def test_interrupt_or_eof_while_recording_stops(self):
        for failure in (KeyboardInterrupt(), EOFError()):
            with self.subTest(failure=type(failure).__name__), self.assertRaises(type(failure)) as caught:
                self.listen(["", failure])
            self.assertIs(caught.exception, failure)
            self.assertEqual(self.calls()[-1], ["-q"])
            self.assertEqual(self.seen, [])

    def test_missing_file_times_out_without_upload(self):
        """録音: ファイルが出来なければ送らない。待ちは5秒ほどで打ち切る。"""
        clock = SimpleNamespace(now=100.0)
        clock.monotonic = lambda: clock.now

        def sleep(seconds):
            clock.now += seconds

        clock.sleep = sleep
        with patch.object(agent, "time", clock), self.assertRaisesRegex(RuntimeError, "確定しません"):
            self.listen(["", ""], mode="nofile")
        self.assertGreaterEqual(clock.now - 100, 5)
        self.assertLess(clock.now - 100, 5.5)
        self.assertEqual(self.calls()[-1], ["-q"])
        self.assertEqual(self.seen, [])

    def test_stop_during_start_command_is_kept(self):
        """録音: key / tap で開始・開始処理中の停止操作を保持。"""
        real_run = subprocess.run
        for kind in ("key", "tap"):
            def recording_run(cmd, **kwargs):
                result = real_run(cmd, **kwargs)
                if "-f" in cmd:
                    agent.EVENTS.put((kind, ""))
                return result

            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(agent, "EVENTS", InputQueue([(kind, "")])), \
                    patch.object(agent.subprocess, "run", recording_run), patch.object(agent, "face") as face:
                agent.record_until_stop(Path(tmp) / "record.ogg")
                self.assertTrue(agent.EVENTS.empty())
                self.assertEqual([call.args[0] for call in face.call_args_list], ["listen", "normal"])
                self.assertEqual(self.calls()[-1], ["-q"])

    def test_limit_counts_from_start_request(self):
        """録音: 開始要求から上限を数え、時間切れでも停止。"""
        waits = []

        def wait(_prompt, timeout=None, **_kwargs):
            waits.append(timeout)
            return timeout is None

        clock = SimpleNamespace(monotonic=Mock(side_effect=[100, 104, 104, 104, 104, 104, 104]), sleep=Mock())
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent, "wait_go", wait), \
                patch.object(agent, "time", clock), patch.object(agent, "face") as face:
            agent.record_until_stop(Path(tmp) / "record.ogg")
        self.assertEqual(waits, [None, 26])
        self.assertEqual(self.calls()[-1], ["-q"])
        self.assertEqual([call.args[0] for call in face.call_args_list], ["listen", "normal"])

    def test_auto_timeout_continues_to_recognition(self):
        """録音: 停止操作がなくても自動で認識へ進む。"""
        self.reply({"text": "時間切れ", "code": ""})
        with patch.object(agent, "REC_LIMIT_S", 0.01):
            self.assertEqual(self.listen([""]), "時間切れ")
        self.assertEqual(self.calls()[-1], ["-q"])

    def test_start_timeout_exception_and_interrupt_always_stop(self):
        real_run = subprocess.run
        for failure in (subprocess.TimeoutExpired("record", 10), RuntimeError("録音エラー"), KeyboardInterrupt()):
            def fail_start(cmd, **kwargs):
                if "-f" in cmd:
                    raise failure
                return real_run(cmd, **kwargs)

            with self.subTest(failure=type(failure).__name__), \
                    patch.object(agent.subprocess, "run", fail_start), patch.object(agent, "face") as face:
                with self.assertRaises(type(failure)) as caught:
                    self.listen([""])
                self.assertIs(caught.exception, failure)
                self.assertEqual(self.calls()[-1], ["-q"])
                self.assertEqual([call.args[0] for call in face.call_args_list], ["normal"])
                self.assertEqual(self.seen, [])

    def test_stop_failure_restores_normal_face(self):
        """録音: 停止失敗でも通常顔。"""
        real_run = subprocess.run

        def fail_stop(cmd, **kwargs):
            if "-q" in cmd:
                raise RuntimeError("停止失敗")
            return real_run(cmd, **kwargs)

        with patch.object(agent.subprocess, "run", fail_stop), patch.object(agent, "face") as face:
            with self.assertRaisesRegex(RuntimeError, "停止失敗"):
                self.listen(["", ""])
        self.assertEqual([call.args[0] for call in face.call_args_list], ["listen", "normal"])


class AndroidTests(AgentCase):
    def test_stt_result(self):
        for label, out, expected in (("複数行は最終行", "途中\n  確定結果  \n", "確定結果"),
                                     ("空", "\n ", ""), ("数字だけ", "123", "123")):
            with self.subTest(label):
                self.assertEqual(agent.stt_result(out), expected)
        with self.subTest("エラーJSONはRuntimeError"), self.assertRaisesRegex(RuntimeError, "permission denied"):
            agent.stt_result('{"error": "permission denied"}')

    def test_process_success_error_and_interrupt_restore_face(self):
        for failure in (None, RuntimeError("認識失敗"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__), patch.object(agent, "EVENTS", InputQueue([""])), \
                    patch.object(agent.subprocess, "Popen") as popen, patch.object(agent, "face") as face:
                proc = popen.return_value.__enter__.return_value
                proc.communicate.side_effect = failure
                proc.communicate.return_value = (" 認識結果 ", "")
                if failure is None:
                    self.assertEqual(agent.listen_android(), "認識結果")
                else:
                    with self.assertRaises(type(failure)) as caught:
                        agent.listen_android()
                    self.assertIs(caught.exception, failure)
                    proc.kill.assert_called_once_with()
                    proc.wait.assert_called_once_with()
                self.assertEqual([call.args[0] for call in face.call_args_list], ["listen", "normal"])

    def test_real_process_started_by_key_or_tap(self):
        self.fake_command("termux-speech-to-text", "print(' 認識できた ')\n")
        for kind in ("key", "tap"):
            with self.subTest(kind=kind), patch.object(agent, "EVENTS", InputQueue([(kind, "")])), \
                    patch.object(agent, "face") as face:
                self.assertEqual(agent.listen_android(), "認識できた")
                self.assertEqual([call.args[0] for call in face.call_args_list], ["listen", "normal"])


class FaceFixture(AgentCase):
    @staticmethod
    def heard(text="", **fields):
        return json.dumps({"text": text, **fields}, ensure_ascii=False).encode("utf-8")

    @staticmethod
    def heard_event(text):
        return ("heard", {"text": text, "t": {}, "error": None})

    def setUp(self):
        super().setUp()
        self.server = self.start_server(agent._Handler)
        self.port = self.server.server_port

    def post(self, path, body=b"", headers=None, *, length=True, half_close=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.putrequest("POST", path, skip_host=True)
            values = {"Host": f"127.0.0.1:{self.port}"}
            if length:
                values["Content-Length"] = str(len(body))
            values.update(headers or {})
            for name, value in values.items():
                if value is not None:
                    connection.putheader(name, value)
            connection.endheaders(body)
            if half_close:
                connection.sock.shutdown(socket.SHUT_WR)
            response = connection.getresponse()
            return response.status, response.getheader("content-type"), response.read()
        finally:
            connection.close()


class FaceHTTPTests(FaceFixture):
    def test_heard_json_shape_preserves_waiting_slot(self):
        agent.BROWSER_MODE = True
        for body in (b"", b"{", b"null", b"[]", b'"text"', b"42", b"{}",
                     b'{"text": null}', b'{"text": 1}', b'{"text": true}', b'{"text": []}'):
            with self.subTest(body=body):
                agent.BROWSER_READY.set()
                self.assertEqual(self.post("/heard", body)[0], 400)
                self.assertTrue(agent.BROWSER_READY.is_set())
                self.assertTrue(agent.EVENTS.empty())
        self.assertEqual(self.post("/heard", self.heard("次の結果"))[0], 204)

    def test_heard_optional_marks_and_error_are_filtered(self):
        agent.BROWSER_MODE = True
        cases = [
            ({"tap": 123, "rec_start": 456.5, "unknown": 789}, "network",
             {"tap": 123, "rec_start": 456.5}, "network"),
            ({"tap": True, "rec_start": "1", "speech_end": float("nan"),
              "result": float("inf"), "rec_end": -float("inf")}, "unknown", {}, None),
            ({"tap": None, "rec_start": [], "speech_end": {}, "result": False}, [], {}, None),
            ([], 1, {}, None), ("wrong", None, {}, None), (None, {}, {}, None),
            ({"speech_end": -10, "result": 0, "rec_end": 42}, "no-speech",
             {"speech_end": -10, "result": 0, "rec_end": 42}, "no-speech"),
            ({"tap": 10 ** 1000}, "aborted", {}, "aborted"),
        ]
        for stamps, error, expected_stamps, expected_error in cases:
            with self.subTest(stamps=stamps, error=error):
                agent.BROWSER_READY.set()
                self.assertEqual(self.post("/heard", self.heard("結果", t=stamps, error=error))[0], 204)
                self.assertFalse(agent.BROWSER_READY.is_set())
                self.assertEqual(agent.EVENTS.get_nowait(),
                                 ("heard", {"text": "結果", "t": expected_stamps, "error": expected_error}))

    def test_listen_host_and_origin(self):
        port = self.port
        cases = [
            (f"127.0.0.1:{port}", None, 204),
            (f"127.0.0.1:{port}", f"http://127.0.0.1:{port}", 204),
            (f"localhost:{port}", f"http://localhost:{port}", 204),
            ("evil.example", None, 403), ("127.0.0.1:1", None, 403),
            (f"127.0.0.1:{port}", "https://evil.example", 403),
            (f"127.0.0.1:{port}", "null", 403),
            (f"localhost:{port}", f"http://127.0.0.1:{port}", 403),
            (None, None, 403),
        ]
        for host, origin, expected in cases:
            with self.subTest(Host=host, Origin=origin):
                status, _, _ = self.post("/listen", headers={"Host": host, "Origin": origin})
                self.assertEqual(status, expected)
                if expected == 204:
                    self.assertEqual(agent.EVENTS.get_nowait(), ("tap", ""))
                self.assertTrue(agent.EVENTS.empty())

    def test_browser_listen_ready_and_not_ready(self):
        agent.BROWSER_MODE = True
        self.assertEqual(self.post("/listen")[0], 409, "挨拶・返事中は409")
        self.assertTrue(agent.EVENTS.empty())
        agent.BROWSER_READY.set()
        for attempt in range(2):
            with self.subTest("2度の開始確認でも準備は維持", attempt=attempt):
                status, content_type, data = self.post("/listen")
                self.assertEqual((status, content_type), (200, "application/json"))
                self.assertEqual(json.loads(data), {"recognize": True})
                self.assertTrue(agent.BROWSER_READY.is_set())
                self.assertTrue(agent.EVENTS.empty())

    def test_heard_not_ready_and_other_ear(self):
        agent.BROWSER_MODE = True
        self.assertEqual(self.post("/heard", self.heard("発話"))[0], 409)
        agent.BROWSER_MODE = False
        agent.BROWSER_READY.set()
        self.assertEqual(self.post("/heard", self.heard())[0], 409, "他の耳では /heard を拒否")
        self.assertTrue(agent.EVENTS.empty())
        self.assertEqual(self.post("/listen")[0], 204)
        self.assertEqual(agent.EVENTS.get_nowait(), ("tap", ""))

    def test_heard_body_host_and_origin_validation(self):
        agent.BROWSER_MODE = True
        cases = [
            ("上限超過", b"a" * 2001, {}, True, False, 413),
            ("不正UTF-8", b"\xff", {}, True, False, 400),
            ("長さなし", b"", {}, False, False, 400),
            ("長さが負", b"", {"Content-Length": "-1"}, True, False, 400),
            ("長さが文字", b"", {"Content-Length": "abc"}, True, False, 400),
            ("長さに符号", b"", {"Content-Length": "+0"}, True, False, 400),
            ("本文が途中で終了", b"a", {"Content-Length": "2"}, True, True, 400),
            ("chunked未対応", b"", {"Transfer-Encoding": "chunked"}, True, False, 400),
            ("Host違反", b"", {"Host": "evil.example"}, True, False, 403),
            ("Origin違反", b"", {"Origin": "https://evil.example"}, True, False, 403),
            ("null Origin", b"", {"Origin": "null"}, True, False, 403),
        ]
        for label, body, headers, length, half_close, expected in cases:
            with self.subTest(label):
                agent.BROWSER_READY.set()
                self.assertEqual(self.post("/heard", body, headers, length=length, half_close=half_close)[0], expected)
                self.assertTrue(agent.BROWSER_READY.is_set(), "不正な本文では受付を終了しない")
                self.assertTrue(agent.EVENTS.empty())

    def test_heard_utf8_once_size_limit_and_empty_body(self):
        agent.BROWSER_MODE = True
        for label, text in (("UTF-8を受理して受付終了", " あいうえお\n "),
                            ("2000バイトは受理", "a" * (2000 - len(self.heard()))), ("空本文も1件として受理", "")):
            with self.subTest(label):
                agent.BROWSER_READY.set()
                self.assertEqual(self.post("/heard", self.heard(text))[0], 204)
                self.assertFalse(agent.BROWSER_READY.is_set())
                self.assertEqual(agent.EVENTS.get_nowait(), self.heard_event(text))
                self.assertEqual(self.post("/heard", self.heard("second"))[0], 409, "2件目は409")
                self.assertTrue(agent.EVENTS.empty())

    def test_concurrent_heard_accepts_exactly_one(self):
        """browser /heard: 同時2件のうち1件だけ受理。実際のHTTPとスレッドで確認。"""
        agent.BROWSER_MODE = True
        agent.BROWSER_READY.set()
        barrier = threading.Barrier(3)
        results = queue.Queue()

        def send(text):
            try:
                barrier.wait(timeout=3)
                results.put(self.post("/heard", self.heard(text))[0])
            except BaseException as exc:
                results.put(exc)

        workers = [threading.Thread(target=send, args=(text,), daemon=True) for text in ("同時A", "同時B")]
        for worker in workers:
            worker.start()
        try:
            barrier.wait(timeout=3)
        finally:
            for worker in workers:
                worker.join(timeout=4)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        pair = [results.get(timeout=1), results.get(timeout=1)]
        self.assertEqual(pair.count(204), 1, pair)
        self.assertEqual(pair.count(409), 1, pair)
        self.assertFalse(agent.BROWSER_READY.is_set())
        self.assertEqual(agent.EVENTS.qsize(), 1)
        self.assertIn(agent.EVENTS.get_nowait(), (self.heard_event("同時A"), self.heard_event("同時B")))

    def start_browser(self, events=()):
        for event in events:
            agent.EVENTS.put(event)
        results = queue.Queue()

        def listen():
            try:
                results.put(agent.listen_browser())
            except BaseException as exc:
                results.put(exc)

        worker = threading.Thread(target=listen, daemon=True)
        worker.start()

        def stop():
            if worker.is_alive():
                agent.EVENTS.put(("eof", ""))
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), "browser の待機スレッドが終了しない")

        self.addCleanup(stop)
        self.assertTrue(agent.BROWSER_READY.wait(timeout=2), "browser が準備状態にならない")
        return worker, results

    def test_browser_discards_stale_and_returns_http_result_without_face(self):
        agent.BROWSER_MODE = True
        with patch.object(agent, "face") as face:
            worker, results = self.start_browser([("key", "old"), ("tap", ""), ("heard", "古い結果")])
            self.assertTrue(agent.EVENTS.empty(), "待機前のkey/tap/heardを破棄")
            self.assertTrue(results.empty())
            agent.EVENTS.put(("key", "無視"))
            agent.EVENTS.put(("tap", ""))
            self.assertEqual(self.post("/heard", self.heard("  新しい結果\n"))[0], 204)
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results.get_nowait(), "新しい結果")
            self.assertFalse(agent.BROWSER_READY.is_set())
            face.assert_not_called()

    def test_browser_empty_result(self):
        agent.BROWSER_MODE = True
        worker, results = self.start_browser()
        self.assertEqual(self.post("/heard", self.heard())[0], 204)
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results.get_nowait(), "")
        self.assertFalse(agent.BROWSER_READY.is_set())

    def test_browser_passes_marks_and_error_to_current_turn(self):
        agent.BROWSER_MODE = True
        timing = agent.TurnTiming()
        with patch.object(agent, "ACTIVE_TURN", timing):
            worker, results = self.start_browser()
            stamps = {"tap": 1000, "speech_end": 2000, "result": 2300, "rec_end": 2400}
            self.assertEqual(self.post("/heard", self.heard(t=stamps, error="no-speech"))[0], 204)
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results.get_nowait(), "")
        self.assertEqual(timing.marks, stamps)
        self.assertEqual(timing.ear_error, "no-speech")

    def test_browser_eof_while_waiting(self):
        worker, results = self.start_browser()
        agent.EVENTS.put(("eof", ""))
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        failure = results.get_nowait()
        self.assertIsInstance(failure, EOFError)
        self.assertFalse(agent.BROWSER_READY.is_set())

    def test_browser_pending_eof_is_not_discarded(self):
        agent.EVENTS.put(("heard", "古い結果"))
        agent.EVENTS.put(("eof", ""))
        with self.assertRaises(EOFError):
            agent.listen_browser()
        self.assertFalse(agent.BROWSER_READY.is_set())

    def test_browser_exception_and_interrupt_clear_ready(self):
        for failure in (KeyboardInterrupt(), RuntimeError("入力エラー")):
            with self.subTest(failure=type(failure).__name__), patch.object(agent, "EVENTS", InputQueue([failure])):
                with self.assertRaises(type(failure)) as caught:
                    agent.listen_browser()
                self.assertIs(caught.exception, failure)
                self.assertFalse(agent.BROWSER_READY.is_set())


class MainTests(BrainFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"AGENT_EAR": "keyboard", "AGENT_BRAIN": "local",
                                                "AGENT_MODEL": "x", "AGENT_BRAIN_URL": self.base + "/v1/chat/completions"}))

    def test_history_limit_and_api_error_rollback(self):
        """ループ: 履歴は交互、直近6往復、失敗した発話は残らず謝って続ける。"""
        for index in range(1, 10):
            if index == 8:
                self.reply({"error": "rate"}, status=429)
            else:
                self.openai_reply(f"返事{index}")
        lines = [f"発話{i}" for i in range(1, 10)] + ["おわり"]
        # main() が作る stdin スレッドも、状態を戻す前に必ず回収する。
        real_thread = threading.Thread
        readers = []

        def thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            readers.append(worker)
            return worker

        with patch.object(agent, "start_face_server"), patch.object(agent, "speak") as speak, \
                patch.object(agent.sys, "stdin", io.StringIO("\n".join(lines) + "\n")), \
                patch.object(agent.threading, "Thread", thread):
            try:
                agent.main()
            finally:
                for reader in readers:
                    reader.join(timeout=3)
                    self.assertFalse(reader.is_alive())
        sent = [json.loads(body)["messages"][1:] for _, _, body in self.seen]
        self.assertEqual(len(sent), 9, "9回送った")
        for messages in sent:
            self.assertEqual(messages[0]["role"], "user")
            self.assertEqual(messages[-1]["role"], "user")
            self.assertTrue(all(a["role"] != b["role"] for a, b in zip(messages, messages[1:])))
        self.assertEqual(len(sent[6]), 13, "7回目は直近6往復+今回")
        self.assertEqual(sent[6][0]["content"], "発話1")
        self.assertEqual([m["content"] for m in sent[8]][-3:], ["発話7", "返事7", "発話9"])
        said = [call.args[0] for call in speak.call_args_list]
        self.assertIn("ごめんなさい、今ちょっと頭がつながりません。", said)
        self.assertEqual(said[-1], "おつかれさまでした。")

    def run_main(self, text, *, browser=False):
        env = dict(os.environ)
        if browser:
            env.pop("AGENT_EAR", None)
        # 端末のTTSを使わず、顔サーバだけはOSの空きポートで起動する。
        code = ("import agent; agent.HAS_TTS = False; start = agent.start_face_server; "
                "agent.start_face_server = lambda port: start(0); agent.main()")
        return subprocess.run([sys.executable, "-c", code], cwd=AGENT_DIR, input=text,
                              text=True, encoding="utf-8", capture_output=True, timeout=10, env=env)

    def test_main_multiline_pipe_and_eof(self):
        for text in ("返事A", "返事B"):
            self.openai_reply(text)
        result = self.run_main("パイプA\nパイプB\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([json.loads(body)["messages"][-1]["content"] for _, _, body in self.seen],
                         ["パイプA", "パイプB"])
        self.assertIn("おつかれさまでした。", result.stdout)

    def test_main_empty_stdin_keyboard_greeting_and_eof(self):
        result = self.run_main("")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("文字を入力して、エンターを押してください。", result.stdout)
        self.assertIn("おつかれさまでした。", result.stdout)
        self.assertEqual(self.seen, [])

    def test_main_default_browser_greeting_and_eof(self):
        result = self.run_main("", browser=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("顔をタップしてから話しかけてください。", result.stdout)
        self.assertIn("おつかれさまでした。", result.stdout)
        self.assertEqual(self.seen, [])


class TimingTests(AgentCase):
    def test_missing_marks_are_omitted_and_negative_values_preserved(self):
        timing = agent.TurnTiming()
        self.assertEqual(timing.milliseconds("ok", "termux"), {})
        timing.marks.update(heard=1000, speak_start=900, speak_end=1200)
        self.assertEqual(timing.milliseconds("ok", "termux"),
                         {"heard_to_tts_request": -100, "tts_call": 300})
        timing.marks.update(speech_end=1100, record_stop_requested=1200)
        ms = timing.milliseconds("ok", "termux")
        self.assertEqual(ms["speech_end_to_heard"], -100)
        self.assertEqual(ms["speech_end_to_tts_request"], -200)
        self.assertEqual(ms["record_stop_to_heard"], -200)
        self.assertNotIn("think", ms)
        self.assertEqual(timing.milliseconds("ok", "none"),
                         {"speech_end_to_heard": -100, "record_stop_to_heard": -200})

    def test_python_durations_use_monotonic_clock_and_allow_overlap(self):
        timing = agent.TurnTiming()
        # 壁時計は巻き戻る。読み上げ要求は頭脳の応答完了より先でもよい。
        with patch.object(agent.time, "time", side_effect=[100, 99, 98, 97, 96]), \
                patch.object(agent.time, "monotonic", side_effect=[10, 11, 12, 13, 14]):
            for name in ("heard", "think_start", "speak_start", "think_end", "speak_end"):
                timing.mark(name)
        timing.marks["speech_end"] = 100100
        ms = timing.milliseconds("ok", "termux")
        self.assertEqual(ms, {"speech_end_to_heard": -100, "think": 2000,
                              "heard_to_tts_request": 2000, "speech_end_to_tts_request": -2100,
                              "tts_call": 2000})
        for outcome in ("think_error", "speak_error", "empty_input", "listen_error", "quit"):
            with self.subTest(outcome=outcome):
                failed = timing.milliseconds(outcome, "termux")
                self.assertNotIn("think", failed)
                self.assertNotIn("heard_to_tts_request", failed)
                self.assertNotIn("speech_end_to_tts_request", failed)

    def test_speak_returns_command_result_and_restores_face(self):
        agent.HAS_TTS = True
        for status in (0, 1):
            with self.subTest(status=status), patch.object(agent.subprocess, "run",
                    return_value=SimpleNamespace(returncode=status)), patch.object(agent, "face") as face:
                self.assertEqual(agent.speak("返事"), status == 0)
                self.assertEqual([call.args[0] for call in face.call_args_list], ["talk", "normal"])
        with patch.object(agent.subprocess, "run", side_effect=OSError("失敗")), \
                patch.object(agent, "face") as face:
            with self.assertRaises(OSError):
                agent.speak("返事")
            self.assertEqual(face.call_args_list[-1].args, ("normal",))
        agent.HAS_TTS = False
        with patch.object(agent.subprocess, "run") as run:
            self.assertTrue(agent.speak("表示だけ"))
            run.assert_not_called()


class TurnLogTests(AgentCase):
    def test_current_run_and_completed_lines_only(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "turns.jsonl"
        old = b'{"previous": true}\n'
        path.write_bytes(old)
        log = agent.TurnLog({"AGENT_LOG": str(path)})
        self.addCleanup(log.close)
        self.assertEqual(log.read(), b"")
        log.write({"turn": 1})
        first = log.read()
        self.assertEqual(json.loads(first), {"turn": 1})
        log.write({"turn": 2})  # read 後も追記位置を壊さない
        complete = log.read()
        self.assertEqual([json.loads(line)["turn"] for line in complete.splitlines()], [1, 2])
        log.file.write(b'{"incomplete":')
        self.assertEqual(log.read(), complete)
        self.assertTrue(path.read_bytes().startswith(old))

    def test_write_failure_reports_once_and_keeps_completed_boundary(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = agent.TurnLog({"AGENT_LOG": str(root / "turns.jsonl")})
        self.addCleanup(log.close)
        log.write({"turn": 1})
        complete = log.read()
        real_file = log.file

        def partial(data):
            real_file.write(data[:3])
            raise OSError("発話や返事を含む秘密のエラー")

        failing = Mock(wraps=real_file)
        failing.write.side_effect = partial
        with patch.object(log, "file", failing):
            log.write({"turn": 2})
            log.write({"turn": 3})
            self.assertEqual(log.read(), complete)
        self.assertEqual(self.stderr.getvalue().count("AGENT_LOG"), 1)
        self.assertNotIn("秘密", self.stderr.getvalue())
        failing.write.assert_called_once()

    def test_distinct_run_ids_and_default_case(self):
        first, second = agent.TurnLog({}), agent.TurnLog({})
        self.assertNotEqual(first.run_id, second.run_id)
        self.assertEqual(first.case, "")
        first.write({"turn": 1})
        first.close()

    def test_short_write_is_not_published(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = agent.TurnLog({"AGENT_LOG": str(root / "turns.jsonl")})
        self.addCleanup(log.close)
        real_file = log.file
        failing = Mock(wraps=real_file)
        failing.write.side_effect = lambda data: real_file.write(data[:3])
        with patch.object(log, "file", failing):
            log.write({"turn": 1})
            self.assertEqual(log.read(), b"")
        self.assertTrue(log.failed)
        self.assertEqual(self.stderr.getvalue().count("AGENT_LOG"), 1)


class LogHTTPTests(FaceFixture):
    def get_log(self, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("GET", "/log", headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_log_range_headers_and_origin_validation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "turns.jsonl"
        path.write_bytes(b'{"previous": true}\n')
        log = agent.TurnLog({"AGENT_LOG": str(path)})
        self.addCleanup(log.close)
        agent.TURN_LOG = log
        log.write({"turn": 1})
        log.file.write(b'{"incomplete":')
        status, headers, body = self.get_log()
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/x-ndjson")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(int(headers["content-length"]), len(body))
        self.assertEqual([json.loads(line) for line in body.splitlines()], [{"turn": 1}])
        for headers in ({"Host": "evil.example"}, {"Origin": "https://evil.example"},
                        {"Origin": "null"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.get_log(headers)[0], 403)
        self.assertEqual(self.get_log({"Origin": f"http://127.0.0.1:{self.port}"})[0], 200)

    def test_log_without_configuration_is_404(self):
        self.assertEqual(self.get_log()[0], 404)
        agent.TURN_LOG = agent.TurnLog({})
        self.assertEqual(self.get_log()[0], 404)


class MainLoggingTests(AgentCase):
    def setUp(self):
        super().setUp()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "turns.jsonl"
        self.enterContext(patch.dict(os.environ, {"AGENT_LOG": str(self.path), "AGENT_CASE": "baseline",
                                                "AGENT_EAR": "keyboard", "AGENT_BRAIN": "local"}))

    def run_turns(self, inputs, replies=(), speak_result=True, speaker=False):
        self.enterContext(patch.object(agent, "HAS_TTS", speaker))
        listen = Mock(side_effect=[*inputs, EOFError()])
        with patch.object(agent, "brain_config", return_value={"model": "test-model"}), \
                patch.object(agent, "ear_config", return_value=listen), \
                patch.object(agent, "start_face_server"), patch.object(agent, "read_stdin"), \
                patch.object(agent, "speak", return_value=speak_result), \
                patch.object(agent, "think", side_effect=replies) as think:
            agent.main()
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        return rows, think

    def test_outcomes_text_privacy_and_no_greeting_or_eof_rows(self):
        secret_in, secret_out = "秘密の発話", "秘密の返事"
        rows, think = self.run_turns(["", secret_in, "頭脳失敗の発話", RuntimeError(secret_in + secret_out), "おわり"],
                                    [secret_out, RuntimeError(secret_in + secret_out)])
        self.assertEqual([row["outcome"] for row in rows],
                         ["empty_input", "ok", "think_error", "listen_error", "quit"])
        self.assertEqual([row["turn"] for row in rows], [1, 2, 3, 4, 5])
        self.assertEqual(think.call_count, 2)
        self.assertNotIn(secret_in, self.path.read_text())
        self.assertNotIn(secret_out, self.path.read_text())
        self.assertEqual(len({row["run_id"] for row in rows}), 1)
        for row in rows:
            self.assertEqual((row["case"], row["ear"], row["brain"], row["model"], row["speaker"]),
                             ("baseline", "keyboard", "local", "test-model", "none"))
            self.assertIsNone(row["ear_error"])
            self.assertNotIn("text_in", row)
            self.assertNotIn("text_out", row)
            self.assertNotIn("tts_call", row["ms"])
            self.assertFalse(any("tts_request" in name for name in row["ms"]))
        self.assertEqual((rows[1]["chars_in"], rows[1]["chars_out"]), (len(secret_in), len(secret_out)))
        self.assertIn("think", rows[1]["ms"])
        self.assertNotIn("think", rows[2]["ms"])
        self.assertNotIn("heard", rows[3]["marks"])
        self.assertEqual(len(self.stderr.getvalue().splitlines()), 7)  # 要約5件と既存のエラー表示2件
        self.assertNotIn("声が出るまで", self.stderr.getvalue())
        self.assertIsNone(agent.ACTIVE_TURN)
        self.assertIsNone(agent.TURN_LOG)

    def test_eof_without_input_writes_no_rows(self):
        rows, _ = self.run_turns([])
        self.assertEqual(rows, [])
        self.assertEqual(self.stderr.getvalue(), "")

    def test_text_logging_is_opt_in(self):
        with patch.dict(os.environ, {"AGENT_LOG_TEXT": "1"}):
            rows, _ = self.run_turns(["質問"], ["返事"])
        self.assertEqual((rows[0]["text_in"], rows[0]["text_out"]), ("質問", "返事"))

    def test_write_failure_does_not_stop_conversation(self):
        real_log = agent.TurnLog({"AGENT_LOG": str(self.path)})
        self.addCleanup(real_log.close)
        failing = Mock(wraps=real_log.file)
        failing.write.side_effect = OSError("秘密の失敗内容")
        with patch.object(real_log, "file", failing), patch.object(agent, "TurnLog", return_value=real_log):
            rows, think = self.run_turns(["質問1", "質問2"], ["返事1", "返事2"])
        self.assertEqual(rows, [])
        self.assertEqual(think.call_count, 2)
        failing.write.assert_called_once()
        self.assertEqual(self.stderr.getvalue().count("AGENT_LOG"), 1)
        self.assertNotIn("秘密", self.stderr.getvalue())

    def test_tts_success_failure_and_exception(self):
        for result, expected in ((True, "ok"), (False, "speak_error")):
            with self.subTest(result=result):
                self.path.write_bytes(b"")
                rows, _ = self.run_turns(["質問"], ["返事"], speak_result=result, speaker=True)
                self.assertEqual(rows[0]["outcome"], expected)
                self.assertEqual(rows[0]["speaker"], "termux")
                self.assertIn("tts_call", rows[0]["ms"])
                self.assertEqual("heard_to_tts_request" in rows[0]["ms"], result)
                self.assertEqual("think" in rows[0]["ms"], result)
                self.assertNotIn("speech_end_to_tts_request", rows[0]["ms"])
        self.path.write_bytes(b"")
        with patch.object(agent, "brain_config", return_value={"model": "m"}), \
                patch.object(agent, "ear_config", return_value=Mock(side_effect=["質問", EOFError()])), \
                patch.object(agent, "start_face_server"), patch.object(agent, "read_stdin"), \
                patch.object(agent, "speak", side_effect=[True, OSError("秘密の返事"), True]), \
                patch.object(agent, "think", return_value="返事"):
            agent.main()
        row = json.loads(self.path.read_text())
        self.assertEqual(row["outcome"], "speak_error")
        self.assertNotIn("秘密", self.path.read_text())

    def test_browser_error_is_logged_as_listen_error(self):
        def listen():
            if agent.ACTIVE_TURN is not None and not self.path.stat().st_size:
                agent.ACTIVE_TURN.ear_error = "no-speech"
                return ""
            raise EOFError

        with patch.object(agent, "brain_config", return_value={"model": "m"}), \
                patch.object(agent, "ear_config", return_value=listen), \
                patch.object(agent, "start_face_server"), patch.object(agent, "read_stdin"), \
                patch.object(agent, "speak", return_value=True):
            agent.main()
        row = json.loads(self.path.read_text())
        self.assertEqual((row["outcome"], row["ear_error"]), ("listen_error", "no-speech"))

    def test_log_open_failure_stops_before_server_start(self):
        with patch.dict(os.environ, {"AGENT_LOG": str(self.path / "missing" / "file")}), \
                patch.object(agent, "brain_config", return_value={"model": "m"}), \
                patch.object(agent, "ear_config"), patch.object(agent, "start_face_server") as start:
            with self.assertRaisesRegex(SystemExit, "AGENT_LOG"):
                agent.main()
        start.assert_not_called()


class PortAndIntentTests(AgentCase):
    def test_port_default_and_override(self):
        self.assertEqual(agent.face_port({}), 8765)
        self.assertEqual(agent.face_port({"AGENT_PORT": "9876"}), 9876)

    def test_invalid_port_settings(self):
        for value in ("", "0", "-1", "abc", "1.5", "65536"):
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "AGENT_PORT"):
                agent.face_port({"AGENT_PORT": value})

    def test_main_validates_port_before_starting_server(self):
        with patch.dict(os.environ, {"AGENT_PORT": "bad"}), patch.object(agent, "start_face_server") as start:
            with self.assertRaisesRegex(SystemExit, "AGENT_PORT"):
                agent.main()
        start.assert_not_called()

    def test_main_passes_default_and_configured_port(self):
        for value, expected in ((None, 8765), ("9876", 9876)):
            with self.subTest(value=value), patch.dict(os.environ, {} if value is None else {"AGENT_PORT": value}), \
                    patch.object(agent, "brain_config", return_value={}), \
                    patch.object(agent, "ear_config", return_value=Mock(side_effect=EOFError)), \
                    patch.object(agent, "start_face_server") as start, patch.object(agent, "speak"), \
                    patch.object(agent, "read_stdin"):
                real_thread = threading.Thread
                readers = []

                def thread(*args, **kwargs):
                    worker = real_thread(*args, **kwargs)
                    readers.append(worker)
                    return worker

                with patch.object(agent.threading, "Thread", thread):
                    try:
                        agent.main()
                    finally:
                        for reader in readers:
                            reader.join(timeout=3)
                            self.assertFalse(reader.is_alive())
                start.assert_called_once_with(expected)

    def test_listen_on_configured_server_port(self):
        # 空きポートを選び、既存の起動関数で実際に待ち受ける。
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = agent.face_port({"AGENT_PORT": str(reservation.getsockname()[1])})
        servers, workers = [], []
        real_server, real_thread = agent.ThreadingHTTPServer, threading.Thread

        def create_server(*args, **kwargs):
            server = real_server(*args, **kwargs)
            server.daemon_threads = False
            servers.append(server)
            return server

        def create_thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            workers.append(worker)
            return worker

        def stop():
            for server in servers:
                server.shutdown()
            for worker in workers:
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
            for server in servers:
                server.server_close()

        self.addCleanup(stop)
        with patch.object(agent, "ThreadingHTTPServer", create_server), \
                patch.object(agent.threading, "Thread", create_thread):
            agent.start_face_server(port)
        self.assertIn(f"http://127.0.0.1:{port}/", self.stdout.getvalue())
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("POST", "/listen", headers={"Origin": f"http://127.0.0.1:{port}"})
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 204)
        finally:
            connection.close()
        self.assertEqual(agent.EVENTS.get_nowait(), ("tap", ""))

    def test_look_only_enqueues_intent(self):
        with patch.dict(os.environ, {"NECK_URL": "http://127.0.0.1:1"}), \
                patch.object(agent.urllib.request, "urlopen") as urlopen:
            agent.look("NOD")
        self.assertEqual(agent.INTENTS.get_nowait(), "NOD")
        self.assertTrue(agent.INTENTS.empty())
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
