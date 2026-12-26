"""编排层：执行工具计划、汇总答案、强制挂接 Evidence。

有界自主（Bounded Autonomy）：
    执行自主  —— 只读工具自动调用，无需逐步指挥
    决策收归人 —— 不定性、不给处罚意见；答案末尾固定边界声明
    算子算数  —— 只输出工具从库里取到的原始值，不计算、不口算
    证据必挂  —— evidence 为空时标记 unverified，不做"无证据断言"
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from .ontology import Ontology
from .ops import Op, OpTree, check_grounding, collect_numbers, render_tree
from .router import Plan, Router, RuleRouter
from .tools import ToolRegistry, ToolResult

BOUNDARY = ("本结果用于审计结束后的复盘与质量复核：以当时适用的口径核对过去的处理，"
            "避免拿现行标准倒推（后见偏差）。"
            "内容仅基于本地案例库 / 法规库 / 客户库的结构化检索，"
            "不构成审计定性或处理处罚意见；"
            "正式结论请核对官方原文并由审计人员复核确认。")


@dataclass
class AgentAnswer:
    question: str
    intent: str
    terms: List[str]
    detected_cases: List[str]
    detected_laws: List[str]
    plan: List[Dict[str, Any]]
    tool_calls: List[Dict[str, Any]]
    answer: str
    evidence: List[Dict[str, str]]
    verified: bool
    limitations: List[str] = field(default_factory=list)
    op_tree: List[Dict[str, Any]] = field(default_factory=list)
    grounding: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question": self.question,
            "intent": self.intent,
            "terms": self.terms,
            "detected_cases": self.detected_cases,
            "detected_laws": self.detected_laws,
            "plan": self.plan,
            "tool_calls": self.tool_calls,
            "answer": self.answer,
            "evidence": self.evidence,
            "verified": self.verified,
            "limitations": self.limitations,
            "op_tree": self.op_tree,
            "grounding": self.grounding,
            "boundary": BOUNDARY,
        }


class AuditAgent:
    """本地审计 Agent。仅调用只读工具，不写库、不联网、不执行任意代码。"""

    def __init__(self, router: Router | None = None, registry: ToolRegistry | None = None) -> None:
        self.ontology = Ontology()
        self.registry = registry or ToolRegistry()
        self._owns_registry = registry is None
        if router is not None:
            self.router = router
        else:
            # 配了 AUDIT_LLM_API_KEY 就走 LLM function-calling 路由，否则用规则路由。
            # 无论走哪条，evidence 强制校验与边界声明都在本层，不受路由影响。
            self.router = self._default_router()

    def _default_router(self) -> Router:
        from .llm import from_env as _llm_from_env
        from .router import LLMRouter

        client = _llm_from_env()
        if client is None:
            return RuleRouter(self.ontology)
        try:
            return LLMRouter(client, ontology=self.ontology, registry=self.registry)
        except Exception:  # noqa: BLE001 - 模型不可用时退回规则路由，不影响问答
            return RuleRouter(self.ontology)

    def close(self) -> None:
        if self._owns_registry:
            self.registry.close()

    def ask(self, question: str) -> AgentAnswer:
        q = (question or "").strip()
        if not q:
            return self._empty_answer(q, "问题为空")

        plan: Plan = self.router.route(q)
        tree = self._build_ops(plan)
        results = self._execute(tree)

        evidence = self._collect_evidence(results)
        answer_text = self._compose(q, plan, results)
        tool_calls = [{
            "tool": r.tool, "args": r.args, "ok": r.ok,
            "error": r.error, "evidence_count": len(r.evidence),
            # 检索透明化：带出本次调用实际执行的只读 SQL，供页面复核/编辑/重跑
            "sql": getattr(r, "sql", ""),
        } for r in results]
        failures = [c for c in tool_calls if not c["ok"]]
        verified = bool(evidence) and not failures

        # 算子算数校验：答案里的每个数字都必须来自某个算子的实际输出
        grounding = check_grounding(answer_text, tree.order())

        limitations: List[str] = []
        if not evidence:
            limitations.append("未检索到可挂接的证据，本回答不作为结论依据")
        if failures:
            limitations.append(f"{len(failures)} 个工具调用失败，结果可能不完整")
        if plan.intent == "general":
            limitations.append("问题未命中审计本体术语，已做三库并行检索，建议补充案例名或问题类型")
        if grounding["ungrounded"]:
            limitations.append(
                "答案中出现无算子出处的数字（"
                + "、".join(grounding["ungrounded"][:5])
                + "），请以工具原始输出为准")

        return AgentAnswer(
            question=q, intent=plan.intent, terms=plan.terms,
            detected_cases=plan.cases, detected_laws=plan.laws,
            plan=[{"tool": s.tool, "args": s.args, "reason": s.reason} for s in plan.steps],
            tool_calls=tool_calls, answer=answer_text, evidence=evidence,
            verified=verified, limitations=limitations,
            op_tree=tree.to_dict(), grounding=grounding,
        )

    def _build_ops(self, plan: Plan) -> OpTree:
        """把路由产出的步骤组织成算子树。

        依赖关系按「谁提供参数」判定：
        - case_detail 的 case_id 若来自 case_search 的命中，则依赖它；
          若来自问题里的实体识别（问题直接点名了案例），则无依赖；
        - law_timeline 的 law_id 若来自 case_detail 的定性结果，则依赖它；
          若来自问题里的法规名识别，则无依赖。
        """
        tree = OpTree()
        search_op: Op | None = None
        detail_op: Op | None = None
        for index, step in enumerate(plan.steps, start=1):
            op_id = f"op{index}"
            depends: List[str] = []
            args = dict(step.args)
            if step.tool == "case_detail" and search_op is not None:
                # 检索先于展开：展开用的案例 ID 来自检索命中
                depends.append(search_op.op_id)
            elif step.tool == "law_timeline" and detail_op is not None:
                # 沿革查的是定性里用到的法规，展开依赖 case_detail
                depends.append(detail_op.op_id)
            op = Op(op_id=op_id, tool=step.tool, args=args,
                    reason=step.reason, depends_on=depends)
            tree.add(op)
            if step.tool == "case_search" and search_op is None:
                search_op = op
            if step.tool == "case_detail" and detail_op is None:
                detail_op = op
        return tree

    def _execute(self, tree: OpTree) -> List[ToolResult]:
        """按拓扑序执行算子；上游失败时下游标记 skipped，不留半截结果。"""
        results: List[ToolResult] = []
        index = tree.by_id()
        for op in tree.order():
            upstream_failed = [d for d in op.depends_on
                               if index[d].status in ("failed", "skipped")]
            if upstream_failed:
                op.status = "skipped"
                op.error = f"上游算子未完成：{', '.join(upstream_failed)}"
                results.append(ToolResult(op.tool, op.args, error=op.error))
                continue
            result = self.registry.call(op.tool, **op.args)
            results.append(result)
            op.status = "ok" if result.ok else "failed"
            op.error = result.error
            op.evidence_count = len(result.evidence)
            op.numbers = collect_numbers(result.data)
            if isinstance(result.data, dict):
                op.rows = int(result.data.get("count") or 0)
        return results

    def _empty_answer(self, q: str, reason: str) -> AgentAnswer:
        return AgentAnswer(question=q, intent="empty", terms=[], detected_cases=[],
                           detected_laws=[], plan=[], tool_calls=[], answer=reason,
                           evidence=[], verified=False, limitations=[reason])

    @staticmethod
    def _collect_evidence(results: List[ToolResult]) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        seen = set()
        for r in results:
            for e in r.evidence:
                key = (e.get("kind", ""), e.get("ref_id", ""), e.get("detail", ""))
                if key not in seen:
                    seen.add(key)
                    out.append(e)
        return out

    # ---- 答案模板：只搬运工具返回的原始值，不做计算 ------------------------ #
    def _compose(self, q: str, plan: Plan, results: List[ToolResult]) -> str:
        by_tool: Dict[str, List[ToolResult]] = {}
        for r in results:
            by_tool.setdefault(r.tool, []).append(r)

        def first(name: str) -> ToolResult | None:
            rs = by_tool.get(name, [])
            return rs[0] if rs and rs[0].ok else None

        lines: List[str] = []

        if plan.intent == "law_timeline":
            detail = first("case_detail")
            timeline = first("law_timeline")
            if detail:
                for v in detail.data.get("violations", [])[:3]:
                    lines.append(
                        f"- 「{detail.data.get('title', '')}」依据 **{v.get('applied_version')}** "
                        f"的《{v.get('law_name', '')}》定性，涉及条款：{v.get('article_no', '')}；"
                        f"现行版本为 {v.get('current_version', '')}。"
                    )
                    if v.get("evolution_note"):
                        lines.append(f"  版本演变：{v['evolution_note']}")
            if timeline:
                vs = timeline.data.get("timeline", [])[:6]
                lines.append("- 法规生命周期节点：" + "；".join(
                    f"{v.get('event_date')} {v.get('event_type')}（{v.get('status')}）" for v in vs))
            if not lines:
                lines.append("- 未定位到具体案例或法规版本，无法给出当年适用版本。")

        elif plan.intent in ("sanction", "evidence", "case_facts", "compare", "ipo_fraud"):
            detail = first("case_detail")
            search = first("case_search")
            if detail:
                d = detail.data
                lines.append(f"**{d.get('title', '')}**（{d.get('decision_no', '')}，{d.get('decision_date', '')}）")
                if plan.intent in ("case_facts", "compare", "ipo_fraud"):
                    lines.append(f"- 事实：{d.get('case_summary', '')}")
                    lines.append(f"- 手法：{d.get('scheme', '')}")
                    lines.append(f"- 规模：{d.get('amount_text', '')}")
                if plan.intent in ("sanction", "case_facts", "compare", "ipo_fraud"):
                    for s in d.get("sanctions", [])[:6]:
                        lines.append(f"- 处罚：{s.get('subject')} — {s.get('action')}，{s.get('amount')}"
                                     f"（依据：{s.get('legal_basis', '')}）")
                if plan.intent in ("evidence", "case_facts", "compare", "ipo_fraud"):
                    for e in d.get("evidence", [])[:6]:
                        lines.append(f"- 证据：{e.get('name')} — 证明：{e.get('proves', '')}")
                if plan.intent == "compare":
                    for v in d.get("violations", [])[:4]:
                        lines.append(f"- 违规：{v.get('law_name')} {v.get('article_no')}｜{v.get('conduct')}")
                # 版本感知下沉主链路：任何命中案例的问答都给出「当年适用 / 现行」对照，
                # 不再局限于 law_timeline 一种问法。字段全部取自 case_detail 已有数据。
                lines.extend(self._version_aware_lines(d, limit=2, strict_numbers=False))
            elif search:
                lines.extend(self._format_hits("检索命中案例", search.data.get("hits", [])))
            else:
                lines.append("- 本地库未检索到匹配案例。")

        elif plan.intent == "budget":
            det = first("budget_detect")
            search = first("case_search")
            if det and det.ok and det.data.get("count"):
                lines.extend(self._format_budget_hits(det.data.get("hits", [])))
                lines.append(f"（共 {det.data['count']} 项异常；金额取自客户库预算条目与凭证明细）")
            else:
                lines.append("- 客户库未检出预算超支/跨预算异常。")
            if search and search.ok and search.data.get("hits"):
                lines.append("")
                lines.append("**可参考的往期案例**")
                for h in search.data.get("hits", [])[:4]:
                    lines.append(f"- {h.get('title', '')}｜{h.get('decision_date', '')}"
                                 f"｜{h.get('risk_level', '')}")
                # 第三段：挂往期案例的当年适用法条与处罚参考
                lines.extend(self._budget_law_reference(search.data.get("hits", [])[:2]))

        elif plan.intent == "case_attr":
            # 多个属性标签是 AND 关系：取各标签命中案例的交集，不能并列输出。
            filters: List[set] = []
            labels: List[str] = []
            info: Dict[str, Dict[str, Any]] = {}
            for r in results:
                if not r.ok or r.tool != "case_tag_filter":
                    continue
                labels.append(r.data.get("label", r.data.get("value_id", "")))
                ids = {h["id"] for h in r.data.get("hits", [])}
                filters.append(ids)
                for h in r.data.get("hits", []):
                    info[h["id"]] = h
            if filters:
                matched = set.intersection(*filters)
                lines.append(f"按属性「{'、'.join(labels)}」筛选：")
                for cid in sorted(matched):
                    h = info[cid]
                    lines.append(f"- {h['title']}｜{h['decision_date']}｜{h['risk_level']}")
            if not filters or not matched:
                lines.append("- 本地库没有同时满足这些属性的案例；可换一个属性词再问。")
            else:
                lines.append("- 属性标签由大模型标注，依据与置信度见案例详情的 tags 字段。")
                # 类案检索主场景：版本对照走算子树里的 case_tag_filter(with_versions)，
                # 数字有出处，不在 compose 层绕过算子直接查库。
                for r in results:
                    if not r.ok or r.tool != "case_tag_filter":
                        continue
                    for vd in (r.data.get("version_details") or [])[:2]:
                        lines.append("")
                        lines.append(f"**{vd.get('title', vd.get('case_id', ''))}**")
                        lines.extend(self._version_aware_lines(vd, limit=2, strict_numbers=False))

        elif plan.intent == "case_set":
            search = first("case_search")
            listing = first("case_list")
            seen_ids = set()
            if search:
                for h in search.data.get("hits", []):
                    cid = h.get("case_id", "")
                    if cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    lines.append(f"- {h.get('title', '')}｜{h.get('decision_no', '')}｜{h.get('decision_date', '')}")
            if listing:
                for h in listing.data.get("hits", []):
                    if h["id"] in seen_ids:
                        continue
                    seen_ids.add(h["id"])
                    lines.append(f"- {h['title']}｜{h['decision_date']}｜{h['risk_level']}")
            if not lines:
                lines.append("- 本地库未检索到同类案例。")
            else:
                lines.insert(0, f"共检索到 {len(seen_ids)} 个相关案例：")

        else:
            # general：点名了案例就优先展示案例详情——否则会出现
            # 「工具调了 case_detail 但答案说未命中」的空回答。
            detail = first("case_detail")
            if detail:
                d = detail.data
                lines.append(f"**{d.get('title', '')}**（{d.get('decision_no', '')}，"
                             f"{d.get('decision_date', '')}）")
                lines.append(f"- 事实：{d.get('case_summary', '')}")
                lines.append(f"- 手法：{d.get('scheme', '')}")
                lines.append(f"- 规模：{d.get('amount_text', '')}")
                for s in d.get("sanctions", [])[:4]:
                    lines.append(f"- 处罚：{s.get('subject')} — {s.get('action')}，"
                                 f"{s.get('amount')}（依据：{s.get('legal_basis', '')}）")
                for e in d.get("evidence", [])[:4]:
                    lines.append(f"- 证据：{e.get('name')} — 证明：{e.get('proves', '')}")
                lines.extend(self._version_aware_lines(d, limit=2, strict_numbers=False))
            else:
                total = 0
                for r in results:
                    if not r.ok:
                        continue
                    n = len(r.data.get("hits", [])) if isinstance(r.data, dict) else 0
                    if not n:
                        continue
                    total += n
                    if r.tool == "budget_detect":
                        # 预算命中的字段名与案例命中不同，套通用模板会渲染成空行
                        lines.extend(self._format_budget_hits(r.data.get("hits", [])[:4]))
                    else:
                        lines.extend(self._format_hits(f"{r.tool} 命中",
                                                      r.data.get("hits", [])[:4]))
                if not lines:
                    lines.append("- 本地库未命中。请补充案例名、法规名或具体问题类型"
                                 "（处罚/证据/版本/超预算）。")
                else:
                    lines.insert(0, f"共命中 {total} 条（已截断展示）：")

        if not lines:
            lines.append("- 工具已执行，但没有可展示的结构化结果。")
        return "\n".join(lines)

    @staticmethod
    def _version_aware_lines(detail: Dict[str, Any], limit: int = 2,
                             *, strict_numbers: bool = True) -> List[str]:
        """法规版本感知：从 case_detail 已有字段渲染「当年适用 / 现行」对照。

        纯展示层，不查库、不改数据。字段来自 CaseQuery.case_detail 的 violations：
        applied_version / current_version / evolution_note / current_note / article_no /
        applied_articles / current_articles。数据缺失时逐项降级，不抛错。

        strict_numbers=True（默认，用于直接查库的补充路径）：过滤掉含裸金额的
        演变说明与条文，避免数字绕过算子出处校验。走算子树拿到的详情可关掉。
        """
        violations = detail.get("violations") or []
        if not violations:
            return []
        import re as _re
        amount = _re.compile(r"\d{4,}|[\d,]{4,}")  # 4 位以上裸数字（金额/超年份）

        def safe(text: str) -> bool:
            return not strict_numbers or not amount.search(text or "")

        out = ["**法规版本对照（当年适用 / 现行）**"]
        for v in violations[:limit]:
            law = v.get("law_name") or v.get("law_id", "")
            art = v.get("article_no", "")
            out.append(f"- 《{law}》{art}")
            out.append(f"  - 当年适用：{v.get('applied_version', '')}"
                       f"（{v.get('applied_status', '')}）"
                       f"｜{v.get('legal_finding', '')[:80]}")
            out.append(f"  - 现行版本：{v.get('current_version', '')}"
                       f"（{v.get('current_status', '')}）")
            if v.get("evolution_note") and safe(v["evolution_note"]):
                out.append(f"  - 版本演变：{v['evolution_note']}")
            if v.get("current_note") and safe(v["current_note"]):
                out.append(f"  - 现行规定：{v['current_note']}")
            for key, tag in (("applied_articles", "当年条文"), ("current_articles", "现行条文")):
                arts = v.get(key) or []
                if arts:
                    txt = str(arts[0].get("article_text", ""))[:100]
                    if safe(txt):
                        out.append(f"  - {tag}：{txt}")
        return out

    def _budget_law_reference(self, hits: List[Dict[str, Any]]) -> List[str]:
        """从往期案例取「当年适用法条 + 处罚参考」——主链路第三段。

        金额与条号一律从库里取，不由模型口算（本体约束 C_NO_CALC）。
        """
        out: List[str] = []
        for h in hits[:2]:
            cid = h.get("case_id") or h.get("id")
            if not cid:
                continue
            detail = self.registry.case.case_detail(
                cid, owner_entity=getattr(self.registry, "owner_entity", ""))
            if not detail:
                continue
            for v in detail.get("violations", [])[:2]:
                out.append(
                    f"- {cid}｜{v.get('law_name', '')} {v.get('article_no', '')}"
                    f"｜当年适用：{v.get('applied_version', '')}"
                    f"｜现行：{v.get('current_version', '')}"
                    f"｜定性：{v.get('legal_finding', '')[:60]}")
            sanctions = detail.get("sanctions", [])
            if sanctions:
                s = sanctions[0]
                out.append(f"  └ 处罚参考（{cid}）：{s.get('subject', '')} {s.get('action', '')}"
                           f" {s.get('amount', '')}（依据 {s.get('legal_basis', '')[:40]}）")
        if out:
            out.insert(0, "**往期案例的当年适用法条与处罚参考**")
        return out

    @staticmethod
    def _num(v: Any, default: float = 0.0) -> float:
        """金额格式化兜底：LEFT JOIN 出来的 NULL 不能直接套 :,.2f。"""
        try:
            return float(v) if v is not None else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _format_budget_hits(hits: List[Dict[str, Any]]) -> List[str]:
        """渲染客户库预算异常：科目 + 类型 + 预算/实际/超额。"""
        out = ["**客户库预算异常**"]
        label = {"over_budget": "超预算", "cross_account": "跨科目列支",
                 "no_budget": "无预算支出", "unassigned": "未挂预算编号"}
        for h in hits[:8]:
            if not isinstance(h, dict):
                out.append(f"- {h}")
                continue
            out.append(
                f"- {h.get('entity_name', '')}｜{h.get('period', '')}｜{h.get('account', '')}"
                f"｜{label.get(h.get('anomaly', ''), h.get('anomaly', ''))}"
                f"｜预算 {AuditAgent._num(h.get('budget')):,.2f}"
                f" / 实际 {AuditAgent._num(h.get('actual')):,.2f}"
                f"｜超额 {AuditAgent._num(h.get('over_amount')):,.2f}"
                f"｜报销 {h.get('actual_rows', 0)} 笔")
        return out

    @staticmethod
    def _format_hits(title: str, hits: List[Dict[str, Any]]) -> List[str]:
        out = [f"**{title}**"]
        for h in hits[:8]:
            if not isinstance(h, dict):
                out.append(f"- {h}")
                continue
            parts = [str(h[k]) for k in ("title", "name", "decision_no", "decision_date",
                                         "finding_id", "version_label", "dept")
                     if h.get(k)]
            m = h.get("match")
            if isinstance(m, dict):
                node = f"{m.get('chapter', '')} {m.get('no', '')}".strip()
                if node:
                    parts.append(node)
                detail = str(m.get("text", ""))[:100]
            else:
                detail = str(h.get("clause_text", h.get("summary", h.get("purpose", ""))))[:100]
            out.append("- " + "｜".join(parts) + (f" — {detail}" if detail else ""))
        return out
