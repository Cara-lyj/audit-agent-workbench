"""法规 ⇄ 案例 双向关联查询单测（只读 SQLite，不依赖服务）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "cases"))

from query import CaseQuery  # noqa: E402


class LawRelationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.q = CaseQuery()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.q.close()

    def test_reverse_lookup_by_library_id(self) -> None:
        """法规 ID（L09）能反查案例库引用它的案件。"""
        r = self.q.law_cases("L09")
        self.assertTrue(r["found"])
        self.assertEqual(r["law_ids"], ["L09"])
        self.assertGreaterEqual(r["count"], 4)
        ids = {c["case_id"] for c in r["cases"]}
        self.assertIn("RCA03", ids)
        self.assertIn("RCA04", ids)

    def test_reverse_lookup_by_registry_id(self) -> None:
        """案例库法规 ID（L02）同样能反查。"""
        r = self.q.law_cases("L02")
        self.assertTrue(r["found"])
        self.assertGreaterEqual(r["count"], 1)
        case = next(c for c in r["cases"] if c["case_id"] == "RCA02")
        self.assertEqual(len(case["violations"]), 2)
        versions = {v["applied_version"] for v in case["violations"]}
        self.assertEqual(versions, {"第一次修正", "1999年修订版施行"})

    def test_reverse_lookup_returns_sanctions_and_evidence(self) -> None:
        """反查结果带处罚明细与官方来源，金额不口算、按库搬运。"""
        r = self.q.law_cases("L09")
        case = next(c for c in r["cases"] if c["case_id"] == "RCA03")
        self.assertTrue(case["sanctions"])
        self.assertTrue(all(s["action"] for s in case["sanctions"]))
        self.assertTrue(case["source_url"].startswith("https://"))
        self.assertTrue(case["violations"][0]["legal_finding"])

    def test_unknown_law_returns_empty(self) -> None:
        r = self.q.law_cases("不存在")
        self.assertFalse(r["found"])
        self.assertEqual(r["cases"], [])

    def test_list_cases_year_and_amount_filters(self) -> None:
        """实验 T03/T09/T10 依赖的年份与金额筛选。"""
        y2021 = {c["id"] for c in self.q.list_cases(
            year_from="2021-01-01", year_to="2021-12-31")}
        self.assertTrue({"RCA03", "RCA04"} <= y2021)
        recent_high = [c["id"] for c in self.q.list_cases(
            year_from="2020-01-01", level="高")]
        self.assertIn("RCA01", recent_high)
        self.assertIn("RCA03", recent_high)
        billion = [c["id"] for c in self.q.list_cases(amount_keyword="亿元")]
        self.assertGreaterEqual(len(billion), 3)
        self.assertIn("RCA02", billion)

    def test_aggregate_distribution(self) -> None:
        """实验 T12 依赖的跨案例聚合：总数与漏检数从库动态核对。"""
        n_v = self.q.conn.execute("SELECT count(*) FROM case_violation").fetchone()[0]
        n_s = self.q.conn.execute("SELECT count(*) FROM case_sanction").fetchone()[0]
        n_c = self.q.conn.execute(
            "SELECT count(DISTINCT case_id) FROM case_violation").fetchone()[0]
        v = self.q.aggregate_violations()
        s = self.q.aggregate_sanctions()
        self.assertEqual(v["total"], n_v)
        self.assertEqual(s["total"], n_s)
        self.assertEqual(v["case_count"], n_c)
        self.assertEqual(v["main_only_loss"], n_v - n_c)
        self.assertEqual(s["main_only_loss"], n_s - n_c)
        self.assertGreaterEqual(n_v, 30)
        self.assertTrue(all(len(x) >= 1 for x in v["by_case"].values()))
        self.assertTrue(all(x["article_no"] for x in v["items"]))

    def test_forward_timeline_still_works(self) -> None:
        """正向沿革：版本节点按时间倒序，带全文的版本带条文原文。"""
        timeline = self.q.law_timeline("L09")
        self.assertGreaterEqual(len(timeline), 4)
        self.assertTrue(any(v["status"] == "现行有效" for v in timeline))
        self.assertTrue(any(v["status"] == "已废止" for v in timeline))
        with_text = [v for v in timeline if v["articles"]]
        self.assertTrue(with_text, "有全文的版本应带条文原文")
        self.assertTrue(any(a["article_no"] == "第六十三条" for a in with_text[0]["articles"]))


if __name__ == "__main__":
    unittest.main()
