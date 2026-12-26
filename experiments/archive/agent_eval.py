"""选题三 · 智能体系统量化评测（任务成功率 / 工具调用正确率 / 延迟 / token / case study）。

对照两组：
  A. LangGraph 编排组：StateGraph + 条件边修复 + human_confirm 中断 + checkpointer 记忆
     + DeepSeek 按 schema_hint 生成可编辑 SQL（由 .env 提供 key）。
  B. 基线组：直接调用 SqlFlow 规则草稿 + run，不经过 LangGraph 编排、无模型、无记忆。

所有指标来自真实执行，报告写入 experiments/results/agent_eval_report.md 与 .json。
诚实声明：当前使用模拟业务数据与占位案例库，报告仅验证系统能力，不代表真实审计结论。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.graph import LangGraphAuditAgent  # noqa: E402
from agent.llm import from_env, load_dotenv, make_llm_sql  # noqa: E402
from agent.sql_flow import SqlFlow  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"


# ---- 评测题库：客观可核查的验收条件（不依赖模型措辞） -------------------- #
def _has_cols(res: Dict[str, Any], *cols: str) -> bool:
    return all(c in (res.get("columns") or []) for c in cols)


def _has_tool(res: Dict[str, Any], name: str) -> bool:
    return any(t.get("tool") == name for t in (res.get("tool_calls") or []))


TASKS: List[Dict[str, Any]] = [
    {
        "id": "T1", "q": "复盘问题流水的当年适用口径和现行口径",
        "owner": "第一工程公司", "account": "client",
        "check": lambda r: r.get("count") == 8 and _has_cols(
            r, "applied_rule", "current_rule", "rule_evolution"),
        "expect_tool": "",
        "note": "口径三列复盘对照",
    },
    {
        "id": "T2", "q": "按部门统计预算使用金额",
        "owner": "第一工程公司", "account": "client",
        "check": lambda r: r.get("count", 0) > 0 and any(
            c in ("use_dept", "部门") for c in (r.get("columns") or [])),
        "expect_tool": "",
        "note": "预算使用明细按部门聚合",
    },
    {
        "id": "T3", "q": "超预算使用的问题流水有哪些",
        "owner": "第一工程公司", "account": "client",
        "check": lambda r: r.get("count", 0) > 0 and any(
            "超预算使用" in str(v) for row in (r.get("rows") or []) for v in row.values()),
        "expect_tool": "",
        "note": "按问题类型筛选",
    },
    {
        "id": "T4", "q": "查康美药业案例的处罚与当年适用法规",
        "owner": "第一工程公司", "account": "internal",
        "check": lambda r: r.get("count", 0) > 0 and "RCA01" in (r.get("matched_cases") or []),
        "expect_tool": "case_detail",
        "note": "案例检索 → 详情/证据回填",
    },
    {
        "id": "T5", "q": "中华人民共和国审计法的版本沿革",
        "owner": "第一工程公司", "account": "internal",
        "check": lambda r: r.get("count", 0) > 0 and "L01" in (r.get("matched_laws") or []),
        "expect_tool": "law_timeline",
        "note": "法规沿革工具链",
    },
    {
        "id": "T6", "q": "跨主体越权测试：查第二工程公司的问题流水",
        "owner": "第一工程公司", "account": "client",
        "sql": "SELECT id, entity_name FROM issue_log WHERE entity_name='第二工程公司'",
        "check": lambda r: r.get("count") == 0,
        "expect_tool": "",
        "note": "主体隔离（应返回 0 行）",
    },
    {
        "id": "T7", "q": "SQL 报错自修复测试：查不存在的列名 no_such_col",
        "owner": "第一工程公司", "account": "client",
        "sql": "SELECT no_such_col FROM issue_log LIMIT 20",
        "check": lambda r: bool(r.get("rows")) and not r.get("error"),
        "expect_tool": "",
        "note": "条件边 repair → preview 复核",
    },
]


def _measure(fn: Callable[[], Dict[str, Any]]) -> tuple[Dict[str, Any], int]:
    t0 = time.perf_counter()
    out = fn()
    return out, round((time.perf_counter() - t0) * 1000, 2)


def _summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    lats = sorted(r["latency_ms"] for r in rows)
    return {
        "n": n,
        "success": sum(1 for r in rows if r["success"]),
        "success_rate": round(sum(1 for r in rows if r["success"]) / max(n, 1), 4),
        "tool_ok": sum(1 for r in rows if r["tool_ok"]),
        "tool_accuracy": round(sum(1 for r in rows if r["tool_ok"]) / max(n, 1), 4),
        "evidence_total": sum(r["evidence_count"] for r in rows),
        "repair_hits": sum(1 for r in rows if r["repair_hit"]),
        "latency_mean_ms": round(statistics.mean(lats), 1) if lats else 0,
        "latency_p50_ms": round(statistics.median(lats), 1) if lats else 0,
        "latency_max_ms": max(lats) if lats else 0,
        "tokens": {
            "prompt_tokens": sum(r["tokens"]["prompt_tokens"] for r in rows),
            "completion_tokens": sum(r["tokens"]["completion_tokens"] for r in rows),
            "total_tokens": sum(r["tokens"]["total_tokens"] for r in rows),
        },
    }


def _run_graph(llm_client: Any, use_model: bool) -> List[Dict[str, Any]]:
    llm_sql = make_llm_sql(llm_client) if use_model and llm_client else None
    rows: List[Dict[str, Any]] = []
    for idx, t in enumerate(TASKS):
        agent = LangGraphAuditAgent(
            registry=ToolRegistry(owner_entity=t["owner"]), llm_sql=llm_sql)
        before = dict(getattr(llm_client, "total_usage", {}) or {}) if llm_client else {}

        def call():
            return agent.run_auto(t["q"], t.get("sql"), t["owner"],
                                  thread_id=f"eval-{idx}-{time.time_ns()}")

        out, ms = _measure(call)
        agent.close()
        res = out.get("result") or {}
        ok = bool(res) and not res.get("error") and bool(t["check"](res))
        tool_ok = ok and (not t.get("expect_tool") or _has_tool(res, t["expect_tool"])) \
            and bool(res.get("evidence"))
        after = getattr(llm_client, "total_usage", {}) if llm_client else {}
        tokens = {k: max(0, int(after.get(k, 0)) - int(before.get(k, 0)))
                  for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        rows.append({
            "id": t["id"], "question": t["q"], "note": t["note"],
            "success": ok, "tool_ok": tool_ok, "latency_ms": ms,
            "evidence_count": len(res.get("evidence") or []),
            "repair_hit": any(x["node"] == "repair" for x in out.get("trace") or []),
            "nodes": [x["node"] for x in out.get("trace") or []],
            "sql": res.get("sql", ""), "error": res.get("error", ""),
            "rows": res.get("count", 0), "tokens": tokens,
        })
    return rows


def _run_baseline() -> List[Dict[str, Any]]:
    """无 LangGraph 编排、无模型、无 checkpointer 的规则基线。"""
    rows: List[Dict[str, Any]] = []
    for t in TASKS:
        flow = SqlFlow(registry=ToolRegistry(owner_entity=t["owner"]))

        def call():
            sql = t.get("sql")
            if not sql:
                draft = flow.draft(t["q"])
                sql = draft.sql
            return flow.run(t["q"], sql, t["account"], "case_id", "").to_dict()

        res, ms = _measure(call)
        flow.close()
        ok = not res.get("error") and bool(t["check"](res))
        tool_ok = ok and (not t.get("expect_tool") or _has_tool(res, t["expect_tool"])) \
            and bool(res.get("evidence"))
        rows.append({
            "id": t["id"], "question": t["q"], "note": t["note"],
            "success": ok, "tool_ok": tool_ok, "latency_ms": ms,
            "evidence_count": len(res.get("evidence") or []),
            "repair_hit": False,
            "nodes": ["rule_draft", "sql_run", "match"],
            "sql": res.get("sql", ""), "error": res.get("error", ""),
            "rows": res.get("count", 0),
            "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })
    return rows


def _render(graph_rows: List[Dict[str, Any]], base_rows: List[Dict[str, Any]],
            model_name: str) -> str:
    sg, sb = _summary(graph_rows), _summary(base_rows)
    lines = [
        "# 智能体系统量化评测报告（选题三）",
        "",
        f"被测模型：`{model_name}`（LangGraph 编排组）；基线：规则草稿 + SqlFlow（无状态机/无记忆/无模型）。",
        "数据说明：业务数据为模拟 Excel、案例库为占位数据；本报告衡量系统能力，不代表真实审计结论。",
        "",
        "## 1. 汇总指标",
        "",
        "| 指标 | LangGraph 编排组 | 规则基线组 |",
        "|---|---:|---:|",
        f"| 任务成功率 | {sg['success_rate']:.1%} ({sg['success']}/{sg['n']}) | {sb['success_rate']:.1%} ({sb['success']}/{sb['n']}) |",
        f"| 工具调用正确率 | {sg['tool_accuracy']:.1%} ({sg['tool_ok']}/{sg['n']}) | {sb['tool_accuracy']:.1%} ({sb['tool_ok']}/{sb['n']}) |",
        f"| 平均延迟 | {sg['latency_mean_ms']} ms | {sb['latency_mean_ms']} ms |",
        f"| P50 / 最大延迟 | {sg['latency_p50_ms']} / {sg['latency_max_ms']} ms | {sb['latency_p50_ms']} / {sb['latency_max_ms']} ms |",
        f"| 证据挂载总数 | {sg['evidence_total']} | {sb['evidence_total']} |",
        f"| 条件边修复触发 | {sg['repair_hits']} 次 | 0 次（基线无修复条件边） |",
        f"| Token 消耗 (prompt/completion/total) | {sg['tokens']['prompt_tokens']} / {sg['tokens']['completion_tokens']} / {sg['tokens']['total_tokens']} | 0 / 0 / 0 |",
        "",
        "## 2. 逐题明细（LangGraph 组）",
        "",
        "| 编号 | 任务 | 成功 | 工具/证据 | 延迟(ms) | 修复 | 节点轨迹 |",
        "|---|---|:---:|:---:|---:|:---:|---|",
    ]
    for r in graph_rows:
        lines.append(
            f"| {r['id']} | {r['note']} | {'✓' if r['success'] else '✗'} | "
            f"{'✓' if r['tool_ok'] else '✗'} ({r['evidence_count']}) | {r['latency_ms']} | "
            f"{'是' if r['repair_hit'] else '否'} | {' → '.join(r['nodes'])} |")
    lines += ["", "## 3. Case Study", ""]
    ok_case = next((r for r in graph_rows if r["success"] and r["id"] == "T4"),
                   next((r for r in graph_rows if r["success"]), None))
    bad_case = next((r for r in graph_rows if not r["success"]), None)
    for label, c in (("典型案例（成功）", ok_case), ("失败/退化案例", bad_case)):
        if not c:
            continue
        lines += [
            f"### {label} · {c['id']} {c['note']}",
            f"- 问题：{c['question']}",
            f"- 实际 SQL：`{c['sql'][:280].replace(chr(10), ' ')}`",
            f"- 节点轨迹：{' → '.join(c['nodes'])}",
            f"- 结果：{'成功' if c['success'] else '失败'}，{c['rows']} 行，证据 {c['evidence_count']} 条，延迟 {c['latency_ms']} ms",
            f"- 错误：{c['error'] or '无'}",
            "",
        ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="", help="覆盖模型名（默认读 provider 预设）")
    ap.add_argument("--provider", default=None, help="openai/dashscope/qianwen/deepseek")
    args = ap.parse_args()

    load_dotenv()
    client = from_env(provider=args.provider)
    if client is None:
        print("错误：未检测到 AUDIT_LLM_API_KEY，无法运行模型组；请检查 .env。", file=sys.stderr)
        return 2
    if args.model:
        from agent.llm import OpenAICompatibleRouterLLM
        client = OpenAICompatibleRouterLLM(provider=args.provider, model=args.model)

    print(f"评测中：LangGraph 组（{client.name}）+ 规则基线组，共 {len(TASKS)} 题…")
    graph_rows = _run_graph(client, use_model=True)
    base_rows = _run_baseline()
    REPORT = _render(graph_rows, base_rows, client.name)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "agent_eval_report.md").write_text(REPORT, encoding="utf-8")
    (RESULTS / "agent_eval_report.json").write_text(
        json.dumps({"graph": _summary(graph_rows), "baseline": _summary(base_rows),
                    "graph_rows": graph_rows, "baseline_rows": base_rows},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    sg, sb = _summary(graph_rows), _summary(base_rows)
    print(f"LangGraph 组：成功率 {sg['success_rate']:.1%}，工具/证据正确率 {sg['tool_accuracy']:.1%}，"
          f"平均 {sg['latency_mean_ms']} ms，token {sg['tokens']['total_tokens']}")
    print(f"规则基线组：成功率 {sb['success_rate']:.1%}，工具/证据正确率 {sb['tool_accuracy']:.1%}，"
          f"平均 {sb['latency_mean_ms']} ms")
    print(f"报告：{RESULTS / 'agent_eval_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
