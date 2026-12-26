"""SQL 优先可干预检索流程测试：生成草稿 → 用户改 SQL → 按新 SQL 重新匹配案例。"""

from __future__ import annotations

import io
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.sql_flow import SqlFlow  # noqa: E402
from agent.docx_report import build_docx  # noqa: E402


class SqlFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.flow = SqlFlow()

    def tearDown(self) -> None:
        self.flow.close()

    # ---- 第一步：草稿生成 ----
    def test_draft_case_query_has_sql_and_preview(self) -> None:
        d = self.flow.draft("虚增收入有哪些手法")
        self.assertTrue(d.sql.strip().startswith("SELECT"))
        self.assertIn("case_record", d.sql)
        self.assertEqual(d.match_key, "case_id")
        self.assertGreater(d.count, 0)
        self.assertTrue(d.preview)

    def test_draft_budget_uses_client_db(self) -> None:
        d = self.flow.draft("某科技公司办公费超预算")
        self.assertEqual(d.account, "client")
        self.assertIn("dwd_transaction", d.sql)
        self.assertEqual(d.match_key, "none")

    def test_draft_law_timeline_uses_law_id(self) -> None:
        d = self.flow.draft("证券法有哪些版本")
        self.assertIn("law_version", d.sql)
        self.assertEqual(d.match_key, "law_id")

    # ---- 第二步：按最终 SQL 执行 + 重新匹配 ----
    def test_run_matches_cases_from_sql_result(self) -> None:
        sql = ("SELECT c.id AS case_id, c.title, c.decision_no, c.decision_date, "
               "c.risk_level, c.case_summary FROM case_record c "
               "WHERE c.title LIKE '%康美%' LIMIT 20")
        r = self.flow.run("查案例", sql, "internal", "case_id", "case_set")
        self.assertGreaterEqual(r.count, 1)
        self.assertIn("RCA01", r.matched_cases)
        self.assertTrue(r.evidence)
        self.assertIn("康美", r.answer)

    def test_editing_sql_changes_matched_cases(self) -> None:
        """核心需求：改了 SQL，后续匹配的案例跟着变。"""
        tmpl = ("SELECT c.id AS case_id, c.title, c.decision_no, c.decision_date, "
                "c.risk_level, c.case_summary FROM case_record c "
                "WHERE c.title LIKE '%{}%' LIMIT 20")
        r1 = self.flow.run("查案例", tmpl.format("康美"), "internal", "case_id", "case_set")
        r2 = self.flow.run("查案例", tmpl.format("泽达易盛"), "internal", "case_id", "case_set")
        self.assertIn("RCA01", r1.matched_cases)
        self.assertEqual(r2.matched_cases, ["RCA18"])
        self.assertNotEqual(r1.matched_cases, r2.matched_cases)
        # 答案也确实来自各自 SQL 的结果
        self.assertIn("康美", r1.answer)
        self.assertIn("泽达易盛", r2.answer)

    def test_run_rejects_write_sql(self) -> None:
        r = self.flow.run("查案例", "DELETE FROM case_record", "internal", "case_id", "case_set")
        self.assertTrue(r.error)
        self.assertEqual(r.matched_cases, [])

    def test_run_without_id_reports_limitation(self) -> None:
        # 客户账查询必须绑定主体（会话隔离），否则应被拒绝。
        unbound = self.flow.run("查客户账", "SELECT * FROM dwd_transaction LIMIT 1",
                                "client", "none", "budget")
        self.assertIn("未绑定", unbound.error)
        # 绑定主体后正常查询：验证无 case_id 时如实报告 limitation。
        from agent.tools import ToolRegistry
        flow = SqlFlow(registry=ToolRegistry(owner_entity="第一工程公司"))
        try:
            sql = ("SELECT entity_name, period, account FROM dwd_transaction "
                   "GROUP BY entity_name, period, account LIMIT 20")
            r = flow.run("查客户账", sql, "client", "none", "budget")
            self.assertGreater(r.count, 0)
            self.assertTrue(any("不触发后续案例匹配" in x for x in r.limitations))
        finally:
            flow.close()

    # ---- Word 导出兼容新结构 ----
    def test_docx_includes_sql_and_matched_cases(self) -> None:
        sql = ("SELECT c.id AS case_id, c.title FROM case_record c "
               "WHERE c.title LIKE '%泽达易盛%' LIMIT 20")
        r = self.flow.run("查案例", sql, "internal", "case_id", "case_set")
        data = build_docx(r.to_dict())
        z = zipfile.ZipFile(io.BytesIO(data))
        doc = z.read("word/document.xml").decode("utf-8")
        self.assertIn("word/document.xml", z.namelist())
        self.assertIn("泽达易盛", doc)
        self.assertIn("SELECT", doc)

    def test_docx_scope_declaration(self) -> None:
        """报告首页数据范围声明：绑定主体=客户版隔离说明；未绑定=内部禁对外。"""
        r = self.flow.run("查案例", "SELECT id, title FROM case_record LIMIT 1",
                          "internal", "none", "case_set")
        # 未绑定主体：显著标注仅供内部、不得对外
        doc_inner = zipfile.ZipFile(io.BytesIO(build_docx(r.to_dict())))\
            .read("word/document.xml").decode("utf-8")
        self.assertIn("不得对外提供", doc_inner)
        # 绑定主体：写明按该主体隔离、不含别家案例
        doc_client = zipfile.ZipFile(io.BytesIO(build_docx(r.to_dict(), scope_owner="甲公司")))\
            .read("word/document.xml").decode("utf-8")
        self.assertIn("甲公司", doc_client)
        self.assertIn("不含其他主体私有案例", doc_client)
        self.assertNotIn("不得对外提供", doc_client)


if __name__ == "__main__":
    unittest.main(verbosity=2)
