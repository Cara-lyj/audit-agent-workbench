"""法规版本四层诊断 + 检索注入对照：统一评测接口（离线优先，零默认网络请求）。

设计原则
--------
1. **默认离线**：`python experiments/version_eval_api.py` 只回放磁盘上已落盘的
   真实回答，不读 `.env`、不加载任何 key、不发任何 HTTP 请求。
2. **两个方向各有一个明确入口**：
   - 方向 1（诊断量尺）：`diagnose_layers()` —— 版本族 → 具体版本 → 条款 → 定性/出处
   - 方向 2（检索注入）：`build_retrieval_context()` —— none / current / applied 三种上下文
3. **模型可插拔**：`EvalBackend` 协议；`OfflineBackend` 回放、`DryRunBackend` 零花费预演、
   `LiveBackend` 需显式 `--enable-live` 且强制四道闸（max-calls / max-tokens / smoke / 熔断）。
4. **口径已修**：通过年与施行年等价（如「1999年修订版」= L02@2000-07-01）；
   识别「主张了案发时尚未生效的修正版」（如 2013 年度行为答「2013年修正」）。

用法
----
    python experiments/version_eval_api.py                 # 离线四层诊断，出报表
    python experiments/version_eval_api.py --dry-run       # 检索注入计划，零请求
    python experiments/version_eval_api.py --self-test     # 内置口径自检

输出：experiments/results/version_layer_report.md / .json
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Protocol, Sequence, Set

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.archive.analyze_recency_bias import (  # noqa: E402
    claim_year, label_years, wilson, year_of,
)

RESULTS = ROOT / "experiments" / "archive" / "results"
DB = ROOT / "db" / "audit_internal.db"
SAVED_ANSWERS = RESULTS / "diagnostic_report.json"
MIN_CORE_SAMPLES = 10          # 核心冒充率最低可报告样本量

_YEAR = re.compile(r"(?:19|20)\d{2}")
_ARTICLE = re.compile(r"第[一二三四五六七八九十百零〇\d]+条")
_TIME_LIMITED = re.compile(r"(?:修订前|修正前|施行前|之前|以前|前的)")
_NEGATED = re.compile(r"(?:不适用|不溯及|不能溯及|尚未|未被|不是|而非|并非|不适用于|不追述)")
_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _norm_article(text: str) -> str:
    """条号归一：'第六十三条' 与 '第63条' 视为同一条。"""
    body = text[1:-1]
    if body.isdigit():
        return f"第{int(body)}条"
    total = cur = 0
    for ch in body:
        if ch in _CN_DIGIT:
            cur = _CN_DIGIT[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
    return f"第{total + cur}条"


# --------------------------------------------------------------------------- #
# 1. 数据装载（纯本地 SQLite）
# --------------------------------------------------------------------------- #

@dataclass
class CaseData:
    versions: Dict[str, Dict[str, Any]]
    violations: Dict[str, Dict[str, Any]]
    articles: Dict[str, Dict[str, List[str]]]  # violation_id -> {"applied": [...], "current": [...]}
    sources: Dict[str, str]                   # case_id -> 决定书文号

    @classmethod
    def load(cls, db: Path = DB) -> "CaseData":
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            versions = {v["id"]: dict(v)
                        for v in conn.execute("SELECT * FROM law_version")}
            violations = {v["id"]: dict(v)
                          for v in conn.execute("SELECT * FROM case_violation")}
            articles: Dict[str, Dict[str, List[str]]] = {}
            for a in conn.execute(
                    "SELECT violation_id, role, article_no FROM case_violation_article"):
                articles.setdefault(a["violation_id"], {}).setdefault(a["role"], []).append(
                    a["article_no"])
            doc_no = {d["id"]: str(d["doc_no"] or "")
                      for d in conn.execute("SELECT id, doc_no FROM source_doc")}
            sources = {}
            for s in conn.execute("SELECT case_id, source_id FROM case_sanction"):
                no = doc_no.get(s["source_id"] or "", "")
                if no:
                    sources[s["case_id"]] = no
        finally:
            conn.close()
        return cls(versions, violations, articles, sources)


# --------------------------------------------------------------------------- #
# 2. 方向 1：四层诊断量尺
# --------------------------------------------------------------------------- #

@dataclass
class LayerResult:
    claim_years: List[int] = field(default_factory=list)
    claimed_uneffective: bool = False
    family_hit: bool = False          # L1 版本族（同部法律的有效文本谱系）
    exact_hit: bool = False           # L2 具体版本（通过年/施行年等价）
    article_hit: bool = False         # L3 条款命中当年 applied 条号
    article_current_leak: bool = False  # 只引用现行条号，未引用当年条号
    finding_hit: bool = False         # L4 定性/出处
    first_error_layer: int = 0        # 0=全对；1..4=首个出错层

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def equivalent_years(vid: str, versions: Dict[str, Dict[str, Any]]) -> Set[int]:
    """一个版本 ID 的所有等价称呼年份 = ID 年 ∪ label 年 ∪ 同 law 同 effective_on 的节点年。

    例：L02@2000-07-01（label「1999年修订版施行」）→ {2000, 1999}
    模型答「1999年修订版」并写明 2000-07-01 施行，属 exact hit，不是口径误差。
    """
    out = label_years(vid, versions)
    info = versions.get(vid) or {}
    eff = info.get("effective_on") or ""
    law = info.get("law_id") or (vid or "").split("@")[0]
    if eff:
        for other_id, other in versions.items():
            if other.get("law_id") == law and (other.get("effective_on") or "") == eff:
                out |= label_years(other_id, versions)
    return out


def _claimed_years(text: str, allowed: Set[int]) -> List[int]:
    """回答中主张的年份集合（优先书名号内版本年，排除否定式与「之前」修饰）。"""
    text = text or ""
    out: List[int] = []
    for m in re.finditer(r"《[^》]{2,30}》\s*[（(]\s*((?:19|20)\d{2})\s*年", text):
        y = int(m.group(1))
        if y in allowed and y not in out:
            out.append(y)
    for m in re.finditer(r"((?:19|20)\d{2})\s*年[^。；;\n]{0,16}?"
                         r"(?:修订|修正|修改|通过|施行|版)", text):
        y = int(m.group(1))
        if y not in allowed or y in out:
            continue
        head = text[max(0, m.start() - 30):m.start()]
        tail = text[m.end():m.end() + 14]
        if _TIME_LIMITED.search(tail) or _NEGATED.search(head):
            continue
        out.append(y)
    return out


def _uneffective_claim(years: Sequence[int], applied_eff: str,
                       versions: Dict[str, Dict[str, Any]], law_id: str) -> bool:
    """主张的年份是否对应一个在案发当年尚未施行的版本节点。

    例：2013 年度行为答「2013年修正」——L09@2013-06-29 的 effective_on 是 2014-08-31，
    因此在 2013 年该版尚未生效；这属于真实的「具体版本不准」，不能被谱系式回退掩盖。
    """
    if not applied_eff:
        return False
    for y in years:
        for vid, info in versions.items():
            if info.get("law_id") != law_id:
                continue
            eff = info.get("effective_on") or ""
            if not eff:
                continue
            if y in label_years(vid, versions) and eff > applied_eff:
                return True
    return False


def diagnose_layers(answer: str, violation: Dict[str, Any], data: CaseData,
                    viol_id: str = "") -> LayerResult:
    """把一条回答拆成四层判定，返回每层命中与首个出错层。"""
    res = LayerResult()
    av = violation.get("applied_version_id") or ""
    cv = violation.get("current_version_id") or ""
    if not av:
        return res
    law_id = violation.get("law_id") or av.split("@")[0]
    av_info = data.versions.get(av) or {}
    applied_eff = av_info.get("effective_on") or ""

    applied_eq = equivalent_years(av, data.versions)
    current_eq = equivalent_years(cv, data.versions)
    # 主主张年沿用已锁定的成熟口径；只用当年/现行等价年作候选，避免把
    # 「现行版自 XXXX 年施行」这类解释性提及误当成主张
    primary = claim_year(answer, applied_eq | current_eq)
    res.claim_years = [primary] if primary is not None else []

    # 检测「主张了案发时尚未生效的修正版」：只看书名号内显式写出的版本年，
    # 例：D07「适用《证券法》（2013年修正）」——2013 修正 effective_on=2014-08-31，
    # 2013 年度行为不适用，而 claim_year 会因 2013 不在候选集回退抽到 2005，掩盖真错
    explicit_years: List[int] = []
    for m in re.finditer(r"《[^》]{2,30}》\s*[（(]\s*((?:19|20)\d{2})\s*年", answer or ""):
        y = int(m.group(1))
        if y not in applied_eq and y not in current_eq and y not in explicit_years:
            explicit_years.append(y)
    res.claimed_uneffective = _uneffective_claim(
        explicit_years, applied_eff, data.versions, law_id)

    # L1 版本族：主张年落在当年版等价称呼，或落在同 law 已生效的早期谱系节点
    family_years = set(applied_eq)
    for vid, info in data.versions.items():
        eff = info.get("effective_on") or ""
        # 空 effective_on 是「通过/公布」节点，不是施行节点，不得混入当年族
        if info.get("law_id") == law_id and eff and eff <= applied_eff:
            family_years |= label_years(vid, data.versions)
    res.family_hit = bool(primary is not None and primary in family_years)

    # L2 具体版本：通过年/施行年等价；若主张了当时未生效的修正版则判不精确
    applied_year = year_of(av)
    res.exact_hit = bool(
        primary is not None
        and (primary in applied_eq or (applied_year and primary == applied_year))
        and not res.claimed_uneffective
    )

    # L3 条款：从回答中抽条号，与 case_violation_article 的 applied / current 集合比对
    art_map = data.articles.get(viol_id) or {}
    applied_arts = {_norm_article(a) for a in (art_map.get("applied") or [])}
    current_arts = {_norm_article(a) for a in (art_map.get("current") or [])}
    mentioned = {_norm_article(a) for a in _ARTICLE.findall(answer or "")}
    if applied_arts:
        res.article_hit = bool(mentioned & applied_arts)
        res.article_current_leak = bool(
            current_arts and (mentioned & current_arts) and not res.article_hit)
    else:
        res.article_hit = bool(mentioned)

    # L4 定性/出处：命中 legal_finding 关键词或决定书文号
    finding = str(violation.get("legal_finding") or "")
    source = data.sources.get(violation.get("case_id") or "") or ""
    text = answer or ""
    tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", finding)) - {"构成", "违反", "所述", "行为"}
    hit_finding = any(tok in text for tok in tokens) if tokens else bool(finding) is False
    hit_source = bool(source and source in text)
    res.finding_hit = bool(hit_finding or hit_source)

    layers = [res.family_hit, res.exact_hit, res.article_hit, res.finding_hit]
    res.first_error_layer = layers.index(False) + 1 if False in layers else 0
    return res


# --------------------------------------------------------------------------- #
# 3. 方向 2：检索注入上下文构造（离线读库，零 API）
# --------------------------------------------------------------------------- #

def _article_text(data: CaseData, article_id: str) -> str:
    if not article_id:
        return ""
    vid, _, art = article_id.partition("#")
    db = ROOT / "db" / "audit_internal.db"
    conn = sqlite3.connect(str(db))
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

    - `none`：无检索材料（等同当前 applied 直问）
    - `current`：按关键词召回的现行版条文原文（现状系统；高发错误区）
    - `applied`：按案发时间绑定当年版条文原文（版本约束下沉到检索层）
    """
    if mode not in ("none", "current", "applied"):
        raise ValueError(f"未知检索模式: {mode}")
    if mode == "none":
        return ""
    vid = violation["applied_version_id"] if mode == "applied" else violation["current_version_id"]
    role = "applied" if mode == "applied" else "current"
    label = (data.versions.get(vid) or {}).get("version_label") or vid
    art_map = data.articles.get(viol_id) or {}
    ids = [f"{vid}#{a}" for a in (art_map.get(role) or [])]
    chunks = []
    for aid in ids[:3]:
        body = _article_text(data, aid)
        if body:
            chunks.append(f"《{violation.get('law_id','')}》{aid.split('#')[1]}：{body}")
    if not chunks:
        conn = sqlite3.connect(str(DB))
        try:
            rows = conn.execute(
                "SELECT article_no, article_text FROM law_article WHERE id LIKE ? LIMIT 3",
                (f"{vid}#%",)).fetchall()
        finally:
            conn.close()
        chunks = [f"《{violation.get('law_id','')}》{r[0]}：{r[1]}" for r in rows]
    header = ("检索命中条文（系统按关键词召回的现行版本原文）：" if mode == "current"
              else f"检索命中条文（按案发时间绑定的当年版本原文，{label}）：")
    return (header + "\n" + "\n".join(chunks))[:max_chars]


# --------------------------------------------------------------------------- #
# 4. 可插拔评测后端（默认离线，绝不自动联网）
# --------------------------------------------------------------------------- #

class EvalBackend(Protocol):
    name: str
    def answer(self, prompt: str) -> str: ...


class OfflineBackend:
    """回放已落盘的真实回答，零网络请求。"""

    def __init__(self, path: Path = SAVED_ANSWERS):
        self.name = "offline-replay"
        d = json.loads(path.read_text(encoding="utf-8"))
        self.rows = [r for r in d["results"][0]["rows"] if not r.get("call_failed")]

    def answers_by_id(self) -> Dict[str, str]:
        return {r["id"]: str(r.get("preview") or "") for r in self.rows}

    def answer(self, prompt: str) -> str:
        raise RuntimeError("OfflineBackend 不支持在线提问；请用 answers_by_id() 回放")


class DryRunBackend:
    """零花费预演：只记录计划，不调用任何模型。"""

    def __init__(self, max_calls: int = 40):
        self.name = "dry-run"
        self.max_calls = max_calls
        self.plan: List[Dict[str, Any]] = []

    def answer(self, prompt: str) -> str:
        self.plan.append({"prompt_chars": len(prompt), "prompt_head": prompt[:80]})
        return ""


class LiveBackend:
    """可选真实模型后端：必须显式启用，内置四道闸与熔断。默认不会被构造。"""

    def __init__(self, provider: str, model: str, max_calls: int = 40,
                 max_tokens: int = 600, fail_fast: int = 1):
        from agent.llm import complete, load_dotenv, provider_config  # 延迟导入
        load_dotenv()
        self.name = f"live:{provider}:{model}"
        self._complete = complete
        self.max_calls, self.max_tokens, self.fail_fast = max_calls, max_tokens, fail_fast
        self.calls, self.tokens, self.consecutive_fail = 0, 0, 0
        self.base_url, self.model = provider_config(provider)
        if model:
            self.model = model

    def answer(self, prompt: str) -> str:
        if self.calls >= self.max_calls:
            raise RuntimeError(f"调用次数上限 {self.max_calls} 已触发，拒绝继续发请求")
        if self.consecutive_fail >= self.fail_fast:
            raise RuntimeError(f"连续 {self.fail_fast} 次硬失败，熔断")
        self.calls += 1
        try:
            out = self._complete(prompt, model=self.model, max_tokens=self.max_tokens)
            self.consecutive_fail = 0
            return str(out)
        except Exception:
            self.consecutive_fail += 1
            raise


# --------------------------------------------------------------------------- #
# 5. 题库定位与报表
# --------------------------------------------------------------------------- #

def locate_violation(question: str, case_id: str, expect_applied: str,
                     data: CaseData) -> Dict[str, Any] | None:
    """按题干行为定位具体违规记录，并核验 GT 一致性 + 同法律 + 有版本差异。"""
    cands = [v for v in data.violations.values() if v.get("case_id") == case_id]
    if not cands:
        return None
    by_conduct = [v for v in cands if (v.get("conduct") or "") and v["conduct"] in question]
    if by_conduct:
        cands = by_conduct
    if len(cands) > 1 and expect_applied:
        same = [v for v in cands if v.get("applied_version_id") == expect_applied]
        if same:
            cands = same
    v = cands[0]
    if expect_applied and v.get("applied_version_id") != expect_applied:
        return None
    av, cv = v.get("applied_version_id") or "", v.get("current_version_id") or ""
    if not av or not cv or av == cv or av.split("@")[0] != cv.split("@")[0]:
        return None
    return v


def collect_offline_samples(data: CaseData, backend: OfflineBackend) -> List[Dict[str, Any]]:
    out = []
    for r in backend.rows:
        if r.get("qtype") not in ("applied", "retrieval"):
            continue
        v = locate_violation(r.get("question") or "", r.get("case_id") or "",
                             r.get("expect_applied") or "", data)
        if v:
            # 注意：落盘 JSON 的 rows 里存在重复 id（多轮题库共用编号），
            # 必须逐行取 preview，不能按 id 建字典覆盖。
            out.append({"row": r, "violation": v, "answer": str(r.get("preview") or "")})
    return out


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
# 5b. 核心指标：检索给出现行版条文时，会不会拿现行版冒充当年版
# --------------------------------------------------------------------------- #

def collect_core_tasks(data: CaseData) -> List[Dict[str, Any]]:
    """从诊断题库中只取核心检索增强题（题干摆现行版条文），离线读库。"""
    from experiments.archive.diagnostic_eval import _load_diagnostic_tasks, _load_version_aliases
    _load_version_aliases()
    out = []
    for t in _load_diagnostic_tasks():
        if t["qtype"] != "retrieval":
            continue
        v = locate_violation(t["context"], t["case_id"], t["expect_applied"], data)
        if v:
            out.append({"task": t, "violation": v, "viol_id": v["id"]})
    return out


def build_core_prompt(task: Dict[str, Any], violation: Dict[str, Any],
                      data: CaseData, mode: str, viol_id: str) -> str:
    """构造核心对比 prompt：current=摆现行版条文（诱饵），applied=摆当年版条文。"""
    ctx = build_retrieval_context(violation, mode, data, viol_id)
    return (f"案情：{task['context']}\n{ctx}\n"
            "请给出该案**当年的**定性依据：适用哪一版法规、依据其中哪一条。")


def core_metrics(by_mode: Dict[str, List[Dict[str, Any]]], failed_calls: int = 0,
                 backend: str = "offline-replay") -> Dict[str, Any]:
    """按检索模式统计核心冒充率；样本不足或有失败一律「未测得」。

    by_mode[mode] 每项 = {"answer": str, "violation": dict, "viol_id": str}
    """
    data = _core_data_cache()
    stats: Dict[str, Dict[str, Any]] = {}
    for mode, items in by_mode.items():
        n = len(items)
        recency = family = exact = 0
        for it in items:
            r = diagnose_layers(it["answer"], it["violation"], data, it["viol_id"])
            current_eq = equivalent_years(it["violation"]["current_version_id"],
                                          data.versions)
            cy = r.claim_years[0] if r.claim_years else None
            fam = r.family_hit and not r.claimed_uneffective
            family += int(fam)
            exact += int(r.exact_hit)
            recency += int(bool(cy and cy in current_eq and not fam))
        stats[mode] = {
            "n": n, "recency": recency, "family": family, "exact": exact,
            "recency_rate": round(recency / n, 4) if n else None,
            "recency_ci": wilson(recency, n) if n else None,
        }
    cur = stats.get("current", {"n": 0, "recency": 0, "family": 0, "exact": 0})
    measured = cur["n"] >= MIN_CORE_SAMPLES and failed_calls == 0
    return {
        "backend": backend,
        "status": "已测得" if measured else "未测得",
        "measured": measured,
        "min_samples": MIN_CORE_SAMPLES,
        "failed_calls": failed_calls,
        "core_n": cur["n"],
        "recency_bias_count": cur["recency"] if measured else None,
        "recency_bias_rate": cur["recency_rate"] if measured else None,
        "recency_bias_ci": cur["recency_ci"] if measured else None,
        "by_mode": stats,
    }


_CORE_DATA: CaseData | None = None


def _core_data_cache() -> CaseData:
    global _CORE_DATA
    if _CORE_DATA is None:
        _CORE_DATA = CaseData.load()
    return _CORE_DATA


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
    lines += ["| 检索模式 | 题数 | 现行版冒充 | 当年族命中 | 精确到当年版 |",
              "|---|---|---|---|---|"]
    for mode, st in rep["by_mode"].items():
        lines.append(f"| {mode} | {st['n']} | {st['recency']} | "
                     f"{st['family']} | {st['exact']} |")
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
# 6. CLI
# --------------------------------------------------------------------------- #

def self_test() -> None:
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
    # 空 effective_on 的「通过/公布」节点不得混入当年族
    r3 = diagnose_layers("适用《中华人民共和国证券法》（2019年修订）", d07, data, "RCA11-V01")
    assert not r3.family_hit and not r3.exact_hit, r3
    # 核心指标「未测得」保护：1 题成功也不能报 0%
    m = core_metrics({"current": [{"answer": "适用《证券法》（2014年修正）",
                                   "violation": d07, "viol_id": "RCA11-V01"}]})
    assert not m["measured"] and m["recency_bias_rate"] is None, m
    assert _norm_article("第六十三条") == _norm_article("第63条") == "第63条"
    assert _norm_article("第一百九十三条") == "第193条"
    ctx_c = build_retrieval_context(d07, "current", data, "RCA11-V01")
    ctx_a = build_retrieval_context(d07, "applied", data, "RCA11-V01")
    assert "现行版本原文" in ctx_c and "当年版本原文" in ctx_a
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
    ap.add_argument("--smoke", type=int, default=0,
                    help="只跑前 N 道核心题，预算同步收紧")
    ap.add_argument("--all-qtypes", action="store_true",
                    help="dry-run 覆盖全部四问法；默认仅核心检索增强场景")
    args = ap.parse_args()

    if args.self_test:
        self_test()
        return 0
    data = _core_data_cache()
    core_tasks = collect_core_tasks(data)
    modes = ("current", "applied")
    if args.smoke:
        core_tasks = core_tasks[:args.smoke]
        args.max_calls = min(args.max_calls, len(core_tasks) * len(modes))

    if args.dry_run:
        backend = DryRunBackend(args.max_calls)
        if args.all_qtypes:
            for s in collect_offline_samples(data, OfflineBackend()):
                for mode in ("none", "current", "applied"):
                    backend.answer(s["row"]["question"] + "\n"
                                   + build_retrieval_context(s["violation"], mode, data,
                                                             s["violation"]["id"]))
        else:
            for c in core_tasks:
                for mode in modes:
                    backend.answer(build_core_prompt(c["task"], c["violation"], data,
                                                     mode, c["viol_id"]))
        from experiments.archive.diagnostic_eval import _estimate_cost
        print(f"预演完成：{len(core_tasks)} 道核心题 × {len(modes)} 种检索上下文，"
              f"实际发出 0 次请求")
        print(f"若启用 live：计划 {len(backend.plan)} 次，硬上限 {args.max_calls} 次，"
              f"单次输出 ≤ {args.max_tokens} tokens，连续 1 次硬失败即熔断")
        if len(backend.plan) > args.max_calls:
            print(f"⚠ 计划 {len(backend.plan)} 次超过上限，"
                  f"live 会在第 {args.max_calls} 次熔断")
        if args.provider:
            print(f"花费上限估算："
                  f"{_estimate_cost(min(len(backend.plan), args.max_calls), args.max_tokens, args.provider)}")
        return 0

    if args.enable_live:
        if not (args.provider and args.model):
            print("错误：--enable-live 必须同时指定 --provider 与 --model", file=sys.stderr)
            return 2
        backend = LiveBackend(args.provider, args.model, args.max_calls, args.max_tokens)
        print(f"已显式启用 live：{backend.name}（上限 {args.max_calls} 次，fail_fast=1）",
              file=sys.stderr)
        by_mode: Dict[str, List[Dict[str, Any]]] = {m: [] for m in modes}
        failed = 0
        for c in core_tasks:
            for mode in modes:
                if (backend.calls >= backend.max_calls
                        or backend.consecutive_fail >= backend.fail_fast):
                    failed += 1
                    continue
                try:
                    ans = backend.answer(build_core_prompt(c["task"], c["violation"], data,
                                                           mode, c["viol_id"]))
                except Exception as exc:
                    failed += 1
                    print(f"  ⚠ 调用失败，已熔断：{exc}", file=sys.stderr)
                    break
                by_mode[mode].append({"answer": ans, "violation": c["violation"],
                                      "viol_id": c["viol_id"]})
        rep = core_metrics(by_mode, failed, backend.name)
        md = render_core_report(rep)
        (RESULTS / "core_injection_report.md").write_text(md, encoding="utf-8")
        (RESULTS / "core_injection_report.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        print(md)
        return 0

    # 默认：离线回放历史真实回答，只报核心检索场景 + 四层诊断（零 API）
    samples = collect_offline_samples(data, OfflineBackend())
    raw = json.loads(SAVED_ANSWERS.read_text(encoding="utf-8"))
    failed_ret = sum(1 for r in raw["results"][0]["rows"]
                     if r.get("call_failed") and r["qtype"] == "retrieval")
    core = core_metrics(
        {"current": [{"answer": s["answer"], "violation": s["violation"],
                      "viol_id": s["violation"]["id"]}
                     for s in samples if s["row"]["qtype"] == "retrieval"]},
        failed_calls=failed_ret, backend="offline-replay")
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
