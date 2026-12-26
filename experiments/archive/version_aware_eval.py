"""实验二：法规版本感知的类案检索——A/B 对照评测。

跑法：
    python experiments/version_aware_eval.py
    python experiments/version_aware_eval.py --json

设计见 experiments/法规版本感知实验设计.md。
A 臂 = 现状 AuditAgent（case 类问法不看版本字段）；
B 臂 = 版本感知检索（直接读 case_violation 的版本字段 + law_version 沿革 + evolution_note）。
两臂用同一题库 experiments/caliber_tasks.json，GT 从库导出。
不改业务代码——B 臂逻辑只在本文件内实现，保证 A 臂是真实现状、不是稻草人。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import AuditAgent  # noqa: E402
from db.config import connect_path  # noqa: E402

TASKS_FILE = Path(__file__).with_name("caliber_tasks.json")
RESULTS = Path(__file__).resolve().parent / "results"


def _load_tasks() -> List[Dict[str, Any]]:
    return json.loads(TASKS_FILE.read_text(encoding="utf-8"))["tasks"]


def _violation(case_id: str, law_id: str) -> Dict[str, Any]:
    """从库取该案例+法规的违规记录（GT 与 B 臂共用的唯一事实源）。"""
    conn = connect_path(ROOT / "db" / "audit_internal.db", readonly=True)
    try:
        conn.row_factory = __import__("sqlite3").Row
        row = conn.execute(
            "SELECT applied_version_id, current_version_id, article_no, "
            "legal_finding, evolution_note, current_note "
            "FROM case_violation WHERE case_id=? AND law_id=? LIMIT 1",
            (case_id, law_id)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def _version_history(law_id: str) -> List[Dict[str, Any]]:
    conn = connect_path(ROOT / "db" / "audit_internal.db", readonly=True)
    try:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute(
            "SELECT version_label, event_date, event_type, status, change_note "
            "FROM law_version WHERE law_id=? ORDER BY event_date",
            (law_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# A 臂：现状——用 AuditAgent 回答，从答案文本里找版本信息
# --------------------------------------------------------------------------- #
def run_arm_a(tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    agent = AuditAgent()
    out: List[Dict[str, Any]] = []
    try:
        for t in tasks:
            ans = agent.ask(t["question"])
            text = "\n".join([ans.answer] + [
                f"{e.get('detail', '')}" for e in ans.evidence])
            out.append(_score(t, text, arm="A"))
    finally:
        agent.close()
    return out


# --------------------------------------------------------------------------- #
# B 臂：版本感知——直接查版本字段 + 沿革 + 演变说明
# --------------------------------------------------------------------------- #
def run_arm_b(tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for t in tasks:
        key = (t["case_id"], t["qualifying_law_id"])
        if key not in cache:
            cache[key] = _violation(*key)
        v = cache[key]
        parts: List[str] = []
        if v:
            parts.append(f"当年适用版本 {v.get('applied_version_id', '')}")
            parts.append(f"现行版本 {v.get('current_version_id', '')}")
            parts.append(f"条款 {v.get('article_no', '')}")
            parts.append(f"定性 {v.get('legal_finding', '')}")
            if v.get("evolution_note"):
                parts.append("版本演变：" + v["evolution_note"])
            if v.get("current_note"):
                parts.append("现行规定：" + v["current_note"])
        # 沿革节点：回答"跨越哪几版"这类题
        hist = _version_history(t["qualifying_law_id"])
        for h in hist[:8]:
            parts.append(f"{h.get('event_date', '')} {h.get('version_label', '')} "
                         f"{h.get('event_type', '')} {h.get('status', '')} "
                         f"{h.get('change_note', '') or ''}")
        out.append(_score(t, "\n".join(parts), arm="B"))
    return out


# --------------------------------------------------------------------------- #
# 评分
# --------------------------------------------------------------------------- #
def _norm_version(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z@\-]", "", s or "").lower()


# 版本 ID → 等价中文版本名（从 law_version.version_label 导出）。
# 两臂都可能用中文名作答（A 臂现状就是中文名），评分必须认可语义等价，
# 否则会把"答对了但格式不同"误判为 0 分——这是评分 bug，不是方法差异。
_VERSION_ALIASES: Dict[str, List[str]] = {}


def _load_version_aliases() -> None:
    conn = connect_path(ROOT / "db" / "audit_internal.db", readonly=True)
    try:
        conn.row_factory = __import__("sqlite3").Row
        for r in conn.execute("SELECT id, version_label FROM law_version"):
            label = str(r["version_label"] or "")
            # 只用完整版本名做等价判定，不用裸年份：
            # 同一段文本常同时出现"2005版"和"2019版"，裸年份会让当年版/现行版互相误命中。
            aliases = [label] if label else []
            # 补充常见简写："2005年第一次修订版施行" → "2005版"/"2005年第一次修订版"
            m = re.match(r"((?:19|20)\d{2})年(.+)", label)
            if m:
                aliases.extend([f"{m.group(1)}版", f"{m.group(1)}年{m.group(2)}"])
            _VERSION_ALIASES[r["id"]] = aliases
    finally:
        conn.close()


def _version_hit(version_id: str, hay: str) -> bool:
    """版本命中：ID 精确匹配，或等价中文版本名/年份出现。"""
    if _norm_version(version_id) in _norm_version(hay):
        return True
    return any(a and a in hay for a in _VERSION_ALIASES.get(version_id, []))


def _score(t: Dict[str, Any], text: str, arm: str) -> Dict[str, Any]:
    hay = text or ""

    applied = t["expect_applied_version"]
    current = t["expect_current_version"]
    applied_ok = _version_hit(applied, hay)
    current_ok = _version_hit(current, hay)

    # 版本差异要点：中文关键片段逐个找（从标注要点里抽数字/条款号/关键词）
    points = t["expect_diff_points"]
    hit_points = [p for p in points if _point_hit(p, hay)]
    diff_recall = len(hit_points) / max(len(points), 1)

    # 多法规效力：定性依据的 law_id 是否出现
    law = t["qualifying_law_id"]
    law_ok = law in hay

    return {
        "id": t["id"], "category": t["category"], "arm": arm,
        "question": t["question"],
        "expect_applied": applied, "got_applied": applied_ok,
        "expect_current": current, "got_current": current_ok,
        "version_exact": applied_ok and current_ok,
        "diff_hits": hit_points, "diff_points": points,
        "diff_recall": round(diff_recall, 4),
        "law_ok": law_ok,
        "preview": hay[:300],
    }


def _point_hit(point: str, hay: str) -> bool:
    """要点命中：至少抽一个可判定的中文/数字片段在答案里出现。"""
    # 去掉标点后取长度≥2 的片段
    tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[0-9]+[万一十条版]*", point)
    if not tokens:
        return point in hay
    return any(tok in hay for tok in tokens)


# --------------------------------------------------------------------------- #
# 汇总与报告
# --------------------------------------------------------------------------- #
def _wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return (round((c - m) / d, 4), round((c + m) / d, 4))


def _mcnemar(a_rows: List[Dict], b_rows: List[Dict]) -> Dict[str, Any]:
    """配对：A 错 B 对 = b；A 对 B 错 = c。精确二项检验（标准库）。"""
    by_a = {r["id"]: r for r in a_rows}
    b01 = sum(1 for r in b_rows if r["version_exact"]
              and not by_a[r["id"]]["version_exact"])
    b10 = sum(1 for r in b_rows if not r["version_exact"]
              and by_a[r["id"]]["version_exact"])
    n = b01 + b10
    if n == 0:
        return {"b": b01, "c": b10, "p": 1.0, "note": "无不一致对"}
    # 双尾精确二项：sum_{i=0}^{min(b,c)} C(n,i) / 2^n * 2
    k = min(b01, b10)
    from math import comb
    tail = sum(comb(n, i) for i in range(k + 1)) / (2 ** n)
    return {"b": b01, "c": b10, "p": round(min(1.0, tail * 2), 6)}


def _summarize(rows: List[Dict[str, Any]], arm: str) -> Dict[str, Any]:
    n = len(rows)
    k = sum(1 for r in rows if r["version_exact"])
    applied = sum(1 for r in rows if r["got_applied"])
    current = sum(1 for r in rows if r["got_current"])
    diff = sum(r["diff_recall"] for r in rows) / max(n, 1)
    by_cat: Dict[str, Dict[str, Any]] = {}
    for cat in ["V1", "V2", "V3", "V4"]:
        cr = [r for r in rows if r["category"] == cat]
        if not cr:
            continue
        ck = sum(1 for r in cr if r["version_exact"])
        by_cat[cat] = {"total": len(cr), "passed": ck,
                       "rate": round(ck / len(cr), 4)}
    lo, hi = _wilson(k, n)
    return {
        "arm": arm, "total": n,
        "version_exact": k, "version_exact_rate": round(k / max(n, 1), 4),
        "ci95": [lo, hi],
        "applied_correct": applied, "current_correct": current,
        "diff_recall_avg": round(diff, 4),
        "by_category": by_cat,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="法规版本感知检索 A/B 对照实验")
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    args = ap.parse_args()

    _load_version_aliases()
    tasks = _load_tasks()
    print(f"题库 {len(tasks)} 题（V1 版本正确性 / V2 差异 / V3 效力 / V4 久远）")
    print("A 臂：现状 AuditAgent（不感知版本）…")
    a_rows = run_arm_a(tasks)
    print("B 臂：版本感知检索…")
    b_rows = run_arm_b(tasks)

    a = _summarize(a_rows, "A")
    b = _summarize(b_rows, "B")
    stats = _mcnemar(a_rows, b_rows)
    delta = round(b["version_exact_rate"] - a["version_exact_rate"], 4)

    verdict = {}
    verdict["H1"] = ("成立" if b["version_exact_rate"] >= 0.85 and delta >= 0.30
                     else "不成立")
    verdict["H2"] = "成立" if b["diff_recall_avg"] >= 0.70 else "不成立"
    verdict["H3"] = "成立" if sum(1 for r in b_rows if r["law_ok"]) / max(len(b_rows), 1) >= 0.80 else "不成立"
    v4 = b["by_category"].get("V4", {})
    v1 = b["by_category"].get("V1", {})
    gap = abs(v4.get("rate", 0) - v1.get("rate", 0))
    verdict["H4"] = "成立" if gap <= 0.15 else "不成立"

    report = {
        "hypothesis": "法规版本语义显式化能提升审计类案检索的正确性",
        "verdict": verdict,
        "arms": {"A_no_version": a, "B_version_aware": b},
        "delta": delta,
        "paired_test": stats,
        "results": {"A": a_rows, "B": b_rows},
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "version_aware_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("\n=== 结果 ===")
    print(f"A 臂 版本正确 {a['version_exact']}/{a['total']} = {a['version_exact_rate']:.1%} "
          f"95%CI {a['ci95']}")
    print(f"B 臂 版本正确 {b['version_exact']}/{b['total']} = {b['version_exact_rate']:.1%} "
          f"95%CI {b['ci95']}")
    print(f"差值 {delta:+.1%}｜McNemar p={stats['p']}（b={stats['b']}, c={stats['c']}）")
    print(f"差异要点召回 A={a['diff_recall_avg']:.1%} B={b['diff_recall_avg']:.1%}")
    print("分组 B：" + " ".join(f"{k}={v['rate']:.0%}" for k, v in b["by_category"].items()))
    print("判定：" + " ".join(f"{k}={v}" for k, v in verdict.items()))
    print(f"\n报告：{RESULTS / 'version_aware_report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
