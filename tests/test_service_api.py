"""本地查询服务 API 端到端测试。

在随机端口启动 scripts/serve.py，逐一验证健康、统计、法规、案例、
往期案例库接口，覆盖多库联调。

运行：python tests/test_service_api.py
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServiceApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [sys.executable, "scripts/serve.py", "--port", str(cls.port)],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                cls._get("/api/health")
                return
            except Exception:
                if cls.proc.poll() is not None:
                    raise RuntimeError("查询服务启动失败")
                time.sleep(0.2)
        raise RuntimeError("查询服务启动超时")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    @classmethod
    def _get(cls, path: str):
        with urllib.request.urlopen(cls.base + path, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_health_and_law_apis(self) -> None:
        status, data = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        _, laws = self._get("/api/laws")
        # /api/laws 返回内部库的 law_registry，与法规库是同一套 10 部法规。
        self.assertEqual(len(laws.get("laws", [])), 10)
        _, tl = self._get("/api/law/L02/timeline")
        self.assertEqual(tl.get("law_id"), "L02")
        self.assertGreaterEqual(len(tl.get("timeline", [])), 4)

    def test_law_cases_reverse_api(self) -> None:
        status, data = self._get("/api/law/L09/cases")
        self.assertEqual(status, 200)
        self.assertTrue(data.get("found"))
        self.assertGreaterEqual(data.get("count"), 4)
        ids = {c["case_id"] for c in data["cases"]}
        self.assertIn("RCA03", ids)
        self.assertIn("RCA04", ids)
        case = next(c for c in data["cases"] if c["case_id"] == "RCA03")
        self.assertTrue(case["violations"][0]["applied_version"])
        self.assertTrue(case["sanctions"])

        _, by_registry = self._get("/api/law/L02/cases")
        self.assertGreaterEqual(by_registry["count"], 1)

        _, unknown = self._get("/api/law/" + urllib.parse.quote("不存在") + "/cases")
        self.assertFalse(unknown["found"])
        self.assertEqual(unknown["count"], 0)

    def test_case_apis(self) -> None:
        _, cases = self._get("/api/cases")
        self.assertGreaterEqual(len(cases.get("cases", [])), 20)
        _, detail = self._get("/api/case/RCA01")
        self.assertEqual(detail.get("id"), "RCA01")
        status, _ = self._get("/api/search?q=" + urllib.parse.quote("银广夏"))
        self.assertEqual(status, 200)
        _, cats = self._get("/api/case/categories")
        self.assertEqual({g["name"] for g in cats["categories"]},
                         {"财务审计", "合规审计", "审计管理"})
        _, filtered = self._get("/api/cases?topic=CASH")
        self.assertTrue({"RCA01", "RCA03"} <= {c["id"] for c in filtered["cases"]})

    def test_case_filter_and_aggregate_apis(self) -> None:
        _, y2021 = self._get("/api/cases?year_from=2021-01-01&year_to=2021-12-31")
        self.assertTrue({"RCA03", "RCA04"} <= {c["id"] for c in y2021["cases"]})

        _, billion = self._get("/api/cases?amount_keyword=" + urllib.parse.quote("亿元"))
        self.assertGreaterEqual(len(billion["cases"]), 3)

        _, v = self._get("/api/aggregate/violations")
        _, s = self._get("/api/aggregate/sanctions")
        self.assertGreaterEqual(v["total"], 30)
        self.assertGreaterEqual(s["total"], 30)
        self.assertEqual(v["total"], v["case_count"] + v["main_only_loss"])
        self.assertEqual(s["total"], s["case_count"] + s["main_only_loss"])

    def test_case_library_apis(self) -> None:
        """往期案例库只有一套 API：/api/case/* 与 /api/search。"""
        _, stats = self._get("/api/stats")
        self.assertGreaterEqual(stats.get("tables", {}).get("case_record", 0), 20)
        self.assertNotIn("finding", stats.get("tables", {}))
        _, tree = self._get("/api/case/topics")
        self.assertIn("审计管理", {g["name"] for g in tree["categories"]})
        _, detail = self._get("/api/case/RCA01/view")
        self.assertEqual(detail.get("id"), "RCA01")
        self.assertIn("criteria", detail)
        # 当年适用条款应带法规库原文
        applied = detail["criteria"][0]["applied_articles"]
        self.assertTrue(applied)
        self.assertTrue(any(a["article_text"] for a in applied))
        _, txns = self._get("/api/case/RCA01/transactions")
        self.assertGreaterEqual(txns.get("count", 0), 1)
        for q, expected in (("康美药业货币资金", "RCA01"),
                            ("斯太尔舞弊信号", "RCA04"),
                            ("银广夏会计法版本", "RCA02")):
            with self.subTest(q=q):
                _, result = self._get("/api/search?q=" + urllib.parse.quote(q))
                self.assertGreater(result.get("count", 0), 0)
                self.assertIn(expected, [h["case_id"] for h in result["hits"]])

    def test_firm_api_is_removed(self) -> None:
        """旧的 /api/firm/* 已下线。"""
        for path in ("/api/firm/stats", "/api/firm/categories",
                     "/api/firm/search", "/api/firm/finding/RCA01"):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self._get(path)
                self.assertEqual(ctx.exception.code, 404)

    def test_invalid_ids_return_404(self) -> None:
        for path in ("/api/case/NOT-EXIST", "/api/case/NOT-EXIST/view",
                     "/api/case/NOT-EXIST/transactions"):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self._get(path)
                self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
