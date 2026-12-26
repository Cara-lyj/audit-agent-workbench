"""命令行入口：python -m agent.ask "你的问题"

    python -m agent.ask "康美药业当时依据哪一版证券法？"
    python -m agent.ask --json "2021年有几个审计机构被处罚？"
    python -m agent.ask --interactive
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import List

from .agent import AuditAgent, BOUNDARY


def render(ans) -> str:
    L: List[str] = []
    L.append(f"问：{ans.question}")
    L.append(f"意图：{ans.intent}　命中术语：{', '.join(ans.terms) or '—'}")
    if ans.detected_cases:
        L.append(f"识别案例：{', '.join(ans.detected_cases)}")
    if ans.detected_laws:
        L.append(f"识别法规：{', '.join(ans.detected_laws)}")
    calls = "；".join(f"{c['tool']}({', '.join(f'{k}={v}' for k, v in c['args'].items())})"
                      f"{'✓' if c['ok'] else '✗'}" for c in ans.tool_calls)
    L.append(f"工具调用：{calls or '—'}")
    L.append("")
    L.append(ans.answer)
    L.append("")
    L.append(f"证据（{len(ans.evidence)} 条，verified={ans.verified}）：")
    for e in ans.evidence[:10]:
        L.append(f"  [{e['kind']}] {e['ref_id']}｜{e['detail']}"
                 + (f"｜{e['url']}" if e.get("url") else ""))
    if not ans.evidence:
        L.append("  （无）")
    for lim in ans.limitations:
        L.append(f"提示：{lim}")
    L.append("")
    L.append(f"边界：{BOUNDARY}")
    return "\n".join(L)


def main() -> int:
    parser = argparse.ArgumentParser(description="本地审计 Agent 问答")
    parser.add_argument("question", nargs="?", help="要问的问题")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    parser.add_argument("-i", "--interactive", action="store_true", help="交互模式")
    args = parser.parse_args()

    agent = AuditAgent()
    try:
        if args.interactive:
            print("本地审计 Agent（输入 exit / quit 退出）\n")
            while True:
                try:
                    q = input("> ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if q.lower() in ("exit", "quit", "q"):
                    break
                if not q:
                    continue
                ans = agent.ask(q)
                print("\n" + (json.dumps(ans.to_dict(), ensure_ascii=False, indent=2)
                              if args.json else render(ans)) + "\n")
            return 0

        if not args.question:
            parser.print_help()
            return 1

        ans = agent.ask(args.question)
        print(json.dumps(ans.to_dict(), ensure_ascii=False, indent=2) if args.json else render(ans))
        return 0 if ans.verified else 3
    finally:
        agent.close()


if __name__ == "__main__":
    raise SystemExit(main())
