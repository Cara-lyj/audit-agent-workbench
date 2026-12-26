"""对照实验与消融实验的单测（不跑 50 题全流程）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.sql_repair import _classify, repair_sql  # noqa: E402
from experiments.archive.eval_tasks import Task  # noqa: E402
from experiments.archive.hypothesis_eval import (  # noqa: E402
    _summarize, compare, hitl_expectations,
)


class ArmScoringTest(unittest.TestCase):
    def test_retrieval_tools_mapped_to_sql_query(self):
        t = Task("T01", "属性标签", "测试", expect_tools=(
            "case_tag_filter", "case_detail"))
        mapped = hitl_expectations(t)
        self.assertEqual(mapped.expect_tools, ("sql_query", "case_detail"))

    def test_downstream_only_keeps_original(self):
        t = Task("T02", "案例事实", "测试", expect_tools=("case_detail",))
        self.assertEqual(hitl_expectations(t).expect_tools, ("case_detail",))

    def test_order_and_forbid_adjusted(self):
        t = Task("T03", "客户库检测", "测试",
                 expect_tools=("budget_detect", "case_detail"),
                 expect_tool_order=("budget_detect", "case_detail"),
                 forbid_tools=("budget_detect", "sql_query"))
        m = hitl_expectations(t)
        self.assertEqual(m.expect_tool_order, ("sql_query", "case_detail"))
        self.assertNotIn("sql_query", m.forbid_tools)

    def test_original_task_unchanged(self):
        t = Task("T04", "案例事实", "测试", expect_tools=("case_search",))
        hitl_expectations(t)
        self.assertEqual(t.expect_tools, ("case_search",))


class SummaryTest(unittest.TestCase):
    def test_summarize_rates(self):
        rows = [
            {"passed": True, "toolchain_ok": True, "cases_hit": True},
            {"passed": False, "toolchain_ok": True, "cases_hit": False},
        ]
        s = _summarize(rows, "test")
        self.assertEqual(s["pass_rate"], 0.5)
        self.assertEqual(s["toolchain_pass_rate"], 1.0)
        self.assertEqual(s["case_recall_rate"], 0.5)

    def test_compare_delta(self):
        c = compare({"pass_rate": 0.88}, {"pass_rate": 0.68})
        self.assertAlmostEqual(c["pass_rate"]["delta_hitl_minus_auto"], -0.2)


class RepairBugTest(unittest.TestCase):
    def test_classify_alias_qualified_column(self):
        cat, detail = _classify("no such column: c.decision_nu")
        self.assertEqual(cat, "unknown_column")
        self.assertEqual(detail, "decision_nu")

    def test_classify_plain_column(self):
        self.assertEqual(_classify("no such column: bad_col")[1], "bad_col")

    def test_repair_finds_candidate(self):
        sql = "SELECT c.id AS case_id, c.title, c.decision_nu FROM case_record c LIMIT 20"
        rp = repair_sql(sql, "no such column: c.decision_nu")
        self.assertGreater(len(rp.candidates), 0)
        self.assertIn("decision_no", rp.candidates[0].sql)


if __name__ == "__main__":
    unittest.main()
