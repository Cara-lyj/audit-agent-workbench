"""服务治理端到端测试：会话 cookie、空闲超时、请求体上限、审计写入。

用独立端口 + 临时审计文件 + 短超时启动服务，不碰 8765 上的实例。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class GovernanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.audit_path = Path(cls.tmp.name) / "audit.jsonl"
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(os.environ)
        env["AUDIT_TRAIL_PATH"] = str(cls.audit_path)
        env["AUDIT_SESSION_TIMEOUT"] = "2"   # 2 秒后过期，测超时
        env["AUDIT_MAX_BODY_BYTES"] = "200"  # 请求体上限
        cls.proc = subprocess.Popen(
            [sys.executable, "scripts/serve.py", "--port", str(cls.port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                cls._get("/api/health")
                return
            except Exception:
                if cls.proc.poll() is not None:
                    raise RuntimeError("治理测试服务启动失败")
                time.sleep(0.2)
        raise RuntimeError("治理测试服务启动超时")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    @classmethod
    def _get(cls, path: str, headers=None):
        req = urllib.request.Request(cls.base + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, dict(resp.headers), resp.read()

    def test_health_exposes_governance(self):
        _, _, raw = self._get("/api/health")
        d = json.loads(raw.decode("utf-8"))
        g = d["governance"]
        self.assertEqual(g["session_timeout_sec"], 2)
        self.assertEqual(g["max_body_bytes"], 200)
        self.assertIn("audit", g)

    def test_session_cookie_issued_and_reused(self):
        _, h1, _ = self._get("/api/health")
        cookie1 = h1.get("Set-Cookie", "")
        self.assertIn("audit_sid=", cookie1)
        self.assertIn("HttpOnly", cookie1)
        self.assertIn("SameSite=Lax", cookie1)
        sid1 = cookie1.split(";")[0].split("=", 1)[1]
        # 带上 cookie 再请求：不应重新下发会话
        _, h2, _ = self._get("/api/health", {"Cookie": f"audit_sid={sid1}"})
        self.assertEqual(h2.get("Set-Cookie", ""), "")
        self.assertNotIn("X-Session-Renewed", h2)

    def test_session_expires_and_renews(self):
        _, h1, _ = self._get("/api/health")
        sid = h1.get("Set-Cookie", "").split(";")[0].split("=", 1)[1]
        time.sleep(2.4)  # 超过 2 秒空闲超时
        _, h2, _ = self._get("/api/health", {"Cookie": f"audit_sid={sid}"})
        self.assertEqual(h2.get("X-Session-Renewed"), "1")
        self.assertIn("audit_sid=", h2.get("Set-Cookie", ""))

    def test_body_size_limit(self):
        req = urllib.request.Request(
            self.base + "/api/sql/run", data=json.dumps({"sql": "x" * 500}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=8)
        self.assertEqual(ctx.exception.code, 413)

    def test_audit_records_ask_and_export(self):
        _, _, _ = self._get("/api/agent/ask?q=" + urllib.parse.quote("康美药业怎么虚增收入"))
        # 触一次审计查询 API
        _, _, raw = self._get("/api/audit?limit=10")
        d = json.loads(raw.decode("utf-8"))
        self.assertGreaterEqual(d["summary"]["total"], 1)
        actions = {e["action"] for e in d["events"]}
        self.assertIn("agent_ask", actions)
        ev = next(e for e in d["events"] if e["action"] == "agent_ask")
        self.assertTrue(ev["session_id"])
        self.assertIn("康美药业", ev["question"])


if __name__ == "__main__":
    unittest.main()
