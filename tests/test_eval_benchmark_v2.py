"""50 题基准与工具链评分维度测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.archive.eval_benchmark import score_task  # noqa: E402
from experiments.archive.eval_tasks import TASKS, Task  # noqa: E402


def answer(intent="case_attr", tools=("case_tag_filter",), sql="SELECT * FROM case_topic",
           ok=True, answer_text="RCA01", evidence=None):
    return SimpleNamespace(
        intent=intent,
        answer=answer_text,
        evidence=evidence if evidence is not None else [
            {"kind": "case", "ref_id": "RCA01", "detail": "RCA01 案例"}],
        tool_calls=[{"tool": t, "ok": ok, "sql": sql} for t in tools],
    )


class BenchmarkSizeTest(unittest.TestCase):
    def test_50_tasks_unique_ids(self):
        self.assertEqual(len(TASKS), 50)
        self.assertEqual(len({t.id for t in TASKS}), 50)

    def test_toolchain_tasks_exist(self):
        tc = [t for t in TASKS if t.expect_tool_order or t.forbid_tools or t.expect_tables]
        self.assertGreaterEqual(len(tc), 3)
        n08 = next(t for t in TASKS if t.id == "N08")
        self.assertEqual(n08.expect_intent, "case_attr")
        self.assertIn("budget_detect", n08.forbid_tools)
        self.assertIn("topic_registry", n08.expect_tables)


class ScoreTaskTest(unittest.TestCase):
    def task(self, **kw):
        base = dict(id="T", category="测试", question="?", expect_tools=("case_tag_filter",))
        base.update(kw)
        return Task(**base)

    def test_forbidden_tool_fails_toolchain(self):
        t = self.task(forbid_tools=("budget_detect",))
        r = score_task(t, answer(tools=("case_tag_filter", "budget_detect")))
        self.assertFalse(r["toolchain_ok"])
        self.assertEqual(r["forbidden_tools"], ["budget_detect"])
        self.assertFalse(r["passed"])

    def test_tool_order_matters(self):
        t = self.task(expect_tool_order=("case_search", "case_detail"))
        good = answer(tools=("case_search", "budget_detect", "case_detail"))
        bad = answer(tools=("case_detail", "case_search"))
        self.assertTrue(score_task(t, good)["order_hit"])
        self.assertFalse(score_task(t, bad)["order_hit"])

    def test_sql_tables_must_be_hit(self):
        t = self.task(expect_tables=("case_topic", "topic_registry"))
        self.assertFalse(score_task(t, answer(sql="SELECT * FROM case_record"))["tables_hit"])
        self.assertTrue(score_task(t, answer(
            sql="SELECT * FROM case_topic JOIN topic_registry"))["tables_hit"])

    def test_intent_mismatch_fails(self):
        t = self.task(expect_intent="case_attr")
        self.assertFalse(score_task(t, answer(intent="budget"))["intent_hit"])
        self.assertTrue(score_task(t, answer(intent="case_attr"))["intent_hit"])

    def test_full_pass_requires_all_four_dimensions(self):
        t = self.task(expect_intent="case_attr", forbid_tools=("budget_detect",),
                      expect_tables=("case_topic",),
                      expect_cases=("RCA01",), expect_keywords=("命中",))
        self.assertTrue(score_task(t, answer(answer_text="RCA01 命中"))["passed"])
        self.assertFalse(score_task(t, answer(answer_text="空白无字"))["passed"])


if __name__ == "__main__":
    unittest.main()
