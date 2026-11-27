#!/usr/bin/env python3
"""Rakuten Hand を「生きてるAIエージェント」にする MVP ループ。

Termux 上で動かす前提。耳と頭脳は環境変数で差し替えられる（既定は従来どおり）:
  - 聞く (AGENT_EAR):
      android   termux-speech-to-text (Termux:API / Android音声認識) ← 既定
      amivoice  termux-microphone-record で録音して AmiVoice API に送る (AMIVOICE_APPKEY)
      keyboard  文字で入力する (Termux の無い PC で頭脳だけ試すとき)
  - 考える (AGENT_BRAIN):
      claude    Claude API (ANTHROPIC_API_KEY) ← 既定
      sakura    さくらの AI Engine (SAKURA_AI_TOKEN)
      local     手元の OpenAI 互換サーバ (Ollama など。AGENT_MODEL が必須)
    AGENT_MODEL / AGENT_BRAIN_URL / AGENT_MAX_TOKENS / AGENT_BRAIN_EXTRA(JSON) で上書きできる
  - 喋る: termux-tts-speak (Android標準TTS・日本語)。無い環境では表示だけ

使い方:
  export ANTHROPIC_API_KEY=...   # 端末上でだけ入力する。チャットに貼らない
  python agent.py

Enter を押すと聞き取り開始。「おわり」と言うか Ctrl+C で終了。
"""

import json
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

# (旧 Wi-Fi 版の首への直送先。BLE 版では未設定でよい: 意図キュー経由で
#  face.html が BLE 転送する)
NECK_URL = os.environ.get("NECK_URL", "").rstrip("/")


def look(cmd: str) -> None:
    """首へのコマンド: PAN/TILT/LOOK/CENTER/NOD/SHAKE/SWAY (NECK.md 参照)"""
    if NECK_URL:
        try:
            req = urllib.request.Request(
                f"{NECK_URL}/cmd", data=cmd.encode("utf-8"), method="POST"
            )
            urllib.request.urlopen(req, timeout=3).close()
            return
        except Exception as exc:  # 首に届かなくても会話は止めない
            print(f"(neck error: {exc})", file=sys.stderr)
    INTENTS.put(cmd)


def face(state: str) -> None:
    """顔の状態: normal / happy / sleep / talk"""
    INTENTS.put(f"FACE:{state}")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler の規約)
        if self.path == "/intent":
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


def start_face_server(port: int = 8765) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"顔UI: http://127.0.0.1:{port}/ をスマホの Chrome で開いてください")


HAS_TTS = shutil.which("termux-tts-speak") is not None


def speak(text: str) -> None:
    print(f"🤖 {text}")
    face("talk")
    if HAS_TTS:
        subprocess.run(["termux-tts-speak", text], check=False)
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
def listen_android() -> str:
    """Android音声認識で1発話ぶん聞き取って文字列で返す。"""
    input("\n[Enter] で聞き取り開始 > ")
    result = subprocess.run(
        ["termux-speech-to-text"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip()


def listen_keyboard() -> str:
    return input("\n⌨  > ").strip()


def record_until_enter(path: Path) -> None:
    """Enter から Enter まで録音する (Ogg Opus。Android 10 以上)。"""
    input("\n[Enter] で録音開始 > ")
    rec = ["termux-microphone-record"]
    try:  # 開始を頼んだ時点から、中断されても必ず停止を頼む (録音は別サービスで続くため)
        # -f のファイルが既にあると録音は始まらない。path は毎回新しい場所を渡すこと
        started = subprocess.run(
            [*rec, "-f", str(path), "-e", "opus", "-r", "16000", "-c", "1", "-l", str(REC_LIMIT_S)],
            capture_output=True, text=True, check=False, timeout=10,
        ).stdout
        if "Recording started" not in started:  # 失敗も終了コード 0 で本文に出る
            raise RuntimeError(f"録音を開始できません: {started.strip()}")
        input("🎙  録音中… 話し終えたら [Enter] > ")
    finally:
        subprocess.run([*rec, "-q"], capture_output=True, check=False, timeout=10)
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
        record_until_enter(path)
        return amivoice_recognize(cfg, path.read_bytes())


def ear_config(env=os.environ):
    """AGENT_EAR から「1 発話ぶんの文字列を返す関数」を作る。"""
    name = env.get("AGENT_EAR", "android")
    if name == "keyboard":
        return listen_keyboard
    if name == "android":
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
    sys.exit(f"AGENT_EAR={name} は未対応です (android / amivoice / keyboard)")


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
    brain = brain_config()
    listen = ear_config()
    history: list[dict] = []
    start_face_server()
    look("CENTER")
    speak("おはようございます。エンターを押してから話しかけてください。")
    while True:
        try:
            user_text = listen()
        except (EOFError, KeyboardInterrupt):
            speak("おつかれさまでした。")
            return
        except Exception as exc:  # 録音や音声認識の失敗でもループは止めない
            speak("ごめんなさい、耳の調子がよくないみたいです。")
            print(f"(error: {exc})", file=sys.stderr)
            continue
        if not user_text:
            speak("うまく聞き取れませんでした。")
            continue
        print(f"🗣  {user_text}")
        if user_text.rstrip("。").endswith("おわり"):
            speak("おつかれさまでした。")
            return
        # 送るのは「これまでの往復 + 今回の発話」。返事が来てから履歴に確定するので、
        # 失敗しても履歴は壊れず、切り詰めても先頭は必ず user になる
        turn = {"role": "user", "content": user_text}
        try:
            reply = think(brain, history + [turn])
        except Exception as exc:  # ネットワーク/APIエラーでもループは止めない
            speak("ごめんなさい、今ちょっと頭がつながりません。")
            print(f"(error: {exc})", file=sys.stderr)
            continue
        history = (history + [turn, {"role": "assistant", "content": reply}])[-HISTORY_TURNS * 2:]
        look("NOD")  # 返事の合図にうなずく
        speak(reply)


if __name__ == "__main__":
    main()
