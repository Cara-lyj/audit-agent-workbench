"""SQL 优先的可干预检索流程（人类在回路）。

设计目标（对应用户需求）：
    1. 用户用自然语言提问 → 系统**先生成一条 SQL 草稿**（流程第一步，不是事后展示）；
    2. SQL 在对话框里**可直接编辑**；
    3. 用户按确认/修改后的 SQL 执行 → 拿到结果行；
    4. **后续步骤用结果行里的 case_id / law_id 重新匹配案例与法规**，
       即"改了 SQL，案例匹配跟着变"，而不是走 router 的黑箱检索。

与既有 `ask()` 的关系：
    `ask()` 保留为"一步式"问答（向后兼容测试与旧链接）；
    本模块提供两步式 `draft()` + `run()`，前端对话页默认走两步式。

安全边界：
    - SQL 草稿只 SELECT 白名单表，用户改动后仍走 `sql_tool.execute_sql` 受限执行器
      （只读 / 白名单 / 强制 LIMIT / authorizer 拦写）。
    - 案例匹配只消费 SQL 结果行里的真实 ID，不伪造；无 ID 时如实说明无法匹配。
    - 当前用规则生成 SQL；预留 `llm` 注入点，接了真模型即可换成模型生成，接口不变。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cases.keyword_filter import filter_existing_fragments  # noqa: E402
from cases.query import CaseQuery  # noqa: E402
from db.config import db_path as _db_path, connect_path as _connect  # noqa: E402

from .ontology import Ontology  # noqa: E402
from .router import Plan, RuleRouter  # noqa: E402
from .semantic import SemanticIndex  # noqa: E402
from .sql_repair import repair_sql  # noqa: E402
from .sql_tool import SqlResult, execute_sql, scope_sql  # noqa: E402
from .tools import ToolRegistry  # noqa: E402

BOUNDARY = ("本结果用于审计结束后的复盘与质量复核：以当时适用的口径核对过去的处理，"
            "避免拿现行标准倒推（后见偏差）。"
            "内容仅基于本地案例库 / 法规库 / 客户库的结构化检索，"
            "不构成审计定性或处理处罚意见；"
            "正式结论请核对官方原文并由审计人员复核确认。")


def _lit(value: Any) -> str:
    """把值渲染成可读 SQL 字面量（仅用于生成的草稿，执行仍走受限器）。"""
    if value is None or value == "":
        return "''"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _is_enumeration(question: str) -> bool:
    """判断是否为「枚举全部集合」意图。

    「列出案例库里所有处罚案例」「按风险等级列出高风险的审计案例」
    这类问法的语义是**取集合**，不是按关键词检索。若走关键词路径，
    问句会被切成跨词边界的碎片（"列出案例"、"例库里所"…），
    这些碎片在库里不存在，LIKE 条件全落空 → 返回 0 行。

    判据：出现枚举性措辞（列出/所有/全部/有哪些/清单/一览），
    且**没有**点名具体案例或法规名。
    """
    q = question or ""
    enum_kw = ("列出", "所有", "全部", "有哪些", "清单", "一览", "都包括")
    return any(k in q for k in enum_kw)


def _budget_dimension(question: str):
    """识别客户账的**维度聚合**问法，返回 (分组列, 表名, 提示语)。

    覆盖：按部门 / 按科目 / 按问题类型 / 按凭证 / 按用途。
    这些问法要的是「流水表按某维度分组统计」，不是「往期案例检索」。
    """
    q = question or ""
    if any(k in q for k in ("按部门", "部门统计", "使用部门")):
        return ("use_dept", "budget_usage",
                "按使用部门分组统计预算使用笔数与金额；改 use_dept 换维度。")
    if any(k in q for k in ("按科目", "科目汇总", "费用科目", "支出科目")):
        return ("expense_account", "budget_usage",
                "按费用科目分组统计预算使用笔数与金额；改 expense_account 换维度。")
    if any(k in q for k in ("按凭证", "凭证统计")):
        return ("voucher_no", "budget_usage",
                "按凭证号分组统计预算使用笔数与金额；改 voucher_no 换维度。")
    if any(k in q for k in ("按问题类型", "问题类型统计", "各类型")):
        return ("issue_type", "issue_log",
                "按问题类型分组统计问题流水笔数与金额；改 issue_type 换维度。")
    if any(k in q for k in ("按用途", "用途统计")):
        return ("purpose", "budget_usage",
                "按预算用途分组统计笔数与金额；改 purpose 换维度。")
    return None


@dataclass
class SqlDraft:
    """给用户在对话框里审阅/编辑的 SQL 草稿。"""

    question: str
    intent: str
    sql: str
    account: str                       # internal | client
    match_key: str                     # case_id | law_id | none
    note: str                          # 这条 SQL 在查什么、改哪里
    columns: List[str] = field(default_factory=list)   # 预览列名
    preview: List[Dict[str, Any]] = field(default_factory=list)  # 预览前几行
    count: int = 0
    truncated: bool = False
    preview_error: str = ""
    # Observer：按需语义检索命中的表/字段（不是整份数据字典）
    semantics: List[Dict[str, Any]] = field(default_factory=list)
    schema_hint: str = ""
    repair: Optional[Dict[str, Any]] = None   # 预览失败时的候选修复

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question, "intent": self.intent, "sql": self.sql,
            "account": self.account, "match_key": self.match_key, "note": self.note,
            "columns": self.columns, "preview": self.preview, "count": self.count,
            "truncated": self.truncated, "preview_error": self.preview_error,
            "semantics": self.semantics, "schema_hint": self.schema_hint,
            "repair": self.repair, "boundary": BOUNDARY,
        }


@dataclass
class SqlRunResult:
    """按用户确认的 SQL 执行 + 重新匹配后的完整结果。"""

    question: str
    intent: str
    sql: str
    account: str
    match_key: str
    columns: List[str]
    rows: List[Dict[str, Any]]
    count: int
    truncated: bool
    matched_cases: List[str]
    matched_laws: List[str]
    answer: str
    tool_calls: List[Dict[str, Any]]
    evidence: List[Dict[str, str]]
    limitations: List[str] = field(default_factory=list)
    error: str = ""
    repair: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question, "intent": self.intent, "sql": self.sql,
            "account": self.account, "match_key": self.match_key,
            "columns": self.columns, "rows": self.rows, "count": self.count,
            "truncated": self.truncated,
            "matched_cases": self.matched_cases, "matched_laws": self.matched_laws,
            "answer": self.answer, "tool_calls": self.tool_calls,
            "evidence": self.evidence, "limitations": self.limitations,
            "error": self.error, "repair": self.repair,
            "verified": bool(self.evidence),
            "boundary": BOUNDARY,
        }


class SqlFlow:
    """SQL 草稿生成 + 按最终 SQL 执行的案例重匹配引擎。"""

    PREVIEW_ROWS = 5
    MAX_MATCH = 6

    def __init__(self, registry: Optional[ToolRegistry] = None,
                 router: Any = None,
                 llm_sql: Optional[Callable[[str, str], str]] = None) -> None:
        self.registry = registry or ToolRegistry()
        self._owns_registry = registry is None
        self.ontology = Ontology()
        self.router = router or RuleRouter(self.ontology)
        # 预留：注入 llm_sql(question, schema_hint) -> sql 即可换成模型生成 SQL。
        # schema_hint 是按需语义检索的命中片段，而不是整份数据字典。
        self.llm_sql = llm_sql
        self._semantic = SemanticIndex()
        self._case_query = CaseQuery()

    def close(self) -> None:
        self._semantic.close()
        self._case_query.close()
        if self._owns_registry:
            self.registry.close()

    # ---- 第一步：生成可编辑 SQL 草稿 -------------------------------------- #
    def draft(self, question: str) -> SqlDraft:
        q = (question or "").strip()
        if not q:
            return SqlDraft(q, "empty", "", "internal", "none", "问题为空")
        plan: Plan = self.router.route(q)
        # Observer：先按需检索与问题相关的表/字段，只把命中片段作为 schema hint。
        hits = self._semantic.resolve(q)
        hint = self._semantic.compact_hint(hits)
        account, sql, match_key, note = self._build_sql(q, plan, hint)
        draft = SqlDraft(q, plan.intent, sql, account, match_key, note,
                         semantics=[h.to_dict() for h in hits], schema_hint=hint)
        # 生成即预览：让用户先看到这条 SQL 会查到什么，再决定怎么改。
        res = self._execute(sql, account)
        if res.ok:
            draft.columns = res.columns
            draft.preview = res.rows[:self.PREVIEW_ROWS]
            draft.count = len(res.rows)
            draft.truncated = res.truncated
        else:
            draft.preview_error = res.error
            # 预览就失败：当场给出经可执行验证的候选修正，用户可在草稿里直接应用。
            draft.repair = repair_sql(sql, res.error, draft.account).to_dict()
        return draft

    def _build_sql(self, q: str, plan: Plan, schema_hint: str = "") -> tuple[str, str, str, str]:
        """按意图生成一条可读、可编辑、白名单内的检索 SQL。

        schema_hint 是按需语义检索的命中片段：接真 LLM 时把它作为唯一 schema 上下文，
        规则生成器则用它补注"本次依据哪些表/字段"，保证检索过程对用户透明。
        """
        intent = plan.intent

        # 接真 LLM：用按需检索到的片段生成 SQL，而不是塞整份数据字典。
        if self.llm_sql is not None:
            raw = self.llm_sql(q, schema_hint)
            if raw and str(raw).strip():
                low = str(raw).lower()
                client_tables = ("dwd_transaction", "budget_item", "budget_usage", "issue_log")
                acct = "client" if any(t in low for t in client_tables) else "internal"
                # 匹配方式随 SQL 结果里的 ID 类型走：客户表无案例/法规 ID；
                # 内部表按是否查 case_record / law_version 决定重匹配工具链。
                if acct == "client":
                    mk = "none"
                elif "case_record" in low or "case_id" in low:
                    mk = "case_id"
                elif "law_version" in low or "law_id" in low:
                    mk = "law_id"
                else:
                    mk = "case_id"
                return acct, str(raw).strip(), mk, "由模型按按需语义片段生成的 SQL（仍走只读白名单执行）。"

        # 预算/客户账：审计后复盘口径对照 → 查问题流水三列口径；
        # 其余预算问题查客户库 DWD 流水，按主体+期间+科目聚合。
        if intent == "budget":
            review_kws = ("口径", "复盘", "问题流水", "当年适用", "现行口径",
                          "超预算使用", "跨科目列支", "重复报销", "无预算支出")
            # 维度聚合：按部门 / 科目 / 问题类型分组统计客户账流水。
            # 早期版本只覆盖"口径复盘"与"查 DWD 流水"，导致
            # 「按部门统计预算使用金额」「按科目汇总问题流水」这类问法
            # 被路由到案例库检索，生成无意义的 case_record LIKE 查询。
            dim = _budget_dimension(q)
            if dim:
                col, table, note = dim
                sql = (
                    f"SELECT {col} AS dim_key, COUNT(*) AS n, SUM(amount_yuan) AS total\n"
                    f"FROM {table}\n"
                    "GROUP BY dim_key\n"
                    "ORDER BY total DESC\n"
                    "LIMIT 20"
                )
                return "client", sql, "none", note
            if any(k in q for k in review_kws):
                # 问题里点明了具体问题类型时（如"超预算使用"），
                # 必须同时写进 WHERE —— 否则查的是全量流水，
                # 追问轮"这些一共涉及多少金额"会返回四种类型混在一起的结果。
                # 这是跨轮指代消解能真正生效的前提：限定词要落到查询条件上。
                issue_types = [t for t in ("超预算使用", "跨科目列支",
                                           "重复报销", "无预算支出") if t in q]
                where = ""
                if len(issue_types) == 1:
                    where = f"WHERE issue_type = {_lit(issue_types[0])}\n"
                elif issue_types:
                    vals = ", ".join(_lit(t) for t in issue_types)
                    where = f"WHERE issue_type IN ({vals})\n"
                sql = (
                    "SELECT id AS issue_no, entity_name, period, issue_type, voucher_no,\n"
                    "       budget_no, amount_yuan, applied_rule, current_rule,\n"
                    "       rule_evolution, status\n"
                    "FROM issue_log\n"
                    f"{where}"
                    "ORDER BY period, id\n"
                    "LIMIT 20"
                )
                note = ("查问题流水的当年适用口径 / 现行口径 / 口径演变，用于审计后复盘；"
                        "可改 WHERE issue_type 或 entity_name 缩小范围。")
                if issue_types:
                    note = (f"查问题类型为「{'、'.join(issue_types)}」的流水，"
                            "含当年适用口径 / 现行口径 / 口径演变；"
                            "可改 WHERE 条件缩小范围。")
                return "client", sql, "none", note
            sql = (
                "SELECT entity_name, period, account,\n"
                "       SUM(CASE WHEN biz_type='预算' THEN amount_yuan ELSE 0 END) AS budget,\n"
                "       SUM(CASE WHEN biz_type='报销' THEN amount_yuan ELSE 0 END) AS actual\n"
                "FROM dwd_transaction\n"
                "GROUP BY entity_name, period, account\n"
                "LIMIT 20"
            )
            return "client", sql, "none", (
                "查客户库 DWD 流水；可改 WHERE 加主体/期间，或改 biz_type 口径。"
                "此 SQL 无案例 ID，执行后只展示结果表。")

        # 法规沿革且点名了法规：查版本节点，结果带 law_id 可展开沿革。
        if intent == "law_timeline" and plan.laws:
            lid = plan.laws[0]
            sql = (
                "SELECT v.id AS version_id, v.law_id, v.version_label, v.event_date,\n"
                "       v.event_type, v.status\n"
                "FROM law_version v\n"
                f"WHERE v.law_id = {_lit(lid)}\n"
                "ORDER BY v.event_date\n"
                "LIMIT 20"
            )
            return "internal", sql, "law_id", (
                f"查法规 {lid} 的版本沿革；改 law_id 切换法规。结果里的 law_id 会驱动后续沿革展开。")

        # 标签筛选：按受控标签反查案例，结果带 case_id。
        if intent == "case_attr":
            tags = [t for t in self.ontology.resolve_tags(q)]
            if tags:
                vals = ", ".join(_lit(t) for t in tags[:3])
                sql = (
                    "SELECT c.id AS case_id, c.title, c.decision_no, c.decision_date,\n"
                    "       c.risk_level, c.case_summary\n"
                    "FROM case_record c\n"
                    "JOIN entity_tag t ON t.target_type='case' AND t.target_id=c.id\n"
                    f"WHERE t.value_id IN ({vals})\n"
                    "LIMIT 20"
                )
                return "internal", sql, "case_id", (
                    f"按受控标签 {', '.join(tags[:3])} 反查案例；改 value_id 换标签。"
                    "结果里的 case_id 会驱动后续案例详情匹配。")

        # 默认：往期案例检索。点名案例用 id 精确查，否则按关键词 LIKE。
        if plan.cases:
            ids = ", ".join(_lit(c) for c in plan.cases[:6])
            where = f"WHERE c.id IN ({ids})"
            hint = "已按问题点名的案例 ID 精确查询；改 IN 列表换案例。"
        elif _is_enumeration(q):
            # 「列出所有/全部案例」是**枚举**意图，不是关键词检索。
            # 关键词检索会把问句切成碎片（"列出案例"、"例库里所"…），
            # 这些碎片在库里不存在，LIKE 全落空 → 0 行。
            where = ""
            hint = ("枚举案例集合：未加 WHERE，按需自行补过滤条件。"
                    "结果里的 case_id 会驱动后续案例详情、证据、处罚、法条重新匹配。")
        else:
            kws = CaseQuery._keywords(q)[:4] or ["案例"]
            # 滑窗碎片在库里不存在，用它们做 LIKE 会得到 0 行 —— 与检索路径
            # 共用同一套存在性过滤实现（cases/keyword_filter.py）。
            try:
                cconn = _connect(_db_path("internal"), readonly=True)
                try:
                    kws = filter_existing_fragments(cconn, kws)
                finally:
                    cconn.close()
            except Exception:  # noqa: BLE001 - 探测失败不影响主流程
                pass
            conds = []
            for kw in kws:
                conds.append(f"c.title LIKE '%{kw}%'")
                conds.append(f"c.case_summary LIKE '%{kw}%'")
            where = "WHERE " + " OR ".join(conds)
            hint = ("按问题关键词在标题/摘要里检索；改 LIKE 里的词或直接改 WHERE 条件。"
                    "结果里的 case_id 会驱动后续案例详情、证据、处罚、法条重新匹配。")
        sql = (
            "SELECT c.id AS case_id, c.title, c.party, c.decision_no,\n"
            "       c.decision_date, c.risk_level, c.amount_text, c.case_summary\n"
            "FROM case_record c\n"
            f"{where}\n"
            "LIMIT 20"
        )
        return "internal", sql, "case_id", hint

    # ---- 执行辅助 ---------------------------------------------------------- #
    def _execute(self, sql: str, account: str) -> SqlResult:
        acct = account if account in ("internal", "client") else "internal"
        # 主体隔离在唯一执行口强制注入：无论草稿预览还是用户改后执行，
        # 都按会话绑定主体过滤，用户把 SQL 改成直查从表也绕不过去。
        owner = self.registry.owner_entity if self.registry else ""
        try:
            scoped = scope_sql(sql, acct, owner)
        except ValueError as exc:
            return SqlResult(False, [], [], sql, error=str(exc))
        path = _db_path(acct)
        if not path.exists():
            return SqlResult(False, [], [], sql, error=f"{acct} 库不存在")
        conn = _connect(path, readonly=True)
        try:
            res = execute_sql(conn, scoped)
        finally:
            conn.close()
        # 展示/留痕用用户可见的原始 SQL，隔离改写只在真正执行时生效。
        if res.ok:
            res.sql = sql
        return res

    @staticmethod
    def _extract_ids(rows: List[Dict[str, Any]], key: str) -> List[str]:
        """从 SQL 结果行里提取真实 ID（_case_id / law_id），去重保序。"""
        out: List[str] = []
        candidates = ("case_id", "law_id", "id") if key == "case_id" else (
            "law_id", "version_id", "id")
        for row in rows:
            for col in candidates:
                v = row.get(col)
                if v not in (None, ""):
                    s = str(v)
                    if s not in out:
                        out.append(s)
                    break
        return out

    # ---- 第二步：按最终 SQL 执行 + 重新匹配 -------------------------------- #
    def run(self, question: str, sql: str, account: str = "internal",
            match_key: str = "case_id", intent: str = "") -> SqlRunResult:
        q = (question or "").strip()
        acct = account if account in ("internal", "client") else "internal"
        res = self._execute(sql, acct)
        if not res.ok:
            rp = repair_sql(sql, res.error, acct)
            return SqlRunResult(q, intent, sql, acct, match_key, [], [], 0, False,
                                [], [], "", [], [], [f"SQL 未通过执行：" + res.error],
                                res.error, rp.to_dict())

        tool_calls: List[Dict[str, Any]] = [{
            "tool": "sql_query", "args": {"account": acct, "user_edited": True},
            "ok": True, "error": "", "evidence_count": 1, "sql": res.sql,
        }]
        evidence: List[Dict[str, str]] = [{
            "kind": "sql_query", "ref_id": acct,
            "detail": f"按确认 SQL 执行｜{len(res.rows)} 行｜{', '.join(res.columns[:6])}",
            "url": "",
        }]
        limitations: List[str] = []

        matched_cases: List[str] = []
        matched_laws: List[str] = []
        detail_results: List[Any] = []

        if match_key == "case_id":
            matched_cases = self._extract_ids(res.rows, "case_id")[:self.MAX_MATCH]
            for cid in matched_cases:
                r = self.registry.call("case_detail", case_id=cid)
                detail_results.append(r)
                tool_calls.append({
                    "tool": r.tool, "args": r.args, "ok": r.ok, "error": r.error,
                    "evidence_count": len(r.evidence), "sql": getattr(r, "sql", ""),
                })
                evidence.extend(r.evidence)
            if not matched_cases:
                limitations.append("SQL 结果里没有可匹配的 case_id；按你的 SQL 原样展示结果，未做案例详情匹配。")
        elif match_key == "law_id":
            matched_laws = self._extract_ids(res.rows, "law_id")[:self.MAX_MATCH]
            for lid in matched_laws:
                r = self.registry.call("law_timeline", law_id=lid)
                detail_results.append(r)
                tool_calls.append({
                    "tool": r.tool, "args": r.args, "ok": r.ok, "error": r.error,
                    "evidence_count": len(r.evidence), "sql": getattr(r, "sql", ""),
                })
                evidence.extend(r.evidence)
            if not matched_laws:
                limitations.append("SQL 结果里没有可匹配的 law_id；按你的 SQL 原样展示结果，未做法规沿革展开。")
        else:
            limitations.append("该 SQL 不含案例/法规 ID，只展示查询结果，不触发后续案例匹配。")

        answer = self._compose(q, acct, res, matched_cases, matched_laws, detail_results)
        return SqlRunResult(q, intent or "sql", res.sql, acct, match_key,
                            res.columns, res.rows, len(res.rows), res.truncated,
                            matched_cases, matched_laws, answer, tool_calls,
                            evidence, limitations)

    def _compose(self, q: str, acct: str, res: SqlResult,
                 cases: List[str], laws: List[str], details: List[Any]) -> str:
        lines: List[str] = []
        lines.append(f"**SQL 查询结果**")
        lines.append(f"按确认后的 SQL 在{'客户库' if acct == 'client' else '内部库'}执行，命中 {len(res.rows)} 行"
                     + ("（已截断）" if res.truncated else "") + "。")
        if not res.rows:
            lines.append("- 无结果行。可放宽 SQL 的 WHERE 条件后再检索。")

        if cases:
            lines.append("")
            lines.append(f"**按新 SQL 重新匹配的往期案例（{len(cases)} 条）**")
            for r in details:
                if not r.ok:
                    continue
                d = r.data or {}
                lines.append(f"- **{d.get('title', '')}**（{d.get('decision_no', '')}，{d.get('decision_date', '')}）")
                if d.get("case_summary"):
                    lines.append(f"  - 事实：{d['case_summary']}")
                if d.get("scheme"):
                    lines.append(f"  - 手法：{d['scheme']}")
                if d.get("amount_text"):
                    lines.append(f"  - 规模：{d['amount_text']}")
                for s in (d.get("sanctions") or [])[:3]:
                    lines.append(f"  - 处罚：{s.get('subject')} — {s.get('action')}，{s.get('amount')}"
                                 f"（依据：{s.get('legal_basis', '')}）")
                for e in (d.get("evidence") or [])[:3]:
                    lines.append(f"  - 证据：{e.get('name')} — 证明：{e.get('proves', '')}")
                for v in (d.get("violations") or [])[:3]:
                    lines.append(f"  - 当年适用：{v.get('applied_version')}《{v.get('law_name', '')}》"
                                 f"{v.get('article_no', '')}；现行 {v.get('current_version', '')}")

        if laws:
            lines.append("")
            lines.append(f"**按新 SQL 重新展开的法规沿革（{len(laws)} 部）**")
            for r in details:
                if not r.ok:
                    continue
                for v in (r.data or {}).get("timeline", [])[:6]:
                    lines.append(f"- {v.get('event_date')} {v.get('event_type')}（{v.get('status')}）"
                                 f"｜{v.get('version_label', '')}")

        lines.append("")
        lines.append(BOUNDARY)
        return "\n".join(lines)
