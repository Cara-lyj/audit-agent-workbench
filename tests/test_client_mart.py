"""业务库（DWD 单层）测试：用临时库，绝不往真实业务库或案例库写数据。"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from client import build_db, ingest  # noqa: E402
from client.query import MartQuery  # noqa: E402
from db.config import db_path as _db_path  # noqa: E402


class MartTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "mart.db"
        sql = build_db.SCHEMA_PATH.read_text(encoding="utf-8")
        build_db.check_schema(sql)
        conn = sqlite3.connect(self.db)
        conn.executescript(sql)
        conn.close()
        self.q = MartQuery(self.db)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _batch(self, rows, batch_id="B01"):
        return ingest.ingest(self.db, batch_id, "用友-U8", "凭证.json", rows)

    def test_only_dwd_layer(self) -> None:
        self.assertEqual(self.q.layers(), ["DWD"])
        conn = sqlite3.connect(self.db)
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        conn.close()
        self.assertEqual(set(names),
                         {"dwd_transaction", "budget_item", "budget_usage", "issue_log"},
                         names)

    def test_ingest_keeps_raw_and_cleans_amount(self) -> None:
        rows = [
            {"公司": "甲公司", "期间": "2026/3", "业务日期": "2026/3/5",
             "科目": "银行存款", "金额": "1,234.56", "凭证号": "P-001", "对方单位": "乙公司"},
            {"公司": "甲公司", "期间": "2026-03", "金额": "(500.00)", "科目": "管理费用"},
        ]
        report = self._batch(rows)
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["ok"], 2)

        txns = self.q.transactions()
        self.assertEqual(len(txns), 2)
        first = next(t for t in txns if t["voucher_no"] == "P-001")
        self.assertEqual(first["period"], "2026-03")
        self.assertEqual(first["biz_date"], "2026-03-05")
        self.assertEqual(first["amount_yuan"], 1234.56)
        neg = next(t for t in txns if t["voucher_no"] == "")
        self.assertEqual(neg["amount_yuan"], -500.0)

    def test_amount_query_only_dwd(self) -> None:
        self._batch([
            {"公司": "甲公司", "期间": "2026-01", "科目": "银行存款", "金额": "100000"},
            {"公司": "甲公司", "期间": "2026-02", "科目": "银行存款", "金额": "200000"},
            {"公司": "乙公司", "期间": "2026-02", "科目": "银行存款", "金额": "9000000"},
        ])
        hits = self.q.amount(entity_name="甲", period_from="2026-01", period_to="2026-02",
                             min_amount=150000.0)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["amount_yuan"], 200000.0)
        self.assertEqual(self.q.amount_sum(entity_name="甲"), 300000.0)

    def test_bad_amount_flagged_in_dwd(self) -> None:
        self._batch([
            {"公司": "甲公司", "期间": "2026-03", "金额": "无法解析"},
            {"期间": "2026-03", "金额": "100"},
        ])
        flagged = self.q.transactions(quality="amount_missing")
        self.assertEqual(len(flagged), 1)
        missing = self.q.transactions(quality="field_missing")
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["entity_name"], "")
        self.assertEqual(missing[0]["amount_yuan"], 100.0)

    def test_trace_dwd_back_to_raw(self) -> None:
        raw = {"公司": "甲公司", "期间": "2026-03", "金额": "888", "自定义列": "保留值"}
        self._batch([raw])
        txn = self.q.transactions()[0]
        trace = self.q.trace_to_raw(txn["id"])
        self.assertIsNotNone(trace)
        self.assertEqual(trace["source_system"], "用友-U8")
        self.assertEqual(trace["payload"]["自定义列"], "保留值")

    def test_duplicate_batch_rejected_and_atomic(self) -> None:
        self._batch([{"公司": "甲", "金额": "1"}], "DUP")
        with self.assertRaises(ValueError):
            self._batch([{"公司": "乙", "金额": "2"}], "DUP")
        self.assertEqual(len(self.q.transactions()), 1)

    def test_build_db_check_only_ignores_dws_ads(self) -> None:
        bad = Path(self.tmp.name) / "bad.sql"
        bad.write_text("CREATE TABLE dws_summary(x TEXT);", encoding="utf-8")
        with self.assertRaises(ValueError):
            build_db.check_schema(bad.read_text(encoding="utf-8"))


    def test_budget_detect_over_and_no_budget(self) -> None:
        """预算检测：同主体+科目+期间，超支与跨预算两类异常都要检出。"""
        self._batch([
            {"公司": "甲公司", "期间": "2026-03", "科目": "差旅费", "金额": "10",
             "业务类型": "预算"},
            {"公司": "甲公司", "期间": "2026-03", "科目": "差旅费", "金额": "15",
             "业务类型": "报销", "凭证号": "记-001"},
            {"公司": "甲公司", "期间": "2026-03", "科目": "办公费", "金额": "8",
             "业务类型": "报销", "凭证号": "记-002"},  # 无对应预算 → 跨预算
            {"公司": "甲公司", "期间": "2026-03", "科目": "交通费", "金额": "5",
             "业务类型": "预算"},  # 只有预算没报销 → 不算异常
        ])
        hits = {(h["account"], h["anomaly"]): h for h in self.q.budget_detect()}
        self.assertIn(("差旅费", "over_budget"), hits)
        self.assertAlmostEqual(hits[("差旅费", "over_budget")]["over_amount"], 5.0)
        self.assertIn(("办公费", "no_budget"), hits)
        self.assertNotIn(("交通费", "no_budget"), hits)
        # 过滤条件生效
        self.assertEqual([], self.q.budget_detect(period="2026-01"))

    def test_budget_detect_empty_db(self) -> None:
        self.assertEqual([], self.q.budget_detect())


class BudgetDetectFromBudgetTablesTest(unittest.TestCase):
    """预算异常从「预算条目 + 凭证明细」复算（与问题流水同源），并强制主体隔离。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.available = _db_path("client").exists()
        if not cls.available:
            return
        conn = sqlite3.connect(_db_path("client"))
        n = conn.execute("SELECT COUNT(*) FROM budget_item").fetchone()[0]
        conn.close()
        cls.available = bool(n)

    def setUp(self) -> None:
        if not self.available:
            self.skipTest("客户库尚未导入三张 Excel")
        self.q = MartQuery(_db_path("client"))

    def test_detects_three_anomaly_kinds(self) -> None:
        hits = self.q.budget_detect(owner_entity="第一工程公司")
        kinds = {h["anomaly"] for h in hits}
        self.assertEqual(kinds, {"over_budget", "cross_account", "no_budget"})
        # 4 年各一条超预算
        self.assertEqual(sum(1 for h in hits if h["anomaly"] == "over_budget"), 4)

    def test_over_budget_amount_is_recomputable(self) -> None:
        for h in self.q.budget_detect(owner_entity="第一工程公司"):
            if h["anomaly"] != "over_budget":
                continue
            self.assertGreater(h["actual"], h["budget"])
            self.assertAlmostEqual(h["over_amount"], h["actual"] - h["budget"], places=2)

    def test_bound_entity_overrides_caller_entity(self) -> None:
        """模型传别家公司的名字，也只能看到绑定主体的数据。"""
        hits = self.q.budget_detect(entity_name="第二工程公司", owner_entity="第一工程公司")
        self.assertTrue(hits)
        self.assertEqual({h["entity_name"] for h in hits}, {"第一工程公司"})

    def test_period_filter_narrows_results(self) -> None:
        hits = self.q.budget_detect(owner_entity="第一工程公司", period="2022")
        self.assertTrue(hits)
        for h in hits:
            self.assertTrue(str(h["period"]).startswith("2022"), h["period"])


class IsolationTest(unittest.TestCase):
    """业务库与案例库物理隔离：案例库不含 ODS / DWD 表，反之亦然。"""

    def test_case_db_has_no_business_tables(self) -> None:
        case_db = _db_path("internal")
        if not case_db.exists():
            self.skipTest("内部库尚未构建")
        conn = sqlite3.connect(case_db)
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        conn.close()
        self.assertFalse(any(n.startswith("ods_") or n.startswith("dwd_") for n in names))

    def test_business_db_has_no_case_tables(self) -> None:
        mart_db = _db_path("client")
        if not mart_db.exists():
            self.skipTest("客户库尚未构建")
        conn = sqlite3.connect(mart_db)
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        conn.close()
        self.assertFalse(any(n.startswith("case_") or n.startswith("law_") for n in names))


if __name__ == "__main__":
    unittest.main()
