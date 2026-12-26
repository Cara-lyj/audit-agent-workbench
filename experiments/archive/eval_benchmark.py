"""端到端审计问答评测（CoDA-Bench 式：任务 + 可复现评分）。

跑法：
    python experiments/eval_benchmark.py                 # 用规则路由评测
    python experiments/eval_benchmark.py --json           # 输出 JSON
    python experiments/eval_benchmark.py --task L01       # 只跑某条
    python experiments/eval_benchmark.py --category 法规溯源

评分口径：
    工具链命中   期望工具都成功调用 + 无禁调工具 + 指定顺序保持 + SQL 命中指定表
    案例召回     期望案例是否出现在证据里
    要素命中     关键要素是否出现在答案文本里
    路由命中     expect_intent 指定时，实际意图必须一致
    综合通过     四项全中才算通过

工具链维度细分（换模型/换路由时的可比指标）：
    tool_hit        漏调率（期望工具是否都成功调用）
    forbidden_hit   误调率（禁调工具是否被调用）
    order_hit       顺序正确性（指定工具按期望顺序出现）
    tables_hit      SQL 是否落到预期事实表
    intent_hit      本体归一后的意图是否正确

用来回答：「换成 LLM 路由之后，到底是变好还是变坏」。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import AuditAgent  # noqa: E402
from experiments.archive.eval_tasks import TASKS, Task, by_category  # noqa: E402


def _in_order(expected: tuple, actual: list) -> bool:
    """expected 是否为 actual 的子序列（允许中间夹其他工具，但不许倒序）。"""
    pos = 0
    for tool in actual:
        if pos < len(expected) and tool == expected[pos]:
            pos += 1
    return pos == len(expected)


def score_task(task: Task, ans) -> Dict[str, Any]:
    """给单条任务打分（结果 + 工具链是否走对）。"""
    called = {c["tool"] for c in ans.tool_calls}
    ok_calls = {c["tool"] for c in ans.tool_calls if c.get("ok")}
    order = [c["tool"] for c in ans.tool_calls if c.get("ok")]

    tools_hit = set(task.expect_tools) <= ok_calls
    missing_tools = sorted(set(task.expect_tools) - ok_calls)

    forbidden = sorted(called & set(task.forbid_tools))
    order_hit = _in_order(task.expect_tool_order, order)
    sql_text = " ".join(str(c.get("sql") or "") for c in ans.tool_calls)
    missing_tables = [t for t in task.expect_tables if t not in sql_text]
    tables_hit = not missing_tables
    intent_hit = not task.expect_intent or getattr(ans, "intent", "") == task.expect_intent
    toolchain_ok = (tools_hit and not forbidden and order_hit
                    and tables_hit and intent_hit)

    evidence_text = " ".join(
        f"{e.get('kind','')} {e.get('ref_id','')} {e.get('detail','')}"
        for e in ans.evidence)
    haystack = f"{ans.answer}\n{evidence_text}"

    cases_hit = all(c in evidence_text for c in task.expect_cases)
    missing_cases = [c for c in task.expect_cases if c not in evidence_text]

    laws_hit = all(w in haystack for w in task.expect_laws)
    missing_laws = [w for w in task.expect_laws if w not in haystack]

    keywords_hit = all(w in haystack for w in task.expect_keywords)
    missing_keywords = [w for w in task.expect_keywords if w not in haystack]

    passed = toolchain_ok and cases_hit and laws_hit and keywords_hit
    return {
        "id": task.id,
        "category": task.category,
        "question": task.question,
        "intent": ans.intent,
        "passed": passed,
        "tools_hit": tools_hit,
        "toolchain_ok": toolchain_ok,
        "forbidden_tools": forbidden,
        "order_hit": order_hit,
        "tables_hit": tables_hit,
        "missing_tables": missing_tables,
        "intent_hit": intent_hit,
        "missing_tools": missing_tools,
        "cases_hit": cases_hit,
        "missing_cases": missing_cases,
        "laws_hit": laws_hit,
        "missing_laws": missing_laws,
        "keywords_hit": keywords_hit,
        "missing_keywords": missing_keywords,
        "evidence_count": len(ans.evidence),
        "answer_preview": ans.answer[:160].replace("\n", " "),
    }


def run(tasks: List[Task], router_name: str = "rule") -> Dict[str, Any]:
    agent = AuditAgent()
    results = []
    try:
        for t in tasks:
            ans = agent.ask(t.question)
            r = score_task(t, ans)
            r["router"] = router_name
            results.append(r)
            flag = "PASS" if r["passed"] else "FAIL"
            detail = ""
            if not r["passed"]:
                bits = []
                if r["missing_tools"]:
                    bits.append(f"缺工具{r['missing_tools']}")
                if r["forbidden_tools"]:
                    bits.append(f"误调{r['forbidden_tools']}")
                if not r["order_hit"]:
                    bits.append("工具顺序错")
                if r["missing_tables"]:
                    bits.append(f"SQL未落表{r['missing_tables']}")
                if not r["intent_hit"]:
                    bits.append(f"意图={r['intent']}≠{t.expect_intent}")
                if r["missing_cases"]:
                    bits.append(f"缺案例{r['missing_cases']}")
                if r["missing_laws"]:
                    bits.append(f"缺法规{r['missing_laws']}")
                if r["missing_keywords"]:
                    bits.append(f"缺要素{r['missing_keywords']}")
                detail = "  ← " + "；".join(bits)
            print(f"[{flag}] {t.id} {t.category:8s} {t.question[:34]:36s} "
                  f"intent={ans.intent:12s} 证据{len(ans.evidence):3d}{detail}")
    finally:
        agent.close()

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    summary = {
        "router": router_name,
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "tool_hit_rate": round(
            sum(1 for r in results if r["tools_hit"]) / total, 4) if total else 0.0,
        "toolchain_pass_rate": round(
            sum(1 for r in results if r["toolchain_ok"]) / total, 4) if total else 0.0,
        "forbidden_call_rate": round(
            sum(1 for r in results if r["forbidden_tools"]) / total, 4) if total else 0.0,
        "order_hit_rate": round(
            sum(1 for r in results if r["order_hit"]) / total, 4) if total else 0.0,
        "tables_hit_rate": round(
            sum(1 for r in results if r["tables_hit"]) / total, 4) if total else 0.0,
        "intent_hit_rate": round(
            sum(1 for r in results if r["intent_hit"]) / total, 4) if total else 0.0,
        "case_recall_rate": round(
            sum(1 for r in results if r["cases_hit"]) / total, 4) if total else 0.0,
        "keyword_hit_rate": round(
            sum(1 for r in results if r["keywords_hit"]) / total, 4) if total else 0.0,
        "by_category": {},
    }
    cats = by_category()
    for cat, items in cats.items():
        ids = {t.id for t in items}
        sub = [r for r in results if r["id"] in ids]
        if not sub:
            continue
        summary["by_category"][cat] = {
            "total": len(sub),
            "passed": sum(1 for r in sub if r["passed"]),
            "pass_rate": round(sum(1 for r in sub if r["passed"]) / len(sub), 4),
            "toolchain_pass_rate": round(
                sum(1 for r in sub if r["toolchain_ok"]) / len(sub), 4),
            "intent_hit_rate": round(
                sum(1 for r in sub if r["intent_hit"]) / len(sub), 4),
        }
    return {"summary": summary, "results": results}


def main() -> int:
    parser = argparse.ArgumentParser(description="审计问答端到端评测")
    parser.add_argument("--task", help="只跑指定任务 ID")
    parser.add_argument("--category", help="只跑指定类别")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--out", help="把结果写入 JSON 文件")
    args = parser.parse_args()

    tasks = TASKS
    if args.task:
        tasks = [t for t in TASKS if t.id == args.task]
        if not tasks:
            print(f"没有任务 {args.task}")
            return 1
    if args.category:
        tasks = [t for t in tasks if t.category == args.category]

    report = run(tasks)
    s = report["summary"]
    print()
    print(f"=== 总览（路由：{s['router']}）===")
    print(f"  综合通过   {s['passed']}/{s['total']}  ({s['pass_rate']:.1%})")
    print(f"  工具链命中 {s['tool_hit_rate']:.1%}  ｜ 工具链全对 {s['toolchain_pass_rate']:.1%}")
    print(f"  误调 {s['forbidden_call_rate']:.1%}  ｜ 顺序 {s['order_hit_rate']:.1%}"
          f"  ｜ SQL落表 {s['tables_hit_rate']:.1%}  ｜ 路由 {s['intent_hit_rate']:.1%}")
    print(f"  案例召回   {s['case_recall_rate']:.1%}")
    print(f"  要素命中   {s['keyword_hit_rate']:.1%}")
    print("  分类别：")
    for cat, v in s["by_category"].items():
        print(f"    {cat:10s} {v['passed']}/{v['total']}  ({v['pass_rate']:.1%})"
              f"  工具链 {v['toolchain_pass_rate']:.0%}")

    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n结果已写入 {args.out}")
    elif args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
