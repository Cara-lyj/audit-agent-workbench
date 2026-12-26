"""三张预算/使用/问题 Excel 接入客户库后的端到端测试。

数据规模（与 client/sample_data.py 生成器一致）：
    2 家公司 × 4 个会计年度（2022-2025）
    预算条目 32 条 / 凭证明细 123 条 / 问题流水 32 条（4 类问题 × 4 年 × 2 主体）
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

from agent.sql_catalog import business_catalog, sql_document  # noqa: E402
from agent.sql_flow import SqlFlow  # noqa: E402
from agent.sql_tool import ALLOWED_TABLES, execute_sql, scope_sql  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402
from client.ingest_excel import (excel_date, ingest_excel_dir,  # noqa: E402
                                 read_xlsx, verify_links)
from client.sample_data import build_dataset, export_xlsx  # noqa: E402
from db.config import connect_path, db_path  # noqa: E402

# 测试数据由固定种子在临时目录现场生成，不依赖任何本机绝对路径。
_TMP_DATA = tempfile.TemporaryDirectory(prefix="audit_excel_test_")
DATA_DIR = Path(_TMP_DATA.name)
export_xlsx(build_dataset(seed=20260724), DATA_DIR)


def tearDownModule() -> None:
    _TMP_DATA.cleanup()


SCHEMA = ROOT / "db" / "schemas" / "client.sql"

ENTITY_A = "第一工程公司"
ENTITY_B = "第二工程公司"
YEARS = ("2022", "2023", "2024", "2025")
ISSUE_TYPES = ("超预算使用", "跨科目列支", "重复报销", "无预算支出")


class ExcelIngestTest(unittest.TestCase):
    """解析、导入、关联、幂等。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.available = all((DATA_DIR / f"{k}.xlsx").exists()
                            for k in ("预算条目", "预算使用明细", "问题流水"))

    def setUp(self) -> None:
        if not self.available:
            self.skipTest("测试数据目录不存在")
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "client.db"
        conn = sqlite3.connect(self.db)
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        conn.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_read_xlsx_rows_and_sheets(self) -> None:
        self.assertEqual(len(read_xlsx(DATA_DIR / "预算条目.xlsx")["预算条目"]), 32)
        self.assertEqual(len(read_xlsx(DATA_DIR / "预算使用明细.xlsx")["预算使用明细"]), 123)
        issues = read_xlsx(DATA_DIR / "问题流水.xlsx")
        self.assertEqual({k: len(v) for k, v in issues.items()},
                         {"超预算使用": 8, "跨科目列支": 8, "重复报销": 8, "无预算支出": 8})

    def test_excel_date_serial(self) -> None:
        self.assertEqual(excel_date(45299), "2024-01-08")
        self.assertEqual(excel_date("45299"), "2024-01-08")
        self.assertEqual(excel_date("2024/3/5"), "2024-03-05")
        self.assertEqual(excel_date(""), "")

    def test_ingest_and_links(self) -> None:
        report = ingest_excel_dir(self.db, DATA_DIR)
        self.assertEqual(report["total"], 187)     # 32 预算条目 + 123 凭证 + 32 问题
        links = verify_links(self.db)
        self.assertEqual((links["budget_item"], links["budget_usage"], links["issue_log"]),
                         (32, 123, 32))
        self.assertEqual(links["orphan_usage"], 0)
        self.assertEqual(links["orphan_issue"], 0)
        # 主体收敛到 2 家
        self.assertEqual(sorted(links["entities"]), [ENTITY_A, ENTITY_B])

    def test_ingested_fields_and_rule_columns(self) -> None:
        ingest_excel_dir(self.db, DATA_DIR)
        conn = connect_path(self.db, readonly=True)
        try:
            item = conn.execute(
                "SELECT id, entity_name, amount_yuan, approve_date, rule_version "
                "FROM budget_item WHERE id='BUD-2022-001'").fetchone()
            self.assertEqual(item[0], "BUD-2022-001")
            self.assertEqual(item[1], ENTITY_A)
            self.assertIsInstance(item[2], float)
            self.assertTrue(item[3].startswith("2022-"))
            self.assertEqual(item[4], "2022版")
            issue = conn.execute(
                "SELECT issue_type, applied_rule, current_rule, rule_evolution "
                "FROM issue_log WHERE id='WT-2022-001'").fetchone()
            self.assertEqual(issue[0], "超预算使用")
            self.assertIn("2022版", issue[1])
            self.assertIn("2025版", issue[2])
            self.assertTrue(issue[3])
        finally:
            conn.close()

    def test_rule_version_follows_issue_year(self) -> None:
        """当年适用口径必须随问题发生年度走，不能一律取同一版。"""
        ingest_excel_dir(self.db, DATA_DIR)
        conn = connect_path(self.db, readonly=True)
        try:
            seen = {}
            for r in conn.execute(
                    "SELECT substr(period,1,4) y, applied_rule FROM issue_log").fetchall():
                seen.setdefault(r[0], set()).add(r[1])
            self.assertEqual(sorted(seen), list(YEARS))
            for year, rules in seen.items():
                for rule in rules:
                    self.assertTrue(rule.startswith(f"{year}版"), rule)
        finally:
            conn.close()

    def test_ingest_is_idempotent_by_batch(self) -> None:
        ingest_excel_dir(self.db, DATA_DIR)
        with self.assertRaises(ValueError):
            ingest_excel_dir(self.db, DATA_DIR)
        self.assertEqual(verify_links(self.db)["issue_log"], 32)


class IssueRecomputeTest(unittest.TestCase):
    """核心质量门槛：每一类问题都必须能从凭证 + 预算条目独立复算出来。

    复算只用 SQL，不读 issue_log 的结论字段——若问题只是贴在流水上的标签，
    这些断言会立刻失败。
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.available = all((DATA_DIR / f"{k}.xlsx").exists()
                            for k in ("预算条目", "预算使用明细", "问题流水"))
        if not cls.available:
            return
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "client.db"
        conn = sqlite3.connect(cls.db)
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        conn.close()
        ingest_excel_dir(cls.db, DATA_DIR)

    @classmethod
    def tearDownClass(cls) -> None:
        tmp = getattr(cls, "tmp", None)
        if tmp is not None:
            tmp.cleanup()

    def setUp(self) -> None:
        if not self.available:
            self.skipTest("测试数据目录不存在")
        self.conn = connect_path(self.db, readonly=True)

    def tearDown(self) -> None:
        self.conn.close()

    def _rows(self, sql, params=()):
        self.conn.row_factory = None
        cur = self.conn.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def test_issue_amount_equals_voucher_amount(self) -> None:
        bad = self._rows("""
            SELECT i.id, i.amount_yuan, u.amount_yuan AS v
            FROM issue_log i JOIN budget_usage u ON i.voucher_no = u.id
            WHERE ABS(i.amount_yuan - u.amount_yuan) > 0.01
        """)
        self.assertEqual(bad, [])

    def test_entity_is_consistent_across_issue_usage_budget(self) -> None:
        self.assertEqual(self._rows("""
            SELECT i.id FROM issue_log i JOIN budget_usage u ON i.voucher_no = u.id
            WHERE i.entity_name <> u.entity_name"""), [])
        self.assertEqual(self._rows("""
            SELECT u.id FROM budget_usage u JOIN budget_item b ON u.budget_no = b.id
            WHERE u.entity_name <> b.entity_name"""), [])

    def test_two_entities_four_years_full_coverage(self) -> None:
        """2 家公司 × 4 年 × 4 类问题，每年每类都真实存在问题。"""
        grid = self._rows("""
            SELECT entity_name, substr(period,1,4) AS y, issue_type, COUNT(*) n
            FROM issue_log GROUP BY 1,2,3""")
        self.assertEqual(len(grid), 2 * 4 * 4)
        for row in grid:
            self.assertEqual(row["n"], 1, row)
        self.assertEqual({r["y"] for r in grid}, set(YEARS))
        self.assertEqual({r["entity_name"] for r in grid}, {ENTITY_A, ENTITY_B})

    def test_over_budget_is_recomputable_and_critical(self) -> None:
        """超预算：该预算条目累计列支 > 核定额度，且问题凭证正是造成超支的那一笔。"""
        rows = self._rows("""
            SELECT i.id, b.id AS bid, b.amount_yuan AS quota,
                   (SELECT SUM(u2.amount_yuan) FROM budget_usage u2
                     WHERE u2.budget_no = b.id) AS total,
                   (SELECT SUM(u3.amount_yuan) FROM budget_usage u3
                     WHERE u3.budget_no = b.id AND u3.biz_date < u.biz_date) AS prior
            FROM issue_log i
            JOIN budget_usage u ON i.voucher_no = u.id
            JOIN budget_item  b ON i.budget_no  = b.id
            WHERE i.issue_type = '超预算使用'""")
        self.assertEqual(len(rows), 8)
        for r in rows:
            self.assertGreater(r["total"], r["quota"], r["id"])       # 确实超了
            self.assertLessEqual(r["prior"], r["quota"], r["id"])     # 此前没超，是它造成的

    def test_cross_account_is_recomputable(self) -> None:
        """跨科目：费用科目 ≠ 所挂预算条目的预算科目，且该科目当年另有预算。"""
        rows = self._rows("""
            SELECT i.id, u.expense_account, b.budget_account,
                   (SELECT COUNT(*) FROM budget_item b2
                     WHERE b2.entity_name = u.entity_name
                       AND b2.budget_year = CAST(substr(u.biz_date,1,4) AS INT)
                       AND b2.budget_account = u.expense_account) AS cnt
            FROM issue_log i
            JOIN budget_usage u ON i.voucher_no = u.id
            JOIN budget_item  b ON i.budget_no  = b.id
            WHERE i.issue_type = '跨科目列支'""")
        self.assertEqual(len(rows), 8)
        for r in rows:
            self.assertNotEqual(r["expense_account"], r["budget_account"], r["id"])
            self.assertGreater(r["cnt"], 0, r["id"])   # 当年确实另有该科目预算

    def test_no_budget_expense_is_recomputable(self) -> None:
        """无预算：该科目当年一条预算都没有，且凭证与问题行都不挂预算编号。"""
        rows = self._rows("""
            SELECT i.id, i.budget_no AS issue_budget, u.budget_no AS usage_budget,
                   u.expense_account,
                   (SELECT COUNT(*) FROM budget_item b2
                     WHERE b2.entity_name = u.entity_name
                       AND b2.budget_year = CAST(substr(u.biz_date,1,4) AS INT)
                       AND b2.budget_account = u.expense_account) AS cnt
            FROM issue_log i
            JOIN budget_usage u ON i.voucher_no = u.id
            WHERE i.issue_type = '无预算支出'""")
        self.assertEqual(len(rows), 8)
        for r in rows:
            self.assertEqual(r["cnt"], 0, r["id"])
            self.assertEqual(r["usage_budget"], "", r["id"])
            self.assertEqual(r["issue_budget"], "", r["id"])

    def test_duplicate_claim_is_recomputable(self) -> None:
        """重复报销：同主体 + 同对手方 + 同金额 + 同科目 + 同事由，存在另一张凭证。"""
        rows = self._rows("""
            SELECT i.id, u.id AS uid, u.counterparty, u.amount_yuan, u.purpose
            FROM issue_log i JOIN budget_usage u ON i.voucher_no = u.id
            WHERE i.issue_type = '重复报销'""")
        self.assertEqual(len(rows), 8)
        for r in rows:
            twins = self._rows("""
                SELECT x.id FROM budget_usage x
                WHERE x.entity_name = (SELECT entity_name FROM budget_usage WHERE id = ?)
                  AND x.counterparty = ? AND x.amount_yuan = ?
                  AND x.expense_account = (SELECT expense_account FROM budget_usage WHERE id = ?)
                  AND x.purpose = ? AND x.id <> ?""",
                (r["uid"], r["counterparty"], r["amount_yuan"], r["uid"],
                 r["purpose"], r["uid"]))
            self.assertTrue(twins, r["id"])

    def test_only_first_budget_item_is_over_spent(self) -> None:
        """除刻意构造的超支条目外，其余预算条目当年均未超——否则问题就不唯一。"""
        rows = self._rows("""
            SELECT b.id, b.amount_yuan AS quota,
                   (SELECT COALESCE(SUM(u.amount_yuan),0) FROM budget_usage u
                     WHERE u.budget_no = b.id) AS total
            FROM budget_item b""")
        self.assertEqual(len(rows), 32)
        over = [r for r in rows if r["total"] > r["quota"] + 0.01]
        self.assertEqual(len(over), 8)          # 每年每家各 1 条

    def test_no_budget_expense_account_has_no_budget_that_year(self) -> None:
        """「无预算科目」在不同年度可以不同，但当年必须真的没有预算条目。"""
        rows = self._rows("""
            SELECT DISTINCT u.entity_name, substr(u.biz_date,1,4) AS y, u.expense_account
            FROM issue_log i JOIN budget_usage u ON i.voucher_no = u.id
            WHERE i.issue_type = '无预算支出'""")
        self.assertEqual(len(rows), 8)
        for r in rows:
            n = self._rows("""
                SELECT id FROM budget_item WHERE entity_name = ?
                  AND budget_year = ? AND budget_account = ?""",
                (r["entity_name"], r["y"], r["expense_account"]))
            self.assertEqual(n, [], r)


class ExcelQueryAndIsolationTest(unittest.TestCase):
    """白名单、主体隔离、SQL 草稿与目录登记。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.available = db_path("client").exists()
        if cls.available:
            conn = sqlite3.connect(db_path("client"))
            has = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='issue_log'").fetchone()
            conn.close()
            cls.available = bool(has)

    def setUp(self) -> None:
        if not self.available:
            self.skipTest("客户库尚未导入三张 Excel")

    def test_tables_registered_in_whitelist_and_catalog(self) -> None:
        for t in ("budget_item", "budget_usage", "issue_log"):
            self.assertIn(t, ALLOWED_TABLES)
        doc = sql_document()
        names = {t["name"]: t["account"] for t in doc["allowed_tables"]}
        for t in ("budget_item", "budget_usage", "issue_log"):
            self.assertEqual(names.get(t), "client")
        client_group = next(g for g in business_catalog() if g["id"] == "client")
        self.assertIn("issue_log", [t["name"] for t in client_group["tables"]])

    def test_scope_sql_isolates_all_four_client_tables(self) -> None:
        """四张客户表（含预算条目）都必须按主体隔离，不能跨公司看预算盘子。"""
        scoped = scope_sql(
            "SELECT i.id, b.project_name, u.amount_yuan "
            "FROM issue_log i LEFT JOIN budget_usage u ON u.id=i.voucher_no "
            "LEFT JOIN budget_item b ON b.id=i.budget_no",
            "client", ENTITY_A)
        self.assertIn("entity_name = '第一工程公司'", scoped)
        for t in ("issue_log", "budget_usage", "budget_item"):
            self.assertIn(f"(SELECT * FROM {t} WHERE entity_name = '{ENTITY_A}')",
                          scoped)
        conn = connect_path(db_path("client"), readonly=True)
        try:
            res = execute_sql(conn, scoped)
            self.assertTrue(res.ok, res.error)
            self.assertGreater(len(res.rows), 0)
            self.assertTrue(all(r["amount_yuan"] is not None for r in res.rows))
        finally:
            conn.close()

    def test_cross_entity_query_returns_zero_rows(self) -> None:
        sql = ("SELECT i.id FROM issue_log i "
               "WHERE i.entity_name='第二工程公司'")
        scoped = scope_sql(sql, "client", ENTITY_A)
        conn = connect_path(db_path("client"), readonly=True)
        try:
            res = execute_sql(conn, scoped)
            self.assertTrue(res.ok, res.error)
            self.assertEqual(len(res.rows), 0)
        finally:
            conn.close()

    def test_budget_item_does_not_leak_across_entities(self):
        """预算条目按下达主体归属：别家的预算盘子查不到（不能是全局公共预算）。"""
        sql = "SELECT b.id FROM budget_item b WHERE b.entity_name='第二工程公司'"
        scoped = scope_sql(sql, "client", ENTITY_A)
        conn = connect_path(db_path("client"), readonly=True)
        try:
            res = execute_sql(conn, scoped)
            self.assertTrue(res.ok, res.error)
            self.assertEqual(len(res.rows), 0)
        finally:
            conn.close()

    def test_draft_review_question_uses_issue_log(self) -> None:
        registry = ToolRegistry(owner_entity=ENTITY_A)
        flow = SqlFlow(registry)
        try:
            d = flow.draft("复盘问题流水的当年适用口径和现行口径")
            self.assertEqual(d.account, "client")
            self.assertIn("issue_log", d.sql)
            self.assertIn("applied_rule", d.sql)
            self.assertIn("current_rule", d.sql)
            self.assertGreater(d.count, 0)
        finally:
            flow.close()


if __name__ == "__main__":
    unittest.main()
