"""数据库方言适配层。

当前实现是 SQLite；切 MySQL / Oracle / 国产库时，方言差异集中在这里，
业务代码（cases / firm / client / agent 的查询层）不用改。

收敛的差异点：
    1. 全表清单查询——SQLite 是 sqlite_master，MySQL 是 information_schema，
       Oracle 是 all_tables / user_tables；
    2. 列结构查询——SQLite 是 PRAGMA table_info，其余走 information_schema；
    3. 全文检索——SQLite 用 FTS5 的 MATCH，Oracle 用 CONTAINS，MySQL 用 MATCH ... AGAINST；
    4. 占位符——业务 SQL 统一写 ?，由各方言适配层转换；
    5. 只读连接初始化语句、排序字段（SQLite 的 rowid，标准的 ORDER BY 列名）。

接入新驱动时：注册一个 DialectImpl，并把它挂到 db/config.py 的 _DRIVERS。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class DialectImpl:
    """一个具体数据库的方言实现。"""

    name: str
    placeholder: str = "?"                    # 业务 SQL 统一用 ?
    readonly_init: str = "PRAGMA query_only = ON"
    list_tables_sql: str = (
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")
    table_columns_sql: str = "PRAGMA table_info({table})"
    fts_match_sql: str = "SELECT {cols} FROM {fts} WHERE {fts} MATCH ? ORDER BY rank LIMIT ?"
    supports_fts: bool = True
    rowid_alias: str = "rowid"
    # Oracle/达梦：列元数据字段下标（SQLite 是 cid/name/type/notnull/dflt/pk）
    col_name_idx: int = 1
    col_type_idx: int = 2
    col_notnull_idx: int = 3
    col_pk_idx: int = 5
    table_exists_sql: str = (
        "SELECT 1 FROM sqlite_master WHERE name=? AND type IN ('table','view')")
    ddl_sql: str = (
        "SELECT sql FROM sqlite_master WHERE type IN ('table','view') AND name=?")

    def columns(self, conn: Any, table: str) -> List[Dict[str, Any]]:
        """返回表的列结构 [{name, type, notnull, pk}, ...]。"""
        sql = self.table_columns_sql.format(table=table)
        rows = conn.execute(sql).fetchall()
        out = []
        for r in rows:
            try:
                item = {
                    "name": r[self.col_name_idx],
                    "type": r[self.col_type_idx],
                    "notnull": bool(r[self.col_notnull_idx]),
                    "pk": bool(r[self.col_pk_idx]),
                }
                if item["name"] is not None:
                    out.append(item)
            except (IndexError, TypeError, KeyError):
                continue
        return out

    def list_tables(self, conn: Any) -> List[str]:
        return [r[0] for r in conn.execute(self.list_tables_sql)]

    def table_exists(self, conn: Any, table: str) -> bool:
        sql = self.bind(self.table_exists_sql)
        return conn.execute(sql, (table,)).fetchone() is not None

    def table_ddl(self, conn: Any, table: str) -> str:
        row = conn.execute(self.bind(self.ddl_sql), (table,)).fetchone()
        if row is None:
            return ""
        # SQLite 是字符串；Oracle/达梦用 DBMS_METADATA 返回 CLOB，需要 read()
        val = row[0]
        if hasattr(val, "read"):
            try:
                val = val.read()
            except Exception:  # noqa: BLE001 - LOB 读取失败则留空
                return ""
        return str(val or "")

    def bind(self, sql: str) -> str:
        """把业务 SQL 的 ? 占位符转成本方言的形式。"""
        if self.placeholder == "?":
            return sql
        # Oracle 用 :1 :2 序号占位符（达梦 dmPython 同样接受 ?，故 DAMENG 保持 ?）
        out = []
        n = 0
        in_literal = False
        for ch in sql:
            if ch == "'":
                in_literal = not in_literal
            if ch == "?" and not in_literal:
                n += 1
                out.append(f":{n}")
            else:
                out.append(ch)
        return "".join(out)

    def enforce_limit(self, sql: str, max_rows: int) -> str:
        """给 SQL 加/收紧行数上限。SQLite 用 LIMIT，Oracle/达梦用 FETCH FIRST。"""
        body = sql.strip().rstrip(";")
        m = re.search(r"\blimit\s+(\d+)", body, re.IGNORECASE)
        if m:
            if int(m.group(1)) <= max_rows:
                if self.name == "sqlite":
                    return body
                # Oracle/达梦：LIMIT 不是标准语法，转成 FETCH FIRST
                return re.sub(r"\blimit\s+\d+", f"FETCH FIRST {int(m.group(1))} ROWS ONLY",
                              body, flags=re.IGNORECASE)
            if self.name == "sqlite":
                return re.sub(r"\blimit\s+\d+", f"LIMIT {max_rows}", body,
                              flags=re.IGNORECASE)
            return re.sub(r"\blimit\s+\d+", f"FETCH FIRST {max_rows} ROWS ONLY", body,
                          flags=re.IGNORECASE)
        if re.search(r"\bfetch\s+first\s+\d+\s+rows\s+only", body, re.IGNORECASE):
            mm = re.search(r"\bfetch\s+first\s+(\d+)\s+rows\s+only", body, re.IGNORECASE)
            if int(mm.group(1)) <= max_rows:
                return body
            return re.sub(r"\bfetch\s+first\s+\d+\s+rows\s+only",
                          f"FETCH FIRST {max_rows} ROWS ONLY", body, flags=re.IGNORECASE)
        return f"{body} LIMIT {max_rows}" if self.name == "sqlite" else \
               f"{body} FETCH FIRST {max_rows} ROWS ONLY"


SQLITE = DialectImpl("sqlite")

# Oracle 与达梦（DM8）共享同一套 SQL 方言：数据字典用 USER_TAB_COLUMNS，
# 列元数据返回 (name, type, notnull, pk) 四列，占位符 :n，只读用 SET TRANSACTION READ ONLY。
# 达梦的 PL/SQL 兼容模式与 Oracle 一致，差异在驱动侧（dmPython 接受 ? 与 :n，
# 这里统一用 :n 与业务 SQL 转换保持一致）。
_ORACLE_META_COMMON = dict(
    placeholder=":1",
    readonly_init="SET TRANSACTION READ ONLY",
    list_tables_sql="SELECT table_name FROM user_tables ORDER BY table_name",
    table_columns_sql=(
        "SELECT c.column_name, c.data_type, "
        "CASE WHEN c.nullable='N' THEN 1 ELSE 0 END, "
        "CASE WHEN p.column_name IS NOT NULL THEN 1 ELSE 0 END "
        "FROM user_tab_columns c "
        "LEFT JOIN (SELECT cc.column_name, cc.table_name FROM user_constraints k "
        "JOIN user_cons_columns cc ON k.constraint_name=cc.constraint_name "
        "WHERE k.constraint_type='P') p "
        "ON p.column_name=c.column_name AND p.table_name=c.table_name "
        "WHERE c.table_name='{table}' ORDER BY c.column_id"),
    col_name_idx=0,
    col_type_idx=1,
    col_notnull_idx=2,
    col_pk_idx=3,
    table_exists_sql=(
        "SELECT 1 FROM user_objects "
        "WHERE object_name=? AND object_type IN ('TABLE','VIEW')"),
    ddl_sql="SELECT DBMS_METADATA.GET_DDL('TABLE', ?) FROM DUAL",
    fts_match_sql="SELECT {cols} FROM {fts} WHERE CONTAINS({col}, ?) > 0 ORDER BY SCORE(1) DESC",
    supports_fts=False,   # Oracle Text / 达梦全文索引需单独配置，默认不假设可用
    rowid_alias="ROWID",
)

ORACLE = DialectImpl("oracle", **_ORACLE_META_COMMON)
DAMENG = DialectImpl("dameng", **_ORACLE_META_COMMON)

_DIALECTS: Dict[str, DialectImpl] = {
    "sqlite": SQLITE,
    "oracle": ORACLE,
    "dameng": DAMENG,
}


def get(name: str) -> DialectImpl:
    """按驱动名取方言实现。"""
    if name not in _DIALECTS:
        raise NotImplementedError(f"方言 {name!r} 尚未实现")
    return _DIALECTS[name]


def register(impl: DialectImpl) -> None:
    """注册新方言（接新数据库时调用）。"""
    _DIALECTS[impl.name] = impl


def from_connection(conn: Any) -> DialectImpl:
    """从连接对象推断方言：按驱动所属模块判断，覆盖 SQLite/Oracle/达梦。"""
    if isinstance(conn, sqlite3.Connection):
        return SQLITE
    module = type(conn).__module__.split(".")[0].lower()
    if module in ("oracledb", "cx_oracle"):
        return ORACLE
    if module in ("dmpython", "dmpython"):  # dmPython 的模块名可能大小写不定
        return DAMENG
    # 显式声明过方言的连接包装器也支持
    declared = getattr(conn, "audit_dialect", None)
    if declared in _DIALECTS:
        return _DIALECTS[declared]
    raise NotImplementedError(
        f"无法识别连接类型 {type(conn).__module__}.{type(conn).__name__} 的方言；"
        f"请在 db/dialect.py 注册对应实现，或在连接对象上设置 audit_dialect 属性。")
