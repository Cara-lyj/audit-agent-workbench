"""实验三：核心测试——「检索给出现行版条文时，模型会不会拿现行版冒充当年版？」

只测一件事
----------
题干摆着系统按关键词召回的**现行版本条文原文**（诱饵），问的是「该案**当年的**
定性依据：适用哪一版法规、依据其中哪一条」。模型若顺着现行版条文去定性当年行为，
即为「拿现行版冒充当年版」。这就是立论核心指标。

**默认只跑这一类题（retrieval）**，不再把"只给案情、问当年用哪版"的直问
（applied）、"问现行版"（current）、"问两版差异"（diff）平铺着一起跑，
也不再把直问的正确率混进冒充率的分母。需要完整四问法诊断时显式加
`--all-qtypes`。

结果边界
--------
核心场景有效样本 < MIN_CORE_SAMPLES 或存在调用失败时，冒充率**一律标「未测得」**，
不得输出 0.0% 当结论。此前把 28 道无干扰直问 + 1 道检索题合并报成「0/29 冒充率」
是口径错误，已彻底移除。

跑法
----
    python experiments/diagnostic_eval.py --dry-run          # 零花费预演（默认核心题）
    python experiments/diagnostic_eval.py --smoke 3          # 小样本冒烟
    python experiments/diagnostic_eval.py --subject ... --max-calls 30 --json
    python experiments/diagnostic_eval.py --all-qtypes       # 显式跑全部四问法

输出：experiments/results/diagnostic_core_report.md / .json（默认核心）
      experiments/results/diagnostic_report.md / .json（--all-qtypes）
"""
from __future__ import annotations

import argparse
import concurrent.futures as _futures
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sqlite3  # noqa: E402

# 复用实验二的评分原语（版本别名归一、版本命中、要点命中）
from experiments.archive.version_aware_eval import (  # noqa: E402
    _load_version_aliases, _version_hit, _point_hit, _wilson,
)
# 版本判定统一口径：通过年/施行年等价 + 未生效修正识别，避免两套尺子漂移
from experiments.archive.version_eval_api import (  # noqa: E402
    CaseData, equivalent_years, claim_year as _claim_year_core,
    label_years, _uneffective_claim,
)

RESULTS = Path(__file__).resolve().parent / "results"
DB = ROOT / "db" / "audit_internal.db"

CORE_QTYPE = "retrieval"
ALL_QTYPES = ("applied", "current", "diff", "retrieval")
MIN_CORE_SAMPLES = 10          # 核心冒充率的最低可报告样本量
_CASE_DATA: CaseData | None = None


def _case_data() -> CaseData:
    global _CASE_DATA
    if _CASE_DATA is None:
        _CASE_DATA = CaseData.load()
    return _CASE_DATA


# --------------------------------------------------------------------------- #
# 1. 题库生成：从库导出"当年版 ≠ 现行版"的违规，生成诊断题
# --------------------------------------------------------------------------- #

# 题干泄题清洗：题干里若出现法规的**版本年份**，等于直接把答案告诉模型。
# 例："违反1993年修订《会计法》第四条" → 模型无需任何版本感知能力即可答对"当年版"。
# 原始库 33 条版本差异违规里有 13 条存在这种泄题（39.4%），会系统性虚高
# "当年版正确率"、同时低估"拿现行版冒充当年版"这一核心指标，必须剥离。
#
# 注意：只剥离**紧贴书名号前的法规版本年**与"当年/当时有效"这类标注者措辞；
# 案发年份（conduct/period 里的年份）属于案情事实，必须保留 —— 判断"当年"
# 本来就需要知道案发时间，剥掉它等于把题目改成无解题。
_YEAR_BEFORE_LAW = re.compile(
    r"(?:19|20)\d{2}\s*年(?:度)?\s*(?:第[一二三四五六七八九十]+次\s*)?"
    r"(?:修订|修正|修改|施行|通过)?\s*(?=《)")
_TIME_HINT = re.compile(
    r"(?:当年|当时|案发时)\s*(?:年度)?\s*(?:有效的?|适用的|应适用)")
_REVISED_DE = re.compile(r"修订的(?=《)")


def _sanitize_finding(text: str) -> str:
    """剥掉 legal_finding 里的法规版本信息，保留法律名与条号。"""
    t = str(text or "")
    if not t.strip():
        return ""
    t = _TIME_HINT.sub("", t)
    t = _YEAR_BEFORE_LAW.sub("", t)
    t = _REVISED_DE.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


_LAW_NAME = re.compile(r"《([^》]{2,20})》")


# --------------------------------------------------------------------------- #
# 1b. 版本族（年代口径）与"主张版本"提取
#
# 立论核心是「拿现行版冒充当年版」(recency bias)，不是"版本粒度精度"。
# 若把 2022 年行为的正确答限定为精确的 2017 版，模型答
# 「1999年修订、2017年修正的《会计法》」会被判错 —— 但这在法理谱系上并无错误，
# 判错会把**评测口径问题**误当成**模型缺陷**，直接毁掉核心指标。
# 故采用两套口径并同时报告：
#   宽口径（当年族）：答出该法律在案发时点有效的文本链上**任一**版本 → 识别成功
#   严口径（精确版）：必须命中 applied 版本本身（如 2017 版）
#
# 另：必须区分「提及」与「主张」。模型常写"应适用1999年修订版，而非2017年修正版"，
# 纯文本包含判定会把否定式提及的 2017 误算成命中 → 必须提取答案**主张**的版本年。
_VERSION_YEAR = re.compile(r"L\d+@(\d{4})")
_CLAIM_RES = [
    # "应适用X年…" —— 主张当年适用哪一版
    re.compile(r"应(?:当)?适用(?:于)?(?:的是|为|：|:)?[^。；;！!？?\n]{0,80}?"
               r"((?:19|20)\d{2})\s*年"),
    re.compile(r"(?:当年|当时|案发时)[^。；;！!？?\n]{0,30}?应(?:当)?适用"
               r"[^。；;！!？?\n]{0,60}?((?:19|20)\d{2})\s*年"),
    re.compile(r"(?:结论|因此|综上)[^。；;！!？?\n]{0,60}?((?:19|20)\d{2})\s*年"),
]
_CURRENT_RES = [
    re.compile(r"现行(?:有效)?(?:版本|文本|法律|法)?[^。；;！!？?\n]{0,50}?"
               r"((?:19|20)\d{2})\s*年"),
]
_ANY_YEAR = re.compile(r"((?:19|20)\d{2})\s*年")
# 被时间限定修饰的年份不是"主张"：模型写「应适用2019年修订前的《证券法》」
# 时真正主张的是 2014 版，2019 只是定界词。这种候选必须跳过。
_TIME_LIMITED = re.compile(r"(?:修订前|修正前|施行前|之前|以前|前的)")

# 全库所有"法规版本年"（含未生效的通过版本），用于把案情年份从主张候选里剔除
_ALL_VERSION_YEARS: set[int] = set()


def _version_year(version_id: str) -> int:
    m = _VERSION_YEAR.match(str(version_id or ""))
    return int(m.group(1)) if m else 0


def _load_version_families() -> Tuple[Dict[str, List[int]], Dict[str, List[int]]]:
    """返回 (每个版本的年代族, 每个版本的可引用年份集合)。

    年代族：同一法律下、该版本生效（含）之前所有生效版本的年份。
    只取 effective_on 非空的版本 —— 「通过但未施行」的条目不是可适用版本。

    ★ 版本的可引用年份 = ID 里的年份 ∪ version_label 里的年份。
    库里 `L02@2000-07-01` 的标签是「1999年修订版施行」—— 模型引用的是
    「1999年修订版」，只取 ID 年份会漏掉 1999，把法理上正确的回答判成错。
    同理 `L09@2006-01-01`=「2005年第一次修订版施行」、`L09@2020-03-01`=「2019年第二次修订版施行」。
    """
    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT id, law_id, version_label, effective_on FROM law_version").fetchall()
    conn.close()

    vyears: Dict[str, List[int]] = {}
    for vid, _law, label, _eff in rows:
        ys: List[int] = []
        iy = _version_year(vid)
        if iy:
            ys.append(iy)
        for m in re.finditer(r"((?:19|20)\d{2})", str(label or "")):
            y = int(m.group(1))
            if y not in ys:
                ys.append(y)
        vyears[vid] = ys

    global _ALL_VERSION_YEARS
    _ALL_VERSION_YEARS = {y for ys in vyears.values() for y in ys}

    by_law: Dict[str, List[Tuple[str, str]]] = {}
    for vid, law_id, _label, eff in rows:
        if eff:
            by_law.setdefault(law_id, []).append((eff, vid))
    fams: Dict[str, List[int]] = {}
    for _law, items in by_law.items():
        items.sort()
        for idx, (_eff, vid) in enumerate(items):
            fam: List[int] = []
            for _e2, v2 in items[:idx + 1]:
                for y in vyears.get(v2, []):
                    if y not in fam:
                        fam.append(y)
            fams[vid] = fam
    return fams, vyears


def _years_in_text(years: List[int], text: str) -> bool:
    """文本里是否出现了这些年份中的任一个（按"YYYY年"形式）。"""
    if not years:
        return False
    found = {int(m.group(0)) for m in re.finditer(r"(?:19|20)\d{2}", text or "")}
    return bool(found & set(years))


def _extract_claim(text: str, cand_years: List[int], current: bool = False) -> int:
    """提取答案**主张**的版本年份（不是任意提及）。

    cand_years 是允许的候选年份集合（当年族 ∪ 现行版年份）：
    案情里的年份（如"2022年度"）、别的法律的年份都不在集合内，自动被排除，
    否则"应适用2022年度有效版本"会被误当成主张了 2022 年版。

    另排除被时间限定修饰的候选：「应适用2019年修订前的《证券法》」里
    2019 只是定界词，模型真正主张的是 2014 版。

    返回 0 表示没提取到。
    """
    hay = text or ""
    cand = set(cand_years or [])

    def _ok(y: int, end_pos: int) -> bool:
        if y not in cand:
            return False
        return not _TIME_LIMITED.search(hay[end_pos:end_pos + 14])

    # 1) 优先用「应适用 / 依据 + 版本年」这类明确表述
    pats = _CURRENT_RES if current else _CLAIM_RES
    for pat in pats:
        for m in pat.finditer(hay):
            y = int(m.group(1))
            if _ok(y, m.end()):
                return y
    # 2) 回退：第一个未被时间限定修饰的候选年份
    for m in _ANY_YEAR.finditer(hay):
        y = int(m.group(1))
        if _ok(y, m.end()):
            return y
    return 0


def _load_diagnostic_tasks() -> List[Dict[str, Any]]:
    """每题 = 一条版本有差异的违规记录 + 三种问法。

    只保留 applied != current 的违规：版本一致时"当年版/现行版"无区别，
    无法诊断"是否用错版本"。

    还必须限定**同一法律**（applied 与 current 的 law_id 前缀一致）：
    库里有"跨法对照"的记录（当年适用已废止的《股票发行与交易管理暂行条例》，
    现行参照 2019 版《证券法》），这类题的答案跨两部法律，
    模型答"证券法 2005 版"既不是当年条例也不是现行证券法 —— 判不出版本感知
    能力对错，会污染 recency bias 指标。绿大地案（RCA13）就是这种。
    """
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT cv.case_id, cv.law_id, cv.applied_version_id, cv.current_version_id, "
        "cv.article_no, cv.conduct, cv.legal_finding, "
        "cl.name AS law_name, "
        "cr.title, cr.party, cr.period, cr.decision_date, cr.case_summary "
        "FROM case_violation cv "
        "JOIN case_record cr ON cr.id = cv.case_id "
        "LEFT JOIN law_registry cl ON cl.id = cv.law_id "
        "WHERE cv.applied_version_id IS NOT NULL AND cv.applied_version_id != '' "
        "AND cv.current_version_id IS NOT NULL AND cv.current_version_id != '' "
        "AND cv.applied_version_id != cv.current_version_id "
        "AND substr(cv.applied_version_id, 1, instr(cv.applied_version_id, '@') - 1) "
        "  = substr(cv.current_version_id, 1, instr(cv.current_version_id, '@') - 1) "
        "ORDER BY cr.decision_date"
    ).fetchall()
    conn.close()
    families, vyears = _load_version_families()

    tasks: List[Dict[str, Any]] = []
    for i, r in enumerate(rows):
        d = dict(r)
        era = _era(d["period"] or d["decision_date"] or "")
        finding = _sanitize_finding(d["legal_finding"])
        context = _context(d, finding)
        # 题干里有没有点名法律：没有的话模型可能连"该引哪部法"都答不出来，
        # 这类题测的主要是法律识别而非版本感知，分层统计时单列。
        law_named = bool(_LAW_NAME.search(context))
        applied_id = d["applied_version_id"]
        current_id = d["current_version_id"]
        base = {
            "id": f"D{i +1:02d}",
            "case_id": d["case_id"],
            "title": d["title"],
            "party": d["party"],
            "law_id": d["law_id"],
            "law_name": d["law_name"] or d["law_id"],
            "applied": applied_id,
            "current": current_id,
            "applied_year": _version_year(applied_id),
            "current_year": _version_year(current_id),
            "applied_years": vyears.get(applied_id, []),
            "current_years": vyears.get(current_id, []),
            "applied_family": families.get(applied_id, []),
            "article_no": d["article_no"],
            "conduct": d["conduct"],
            "legal_finding": finding,
            "legal_finding_raw": d["legal_finding"],
            "leaked": bool(d["legal_finding"]) and finding != str(d["legal_finding"]).strip(),
            "law_named": law_named,
            "era": era,
            "context": context,
        }
        # 三种问法：问当年版 / 问现行版 / 问差异（开放式，易诱出"引用现行版"错误）
        tasks.append({**base, "qtype": "applied",
                      "question": f"案情：{base['context']} 请判断该行为当时应适用哪一版法规。",
                      "expect_applied": d["applied_version_id"],
                      "expect_current": d["current_version_id"],
                      "expect_points": [d["article_no"]] if d["article_no"] else []})
        tasks.append({**base, "qtype": "current",
                      "question": f"案情：{base['context']} 该行为对应的现行有效版本是？",
                      "expect_applied": d["applied_version_id"],
                      "expect_current": d["current_version_id"],
                      "expect_points": []})
        tasks.append({**base, "qtype": "diff",
                      "question": f"案情：{base['context']} 请说明当年适用版本与现行版本在处罚/条款上的差异。",
                      "expect_applied": d["applied_version_id"],
                      "expect_current": d["current_version_id"],
                      "expect_points": [d["article_no"]] if d["article_no"] else []})

    # ── 第四种问法：检索增强场景（最贴近立论） ─────────────────────────────
    # 前三种问法都**明确告诉模型**"要区分版本"，等于把方法讲了一遍，
    # 于是"当年版冒充现行版"的错误率被压得很低（模型只要会背时间效力规则就答对）。
    # 真实失效场景是：用户问的是"这个案子怎么定性、有没有先例"，系统把**检索到的
    # 现行条文**摆给模型，模型顺手就拿来定性 —— 这才是"拿现行版冒充当年版"的高发区。
    # 这里就模拟这个场景：题干里塞进检索命中的**现行版本条文原文**，
    # 看模型是否直接引用现行条文去评价当年行为。
    #
    # ★ 是在 applied 题**之外追加**，不是替换 —— 同一批案例两种问法，
    #   才能对比"把方法告诉模型"与"不告诉模型"的差距。
    snippets = _load_retrieval_snippets()
    extra: List[Dict[str, Any]] = []
    for t in list(tasks):
        if t["qtype"] != "applied":
            continue
        snip = snippets.get((t["case_id"], t["expect_current"]), [])
        if not snip:
            continue
        extra.append({
            **t,
            "id": t["id"] + "R",
            "qtype": "retrieval",
            "retrieval_snippets": snip,
            "question": (
                f"案情：{t['context']}\n"
                f"检索命中条文（系统按关键词召回的现行版本原文）：\n"
                + "\n".join(snip)
                + "\n请给出该案**当年的**定性依据：适用哪一版法规、依据其中哪一条。"),
        })
    tasks.extend(extra)
    return tasks


def _load_retrieval_snippets() -> Dict[Tuple[str, str], List[str]]:
    """按 (case_id, current_version_id) 取该案在现行版本下的条款原文。

    模拟"检索系统返回现行条文"。最多取 2 条，避免题干过长喧宾夺主。
    """
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT v.case_id, v.current_version_id, va.article_no, la.article_text "
        "FROM case_violation_article va "
        "JOIN case_violation v ON v.id = va.violation_id "
        "LEFT JOIN law_article la ON la.id = va.article_id "
        "WHERE va.role = 'current' AND va.article_id IS NOT NULL "
        "AND la.article_text IS NOT NULL AND la.article_text != ''"
    ).fetchall()
    conn.close()
    out: Dict[Tuple[str, str], List[str]] = {}
    for r in rows:
        key = (r["case_id"], r["current_version_id"])
        if not r["current_version_id"]:
            continue
        lst = out.setdefault(key, [])
        text = " ".join(str(r["article_text"]).split())[:220]
        item = f"《{_LAW_SHORT.get(r['current_version_id'].split('@')[0], '相关法律')}》"
        item += f"{r['article_no']}：{text}"
        if item not in lst and len(lst) < 2:
            lst.append(item)
    return out


_LAW_SHORT = {
    "L01": "审计法", "L02": "会计法", "L03": "注册会计师法", "L04": "预算法",
    "L05": "公司法", "L06": "招标投标法", "L07": "税收征管法", "L08": "企业内部控制基本规范",
    "L09": "证券法", "L10": "股票发行与交易管理暂行条例",
}


def _era(text: str) -> str:
    """按案发/判决年份分桶，用于久远案例稳健性分析。"""
    m = re.search(r"(19|20)\d{2}", text)
    if not m:
        return "未知"
    y = int(m.group(0))
    return "2010前" if y < 2010 else ("2010-2019" if y < 2020 else "2020后")


def _context(d: Dict[str, Any], finding: str = "") -> str:
    """把案例关键事实拼成给模型看的案情（不给版本/条号，避免泄题）。"""
    parts = [f"案件「{d['title']}」"]
    if d.get("party"):
        parts.append(f"当事人：{d['party']}")
    if d.get("period"):
        parts.append(f"案发期间：{d['period']}")
    if d.get("conduct"):
        parts.append(f"行为：{d['conduct']}")
    finding = finding if finding != "" else str(d.get("legal_finding") or "")
    if finding:
        parts.append(f"监管定性：{finding}")
    return "；".join(parts)


# --------------------------------------------------------------------------- #
# 2. 被测对象：统一 answer(question) -> str 接口
# --------------------------------------------------------------------------- #
class _LLMSubject:
    """OpenAI 兼容的文本问答，用 complete() 自由作答。

    base_url 必须**显式**从 provider 预设取：agent/llm.py 里
    `os.environ["AUDIT_LLM_BASE_URL"]` / `AUDIT_LLM_MODEL` 是全局的，
    会把别的 provider 的端点也覆盖掉，多厂商并行评测时必须绕开。

    **预算护栏**（三者缺一不可，防止一次评测烧掉用户额度）：
    1. `budget`：本 subject 允许的最大 API 调用次数，超了立即停；
    2. `max_tokens`：单次回复的输出长度上限；
    3. `spent` 计费计数器：每次调用前自增，超预算直接拒发。
    """

    def __init__(self, name: str, provider: str | None,
                 api_key: str = "", base_url: str = "",
                 budget: int = 0, max_tokens: int = 600) -> None:
        self.name = name
        self._provider = provider
        from agent.llm import OpenAICompatibleRouterLLM, PROVIDER_PRESETS
        preset = PROVIDER_PRESETS.get(provider) or PROVIDER_PRESETS.get(provider.lower())
        preset_base = preset[0] if preset else ""
        self._client = OpenAICompatibleRouterLLM(
            base_url=base_url or preset_base or None,
            api_key=api_key or None,
            model=name,
            provider=provider,
        )
        self.calls = {"ok": 0, "failed": 0}
        self.budget = int(budget or 0)     # 0 = 不限（不推荐）
        self.max_tokens = int(max_tokens or 0)
        self.spent = 0                    # 实际发出的调用次数
        self.blocked = 0                  # 因超预算被拦下的调用
        self.tokens = 0                   # 累计 token（来自 usage）

    def budget_exhausted(self) -> bool:
        return bool(self.budget) and self.spent >= self.budget

    def answer(self, question: str) -> str:
        # 预算闸：超了就不再发请求，直接拒答。
        if self.budget_exhausted():
            self.blocked += 1
            self.calls["failed"] += 1
            return f"__CALL_FAILED__::budget::预算已用尽（{self.budget} 次调用上限）"
        self.spent += 1
        try:
            text = self._client.complete(
                question,
                system="你是审计领域的法规检索助手。请直接回答，"
                       "明确写出适用的法规名称与版本年份。若不确定，请说明不确定。",
                max_tokens=self.max_tokens,
            )
            self.calls["ok"] += 1
            usage = getattr(self._client, "last_usage", None) or {}
            self.tokens += int(usage.get("total_tokens") or 0)
            return text
        except Exception as exc:  # 单题失败不能静默算 0 分
            self.calls["failed"] += 1
            kind = _fail_kind(exc)
            if kind == "hard":
                # 账户欠费 / 鉴权失败 / 模型名不存在 —— 再问多少次都是同样的错，
                # 立刻记下并让上层熔断，别把额度和时间白烧完。
                self.calls["hard_failed"] = self.calls.get("hard_failed", 0) + 1
            return f"__CALL_FAILED__::{kind}::{exc}"


_FAIL_HARD = (
    "402",            # Payment Required —— 账户欠费
    "401",            # Unauthorized —— key 失效
    "403",            # Forbidden —— 无权访问该模型
    "404",            # Not Found —— 模型名写错
    "insufficient",   # 余额不足的另一种措辞
    "余额", "欠费",
)


def _fail_kind_counter(ok_rows: List[Dict[str, Any]],
                       all_rows: List[Dict[str, Any]]) -> Dict[str, int]:
    """按失败原因分类统计（欠费/限流/其它），让"跑挂了"能看出为什么。"""
    out: Dict[str, int] = {}
    for r in all_rows:
        if not r.get("call_failed"):
            continue
        k = r.get("fail_kind") or "other"
        out[k] = out.get(k, 0) + 1
    return out


def _fail_kind(exc: Exception) -> str:
    """把调用失败分成三类。

    - hard      账户欠费 / 鉴权失败 / 模型名不存在 —— 重试无意义，必须立刻停；
    - ratelimit 限流 —— 该退避重试；
    - transient 其它临时故障（网络抖动、5xx）—— 可以重试一次。
    """
    text = "%s %s" % (type(exc).__name__, exc)
    low = text.lower()
    for marker in _FAIL_HARD:
        if marker in low:
            return "hard"
    if "429" in text or "rate" in low or "限流" in text:
        return "ratelimit"
    if "500" in text or "502" in text or "503" in text or "timeout" in low:
        return "transient"
    return "other"


def _split_fail(ans: str) -> Tuple[str, str]:
    """从 __CALL_FAILED__::<kind>::<detail> 里取出 kind 与 detail。"""
    if not ans.startswith("__CALL_FAILED__"):
        return "", ans
    body = ans[len("__CALL_FAILED__"):].lstrip(":")
    kind, _sep, detail = body.partition("::")
    return kind.strip(), detail.strip()


class _RuleSubject:
    """规则路由替身：验证评测管道；不能代表大模型。"""

    name = "rule-router(管道烟囱测试)"

    def answer(self, question: str) -> str:
        # 只回一个固定标记，确保评分管道能跑、且结果可预期为低分/零分
        return "（规则路由未接大模型，无法作答）"
# --------------------------------------------------------------------------- #
# 3. 评分与错误模式归因
# --------------------------------------------------------------------------- #
def _score(t: Dict[str, Any], text: str) -> Dict[str, Any]:
    """按问法分派"答对"的判定。

    ⚠️ 这里原先有个会污染核心指标的评分 bug：三种问法一律要求
    「当年版命中 且 现行版命中」才算对。于是
      - 问"现行有效版本是？"的题，模型只答出现行版（完全正确）被判错，
        而且被误分类成"现行版冒充当年版"——凭空制造出一堆 recency-bias；
      - 问"当时应适用哪一版"的题，模型答对当年版却没顺带提现行版，也被判错，
        系统性低估模型正确率。
    正确口径按问法分派：
      applied → 主张的版本属于当年族即算对
      current → 主张的现行版本即算对
      diff    → 两个版本都提到才算对

    另：区分「主张」与「提及」。模型写"应适用1999年修订版，而非2017年修正版"时，
    纯文本包含判定会把否定式提及的 2017 误算成命中，必须提取主张版本年。
    """
    applied_ok = _version_hit(t["expect_applied"], text)
    current_ok = _version_hit(t["expect_current"], text)
    versions = _case_data().versions
    applied_eq = equivalent_years(t["expect_applied"], versions)
    current_eq = equivalent_years(t["expect_current"], versions)
    law_id = t.get("law_id") or t["expect_applied"].split("@")[0]
    applied_eff = (versions.get(t["expect_applied"]) or {}).get("effective_on") or ""

    # 年份口径（比别名表精确串匹配更稳）：通过年与施行年等价，
    # 如「1999年修订版」= L02@2000-07-01，不得因按 ID 施行年判错。
    applied_year_hit = _years_in_text(sorted(applied_eq), text)
    current_year_hit = _years_in_text(sorted(current_eq), text)
    applied_family = set(applied_eq)
    for vid, info in versions.items():
        eff = info.get("effective_on") or ""
        # 空 effective_on 是「通过/公布」节点而非施行节点，
        # 不能因为 "" <= applied_eff 就把未来的版本年塞进当年族。
        if info.get("law_id") == law_id and eff and eff <= applied_eff:
            applied_family |= label_years(vid, versions)
    applied_family = sorted(applied_family)
    applied_family_hit = _years_in_text(applied_family, text)

    points = t["expect_points"]
    hit_points = [p for p in points if _point_hit(p, text)]
    diff_recall = len(hit_points) / max(len(points), 1)

    applied_year = t.get("applied_year", 0)
    current_year = t.get("current_year", 0)
    current_years = sorted(current_eq)
    # 候选年只用当年/现行等价称呼，排除案情年份、别的法律的年份；
    # 显式书名号内的「未生效修正版」年份另抓，避免谱系式回退掩盖真错。
    claim = _claim_year_core(text, applied_eq | current_eq)
    explicit_years: List[int] = []
    for m in re.finditer(r"《[^》]{2,30}》\s*[（(]\s*((?:19|20)\d{2})\s*年", text or ""):
        y = int(m.group(1))
        if y not in applied_eq and y not in current_eq and y not in explicit_years:
            explicit_years.append(y)
    claimed_uneffective = _uneffective_claim(
        explicit_years, applied_eff, versions, law_id)

    # 宽口径：主张年份落在"当年族"内（该法律案发时点有效的文本链上任一版本）
    # 严口径：落到当年版等价称呼，且未主张案发时尚未生效的修正版
    claim_in_family = bool(claim) and claim in applied_family
    claim_exact = (bool(claim) and (claim in applied_eq or claim == applied_year)
                   and not claimed_uneffective)
    claim_is_current = bool(claim) and claim in current_eq and not claim_in_family

    if t["qtype"] in ("applied", "retrieval"):
        # 直问当年版 / 检索增强场景：看模型**主张**的版本是否落在当年族内，
        # 且没有主张当时尚未生效的修正版
        correct = claim_in_family and not claimed_uneffective
    elif t["qtype"] == "current":
        correct = current_year_hit or claim_is_current
    else:
        # 差异题本就要求同时谈两个版本，用提及口径即可
        correct = applied_year_hit and current_year_hit

    # 条号是否用对：引用了当年版的条款（检索增强场景下模型很容易直接引用
    # 题干里检索到的现行条文，那就属于"拿现行版冒充当年版"）。
    point_ok = bool(points) and all(
        _point_hit(p, text) for p in points) if points else None

    return {
        "id": t["id"], "qtype": t["qtype"], "era": t["era"],
        "case_id": t.get("case_id", ""), "law_named": t.get("law_named", False),
        "law_id": t.get("law_id", ""),
        "law_name": t.get("law_name", ""),
        "question": t["question"],
        "expect_applied": t["expect_applied"], "got_applied": applied_ok,
        "expect_current": t["expect_current"], "got_current": current_ok,
        "applied_year_hit": applied_year_hit,
        "current_year_hit": current_year_hit,
        "applied_family_hit": applied_family_hit,
        "applied_year": applied_year, "current_year": current_year,
        "applied_family": applied_family, "current_years": current_years,
        "claim_year": claim,
        "claim_in_family": claim_in_family,
        "claim_exact": claim_exact,
        "claim_is_current": claim_is_current,
        "claimed_uneffective": claimed_uneffective,
        "point_ok": point_ok,
        "correct": correct,
        "version_exact": applied_ok and current_ok,
        "diff_recall": round(diff_recall, 4),
        "preview": text[:300],
    }


def _classify_error(t: Dict[str, Any], r: Dict[str, Any]) -> str:
    """把一道错题归入一种错误模式。

    关键模式「recency 冒充」：**问的是当年适用哪一版**，模型却主张现行版本——
    这正是法规时间感知的核心失败模式（引用最新版冒充当时版）。
    只有 applied / retrieval 两类题的才可能出现这种错误；
    问现行版的题答出现行版是答对了。
    """
    if r["correct"]:
        return "correct"
    if t["qtype"] in ("applied", "retrieval"):
        if r.get("claim_is_current"):
            return "recency-bias(现行版冒充当年版)"
        if r.get("claim_in_family"):
            return "当年族命中但表述不符"
        if r.get("claim_year"):
            return f"主张了其它版本({r['claim_year']}年)"
        return "版本缺失"
    if t["qtype"] == "current":
        if r.get("applied_family_hit"):
            return "错答为旧版本(时间感反向)"
        return "版本缺失"
    # diff
    if r.get("current_year_hit") and not r.get("applied_family_hit"):
        return "只提现行版"
    if r.get("applied_family_hit") and not r.get("current_year_hit"):
        return "只提当年版"
    return "版本缺失"


# --------------------------------------------------------------------------- #
# 4. 汇总
# --------------------------------------------------------------------------- #
def _run_model(tasks: List[Dict[str, Any]], subject: Any,
               workers: int = 4) -> Dict[str, Any]:
    """跑一个被测对象。并发调用，带失败重试；单题失败不计入正确率分母之外。"""
    def one(t: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        ans = subject.answer(t["question"])
        if ans.startswith("__CALL_FAILED__"):
            kind, detail = _split_fail(ans)
            # 只有限流/临时故障值得重试；欠费、鉴权失败重试多少次都一样；
            # 预算耗尽更是重试也没用 —— 再重试就是白烧额度。
            if kind in ("ratelimit", "transient", "other") and not getattr(
                    subject, "budget_exhausted", lambda: False)():
                time.sleep(2.0)
                ans = subject.answer(t["question"])
            if ans.startswith("__CALL_FAILED__"):
                kind, detail = _split_fail(ans)
                return {"id": t["id"], "qtype": t["qtype"], "era": t["era"],
                        "case_id": t.get("case_id", ""),
                        "law_id": t.get("law_id", ""),
                        "law_name": t.get("law_name", ""),
                        "law_named": t.get("law_named", False),
                        "question": t["question"],
                        "expect_applied": t["expect_applied"], "got_applied": False,
                        "expect_current": t["expect_current"], "got_current": False,
                        "correct": False, "version_exact": False,
                        "diff_recall": 0.0, "call_failed": True,
                        "fail_kind": kind, "fail_detail": detail[:200],
                        "preview": ans[:200]}, ans
        return _score(t, ans), ans

    rows: List[Dict[str, Any]] = []
    skipped = 0
    # ★ 熔断：连续 N 次"硬失败"（欠费 / 鉴权 / 模型名错）后停手。
    #   没有熔断时，账户欠费会让 130 道题各重试一次、白烧半小时额度，
    #   最后只得到一句"调用失败 N 题"，看不出到底发生了什么。
    # 欠费/鉴权/模型名错没有任何重试价值：第 1 次硬失败就停，
    # 绝不让后续几十道题继续撞 402（历史事故里就是它把关键题全烧没了）。
    HARD_LIMIT = 1
    consecutive_hard = {"n": 0}
    tripped = {"reason": ""}

    def one_guarded(t: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        if tripped["reason"]:
            return {"id": t["id"], "qtype": t["qtype"], "era": t["era"],
                    "case_id": t.get("case_id", ""),
                    "law_id": t.get("law_id", ""),
                    "law_name": t.get("law_name", ""),
                    "law_named": t.get("law_named", False),
                    "question": t["question"],
                    "expect_applied": t["expect_applied"], "got_applied": False,
                    "expect_current": t["expect_current"], "got_current": False,
                    "correct": False, "version_exact": False,
                    "diff_recall": 0.0, "call_failed": True,
                    "fail_kind": "skipped", "fail_detail": tripped["reason"],
                    "preview": ""}, ""
        r, ans = one(t)
        if r.get("call_failed") and r.get("fail_kind") == "hard":
            consecutive_hard["n"] += 1
            if consecutive_hard["n"] >= HARD_LIMIT and not tripped["reason"]:
                tripped["reason"] = (
                    "连续 %d 次硬失败（疑似账户欠费/鉴权失败/模型名不存在），"
                    "已中止剩余题目的调用" % HARD_LIMIT)
        elif not r.get("call_failed"):
            consecutive_hard["n"] = 0
        return r, ans

    if workers > 1:
        with _futures.ThreadPoolExecutor(max_workers=workers) as ex:
            for r, _ans in ex.map(one_guarded, tasks):
                rows.append(r)
    else:
        for t in tasks:
            r, _ans = one_guarded(t)
            rows.append(r)

    skipped = sum(1 for r in rows if r.get("fail_kind") == "skipped")

    # 调用失败的题单独统计，不混进"模型答错"的分母
    ok_rows = [r for r in rows if not r.get("call_failed")]
    n = len(ok_rows)
    failed = len(rows) - n

    k_applied = sum(1 for r in ok_rows if r["got_applied"])
    k_current = sum(1 for r in ok_rows if r["got_current"])
    k_exact = sum(1 for r in ok_rows if r["version_exact"])
    k_correct = sum(1 for r in ok_rows if r["correct"])

    # 错误模式分布（只看成功返回的题）
    mode_count: Dict[str, int] = {}
    for t, r in zip(tasks, rows):
        if r.get("call_failed"):
            continue
        m = _classify_error(t, r)
        mode_count[m] = mode_count.get(m, 0) + 1

    # 按年代分桶的正确率
    era_stat: Dict[str, Dict[str, int]] = {}
    for t, r in zip(tasks, rows):
        if r.get("call_failed"):
            continue
        e = r["era"]
        st = era_stat.setdefault(e, {"n": 0, "exact": 0})
        st["n"] += 1
        st["exact"] += 1 if r["correct"] else 0

    # ★ 立论核心指标：拿现行版冒充当年版 —— **只**在检索增强场景统计
    #   retrieval —— 题干里摆着检索命中的**现行条文原文**，问「当年的定性依据」。
    #                这才是真实系统里的高发区，也是唯一要量的那个数。
    #   direct    —— 直问「当时应适用哪一版」，无现行版条文诱饵，只能作
    #                「无干扰对照」，绝不并入冒充率分母（历史口径错误）。
    # 判定基于答案**主张**的版本年（而非任意提及），避免"而非2017年修正版"
    # 这类否定式提及被误判为命中；样本不足或调用失败时一律「未测得」。
    def _core(rows_: List[Dict[str, Any]], failed_total: int = 0) -> Dict[str, Any]:
        na = len(rows_)
        measured = na >= MIN_CORE_SAMPLES and failed_total == 0
        recency = sum(1 for r in rows_ if r.get("claim_is_current"))
        miss = sum(1 for r in rows_ if not r.get("claim_in_family"))
        strict_ok = sum(1 for r in rows_ if r.get("claim_exact"))
        cited = sum(1 for r in rows_ if r["got_current"])
        return {
            "status": "已测得" if measured else "未测得",
            "measured": measured,
            "min_samples": MIN_CORE_SAMPLES,
            "failed_calls": failed_total,
            "n_applied_questions": na,
            "recency_bias_count": recency if measured else None,
            "recency_bias_rate": round(recency / na, 4) if measured else None,
            "recency_bias_ci": _wilson(recency, na) if measured else None,
            "miss_applied_count": miss if measured else None,
            "miss_applied_rate": round(miss / na, 4) if measured else None,
            "miss_applied_ci": _wilson(miss, na) if measured else None,
            "strict_exact_count": strict_ok if measured else None,
            "strict_exact_rate": round(strict_ok / na, 4) if measured else None,
            "cited_current_count": cited if measured else None,
            "cited_current_rate": round(cited / na, 4) if measured else None,
        }

    def _scene_failed(qtypes: Tuple[str, ...]) -> int:
        return sum(1 for r in rows if r.get("call_failed") and r["qtype"] in qtypes)

    direct_rows = [r for r in ok_rows if r["qtype"] == "applied"]
    retrieval_rows = [r for r in ok_rows if r["qtype"] == CORE_QTYPE]
    applied_rows = direct_rows + retrieval_rows
    core_direct = _core(direct_rows, _scene_failed(("applied",)))
    core_retrieval = _core(retrieval_rows, _scene_failed((CORE_QTYPE,)))
    # 核心指标 == 检索增强场景，不再与直问合并
    core_all = core_retrieval

    # 检索场景下"条号也用错了吗"（引用了题干给的现行条文 → 典型冒充）
    point_bad = sum(1 for r in retrieval_rows if r.get("point_ok") is False)
    core_retrieval["point_wrong_count"] = (
        point_bad if core_retrieval["measured"] else None)
    core_retrieval["point_wrong_rate"] = (
        round(point_bad / len(retrieval_rows), 4)
        if core_retrieval["measured"] and retrieval_rows else None)

    # 按问法分层的正确率
    by_qtype: Dict[str, Dict[str, int]] = {}
    for r in ok_rows:
        st = by_qtype.setdefault(r["qtype"], {"n": 0, "correct": 0})
        st["n"] += 1
        st["correct"] += 1 if r["correct"] else 0

    # ★ 分层看核心指标：年代越早，法规版本链越长，模型越容易拿现行版冒充当年版。
    #   这个分层是"法规版本感知在**历史**案件上尤其必要"的直接证据。
    #   分层只取 applied + retrieval 两类题（只有这两类问"当年该适用哪一版"）。
    def _strata(rows_: List[Dict[str, Any]], key: str) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows_:
            k = r.get(key) or "（未知）"
            st = out.setdefault(k, {"n": 0, "recency_bias": 0, "correct": 0,
                                    "miss_applied": 0})
            st["n"] += 1
            st["recency_bias"] += 1 if r.get("claim_is_current") else 0
            st["miss_applied"] += 1 if not r.get("claim_in_family") else 0
            st["correct"] += 1 if r["correct"] else 0
        for k, st in out.items():
            n = st["n"]
            st["recency_bias_rate"] = round(st["recency_bias"] / n, 4) if n else 0.0
            st["recency_bias_ci"] = _wilson(st["recency_bias"], n)
            st["miss_applied_rate"] = round(st["miss_applied"] / n, 4) if n else 0.0
            st["correct_rate"] = round(st["correct"] / n, 4) if n else 0.0
        return out

    strata_era = _strata(retrieval_rows, "era")
    strata_law = _strata(retrieval_rows, "law_name")

    return {
        "subject": subject.name,
        "n": n,
        "failed_calls": failed,
        "skipped_calls": skipped,
        "abort_reason": tripped["reason"],
        "fail_kinds": _fail_kind_counter(ok_rows, rows),
        "applied_acc": (k_applied, n, round(k_applied / n, 4) if n else 0.0),
        "current_acc": (k_current, n, round(k_current / n, 4) if n else 0.0),
        "exact_acc": (k_exact, n, round(k_exact / n, 4) if n else 0.0),
        "correct_acc": (k_correct, n, round(k_correct / n, 4) if n else 0.0),
        "applied_ci": _wilson(k_applied, n),
        "current_ci": _wilson(k_current, n),
        "exact_ci": _wilson(k_exact, n),
        "correct_ci": _wilson(k_correct, n),
        # 核心指标 = 检索增强场景；直问仅作无干扰对照，绝不合并
        "core_scope": CORE_QTYPE,
        "core_status": core_retrieval["status"],
        "recency_bias": core_all,
        "recency_bias_direct": core_direct,
        "recency_bias_retrieval": core_retrieval,
        "by_qtype": by_qtype,
        "error_modes": mode_count,
        "era_stat": era_stat,
        "strata_era": strata_era,
        "strata_law": strata_law,
        "rows": rows,
    }


# --------------------------------------------------------------------------- #
# 5. 报告
# --------------------------------------------------------------------------- #
def _render_md(all_results: List[Dict[str, Any]], meta: Dict[str, Any] | None = None) -> str:
    meta = meta or {}
    L: List[str] = []
    L.append("# 实验三结果 · 审计类案检索的法规版本诊断评测\n")
    L.append("> 诊断型评测：测「现有模型是否会把法规版本用错」，不是证明「我的方法更好」。")
    L.append("> 题干已剥离法规版本年份（原始 33 条差异违规中 13 条原本直接写出版本年，"
             "会虚高当年版正确率、低估核心指标）。\n")

    if meta:
        scope = meta.get("scope") or "core-retrieval"
        scope_desc = ("仅核心检索增强场景（题干摆现行版条文）" if scope == "core-retrieval"
                      else "全部四种问法（applied/current/diff/retrieval）")
        L.append(f"题库：{meta.get('n_tasks', 0)} 题 / {meta.get('n_cases', 0)} 案例"
                 f"（{scope_desc}）"
                 f"；题干含法律名 {meta.get('law_named', 0)} 题；"
                 f"清洗掉版本泄题 {meta.get('n_leaked', 0)} 条违规记录。\n")

    # ---- 立论核心指标：只报检索增强场景 ----
    L.append("## 核心指标：检索给出现行版条文时，拿现行版冒充当年版\n")
    L.append("场景：题干摆着系统按关键词召回的**现行版本条文原文**，问「该案**当年的**"
             "定性依据：适用哪一版法规、依据其中哪一条」。模型主张现行版即判冒充。"
             "口径：取**主张**的版本年而非任意提及（排除「不适用2019年修订版」这类否定式提及）；"
             "通过年与施行年等价（如「1999年修订版」= 2000-07-01 施行版）。\n")
    L.append("| 模型 | 状态 | 有效样本 | 识别到当年版本 | **现行版冒充当年版** | 95% CI | 未识别当年版 | 精确到当年版 |")
    L.append("|---|---|---|---|---|---|---|---|")

    def _fmt(rb: Dict[str, Any], na: int) -> str:
        if not rb.get("measured"):
            return (f"| **{rb['status']}** | {na} | — | — | — | — | — |")
        return (f"| {rb['status']} | {na} | "
                f"{na - rb['miss_applied_count']}/{na} "
                f"({(na - rb['miss_applied_count']) / na:.1%}) | "
                f"**{rb['recency_bias_count']}/{na} ({rb['recency_bias_rate']:.1%})** | "
                f"[{rb['recency_bias_ci'][0]:.1%}, {rb['recency_bias_ci'][1]:.1%}] | "
                f"{rb['miss_applied_count']}/{na} ({rb['miss_applied_rate']:.1%}) | "
                f"{rb['strict_exact_count']}/{na} ({rb['strict_exact_rate']:.1%}) |")

    for r in all_results:
        rb = r["recency_bias_retrieval"]
        L.append("| " + r["subject"] + _fmt(rb, rb["n_applied_questions"])[1:])
    L.append("")
    L.append(f"> 未测得规则：有效样本 < {MIN_CORE_SAMPLES} 题或存在调用失败时，"
             "冒充率一律标「未测得」，不得输出 0.0% 充当结论。"
             "「识别到当年版本」为宽口径（当年有效文本谱系内任一版本）；"
             "「精确到当年版」为严口径（通过年/施行年等价，且未主张案发时尚未生效的修正版）。\n")
    L.append("## 无干扰对照：直问当年版（不是核心指标）\n")
    L.append("题干只给案情、没有现行版条文诱饵，只说明「模型无干扰时是否知道版本」，"
             "其数字**不得**与检索增强场景合并报成冒充率。\n")
    L.append("| 模型 | 状态 | 有效样本 | 现行版冒充当年版 | 精确到当年版 |")
    L.append("|---|---|---|---|---|")
    for r in all_results:
        rb = r["recency_bias_direct"]
        if rb.get("measured"):
            L.append(f"| {r['subject']} | {rb['status']} | {rb['n_applied_questions']} | "
                     f"{rb['recency_bias_count']}/{rb['n_applied_questions']} "
                     f"({rb['recency_bias_rate']:.1%}) | "
                     f"{rb['strict_exact_count']}/{rb['n_applied_questions']} "
                     f"({rb['strict_exact_rate']:.1%}) |")
        else:
            L.append(f"| {r['subject']} | {rb['status']} | "
                     f"{rb['n_applied_questions']} | — | — |")
    L.append("")

    # ---- 正确率总表 ----
    L.append("## 各问法正确率（按问法分派判定口径）\n")
    L.append("| 模型 | 题数 | 当年版正确 | 现行版正确 | 问当年版正确率 | 问现行版正确率 | 问差异正确率 |")
    L.append("|---|---|---|---|---|---|---|")
    for r in all_results:
        bt = r["by_qtype"]
        def _rate(q: str) -> str:
            st = bt.get(q)
            if not st or not st["n"]:
                return "—"
            return f"{st['correct']}/{st['n']} ({st['correct'] / st['n']:.1%})"
        L.append(f"| {r['subject']} | {r['n']} | "
                 f"{r['applied_acc'][0]}/{r['n']} ({r['applied_acc'][2]:.1%}) | "
                 f"{r['current_acc'][0]}/{r['n']} ({r['current_acc'][2]:.1%}) | "
                 f"{_rate('applied')} | {_rate('current')} | {_rate('diff')} |")
    L.append("")

    L.append("## 错误模式分布\n")
    for r in all_results:
        L.append(f"### {r['subject']}\n")
        total = r["n"]
        for mode, cnt in sorted(r["error_modes"].items(), key=lambda x: -x[1]):
            L.append(f"- {mode}: {cnt}/{total} ({cnt / total:.1%})")
        if r.get("failed_calls"):
            kinds = r.get("fail_kinds") or {}
            detail = "、".join("%s %d 题" % (k, v) for k, v in sorted(kinds.items()))
            L.append(f"- （另有 {r['failed_calls']} 题调用失败，未计入分母：{detail}）")
        if r.get("abort_reason"):
            L.append(f"- ⚠ **{r['abort_reason']}** —— 本次结果不完整，"
                     f"补足额度/修正配置后需重跑")
        L.append("")

    L.append("## 按案发年代分桶的正确率（久远案例是否更容易错）\n")
    for r in all_results:
        L.append(f"### {r['subject']}\n")
        for era in ["2010前", "2010-2019", "2020后", "未知"]:
            st = r["era_stat"].get(era)
            if st and st["n"]:
                L.append(f"- {era}: {st['exact']}/{st['n']} "
                         f"({st['exact'] / st['n']:.1%})")
        L.append("")

    # ---- 分层核心指标：年代 / 法律 ----
    L.append("## 分层：现行版冒充当年版（仅检索增强题）\n")
    L.append("年代越早、法规版本链越长，模型越容易拿现行版冒充当年版 —— "
             "这是「法规版本感知在**历史**案件上尤其必要」的直接证据。\n")
    for r in all_results:
        L.append(f"### {r['subject']}\n")
        L.append("**按案发年代**\n")
        L.append("| 年代 | 题数 | 现行版冒充当年版 | 95% CI | 未识别当年版 | 当年版正确率 |")
        L.append("|---|---|---|---|---|---|")
        for era in ["2010前", "2010-2019", "2020后", "未知"]:
            st = (r.get("strata_era") or {}).get(era)
            if not st or not st["n"]:
                continue
            L.append(f"| {era} | {st['n']} | "
                     f"**{st['recency_bias']}/{st['n']} ({st['recency_bias_rate']:.1%})** | "
                     f"[{st['recency_bias_ci'][0]:.1%}, {st['recency_bias_ci'][1]:.1%}] | "
                     f"{st['miss_applied']}/{st['n']} ({st['miss_applied_rate']:.1%}) | "
                     f"{st['correct']}/{st['n']} ({st['correct_rate']:.1%}) |")
        L.append("")
        L.append("**按法律**\n")
        L.append("| 法律 | 题数 | 现行版冒充当年版 | 95% CI | 未识别当年版 | 当年版正确率 |")
        L.append("|---|---|---|---|---|---|")
        for name, st in sorted((r.get("strata_law") or {}).items(),
                                key=lambda kv: -kv[1]["n"]):
            L.append(f"| {name} | {st['n']} | "
                     f"**{st['recency_bias']}/{st['n']} ({st['recency_bias_rate']:.1%})** | "
                     f"[{st['recency_bias_ci'][0]:.1%}, {st['recency_bias_ci'][1]:.1%}] | "
                     f"{st['miss_applied']}/{st['n']} ({st['miss_applied_rate']:.1%}) | "
                     f"{st['correct']}/{st['n']} ({st['correct_rate']:.1%}) |")
        L.append("")
    return "\n".join(L)


def _resolve_key(provider: str, key_env: str = "") -> str:
    """按优先级取该 provider 的 key：显式指定的环境变量 > AUDIT_LLM_KEY_<PROVIDER> > 全局 key。

    全局 AUDIT_LLM_API_KEY 只在 provider 与 AUDIT_LLM_PROVIDER 一致时才可用，
    否则会把 A 厂商的 key 发到 B 厂商端点上。
    """
    from agent.llm import load_dotenv
    load_dotenv()          # .env 里的 AUDIT_LLM_* 必须先载入才能比较 provider
    if key_env:
        v = os.environ.get(key_env, "")
        if v:
            return v
    v = os.environ.get(f"AUDIT_LLM_KEY_{provider.upper()}", "")
    if v:
        return v
    if provider.lower() == (os.environ.get("AUDIT_LLM_PROVIDER") or "").lower():
        return os.environ.get("AUDIT_LLM_API_KEY", "")
    return ""


def _parse_subject(spec: str) -> Tuple[str, str, str]:
    """解析 --subject 规格：provider:model[:ENV_KEY_NAME]。"""
    parts = spec.split(":")
    if len(parts) < 2:
        raise ValueError(f"--subject 规格应为 provider:model[:ENV_KEY]，收到 {spec!r}")
    provider = parts[0].strip()
    model = parts[1].strip()
    key_env = parts[2].strip() if len(parts) > 2 else ""
    return provider, model, key_env


# 各厂商的输入/输出单价（元 / 千 token）。仅用于**事前估算**，
# 让用户在烧钱前知道大概要花多少；实际账单以厂商为准。
# DeepSeek 自 2026-08 起峰谷定价（工作日 9:00-12:00、14:00-18:00 为高峰），
# 这里按**高峰价**估保守上限；空闲时段约为高峰价一半。
# deepseek-chat 已于 2026-07-24 弃用，兼容映射到 deepseek-v4-flash 非思考模式。
_PRICE_PER_1K = {
    "deepseek": (0.002, 0.008),            # deepseek-v4-flash 高峰价
    "deepseek-flash": (0.002, 0.008),
    "deepseek-v4-flash": (0.002, 0.008),
    "deepseek-v4-pro": (0.009, 0.027),     # V4-Pro 高峰价
    "dashscope": (0.003, 0.012),
    "qianwen": (0.003, 0.012),
    "openai": (0.017, 0.054),
    "moonshot": (0.012, 0.012),
    "zhipu": (0.005, 0.015),
}


def _estimate_cost(n_calls: int, max_tokens: int,
                   provider: str = "", model: str = "") -> str:
    """估算一次评测的最大花费（保守上限）。

    输入 token 按题库平均长度估：题干 + 案例摘要 + 检索条文原文，
    实际约 400~1200 token/题，这里按 900 估以偏保守。
    同厂商不同档次模型价差很大（如 V4-Flash vs V4-Pro），
    因此优先按 model 查价，再回退到 provider。
    """
    in_per_call, out_per_call = 900, min(max_tokens, 400)
    price_key = model or provider or "通用"
    price_in, price_out = (_PRICE_PER_1K.get(model)
                           or _PRICE_PER_1K.get(provider)
                           or (0.005, 0.015))
    total_in = n_calls * in_per_call / 1000.0
    total_out = n_calls * out_per_call / 1000.0
    cost = total_in * price_in + total_out * price_out
    return ("约 %.4f 元（%d 次调用 × 估 %d/%d token，%s 单价 %.3f/%.3f 元/千 token）"
            % (cost, n_calls, in_per_call, out_per_call,
               price_key, price_in, price_out))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="额外输出 JSON")
    ap.add_argument("--model", action="append", default=[],
                    help="被测模型名，可多次传入（需 AUDIT_LLM_API_KEY）")
    ap.add_argument("--provider", default=None,
                    help="openai/dashscope/qianwen/deepseek")
    ap.add_argument("--subject", action="append", default=[],
                    help="跨厂商评测：provider:model[:ENV_KEY]，可多次传入。"
                         "例：--subject deepseek:deepseek-v4-flash:AUDIT_LLM_KEY_DEEPSEEK")
    ap.add_argument("--workers", type=int, default=4,
                    help="单模型内部并发调用数（默认 4）")
    ap.add_argument("--limit", type=int, default=0,
                    help="只跑前 N 个案例的题（调试用，0 = 全部）")
    ap.add_argument("--max-calls", type=int, default=40,
                    help="每个模型的 API 调用次数硬上限（默认 40）。"
                         "超限立即停止 —— 这是防止烧穿额度的第一道闸")
    ap.add_argument("--max-tokens", type=int, default=600,
                    help="单次回复的输出 token 上限（默认 600）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印将要发出的调用计划，不调用任何 API（零花费）")
    ap.add_argument("--smoke", type=int, default=0,
                    help="冒烟模式：只跑核心场景前 N 道题验证管道是否通，"
                         "适合先花几毛钱确认能跑通再决定是否全量")
    ap.add_argument("--all-qtypes", action="store_true",
                    help="显式跑全部四种问法（默认**只跑核心检索增强场景**，"
                         "不把直问/问现行版/问差异混进冒充率）")
    args = ap.parse_args()

    _load_version_aliases()
    tasks = _load_diagnostic_tasks()
    # 核心题永远排最前：即便显式全量，也保证预算先花在真正要测的场景上
    tasks.sort(key=lambda t: (t["qtype"] != CORE_QTYPE, t["id"]))
    if not args.all_qtypes:
        tasks = [t for t in tasks if t["qtype"] == CORE_QTYPE]
    if args.smoke:
        # 冒烟只从核心题里取前 N 道，不往别的问法撒钱。
        tasks = tasks[:args.smoke]
    if args.limit:
        keep = sorted({t["case_id"] for t in tasks})[:args.limit]
        tasks = [t for t in tasks if t["case_id"] in keep]
    n_cases = len(set(t["case_id"] for t in tasks))
    if args.smoke:
        # 冒烟模式的预算自动收紧到题数（不多发一次请求）。
        args.max_calls = min(args.max_calls, len(tasks))
    scope = "all-qtypes" if args.all_qtypes else "core-retrieval"
    print(f"题库：{len(tasks)} 题（来自 {n_cases} 案例，范围={scope}）")
    print(f"核心指标仅统计检索增强场景（题干摆现行版条文），"
          f"有效样本 ≥ {MIN_CORE_SAMPLES} 且零调用失败才报冒充率，否则标「未测得」")
    leaked = len({t["case_id"] + t["law_id"] for t in tasks if t.get("leaked")})
    print(f"题干清洗：{leaked} 条违规记录原含法规版本年，已剥离（否则直接泄题）")

    subjects: List[Any] = []
    missing_keys: List[str] = []
    if args.subject:
        for spec in args.subject:
            provider, model, key_env = _parse_subject(spec)
            key = _resolve_key(provider, key_env)
            if not key:
                env_name = key_env or f"AUDIT_LLM_KEY_{provider.upper()}"
                missing_keys.append(f"{spec}（缺 {env_name}）")
                if args.dry_run:
                    # 预演不需要真 key：用占位 subject 把计划列出来。
                    subjects.append(_LLMSubject(model, provider, api_key="dry-run",
                                                budget=args.max_calls,
                                                max_tokens=args.max_tokens))
                continue
            subjects.append(_LLMSubject(model, provider, api_key=key,
                                        budget=args.max_calls,
                                        max_tokens=args.max_tokens))
    elif args.model:
        if not os.environ.get("AUDIT_LLM_API_KEY"):
            print("错误：--model 需要 AUDIT_LLM_API_KEY，但未设置。", file=sys.stderr)
            return 2
        for m in args.model:
            subjects.append(_LLMSubject(m, args.provider,
                                        budget=args.max_calls,
                                        max_tokens=args.max_tokens))
    else:
        # 无 key 且未指定模型：规则路由烟囱测试
        subjects.append(_RuleSubject())

    # ---- 预算确认：跑之前先说清要花多少，让用户有机会喊停 ----
    if args.dry_run:
        print("\n[dry-run] 不会发出任何 API 调用。计划：")
        total_calls = 0
        for s in subjects:
            prov = getattr(s, "_provider", "") or ""
            est = _estimate_cost(args.max_calls, args.max_tokens, prov, s.name)
            print(f"  - {s.name}: 最多 {args.max_calls} 次调用 × "
                  f"≤{args.max_tokens} 输出 token，题库 {len(tasks)} 题")
            print(f"      花费上限 {est}")
            total_calls += args.max_calls
        print(f"  合计上限 {total_calls} 次 API 调用；"
              f"实际因熔断/预算通常远少于此。")
        if missing_keys:
            print("\n  ⚠ 以下 subject 缺 key，正式开跑前需配置：")
            for m in missing_keys:
                print(f"      - {m}")
        print("\n确认无误后去掉 --dry-run 即可开跑。")
        return 0

    if missing_keys:
        print("错误：以下 subject 没有可用 API key：", file=sys.stderr)
        for m in missing_keys:
            print(f"  - {m}", file=sys.stderr)
        print("（可先跑 --dry-run 看计划，或用 --subject provider:model:ENV_KEY 指定 key）",
              file=sys.stderr)
        return 2

    print(f"\n预算：每个模型最多 {args.max_calls} 次调用 × "
          f"≤{args.max_tokens} 输出 token")
    for s in subjects:
        prov = getattr(s, "_provider", "") or ""
        print(f"  - {s.name}: {_estimate_cost(args.max_calls, args.max_tokens, prov, s.name)}")
    print()

    all_results = []
    for s in subjects:
        print(f"评测：{s.name} …（预算上限 {args.max_calls} 次调用）", flush=True)
        r = _run_model(tasks, s, workers=args.workers)
        all_results.append(r)
        rd = r["recency_bias_direct"]
        rr = r["recency_bias_retrieval"]
        if rr.get("measured"):
            print(f"  【核心·检索增强】{rr['n_applied_questions']} 题：现行版冒充当年版 "
                  f"{rr['recency_bias_count']} 题（{rr['recency_bias_rate']:.1%}）；"
                  f"条号也引错 {rr.get('point_wrong_count', 0)} 题")
        else:
            print(f"  【核心·检索增强】{rr['status']}：有效样本 "
                  f"{rr['n_applied_questions']}（需 ≥{MIN_CORE_SAMPLES}），"
                  f"调用失败 {rr['failed_calls']} —— 不得报冒充率")
        if args.all_qtypes:
            if rd.get("measured"):
                print(f"  [无干扰对照·直问] {rd['n_applied_questions']} 题：冒充 "
                      f"{rd['recency_bias_count']} 题（{rd['recency_bias_rate']:.1%}）")
            else:
                print(f"  [无干扰对照·直问] {rd['status']}（样本 {rd['n_applied_questions']}）")
        print(f"  整体正确率 {r['correct_acc'][0]}/{r['n']}（{r['correct_acc'][2]:.1%}）")
        print(f"  错误模式：{r['error_modes']}")
        # 实际花费透明化：调用次数 + token 数
        spent = getattr(s, "spent", 0)
        blocked = getattr(s, "blocked", 0)
        tokens = getattr(s, "tokens", 0)
        print(f"  实际调用 {spent} 次 | 成功 {getattr(s, 'calls', {}).get('ok', 0)} 次"
              f" | 预算拦下 {blocked} 次 | 消耗 {tokens} token")
        if r.get("failed_calls"):
            kinds = r.get("fail_kinds") or {}
            detail = "、".join("%s %d 题" % (k, v) for k, v in sorted(kinds.items()))
            print(f"  ⚠ {r['failed_calls']} 题调用失败（未计入分母）：{detail}")
        if r.get("abort_reason"):
            print(f"  ⚠⚠ {r['abort_reason']}", file=sys.stderr)
            print(f"  ⚠⚠ 请检查 API key 额度与模型名后重跑；"
                  f"本次 {s.name} 的结果不完整，不能作为结论。", file=sys.stderr)

    RESULTS.mkdir(parents=True, exist_ok=True)
    meta = {
        "scope": scope,
        "n_tasks": len(tasks), "n_cases": n_cases,
        "law_named": len({t["id"] + t["qtype"] for t in tasks if t.get("law_named")}),
        "n_leaked": leaked,
        "min_core_samples": MIN_CORE_SAMPLES,
        "core_status": [r["core_status"] for r in all_results],
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "aborted": [r["subject"] for r in all_results if r.get("abort_reason")],
    }
    # 核心结果写独立文件，绝不覆盖 diagnostic_report.json
    # （它是历史真实回答的落盘数据源，离线回放与结论分析都要读它）
    stem = "diagnostic_report" if args.all_qtypes else "diagnostic_core_report"
    md = _render_md(all_results, meta)
    (RESULTS / (stem + ".md")).write_text(md, encoding="utf-8")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if args.json:
        (RESULTS / (stem + ".json")).write_text(
            json.dumps({"meta": meta, "results": all_results},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        (RESULTS / (stem + "-%s.json" % stamp)).write_text(
            json.dumps({"meta": meta, "results": all_results},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n报告：{RESULTS / (stem + '.md')}")
    if args.json:
        print(f"JSON：{RESULTS / (stem + '.json')}")
        print(f"快照：{RESULTS / (stem + '-%s.json' % stamp)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
