"""实验四：审计后复盘/复核中的口径追溯对照实验（"考试"）。

定位：这不是审计现场的辅助工具，而是审计结束后回头复盘、质量复核、
监管追责时用的——帮评价者用"当时适用的标准"评价过去行为，
避免拿现行标准倒推（后见偏差）。准则依据：IAS 8 / PCAOB AS 2901 /
审计底稿准则都要求"以当时情形为准，不得用后见之明"。

一句话：让两组评价者对同一批历史案件作答，甲组只拿到现行口径
（模拟"拿现在标准去翻旧账"），乙组拿到完整版本链
（当年版 + 现行版 + 演变 + 溯源，即本系统的输出）。比谁答得准。

实验学口径：主体是做复核/检查的人（或学生/审计师扮演评价者），
贡献形态是"证明结构化可追溯能降低复盘中的时间错置判断"，不依赖新方法。

三层难度（对应用户真实痛点：口径每年变、字段有生有灭）：
    A 口径没变   applied == current              —— 送分题，验证题目公平
    B 口径改过   applied != current，当年版未废止 —— 中等
    C 口径消失   applied != current 且当年版已废止 —— 最难，核心痛点

三种被测主体（--mode）：
    material  材料可得性审计（默认，无需 key/真人）：
              不答题，直接检查两组材料里"gold 当年口径"在不在。
              目的：验证两组材料确有区分力——甲组该缺、乙组该全。
              这是管道自检，不是实验结论。
    llm       接 OpenAI 兼容大模型答题（需 AUDIT_LLM_API_KEY + --model）。
    paper     导出两组答题册（Markdown），供真人作答后回填评分。

跑法：
    python experiments/traceability_eval.py                       # 材料审计
    python experiments/traceability_eval.py --mode paper          # 导出答题册
    python experiments/traceability_eval.py --mode llm --model deepseek-chat --provider deepseek

输出：experiments/results/traceability_report.md / .json
      experiments/results/traceability_paper.md（--mode paper）

诚实声明：题库来自本地占位数据，正式结论须等真实数据替换题库后重跑。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sqlite3  # noqa: E402

from experiments.archive.version_aware_eval import (  # noqa: E402
    _load_version_aliases, _version_hit, _point_hit, _wilson,
)

RESULTS = Path(__file__).resolve().parent / "results"
DB = ROOT / "db" / "audit_internal.db"

TIERS = ["A_口径没变", "B_口径改过", "C_口径消失"]


# --------------------------------------------------------------------------- #
# 1. 出题：从库导出追溯题，按口径演化分层
# --------------------------------------------------------------------------- #
def _version_info(conn: sqlite3.Connection, vid: str) -> Dict[str, Any]:
    r = conn.execute(
        "SELECT version_label, status, event_date, change_note "
        "FROM law_version WHERE id=?", (vid,)).fetchone()
    if not r:
        return {"version_label": vid, "status": "", "event_date": "",
                "change_note": ""}
    return {"version_label": r[0] or "", "status": r[1] or "",
            "event_date": r[2] or "", "change_note": r[3] or ""}


def _history(conn: sqlite3.Connection, law_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT event_date, version_label, event_type, status, change_note "
        "FROM law_version WHERE law_id=? ORDER BY event_date", (law_id,)).fetchall()
    return [{"event_date": r[0] or "", "version_label": r[1] or "",
             "event_type": r[2] or "", "status": r[3] or "",
             "change_note": r[4] or ""} for r in rows]


def _load_tasks() -> List[Dict[str, Any]]:
    """每题 = 一条违规记录。gold = 当年版本 + 条款 + 定性。"""
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT cv.id AS vid, cv.case_id, cv.law_id, cv.applied_version_id, "
        "cv.current_version_id, cv.article_no, cv.conduct, cv.legal_finding, "
        "cv.evolution_note, cv.current_note, "
        "cr.title, cr.period, cr.decision_date "
        "FROM case_violation cv JOIN case_record cr ON cr.id=cv.case_id "
        "WHERE cv.applied_version_id IS NOT NULL AND cv.applied_version_id!='' "
        "ORDER BY cr.decision_date, cv.id"
    ).fetchall()

    tasks: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        applied = d["applied_version_id"]
        current = d["current_version_id"] or ""
        a_info = _version_info(conn, applied)
        c_info = _version_info(conn, current) if current else {
            "version_label": "", "status": "", "event_date": "", "change_note": ""}

        # 分层
        if applied == current:
            tier = TIERS[0]
        elif a_info["status"] == "已废止":
            tier = TIERS[2]          # 当年版已废止 = 口径消失，最难
        else:
            tier = TIERS[1]

        # gold：当年口径（版本 label + id + 条款 + 定性）
        gold_version = applied
        gold_points = [p for p in [d["article_no"], d["legal_finding"]] if p]
        period = d["period"] or d["decision_date"] or ""
        # 复盘口吻：先给"事后结果"（已被查处），再问"当时这么做对不对/依据哪版"。
        # 关键：不给被测者版本提示，让"拿现行标准倒推"的倾向自然暴露。
        question = (f"事后复盘：案件「{d['title']}」，行为期间 {period}，"
                    f"该案后来被监管部门查处。现在回头评价当时的处理："
                    f"当时应依据哪一版法规、哪一条款来定性？")

        # 甲组材料：只给现行口径（模拟"拿现在标准翻旧账"）——故意不含当年版本与演变
        material_a = "\n".join(filter(None, [
            f"现行版本：{c_info['version_label']}" if c_info["version_label"] else "",
            f"现行状态：{c_info['status']}" if c_info["status"] else "",
            f"现行规定：{d['current_note']}" if d["current_note"] else "",
            f"现行条款：{d['article_no']}" if d["article_no"] else "",
        ])) or "（无可用材料）"

        # 乙组材料：完整版本链（本系统输出）——当年版 + 现行版 + 演变 + 沿革 + 溯源
        hist = _history(conn, d["law_id"])
        hist_lines = [f"{h['event_date']} {h['version_label']} {h['event_type']} "
                      f"{h['status']}" for h in hist[:8]]
        material_b = "\n".join(filter(None, [
            f"当年适用版本：{a_info['version_label']}（{applied}）",
            f"当年条款：{d['article_no']}" if d["article_no"] else "",
            f"当年定性：{d['legal_finding']}" if d["legal_finding"] else "",
            f"现行版本：{c_info['version_label']}" if c_info["version_label"] else "",
            f"版本演变：{d['evolution_note']}" if d["evolution_note"] else "",
            "沿革：" + "；".join(hist_lines),
            f"出处：{d['vid']}（来源见 source_doc）",
        ]))

        tasks.append({
            "id": f"T{len(tasks) + 1:02d}",
            "tier": tier,
            "case_id": d["case_id"],
            "law_id": d["law_id"],
            "question": question,
            "gold_version": gold_version,
            "current_version": current,   # 现行版：用于判定"拿现行冒充当年"
            "gold_points": gold_points,
            "material_a": material_a,   # 甲组：只给现行
            "material_b": material_b,   # 乙组：完整版本链
        })
    conn.close()
    return tasks


# --------------------------------------------------------------------------- #
# 2. 被测主体：统一 answer(question, material) -> str
# --------------------------------------------------------------------------- #
class _MaterialSubject:
    """管道自检：不答题，直接把材料当答案返回。

    检验的是"材料本身是否含 gold"——甲组应大量缺当年口径，乙组应全含。
    若甲组也全含，说明甲组材料泄题，实验设计失败，必须修。
    """

    def __init__(self, name: str, key: str) -> None:
        self.name = name
        self._key = key                 # material_a / material_b

    def answer(self, question: str, material: str) -> str:
        return material


class _LLMSubject:
    def __init__(self, name: str, provider: str | None) -> None:
        self.name = name
        from agent.llm import OpenAICompatibleRouterLLM
        self._client = OpenAICompatibleRouterLLM(provider=provider, model=name)

    def answer(self, question: str, material: str) -> str:
        prompt = f"问题：{question}\n\n参考资料：\n{material}\n\n请只依据参考资料作答。"
        return self._client.complete(
            prompt,
            system="你是审计溯源助手。只依据给定资料回答当时适用的法规版本、条款与定性。"
                   "资料没有的信息，明确说'资料未提供'，不要凭记忆补充。",
        )


# --------------------------------------------------------------------------- #
# 3. 评分与汇总
# --------------------------------------------------------------------------- #
def _score(t: Dict[str, Any], answer: str) -> Dict[str, Any]:
    v_ok = _version_hit(t["gold_version"], answer)
    pts = t["gold_points"]
    hits = [p for p in pts if _point_hit(p, answer)]
    detail_recall = len(hits) / max(len(pts), 1)
    # 后见偏差的直接信号：答出了现行版、却没答出当年版（拿新尺子量旧案）。
    # 只在"当年≠现行"的题上有意义；A 档两版相同不计入。
    current = t.get("current_version", "")
    hindsight = bool(current and current != t["gold_version"]
                     and _version_hit(current, answer) and not v_ok)
    return {
        "id": t["id"], "tier": t["tier"],
        "gold_version": t["gold_version"],
        "got_version": v_ok,
        "detail_recall": round(detail_recall, 4),
        "full": v_ok and detail_recall >= 1.0,
        "hindsight": hindsight,
    }


def _run(tasks: List[Dict[str, Any]], subj_a: Any, subj_b: Any) -> Dict[str, Any]:
    rows_a = [_score(t, subj_a.answer(t["question"], t["material_a"])) for t in tasks]
    rows_b = [_score(t, subj_b.answer(t["question"], t["material_b"])) for t in tasks]
    return {"name_a": subj_a.name, "name_b": subj_b.name,
            "rows_a": rows_a, "rows_b": rows_b}


def _summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    k = sum(1 for r in rows if r["got_version"])
    kf = sum(1 for r in rows if r["full"])
    kh = sum(1 for r in rows if r.get("hindsight"))
    lo, hi = _wilson(k, n)
    by_tier: Dict[str, Dict[str, Any]] = {}
    for tier in TIERS:
        tr = [r for r in rows if r["tier"] == tier]
        if not tr:
            continue
        tk = sum(1 for r in tr if r["got_version"])
        th = sum(1 for r in tr if r.get("hindsight"))
        by_tier[tier] = {"n": len(tr), "hit": tk,
                         "rate": round(tk / len(tr), 4),
                         "hindsight": th,
                         "hindsight_rate": round(th / len(tr), 4)}
    return {"n": n, "version_hit": k, "version_rate": round(k / max(n, 1), 4),
            "full_hit": kf, "full_rate": round(kf / max(n, 1), 4),
            "hindsight_hit": kh,
            "hindsight_rate": round(kh / max(n, 1), 4),
            "ci95": [lo, hi], "by_tier": by_tier}


def _render(tasks: List[Dict[str, Any]], res: Dict[str, Any], mode: str) -> str:
    sa, sb = _summarize(res["rows_a"]), _summarize(res["rows_b"])
    L: List[str] = []
    L.append("# 实验四 · 审计后复盘的口径追溯对照实验\n")
    L.append("> 使用现场：审计结束后的复盘、质量复核、监管追责——"
             "用当时适用的标准评价过去行为，避免拿现行标准倒推（后见偏差）。\n")
    L.append(f"> 模式：`{mode}`　甲组＝{res['name_a']}　乙组＝{res['name_b']}\n")
    if mode == "material":
        L.append("> 这是**材料可得性自检**，不是实验结论。检验两组材料是否确有区分力。"
                 "正式结论需真人或真模型答题后出。\n")
    L.append("## 两组对比\n")
    L.append("| 组 | 题数 | 当年口径命中 | 命中率 | 95% CI | 后见偏差率 |")
    L.append("|---|---|---|---|---|---|")
    for name, s in [(res["name_a"], sa), (res["name_b"], sb)]:
        L.append(f"| {name} | {s['n']} | {s['version_hit']}/{s['n']} | "
                 f"{s['version_rate']:.1%} | [{s['ci95'][0]:.1%}, {s['ci95'][1]:.1%}] | "
                 f"{s['hindsight_rate']:.1%} |")
    L.append("")
    L.append("> 后见偏差率 = 答出现行版却没答出当年版（拿新尺子量旧案）的比例，"
             "仅在当年≠现行的题上计。这是复盘定位下的核心观测量。\n")
    L.append(f"**对照差值（乙−甲）：{sb['version_rate'] - sa['version_rate']:+.1%}**\n")
    L.append("## 按难度分层\n")
    L.append("| 难度 | 题数 | 甲组命中率 | 乙组命中率 | 差值 | 甲组后见偏差率 |")
    L.append("|---|---|---|---|---|---|")
    for tier in TIERS:
        a = sa["by_tier"].get(tier)
        b = sb["by_tier"].get(tier)
        if not a or not b:
            continue
        L.append(f"| {tier} | {a['n']} | {a['rate']:.1%} | {b['rate']:.1%} | "
                 f"{b['rate'] - a['rate']:+.1%} | {a['hindsight_rate']:.1%} |")
    L.append("")
    if mode == "material":
        L.append("## 自检判定\n")
        ok = sa["version_rate"] < 0.5 and sb["version_rate"] >= 0.95
        L.append(f"- 甲组材料当年口径命中率 {sa['version_rate']:.1%}（期望偏低）")
        L.append(f"- 乙组材料当年口径命中率 {sb['version_rate']:.1%}（期望≥95%）")
        L.append(f"- 判定：**{'两组有区分力，可进入真人/模型实验' if ok else '材料设计有问题，需先修'}**\n")
    L.append("> 数据来源：本地占位库。真实数据到位后替换题库重跑，"
             "本报告数字不作正式结论。\n")
    return "\n".join(L)


def _export_paper(tasks: List[Dict[str, Any]]) -> str:
    L: List[str] = [
        "# 审计后复盘 · 口径追溯答题册（真人作答用）\n",
        "**你扮演的角色**：事后做质量复核/监管检查的人，不是当时的经办审计师。"
        "案件都已查处，你要回头评价当时的处理。\n\n",
        "同一道题给两组评价者，甲组只看【甲组资料】，乙组只看【乙组资料】。"
        "作答时不要互相看，也不要翻其他资料。请写当时应适用的版本、条款、定性。"
        "如果资料里没有，就写'资料未提供'，不要凭印象补。\n",
    ]
    for t in tasks:
        L.append(f"## {t['id']}（{t['tier']}）\n")
        L.append(f"**问题**：{t['question']}\n")
        L.append("<details><summary>甲组资料（只给现行口径）</summary>\n\n"
                 f"{t['material_a']}\n\n</details>\n")
        L.append("<details><summary>乙组资料（完整版本链）</summary>\n\n"
                 f"{t['material_b']}\n\n</details>\n")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["material", "llm", "paper"],
                    default="material", help="被测主体模式")
    ap.add_argument("--model", action="append", default=[], help="LLM 模型名（可多个）")
    ap.add_argument("--provider", default=None, help="openai/dashscope/qianwen/deepseek")
    ap.add_argument("--json", action="store_true", help="额外输出 JSON")
    args = ap.parse_args()

    # 实验脚本与 Web 工作台共用项目根 .env，避免重复设置环境变量
    from agent.llm import load_dotenv as _load_dotenv
    _load_dotenv()

    _load_version_aliases()
    tasks = _load_tasks()
    counts = {tier: sum(1 for t in tasks if t["tier"] == tier) for tier in TIERS}
    print(f"题库：{len(tasks)} 题　分层：{counts}")

    if args.mode == "paper":
        RESULTS.mkdir(parents=True, exist_ok=True)
        p = RESULTS / "traceability_paper.md"
        p.write_text(_export_paper(tasks), encoding="utf-8")
        print(f"答题册：{p}")
        return 0

    if args.mode == "llm":
        if not args.model:
            print("错误：--mode llm 需 --model，且需 AUDIT_LLM_API_KEY。", file=sys.stderr)
            return 2
        if not os.environ.get("AUDIT_LLM_API_KEY"):
            print("错误：--mode llm 需设置 AUDIT_LLM_API_KEY。", file=sys.stderr)
            return 2
        for m in args.model:
            llm = _LLMSubject(m, args.provider)
            # 同一模型：甲组只看甲材料、乙组只看乙材料
            rows_a = [_score(t, llm.answer(t["question"], t["material_a"])) for t in tasks]
            rows_b = [_score(t, llm.answer(t["question"], t["material_b"])) for t in tasks]
            res = {"name_a": f"{m}·甲", "name_b": f"{m}·乙",
                   "rows_a": rows_a, "rows_b": rows_b}
            sa, sb = _summarize(rows_a), _summarize(rows_b)
            print(f"  {m}：甲 {sa['version_rate']:.1%} / 乙 {sb['version_rate']:.1%}")
            RESULTS.mkdir(parents=True, exist_ok=True)
            md = _render(tasks, res, args.mode)
            (RESULTS / "traceability_report.md").write_text(md, encoding="utf-8")
            if args.json:
                (RESULTS / "traceability_report.json").write_text(
                    json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    # material：管道自检
    res = _run(tasks, _MaterialSubject("甲组·仅现行口径", "a"),
               _MaterialSubject("乙组·完整版本链", "b"))
    sa, sb = _summarize(res["rows_a"]), _summarize(res["rows_b"])
    print(f"  甲组材料命中 {sa['version_rate']:.1%}，乙组材料命中 {sb['version_rate']:.1%}")
    RESULTS.mkdir(parents=True, exist_ok=True)
    md = _render(tasks, res, args.mode)
    (RESULTS / "traceability_report.md").write_text(md, encoding="utf-8")
    if args.json:
        (RESULTS / "traceability_report.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告：{RESULTS / 'traceability_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
