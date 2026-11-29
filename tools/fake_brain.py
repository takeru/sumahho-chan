#!/usr/bin/env python3
"""決まった返事を返すだけの「確認用の頭脳」(OpenAI 互換の形)。

API キーなしで、聞く → 考える → 喋る → 首、の経路だけを確かめたいときに使う。
本物の頭脳の代わりにはならない (何を言っても同じ返事)。

  python3 tools/fake_brain.py            # 127.0.0.1:11434 で待つ
  AGENT_BRAIN=local AGENT_MODEL=test python3 agent/agent.py

スマホの agent.py から USB 越しに使うなら、PC でこれを動かしたうえで
  adb reverse tcp:11434 tcp:11434
とすると、スマホの 127.0.0.1:11434 がこのサーバにつながる。
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPLY = "きこえますよ。うなずきますね。"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler の規約)
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        print(f"受信: {req.get('model')} | {req['messages'][-1]['content']}", flush=True)
        body = json.dumps({"choices": [{
            "message": {"role": "assistant", "content": REPLY},
            "finish_reason": "stop",
        }]}).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 11434
    print(f"確認用の頭脳: http://127.0.0.1:{port}/v1/chat/completions (Ctrl+C で終了)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
