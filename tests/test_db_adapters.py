"""存储适配层单测：Oracle/达梦方言与驱动注册（不依赖真实数据库实例）。

覆盖：
    - 占位符转换、LIMIT → FETCH FIRST、行数上限收紧
    - 元数据查询 SQL 走 USER_TAB_COLUMNS，列结构下标正确
    - 只读事务初始化、表存在检查、DDL(LOB) 读取
    - 驱动注册表含 sqlite/oracle/dameng；缺驱动时给可操作提示
    - 受限执行器在非 SQLite 方言下不装 authorizer
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import config as cfg_mod  # noqa: E402
from db import dialect as dia_mod  # noqa: E402
from agent.sql_tool import check_sql, execute_sql  # noqa: E402


class FakeCursor:
    def __init__(self, rows, description=None):
        self._rows = list(rows)
        self.description = description or [("x",)]
        self.fetched = None

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchmany(self, n):
        self.fetched = n
        return self._rows[:n]


class FakeConn:
    """只记录 SQL，不连库；用于验证方言是否发出正确语句。"""

    def __init__(self, module="oracledb", results=None):
        self.calls = []
        self.results = results or {}
        self.__class__ = type(
            "FakeConnTyped", (FakeConn,), {"__module__": module})
        self.audit_dialect = None

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        rows = self.results.get(sql, [])
        return FakeCursor(rows)

    def set_authorizer(self, cb):
        raise AssertionError("非 SQLite 连接不应安装 authorizer")


class DialectTest(unittest.TestCase):
    def test_oracle_and_dameng_registered(self):
        self.assertEqual(dia_mod.get("oracle").name, "oracle")
        self.assertEqual(dia_mod.get("dameng").name, "dameng")
        self.assertEqual(dia_mod.get("sqlite").name, "sqlite")

    def test_placeholder_bind_skips_string_literals(self):
        sql = "SELECT * FROM t WHERE a=? AND note='?' AND b=?"
        self.assertEqual(
            dia_mod.ORACLE.bind(sql),
            "SELECT * FROM t WHERE a=:1 AND note='?' AND b=:2")

    def test_dameng_uses_named_placeholder(self):
        # 达梦 dmPython 同时接受 ? 与 :n，这里与 Oracle 统一走 :n
        self.assertEqual(
            dia_mod.DAMENG.bind("SELECT * FROM t WHERE a=?"),
            "SELECT * FROM t WHERE a=:1")

    def test_limit_rewrite(self):
        self.assertEqual(
            dia_mod.ORACLE.enforce_limit("SELECT * FROM t", 200),
            "SELECT * FROM t FETCH FIRST 200 ROWS ONLY")
        self.assertEqual(
            dia_mod.SQLITE.enforce_limit("SELECT * FROM t", 200),
            "SELECT * FROM t LIMIT 200")

    def test_existing_limit_converted_and_capped(self):
        self.assertEqual(
            dia_mod.ORACLE.enforce_limit("SELECT * FROM t LIMIT 500", 200),
            "SELECT * FROM t FETCH FIRST 200 ROWS ONLY")
        self.assertEqual(
            dia_mod.ORACLE.enforce_limit("SELECT * FROM t LIMIT 5", 200),
            "SELECT * FROM t FETCH FIRST 5 ROWS ONLY")

    def test_fetch_first_capped(self):
        self.assertEqual(
            dia_mod.DAMENG.enforce_limit(
                "SELECT * FROM t FETCH FIRST 999 ROWS ONLY", 200),
            "SELECT * FROM t FETCH FIRST 200 ROWS ONLY")

    def test_oracle_metadata_sql(self):
        self.assertIn("user_tab_columns", dia_mod.ORACLE.table_columns_sql)
        self.assertIn("user_constraints", dia_mod.ORACLE.table_columns_sql)
        self.assertIn("user_tables", dia_mod.ORACLE.list_tables_sql)
        self.assertIn("user_objects", dia_mod.ORACLE.table_exists_sql)

    def test_oracle_column_indexes(self):
        conn = FakeConn(results={
            dia_mod.ORACLE.table_columns_sql.format(table="case_record"): [
                ("ID", "NUMBER", 1, 1), ("TITLE", "VARCHAR2", 0, 0),
            ]})
        cols = dia_mod.ORACLE.columns(conn, "case_record")
        self.assertEqual(cols[0], {"name": "ID", "type": "NUMBER",
                                   "notnull": True, "pk": True})
        self.assertEqual(cols[1]["name"], "TITLE")

    def test_table_exists_binds_placeholder(self):
        conn = FakeConn()
        dia_mod.ORACLE.table_exists(conn, "case_record")
        sql, params = conn.calls[0]
        self.assertIn(":1", sql)
        self.assertEqual(params, ("case_record",))

    def test_table_ddl_reads_lob(self):
        class LOB:
            def read(self):
                return "CREATE TABLE T (ID NUMBER)"

        conn = FakeConn(results={
            dia_mod.ORACLE.bind(dia_mod.ORACLE.ddl_sql): [(LOB(),)]})
        self.assertEqual(dia_mod.ORACLE.table_ddl(conn, "T"),
                         "CREATE TABLE T (ID NUMBER)")

    def test_from_connection_by_module(self):
        self.assertEqual(dia_mod.from_connection(FakeConn("oracledb")).name, "oracle")
        self.assertEqual(dia_mod.from_connection(FakeConn("dmPython")).name, "dameng")
        self.assertEqual(dia_mod.from_connection(FakeConn("cx_Oracle")).name, "oracle")


class ConfigTest(unittest.TestCase):
    def test_registry_contains_all_drivers(self):
        self.assertEqual(set(cfg_mod._DRIVERS), {"sqlite", "oracle", "dameng"})

    def test_dsn_format(self):
        cfg = {"driver": "oracle", "host": "db.example.com", "port": "1521",
               "service_name": "ORCL", "database": "audit"}
        self.assertEqual(cfg_mod._dsn(cfg), "db.example.com:1521/ORCL")

    def test_missing_driver_hint(self):
        import importlib.util
        # 驱动已安装时，连接层应能走到真实连接尝试（无实例会报连接/DNS 错误），
        # 而不是报"驱动未安装"；未安装时才应给出明确的安装提示。
        for connect_fn, module, hint, cfg in (
            (cfg_mod._oracle_connect, "oracledb", "python-oracledb",
             {"host": "h", "port": "1521", "database": "X", "user": "u", "password": "p"}),
            (cfg_mod._dameng_connect, "dmPython", "dmPython",
             {"host": "h", "port": "5236", "database": "D", "user": "u", "password": "p"}),
        ):
            installed = importlib.util.find_spec(module) is not None
            with self.assertRaises(Exception) as ctx:
                connect_fn(cfg, True)
            msg = str(ctx.exception)
            if installed:
                self.assertNotIn(hint + " 驱动未安装", msg)
                self.assertNotIn("驱动未安装。请", msg)
            else:
                self.assertIn(hint, msg)

    def test_describe_hides_password(self):
        d = cfg_mod.describe()
        for name in ("internal", "client"):
            self.assertNotIn("password", d[name])
            self.assertIn("driver", d[name])


class ExecutorTest(unittest.TestCase):
    def test_check_sql_oracle_emits_fetch_first(self):
        out = check_sql("SELECT * FROM case_record", dialect_name="oracle")
        self.assertIn("FETCH FIRST 200 ROWS ONLY", out)
        self.assertNotIn("LIMIT", out)

    def test_execute_sql_no_authorizer_on_oracle(self):
        conn = FakeConn(results={"SELECT * FROM case_record FETCH FIRST 200 ROWS ONLY": [
            ("RCA01",)]})
        res = execute_sql(conn, "SELECT * FROM case_record", dialect_name="oracle")
        self.assertTrue(res.ok)
        self.assertEqual(res.rows, [{"x": "RCA01"}])

    def test_execute_sql_rejects_unsafe_on_oracle(self):
        conn = FakeConn()
        res = execute_sql(conn, "DELETE FROM case_record", dialect_name="oracle")
        self.assertFalse(res.ok)
        self.assertIn("只读", res.error)
        self.assertEqual(conn.calls, [])


if __name__ == "__main__":
    unittest.main()
