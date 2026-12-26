"""审计业务库（数据集市）查询引擎：只读 DWD 单层。

查询示例：
    MartQuery("db/audit_client.db").amount(
        entity_name="某某科技", period_from="2026-01", period_to="2026-03",
        min_amount=100000.0)

金额查询 SQL 固定查 DWD 层（dwd_transaction）。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
_ROOT = HERE.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from db.config import db_path as _db_path, connect_path as _connect  # noqa: E402
from db import dialect as _dialect  # noqa: E402

DB_PATH = _db_path("client")
MAX_ROWS = 200

# 金额查询：只查 DWD 层，全部条件用绑定参数，不拼接字符串。
AMOUNT_SQL = (
    "SELECT id, entity_name, entity_code, period, biz_date, account, "
    "amount_yuan, amount_raw, biz_type, counterparty, voucher_no, quality_flag "
    "FROM dwd_transaction WHERE 1=1 "
)


class MartQuery:
    def __init__(self, db_path: str | Path = DB_PATH) -> None:
        self.db_path = str(db_path)

    def _open(self) -> sqlite3.Connection:
        return _connect(self.db_path, readonly=True)

    @staticmethod
    def _row(r: sqlite3.Row) -> Dict[str, Any]:
        return dict(r)

    def layers(self) -> List[str]:
        """当前库实际存在的层（按表名推断），单层库恒为 DWD。"""
        conn = self._open()
        try:
            names = _dialect.from_connection(conn).list_tables(conn)
        finally:
            conn.close()
        return ["DWD"] if any(n.startswith("dwd_") for n in names) else []

    def budget_detect(self, entity_name: str = "", period: str = "",
                      account: str = "", owner_entity: str = "") -> List[Dict[str, Any]]:
        """预算异常检测。

        数据源优先用「预算条目 + 预算使用明细」——与问题流水是同一套事实，
        所以每一项异常都能从凭证复算出来，而不是凭空贴的标签：
          over_budget   — 某预算条目累计列支 > 核定额度
          cross_account — 凭证费用科目 ≠ 所挂预算条目的预算科目，且该科目当年另有预算
          no_budget     — 凭证费用科目在该主体当年没有任何预算条目
          unassigned    — 当年该科目有预算，但这笔支出没挂预算编号

        owner_entity 是会话绑定的被审计主体，**只认它**：模型即使传了别家公司的
        名字，也只能看到本主体的数据（客户账主体隔离与 sql_query 保持一致）。
        库中没有预算两张表时，退回 DWD 单层的 biz_type 约定。
        """
        conn = self._open()
        try:
            present = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            has_budget_data = (
                {"budget_item", "budget_usage"} <= present
                and conn.execute("SELECT COUNT(*) FROM budget_item").fetchone()[0]
                and conn.execute("SELECT COUNT(*) FROM budget_usage").fetchone()[0])
            if has_budget_data:
                return self._detect_from_budget_tables(
                    conn, entity_name, period, account, owner_entity)
            return self._detect_from_dwd(conn, entity_name, period, account, owner_entity)
        finally:
            conn.close()

    # -- 从预算条目 + 凭证明细复算 ------------------------------------------------ #

    @staticmethod
    def _entity_clause(col: str, entity_name: str, scope: str,
                       params: List[Any]) -> str:
        """主体过滤：会话绑定主体优先且精确匹配；没有绑定时才用调用方给的模糊条件。"""
        if scope:
            params.append(scope)
            return f" AND {col} = ?"
        if entity_name:
            params.append(f"%{entity_name}%")
            return f" AND {col} LIKE ?"
        return ""

    @staticmethod
    def _detect_from_budget_tables(conn: sqlite3.Connection, entity_name: str,
                                   period: str, account: str,
                                   scope: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []

        # ---- 超预算：累计列支 > 核定额度 ----
        sql = (
            "SELECT b.entity_name, CAST(b.budget_year AS TEXT) AS period, "
            "       b.budget_account AS account, b.id AS budget_no, "
            "       b.amount_yuan AS budget, SUM(u.amount_yuan) AS actual, "
            "       SUM(u.amount_yuan) - b.amount_yuan AS over_amount, "
            "       COUNT(u.id) AS actual_rows "
            "FROM budget_item b JOIN budget_usage u ON u.budget_no = b.id WHERE 1=1"
        )
        params: List[Any] = []
        sql += MartQuery._entity_clause("b.entity_name", entity_name, scope, params)
        if period:
            sql += (" AND (CAST(b.budget_year AS TEXT) = ? "
                    "OR ? LIKE CAST(b.budget_year AS TEXT) || '-%')")
            params += [period, period]
        if account:
            sql += " AND b.budget_account LIKE ?"
            params.append(f"%{account}%")
        sql += (" GROUP BY b.id HAVING SUM(u.amount_yuan) > b.amount_yuan + 0.01 "
                "ORDER BY b.budget_year, b.id")
        for r in conn.execute(sql, params):
            row = MartQuery._row(r)
            row["anomaly"] = "over_budget"
            out.append(row)

        # ---- 跨科目列支 / 无预算支出 / 未挂预算编号 ----
        sql = (
            "SELECT u.entity_name, u.period, u.expense_account AS account, "
            "       u.id AS voucher_no, u.budget_no, u.amount_yuan AS actual, "
            "       b.budget_account AS budget_account, b.amount_yuan AS budget, "
            "       CAST(substr(u.biz_date,1,4) AS INT) AS budget_year, "
            "       (SELECT COUNT(*) FROM budget_item b2 "
            "         WHERE b2.entity_name = u.entity_name "
            "           AND b2.budget_year = CAST(substr(u.biz_date,1,4) AS INT) "
            "           AND b2.budget_account = u.expense_account) AS account_budget_rows "
            "FROM budget_usage u LEFT JOIN budget_item b ON u.budget_no = b.id "
            "WHERE 1=1"
        )
        params = []
        sql += MartQuery._entity_clause("u.entity_name", entity_name, scope, params)
        if period:
            sql += " AND (u.period = ? OR u.period LIKE ? OR ? LIKE u.period || '-%')"
            params += [period, f"{period}%", period]
        if account:
            sql += " AND u.expense_account LIKE ?"
            params.append(f"%{account}%")
        sql += " ORDER BY u.entity_name, u.period, u.id"
        for r in conn.execute(sql, params):
            row = MartQuery._row(r)
            rows_n = row.get("account_budget_rows") or 0
            if rows_n and row.get("budget_account") and \
                    row["account"] != row["budget_account"]:
                row["anomaly"] = "cross_account"
            elif not rows_n:
                row["anomaly"] = "no_budget"
            elif not row.get("budget_no"):
                row["anomaly"] = "unassigned"
            else:
                continue
            row["over_amount"] = row["actual"] if row["anomaly"] == "no_budget" else 0
            row["actual_rows"] = 1
            out.append(row)
        return out

    @staticmethod
    def _detect_from_dwd(conn: sqlite3.Connection, entity_name: str,
                         period: str, account: str,
                         scope: str) -> List[Dict[str, Any]]:
        """旧演示库的回退路径：DWD 单层里 biz_type='预算' 与 '报销' 的老约定。"""
        sql = (
            "SELECT entity_name, period, account, "
            "SUM(CASE WHEN biz_type='预算' THEN amount_yuan ELSE 0 END) AS budget, "
            "SUM(CASE WHEN biz_type='报销' THEN amount_yuan ELSE 0 END) AS actual, "
            "COUNT(DISTINCT CASE WHEN biz_type='预算' THEN id END) AS budget_rows, "
            "COUNT(DISTINCT CASE WHEN biz_type='报销' THEN id END) AS actual_rows "
            "FROM dwd_transaction WHERE 1=1"
        )
        params: List[Any] = []
        sql += MartQuery._entity_clause("entity_name", entity_name, scope, params)
        if period:
            sql += " AND period=?"
            params.append(period)
        if account:
            sql += " AND account LIKE ?"
            params.append(f"%{account}%")
        sql += " GROUP BY entity_name, period, account ORDER BY entity_name, period, account"
        out = []
        for r in conn.execute(sql, params):
            row = MartQuery._row(r)
            budget, actual = row["budget"] or 0, row["actual"] or 0
            if not row["actual_rows"]:
                continue  # 只有预算没有报销，不算异常
            if not row["budget_rows"]:
                row["anomaly"] = "no_budget"
                row["over_amount"] = actual
            elif actual > budget:
                row["anomaly"] = "over_budget"
                row["over_amount"] = actual - budget
            else:
                continue
            out.append(row)
        return out

    def entities(self) -> List[Dict[str, Any]]:
        """客户库可绑定的被审计主体清单（名称 + 编码），供会话选择。"""
        conn = self._open()
        try:
            present = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            parts = []
            for table in ("dwd_transaction", "budget_usage", "issue_log"):
                if table not in present:
                    continue
                code = "entity_code" if table == "dwd_transaction" else "''"
                parts.append(
                    f"SELECT entity_name, {code} AS entity_code, COUNT(*) AS row_count "
                    f"FROM {table} WHERE entity_name != '' GROUP BY entity_name, {code}")
            if not parts:
                return []
            # 同一主体在三张表里可能出现多次（dwd 有信用代码，预算/问题表没有），
            # 必须按主体聚合，否则主体清单会出现重名选项。
            return [self._row(r) for r in conn.execute(
                "SELECT entity_name, MAX(NULLIF(entity_code, '')) AS entity_code, "
                "       SUM(row_count) AS row_count FROM ("
                + " UNION ALL ".join(parts) +
                ") GROUP BY entity_name ORDER BY entity_name")]
        finally:
            conn.close()

    def batches(self) -> List[Dict[str, Any]]:
        """按批次聚合接入记录（来源信息冗余在行上，不设批次表）。"""
        conn = self._open()
        try:
            return [self._row(r) for r in conn.execute(
                "SELECT batch_id, source_system, source_name,"
                "COUNT(*) AS row_count, MIN(cleaned_at) AS received_at "
                "FROM dwd_transaction GROUP BY batch_id ORDER BY received_at DESC")]
        finally:
            conn.close()

    def transactions(self, entity_name: str = "", period: str = "",
                     quality: str = "", limit: int = MAX_ROWS) -> List[Dict[str, Any]]:
        sql, params = AMOUNT_SQL, []
        if entity_name:
            sql += " AND entity_name LIKE ?"
            params.append(f"%{entity_name}%")
        if period:
            sql += " AND period=?"
            params.append(period)
        if quality:
            sql += " AND quality_flag=?"
            params.append(quality)
        sql += " ORDER BY biz_date DESC, id DESC LIMIT ?"
        params.append(limit)
        conn = self._open()
        try:
            return [self._row(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def amount(self, entity_name: str = "", period_from: str = "", period_to: str = "",
               min_amount: float | None = None, max_amount: float | None = None,
               account: str = "", limit: int = MAX_ROWS) -> List[Dict[str, Any]]:
        """金额查询：查 DWD 层，按主体 / 期间 / 金额区间 / 科目过滤。"""
        sql, params = AMOUNT_SQL, []
        if entity_name:
            sql += " AND entity_name LIKE ?"
            params.append(f"%{entity_name}%")
        if period_from:
            sql += " AND period>=?"
            params.append(period_from)
        if period_to:
            sql += " AND period<=?"
            params.append(period_to)
        if min_amount is not None:
            sql += " AND amount_yuan>=?"
            params.append(min_amount)
        if max_amount is not None:
            sql += " AND amount_yuan<=?"
            params.append(max_amount)
        if account:
            sql += " AND account LIKE ?"
            params.append(f"%{account}%")
        sql += " ORDER BY amount_yuan DESC LIMIT ?"
        params.append(limit)
        conn = self._open()
        try:
            return [self._row(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def amount_sum(self, entity_name: str = "", period_from: str = "",
                   period_to: str = "") -> float:
        """金额汇总：只统计 DWD 层成功解析的数值。"""
        sql = "SELECT COALESCE(SUM(amount_yuan),0) FROM dwd_transaction WHERE amount_yuan IS NOT NULL"
        params: List[Any] = []
        if entity_name:
            sql += " AND entity_name LIKE ?"
            params.append(f"%{entity_name}%")
        if period_from:
            sql += " AND period>=?"
            params.append(period_from)
        if period_to:
            sql += " AND period<=?"
            params.append(period_to)
        conn = self._open()
        try:
            return float(conn.execute(sql, params).fetchone()[0])
        finally:
            conn.close()

    def trace_to_raw(self, dwd_id: str) -> Dict[str, Any] | None:
        """从 DWD 记录取回甲方原始行（extra_json._raw），验证清洗可回溯。"""
        conn = self._open()
        try:
            r = conn.execute(
                "SELECT id AS dwd_id, batch_id, source_system, source_name, extra_json "
                "FROM dwd_transaction WHERE id=?", (dwd_id,)).fetchone()
            if not r:
                return None
            result = self._row(r)
            result["payload"] = json.loads(result["extra_json"]).get("_raw", {})
            return result
        finally:
            conn.close()
