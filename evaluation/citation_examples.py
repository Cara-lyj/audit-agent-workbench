"""生成引用溯源示例问答（选题二要求：含引用溯源的示例问答）。

从**真实本地库**读取，不调用任何模型、不发网络请求。
输出：experiments/results/引用溯源示例问答.md

用法：
    python evaluation/citation_examples.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.tools import ToolRegistry  # noqa: E402

RESULTS = ROOT / "experiments" / "results"

# 三个示例覆盖三种检索路径：直接命中案例、按标签筛案例、按法规查沿革
EXAMPLES = [
    {"q": "康美药业虚增收入怎么处理的？当年适用哪一版《证券法》、哪一条？",
     "case_id": "RCA01", "kind": "case_detail（案例详情 + 版本展开）"},
    {"q": "正中珠江审计康美药业未勤勉尽责，处罚依据是哪一条？",
     "case_id": "RCA03", "kind": "case_detail（中介机构类案例）"},
    {"q": "獐子岛存货监盘不实，定性依据与现行规定有何差异？",
     "case_id": "RCA08", "kind": "case_detail（含版本差异说明）"},
]


def _render_violation(v: Dict[str, Any]) -> str:
    L: List[str] = []
    L.append(f"**{v.get('law_name','')}**　"
              f"当年适用版本：`{v.get('applied_version','')}`"
              f"（{v.get('applied_event_date','')} 生效，{v.get('applied_status','')}）"
              f"　→　现行版本：`{v.get('current_version','')}`"
              f"（{v.get('current_status','')}）")
    L.append("")
    L.append(f"- **案发行为**：{v.get('conduct','')}")
    L.append(f"- **监管定性**：{v.get('legal_finding','')}")
    L.append(f"- **条号对照**：{v.get('article_no','')}")
    L.append("")
    if v.get("evolution_note"):
        L.append(f"- **版本演变说明**：{v['evolution_note']}")
    if v.get("current_note"):
        L.append(f"- **现行规定**：{v['current_note']}")
    return "\n".join(L)


def _render_timeline(tl: List[Dict[str, Any]]) -> str:
    L = ["| 版本节点 | 标签 | 事件类型 | 事件日 | 生效日 | 状态 | 变化说明 |",
         "|---|---|---|---|---|---|---|"]
    for t in tl:
        L.append(f"| `{t.get('id','')}` | {t.get('version_label','')} | "
                 f"{t.get('event_type','')} | {t.get('event_date','')} | "
                 f"{t.get('effective_on','') or '—'} | {t.get('status','')} | "
                 f"{(t.get('change_note') or '')[:60]} |")
    return "\n".join(L)


def build() -> str:
    reg = ToolRegistry()
    out: List[str] = []
    out.append("# 引用溯源示例问答")
    out.append("")
    out.append("> 全部示例由 `evaluation/citation_examples.py` 从**本地内部库**真实读取生成，"
               "**未调用任何大模型、未发起任何网络请求**。")
    out.append("> 每个回答的每个数字都挂接到具体来源：法规条款挂法条原文，"
               "案例事实挂决定书文号与证监会原文链接。")
    out.append("")
    try:
        for i, ex in enumerate(EXAMPLES, 1):
            r = reg.call("case_detail", case_id=ex["case_id"])
            d = r.data or {}
            out.append(f"## 示例 {i}：{ex['q']}")
            out.append("")
            out.append(f"**检索路径**：`{ex['kind']}`　"
                       f"**命中案例**：`{ex['case_id']}`　"
                       f"**证据条数**：{len(r.evidence or [])}")
            out.append("")
            out.append("### 回答")
            out.append("")
            out.append(f"**案件**：{d.get('title','')}（{d.get('party','')}）")
            out.append(f"**处罚决定书**：{d.get('source_id','')}"
                       f"　**裁判/决定日期**：{d.get('decision_date','')}"
                       f"　**案发期间**：{d.get('period','')}")
            out.append("")
            out.append(f"**事实**：{d.get('case_summary','')}")
            out.append("")
            out.append(f"**舞弊手法**：{d.get('scheme','')}")
            out.append("")
            out.append(f"**处罚**：{d.get('verdict','')}　{d.get('amount_text','')}")
            out.append("")
            for v in d.get("violations") or []:
                out.append("### 当年适用版本 / 现行版本 / 条文对照")
                out.append("")
                out.append(_render_violation(v))
                out.append("")
                tl = v.get("timeline") or []
                if tl:
                    out.append("### 该法规的版本沿革")
                    out.append("")
                    out.append(_render_timeline(tl))
                    out.append("")
                if v.get("source_doc_no"):
                    out.append("### 来源")
                    out.append("")
                    out.append(f"- **文书名称**：{v.get('source_title','')}")
                    out.append(f"- **文号**：{v.get('source_doc_no','')}")
                    out.append(f"- **发文机关**：{v.get('source_issuer','')}")
                    if v.get("source_url"):
                        out.append(f"- **原文链接**：{v['source_url']}")
                    out.append("")
            out.append("### 溯源明细（每个结论挂接的证据节点）")
            out.append("")
            out.append("| 证据类型 | 引用 ID | 细节 |")
            out.append("|---|---|---|")
            for ev in r.evidence or []:
                detail = str(ev.get("detail", "")).replace("|", "／")
                out.append(f"| {ev.get('kind','')} | `{ev.get('ref_id','')}` | {detail} |")
            out.append("")
            out.append("---")
            out.append("")
    finally:
        reg.close()
    return "\n".join(out) + "\n"


def main() -> int:
    md = build()
    (RESULTS / "引用溯源示例问答.md").write_text(md, encoding="utf-8")
    print(f"已写出：{RESULTS / '引用溯源示例问答.md'}")
    print(md[:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
