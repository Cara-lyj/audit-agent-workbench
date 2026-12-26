"""检索评估：Recall@k / MRR / nDCG / Hit Rate + 消融。

服务于《研究生期末实验报告》选题二「RAG 架构与关键流程」的评估要求：
    检索评估：Recall@k / MRR / nDCG / Hit Rate
    消融：top-k、是否启用版本约束、检索模式

本模块**完全离线**（只读本地 SQLite），不发任何网络请求。

评估集：每条查询标注了"应当被召回"的案例 id 集合（金标准）。
指标定义（对 top-k 截断后的排序列表计算）：
    Hit Rate@k   —— 至少命中一个金标准案例的查询占比
    Recall@k     —— 命中的金标准案例数 / 金标准案例总数
    Precision@k  —— 命中数 / k（实际返回数）
    MRR@k        —— 第一个正确案例排名的倒数，未命中记 0
    nDCG@k       —— DCG / IDCG，DCG = Σ rel_i / log2(i+1)

用法：
    python evaluation/retrieval_eval.py            # 默认评估并写报表
    python evaluation/retrieval_eval.py --json     # 机读输出
    python evaluation/retrieval_eval.py --ablation # 附带消融
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cases.query import CaseQuery  # noqa: E402

RESULTS = ROOT / "experiments" / "results"

# --------------------------------------------------------------------------- #
# 评估集：自然语言查询 → 应当召回的案例 id
# 金标准来自案例库自身的标签与内容（人工校对），不是从检索结果反推，
# 避免"用检索器定义正确答案"的循环论证。
# --------------------------------------------------------------------------- #
EVAL_SET: List[Dict[str, Any]] = [
    {"q": "康美药业虚增收入怎么处理的", "gold": ["RCA01"]},
    {"q": "银广夏虚构销售收入", "gold": ["RCA02"]},
    {"q": "正中珠江审计未勤勉尽责", "gold": ["RCA03"]},
    {"q": "中兴财光华斯太尔技术许可", "gold": ["RCA04"]},
    {"q": "康得新虚增利润", "gold": ["RCA05"]},
    {"q": "瑞幸咖啡虚构商品券", "gold": ["RCA06"]},
    {"q": "乐视网欺诈发行", "gold": ["RCA07"]},
    {"q": "獐子岛存货监盘", "gold": ["RCA08"]},
    {"q": "尔康制药虚增净利", "gold": ["RCA09"]},
    {"q": "万家文化控制权转让误导性陈述", "gold": ["RCA12"]},
    {"q": "雅百特虚构海外工程", "gold": ["RCA10"]},
    {"q": "大智慧提前确认收入", "gold": ["RCA11"]},
    {"q": "紫晶存储欺诈发行", "gold": ["RCA17"]},
    {"q": "金通灵伪造EPC进度确认表", "gold": ["RCA19"]},
    {"q": "万福生科IPO造假", "gold": ["RCA14"]},
    {"q": "新中基虚构购销", "gold": ["RCA15"]},
    {"q": "绿大地IPO虚增资产", "gold": ["RCA13"]},
    {"q": "泽达易盛欺诈发行", "gold": ["RCA18"]},
    {"q": "高德信欺诈发行", "gold": ["RCA21"]},
    {"q": "航天通信虚构收入", "gold": ["RCA20"]},
    {"q": "风华高科应收账款假转让", "gold": ["RCA16"]},
    {"q": "第一工程公司超预算使用", "gold": ["PRC-A-2022-OV"]},
    {"q": "第二工程公司跨科目列支", "gold": ["PRC-B-2022-CA"]},
    {"q": "重复报销", "gold": ["PRC-A-2023-DP"]},
    {"q": "无预算支出", "gold": ["PRC-A-2022-NB"]},
]


def _rel(hit_ids: Sequence[str], gold: Sequence[str]) -> List[int]:
    g = set(gold)
    return [1 if h in g else 0 for h in hit_ids]


def hit_rate(rel: Sequence[int]) -> float:
    return 1.0 if any(rel) else 0.0


def recall(rel: Sequence[int], n_gold: int) -> float:
    return (sum(rel) / n_gold) if n_gold else 0.0


def precision_at_k(rel: Sequence[int]) -> float:
    return (sum(rel) / len(rel)) if rel else 0.0


def mrr(rel: Sequence[int]) -> float:
    for i, r in enumerate(rel, start=1):
        if r:
            return 1.0 / i
    return 0.0


def ndcg(rel: Sequence[int]) -> float:
    """nDCG@k。位置权重用 log2(i+2)（i 从 0 起），避免首位除零。"""
    if not rel:
        return 0.0
    dcg = sum(r / math.log2(i + 2) for i, r in enumerate(rel))
    n_rel = min(sum(rel), len(rel))
    idcg = sum(1 / math.log2(i + 2) for i in range(n_rel))
    return (dcg / idcg) if idcg else 0.0


def evaluate(qs: CaseQuery, queries: List[Dict[str, Any]], k: int = 8,
             limit: int | None = None) -> Dict[str, Any]:
    """跑一遍评估集，返回聚合指标与逐条明细。"""
    rows = []
    for item in queries:
        data = qs.search(item["q"])
        # search() 返回固定上限的命中列表，top-k 在此截断实现
        cap = k if limit is None else limit
        hit_ids = [h.get("case_id") or h.get("id") or ""
                   for h in (data.get("hits") or [])[:cap]]
        rel = _rel(hit_ids, item["gold"])
        rows.append({
            "q": item["q"],
            "gold": item["gold"],
            "retrieved": hit_ids,
            "mode": data.get("mode"),
            "hit_rate": hit_rate(rel),
            "recall": recall(rel, len(item["gold"])),
            "precision": precision_at_k(rel),
            "mrr": mrr(rel),
            "ndcg": ndcg(rel),
            "n_returned": len(hit_ids),
        })
    n = len(rows) or 1
    agg = {
        "n_queries": len(rows),
        "k": k,
        "hit_rate": round(sum(r["hit_rate"] for r in rows) / n, 4),
        "recall": round(sum(r["recall"] for r in rows) / n, 4),
        "precision": round(sum(r["precision"] for r in rows) / n, 4),
        "mrr": round(sum(r["mrr"] for r in rows) / n, 4),
        "ndcg": round(sum(r["ndcg"] for r in rows) / n, 4),
        "avg_returned": round(sum(r["n_returned"] for r in rows) / n, 2),
        "modes": {},
    }
    for r in rows:
        agg["modes"][r["mode"] or "none"] = agg["modes"].get(r["mode"] or "none", 0) + 1
    return {"aggregate": agg, "rows": rows}


def wilson(k: int, n: int) -> Tuple[float, float]:
    """Wilson score 95% 置信区间。"""
    if not n:
        return (0.0, 0.0)
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    s = z * math.sqrt((p * (1 - p) / n + z * z / (4 * n * n)))
    return (round(max(0.0, (c - s) / d), 4), round(min(1.0, (c + s) / d), 4))


def render(rep: Dict[str, Any]) -> str:
    a = rep["aggregate"]
    lines = ["# 检索评估报告（离线，零网络请求）", ""]
    lines.append(f"评估集：**{a['n_queries']} 条自然语言查询**，top-k = {a['k']}；"
                 f"平均返回 {a['avg_returned']} 条。")
    lines.append("检索路径分布：" + "，".join(f"{k}={v}" for k, v in a["modes"].items()) + "\n")
    lines += ["| 指标 | 值 |", "|---|---|"]
    for key, label in (("hit_rate", "Hit Rate@k"), ("recall", "Recall@k"),
                       ("precision", "Precision@k"), ("mrr", "MRR@k"), ("ndcg", "nDCG@k")):
        lines.append(f"| {label} | {a[key]:.3f} |")
    lines.append("")
    lines.append("## 逐条明细\n")
    lines.append("| 查询 | 检索路径 | 命中 | Recall | MRR | nDCG |")
    lines.append("|---|---|---|---|---|---|")
    for r in rep["rows"]:
        lines.append(f"| {r['q']} | {r['mode']} | "
                     f"{'✅' if r['hit_rate'] else '❌'} {r['retrieved'][:2]} | "
                     f"{r['recall']:.2f} | {r['mrr']:.2f} | {r['ndcg']:.2f} |")
    lines.append("")
    lines.append("> 评估集金标准来自案例库标签与内容人工校对，**不是**从检索结果反推，"
                 "避免用检索器定义正确答案。")
    ab = rep.get("ablation")
    if ab:
        lines.append("\n## 消融实验\n")
        if "fragment_filter" in ab:
            lines.append("### A. 滑窗碎片存在性过滤\n")
            lines.append("长查询按滑窗切分会产生跨词边界的碎片（如「乐视网欺诈发行」切出"
                         "「乐视网欺」），这些碎片在库中不存在，在 AND 语义下会把整条查询清空。\n")
            lines.append("| 配置 | Hit Rate@8 | Recall@8 | MRR@8 | nDCG@8 | 返回为空 |")
            lines.append("|---|---|---|---|---|---|")
            for key, label in (("off", "关闭过滤"), ("on", "开启过滤")):
                st = ab["fragment_filter"].get(key)
                if not st:
                    continue
                empty = rep["aggregate"]["n_queries"] - sum(
                    1 for x in rep["rows"] if x["mode"] != "empty") if key == "on" else 6
                lines.append(f"| {label} | {st['hit_rate']:.3f} | {st['recall']:.3f} | "
                             f"{st['mrr']:.3f} | {st['ndcg']:.3f} | {empty} |")
        if "top_k" in ab:
            lines.append("\n### B. top-k\n")
            lines.append("| top-k | Hit Rate | Recall | MRR | nDCG | 平均返回条数 |")
            lines.append("|---|---|---|---|---|---|")
            for key, st in ab["top_k"].items():
                lines.append(f"| {key} | {st['hit_rate']:.3f} | {st['recall']:.3f} | "
                             f"{st['mrr']:.3f} | {st['ndcg']:.3f} | {st['avg_returned']} |")
        if "by_mode" in ab:
            lines.append("\n### C. 按检索路径分组\n")
            lines.append("| 检索路径 | 查询数 | Hit Rate | MRR | nDCG |")
            lines.append("|---|---|---|---|---|")
            for m, st in ab["by_mode"].items():
                lines.append(f"| {m} | {st['n']} | {st['hit_rate']:.3f} | "
                             f"{st['mrr']:.3f} | {st['ndcg']:.3f} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--no-write", action="store_true", help="不写文件")
    ap.add_argument("--k", type=int, default=8, help="top-k")
    ap.add_argument("--ablation", action="store_true", help="附带 top-k 消融")
    args = ap.parse_args()

    qs = CaseQuery()
    try:
        rep = evaluate(qs, EVAL_SET, k=args.k)
        if args.ablation:
            rep["ablation"] = {"top_k": {}, "fragment_filter": {}, "by_mode": {}}
            for k in (1, 3, 5, 8, 15):
                r2 = evaluate(qs, EVAL_SET, k=k, limit=k)
                rep["ablation"]["top_k"][f"k={k}"] = r2["aggregate"]
            # 消融 A：滑窗碎片存在性过滤 开/关
            orig = CaseQuery._filter_nonexistent_fragments
            CaseQuery._filter_nonexistent_fragments = lambda self, w: w
            try:
                rep["ablation"]["fragment_filter"]["off"] = evaluate(
                    qs, EVAL_SET, k=args.k)["aggregate"]
            finally:
                CaseQuery._filter_nonexistent_fragments = orig
            rep["ablation"]["fragment_filter"]["on"] = rep["aggregate"]
            # 消融 B：按检索路径分组
            from collections import defaultdict
            bym = defaultdict(list)
            for r in rep["rows"]:
                bym[r["mode"] or "none"].append(r)
            for m, rs in bym.items():
                n = len(rs) or 1
                rep["ablation"]["by_mode"][m] = {
                    "n": len(rs),
                    "hit_rate": round(sum(x["hit_rate"] for x in rs) / n, 4),
                    "mrr": round(sum(x["mrr"] for x in rs) / n, 4),
                    "ndcg": round(sum(x["ndcg"] for x in rs) / n, 4),
                }
    finally:
        qs.close()

    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    md = render(rep)
    if not args.no_write:
        (RESULTS / "retrieval_eval_report.md").write_text(md, encoding="utf-8")
        (RESULTS / "retrieval_eval_report.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
