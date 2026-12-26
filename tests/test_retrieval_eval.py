"""检索评估与碎片过滤的回归测试。

锁定两件��：
  1. 滑窗碎片存在性过滤必须生效 —— 否则长中文查询会被 AND 语义清空；
  2. 检索评估的指标计算必须符合定义（Hit/Recall/P/MRR/nDCG）。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cases.query import CaseQuery  # noqa: E402
from evaluation.retrieval_eval import (  # noqa: E402
    EVAL_SET, evaluate, hit_rate, mrr, ndcg, precision_at_k, recall, wilson,
)


class FragmentFilterTest(unittest.TestCase):
    """滑窗碎片过滤 —— 这是检索质量的关键修复。"""

    def setUp(self):
        self.qs = CaseQuery()

    def tearDown(self):
        self.qs.close()

    def test_long_chinese_query_is_not_emptied(self):
        """长中文查询不应因跨词碎片而返回空。"""
        for q in ("乐视网欺诈发行", "獐子岛存货监盘", "大智慧提前确认收入",
                  "新中基虚构购销", "高德信欺诈发行"):
            data = self.qs.search(q)
            self.assertTrue(data.get("hits"),
                            f"{q!r} 返回空：keywords={data.get('keywords')}")

    def test_fragments_filtered_are_present_in_library(self):
        """过滤后保留的每个关键词都应能在案例字段里查到。"""
        data = self.qs.search("乐视网欺诈发行")
        for kw in data.get("keywords") or []:
            row = self.qs.conn.execute(
                "SELECT 1 FROM case_record c WHERE "
                "(c.title LIKE ? OR c.case_summary LIKE ? OR c.scheme LIKE ? "
                "OR c.party LIKE ? OR c.audit_area LIKE ?) LIMIT 1",
                tuple([f"%{kw}%"] * 5)).fetchone()
            self.assertIsNotNone(row, f"关键词 {kw!r} 在库中不存在却未被过滤")

    def test_disabling_filter_restores_empty_results(self):
        """关掉过滤应复现原始缺陷 —— 证明该修复确实起作用。"""
        orig = CaseQuery._filter_nonexistent_fragments
        CaseQuery._filter_nonexistent_fragments = lambda self, w: w
        try:
            data = self.qs.search("獐子岛存货监盘")
            self.assertFalse(data.get("hits"))
        finally:
            CaseQuery._filter_nonexistent_fragments = orig

    def test_known_case_is_retrievable(self):
        """金标准案例必须能被其名称检索到。"""
        for cid, q in (("RCA07", "乐视网欺诈发行"), ("RCA08", "獐子岛存货监盘"),
                       ("RCA11", "大智慧提前确认收入"), ("RCA19", "金通灵")):
            data = self.qs.search(q)
            ids = [h.get("case_id") for h in data.get("hits") or []]
            self.assertIn(cid, ids, f"{q!r} 未召回 {cid}，实际 {ids}")


class MetricTest(unittest.TestCase):
    """指标定义必须正确，否则报表数字无意义。"""

    def test_hit_rate(self):
        self.assertEqual(hit_rate([0, 1]), 1.0)
        self.assertEqual(hit_rate([0, 0]), 0.0)

    def test_recall(self):
        self.assertAlmostEqual(recall([1, 0, 1], 2), 1.0)
        self.assertAlmostEqual(recall([0, 0], 2), 0.0)

    def test_precision(self):
        self.assertAlmostEqual(precision_at_k([1, 0, 1]), 2 / 3)
        self.assertEqual(precision_at_k([]), 0.0)

    def test_mrr(self):
        self.assertAlmostEqual(mrr([0, 1, 0]), 0.5)
        self.assertAlmostEqual(mrr([1, 0, 0]), 1.0)
        self.assertEqual(mrr([0, 0]), 0.0)

    def test_ndcg(self):
        self.assertAlmostEqual(ndcg([1, 0]), 1.0)
        self.assertAlmostEqual(ndcg([0, 1]), 0.6309, places=3)
        self.assertEqual(ndcg([]), 0.0)

    def test_ndcg_no_division_by_zero(self):
        """首位权重不得除零（log2(1)=0）。"""
        self.assertGreater(ndcg([1]), 0.0)
        self.assertGreater(ndcg([0, 0, 1]), 0.0)

    def test_wilson(self):
        lo, hi = wilson(0, 27)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 0.1246, places=3)
        lo2, hi2 = wilson(27, 27)
        self.assertAlmostEqual(lo2, 0.8754, places=3)
        self.assertEqual(hi2, 1.0)


class EvalSetTest(unittest.TestCase):
    """评估集本身的完整性 —— 金标准写错会让全部指标失真。"""

    def test_gold_ids_exist_in_library(self):
        """每条金标准 id 必须真实存在于案例库。"""
        qs = CaseQuery()
        try:
            for item in EVAL_SET:
                for gid in item["gold"]:
                    row = qs.conn.execute(
                        "SELECT 1 FROM case_record WHERE id=?", (gid,)).fetchone()
                    self.assertIsNotNone(row, f"金标准 {gid} 在案例库中不存在")
        finally:
            qs.close()

    def test_gold_titles_match_query_intent(self):
        """金标准 id 对应的案例标题必须与查询语义相符（人工校对过一轮，
        这里做一致性抽查防止再次错配）。"""
        qs = CaseQuery()
        try:
            checks = {
                "康美药业虚增收入怎么处理的": "康美",
                "银广夏虚构销售收入": "银广夏",
                "正中珠江审计未勤勉尽责": "正中珠江",
                "万家文化控制权转让误导性陈述": "万家文化",
                "雅百特虚构海外工程": "雅百特",
                "大智慧提前确认收入": "大智慧",
                "紫晶存储欺诈发行": "紫晶存储",
            }
            for q, token in checks.items():
                gold = next(x["gold"] for x in EVAL_SET if x["q"] == q)[0]
                row = qs.conn.execute(
                    "SELECT title FROM case_record WHERE id=?", (gold,)).fetchone()
                title = row[0] if not hasattr(row, "keys") else row["title"]
                self.assertIn(token, title,
                              f"{q!r} 的金标准 {gold} 标题不含 {token!r}")
        finally:
            qs.close()

    def test_eval_set_size(self):
        self.assertGreaterEqual(len(EVAL_SET), 20)


class EvalRunTest(unittest.TestCase):
    def test_evaluate_returns_aggregate(self):
        qs = CaseQuery()
        try:
            rep = evaluate(qs, EVAL_SET[:5], k=8)
        finally:
            qs.close()
        a = rep["aggregate"]
        self.assertEqual(a["n_queries"], 5)
        for key in ("hit_rate", "recall", "precision", "mrr", "ndcg"):
            self.assertGreaterEqual(a[key], 0.0)
            self.assertLessEqual(a[key], 1.0)


if __name__ == "__main__":
    unittest.main()
