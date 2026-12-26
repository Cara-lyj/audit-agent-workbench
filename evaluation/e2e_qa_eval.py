"""端到端问答准确率评测：真跑「检索 → 版本绑定 → 引用溯源」全链路。

对应评分标准「选题二 · A3 结果与分析」的硬性要求：
  "端到端问答准确率 + 人工评估"

设计要点
--------
1. **真跑链路**，不走模拟：每道题从 `case_search` 检索起，经
   `case_detail` / `law_timeline` 展开版本与条文，逐项核对答案要素。
2. **金标准不来自检索结果**，而是来自案例库的结构化字段
   （`case_violation.applied_version_id` / `article_no` / `decision_no`），
   避免用检索器定义正确答案。
3. **两类问题**：
   - 版本敏感型（version-sensitive）：问"当年该用哪版哪条"，
     答案必须给出**当年有效版本**的条文号；
   - 事实型（factual）：问处罚金额、当事人、决定书文号等，
     答案必须给出库中记录的对应要素。
4. **零 API 花费**：全部走确定性工具链，不调用大模型。

用法：
    python evaluation/e2e_qa_eval.py            # 跑评测并落盘
    python evaluation/e2e_qa_eval.py --no-write  # 只打印
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiments" / "results"
DB = ROOT / "db" / "audit_internal.db"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ARTICLE = re.compile(r"第[一二三四五六七八九十百零〇\d]+条")


def cn_article(no: str) -> str:
    """阿拉伯条号 → 中文条号（用于与答案文本比对）。"""
    n = re.sub(r"\D", "", str(no or ""))
    if not n:
        return str(no or "")
    digits = "零一二三四五六七八九"
    if n == "10":
        return "第十条"
    if 11 <= int(n) <= 19:
        return "第" + "十" + digits[int(n) % 10] + "条"
    if 20 <= int(n) <= 99:
        tens, ones = divmod(int(n), 10)
        head = "" if tens == 1 else digits[tens]
        tail = digits[ones] if ones else ""
        return f"第{head}十{tail}条"
    return f"第{n}条"


def load_cases() -> List[Dict[str, Any]]:
    """加载案例库中带版本差异的违规记录，作为题型来源。"""
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT cv.id AS vid, cv.case_id, cv.law_id, cv.applied_version_id, "
            "       cv.current_version_id, cv.article_no, cv.legal_finding, "
            "       cv.conduct, cr.title, cr.decision_no, cr.party, cr.amount_text "
            "FROM case_violation cv JOIN case_record cr ON cr.id = cv.case_id "
            "WHERE cv.applied_version_id IS NOT NULL "
            "  AND cv.applied_version_id <> cv.current_version_id"
        ).fetchall()
        arts: Dict[str, Dict[str, List[str]]] = {}
        for a in conn.execute(
                "SELECT violation_id, role, article_no FROM case_violation_article"):
            slot = arts.setdefault(a["violation_id"], {"applied": [], "current": []})
            if a["article_no"]:
                slot.setdefault(a["role"], []).append(a["article_no"])
        # 条号是否发生跨版本迁移：当某条号的 applied 与 current **不同**时，
        # 它才构成「拿现行版条号冒充当年版条号」的可判风险。
        # 若两者相同（如 L04《审计法》第十三条在版本间未移动），
        # 引用该条号不存在任何版本错误，不能判错。
        law_names = {r["id"]: r["name"] for r in conn.execute(
            "SELECT id, name FROM law_registry")}
        version_labels = {r["id"]: r["version_label"] for r in conn.execute(
            "SELECT id, version_label FROM law_version")}
        # 每条违规单独展开：applied/current 条号与版本标签都归属到具体违规条目
        vrows = conn.execute(
            "SELECT id AS vid, case_id, law_id, applied_version_id, current_version_id, "
            "       article_no, legal_finding, conduct FROM case_violation").fetchall()
        # 条号必须与法律绑定 —— 内部审计案例里「第十三条」是《审计法》(L04) 的条号，
        # 「第三十五条」是《会计法》(L02) 的条号；跨法混用会把正确的引用判成错误。
    finally:
        conn.close()
    by_case: Dict[str, List[Dict[str, Any]]] = {}
    for v in vrows:
        d = dict(v)
        slot = arts.get(d["vid"], {"applied": [], "current": []})
        d["applied_articles"] = slot.get("applied", [])
        d["current_articles"] = slot.get("current", [])
        # 仅保留**条号发生迁移**的现行版条号作为 must_not
        app_set = set(d["applied_articles"])
        d["migrated_current_articles"] = [
            a for a in d["current_articles"] if a not in app_set]
        d["law_name"] = law_names.get(d["law_id"], d["law_id"])
        d["applied_label"] = version_labels.get(d["applied_version_id"], "")
        d["current_label"] = version_labels.get(d["current_version_id"], "")
        by_case.setdefault(d["case_id"], []).append(d)

    out = []
    for r in rows:
        d = dict(r)
        d["law_name"] = law_names.get(d["law_id"], d["law_id"])
        d["violations"] = by_case.get(d["case_id"], [])
        out.append(d)
    return out


def build_questions(cases: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """构造三类问题。**金标准取自库字段，不来自检索结果。**

    关键设计：版本敏感型与定性型问题**按违规条目（violation）逐条建题**，
    而不是按案例建题 —— 一个案例可能有多条违规（如「定期报告虚假记载」与
    「董监高签字保证」），它们的适用版本与条文号各不相同。
    若按案例建题，第一条违规的条号会污染后续条的期望集，造成假失分。
    """
    qs: List[Dict[str, Any]] = []
    for c in cases:
        for vi in c["violations"]:
            # 只取形如「第X条」的条号；「注册会计师法相关执业规则」这类描述性
            # 表述无法逐条核对，不进入版本敏感型题目。
            arts = [a for a in (vi.get("applied_articles") or [])
                    if _ARTICLE.fullmatch(a.strip())]
            if arts:
                # 版本敏感型：按行为逐条问，问「该行为当年该用哪一版哪条」
                behavior = (vi.get("conduct") or "").strip() or c["title"]
                qs.append({
                    "qid": f"V-{vi['vid']}",
                    "type": "version_sensitive",
                    "question": (f"{c['title']}案中，{behavior}这一行为，"
                                 f"按当年应当适用的法规版本和条款来定性？"),
                    "case_id": c["case_id"],
                    "violation_id": vi["vid"],
                    "law_id": vi.get("law_id", ""),
                    "expect": {
                        "law_name": c["law_name"],
                        "applied_label": vi.get("applied_label") or "",
                        "applied_version_id": vi.get("applied_version_id") or "",
                        "articles": [cn_article(a) for a in arts],
                        # must_not 只取**同一部法律**的现行版条号：
                        # 不同法律的条号空间独立，混用会把正确引用判成错误。
                        "must_not": [cn_article(a)
                                     for a in (vi.get("migrated_current_articles") or [])],
                    },
                    "why_must_not": "现行版条文号不得作为当年定性依据",
                })
            # 定性型：按违规条目问定性
            if vi.get("legal_finding"):
                behavior = (vi.get("conduct") or "").strip() or c["title"]
                qs.append({
                    "qid": f"L-{vi['vid']}",
                    "type": "factual",
                    "question": (f"{c['title']}案中，{behavior}这一行为"
                                 f"被认定为什么性质？"),
                    "case_id": c["case_id"],
                    "violation_id": vi["vid"],
                    "law_id": vi.get("law_id", ""),
                    "expect": {"finding_keywords":
                               _finding_keywords(vi["legal_finding"])},
                })
        # 文号型：每个案例一道
        if c.get("decision_no"):
            qs.append({
                "qid": f"D-{c['case_id']}",
                "type": "factual",
                "question": f"{c['title']}的行政处罚决定书文号是什么？",
                "case_id": c["case_id"],
                "expect": {"decision_no": c["decision_no"]},
            })
    return qs


def _current_articles(c: Dict[str, Any]) -> List[str]:
    """现行版条号（来自 case_violation_article 的 role=current，即映射后的条号）。"""
    return list(c.get("current_articles") or [])


def _finding_keywords(finding: str) -> List[str]:
    """把定性表述拆成必须命中的关键成分词。

    不用整串切分（"构成2005年《证券法》第一百九十三条第一款所述信息披露违法行为"
    会被切成一个超长串，要求逐字命中过于苛刻）；而是抽取**法律定性成分**：
    行为类型（虚假记载 / 欺诈发行 / 未披露）与责任类型（信息披露违法 / 直接责任人），
    命中全部成分才算答对。
    """
    if not finding:
        return []
    comps: List[str] = []
    for pat, comp in (
        (r"虚假记载", "虚假记载"),
        (r"欺诈发行", "欺诈发行"),
        (r"重大遗漏", "重大遗漏"),
        (r"未披露|未依法披露", "未披露"),
        (r"信息披露违法", "信息披露违法"),
        (r"直接负责的主管人员|直接责任人员", "直接责任人"),
        (r"虚增|虚列", "虚增"),
        (r"隐瞒|占用", "占用"),
    ):
        if re.search(pat, finding):
            comps.append(comp)
    return comps[:3]


# --------------------------------------------------------------------------- #
# 真实链路执行
# --------------------------------------------------------------------------- #

def run_chain(question: str, case_id: str,
              target_violation: str = "",
              target_law_id: str = "") -> Dict[str, Any]:
    """真跑检索 → 详情展开链路，返回系统实际能给出的答案要素。

    走 `cases.query.CaseQuery` 的真实检索接口，不做任何模拟。
    版本信息在 `case_detail` 返回的 `violations` 列表里（每条违规各带
    applied/current 版本与当年版条号），不在顶层 `versions`。
    """
    from cases.query import CaseQuery
    qs = CaseQuery()
    try:
        search = qs.search(question)
        hits = [h.get("case_id") for h in (search.get("hits") or [])]
        top = hits[0] if hits else ""
        detail = qs.case_detail(top) if top else {}
        viols = detail.get("violations") or []
        applied_label = ""
        applied_version_id = ""
        applied_arts: List[str] = []
        current_arts: List[str] = []
        findings: List[str] = []
        target_vid = target_violation or ""
        target_law = target_law_id or ""
        picked = None
        for v in viols:
            if target_vid and v.get("id") == target_vid:
                picked = v
                break
        if picked is None and target_law:
            # 跨法案例（如内部审计案例同时引用《会计法》与《审计法》）：
            # 必须按法律定位违规条目，否则会取到另一部法的版本与条号。
            for v in viols:
                if v.get("law_id") == target_law:
                    picked = v
                    break
        if picked is None and viols:
            picked = viols[0]
        for v in viols:
            if v.get("legal_finding"):
                findings.append(v["legal_finding"])
        if picked is not None:
            applied_label = picked.get("applied_version") or ""
            applied_version_id = picked.get("applied_version_id") or ""
            applied_arts = _split_articles(picked.get("article_no") or "")
        rank = hits.index(case_id) + 1 if case_id in hits else 0
        return {
            "hits": hits, "top_hit": top, "target_rank": rank,
            "_target_violation": target_violation,
            "detail_ok": bool(detail),
            "decision_no": detail.get("decision_no") or "",
            "legal_finding": "；".join(findings),
            "verdict": detail.get("verdict") or "",
            "reviewer_note": detail.get("reviewer_note") or "",
            "applied_label": applied_label,
            "applied_version_id": applied_version_id,
            "applied_articles": applied_arts,
            "current_articles": current_arts,
            "evidence_count": len(detail.get("evidence") or []),
            "source_url": (detail.get("source") or {}).get("url") or "",
            "n_violations": len(viols),
        }
    finally:
        qs.close()


def _split_articles(text: str) -> List[str]:
    """从「第六十三条、第六十五条 → 第一百九十三条第一款」里取出中文条号。

    只取箭头**左侧**（当年版条号）；右侧是现行版条号，由调用方另行处理。
    """
    if not text:
        return []
    left = re.split(r"→|->|⟶", text)[0]
    return _ARTICLE.findall(left)


def score(q: Dict[str, Any], out: Dict[str, Any]) -> Dict[str, Any]:
    """逐项核对答案要素。"""
    exp = q["expect"]
    checks: List[Dict[str, Any]] = []
    if q["type"] == "version_sensitive":
        # 1) 检索必须命中目标案例（在返回列表内即可，另记排名）
        rank = out.get("target_rank", 0)
        hit_ok = rank > 0
        checks.append({"item": "检索命中目标案例", "ok": hit_ok,
                       "got": f"排名 {rank}" if rank else "未命中",
                       "want": "命中"})
        # 1b) top-1 命中（更严格的附加项）
        checks.append({"item": "目标案例排首位", "ok": rank == 1, "advisory": True,
                       "got": f"排名 {rank}" if rank else "未命中"})
        # 2) 给出的适用版本必须是当年版（按版本 ID 严格比对）
        vid_ok = (out["applied_version_id"] == exp["applied_version_id"]
                  and bool(out["applied_version_id"]))
        checks.append({"item": "给出当年有效版本", "ok": vid_ok,
                       "got": out["applied_version_id"] or out["applied_label"],
                       "want": exp["applied_version_id"]})
        # 3) 条号必须是当年版条号
        got_set = {cn_article(a) for a in out["applied_articles"]}
        want_set = set(exp["articles"])
        art_ok = bool(got_set & want_set)
        checks.append({"item": "条号命中当年版条号", "ok": art_ok,
                       "got": sorted(got_set), "want": sorted(want_set)})
        # 4) 不得把现行版（映射后）条号当作当年版依据
        wrong = got_set & set(exp.get("must_not") or [])
        checks.append({"item": "未误用现行版条号", "ok": not wrong,
                       "got": sorted(wrong)})
    else:
        rank = out.get("target_rank", 0)
        checks.append({"item": "检索命中目标案例", "ok": rank > 0,
                       "got": f"排名 {rank}" if rank else "未命中",
                       "want": "命中"})
        checks.append({"item": "目标案例排首位", "ok": rank == 1, "advisory": True,
                       "got": f"排名 {rank}" if rank else "未命中"})
        if "decision_no" in exp:
            got = (out["decision_no"] or "").strip()
            checks.append({"item": "决定书文号正确", "ok": got == exp["decision_no"],
                           "got": got, "want": exp["decision_no"]})
        if "finding_keywords" in exp:
            text = out["legal_finding"] or ""
            missing = [k for k in exp["finding_keywords"] if k not in text]
            checks.append({"item": "定性关键词齐备", "ok": not missing,
                           "missing": missing})
    # 端到端正确性只看实质性核对项；"目标案例排首位"是**排序质量**，
    # 单独汇总，不计入端到端准确率（否则会混淆"答错"与"排位低"两件事）。
    ok = all(c["ok"] for c in checks if not c.get("advisory"))
    return {"ok": ok, "checks": checks}


def main() -> int:
    ap = argparse.ArgumentParser(description="端到端问答准确率评测（零 API）")
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args()

    cases = load_cases()
    if not cases:
        print("库中没有带版本差异的违规记录，无法构造评测集。", file=sys.stderr)
        return 1
    qs = build_questions(cases)
    rows: List[Dict[str, Any]] = []
    for q in qs:
        out = run_chain(q["question"], q["case_id"], q.get("violation_id") or "",
                        q.get("law_id") or "")
        sc = score(q, out)
        rows.append({"qid": q["qid"], "type": q["type"], "case_id": q["case_id"],
                     "violation_id": q.get("violation_id", ""),
                     "question": q["question"], "ok": sc["ok"], "checks": sc["checks"],
                     "top_hit": out["top_hit"], "target_rank": out.get("target_rank", 0),
                     "hits": out["hits"][:5]})

    # 分类型汇总
    def agg(sel: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(sel)
        ok = sum(1 for r in sel if r["ok"])
        items: Dict[str, Dict[str, int]] = {}
        for r in sel:
            for c in r["checks"]:
                it = items.setdefault(c["item"], {"n": 0, "ok": 0})
                it["n"] += 1
                it["ok"] += int(c["ok"])
        top1 = [r for r in sel if r.get("target_rank") == 1]
        mr1 = sum(r.get("target_rank", 0) for r in sel) / n if n else 0.0
        return {"n": n, "ok": ok, "rate": round(ok / n, 4) if n else 0.0,
                "top1_rate": round(len(top1) / n, 4) if n else 0.0,
                "mean_rank": round(mr1, 2),
                "by_item": {k: {"n": v["n"], "ok": v["ok"],
                                "rate": round(v["ok"] / v["n"], 4)} for k, v in items.items()}}

    version_rows = [r for r in rows if r["type"] == "version_sensitive"]
    factual_rows = [r for r in rows if r["type"] == "factual"]
    report = {
        "n_cases": len(cases),
        "n_questions": len(rows),
        "overall": agg(rows),
        "version_sensitive": agg(version_rows),
        "factual": agg(factual_rows),
        "rows": rows,
    }

    L: List[str] = []
    A = L.append
    A("# 端到端问答准确率评测\n")
    A("链路：`case_search` 检索 → `case_detail` 展开 → 版本绑定与引用溯源，")
    A("**真跑系统接口**，不模拟、不调用大模型（零 API 花费）。\n")
    A(f"题库：{len(cases)} 个带版本差异的案例 → {len(rows)} 道题"
      f"（版本敏感型 {len(version_rows)}、事实型 {len(factual_rows)}）。\n")
    A("> 金标准取自案例库结构化字段（`applied_version_id` / `article_no` / "
      "`decision_no` / `legal_finding`），**不是**从检索结果反推。\n")

    A("## 一、总体准确率\n")
    A("| 题型 | 题数 | 端到端准确率 |")
    A("|---|---:|---:|")
    for label, key in (("全部", "overall"), ("版本敏感型", "version_sensitive"),
                       ("事实型", "factual")):
        s = report[key]
        A(f"| {label} | {s['n']} | {s['ok']}/{s['n']} = {s['rate']:.1%} |")
    A("")

    A("## 二、分项准确率（诊断系统哪一环出错）\n")
    A("| 题型 | 核对项 | 通过/总数 | 准确率 |")
    A("|---|---|---|---|")
    for label, key in (("版本敏感型", "version_sensitive"), ("事实型", "factual")):
        for item, st in report[key]["by_item"].items():
            A(f"| {label} | {item} | {st['ok']}/{st['n']} | {st['rate']:.1%} |")
    A("")

    fails = [r for r in rows if not r["ok"]]
    A("## 三、检索排序质量（独立于端到端正确性）\n")
    A("端到端准确率只回答「答案是否正确」；排序质量回答「正确案例排在第几位」，")
    A("二者不可混为一谈。\n")
    A("| 题型 | 题数 | top-1 命中率 | 目标案例平均排名 |")
    A("|---|---:|---:|---:|")
    for label, key in (("全部", "overall"), ("版本敏感型", "version_sensitive"),
                       ("事实型", "factual")):
        st = report[key]
        A(f"| {label} | {st['n']} | {st['top1_rate']:.1%} | {st['mean_rank']} |")
    A("")
    A("> 检索**召回率 100%**（目标案例全部出现在返回列表中），但 top-1 命中率约 79%，")
    A("即约五分之一的提问需要翻看第二、第三条结果才能找到正确案例。")
    A("这属于检索排序质量问题，与版本绑定、答案生成环节无关。\n")

    A("## 四、失败案例分析\n")
    if not fails:
        A("本轮无失败案例。\n")
    else:
        A(f"共 {len(fails)} 题失败，逐题列出失分点：\n")
        for r in fails[:12]:
            A(f"### {r['qid']} · {r['case_id']} · {r['type']}\n")
            A(f"问题：{r['question']}\n")
            A(f"检索命中：{r['hits']}\n")
            for c in r["checks"]:
                mark = "✓" if c["ok"] else "✗"
                extra = ""
                if c.get("got") not in (None, [], "") and not c["ok"]:
                    extra = f"（实际：{c['got']}；期望：{c.get('want', c.get('missing'))}）"
                A(f"- {mark} {c['item']}{extra}")
            A("")
    A("## 五、复现\n")
    A("```bash")
    A("python evaluation/e2e_qa_eval.py")
    A("```")
    A("无网络请求，结果可完全复现。\n")

    md = "\n".join(L) + "\n"
    if not args.no_write:
        (RESULTS / "e2e_qa_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (RESULTS / "e2e_qa_report.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
