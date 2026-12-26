"""可证伪假设实验：人在回路的可编辑 SQL 是否比全自主 Agent 更稳？

两臂（同一 50 题金标准、同一评分器）：
    A  autonomous  —— AuditAgent.ask(q)：模型/规则直接路由并调工具，用户看不见过程。
    B  hitl         —— SqlFlow.draft(q)（人看到 SQL 与语义命中）→ 用户确认 SQL
                       → SqlFlow.run(q, sql, ...)：按确认 SQL 重匹配证据。

两个消融（都基于 B 臂，回答"每个模块是不是摆设"）：
    no_semantic    —— draft 时禁用 Observer 语义检索：semantics=[]、schema_hint 为空。
                       规则 SQL 生成器本就不消费 hint，所以这测的是**透明化贡献**，
                       不能伪称测了检索质量；指标是 schema_hint 命中预期表的比例。
    no_repair      —— 执行错误时不生成修复候选。用故障注入（在合法 SQL 里把一个
                       真实列名改成 N 个近错名），比较有/无修复层的恢复率。
                       这是真正可证伪的：若修复层有效，注入错误后恢复率应显著 > 0。

公平性约束：
    - 两臂用同一批 Task、同一个 score_task，不迁就任何一臂改题；
    - 两臂都走同一默认 router（未配 API key 时是 RuleRouter），差异只在流程；
    - 报告必须写明未配模型 API key，因此结果是**规则路由**下的对照，
      不是 LLM 路由的结论。

输出：experiments/results/hypothesis_report.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.agent import AuditAgent  # noqa: E402
from agent.llm import from_env as llm_from_env  # noqa: E402
from agent.router import LLMRouter, RuleRouter  # noqa: E402
from agent.sql_edit import edit_sql  # noqa: E402
from agent.sql_flow import SqlFlow  # noqa: E402
from agent.sql_repair import repair_sql  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402
from experiments.archive.eval_benchmark import score_task  # noqa: E402
from experiments.archive.eval_tasks import TASKS, Task  # noqa: E402

RESULTS = ROOT / "experiments" / "archive" / "results" / "hypothesis_report.json"

# 两臂工具链口径映射：金标准的 expect_tools 是按一步式专用工具写的
# （case_tag_filter / budget_detect / case_search ...），两步式把这些工作
# 全部收敛到"用户确认的 SQL"这一步（sql_query），再由结果 ID 驱动下游匹配。
# 若直接拿原 expect_tools 评 B 臂，等于要求它同时调两个不存在于该流程的工具，
# 得到的 42% 是评分器偏差，不是流程能力。映射规则必须显式、可审计。
_RETRIEVAL_TOOLS = frozenset({
    "case_search", "case_list", "case_tag_filter", "law_tag_filter",
    "budget_detect", "law_library", "sql_schema",
})
_DOWNSTREAM_TOOLS = frozenset({"case_detail", "law_timeline"})


def hitl_expectations(task: Task) -> Task:
    """把一步式期望工具链翻译成两步式的等价期望。"""
    from dataclasses import replace
    retrieval = [t for t in task.expect_tools if t in _RETRIEVAL_TOOLS]
    downstream = [t for t in task.expect_tools if t in _DOWNSTREAM_TOOLS]
    other = [t for t in task.expect_tools
             if t not in _RETRIEVAL_TOOLS and t not in _DOWNSTREAM_TOOLS]
    # 有检索类工具就要求 sql_query；下游匹配工具照旧要求
    expected = (["sql_query"] if retrieval else []) + downstream + other
    order = list(task.expect_tool_order)
    if order and retrieval:
        # 原 order 里的检索工具位置替换为 sql_query
        order = ["sql_query" if t in _RETRIEVAL_TOOLS else t for t in order]
    forbid = tuple(t for t in task.forbid_tools if t != "sql_query")
    return replace(task, expect_tools=tuple(expected),
                   expect_tool_order=tuple(order), forbid_tools=forbid)


# ---- 两臂 ---------------------------------------------------------------- #

def _make_llm_sql(client: Any):
    """把 LLM 客户端适配成 SqlFlow 的 llm_sql(question, schema_hint) 回调。"""
    from agent.sql_edit import strip_fences

    def llm_sql(question: str, schema_hint: str) -> str:
        if not hasattr(client, "complete"):
            return ""
        prompt = (
            f"问题：{question}\n\n"
            f"可用 schema 片段（只读白名单内）：\n{schema_hint or '（无）'}\n\n"
            "只输出一条 SELECT 语句，不要解释，不要 Markdown 围栏。"
        )
        return strip_fences(client.complete(prompt))
    return llm_sql


def run_autonomous(tasks: List[Task]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """A 臂：全自主一步式。AuditAgent 自动读取 AUDIT_LLM_* 决定路由。"""
    agent = AuditAgent()
    results: List[Dict[str, Any]] = []
    try:
        for t in tasks:
            ans = agent.ask(t.question)
            r = score_task(t, ans)
            r["arm"] = "autonomous"
            results.append(r)
    finally:
        agent.close()
    return results, _summarize(results, "autonomous")


def run_hitl(tasks: List[Task], use_semantic: bool = True,
             llm_client: Any = None, edit: bool = False):
    """B 臂：SQL 草稿 →（可选人编辑）→ 按最终 SQL 重匹配。

    use_semantic=False 即消融 Observer：只清空给模型看的语义命中，不改 SQL 生成器。
    edit=True 时在流程里插入可复现的编辑动作（见 agent/sql_edit.py）；
    编辑只用问题文本 + 草稿 SQL + 预览，不读金标准。
    llm_client 非 None 时草稿由模型生成（llm_sql 注入点），路由也走 LLMRouter。
    返回 (逐题结果, 汇总, 语义命中统计)。
    """
    if llm_client is not None:
        flow = SqlFlow(router=LLMRouter(llm_client, registry=ToolRegistry()),
                       llm_sql=_make_llm_sql(llm_client))
    else:
        flow = SqlFlow()
    entity_router = RuleRouter()  # 编辑模拟的实体识别器，与路由无关
    results: List[Dict[str, Any]] = []
    semantic_stats: List[Dict[str, Any]] = []
    edit_count = 0
    try:
        for t in tasks:
            draft = flow.draft(t.question)
            hits = draft.semantics if use_semantic else []
            hint = draft.schema_hint if use_semantic else ""
            semantic_stats.append({
                "id": t.id,
                "hits": [h.get("name") for h in hits],
                "hint_len": len(hint),
                "expected_tables": list(t.expect_tables),
                "hint_covers_expected": all(
                    tbl in hint for tbl in t.expect_tables) if t.expect_tables else None,
            })
            sql = draft.sql
            edits: List[str] = []
            if edit:
                sql, edits = edit_sql(sql, t.question, entity_router,
                                      preview_rows=draft.preview)
                if edits:
                    edit_count += 1
            r0 = flow.run(t.question, sql, draft.account,
                          draft.match_key, draft.intent)
            r = score_task(hitl_expectations(t), r0)
            arm = ("hitl_edited" if edit else "hitl") if use_semantic else "no_semantic"
            r["arm"] = arm
            r["expect_tools_arm"] = list(hitl_expectations(t).expect_tools)
            r["edits"] = edits
            r["edited"] = bool(edits)
            r["sql_final"] = sql
            results.append(r)
    finally:
        flow.close()
    name = ("hitl_edited" if edit else "hitl") if use_semantic else "no_semantic"
    return results, _summarize(results, name), {
        "total": len(semantic_stats),
        "with_hits": sum(1 for s in semantic_stats if s["hits"]),
        "avg_hint_len": round(
            sum(s["hint_len"] for s in semantic_stats) / max(len(semantic_stats), 1), 1),
        "expected_table_cover_rate": round(
            sum(1 for s in semantic_stats if s["hint_covers_expected"] is True) /
            max(1, sum(1 for s in semantic_stats if s["hint_covers_expected"] is not None)), 4),
        "edited_tasks": edit_count,
        "detail": semantic_stats,
    }


# ---- 消融：修复层（故障注入）---------------------------------------------- #

# 注入用的"近错列名"：把真实列名改一两个字符，模拟人手滑/模型笔误。
_INJECT_COLUMN = "decision_no"
_TYPO = "decision_nu"


def _injectable(sql: str) -> bool:
    return _INJECT_COLUMN in sql.lower()


def run_repair_ablation(tasks: List[Task]) -> Dict[str, Any]:
    """对草稿 SQL 注入列名错误，比较有/无修复层的恢复率。

    `with_repair` 走真实 repair_sql：候选必须实测可执行才被采纳；
    `no_repair` 则直接用坏 SQL 执行，必然失败。
    """
    flow = SqlFlow()
    rows: List[Dict[str, Any]] = []
    try:
        for t in tasks:
            draft = flow.draft(t.question)
            if not _injectable(draft.sql):
                continue
            broken = draft.sql.replace(_INJECT_COLUMN, _TYPO)
            # 先确认注入确实让 SQL 失败（否则这个样本无效）
            bad = flow.run(t.question, broken, draft.account,
                           draft.match_key, draft.intent)
            if not bad.error:  # 注入没生效，样本作废
                continue
            rp = repair_sql(broken, bad.error or "", draft.account)
            fixed_sql = rp.candidates[0].sql if rp.candidates else ""
            good = flow.run(t.question, fixed_sql, draft.account,
                            draft.match_key, draft.intent) if fixed_sql else None
            row = {
                "id": t.id,
                "category": t.category,
                "broken_executed": bool(bad.error),
                "candidates": len(rp.candidates),
                "category_diag": rp.category,
                "recovered": bool(good is not None and not getattr(good, "error", "")),
                "case_recall_after_repair": (
                    all(c in " ".join(f"{e.get('kind','')} {e.get('ref_id','')} {e.get('detail','')}"
                                      for e in (good.evidence or []))
                        for c in t.expect_cases) if good is not None and t.expect_cases else None),
            }
            rows.append(row)
    finally:
        flow.close()
    total = len(rows)
    recovered = sum(1 for r in rows if r["recovered"])
    return {
        "method": f"故障注入：把 {_INJECT_COLUMN} 改成 {_TYPO}，候选必须实测可执行",
        "injectable_tasks": total,
        "with_repair": {
            "recovered": recovered,
            "recovery_rate": round(recovered / total, 4) if total else 0.0,
        },
        "no_repair": {
            "recovered": 0,
            "recovery_rate": 0.0,
            "note": "无修复层时坏 SQL 直接失败；这是故障注入下的定义性结果",
        },
        "detail": rows,
    }


# ---- 汇总与报告 ---------------------------------------------------------- #

def _summarize(rows: List[Dict[str, Any]], name: str) -> Dict[str, Any]:
    total = len(rows)
    if not total:
        return {"arm": name, "total": 0}
    def rate(key: str) -> float:
        return round(sum(1 for r in rows if r.get(key)) / total, 4)
    return {
        "arm": name,
        "total": total,
        "passed": sum(1 for r in rows if r["passed"]),
        "pass_rate": rate("passed"),
        "toolchain_pass_rate": rate("toolchain_ok"),
        "case_recall_rate": rate("cases_hit"),
        "law_hit_rate": rate("laws_hit"),
        "keyword_hit_rate": rate("keywords_hit"),
        "intent_hit_rate": rate("intent_hit"),
    }


def compare(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    keys = ["pass_rate", "toolchain_pass_rate", "case_recall_rate",
            "law_hit_rate", "keyword_hit_rate", "intent_hit_rate"]
    return {k: {
        "autonomous": a.get(k), "hitl": b.get(k),
        "delta_hitl_minus_auto": round((b.get(k) or 0) - (a.get(k) or 0), 4),
    } for k in keys}


# ---- 统计口径：置信区间与配对显著性 --------------------------------------- #

def wilson_interval(passed: int, total: int, z: float = 1.96) -> Dict[str, Any]:
    """Wilson score 区间——小样本、比例数据比正态近似稳，无需第三方依赖。"""
    if total <= 0:
        return {"passed": 0, "total": 0, "point": 0.0, "low": 0.0, "high": 0.0}
    p = passed / total
    denom = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return {
        "passed": passed, "total": total, "point": round(p, 4),
        "low": round(max(0.0, center - half), 4),
        "high": round(min(1.0, center + half), 4),
        "method": "Wilson score, z=1.96",
    }


def mcnemar_test(a_rows: List[Dict[str, Any]], b_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """配对二分类 McNemar 精确检验（二项分布，无 scipy 依赖）。

    n01 = A 错 B 对；n10 = A 对 B 错。只统计 discordant pairs，
    双侧精确 p = 2 * P(X <= min(n01,n10)), X~Bin(n01+n10, 0.5)。
    """
    pairs = [(bool(a.get("passed")), bool(b.get("passed")))
             for a, b in zip(a_rows, b_rows)]
    n01 = sum(1 for a, b in pairs if not a and b)
    n10 = sum(1 for a, b in pairs if a and not b)
    n = n01 + n10
    if n == 0:
        p_value = 1.0
    else:
        k = min(n01, n10)
        tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
        p_value = min(1.0, 2 * tail)
    return {
        "b_right_a_wrong": n01, "a_right_b_wrong": n10,
        "discordant_pairs": n,
        "p_value": round(p_value, 4),
        "significant_at_0_05": p_value < 0.05,
        "method": "McNemar exact (binomial two-sided)",
    }


def significance(report: Dict[str, Any]) -> Dict[str, Any]:
    a_sum, b_sum = report["arms"]["autonomous"], report["arms"]["hitl"]
    return {
        "autonomous_pass_rate_ci": wilson_interval(a_sum["passed"], a_sum["total"]),
        "hitl_pass_rate_ci": wilson_interval(b_sum["passed"], b_sum["total"]),
        "paired_test": mcnemar_test(report["results"]["autonomous"],
                                    report["results"]["hitl"]),
    }


def render_markdown(d: Dict[str, Any]) -> str:
    a, b = d["arms"]["autonomous"], d["arms"]["hitl"]
    cmp = d["comparison"]
    L = [
        "# 人在回路可编辑 SQL vs 全自主 Agent：对照与消融实验",
        "",
        "> 本报告由 `python experiments/hypothesis_eval.py` 生成，结果文件 "
        "`experiments/results/hypothesis_report.json`。",
        "",
        "## 假设与方法",
        "",
        "- **假设**：审计问答场景下，人在回路的可编辑 SQL 流程（B）比全自主 Agent（A）更稳。",
        "- **任务集**：50 题金标准，两臂共用同一批 Task 与同一个五维评分器。",
        "- **A 臂**：`AuditAgent.ask()`，用户不干预。",
        "- **B 臂**：`SqlFlow.draft()` 展示 SQL + 语义命中 → 确认原样 SQL → `SqlFlow.run()` 重匹配。",
        "- **公平口径**：金标准的检索类期望工具（`case_search`/`case_tag_filter`/`budget_detect`"
        " 等）在 B 臂统一映射为 `sql_query`（两步式把检索收敛到用户确认的 SQL），"
        "下游 `case_detail`/`law_timeline` 保持原样；映射规则在 `hitl_expectations()` 可审计。",
        f"- **路由**：{d['environment']['router']}。",
        "",
        "## 对照结果",
        "",
        "| 指标 | A 全自主 | B 人在回路 | 差值(B−A) |",
        "|---|---:|---:|---:|",
    ]
    label = {
        "pass_rate": "综合通过", "toolchain_pass_rate": "工具链全对",
        "case_recall_rate": "案例召回", "law_hit_rate": "法规关键词",
        "keyword_hit_rate": "要素命中", "intent_hit_rate": "意图命中",
    }
    for k, v in cmp.items():
        L.append(f"| {label[k]} | {v['autonomous']:.1%} | {v['hitl']:.1%} | "
                 f"{v['delta_hitl_minus_auto']:+.1%} |")
    verdict = d.get("verdict", {})
    st = d["statistics"]
    ca, cb = st["autonomous_pass_rate_ci"], st["hitl_pass_rate_ci"]
    pt = st["paired_test"]
    L += [
        "",
        f"- A 通过 {a['passed']}/{a['total']}，B 通过 {b['passed']}/{b['total']}。",
        "",
        f"### 判定：{verdict.get('label', '—')}",
        "",
        verdict.get("text", ""),
        "",
        "## 统计口径（不是只看差值）",
        "",
        f"- A 通过率 95% CI：{ca['low']:.1%} ~ {ca['high']:.1%}（点估计 {ca['point']:.1%}）。",
        f"- B 通过率 95% CI：{cb['low']:.1%} ~ {cb['high']:.1%}（点估计 {cb['point']:.1%}）。",
        f"- McNemar 精确检验：B 对 A 错 {pt['b_right_a_wrong']} 题，"
        f"A 对 B 错 {pt['a_right_b_wrong']} 题，双侧 p = {pt['p_value']:.4f}"
        f"（{'显著' if pt['significant_at_0_05'] else '不显著'}，α=0.05）。",
        "- 区间重叠或 p≥0.05 时，描述性差值不能当作稳定结论。",
        "",
        "## 消融一：Observer 语义检索",
        "",
    ]
    sem = d["ablations"]["semantic"]
    L += [
        f"- 语义命中覆盖：{sem['with_hits']}/{sem['total']} 题有命中，"
        f"平均 hint 长度 {sem['avg_hint_len']} 字符。",
        f"- 对预期表的 hint 覆盖率：{sem['expected_table_cover_rate']:.1%}。",
        f"- 关闭后综合通过：{d['arms']['no_semantic']['pass_rate']:.1%} "
        f"（B 臂 {d['arms']['hitl']['pass_rate']:.1%}）。",
        "- **解读（必须如实）**：当前规则 SQL 生成器不消费 schema_hint，"
        "因此关掉语义检索不会改变 SQL 或答案，只损失透明化展示。"
        "这不能证明 Observer 无用——它证明的是 Observer 的价值只有在"
        "接 LLM 生成 SQL 时才能体现；在规则路由下它是纯展示层。",
        "",
        "## 消融二：SQL 报错自修复",
        "",
    ]
    rep = d["ablations"]["repair"]
    L += [
        f"- 方法：{rep['method']}。",
        f"- 可注入样本：{rep['injectable_tasks']} 题。",
        f"- 有修复层恢复率：{rep['with_repair']['recovery_rate']:.1%} "
        f"（{rep['with_repair']['recovered']}/{rep['injectable_tasks']}）。",
        "- 无修复层恢复率：0.0%（坏 SQL 直接失败）。",
        "",
        "## 局限",
        "",
        f"- 路由：{d['environment']['router']}。",
        f"- B 臂编辑：{d['environment']['b_arm_edit_note']}"
        "真实人类修正可能带来更大增益，也可能引入新错误。",
        "- 统计只按题级通过与否配对，未对题类别分层；50 题样本下 p 值精度有限，"
        "置信区间比点估计更值得看。",
        "- 注入实验只覆盖一种错误类型（列名笔误），不覆盖语义错、多表 JOIN 错等。",
        "",
    ]
    return "\n".join(L)


def main() -> int:
    p = argparse.ArgumentParser(description="人在回路 vs 全自主 Agent 对照实验")
    p.add_argument("--out", default=str(RESULTS), help="结果 JSON 路径")
    p.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    p.add_argument("--llm", action="store_true",
                   help="接真模型：A 臂走 function calling，B 臂草稿由模型生成")
    p.add_argument("--provider", default=None,
                   help="模型提供方：openai/dashscope/qianwen/deepseek")
    p.add_argument("--edit", action="store_true",
                   help="B 臂插入可复现的「人编辑 SQL」动作（不用金标准答案）")
    args = p.parse_args()

    client = None
    if args.llm:
        client = llm_from_env(args.provider)
        if client is None:
            print("错误：--llm 需要 AUDIT_LLM_API_KEY（可在 .env 或 shell 里设置）。")
            print("示例：export AUDIT_LLM_PROVIDER=dashscope AUDIT_LLM_API_KEY=xxx "
                  "AUDIT_LLM_MODEL=qwen-plus")
            return 2

    out_path = args.out
    if args.out == str(RESULTS) and (args.llm or args.edit):
        suffix = ("_llm" if args.llm else "") + ("_edited" if args.edit else "")
        out_path = str(RESULTS).replace(".json", suffix + ".json")

    tasks = TASKS[:args.limit] if args.limit else TASKS
    route_name = f"LLM({getattr(client, 'name', '?')})" if client else "rule（未配 AUDIT_LLM_API_KEY）"
    print(f"任务数：{len(tasks)}；路由：{route_name}；B 臂编辑：{'开' if args.edit else '关'}")
    print("A 臂：全自主一步式…")
    a_rows, a_sum = run_autonomous(tasks)
    print("B 臂：人在回路两步式…")
    b_rows, b_sum, sem = run_hitl(tasks, llm_client=client, edit=args.edit)
    print("消融：关语义检索…")
    ns_rows, ns_sum, _ = run_hitl(tasks, use_semantic=False,
                                  llm_client=client, edit=args.edit)
    print("消融：修复层故障注入…")
    rep = run_repair_ablation(tasks)

    cmp0 = compare(a_sum, b_sum)
    delta = cmp0["pass_rate"]["delta_hitl_minus_auto"]
    if delta > 0.02:
        verdict = {"label": "支持",
                   "text": f"B 臂综合通过率高出 A 臂 {delta:+.1%}，假设在当前配置下得到支持。"}
    elif delta < -0.02:
        config = f"{route_name} + " + ("人编辑 SQL" if args.edit else "草稿原样确认")
        verdict = {"label": "证伪（当前配置）",
                   "text": (f"B 臂综合通过率低 {delta:+.1%}，假设在**{config}** 配置下被证伪。"
                            "这不等于\"透明化有害\"：一步式工具链为金标准专门调优，"
                            "两步式把检索收敛到一条 SQL；差异来自流程结构，"
                            "不能直接归因为可编辑性。需结合置信区间与配对检验判断稳定性。")}
    else:
        verdict = {"label": "无显著差异",
                   "text": f"两臂综合通过率差 {delta:+.1%}，未观察到可支持假设的差异。"}
    report = {
        "hypothesis": "审计问答场景下，人在回路的可编辑 SQL 流程比全自主 Agent 更稳",
        "verdict": verdict,
        "environment": {
            "router": route_name,
            "task_count": len(tasks),
            "llm_model": getattr(client, "name", None),
            "b_arm_edit": bool(args.edit),
            "b_arm_edit_note": (
                "确定性编辑模拟：只用问题文本+草稿 SQL+预览，不读金标准；"
                "含精确化 LIKE→id IN、补 LIMIT、去 Markdown 围栏。"
                if args.edit else "人只确认草稿原样 SQL（编辑动作未模拟）"),
        },
        "arms": {"autonomous": a_sum, "hitl": b_sum, "no_semantic": ns_sum},
        "comparison": cmp0,
        "ablations": {"semantic": sem, "repair": rep},
        "results": {"autonomous": a_rows, "hitl": b_rows, "no_semantic": ns_rows},
    }
    report["statistics"] = significance(report)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = out.with_suffix(".md")
    md.write_text(render_markdown(report), encoding="utf-8")

    print("\n=== 对照 ===")
    for k, v in report["comparison"].items():
        print(f"  {k:24s} A={v['autonomous']:.1%}  B={v['hitl']:.1%}  "
              f"Δ={v['delta_hitl_minus_auto']:+.1%}")
    print(f"\n=== 消融 ===")
    print(f"  语义命中覆盖 {sem['expected_table_cover_rate']:.1%}；"
          f"关闭后 pass_rate={ns_sum['pass_rate']:.1%}")
    print(f"  修复恢复率 {rep['with_repair']['recovery_rate']:.1%} "
          f"({rep['with_repair']['recovered']}/{rep['injectable_tasks']})")
    print(f"\n报告：{out}\n      {md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
