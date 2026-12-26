"""受限 SQL 执行器（模型可写查询，但碰不到写操作）。

借鉴 DeepAnalyze 的"模型写 SQL、代码执行"思路，但按本项目的「有界自主」约束
收紧到只读：

    1. 只允许 SELECT / WITH ... SELECT，不允许 INSERT/UPDATE/DELETE/DROP/PRAGMA/ATTACH；
    2. 表名白名单——只能查登记过的表，未登记直接拒绝；
    3. 强制 LIMIT（可配置上限），避免模型跑出全表扫描拖垮本地库；
    4. 单条语句——用 sqlite3 的 authorizer 回调在执行层面拦写操作，
       不靠字符串关键字匹配（关键字匹配能被注释/嵌套绕过）；
    5. 只读连接——物理上以 mode=ro 打开，写操作在 SQLite 层就失败。

这样既满足「算子算数、模型定性」（模型写查询、数字由代码取出），
又不破坏「只读、不执行任意代码」的边界。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List

from db import dialect as _dialect

# 允许模型查询的表（表名 → 说明）。未登记的表一律拒绝。
# 只登记实际存在的 3NF 物理表；已删除的表/视图不再出现在白名单。
ALLOWED_TABLES: Dict[str, str] = {
    # 内部库：法规与溯源
    "source_doc": "溯源文书",
    "law_registry": "法规登记表",
    "law_version": "法规版本（含法规库映射）",
    "law_chapter": "法规章节",
    "law_article": "法规条文",
    # 内部库：案例及其从表
    "case_record": "案例主表",
    "case_transaction": "案例流水明细",
    "case_metric": "案例财务指标",
    "case_evidence": "案例证据",
    "case_violation": "案例违规定性",
    "case_violation_article": "定性引用的法条",
    "case_sanction": "案例处罚",
    "case_topic": "案例主题关联",
    "topic_registry": "主题词表",
    "tag_value": "标签受控词表",
    "entity_tag": "标签标注",
    # 客户库：通用明细 + 甲方三张业务表
    "dwd_transaction": "客户账凭证明细",
    "budget_item": "预算条目（按预算下达主体归属）",
    "budget_usage": "预算使用明细（凭证级）",
    "issue_log": "问题流水（按问题类型分 sheet，含当年/现行口径）",
}

MAX_ROWS = 200          # 强制 LIMIT 上限
MAX_SQL_LEN = 4000      # SQL 长度上限，防止超长注入式构造

# 只允许出现在语句开头的关键字
_ALLOWED_START = ("select", "with")

# 明确禁止的关键字（出现在任何位置都拒绝，作为第一道过滤）
_FORBIDDEN = (
    "insert", "update", "delete", "drop", "alter", "create", "replace",
    "attach", "detach", "pragma", "vacuum", "reindex", "truncate", "grant",
    "begin", "commit", "rollback", "savepoint", "load_extension",
)

_TABLE_REF_RE = re.compile(
    r"\b(?:from|join)\s+[\"'`\[]?([A-Za-z_][A-Za-z0-9_]*)[\"'`\]]?",
    re.IGNORECASE,
)

# WITH 子句里定义的 CTE 名称（如 WITH x AS (...) SELECT ... FROM x）
_CTE_NAME_RE = re.compile(r"(?:\bwith\b|,)\s*([A-Za-z_][A-Za-z0-9_]*)\s+as\s*\(", re.IGNORECASE)


class SqlRejected(RuntimeError):
    """SQL 未通过安全检查。"""


@dataclass
class SqlResult:
    ok: bool
    columns: List[str]
    rows: List[Dict[str, Any]]
    sql: str
    error: str = ""
    truncated: bool = False


def _strip_comments(sql: str) -> str:
    """去掉行注释与块注释，避免注释里藏关键字绕过检查。"""
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql


def check_sql(sql: str, allowed_tables: Dict[str, str] | None = None,
              dialect_name: str = "sqlite") -> str:
    """静态检查 SQL 是否合规；不合规则抛 SqlRejected，返回规范化后的 SQL。

    这一层是快速失败；SQLite 真正的强制在 execute_sql 的 authorizer 回调里，
    Oracle/达梦则依赖只读事务 + 账号最小权限。
    """
    tables = allowed_tables if allowed_tables is not None else ALLOWED_TABLES
    if not sql or not sql.strip():
        raise SqlRejected("SQL 为空")
    if len(sql) > MAX_SQL_LEN:
        raise SqlRejected(f"SQL 过长（>{MAX_SQL_LEN} 字符）")

    clean = _strip_comments(sql).strip()
    lowered = clean.lower()
    if not lowered.startswith(_ALLOWED_START):
        raise SqlRejected("只允许 SELECT 或 WITH 开头的只读查询")

    body = clean.rstrip().rstrip(";")
    if ";" in body:
        raise SqlRejected("不允许一次执行多条语句")

    for kw in _FORBIDDEN:
        if re.search(rf"\b{kw}\b", lowered):
            raise SqlRejected(f"SQL 含被禁止的关键字：{kw.upper()}")

    allowed_lower = {k.lower() for k in tables}
    cte_names = {m.group(1).lower() for m in _CTE_NAME_RE.finditer(clean)}
    used = {t for t in _TABLE_REF_RE.findall(clean) if t.lower() not in cte_names}
    unknown = {t for t in used if t.lower() not in allowed_lower}
    if unknown:
        raise SqlRejected(f"查询了未登记的表：{'、'.join(sorted(unknown))}")

    return _dialect.get(dialect_name).enforce_limit(body, MAX_ROWS)


def _make_authorizer(conn: sqlite3.Connection) -> None:
    """在 SQLite 执行层拦截写操作与越权表访问。"""

    allowed_lower = {k.lower() for k in ALLOWED_TABLES}

    def authorizer(action: int, arg1: Any, arg2: Any, dbname: Any, trigger: Any) -> int:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            table = (arg1 or "").lower()
            # JSON 视图依赖 SQLite 表值函数，放行其虚拟表读操作。
            if table in ("json_each", "json_tree") or table.startswith("json_"):
                return sqlite3.SQLITE_OK
            if table and table not in allowed_lower:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            # 允许常用只读函数；禁止 load_extension 之类
            name = (arg2 or "").lower()
            if name in ("load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        # 其余一律拒绝：INSERT/UPDATE/DELETE/DDL/TRANSACTION 等
        return sqlite3.SQLITE_DENY

    conn.set_authorizer(authorizer)


def execute_sql(conn: Any, sql: str,
                allowed_tables: Dict[str, str] | None = None,
                dialect_name: str | None = None) -> SqlResult:
    """执行受检 SQL，返回结构化结果。连接须为只读。

    SQLite 额外装 authorizer 在执行层拦截写操作；Oracle/达梦依赖只读事务 +
    静态白名单检查（数据库账号也必须只授 SELECT）。
    """
    dia = _dialect.get(dialect_name) if dialect_name else _dialect.from_connection(conn)
    try:
        checked = check_sql(sql, allowed_tables, dia.name)
    except SqlRejected as exc:
        return SqlResult(False, [], [], sql, error=str(exc))

    if dia.name == "sqlite":
        _make_authorizer(conn)
    try:
        cur = conn.execute(checked)
        columns = [d[0] for d in (cur.description or [])]
        rows = [dict(zip(columns, r)) for r in cur.fetchmany(MAX_ROWS + 1)]
        truncated = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
        return SqlResult(True, columns, rows, checked, truncated=truncated)
    except Exception as exc:  # noqa: BLE001 - DBAPI 异常类型因驱动而异
        return SqlResult(False, [], [], checked, error=f"{type(exc).__name__}: {exc}")
    finally:
        if dia.name == "sqlite":
            conn.set_authorizer(None)


# 内部库里所有"案例相关表"。这些表的数据都归属于某条 case_record，
# 必须随案件主体一起隔离，否则用户把 SQL 从主表改查从表就能绕过隔离。
# 值 = 该表回连可见案例的方式：
#   "case_id"        —— 直接有 case_id 列
#   "violation_id"   —— case_violation_article，经 case_violation 回连
#   "target_id"      —— entity_tag 多态外键，仅 target_type='case' 时是 case_id
_CASE_SCOPED_TABLES = {
    "case_record": "owner",
    "case_violation_article": "violation_id",
    "entity_tag": "target_id",
    "case_transaction": "case_id",
    "case_metric": "case_id",
    "case_evidence": "case_id",
    "case_violation": "case_id",
    "case_sanction": "case_id",
    "case_topic": "case_id",
}

# 按表名长度降序，避免 case_violation 先于 case_violation_article 匹配。
_SCOPED_TABLE_RE = re.compile(
    r"\b(" + "|".join(sorted(_CASE_SCOPED_TABLES, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

# 客户库需按 entity_name 隔离的物理表。
# budget_item 同样按主体隔离：每条预算下达给哪家公司就归哪家公司，
# 跨公司 JOIN 时两侧都收敛到同一主体，预算编号关联不会串。
_CLIENT_SCOPED_TABLES = ("dwd_transaction", "budget_item", "budget_usage", "issue_log")
_CLIENT_FROM_RE = re.compile(
    r"\b(from|join)\s+(" +
    "|".join(sorted(_CLIENT_SCOPED_TABLES, key=len, reverse=True)) +
    r")\b",
    re.IGNORECASE,
)


def scope_sql(sql: str, account: str, owner: str) -> str:
    """执行前注入主体隔离，返回改写后的 SQL。owner 为空表示不隔离（管理视角）。

    - client（客户账）：把**所有主体私有表**的 FROM/JOIN 引用换成只暴露
      绑定主体的子查询；用户 SQL 里即便写了别家 WHERE 也覆盖不了。
      四张客户表全部按主体隔离：预算条目按下达主体归属，凭证与问题流水按
      使用/涉及主体归属，跨公司 JOIN 时两侧收敛到同一主体不会串。
      owner 为空时抛 ValueError。
    - internal（内部库）：把**所有案例相关表**的引用都换成只暴露
      「公开案例（owner_entity=''）+ 本主体私有案例」的子查询。
      不只改 case_record 主表——case_violation/case_sanction 等从表若直查，
      同样会泄露别家主体的定性、处罚与证据，必须一并隔离。
    """
    body = (sql or "").strip().rstrip(";")
    if account == "client":
        if not owner:
            raise ValueError("未绑定被审计主体，禁止查询客户账")
        safe = owner.replace("'", "''")

        def _client_rewrite(match: "re.Match[str]") -> str:
            kw, table = match.group(1), match.group(2).lower()
            return f"{kw} (SELECT * FROM {table} WHERE entity_name = '{safe}')"

        return _CLIENT_FROM_RE.sub(_client_rewrite, body)
    if account == "internal" and owner:
        safe = owner.replace("'", "''")
        visible = (f"SELECT id FROM case_record "
                   f"WHERE owner_entity = '' OR owner_entity = '{safe}'")

        def _rewrite(match: "re.Match[str]") -> str:
            table = match.group(1).lower()
            link = _CASE_SCOPED_TABLES[table]
            if link == "owner":  # 主表本身
                return (f"(SELECT * FROM case_record "
                        f"WHERE owner_entity = '' OR owner_entity = '{safe}')")
            if link == "violation_id":  # 定性法条表，经 case_violation 回连
                return (f"(SELECT * FROM case_violation_article "
                        f"WHERE violation_id IN (SELECT id FROM case_violation "
                        f"WHERE case_id IN ({visible})))")
            if link == "target_id":  # 多态外键：case 类标注必须在可见案例内
                return (f"(SELECT * FROM entity_tag "
                        f"WHERE target_type <> 'case' OR target_id IN ({visible}))")
            return f"(SELECT * FROM {table} WHERE case_id IN ({visible}))"

        return _SCOPED_TABLE_RE.sub(_rewrite, body)
    return body


def schema_hint(tables: Iterable[str] | None = None) -> str:
    """给模型看的表结构说明（表名与含义），避免它凭空猜列名。"""
    names = list(tables) if tables is not None else list(ALLOWED_TABLES)
    lines = []
    for name in names:
        if name in ALLOWED_TABLES:
            lines.append(f"- {name}（{ALLOWED_TABLES[name]}）")
    return "\n".join(lines)
