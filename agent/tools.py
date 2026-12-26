"""工具层：把已建好的只读查询层包装为统一工具。

这一层刻意保持「MCP Tool 形状」——每个工具有名字、描述、参数和执行函数，
后续接 DeepAnalyze / EvoOntology 时，只需把这里的方法注册成 MCP Tool，
不必改 ontology / router / agent 三层。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from db.config import db_path as _db_path, connect_path as _connect  # noqa: E402
from db import dialect as _dialect  # noqa: E402


def _lit(value: Any) -> str:
    """把参数渲染成可读 SQL 字面量（仅用于展示，不用于执行）。"""
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _where(**kwargs: Any) -> str:
    parts = [f"{k} = {_lit(v)}" for k, v in kwargs.items() if v not in (None, "")]
    return " WHERE " + " AND ".join(parts) if parts else ""

INTERNAL_DB = _db_path("internal")
CLIENT_DB = _db_path("client")
CASE_DB = INTERNAL_DB   # 往期案例 / 法规版本 / 法条 / 标签同属内部库
LAWS_JSON = ROOT / "data" / "generated" / "laws.json"


@dataclass
class ToolResult:
    tool: str
    args: Dict[str, Any]
    data: Any = None
    evidence: List[Dict[str, str]] = field(default_factory=list)
    error: str = ""
    # 本次调用实际执行的只读 SQL（去除绑定参数后可读展示），用于检索透明化。
    # 只记录查询动作，不改变任何查询行为；为空表示该工具不适用 SQL 展示。
    sql: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    handler: Callable[..., ToolResult]
    # function-calling 的参数 schema；接 LLM 时可直接作为 tools 参数
    parameters: Dict[str, Any] = field(default_factory=lambda: {
        "type": "object", "properties": {}, "required": [],
    })

    def function_schema(self) -> Dict[str, Any]:
        """导出 OpenAI function-calling 风格的工具定义。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """工具注册表：只注册只读查询，不注册任何写操作。"""

    def __init__(self, owner_entity: str = "") -> None:
        from cases.query import CaseQuery  # noqa: E402
        from client.query import MartQuery  # noqa: E402

        self.case = CaseQuery(CASE_DB)
        self.client = MartQuery(CLIENT_DB)
        # 会话绑定的被审计主体：所有案例检索只读"公开案例 + 本主体私有历史"，
        # 由调用方（HTTP 层）从服务端会话注入，不接受模型/请求参数覆盖。
        self.owner_entity = str(owner_entity or "")
        self._tools: Dict[str, Tool] = {}
        self._register()

    def _register(self) -> None:
        S = {"type": "string"}  # schema 简写
        self.add(Tool("case_search", "按问题全文检索审计案例", self.case_search,
                      {"type": "object", "properties": {"q": S, "limit": {"type": "integer"}},
                       "required": ["q"]}))
        self.add(Tool("case_list", "按主题/领域/风险等级列出案例集合", self.case_list,
                      {"type": "object", "properties": {"topic": S, "area": S, "level": S},
                       "required": []}))
        self.add(Tool("case_tag_filter", "按案例属性标签（性质/地区）筛选案例，可附带版本对照", self.case_tag_filter,
                      {"type": "object", "properties": {
                          "value_id": S, "dimension": S, "with_versions": {"type": "boolean"}},
                       "required": []}))
        self.add(Tool("law_tag_filter", "按标签反查法规版本，含已废止往期版本（可只看往期）",
                      self.law_tag_filter,
                      {"type": "object", "properties": {
                          "value_id": S, "dimension": S, "past_only": {"type": "boolean"}},
                       "required": []}))
        self.add(Tool("case_detail", "取单个案例的事实/证据/违规/处罚/溯源", self.case_detail,
                      {"type": "object", "properties": {"case_id": S}, "required": ["case_id"]}))
        self.add(Tool("law_timeline", "取一部法规的版本沿革与当时有效条文", self.law_timeline,
                      {"type": "object", "properties": {"law_id": S}, "required": ["law_id"]}))
        self.add(Tool("law_library", "从法规库取完整原文条款", self.law_library,
                      {"type": "object", "properties": {"law_id": S, "keyword": S},
                       "required": []}))
        # 客户库预算检测（接口就位；客户库当前为空库，返回空结果）
        self.add(Tool("budget_detect", "检测客户库预算超支/跨预算异常（主体+科目+期间分组）",
                      self.budget_detect,
                      {"type": "object", "properties": {
                          "entity_name": S, "period": S, "account": S}, "required": []}))
        # 受限 SQL：模型可写只读查询，覆盖预写工具没覆盖的统计形态
        self.add(Tool("sql_query", "对本地库执行只读 SELECT 查询（白名单表、强制 LIMIT）",
                      self.sql_query,
                      {"type": "object", "properties": {
                          "sql": {"type": "string", "description": "SELECT 语句"},
                          "account": {"type": "string",
                                      "description": "internal（内部库）或 client（客户库）",
                                      "enum": ["internal", "client"]}},
                       "required": ["sql"]}))
        self.add(Tool("sql_schema", "查某张表的列结构与可查询表清单（写 SQL 前先看列名）",
                      self.sql_schema,
                      {"type": "object", "properties": {"table": S}, "required": []}))

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def names(self) -> List[str]:
        return sorted(self._tools)

    def describe(self) -> List[Dict[str, str]]:
        """简洁描述（现有调用方兼容）。"""
        return [{"name": t.name, "description": t.description} for t in self._tools.values()]

    def function_schemas(self) -> List[Dict[str, Any]]:
        """function-calling 标准 schema，接 LLM 时直接传给 /chat/completions。"""
        return [t.function_schema() for t in self._tools.values()]

    def call(self, name: str, **kwargs: Any) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(name, kwargs, error=f"未注册的工具：{name}")
        try:
            return tool.handler(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 工具层兜底，不能让 Agent 崩
            return ToolResult(name, kwargs, error=f"{type(exc).__name__}: {exc}")

    # ---- 工具实现 ---------------------------------------------------------- #
    def case_search(self, q: str, limit: int = 8) -> ToolResult:
        data = self.case.search(q, owner_entity=self.owner_entity)
        hits = data.get("hits", [])[:limit]
        evidence = [{
            "kind": "case", "ref_id": h.get("case_id", ""),
            "detail": f"{h.get('title', '')}｜{h.get('decision_no', '')}｜{h.get('decision_date', '')}",
            "url": "",
        } for h in hits]
        # 透传查询层生成的真实检索 SQL（带关键词），供页面展示/编辑/重跑。
        sql = data.get("sql", "")
        if sql and "SELECT ..." in sql:
            kws = data.get("keywords", [])
            sql = sql.replace("字段 LIKE ?", "title LIKE ?").replace(
                "?", ("'" + "%".join([""] + kws + [""]) + "'") if kws else "'%'")
        return ToolResult("case_search", {"q": q}, data={"mode": data.get("mode"), "hits": hits,
                                                          "count": data.get("count")},
                          evidence=evidence, sql=sql)

    def case_list(self, topic: str = "", area: str = "", level: str = "") -> ToolResult:
        hits = self.case.list_cases(area=area, level=level, topic=topic,
                                    owner_entity=self.owner_entity)
        evidence = [{
            "kind": "case", "ref_id": h["id"],
            "detail": f"{h['title']}｜{h['decision_date']}｜{h['risk_level']}",
            "url": "",
        } for h in hits]
        return ToolResult("case_list", {"topic": topic, "area": area, "level": level},
                          data={"hits": hits, "count": len(hits)}, evidence=evidence)

    def case_tag_filter(self, value_id: str = "", dimension: str = "",
                        with_versions: bool = False) -> ToolResult:
        """按受控标签值筛案例；证据挂到命中的案例，标签来源留痕。

        with_versions=True 时附带 top-2 案例的版本详情（当年适用/现行/演变），
        让类案检索一步拿到版本对照，不必在 compose 层绕过算子树查库。
        """
        hits = self.case.cases_by_tag(dimension=dimension, value_id=value_id,
                                      owner_entity=self.owner_entity)
        evidence = [{
            "kind": "case", "ref_id": h["id"],
            "detail": f"{h['title']}｜{h['decision_date']}｜{h['risk_level']}",
            "url": "",
        } for h in hits]
        label = next((v["value"] for d in self.case.tag_dimensions()
                      for v in d["values"] if v["id"] == value_id), value_id)
        sql = ("SELECT c.id, c.title, c.decision_date FROM case_record c "
               "JOIN case_topic ct ON ct.case_id = c.id "
               "JOIN topic_registry t ON t.id = ct.topic_id "
               f"WHERE t.id = {_lit(value_id)} LIMIT 20")
        data: Dict[str, Any] = {"value_id": value_id, "label": label,
                                "hits": hits, "count": len(hits)}
        if with_versions and hits:
            versions = []
            for h in hits[:2]:
                detail = self.case.case_detail(h["id"], owner_entity=self.owner_entity)
                if detail:
                    versions.append({
                        "case_id": h["id"], "title": detail.get("title", ""),
                        "violations": detail.get("violations", []),
                    })
                    for v in detail.get("violations", []):
                        evidence.append({
                            "kind": "law_version",
                            "ref_id": f"{v.get('law_id')}:{v.get('applied_version_id')}",
                            "detail": (f"{v.get('law_name', '')}｜"
                                       f"当年 {v.get('applied_version', '')}｜"
                                       f"现行 {v.get('current_version', '')}"),
                            "url": v.get("source_url", ""),
                        })
            data["version_details"] = versions
            sql += ("\nSELECT * FROM case_violation WHERE case_id IN ("
                    + ",".join(_lit(h["id"]) for h in hits[:2]) + ")")
        return ToolResult(
            "case_tag_filter", {"value_id": value_id, "dimension": dimension,
                                "with_versions": with_versions},
            data=data, evidence=evidence, sql=sql)

    def law_tag_filter(self, value_id: str = "", dimension: str = "",
                       past_only: bool = False) -> ToolResult:
        """按属性标签反查法规版本；past_only=True 只返回已废止的往期版本。"""
        hits = self.case.law_versions_by_tag(dimension=dimension, value_id=value_id,
                                              include_current=not past_only)
        evidence = [{
            "kind": "law_version", "ref_id": h["id"],
            "detail": f"{h['short_name']}｜{h['version_label']}｜{h['event_date']}｜{h['status']}",
            "url": "",
        } for h in hits]
        return ToolResult(
            "law_tag_filter",
            {"value_id": value_id, "dimension": dimension, "past_only": past_only},
            data={"hits": hits, "count": len(hits)}, evidence=evidence)

    def case_detail(self, case_id: str) -> ToolResult:
        data = self.case.case_detail(case_id, owner_entity=self.owner_entity)
        if not data:
            return ToolResult("case_detail", {"case_id": case_id}, error="案例不存在")
        src = data.get("source", {})
        evidence: List[Dict[str, str]] = [{
            "kind": "case", "ref_id": case_id,
            "detail": f"案例详情｜{data.get('title', '')}｜{data.get('decision_no', '')}",
            "url": "",
        }, {
            "kind": "source_doc", "ref_id": src.get("id", ""),
            "detail": f"{src.get('title', '')}｜{src.get('doc_no', '')}",
            "url": src.get("url", ""),
        }]
        for v in data.get("violations", []):
            evidence.append({
                "kind": "law_version", "ref_id": f"{v.get('law_id')}:{v.get('applied_version')}",
                "detail": f"{v.get('law_name', '')} {v.get('article_no', '')}｜"
                          f"当时适用 {v.get('applied_version')}｜现行 {v.get('current_version', '')}",
                "url": v.get("source_url", ""),
            })
        for e in data.get("evidence", [])[:5]:
            evidence.append({
                "kind": "evidence", "ref_id": e.get("id", ""),
                "detail": f"{e.get('name', '')}｜证明：{e.get('proves', '')}",
                "url": "",
            })
        sql = (f"SELECT * FROM case_record WHERE id = {_lit(case_id)};\n"
               f"SELECT * FROM case_violation WHERE case_id = {_lit(case_id)};\n"
               f"SELECT * FROM case_sanction WHERE case_id = {_lit(case_id)};\n"
               f"SELECT * FROM case_evidence WHERE case_id = {_lit(case_id)};")
        return ToolResult("case_detail", {"case_id": case_id}, data=data,
                          evidence=evidence, sql=sql)

    def law_timeline(self, law_id: str) -> ToolResult:
        versions = self.case.law_timeline(law_id)
        evidence = [{
            "kind": "law_version", "ref_id": f"{law_id}:{v.get('version_label')}",
            "detail": f"{v.get('event_date')} {v.get('event_type')}｜{v.get('status')}｜"
                      f"{v.get('change_note', '')[:60]}",
            "url": v.get("source_url", ""),
        } for v in versions]
        sql = (f"SELECT id, version_label, event_date, event_type, status "
               f"FROM law_version WHERE law_id = {_lit(law_id)} ORDER BY event_date LIMIT 20")
        return ToolResult("law_timeline", {"law_id": law_id},
                          data={"law_id": law_id, "timeline": versions},
                          evidence=evidence, sql=sql)

    def law_library(self, law_id: str = "", keyword: str = "") -> ToolResult:
        if not LAWS_JSON.exists():
            return ToolResult("law_library", {"law_id": law_id, "keyword": keyword},
                              error="法规库产物不存在，请先运行 python scripts/build_assets.py")
        laws = json.loads(LAWS_JSON.read_text(encoding="utf-8"))
        matched = [law for law in laws if (not law_id or law.get("id") == law_id)
                   and (not keyword or keyword in law.get("name", ""))]
        evidence = [{"kind": "law_article", "ref_id": law.get("id", ""),
                     "detail": law.get("name", ""), "url": ""} for law in matched]
        return ToolResult("law_library", {"law_id": law_id, "keyword": keyword},
                          data={"laws": matched, "count": len(matched)}, evidence=evidence)

    def budget_detect(self, entity_name: str = "", period: str = "",
                      account: str = "") -> ToolResult:
        """客户库预算异常检测（按会话绑定主体隔离）。

        异常从「预算条目 + 预算使用明细」复算，与问题流水同源；owner_entity
        为空（未绑定主体）时返回空结果，绝不把别家主体的异常暴露出来。
        """
        hits = self.client.budget_detect(entity_name=entity_name, period=period,
                                         account=account,
                                         owner_entity=self.owner_entity)
        def _num(v: Any) -> float:
            try:
                return float(v) if v is not None else 0.0
            except (TypeError, ValueError):
                return 0.0

        evidence = [{
            "kind": "dwd_transaction",
            "ref_id": f"{h.get('entity_name', '')}|{h.get('period', '')}"
                      f"|{h.get('account', '')}|{h.get('voucher_no') or h.get('budget_no', '')}",
            "detail": f"{h.get('anomaly', '')}｜预算 {_num(h.get('budget')):,.2f} / "
                      f"实际 {_num(h.get('actual')):,.2f}"
                      f"｜超额 {_num(h.get('over_amount')):,.2f}"
                      f"｜报销 {h.get('actual_rows', 0)} 笔",
            "url": "",
        } for h in hits]
        sql = ("SELECT b.entity_name, b.budget_account, b.amount_yuan AS budget,\n"
               "       SUM(u.amount_yuan) AS actual\n"
               "FROM budget_item b JOIN budget_usage u ON u.budget_no = b.id")
        cond = []
        if entity_name:
            cond.append(f"b.entity_name LIKE '%{entity_name}%'")
        if period:
            cond.append(f"b.budget_year = '{period[:4]}'")
        if account:
            cond.append(f"b.budget_account LIKE '%{account}%'")
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += ("\nGROUP BY b.id HAVING SUM(u.amount_yuan) > b.amount_yuan + 0.01 "
                "LIMIT 20")
        return ToolResult(
            "budget_detect",
            {"entity_name": entity_name, "period": period, "account": account},
            data={"hits": hits, "count": len(hits)}, evidence=evidence, sql=sql)

    def sql_query(self, sql: str, account: str = "internal") -> ToolResult:
        """受限 SQL 执行：只读、白名单表、强制 LIMIT。

        模型可以写 SELECT 覆盖预写工具没覆盖的统计形态（如中位数、分布），
        但写操作在 SQLite 层被 authorizer 拦掉。
        """
        from .sql_tool import execute_sql

        acct = account if account in ("internal", "client") else "internal"
        path = INTERNAL_DB if acct == "internal" else CLIENT_DB
        if not path.exists():
            return ToolResult("sql_query", {"sql": sql, "account": acct},
                              error=f"{acct} 库不存在")
        # 主体隔离：客户账强制绑定主体，内部库 case_record 只放行公开+本主体。
        from .sql_tool import scope_sql as _scope_sql
        try:
            scoped = _scope_sql(sql, acct, self.owner_entity)
        except ValueError as exc:
            return ToolResult("sql_query", {"sql": sql, "account": acct}, error=str(exc))
        conn = _connect(path, readonly=True)
        try:
            res = execute_sql(conn, scoped)
        finally:
            conn.close()
        if not res.ok:
            return ToolResult("sql_query", {"sql": sql, "account": acct},
                              error=res.error)
        evidence = [{
            "kind": "sql_query", "ref_id": acct,
            "detail": f"{len(res.rows)} 行｜{'、'.join(res.columns[:6])}",
            "url": "",
        }]
        return ToolResult("sql_query", {"sql": sql, "account": acct},
                          data={"rows": res.rows, "columns": res.columns,
                                "count": len(res.rows), "truncated": res.truncated},
                          evidence=evidence)

    def sql_schema(self, table: str = "") -> ToolResult:
        """查表结构：给模型看列名，避免凭空猜列。"""
        from .sql_tool import ALLOWED_TABLES

        if not table:
            return ToolResult("sql_schema", {"table": table},
                              data={"tables": [{"name": k, "desc": v}
                                               for k, v in ALLOWED_TABLES.items()]},
                              evidence=[])
        if table not in ALLOWED_TABLES:
            return ToolResult("sql_schema", {"table": table},
                              error=f"未登记的表：{table}")
        path = INTERNAL_DB if table != "dwd_transaction" else CLIENT_DB
        if not path.exists():
            return ToolResult("sql_schema", {"table": table}, error="库文件不存在")
        conn = _connect(path, readonly=True)
        try:
            cols = [{"name": c["name"], "type": c["type"]}
                    for c in _dialect.from_connection(conn).columns(conn, table)]
        finally:
            conn.close()
        return ToolResult("sql_schema", {"table": table},
                          data={"table": table, "desc": ALLOWED_TABLES[table],
                                "columns": cols},
                          evidence=[{"kind": "schema", "ref_id": table,
                                     "detail": f"{len(cols)} 列", "url": ""}])

    def close(self) -> None:
        for obj in (self.case,):
            close = getattr(obj, "close", None)
            if close:
                close()
