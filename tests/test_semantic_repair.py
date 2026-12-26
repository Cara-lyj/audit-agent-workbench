"""按需语义检索（Observer）与 SQL 报错自修复测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.semantic import SemanticIndex, resolve_semantics  # noqa: E402
from agent.sql_repair import repair_sql  # noqa: E402
from agent.sql_flow import SqlFlow  # noqa: E402


class SemanticIndexTest(unittest.TestCase):
    def setUp(self) -> None:
        self.idx = SemanticIndex()

    def tearDown(self) -> None:
        self.idx.close()

    def test_on_demand_hits_relevant_table(self) -> None:
        hits = self.idx.resolve("虚增收入有哪些手法")
        names = [h.name for h in hits]
        self.assertIn("case_record", names)
        c = next(h for h in hits if h.name == "case_record")
        self.assertTrue(c.matched_columns)
        self.assertTrue(c.why)

    def test_sanction_question_hits_case_sanction(self) -> None:
        hits = self.idx.resolve("康美药业被罚了多少")
        self.assertIn("case_sanction", [h.name for h in hits])

    def test_budget_question_hits_client_table(self) -> None:
        hits = self.idx.resolve("某科技公司办公费超预算")
        self.assertIn("dwd_transaction", [h.name for h in hits])

    def test_law_timeline_question_hits_law_version(self) -> None:
        hits = self.idx.resolve("证券法有哪些版本 哪年废止")
        names = [h.name for h in hits]
        self.assertIn("law_version", names)
        cols = next(h for h in hits if h.name == "law_version").matched_columns
        self.assertIn("status", cols)

    def test_columns_come_from_real_schema(self) -> None:
        self.assertIn("scheme", self.idx.columns("case_record"))
        self.assertIn("amount_yuan", self.idx.columns("dwd_transaction"))

    def test_compact_hint_is_small(self) -> None:
        hits = self.idx.resolve("虚增手法")
        hint = self.idx.compact_hint(hits)
        self.assertLess(len(hint), 800)
        self.assertIn("case_record", hint)

    def test_resolve_semantics_serializable(self) -> None:
        d = resolve_semantics("证据有哪些")
        self.assertIn("hits", d)
        self.assertIn("hint", d)
        self.assertTrue(d["hits"])


class SqlRepairTest(unittest.TestCase):
    def test_unknown_column_finds_real_column(self) -> None:
        r = repair_sql("SELECT id, titel FROM case_record LIMIT 5",
                       "no such column: titel", "internal")
        self.assertEqual(r.category, "unknown_column")
        self.assertTrue(r.candidates)
        self.assertIn("title", r.candidates[0].sql)
        self.assertNotIn("titel", r.candidates[0].sql)

    def test_unknown_table_finds_whitelisted_table(self) -> None:
        r = repair_sql("SELECT id FROM case_rekord LIMIT 5",
                       "no such table: case_rekord", "internal")
        self.assertEqual(r.category, "unknown_table")
        self.assertTrue(r.candidates)
        self.assertIn("case_record", r.candidates[0].sql)

    def test_security_rejection_has_no_bypass(self) -> None:
        for err in ("只允许 SELECT 或 WITH 开头的只读查询",
                    "查询了未登记的表：secret_table",
                    "不允许一次执行多条语句"):
            r = repair_sql("DELETE FROM case_record", err, "internal")
            self.assertEqual(r.category, "security")
            self.assertEqual(r.candidates, [])

    def test_syntax_comma_fix(self) -> None:
        r = repair_sql("SELECT id, FROM case_record LIMIT 5",
                       'near "FROM": syntax error', "internal")
        self.assertEqual(r.category, "syntax")
        self.assertTrue(r.candidates)
        self.assertNotIn(", FROM", r.candidates[0].sql.upper())

    def test_candidates_are_verified_readonly(self) -> None:
        r = repair_sql("SELECT id, titel FROM case_record LIMIT 5",
                       "no such column: titel", "internal")
        for c in r.candidates:
            self.assertTrue(c.sql.lower().lstrip().startswith("select"))
            self.assertIn("LIMIT", c.sql.upper())


class SqlFlowIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.flow = SqlFlow()

    def tearDown(self) -> None:
        self.flow.close()

    def test_draft_carries_semantics(self) -> None:
        d = self.flow.draft("虚增收入有哪些手法")
        self.assertTrue(d.semantics)
        self.assertTrue(d.schema_hint)
        self.assertIn("case_record", d.schema_hint)

    def test_draft_preview_error_carries_repair(self) -> None:
        # 直接构造一张会因字段名错误而失败的草稿场景：用 LLM 注入点给出坏 SQL
        flow = SqlFlow(llm_sql=lambda q, hint: "SELECT titel FROM case_record LIMIT 5")
        try:
            d = flow.draft("查标题")
            self.assertTrue(d.preview_error)
            self.assertIsNotNone(d.repair)
            self.assertTrue(d.repair["candidates"])
        finally:
            flow.close()

    def test_run_error_carries_repair(self) -> None:
        r = self.flow.run("查案例", "SELECT titel FROM case_record LIMIT 5",
                          "internal", "case_id", "case_set")
        self.assertTrue(r.error)
        self.assertIsNotNone(r.repair)
        self.assertTrue(r.repair["candidates"])

    def test_run_security_error_no_candidates(self) -> None:
        r = self.flow.run("查案例", "DELETE FROM case_record",
                          "internal", "case_id", "case_set")
        self.assertTrue(r.error)
        self.assertEqual(r.repair["candidates"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
