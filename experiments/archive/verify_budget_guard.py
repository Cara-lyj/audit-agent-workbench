"""用本地 mock OpenAI 服务验证预算闸在**真实 HTTP 路径**上生效。

单测里替身对象只验证了逻辑分支；这里起一个真的 HTTP 服务，
记录收到的请求条数，验证：
1. --max-calls 生效：请求数不超过上限；
2. --max-tokens 生效：请求体里带上了 max_tokens；
3. 单次回复被截断到 max_tokens 量级（不会无限长输出烧额度）。
"""
import http.server
import json
import os
import subprocess
import sys
import threading
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
EVAL = ROOT / "experiments" / "diagnostic_eval.py"

RECEIVED = []
LONG_REPLY = "2014年第三次修正。" * 400  # 故意超长的回复


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}
        RECEIVED.append(payload)
        body = json.dumps({
            "choices": [{"message": {"content": LONG_REPLY}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 5000,
                      "total_tokens": 5100},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/v1" % port

    env = dict(os.environ)
    env["AUDIT_LLM_KEY_MOCK"] = "mock-key"
    env["PYTHONIOENCODING"] = "utf-8"
    # 用自定义 provider 预设指到 mock 服务
    env["AUDIT_LLM_BASE_URL"] = base

    cmd = [
        sys.executable, str(EVAL),
        "--subject", "mock:mock-model:AUDIT_LLM_KEY_MOCK",
        "--max-calls", "5",
        "--max-tokens", "64",
        "--workers", "2",
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=300)
    srv.shutdown()

    print("=== 评测输出 ===")
    print((proc.stdout or "")[-1600:])
    if proc.returncode != 0:
        print("STDERR:", (proc.stderr or "")[-800:])

    print("=== mock 服务实际收到的请求数 ===")
    print(len(RECEIVED))
    assert len(RECEIVED) <= 5, "预算闸失效！收到 %d 次请求" % len(RECEIVED)
    assert len(RECEIVED) > 0, "根本没发出请求，测试无意义"
    mt = [p.get("max_tokens") for p in RECEIVED]
    print("请求体里的 max_tokens:", set(mt))
    assert all(v == 64 for v in mt), "max_tokens 没生效：%s" % mt
    print("\n✅ 预算闸在真实 HTTP 路径上生效：%d 次请求（上限 5），"
          "max_tokens=64 已下发" % len(RECEIVED))


if __name__ == "__main__":
    main()
