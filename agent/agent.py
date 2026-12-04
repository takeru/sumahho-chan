#!/usr/bin/env python3
"""Rakuten Hand を「生きてるAIエージェント」にする MVP ループ。

Termux 上で動かす前提。耳と頭脳は環境変数で差し替えられる:
  - 聞く (AGENT_EAR):
      browser   Chrome の顔ページで日本語の音声認識 (マイク許可・ネット接続が必要) ← 既定
      android   termux-speech-to-text (Termux:API は英語固定で、日本語は聞き取れない)
      amivoice  termux-microphone-record で録音して AmiVoice API に送る (AMIVOICE_APPKEY)
      keyboard  文字で入力する (Termux の無い PC で頭脳だけ試すとき)
  - 考える (AGENT_BRAIN):
      claude    Claude API (ANTHROPIC_API_KEY) ← 既定
      sakura    さくらの AI Engine (SAKURA_AI_TOKEN)
      local     手元の OpenAI 互換サーバ (Ollama など。AGENT_MODEL が必須)
    AGENT_MODEL / AGENT_BRAIN_URL / AGENT_MAX_TOKENS / AGENT_BRAIN_EXTRA(JSON) で上書きできる
  - 喋る: termux-tts-speak (Android標準TTS・日本語)。無い環境では表示だけ
  - 顔サーバ: AGENT_PORT でポートを変更できる (既定 8765)

使い方:
  export ANTHROPIC_API_KEY=...   # 端末上でだけ入力する。チャットに貼らない
  python agent.py

browser は Chrome で顔ページを開き、顔をタップして聞き取り開始。
android / amivoice は画面タップか Enter で開始。AmiVoice は再タップか Enter、または30秒で終了。
keyboard は1行ずつ文字入力。「おわり」と言うか Ctrl+C / stdin の EOF で終了。
"""

import json
import math
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HISTORY_TURNS = 6  # 直近の会話だけ覚える（音声対話なので短く）

# 頭脳のプリセット。api は話すワイヤ形式（Anthropic Messages / OpenAI Chat Completions）。
# extra はプリセット既定のモデル専用の追加指定で、AGENT_MODEL で替えたら送らない
# （さくらでは reasoning_effort の効き方がモデルごとに違い、400 になるものがある）。
BRAINS = {
    "claude": {
        "api": "anthropic",
        "url": "https://api.anthropic.com/v1/messages",
        "model": "claude-haiku-4-5",
        "key_env": "ANTHROPIC_API_KEY",
        "max_tokens": 300,
    },
    "sakura": {
        "api": "openai",
        "url": "https://api.ai.sakura.ad.jp/v1/chat/completions",
        "model": "gpt-oss-120b",
        "key_env": "SAKURA_AI_TOKEN",
        "max_tokens": 1000,  # 思考のトークンも max_tokens に数えられるので多めに
        "extra": {"reasoning_effort": "low"},
    },
    "local": {
        "api": "openai",
        "url": "http://127.0.0.1:11434/v1/chat/completions",
        "model": "",
        "key_env": "",
        "max_tokens": 300,
    },
}

AMIVOICE_URL = "https://acp-api.amivoice.com/v1/nolog/recognize"  # ログ保存なし
REC_LIMIT_S = 30  # 録音の上限。止め忘れてもここで止まる

SYSTEM = (
    "あなたの名前はスマッホチャン。机の上に住んでいる小さなAIエージェントです。"
    "楽天ハンドという中古スマホがあなたの身体です。"
    "返事は音声で読み上げられるので、短く、自然な話し言葉の日本語で答えてください。"
    "原則2〜3文まで。箇条書きや記号は使わないでください。"
)


# ---- 首と顔への意図キュー -------------------------------------------------
# agent は「意図」だけ出す。実際のサーボ制御は首側 (ATOM Lite)、顔表示と
# BLE 転送は face.html 側が担当する(face.html が /intent をポーリング)。
INTENTS: "queue.Queue[str]" = queue.Queue()
EVENTS: "queue.Queue[tuple[str, str | dict]]" = queue.Queue()
BROWSER_MODE = False  # main() で耳を決めてから HTTP サーバを起動する
BROWSER_READY = threading.Event()
BROWSER_LOCK = threading.Lock()  # 準備の変更と /heard の受付をひとまとまりにする
EAR_ERRORS = {
    "no-speech", "aborted", "audio-capture", "network", "not-allowed",
    "service-not-allowed", "bad-grammar", "language-not-supported",
}
ACTIVE_TURN = None  # 会話ループだけが更新する、現在の往復の計測
TURN_LOG = None  # HTTP スレッドからも読む、この起動のログ


class TurnTiming:
    """印は壁時計、Python 内の差分は単調時計で記録する。"""

    def __init__(self) -> None:
        self.marks: dict[str, float] = {}
        self.monotonic: dict[str, float] = {}
        self.ear_error = None

    def mark(self, name: str) -> None:
        self.marks[name] = time.time() * 1000
        self.monotonic[name] = time.monotonic() * 1000

    def milliseconds(self, outcome: str, speaker: str) -> dict:
        pairs = {
            "speech_end_to_heard": ("speech_end", "heard"),
            "record_stop_to_heard": ("record_stop_requested", "heard"),
        }
        if outcome == "ok":
            pairs["think"] = ("think_start", "think_end")
            if speaker == "termux":
                pairs.update({
                    "heard_to_tts_request": ("heard", "speak_start"),
                    "speech_end_to_tts_request": ("speech_end", "speak_start"),
                })
        if speaker == "termux":
            pairs["tts_call"] = ("speak_start", "speak_end")
        result = {}
        for name, (start, end) in pairs.items():
            if start in self.marks and end in self.marks:
                clock = self.monotonic if start in self.monotonic and end in self.monotonic else self.marks
                result[name] = clock[end] - clock[start]
        return result


def mark_turn(name: str) -> None:
    if ACTIVE_TURN is not None:
        ACTIVE_TURN.mark(name)


class TurnLog:
    """追記の完了位置を保持し、この起動で確定した行だけ公開する。"""

    def __init__(self, env=os.environ) -> None:
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.case = env.get("AGENT_CASE", "")
        self.include_text = env.get("AGENT_LOG_TEXT") == "1"
        self.lock = threading.Lock()
        self.failed = False
        self.file = None
        if env.get("AGENT_LOG"):
            try:
                self.file = open(env["AGENT_LOG"], "a+b", buffering=0)
                self.start = self.end = self.file.seek(0, os.SEEK_END)
            except (OSError, ValueError):
                if self.file is not None:
                    self.file.close()
                sys.exit("AGENT_LOG のファイルを開けません。保存先を確認してください。")

    def write(self, row: dict) -> None:
        if self.file is None:
            return
        data = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        with self.lock:
            if self.failed:
                return
            try:
                if self.file.write(data) != len(data):
                    raise OSError("short write")
                self.end = self.file.tell()
            except OSError:
                self.failed = True
                print("AGENT_LOG への書き込みに失敗しました。以後のログ保存を停止します。", file=sys.stderr)

    def read(self) -> bytes:
        with self.lock:
            self.file.seek(self.start)
            return self.file.read(self.end - self.start)

    def close(self) -> None:
        if self.file is not None:
            with self.lock:
                self.file.close()


def finish_turn(log: TurnLog, timing: TurnTiming, number: int, brain: dict,
                outcome: str, text_in: str = "", text_out: str = "") -> None:
    speaker = "termux" if HAS_TTS else "none"
    ms = timing.milliseconds(outcome, speaker)
    row = {
        "at": datetime.fromtimestamp(time.time()).astimezone().isoformat(),
        "run_id": log.run_id, "case": log.case,
        "turn": number, "ear": os.environ.get("AGENT_EAR", "browser"),
        "brain": os.environ.get("AGENT_BRAIN", "claude"), "model": brain["model"],
        "speaker": speaker, "outcome": outcome, "ear_error": timing.ear_error,
        "chars_in": len(text_in), "chars_out": len(text_out), "marks": timing.marks, "ms": ms,
    }
    if log.include_text:
        row.update(text_in=text_in, text_out=text_out)
    log.write(row)
    labels = (
        ("speech_end_to_heard", "聞き取り結果まで"), ("record_stop_to_heard", "録音停止要求から結果まで"),
        ("think", "考える"),
        ("speech_end_to_tts_request" if "speech_end_to_tts_request" in ms else "heard_to_tts_request",
         "読み上げ要求まで"),
    )
    summary = [f"{label} {ms[key] / 1000:.1f}s" for key, label in labels if key in ms]
    print("(" + " / ".join(summary or [outcome]) + ")", file=sys.stderr)


def look(cmd: str) -> None:
    """首へのコマンド: PAN/TILT/LOOK/CENTER/NOD/SHAKE/SWAY (NECK.md 参照)"""
    INTENTS.put(cmd)


def face(state: str) -> None:
    """顔の状態: normal / happy / sleep / talk / listen"""
    INTENTS.put(f"FACE:{state}")


class _Handler(BaseHTTPRequestHandler):
    def same_origin(self) -> bool:
        """自分が配った顔ページか、Origin を持たないローカルクライアントだけ許可する。"""
        host = self.headers.get("Host")
        port = self.server.server_port
        origin = self.headers.get("Origin")
        return (host in (f"127.0.0.1:{port}", f"localhost:{port}")
                and (origin is None or origin == f"http://{host}"))

    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/listen", "/heard"):
            self.send_error(404)
            return
        if not self.same_origin():
            self.send_error(403)
            return
        if self.path == "/heard":
            self.receive_heard()
            return
        if BROWSER_MODE:
            with BROWSER_LOCK:
                ready = BROWSER_READY.is_set()
            if not ready:
                self.send_error(409)
                return
            body = json.dumps({"recognize": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            EVENTS.put(("tap", ""))
            self.send_response(204)
            self.end_headers()

    def receive_heard(self) -> None:
        """短い UTF-8 の認識結果を、1回の待機につき1件だけ受け取る。"""
        length = self.headers.get("Content-Length", "")
        try:
            if not length.isascii() or not length.isdigit() or self.headers.get("Transfer-Encoding"):
                raise ValueError
            size = int(length)
        except ValueError:
            self.send_error(400)
            return
        if size > 2000:
            self.send_error(413)
            return
        try:
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            # Date.now() と同じ浮動小数点の範囲で受け、範囲外の印は下で無視する。
            data = json.loads(body.decode("utf-8"), parse_int=float)
            if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                raise ValueError
            stamps = data.get("t")
            stamps = stamps if isinstance(stamps, dict) else {}
            marks = {key: value for key, value in stamps.items()
                     if key in {"tap", "rec_start", "speech_end", "result", "rec_end"}
                     and type(value) in (int, float) and math.isfinite(value)}
            error = data.get("error")
            error = error if isinstance(error, str) and error in EAR_ERRORS else None
        except ValueError:  # UnicodeDecodeError も含む
            self.send_error(400)
            return
        with BROWSER_LOCK:
            accepted = BROWSER_MODE and BROWSER_READY.is_set()
            if accepted:
                BROWSER_READY.clear()
                EVENTS.put(("heard", {"text": data["text"], "t": marks, "error": error}))
        if not accepted:
            self.send_error(409)
            return
        self.send_response(204)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler の規約)
        if self.path == "/log":
            if not self.same_origin():
                self.send_error(403)
                return
            if TURN_LOG is None or TURN_LOG.file is None:
                self.send_error(404)
                return
            body = TURN_LOG.read()
            self.send_response(200)
            self.send_header("content-type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/intent":
            try:
                cmd = INTENTS.get_nowait()
            except queue.Empty:
                cmd = None
            body = json.dumps({"cmd": cmd}).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path in ("/", "/face.html"):
            html = Path(__file__).with_name("face.html").read_bytes()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *_args) -> None:
        pass


def face_port(env=os.environ) -> int:
    """顔サーバのポートを起動前に確かめる。"""
    try:
        port = int(env.get("AGENT_PORT", "8765"))
        if not 0 < port <= 65535:
            raise ValueError
    except ValueError:
        sys.exit("AGENT_PORT は 1〜65535 の正の整数にしてください。")
    return port


def start_face_server(port: int = 8765) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"顔UI: http://127.0.0.1:{port}/ をスマホの Chrome で開いてください")


HAS_TTS = shutil.which("termux-tts-speak") is not None


def speak(text: str) -> bool:
    print(f"🤖 {text}")
    face("talk")
    try:
        return not HAS_TTS or subprocess.run(["termux-tts-speak", text], check=False).returncode == 0
    finally:
        face("normal")


def _post(url: str, body: bytes, headers: dict) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        hint = "（利用枠かレート制限。数分待つか利用量を確認）" if exc.code == 429 else ""
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}{hint}: {detail}") from None


# ---- 聞く -----------------------------------------------------------------
def read_stdin() -> None:
    """stdin の行と EOF を、端末・パイプともに順番どおり届ける。"""
    for line in sys.stdin:
        EVENTS.put(("key", line.rstrip("\r\n")))
    EVENTS.put(("eof", ""))


def discard_events() -> None:
    """開始前に溜まった操作・認識結果を捨てる。EOF は終了として扱う。"""
    while True:
        try:
            kind, _ = EVENTS.get_nowait()
        except queue.Empty:
            return
        if kind == "eof":
            raise EOFError


def wait_go(prompt: str, timeout: float | None = None, *, discard_pending: bool = False) -> bool:
    """Enter かタップを待つ。開始待ちだけ古い操作を捨て、EOF なら終了する。"""
    if discard_pending:
        discard_events()
    print(prompt, end="", flush=True)
    try:
        kind, _ = EVENTS.get(timeout=timeout)
    except queue.Empty:
        return False
    if kind == "eof":
        raise EOFError
    return True


def listen_browser() -> str:
    """顔ページの音声認識から届く1発話を待つ。顔の表示はページが担当する。"""
    try:
        with BROWSER_LOCK:
            discard_events()
            BROWSER_READY.set()
        print("\n顔をタップして話しかけてください (Chrome で顔ページを開いておく) > ",
              end="", flush=True)
        while True:
            kind, text = EVENTS.get()
            if kind == "eof":
                raise EOFError
            if kind == "heard":
                if ACTIVE_TURN is not None:
                    ACTIVE_TURN.marks.update(text["t"])
                    ACTIVE_TURN.ear_error = text["error"]
                return text["text"].strip()
    finally:
        with BROWSER_LOCK:
            BROWSER_READY.clear()


def listen_android() -> str:
    """Enter かタップで Android 音声認識を始め、1発話ぶん返す。"""
    wait_go("\n[Enter] か画面タップで聞き取り開始 > ", discard_pending=True)
    try:
        # -p なしだと出力の最終行だけが返り、失敗の JSON が "}" に化ける。全部受け取って自分で読む
        with subprocess.Popen(
            ["termux-speech-to-text", "-p"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        ) as proc:
            face("listen")
            try:
                text, _ = proc.communicate()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
        return stt_result(text)
    finally:
        face("normal")


def stt_result(out: str) -> str:
    """termux-speech-to-text -p の出力 (途中経過が 1 行ずつ) から最終結果を取り出す。"""
    try:
        err = json.loads(out)
    except ValueError:
        err = None
    if isinstance(err, dict) and "error" in err:  # 許可がないときなどは JSON の error で返る
        raise RuntimeError(f"音声認識に失敗: {err['error']}")
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def listen_keyboard() -> str:
    """先読みされた行も捨てずに返す。タップは文字入力には使わない。"""
    print("\n⌨  > ", end="", flush=True)
    while True:
        kind, text = EVENTS.get()
        if kind == "eof":
            raise EOFError
        if kind == "key":
            return text.strip()


def record_until_stop(path: Path) -> None:
    """Enter かタップで録音を開始・停止する。最大30秒 (Ogg Opus、Android 10 以上)。"""
    wait_go("\n[Enter] か画面タップで録音開始 > ", discard_pending=True)
    rec = ["termux-microphone-record"]
    try:  # 開始を頼んだ時点から、中断されても必ず停止を頼む (録音は別サービスで続くため)
        deadline = time.monotonic() + REC_LIMIT_S
        # -f のファイルが既にあると録音は始まらない。path は毎回新しい場所を渡すこと
        mark_turn("record_start_requested")
        started = subprocess.run(
            [*rec, "-f", str(path), "-e", "opus", "-r", "16000", "-c", "1", "-l", str(REC_LIMIT_S)],
            capture_output=True, text=True, check=False, timeout=10,
        ).stdout
        if "Recording started" not in started:  # 失敗も終了コード 0 で本文に出る
            raise RuntimeError(f"録音を開始できません: {started.strip()}")
        face("listen")
        wait_go("🎙  録音中… 話し終えたら [Enter] か画面タップ > ",
                timeout=max(0, deadline - time.monotonic()))
    finally:
        try:
            mark_turn("record_stop_requested")
            subprocess.run([*rec, "-q"], capture_output=True, check=False, timeout=10)
        finally:
            face("normal")
    # -q は停止を頼むだけでファイルの確定を待たない。サイズが落ち着くまで待つ
    deadline = time.monotonic() + 5
    last, same = -1, 0
    while same < 3:
        if time.monotonic() > deadline:
            raise RuntimeError("録音ファイルが確定しません")
        time.sleep(0.2)
        size = path.stat().st_size if path.exists() else 0
        same = same + 1 if size > 0 and size == last else 0
        last = size


def amivoice_recognize(cfg: dict, audio: bytes) -> str:
    """AmiVoice API の同期 HTTP。パートは u, d, a の順で、音声 a は必ず最後。"""
    d = f"grammarFileNames={cfg['engine']}"
    if cfg["words"]:  # 単語登録「表記 読み|表記 読み」。値は URL エンコード (空白は %20)
        d += " profileWords=" + urllib.parse.quote(cfg["words"], safe="")
    boundary = uuid.uuid4().hex
    body = b""
    for name, value in (("u", cfg["key"].encode()), ("d", d.encode())):
        body += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
        ).encode() + value + b"\r\n"
    body += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="a"; filename="a.ogg"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + audio + f"\r\n--{boundary}--\r\n".encode()
    data = _post(cfg["url"], body, {"content-type": f"multipart/form-data; boundary={boundary}"})
    code = data.get("code", "")
    if code == "o":  # リジェクト (発話なし・信頼度不足)。聞き取れなかった扱い
        return ""
    if code:  # HTTP 200 でも認証・音声形式などの失敗はここに出る
        raise RuntimeError(f"AmiVoice エラー {code}: {data.get('message', '')}")
    return data.get("text", "").strip()


def listen_amivoice(cfg: dict) -> str:
    with tempfile.TemporaryDirectory() as tmp:  # 中断しても録音ファイルを残さない
        path = Path(tmp) / "rec.ogg"
        record_until_stop(path)
        return amivoice_recognize(cfg, path.read_bytes())


def ear_config(env=os.environ):
    """AGENT_EAR から「1 発話ぶんの文字列を返す関数」を作る。"""
    name = env.get("AGENT_EAR", "browser")
    if name == "browser":
        return listen_browser
    if name == "keyboard":
        return listen_keyboard
    if name == "android":
        print("注意: この Termux:API の音声認識は英語固定で、日本語は聞き取れません。", file=sys.stderr)
        if not shutil.which("termux-speech-to-text"):
            sys.exit("termux-speech-to-text がありません。PC で試すなら AGENT_EAR=keyboard")
        return listen_android
    if name == "amivoice":
        if not env.get("AMIVOICE_APPKEY"):
            sys.exit("AMIVOICE_APPKEY が未設定です。端末上で export してください。")
        cfg = {
            "url": AMIVOICE_URL,
            "key": env["AMIVOICE_APPKEY"],
            "engine": env.get("AMIVOICE_ENGINE", "-a-general"),
            "words": env.get("AMIVOICE_WORDS", "スマッホチャン すまっほちゃん"),
        }
        return lambda: listen_amivoice(cfg)
    sys.exit(f"AGENT_EAR={name} は未対応です (browser / android / amivoice / keyboard)")


# ---- 考える ---------------------------------------------------------------
def brain_config(env=os.environ) -> dict:
    """AGENT_BRAIN のプリセットに環境変数の上書きを重ねた設定を返す。"""
    name = env.get("AGENT_BRAIN", "claude")
    if name not in BRAINS:
        sys.exit(f"AGENT_BRAIN={name} は未対応です ({' / '.join(BRAINS)})")
    cfg = {"extra": {}, **BRAINS[name]}
    if env.get("AGENT_MODEL"):
        cfg["model"], cfg["extra"] = env["AGENT_MODEL"], {}
    cfg["url"] = env.get("AGENT_BRAIN_URL", cfg["url"])
    try:
        if env.get("AGENT_BRAIN_EXTRA"):
            cfg["extra"] = json.loads(env["AGENT_BRAIN_EXTRA"])
        cfg["max_tokens"] = int(env.get("AGENT_MAX_TOKENS", cfg["max_tokens"]))
    except ValueError as exc:
        sys.exit(f"AGENT_BRAIN_EXTRA / AGENT_MAX_TOKENS の値が読めません: {exc}")
    # extra は追加の指定だけ。本体が組み立てる項目と、未対応のストリーミングは受け付けない
    if (cfg["max_tokens"] <= 0 or not isinstance(cfg["extra"], dict)
            or cfg["extra"].keys() & {"model", "max_tokens", "messages", "system", "stream"}):
        sys.exit("AGENT_MAX_TOKENS は正の整数、AGENT_BRAIN_EXTRA は"
                 " model / max_tokens / messages / system / stream を含まない JSON オブジェクトにしてください。")
    cfg["key"] = env.get(cfg["key_env"], "") if cfg["key_env"] else ""
    if not cfg["model"]:
        sys.exit(f"AGENT_BRAIN={name} では AGENT_MODEL (モデル名) が必須です。")
    if cfg["key_env"] and not cfg["key"]:
        sys.exit(f"{cfg['key_env']} が未設定です。端末上で export してください。")
    return cfg


def _anthropic(cfg: dict, history: list[dict]) -> tuple[str, bool]:
    payload = {
        "model": cfg["model"],
        "max_tokens": cfg["max_tokens"],
        "system": SYSTEM,
        "messages": history,
        **cfg["extra"],
    }
    data = _post(cfg["url"], json.dumps(payload).encode("utf-8"), {
        "content-type": "application/json",
        "x-api-key": cfg["key"],
        "anthropic-version": "2023-06-01",
    })
    parts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
    return "".join(parts).strip(), data.get("stop_reason") == "max_tokens"


def _openai(cfg: dict, history: list[dict]) -> tuple[str, bool]:
    payload = {
        "model": cfg["model"],
        "max_tokens": cfg["max_tokens"],
        "messages": [{"role": "system", "content": SYSTEM}, *history],
        **cfg["extra"],
    }
    headers = {"content-type": "application/json"}
    if cfg["key"]:
        headers["authorization"] = f"Bearer {cfg['key']}"
    choice = _post(cfg["url"], json.dumps(payload).encode("utf-8"), headers)["choices"][0]
    text = (choice["message"].get("content") or "").strip()
    return text, choice.get("finish_reason") == "length"


def think(cfg: dict, history: list[dict]) -> str:
    """会話の履歴 (user から始まる) を渡して、返事の文字列を得る。"""
    text, cut = (_anthropic if cfg["api"] == "anthropic" else _openai)(cfg, history)
    if cut or not text:
        # 思考つきのモデルは、思考だけで max_tokens を使い切ると本文が空になる
        print(f"(model={cfg['model']}: max_tokens={cfg['max_tokens']} で"
              f"{'打ち切り' if cut else '本文が空'})", file=sys.stderr)
    if not text:
        raise RuntimeError("返事の本文が空です")
    return text


def main() -> None:
    global BROWSER_MODE, TURN_LOG
    port = face_port()
    brain = brain_config()
    listen = ear_config()
    BROWSER_MODE = listen is listen_browser
    log = TurnLog()
    TURN_LOG = log
    try:
        run_conversation(port, brain, listen, log)
    finally:
        TURN_LOG = None
        log.close()


def run_conversation(port: int, brain: dict, listen, log: TurnLog) -> None:
    global ACTIVE_TURN
    history: list[dict] = []
    start_face_server(port)
    threading.Thread(target=read_stdin, daemon=True).start()
    look("CENTER")
    if BROWSER_MODE:
        speak("おはようございます。顔をタップしてから話しかけてください。")
    elif listen is listen_keyboard:
        speak("おはようございます。文字を入力して、エンターを押してください。")
    else:
        speak("おはようございます。画面をタップするか、エンターを押してから話しかけてください。")
    number = 0
    while True:
        timing = TurnTiming()
        ACTIVE_TURN = timing
        timing.mark("listen_ready")
        completed = False
        outcome = "listen_error"
        user_text = reply = ""
        try:
            try:
                user_text = listen()
                timing.mark("heard")
            except (EOFError, KeyboardInterrupt):
                speak("おつかれさまでした。")
                return
            except Exception as exc:  # 録音や音声認識の失敗でもループは止めない
                completed = True
                speak("ごめんなさい、耳の調子がよくないみたいです。")
                print(f"(error: {exc})", file=sys.stderr)
                continue
            completed = True
            if not user_text or timing.ear_error:
                outcome = "listen_error" if timing.ear_error else "empty_input"
                speak("うまく聞き取れませんでした。")
                continue
            print(f"🗣  {user_text}")
            if user_text.rstrip("。").endswith("おわり"):
                outcome = "quit"
                speak("おつかれさまでした。")
                return
            # 返事を得てから履歴に確定する。送信内容と履歴の切り詰め方は従来どおり。
            turn = {"role": "user", "content": user_text}
            outcome = "think_error"
            try:
                timing.mark("think_start")
                try:
                    reply = think(brain, history + [turn])
                finally:
                    timing.mark("think_end")
            except Exception as exc:
                speak("ごめんなさい、今ちょっと頭がつながりません。")
                print(f"(error: {exc})", file=sys.stderr)
                continue
            history = (history + [turn, {"role": "assistant", "content": reply}])[-HISTORY_TURNS * 2:]
            look("NOD")
            outcome = "speak_error"
            try:
                timing.mark("speak_start")
                try:
                    if speak(reply):
                        outcome = "ok"
                finally:
                    timing.mark("speak_end")
            except Exception as exc:
                print(f"(error: {exc})", file=sys.stderr)
        finally:
            ACTIVE_TURN = None
            if completed:
                number += 1
                finish_turn(log, timing, number, brain, outcome, user_text, reply)


if __name__ == "__main__":
    main()
