"""主体隔离单测：案例归属可见性 + SQL 强制过滤 + 会话主体绑定。

不依赖具体业务数据内容：用临时库插入两条私有案例 + 一条公开案例，
验证"公开全可见、私有仅归属主体可见、跨主体查不到"。
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.sql_tool import scope_sql  # noqa: E402
from cases.query import CaseQuery  # noqa: E402
from db.migrate import migrate_sqlite  # noqa: E402


def make_case_db(path: Path) -> None:
    schema = (ROOT / "db" / "schemas" / "internal.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(path)
    try:
        conn.executescript(schema)
        conn.execute(
            "INSERT INTO source_doc(id,title,doc_no,issuer,issued_on,url,doc_type,note) "
            "VALUES('S1','源','D1','I','2020-01-01','','','')")
        base = ("INSERT INTO case_record(id,title,party,authority,decision_no,decision_date,"
                "period,audit_area,risk_level,case_summary,scheme,amount_text,source_id,"
                "derived_at,owner_entity) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
        conn.execute(base, ("PUB", "公开案例", "A", "证监会", "D0", "2020-01-01",
                            "2019", "财务", "高", "", "", "", "S1", "2026-01-01", ""))
        conn.execute(base, ("PRI_A", "甲公司私有", "B", "我司", "D1", "2021-01-01",
                            "2020", "财务", "高", "", "", "", "S1", "2026-01-01", "甲公司"))
        conn.execute(base, ("PRI_B", "乙公司私有", "C", "我司", "D2", "2021-01-01",
                            "2020", "财务", "高", "", "", "", "S1", "2026-01-01", "乙公司"))
        conn.commit()
    finally:
        conn.close()


class TenantIsolationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "internal.db"
        make_case_db(cls.db)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_owner_clause_public_plus_own(self) -> None:
        q = CaseQuery(self.db)
        try:
            a = {c["id"] for c in q.list_cases(owner_entity="甲公司")}
            b = {c["id"] for c in q.list_cases(owner_entity="乙公司")}
            self.assertEqual(a, {"PUB", "PRI_A"})
            self.assertEqual(b, {"PUB", "PRI_B"})
            all_cases = {c["id"] for c in q.list_cases()}
            self.assertEqual(all_cases, {"PUB", "PRI_A", "PRI_B"})
        finally:
            q.close()

    def test_case_detail_cross_owner_hidden(self) -> None:
        q = CaseQuery(self.db)
        try:
            self.assertTrue(q.case_detail("PRI_A", owner_entity="甲公司"))
            self.assertEqual(q.case_detail("PRI_A", owner_entity="乙公司"), {})
            self.assertTrue(q.case_detail("PUB", owner_entity="乙公司"))
        finally:
            q.close()

    def test_search_scoped(self) -> None:
        q = CaseQuery(self.db)
        try:
            hits = q.search("私有", owner_entity="甲公司")
            ids = {h.get("case_id") for h in hits["hits"]}
            self.assertIn("PRI_A", ids)
            self.assertNotIn("PRI_B", ids)
        finally:
            q.close()

    def test_scope_internal_sql_filters_case_record(self) -> None:
        scoped = scope_sql("SELECT id FROM case_record", "internal", "甲公司")
        conn = sqlite3.connect(self.db)
        try:
            ids = {r[0] for r in conn.execute(scoped)}
            self.assertEqual(ids, {"PUB", "PRI_A"})
        finally:
            conn.close()

    @staticmethod
    def _detail_db():
        """最小库：只建隔离改写涉及的列，聚焦验证 scope_sql 的改写逻辑。"""
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE case_record(id TEXT, title TEXT, owner_entity TEXT)")
        conn.execute("CREATE TABLE case_violation(id TEXT, case_id TEXT, legal_finding TEXT)")
        conn.execute("CREATE TABLE case_sanction(id TEXT, case_id TEXT, subject TEXT)")
        conn.executemany("INSERT INTO case_record VALUES(?,?,?)", [
            ("PUB", "公开", ""), ("PRI_A", "甲私有", "甲公司"), ("PRI_B", "乙私有", "乙公司")])
        conn.executemany("INSERT INTO case_violation VALUES(?,?,?)", [
            ("VA", "PUB", "公开定性"), ("VB", "PRI_A", "甲定性"), ("VC", "PRI_B", "乙定性")])
        conn.executemany("INSERT INTO case_sanction VALUES(?,?,?)", [
            ("SA", "PUB", "pub"), ("SB", "PRI_A", "a"), ("SC", "PRI_B", "b")])
        return conn

    def test_scope_internal_sql_filters_detail_tables(self) -> None:
        """从表直查也必须带主体隔离，否则用户改 SQL 查 case_violation 就能泄露别家定性。"""
        conn = self._detail_db()
        try:
            for sql in (
                "SELECT id,case_id,legal_finding FROM case_violation",
                "SELECT id,case_id,subject FROM case_sanction",
            ):
                scoped = scope_sql(sql, "internal", "甲公司")
                ids = {r[1] for r in conn.execute(scoped)}
                self.assertNotIn("PRI_B", ids, f"从表直查泄露了别家主体：{sql}")
                self.assertIn("PRI_A", ids, f"本主体从表数据被误过滤：{sql}")
        finally:
            conn.close()

    def test_scope_internal_sql_join_detail_still_scoped(self) -> None:
        """JOIN 从表时同样只暴露本主体+公开，乙的定性不得出现。"""
        scoped = scope_sql(
            "SELECT c.id, v.legal_finding FROM case_record c "
            "JOIN case_violation v ON v.case_id=c.id", "internal", "甲公司")
        conn = self._detail_db()
        try:
            findings = {r[1] for r in conn.execute(scoped)}
            self.assertIn("甲定性", findings)
            self.assertIn("公开定性", findings)
            self.assertNotIn("乙定性", findings)
        finally:
            conn.close()

    def test_scope_client_sql_requires_owner(self) -> None:
        with self.assertRaises(ValueError):
            scope_sql("SELECT 1 FROM dwd_transaction", "client", "")
        scoped = scope_sql("SELECT entity_name FROM dwd_transaction", "client", "甲公司")
        self.assertIn("entity_name = '甲公司'", scoped)

    def test_migrate_adds_owner_column_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "old.db"
            conn = sqlite3.connect(p)
            conn.execute("CREATE TABLE case_record(id TEXT PRIMARY KEY, title TEXT)")
            conn.close()
            self.assertEqual(migrate_sqlite(p), ["case_record.owner_entity"])
            self.assertEqual(migrate_sqlite(p), [])


if __name__ == "__main__":
    unittest.main()
