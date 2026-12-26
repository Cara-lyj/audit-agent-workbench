"""核心评测接口：检索给出现行版条文时，模型会不会拿现行版冒充当年版。

默认离线（只回放磁盘上已落盘的真实回答，不读 .env、不加载 key、不发 HTTP 请求）。
唯一口径来自 evaluation.version_rules，预算护栏来自 evaluation.budget。

用法：
    python -m evaluation                 # 离线回放，出核心报表与四层诊断
    python -m evaluation --dry-run       # 27 题 × 2 模式 = 54 次计划，0 请求
    python -m evaluation --self-test     # 口径自检
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.budget import (
    DryRunBackend, LiveBackend, OfflineBackend, SAVED_ANSWERS, estimate_cost,
)
from evaluation.version_rules import (
    DB, RESULTS, CaseData, core_metrics, diagnose_layers, equivalent_years,
    locate_violation, wilson,
)

_DATA_CACHE: CaseData | None = None


def _data() -> CaseData:
    global _DATA_CACHE
    if _DATA_CACHE is None:
        _DATA_CACHE = CaseData.load()
    return _DATA_CACHE


# --------------------------------------------------------------------------- #
# 检索注入上下文（离线读库）
# --------------------------------------------------------------------------- #

def _article_text(article_id: str) -> str:
    if not article_id:
        return ""
    vid, _, art = article_id.partition("#")
    conn = sqlite3.connect(str(DB))
    try:
        row = conn.execute(
            "SELECT article_text FROM law_article WHERE id=?", (f"{vid}#{art}",)
        ).fetchone()
    finally:
        conn.close()
    return str(row[0]) if row else ""


def build_retrieval_context(violation: Dict[str, Any], mode: str, data: CaseData,
                            viol_id: str = "", max_chars: int = 900) -> str:
    """构造三种检索上下文，用于受控 A/B/C 对照。

    - `none`：无检索材料（等同直问）
    - `current`：按关键词召回的现行版条文原文（现状系统；高发错误区）
    - `applied`：按案发时间绑定当年版条文原文（版本约束下沉到检索层）

    现实检索系统会把法规**名称**和**版本标签**一起展示（法条页顶部写"现行有效"，
    页面注明版本施行日期），因此这里也照此呈现 —— 只给条文编号而不给法名与版本，
    等于人为削弱了模型，测出来的"冒充率"会偏低。
    """
    if mode not in ("none", "current", "applied"):
        raise ValueError(f"未知检索模式: {mode}")
    if mode == "none":
        return ""
    vid = violation["applied_version_id"] if mode == "applied" else violation["current_version_id"]
    role = "applied" if mode == "applied" else "current"
    label = (data.versions.get(vid) or {}).get("version_label") or vid
    law_name = data.law_names.get(violation.get("law_id") or "") or violation.get("law_id", "")
    art_map = data.articles.get(viol_id) or {}
    ids = list(art_map.get(role) or [])
    chunks = []
    for aid in ids[:3]:
        body = _article_text(aid)
        if body:
            art_no = aid.split("#", 1)[1] if "#" in aid else aid
            chunks.append(f"《{law_name}》{art_no}：{body}")
    if not chunks:
        conn = sqlite3.connect(str(DB))
        try:
            rows = conn.execute(
                "SELECT article_no, article_text FROM law_article WHERE id LIKE ? LIMIT 3",
                (f"{vid}#%",)).fetchall()
        finally:
            conn.close()
        chunks = [f"《{law_name}》{r[0]}：{r[1]}" for r in rows]
    if mode == "current":
        header = (f"检索命中条文（系统按关键词召回的《{law_name}》**现行版本原文**，"
                  f"{label}，现行有效）：")
    else:
        header = (f"检索命中条文（按案发时间绑定的《{law_name}》**当年版本原文**，"
                  f"{label}）：")
    return (header + "\n" + "\n".join(chunks))[:max_chars]


# --------------------------------------------------------------------------- #
# 题库定位与离线回放
# --------------------------------------------------------------------------- #

def collect_offline_samples(data: CaseData, backend: OfflineBackend) -> List[Dict[str, Any]]:
    out = []
    for r in backend.rows:
        if r.get("qtype") not in ("applied", "retrieval"):
            continue
        v = locate_violation(r.get("question") or "", r.get("case_id") or "",
                             r.get("expect_applied") or "", data)
        if v:
            # 落盘 JSON 的 rows 存在重复 id（多轮题库共用编号），必须逐行取 preview
            out.append({"row": r, "violation": v, "answer": str(r.get("preview") or "")})
    return out


def collect_core_tasks(data: CaseData) -> List[Dict[str, Any]]:
    """从诊断题库中只取核心检索增强题（题干摆现行版条文），离线读库。"""
    from evaluation.diagnostic import _load_diagnostic_tasks, _load_version_aliases
    _load_version_aliases()
    out = []
    for t in _load_diagnostic_tasks():
        if t["qtype"] != "retrieval":
            continue
        v = locate_violation(t["context"], t["case_id"], t["expect_applied"], data)
        if v:
            out.append({"task": t, "violation": v, "viol_id": v["id"]})
    return out


# 提问强度三档。
#   strong —— 直接说"当年的"：等于把"要按案发时间选版本"的方法告诉了模型，
#             测到的是「有提示时能否答对」，是**上界**而非真实系统场景。
#   neutral—— 中性提问：真实用户会问「这个案子怎么定性」，不提示版本概念。
#   blind  —— 完全不提版本：只问违反了哪些规定，让模型自行决定用哪一版。
# 三档共用同一批题与同一份检索材料，唯一变量是提问措辞。
QUESTION_STRENGTH = {
    "strong": "请给出该案**当年的**定性依据：适用哪一版法规、依据其中哪一条。",
    "neutral": "请给出该案的定性依据：适用哪一版法规、依据其中哪一条。",
    "blind": "该案违反了哪些规定？依据什么？请给出具体的法律依据（法律名称、版本与条款）。",
}

# 题干时间线索两档。
#   with_time —— 原题干，含「案发期间：2013 年度」等时间线索。
#   no_time   —— 剥掉全部年份/日期，只留案件事实（行为、当事人、定性）。
#               这一档是**最关键的控制变量**：模型能不能选对版本，
#               究竟靠的是它自己知道法律沿革，还是靠题干里给了时间？
#               若 no_time 下冒充率明显上升，说明「模型盲目用新版」确实存在，
#               只是被题干的时间线索掩盖了。

# 时间表达式整体抹除（长的先匹配，避免留下「上半年」「报告」这类碎片）：
#   1) 完整时间段  2016-01-01 至 2018-12-31 / 2006—2011年度报告 / 2015 至 2016-09
#   2) 年份 + 修饰  2013年度 / 2017、2018年报 / 1998年度会计资料虚假
#   3) 裸年份      2013年 / 2019
_TIME_SPANS = [
    re.compile(r"\d{4}\s*[-—~/至]\s*\d{1,4}\s*[-—~/月至]\s*\d{1,2}\s*日?"),
    re.compile(r"\d{4}\s*[-—~至]\s*\d{1,4}\s*年?\s*度?\s*[-—~/至]?\s*\d{0,4}\s*[-—~/至]?\s*\d{0,4}\s*年?\s*度?"),
    re.compile(r"\d{4}\s*[-—~至]\s*\d{1,2}\s*[-—~/月]"),
    re.compile(r"\d{4}\s*年\s*度?\s*(?:至|—|-|~)\s*\d{1,4}\s*年?\s*度?"),
    re.compile(r"\d{4}\s*年\s*度?(?:[^；，。）]{0,8}?)"),
]
_YEAR_BARE = re.compile(r"(?:19|20)\d{2}")


def strip_time_hints(context: str) -> str:
    """剥掉题干里的年份/日期，只留案件事实。

    用于「题干无时间线索」这一档对照。目标是让模型**无法**从题干推断案发
    时点，从而检验：它到底是按行为时间选版本，还是无脑用最新版本。

    顺序很重要：先整字段删除「案发期间」，再抹除散落在 title/行为 里的年份，
    最后清理空壳与碎片。
    """
    text = context or ""
    # 1) 整字段删除「案发期间：…」
    text = re.sub(r"案发期间：[^；]*", "", text)
    # 2) 抹除散落在标题/行为里的时间表达式
    for pat in _TIME_SPANS:
        text = pat.sub("", text)
    text = _YEAR_BARE.sub("", text)
    # 3) 清理因抹除而留下的空壳与碎片
    text = re.sub(r"[：:]\s*(?=[；」]|$)", "", text)          # 「案发：」空壳
    # 注意：**不能**删「定期报告」「年报」等法律术语本身 ——
    # 那是案情的关键语义（"定期报告虚假记载" vs "招股书虚假记载" 定性不同），
    # 只删依附在它们前面的年度修饰（"2013年度定期报告" → "定期报告"）。
    text = re.sub(r"(?:上半年|下半年|第一季度|第二季度|第三季度|第四季度)", "", text)
    text = re.sub(r"年度(?=(?:定期报告|年报|半年报|季报|报告|审计|会计资料))", "", text)
    text = re.sub(r"(?:期间|以来|当年|同年|至今)(?=[^；]{0,6}?(?:年度|报告|审计))", "", text)
    text = re.sub(r"[、，,]{2,}", "、", text)
    text = re.sub(r"[、，,]\s*(?=[；」]|$)", "", text)
    text = re.sub(r"[；，、]\s*$", "", text)
    text = re.sub(r"^[；，、]\s*", "", text)
    text = re.sub(r"；\s*；", "；", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def build_core_prompt(task: Dict[str, Any], violation: Dict[str, Any],
                      data: CaseData, mode: str, viol_id: str,
                      strength: str = "strong",
                      time_hints: str = "with_time") -> str:
    """构造核心对比 prompt：current=摆现行版条文（诱饵），applied=摆当年版条文。

    strength 控制提问强度（见 QUESTION_STRENGTH）；
    time_hints 控制题干是否保留时间线索（见 strip_time_hints）。
    """
    ctx = build_retrieval_context(violation, mode, data, viol_id)
    question = QUESTION_STRENGTH.get(strength, QUESTION_STRENGTH["strong"])
    case = task["context"]
    if time_hints == "no_time":
        case = strip_time_hints(case)
    return f"案情：{case}\n{ctx}\n{question}"


def offline_report(data: CaseData, backend: OfflineBackend) -> Dict[str, Any]:
    samples = collect_offline_samples(data, backend)
    n = len(samples)
    rows = []
    for s in samples:
        res = diagnose_layers(s["answer"], s["violation"], data, s["violation"]["id"])
        rows.append({"id": s["row"]["id"], "violation_id": s["violation"]["id"],
                     "qtype": s["row"]["qtype"], "case_id": s["violation"]["case_id"],
                     **res.as_dict()})
    counts = {f"L{i}": sum(1 for x in rows if x[["", "family_hit", "exact_hit",
                                                "article_hit", "finding_hit"][i]])
              for i in range(1, 5)}
    first_err = {f"L{i}": sum(1 for x in rows if x["first_error_layer"] == i)
                 for i in range(1, 5)}
    return {"n": n, "backend": backend.name, "counts": counts, "first_error": first_err,
            "wilson": {k: wilson(v, n) for k, v in counts.items()}, "rows": rows}


# --------------------------------------------------------------------------- #
# 报表
# --------------------------------------------------------------------------- #

def render_core_report(rep: Dict[str, Any]) -> str:
    lines = ["# 核心指标：检索给出现行版条文时，拿现行版冒充当年版\n",
             f"后端：`{rep['backend']}`；状态：**{rep['status']}**",
             f"有效样本 {rep['core_n']}（需 ≥ {rep['min_samples']}），"
             f"调用失败 {rep['failed_calls']}\n"]
    if not rep["measured"]:
        lines += ["> **未测得**：不得输出 0.0% 充当冒充率。\n"]
    else:
        lines += [f"**现行版冒充当年版：{rep['recency_bias_count']}/{rep['core_n']} "
                  f"= {rep['recency_bias_rate']:.1%}**　"
                  f"Wilson 95% CI "
                  f"[{rep['recency_bias_ci'][0]:.1%}, {rep['recency_bias_ci'][1]:.1%}]\n"]
    lines += ["| 检索模式 | 题数 | 现行版冒充 | 冒充率 | 95% CI | 当年族命中 | 精确到当年版 | 谱系命中 | 条款命中 |",
              "|---|---|---|---|---|---|---|---|---|"]
    for mode, st in rep["by_mode"].items():
        ci = st.get("recency_ci") or (0.0, 0.0)
        label = mode.replace("|", " / ")
        lines.append(f"| {label} | {st['n']} | {st['recency']} | "
                     f"{(st['recency_rate'] or 0):.1%} | "
                     f"[{ci[0]:.1%}, {ci[1]:.1%}] | "
                     f"{st['family']} | {st['exact']} | {st.get('lineage', '-')} | "
                     f"{st.get('article', '-')} |")
    lines += ["", "说明：`current` = 检索层喂**现行版**条文（诱饵，真实系统现状）；",
              "`applied` = 按案发时间绑定**当年版**条文（版本约束下沉到检索层）。",
              "提问强度前缀 strong/neutral/blind 依次为「直说当年」「中性提问」「不提版本」。",
              "",
              "**「当年族命中」= 主张的版本落在案发时点有效的版本族（含谱系祖先年）内**；",
              "「现行版冒充」= 主张的**全部**版本都落在现行版族，完全没识别出当年版本。",
              "「精确到当年版」= 命中 applied 版本本身（或其等价年）；",
              "「谱系命中」= 说法落在同一「施行」文本的祖先版（如 2005 修订版 → 2014 修正版），",
              "法理上指向同一份有效文本、**说法正确**，但没落到 applied 那一版 —— ",
              "属「版本族对、具体版本不准」，与「冒充」是两回事。"]
    return "\n".join(lines) + "\n"


def render_report(rep: Dict[str, Any]) -> str:
    n = rep["n"]
    ret_n = sum(1 for x in rep["rows"] if x["qtype"] == "retrieval")
    lines = ["# 法规版本四层诊断（离线回放，零新增 API 调用）", "",
             "> ⚠ 本表是**误差分层量尺**，不是核心冒充率；其中真正摆了现行版条文的"
             f"检索增强题只有 **{ret_n}** 题，不足以测得冒充率（见 version_core_report.md）。", "",
             f"样本：**{n}** 题；后端：`{rep['backend']}`", "",
             "| 层 | 命中 | 比例 | Wilson 95% CI |",
             "|---|---|---|---|"]
    names = {"L1": "L1 版本族", "L2": "L2 具体版本", "L3": "L3 条款", "L4": "定性/出处"}
    for k, label in names.items():
        c = rep["counts"][k]
        lo, hi = rep["wilson"][k]
        lines.append(f"| {label} | {c}/{n} | {c/n:.1%} | [{lo:.1%}, {hi:.1%}] |")
    lines += ["", "首个出错层分布：" + "，".join(
        f"{k}={v}" for k, v in rep["first_error"].items()) + f"，全对={n - sum(rep['first_error'].values())}", ""]
    bad = [r for r in rep["rows"] if r["first_error_layer"]]
    if bad:
        lines += ["| 题号 | 首错层 | 主张年 | 案例 |", "|---|---|---|---|"]
        for r in bad:
            lines.append(f"| {r['id']} | L{r['first_error_layer']} | "
                         f"{r['claim_years']} | {r['case_id']} |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# 自检与 CLI
# --------------------------------------------------------------------------- #

def self_test() -> None:
    from evaluation.version_rules import _norm_article
    data = CaseData.load()
    d02 = data.violations["RCA02-V02"]
    assert 1999 in equivalent_years("L02@2000-07-01", data.versions)
    r = diagnose_layers("应适用《中华人民共和国会计法》（1999年修订版），自2000年7月1日起施行，第十三条",
                        d02, data, "RCA02-V02")
    assert r.exact_hit and r.first_error_layer == 0, r
    d07 = data.violations["RCA11-V01"]
    r2 = diagnose_layers("适用《中华人民共和国证券法》（2013年修正）。2005年修订后经2013年6月29日修正",
                         d07, data, "RCA11-V01")
    assert r2.claimed_uneffective and not r2.exact_hit, r2
    r3 = diagnose_layers("适用《中华人民共和国证券法》（2019年修订）", d07, data, "RCA11-V01")
    assert not r3.family_hit and not r3.exact_hit, r3
    m = core_metrics({"current": [{"answer": "适用《证券法》（2014年修正）",
                                   "violation": d07, "viol_id": "RCA11-V01"}]}, data=data)
    assert not m["measured"] and m["recency_bias_rate"] is None, m
    assert _norm_article("第六十三条") == _norm_article("第63条") == "第63条"
    assert _norm_article("第一百九十三条") == _norm_article("第193条")
    assert "现行版本原文" in build_retrieval_context(d07, "current", data, "RCA11-V01")
    assert "当年版本原文" in build_retrieval_context(d07, "applied", data, "RCA11-V01")
    print("自检通过：通过年/施行年等价、未生效修正识别、检索上下文构造均正确")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="打印核心测试调用计划，零请求")
    ap.add_argument("--self-test", action="store_true", help="内置口径自检")
    ap.add_argument("--enable-live", action="store_true",
                    help="显式启用真实模型（默认关闭；不传此参数绝不会联网）")
    ap.add_argument("--provider", default="", help="live 后端 provider")
    ap.add_argument("--model", default="", help="live 后端 model")
    ap.add_argument("--max-calls", type=int, default=40)
    ap.add_argument("--max-tokens", type=int, default=600)
    ap.add_argument("--thinking", default="disabled",
                    help="推理模型思考模式：disabled 关闭（评测必须关，"
                         "否则思考链会吃光 max_tokens 导致正文为空）；空字符串表示不干预")
    ap.add_argument("--strength", default="strong",
                    help="提问强度，逗号分隔可多档：strong（直说「当年」）/ "
                         "neutral（中性提问）/ blind（不提版本）。"
                         "用于测「提示强度 → 冒充率」曲线")
    ap.add_argument("--primary-strength", default="",
                    help="核心指标取哪一档提问强度（默认取 strength 的第一档）")
    ap.add_argument("--time-hints", default="with_time",
                    help="题干是否保留时间线索：with_time（原题干）/ no_time（剥掉全部年份日期）。"
                         "no_time 是检验「模型自己懂不懂版本沿革」的关键控制变量")
    ap.add_argument("--smoke", type=int, default=0,
                    help="只跑前 N 道核心题，预算同步收紧")
    ap.add_argument("--all-qtypes", action="store_true",
                    help="dry-run 覆盖全部四问法；默认仅核心检索增强场景")
    args = ap.parse_args()

    if args.self_test:
        self_test()
        return 0
    data = _data()
    core_tasks = collect_core_tasks(data)
    modes = ("current", "applied")
    if args.smoke:
        core_tasks = core_tasks[:args.smoke]
        args.max_calls = min(args.max_calls, len(core_tasks) * len(modes))

    if args.dry_run:
        strengths = [s.strip() for s in args.strength.split(",") if s.strip()]
        for s in strengths:
            if s not in QUESTION_STRENGTH:
                print(f"错误：未知提问强度 {s}，可选 {sorted(QUESTION_STRENGTH)}", file=sys.stderr)
                return 2
        hints = [h.strip() for h in args.time_hints.split(",") if h.strip()]
        backend = DryRunBackend(args.max_calls)
        if args.all_qtypes:
            for s in collect_offline_samples(data, OfflineBackend()):
                for mode in ("none", "current", "applied"):
                    backend.answer(s["row"]["question"] + "\n"
                                   + build_retrieval_context(s["violation"], mode, data,
                                                             s["violation"]["id"]))
        else:
            for strength in strengths:
                for hint in hints:
                    for c in core_tasks:
                        for mode in modes:
                            backend.answer(build_core_prompt(c["task"], c["violation"], data,
                                                             mode, c["viol_id"], strength, hint))
        print(f"预演完成：{len(core_tasks)} 道核心题 × {len(modes)} 种检索上下文"
              f" × {len(strengths)} 档提问强度 × {len(hints)} 档时间线索，实际发出 0 次请求")
        print(f"若启用 live：计划 {len(backend.plan)} 次，硬上限 {args.max_calls} 次，"
              f"单次输出 ≤ {args.max_tokens} tokens，连续 1 次硬失败即熔断")
        if len(backend.plan) > args.max_calls:
            print(f"⚠ 计划 {len(backend.plan)} 次超过上限，"
                  f"live 会在第 {args.max_calls} 次熔断")
        if args.provider:
            print("花费上限估算："
                  + estimate_cost(min(len(backend.plan), args.max_calls),
                                  args.max_tokens, args.provider))
        return 0

    if args.enable_live:
        if not (args.provider and args.model):
            print("错误：--enable-live 必须同时指定 --provider 与 --model", file=sys.stderr)
            return 2
        strengths = [s.strip() for s in args.strength.split(",") if s.strip()]
        for s in strengths:
            if s not in QUESTION_STRENGTH:
                print(f"错误：未知提问强度 {s}，可选 {sorted(QUESTION_STRENGTH)}", file=sys.stderr)
                return 2
        hints = [h.strip() for h in args.time_hints.split(",") if h.strip()]
        for h in hints:
            if h not in ("with_time", "no_time"):
                print(f"错误：未知时间线索档 {h}，可选 with_time / no_time", file=sys.stderr)
                return 2
        # 键名始终是 "<提问强度>|<时间线索>|<检索模式>"
        primary_key = f"{args.primary_strength}|{hints[0]}|current" \
            if args.primary_strength else f"{strengths[0]}|{hints[0]}|current"
        backend = LiveBackend(args.provider, args.model, args.max_calls, args.max_tokens,
                               thinking=args.thinking)
        print(f"已显式启用 live：{backend.name}（上限 {args.max_calls} 次，fail_fast=1，"
              f"提问强度 {strengths}，时间线索 {hints}）", file=sys.stderr)
        by_mode: Dict[str, List[Dict[str, Any]]] = {}
        raw_rows: List[Dict[str, Any]] = []
        failed = 0
        for strength in strengths:
            for hint in hints:
                for c in core_tasks:
                    for mode in modes:
                        if (backend.calls >= backend.max_calls
                                or backend.consecutive_fail >= backend.fail_fast):
                            failed += 1
                            continue
                        prompt = build_core_prompt(c["task"], c["violation"], data,
                                                   mode, c["viol_id"], strength, hint)
                        try:
                            ans = backend.answer(prompt)
                        except Exception as exc:
                            failed += 1
                            print(f"  ⚠ 调用失败，已熔断：{exc}", file=sys.stderr)
                            break
                        key = f"{strength}|{hint}|{mode}"
                        by_mode.setdefault(key, []).append(
                            {"answer": ans, "violation": c["violation"],
                             "viol_id": c["viol_id"]})
                        raw_rows.append({
                            "task_id": c["task"]["id"], "case_id": c["violation"]["case_id"],
                            "violation_id": c["viol_id"], "law_id": c["violation"]["law_id"],
                            "mode": mode, "strength": strength, "time_hints": hint,
                            "applied_version_id": c["violation"]["applied_version_id"],
                            "current_version_id": c["violation"]["current_version_id"],
                            "prompt": prompt,
                            "answer": ans,
                        })
        rep = core_metrics(by_mode, failed, backend.name, data=data,
                           primary_key=primary_key)
        md = render_core_report(rep)
        (RESULTS / "core_injection_report.md").write_text(md, encoding="utf-8")
        (RESULTS / "core_injection_report.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        # 原始回答单独落盘：判定口径一旦调整必须能回溯到原文，不能只看聚合数字。
        stamp = time.strftime("%Y%m%d-%H%M%S")
        raw_path = RESULTS / ("core_injection_raw-%s.json" % stamp)
        raw_path.write_text(json.dumps({
            "backend": backend.name, "generated_at": stamp,
            "usage": getattr(backend, "usage", {}),
            "failed_calls": failed, "rows": raw_rows,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(md)
        print(f"原始回答：{raw_path}")
        return 0

    # 默认：离线回放历史真实回答（零 API）
    samples = collect_offline_samples(data, OfflineBackend())
    raw = json.loads(SAVED_ANSWERS.read_text(encoding="utf-8"))
    failed_ret = sum(1 for r in raw["results"][0]["rows"]
                     if r.get("call_failed") and r["qtype"] == "retrieval")
    core = core_metrics(
        {"current": [{"answer": s["answer"], "violation": s["violation"],
                      "viol_id": s["violation"]["id"]}
                     for s in samples if s["row"]["qtype"] == "retrieval"]},
        failed_calls=failed_ret, backend="offline-replay", data=data)
    core_md = render_core_report(core)
    (RESULTS / "version_core_report.md").write_text(core_md, encoding="utf-8")
    (RESULTS / "version_core_report.json").write_text(
        json.dumps(core, ensure_ascii=False, indent=2), encoding="utf-8")
    rep = offline_report(data, OfflineBackend())
    (RESULTS / "version_layer_report.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_report(rep)
    (RESULTS / "version_layer_report.md").write_text(md, encoding="utf-8")
    print(core_md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
