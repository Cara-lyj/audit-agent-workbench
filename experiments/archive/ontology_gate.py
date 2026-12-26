"""本体候选配对门控（EvoOntology 式 pairing gate）。

ontology_evolve.py 只负责挖候选，不发布；本模块负责"候选值不值得并入本体"的判定：

    候选 + 目标术语  →  成对跑评测  →  通过才晋升到 agent/ontology_overlay.json

为什么不能简单要求"跑赢基线"：金标准回归集在扩到 50 题前后都接近饱和，
单纯比较通过率会让无关候选也有机会"不输即通过"。因此门控由两部分组成：

    1. 回归集（50 题）：patched 本体必须零退化——原来过的题仍要过；
    2. 候选探针：用候选词构造路由题，patched 必须比 baseline 严格多过一题。
       探针只评"术语归一是否把问题路由到正确意图"，不评关键词搜索能否命中案例
       （搜索本身就能搜到词，测不出本体的价值）。

候选来源、探针期望、晋升记录全部落盘，可复现；默认只出报告，
必须显式 --apply 才写覆盖层——保留人在回路的最后一闸。

用法：
    python experiments/ontology_gate.py                 # 全量候选，只出报告
    python experiments/ontology_gate.py --candidate 销售退回
    python experiments/ontology_gate.py --apply         # 通过者晋升到覆盖层
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent.ontology as onto_mod  # noqa: E402
from agent import AuditAgent  # noqa: E402
from agent.ontology import MAPPINGS, effective_tag_aliases, effective_terms  # noqa: E402
from experiments.archive.eval_benchmark import score_task  # noqa: E402
from experiments.archive.eval_tasks import TASKS  # noqa: E402
from experiments.archive.ontology_evolve import Candidate, discover_all  # noqa: E402

REPORT_PATH = Path(__file__).resolve().parent / "results" / "ontology_gate_report.json"

# 候选词 → 目标术语的确定性映射（没有规则就不评，避免乱猜目标后冤枉候选）。
# 顺序即优先级：先按最有区分度的词面归类。
_TARGET_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("信息披露", "披露", "虚假陈述", "信披"), "TAG:NAT_DISCLOSE"),
    (("销售", "收入", "利润", "退回", "营业收入"), "T_REVENUE"),
    (("没收", "罚款", "处罚", "警告", "罚没"), "T_SANCTION"),
    (("资金", "存单", "银行", "货币"), "T_CASH"),
    (("函证", "执业", "底稿", "审计", "会计师事务所"), "T_AUDIT"),
    (("证据", "报关单", "凭证", "对账单"), "T_EVIDENCE"),
    (("证券法", "会计法", "法规", "版本"), "T_LAW_VERSION"),
)

# 金额/截断碎片不可能是业务术语，直接淘汰，不浪费评测预算
_JUNK_MARKERS = ("万元", "亿元", "人民币", "万元并处")


@dataclass(frozen=True)
class Target:
    term_id: str          # TERMS 的 id，或 TAG:NAT_DISCLOSE 这类标签值
    intent: str           # 该术语归一后期望的路由意图
    probe: str            # 候选专属探针问题

    @property
    def is_tag(self) -> bool:
        return self.term_id.startswith("TAG:")


def infer_target(candidate: Candidate) -> Tuple[Target | None, str]:
    """按词面推断目标术语；返回 (目标, 拒绝原因)。推断不出就不评测。"""
    term = candidate.term
    if candidate.kind != "case_term":
        return None, f"候选类型 {candidate.kind} 不是术语别名，需人工判定"
    if len(term) < 3 or any(m in term for m in _JUNK_MARKERS):
        return None, "词面过短或是金额/截断碎片"
    if term in effective_aliases():
        return None, "已是现有别名"

    term_id = ""
    for needles, tid in _TARGET_RULES:
        if any(n in term for n in needles):
            term_id = tid
            break
    if not term_id:
        return None, "无确定性目标术语"

    if term_id.startswith("TAG:"):
        intent = "case_attr"
    else:
        intent = ""
        for m in MAPPINGS:
            if term_id in m.terms and (not intent or m.priority > 0):
                intent = m.intent
        if not intent:
            return None, "目标术语没有对应工具映射"
    return Target(term_id, intent, f"说说「{term}」的具体情况"), ""


def effective_aliases() -> set:
    """现有全部别名（含已晋升覆盖层），用于去重。"""
    out = set(effective_tag_aliases())
    for t in effective_terms():
        out.update(t.aliases)
    return out


@contextmanager
def _patched_ontology(target: Target, term: str):
    """进程内临时换上 patched 本体；退出即还原，不改磁盘。"""
    orig_terms, orig_tags = onto_mod.effective_terms, onto_mod.effective_tag_aliases

    def patched_tags() -> Dict[str, str]:
        base = orig_tags()
        return {**base, term: target.term_id.split(":", 1)[1]} if target.is_tag else base

    def patched_terms() -> Tuple[Any, ...]:
        base = list(orig_terms())
        if target.is_tag:
            tid, extra = "T_ATTR", patched_tags()
        else:
            tid, extra = target.term_id, None
        out = []
        for t in base:
            if t.id == tid:
                added = (term,) if extra is None else tuple(
                    a for a in extra if a not in t.aliases)
                out.append(replace(t, aliases=t.aliases + added))
            else:
                out.append(t)
        return tuple(out)

    onto_mod.effective_tag_aliases = patched_tags
    onto_mod.effective_terms = patched_terms
    try:
        yield
    finally:
        onto_mod.effective_terms, onto_mod.effective_tag_aliases = orig_terms, orig_tags


def _run_suite(target: Target, term: str, patch: bool) -> Dict[str, Any]:
    """跑回归集 + 同一探针；patch=False 是旧本体基线，True 是候选补丁。"""
    cm = _patched_ontology(target, term) if patch else _nullcontext()
    with cm:
        agent = AuditAgent()
        try:
            regression = []
            for t in TASKS:
                r = score_task(t, agent.ask(t.question))
                regression.append({"id": t.id, "passed": r["passed"]})
            ans = agent.ask(target.probe)
            ok = {c["tool"] for c in ans.tool_calls if c.get("ok")}
            probe = {"question": target.probe, "intent": ans.intent,
                     "expected_intent": target.intent, "tools": sorted(ok),
                     "passed": ans.intent == target.intent}
            return {"regression": regression, "probe": probe}
        finally:
            agent.close()


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *args):
        return False


def decide(quality_ok: bool, base_passed: int, patched_passed: int,
           base_probe_ok: bool, patched_probe_ok: bool) -> Tuple[bool, str]:
    """门控判据——纯函数，便于单测。

    通过条件：词面合格 + 回归集零退化 + 探针严格变好。
    """
    if not quality_ok:
        return False, "词面质量不合格"
    if patched_passed < base_passed:
        return False, f"回归集退化：{base_passed} → {patched_passed}"
    if base_probe_ok:
        return False, "基线已能正确路由，候选无增益"
    if not patched_probe_ok:
        return False, "探针未通过：候选未能把问题路由到目标意图"
    return True, f"回归通过数 {base_passed}→{patched_passed} 零退化，探针由 FAIL → PASS"


def evaluate_pair(candidate: Candidate) -> Dict[str, Any]:
    """成对评测一个候选：base 与 patched 跑完全相同的回归集和探针。"""
    target, why = infer_target(candidate)
    record: Dict[str, Any] = {
        "term": candidate.term, "kind": candidate.kind, "count": candidate.count,
        "examples": list(candidate.examples), "target": target.term_id if target else "",
        "probe": target.probe if target else "", "expected_intent": target.intent if target else "",
        "decision": "REJECT", "reason": why,
    }
    if target is None:
        return record
    base = _run_suite(target, candidate.term, patch=False)
    patched = _run_suite(target, candidate.term, patch=True)
    bp = sum(1 for r in base["regression"] if r["passed"])
    pp = sum(1 for r in patched["regression"] if r["passed"])
    ok, reason = decide(True, bp, pp,
                        bool(base["probe"]["passed"]), bool(patched["probe"]["passed"]))
    record.update({
        "decision": "PROMOTE" if ok else "REJECT", "reason": reason,
        "baseline_passed": bp, "patched_passed": pp,
        "baseline_probe": base["probe"], "patched_probe": patched["probe"],
    })
    return record


def apply_promotion(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把 PROMOTE 的候选写入覆盖层，带来源/判据留痕；幂等。"""
    overlay = onto_mod.load_overlay()
    terms = overlay.setdefault("terms", {})
    tags = overlay.setdefault("tag_aliases", {})
    prov = overlay.setdefault("_provenance", {})
    for r in records:
        if r["decision"] != "PROMOTE":
            continue
        term, tid = r["term"], r["target"]
        if tid.startswith("TAG:"):
            tags[term] = tid.split(":", 1)[1]
        else:
            bucket = terms.setdefault(tid, [])
            if term not in bucket:
                bucket.append(term)
        prov[term] = {
            "promoted_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "reason": r["reason"],
            "baseline_passed": r.get("baseline_passed"),
            "patched_passed": r.get("patched_passed"),
            "probe": r.get("probe", ""),
            "examples": r.get("examples", []),
        }
    overlay["_note"] = ("配对门控晋升的别名覆盖层；由 experiments/ontology_gate.py --apply 写入，"
                        "不要手工塞未评测的词。")
    onto_mod.OVERLAY_PATH.write_text(
        json.dumps(overlay, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return overlay


def main() -> int:
    parser = argparse.ArgumentParser(description="本体候选配对门控")
    parser.add_argument("--candidate", help="只评指定候选词")
    parser.add_argument("--apply", action="store_true", help="将通过者晋升到覆盖层（默认只出报告）")
    parser.add_argument("--limit", type=int, default=12, help="最多评多少个候选（默认 12）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    discovered = discover_all().get("case_term", [])
    if args.candidate:
        discovered = [c for c in discovered if c.term == args.candidate]
        if not discovered:
            print(f"没有候选 {args.candidate}（试试 python experiments/ontology_evolve.py）")
            return 1
    candidates = discovered[:args.limit]

    records: List[Dict[str, Any]] = []
    for c in candidates:
        r = evaluate_pair(c)
        records.append(r)
        if not args.json:
            mark = "PROMOTE" if r["decision"] == "PROMOTE" else "REJECT "
            detail = (f"回归 {r.get('baseline_passed','-')}→{r.get('patched_passed','-')} "
                      f"探针 {r.get('baseline_probe',{}).get('passed','-') if r.get('baseline_probe') else '-'}"
                      f"→{r.get('patched_probe',{}).get('passed','-') if r.get('patched_probe') else '-'} "
                      f"意图 {r.get('patched_probe',{}).get('intent','-') if r.get('patched_probe') else '-'}")
            print(f"[{mark}] {c.term:<16s} {detail}  ← {r['reason']}")

    promoted = [r for r in records if r["decision"] == "PROMOTE"]
    report = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "gold_set": {"tasks": len(TASKS), "note": "基线饱和，晋升靠探针严格增益 + 回归零退化"},
        "evaluated": len(records),
        "promoted": [r["term"] for r in promoted],
        "records": records,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.apply and promoted:
        apply_promotion(records)
        print(f"已晋升 {len(promoted)} 项到 {onto_mod.OVERLAY_PATH}")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"\n报告：{REPORT_PATH}｜通过 {len(promoted)}/{len(records)}"
              + ("（已 apply）" if args.apply else "（默认不落盘覆盖层，需 --apply）"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
