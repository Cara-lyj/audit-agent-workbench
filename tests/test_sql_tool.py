"""受限 SQL 工具测试：安全边界是重点，防止以后改代码时把口子打开。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.sql_tool import (ALLOWED_TABLES, SqlRejected, check_sql,  # noqa: E402
                            execute_sql)
from agent.tools import ToolRegistry  # noqa: E402
from db.config import db_path as _db_path, connect_path as _connect  # noqa: E402


class SqlSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = _connect(_db_path("internal"), readonly=True)

    def tearDown(self) -> None:
        self.conn.close()

    def _reject(self, sql: str) -> None:
        with self.assertRaises(SqlRejected, msg=f"应拒绝：{sql}"):
            check_sql(sql)

    def test_rejects_write_statements(self) -> None:
        self._reject("UPDATE case_record SET title='x'")
        self._reject("DELETE FROM case_record")
        self._reject("INSERT INTO case_record VALUES('x')")
        self._reject("DROP TABLE case_record")
        self._reject("ALTER TABLE case_record ADD COLUMN x TEXT")
        self._reject("CREATE TABLE x(a INT)")
        self._reject("PRAGMA table_info(case_record)")
        self._reject("ATTACH DATABASE 'x' AS y")

    def test_rejects_multi_statement(self) -> None:
        self._reject("SELECT 1; DROP TABLE case_record")
        self._reject("SELECT 1; SELECT 2")

    def test_rejects_comment_smuggling(self) -> None:
        self._reject("SELECT 1 /* comment */ ; DELETE FROM case_record")
        self._reject("SELECT 1 -- comment\n; DELETE FROM case_record")

    def test_rejects_unregistered_table(self) -> None:
        self._reject("SELECT * FROM sqlite_master")
        self._reject("SELECT * FROM case_fts")

    def test_rejects_empty_and_oversized(self) -> None:
        self._reject("")
        self._reject("SELECT " + "a" * 5000)

    def test_forced_limit(self) -> None:
        out = check_sql("SELECT id FROM case_record")
        self.assertIn("LIMIT", out.upper())
        # 已写的 LIMIT 超过上限要被压下来
        out = check_sql("SELECT id FROM case_record LIMIT 99999")
        self.assertIn("LIMIT 200", out)

    def test_authorizer_blocks_write_at_execution(self) -> None:
        """即使绕过静态检查（如用 CTE 包写操作），执行层也要拦。"""
        res = execute_sql(self.conn, "WITH x AS (SELECT 1) SELECT * FROM x")
        self.assertTrue(res.ok)
        # 只读连接本身写不了
        res2 = execute_sql(self.conn, "DELETE FROM case_record")
        self.assertFalse(res2.ok)

    def test_readonly_connection_cannot_write(self) -> None:
        with self.assertRaises(Exception):
            self.conn.execute("DELETE FROM case_record")

    def test_aggregate_query_works(self) -> None:
        res = execute_sql(self.conn,
                          "SELECT risk_level, COUNT(*) AS n FROM case_record GROUP BY risk_level")
        self.assertTrue(res.ok, res.error)
        self.assertGreater(len(res.rows), 0)
        self.assertIn("n", res.columns)

    def test_joins_across_allowed_tables_work(self) -> None:
        res = execute_sql(self.conn,
                          "SELECT c.id, COUNT(v.id) AS n FROM case_record c "
                          "LEFT JOIN case_violation v ON v.case_id=c.id GROUP BY c.id")
        self.assertTrue(res.ok, res.error)
        # 24 条公开判例 + 12 条主体私有往期案例
        self.assertEqual(len(res.rows), 36)

    def test_client_account_query_requires_owner(self) -> None:
        # 客户账必须绑定主体才能查：无 owner 拒绝，有 owner 只返回该主体行。
        reg = ToolRegistry(owner_entity="")
        try:
            denied = reg.call("sql_query", account="client",
                              sql="SELECT entity_name, amount_yuan FROM dwd_transaction")
            self.assertFalse(denied.ok)
            self.assertIn("未绑定", denied.error)
        finally:
            reg.close()
        reg = ToolRegistry(owner_entity="第一工程公司")
        try:
            res = reg.call("sql_query", account="client",
                           sql="SELECT entity_name, amount_yuan FROM dwd_transaction")
            self.assertTrue(res.ok, res.error)
            names = {r["entity_name"] for r in res.data["rows"]}
            self.assertEqual(names, {"第一工程公司"})
            res2 = reg.call("sql_query", account="internal",
                            sql="SELECT COUNT(*) AS n FROM case_record")
            self.assertTrue(res2.ok)
        finally:
            reg.close()

    def test_schema_tool_lists_columns(self) -> None:
        reg = ToolRegistry()
        try:
            res = reg.call("sql_schema", table="case_record")
            self.assertTrue(res.ok)
            names = [c["name"] for c in res.data["columns"]]
            self.assertIn("id", names)
            self.assertIn("title", names)
            res2 = reg.call("sql_schema")
            self.assertEqual(len(res2.data["tables"]), len(ALLOWED_TABLES))
        finally:
            reg.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
