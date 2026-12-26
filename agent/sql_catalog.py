"""数据分层字典与可编辑 SQL 目录（检索透明化的服务端事实源）。

设计要点：
    1. 分层是**逻辑视图**，不新建物理表——客户库当前只有 DWD 单层，
       内部库是 3NF 案例/法规库。这里按数仓习惯把真实存在的表归入
       ODS / DWD / DIM / ADS 四层，并如实标注每层"有物理表 / 由查询生成"。
    2. 每个表项的表名、列、DDL 都通过 db.dialect 从真实库读取（SQLite 走 PRAGMA，Oracle/达梦走数据字典），
       不是手写常量——schema 一变，页面自动跟着变。
    3. 本模块只提供事实（约束、白名单表）；SQL 由对话流程的草稿生成器
       按需产出，或用户在 SQL 查询台自行书写——不维护预置模板，
       避免与草稿生成器重复。

绝不伪造不存在的层：ADS 层当前无物理表，明确标注为"查询时生成"。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
import sys  # noqa: E402

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.config import connect_path, db_path  # noqa: E402
from db import dialect as _dialect  # noqa: E402

# 逻辑分层定义：层 → 说明 + 归属表。物理表必须真实存在于对应库。
LAYERS: List[Dict[str, Any]] = [
    {
        "id": "ODS",
        "name": "ODS 贴源层",
        "desc": "原始凭证/原文留存。甲方原始行全文在 extra_json._raw / raw_json；处罚决定书与法规出处在 source_doc。",
        "physical": True,
        "account": "client",
        "tables": ["dwd_transaction", "budget_item", "budget_usage", "issue_log"],
    },
    {
        "id": "DWD",
        "name": "DWD 明细层",
        "desc": "清洗后的明细事实。案例流水、指标、证据、定性、处罚按 3NF 拆为从表；客户账一行一条业务记录。",
        "physical": True,
        "account": "internal",
        "tables": ["case_transaction", "case_metric", "case_evidence", "case_violation",
                   "case_violation_article", "case_sanction", "dwd_transaction",
                   "budget_item", "budget_usage", "issue_log"],
    },
    {
        "id": "DIM",
        "name": "DIM 维度层",
        "desc": "法规版本沿革、章节条文、案例主体、主题与受控标签，供事实表外键引用。",
        "physical": True,
        "account": "internal",
        "tables": ["law_registry", "law_version", "law_chapter", "law_article",
                   "case_record", "topic_registry", "case_topic", "tag_value",
                   "entity_tag", "source_doc"],
    },
    {
        "id": "ADS",
        "name": "ADS 应用层",
        "desc": "面向问题的结果层。当前无独立物理表，由受限 SQL 在查询时实时生成（异常检测、案例命中、标签分布）。",
        "physical": False,
        "account": "",
        "tables": [],
    },
]

# 表 → 账户 + 中文用途（列表来自真实库，这里只补说明）。
TABLE_META: Dict[str, Dict[str, str]] = {
    "source_doc": {"account": "internal", "use": "处罚决定书/法规原文的出处与链接"},
    "law_registry": {"account": "internal", "use": "法规名称与类别登记"},
    "law_version": {"account": "internal", "use": "法规沿革节点：公布/修订/施行/废止"},
    "law_chapter": {"account": "internal", "use": "条文所属章节"},
    "law_article": {"account": "internal", "use": "逐字法规原文（data/laws_raw 唯一事实源）"},
    "case_record": {"account": "internal", "use": "案例主表：主体、决定书、日期、摘要"},
    "case_transaction": {"account": "internal", "use": "案例凭证级流水"},
    "case_metric": {"account": "internal", "use": "案例列报/实际/差异指标"},
    "case_evidence": {"account": "internal", "use": "案例证据及证明事项"},
    "case_violation": {"account": "internal", "use": "违规定性，挂当年适用与现行版本"},
    "case_violation_article": {"account": "internal", "use": "定性引用的具体法条（可挂原文）"},
    "case_sanction": {"account": "internal", "use": "处罚对象、方式、金额、依据"},
    "topic_registry": {"account": "internal", "use": "受控主题词表"},
    "case_topic": {"account": "internal", "use": "案例—主题多对多关联"},
    "tag_value": {"account": "internal", "use": "受控属性标签词表"},
    "entity_tag": {"account": "internal", "use": "案例/法规版本的属性标注"},
    "dwd_transaction": {"account": "client", "use": "客户账凭证明细（含原始行与预算/报销类型）"},
        "budget_item": {"account": "client", "use": "预算条目（按预算下达主体归属，预算编号为主键）"},
    "budget_usage": {"account": "client", "use": "预算使用明细（凭证级，使用单位为主体）"},
    "issue_log": {"account": "client", "use": "问题流水（按问题类型分 sheet，含当年/现行口径与演变）"},
}


def _table_info(conn, name: str) -> Dict[str, Any]:
    dia = _dialect.from_connection(conn)
    cols = dia.columns(conn, name)
    count = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
    return {
        "name": name,
        "columns": cols,
        "ddl": dia.table_ddl(conn, name),
        "rows": count,
    }


def _fetch_tables(names: List[str], conns: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按名单读真实表结构，表不存在时跳过。conns 在调用方复用并负责关闭。"""
    tables: List[Dict[str, Any]] = []
    for tname in names:
        meta = TABLE_META.get(tname, {})
        acct = meta.get("account") or "internal"
        if acct not in conns:
            try:
                conns[acct] = connect_path(db_path(acct), readonly=True)
            except Exception:  # noqa: BLE001 - 库缺失时该组/层留空
                conns[acct] = None
        conn = conns[acct]
        if conn is None:
            continue
        if not _dialect.from_connection(conn).table_exists(conn, tname):
            continue
        info = _table_info(conn, tname)
        info["account"] = acct
        info["use"] = meta.get("use", "")
        tables.append(info)
    return tables


def layers() -> List[Dict[str, Any]]:
    """返回带真实列/DDL/行数的分层视图。表不存在时自动跳过，不报错。

    这是**架构视角**（给想看血缘/分层的人），页面默认展示的是
    business_catalog() 的业务分组；两者底层读同一批物理表。
    """
    conns: Dict[str, Any] = {}
    out: List[Dict[str, Any]] = []
    try:
        for layer in LAYERS:
            out.append({**layer, "tables": _fetch_tables(layer["tables"], conns)})
        return out
    finally:
        for conn in conns.values():
            if conn is not None:
                conn.close()


# 业务分组：页面默认视角。审计员问的是"我能查什么"，不是"第几层"——
# 按用途把 20 张表归成 4 组，分组覆盖全部白名单表（与分层视图同源，只是归类维度不同）。
BUSINESS_GROUPS: List[Dict[str, Any]] = [
    {
        "id": "client",
        "name": "客户账",
        "desc": "甲方凭证明细与预算/使用/问题三张业务表；含原始行全文，问题流水带当年/现行口径对照。",
        "tables": ["dwd_transaction", "budget_item", "budget_usage", "issue_log"],
    },
    {
        "id": "case",
        "name": "案例库",
        "desc": "监管处罚案例按 3NF 拆分：主记录、凭证流水、指标、证据、违规定性、引用法条、处罚结果。",
        "tables": ["case_record", "case_transaction", "case_metric", "case_evidence",
                   "case_violation", "case_violation_article", "case_sanction"],
    },
    {
        "id": "law",
        "name": "法规库",
        "desc": "法规登记、版本沿革、章节、逐字条文；data/laws_raw 是唯一事实源。",
        "tables": ["law_registry", "law_version", "law_chapter", "law_article"],
    },
    {
        "id": "taxo",
        "name": "主题 · 标签 · 出处",
        "desc": "受控主题词与属性标签（案例/法规的标注），以及处罚决定书与法规原文的出处链接。",
        "tables": ["topic_registry", "case_topic", "tag_value", "entity_tag", "source_doc"],
    },
]


def business_catalog() -> List[Dict[str, Any]]:
    """返回带真实列/DDL/行数的业务分组视图（页面默认展示）。

    每张表只出现一次（分层视图里 dwd_transaction 会在 ODS/DWD 重复，
    这里按用途归组，天然去重）。
    """
    conns: Dict[str, Any] = {}
    out: List[Dict[str, Any]] = []
    try:
        for group in BUSINESS_GROUPS:
            out.append({**group, "tables": _fetch_tables(group["tables"], conns)})
        return out
    finally:
        for conn in conns.values():
            if conn is not None:
                conn.close()


def sql_document() -> Dict[str, Any]:
    """SQL 查询台的事实源：白名单表（含真实字段）+ 约束说明，供页面『SQL 文档』页签展示。

    字段从真实库元数据读取并去重（dwd_transaction 在分层视图出现两次），
    每张表带 account——前端"填入查询台"时要顺带切对库。
    """
    from .sql_tool import MAX_ROWS

    seen: set[str] = set()
    tables: List[Dict[str, Any]] = []
    for layer in layers():
        for t in layer["tables"]:
            if t["name"] in seen:
                continue
            seen.add(t["name"])
            tables.append({
                "name": t["name"],
                "use": t["use"],
                "account": t["account"],
                "rows": t.get("rows", 0),
                "columns": [
                    {"name": c["name"], "type": c["type"], "pk": bool(c["pk"]),
                     "notnull": bool(c["notnull"])}
                    for c in t.get("columns", [])
                ],
            })
    tables.sort(key=lambda x: x["name"])

    return {
        "allowed_tables": tables,
        "constraints": [
            "只允许 SELECT / WITH 开头的只读查询",
            "只能查询白名单内的表，未登记表直接拒绝",
            f"强制 LIMIT，最多返回 {MAX_ROWS} 行",
            "拒绝多语句、写操作、ATTACH/PRAGMA 及注释注入",
            "物理连接以只读方式打开，写操作在 SQLite 层即失败",
        ],
    }
