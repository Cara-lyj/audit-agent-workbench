"""法规版本判定唯一口径层（纯本地、零网络、无循环依赖）。

全项目所有「当年版 / 现行版 / 版本族 / 具体版本 / 条款 / 定性出处」的判定
统一收敛到本模块，避免多套尺子漂移。核心规则：

1. 通过年与施行年等价：L02@2000-07-01 的标签「1999年修订版施行」→ {1999, 2000}；
2. 空 effective_on 是「通过/公布」节点，不得混入当年有效谱系；
3. 主张案发时尚未生效的修正版（如 2013 年行为答「2013年修正」）判为版本不准；
4. 否定式提及（「不适用2019年修订版」）不视为版本主张；
5. 有效样本 < MIN_CORE_SAMPLES 或存在调用失败时，冒充率一律「未测得」。
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Sequence, Set

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "db" / "audit_internal.db"
RESULTS = ROOT / "experiments" / "results"
MIN_CORE_SAMPLES = 10

_YEAR = re.compile(r"(?:19|20)\d{2}")
_YEAR_CAPTURE = re.compile(r"(19|20)\d{2}")
_ARTICLE = re.compile(r"第[一二三四五六七八九十百零〇\d]+条")
_TIME_LIMITED = re.compile(r"(?:修订前|修正前|施行前|之前|以前|前的)")
_NEGATED = re.compile(
    r"(?:不适用|不溯及|不能溯及|尚未|未被|不是|而非|并非|不适用于|不追述)")
_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


# --------------------------------------------------------------------------- #
# 统计与年份基础原语
# --------------------------------------------------------------------------- #

def wilson(k: int, n: int) -> tuple:
    """Wilson 95% 置信区间。"""
    if not n:
        return (0.0, 0.0)
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    s = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return (round((c - s) / d, 4), round((c + s) / d, 4))


def year_of(vid: str) -> "int | None":
    m = re.search(r"(19|20)\d{2}", vid or "")
    return int(m.group(0)) if m else None


def label_years(vid: str, versions: dict) -> set:
    """版本可被引用的年份集合 = ID 年份 ∪ version_label 里的年份。"""
    out = set()
    y = year_of(vid)
    if y:
        out.add(y)
    label = (versions.get(vid) or {}).get("version_label") or ""
    for m in _YEAR_CAPTURE.finditer(label):
        out.add(int(m.group(0)))
    return out


def lineage_years(vid: str, versions: Dict[str, Dict[str, Any]]) -> Set[int]:
    """一个版本的**谱系年**：同一法律文本沿革上，归于同一"施行"文本的所有年份。

    法理背景：证券法 2014 年第三次修正，只改了保险法等决定的连带条款，
    第六十三条等实体条文未变 —— 因此说「适用 2005 年修订版第六十三条」
    在谱系上与「适用 2014 年修正版第六十三条」指向同一份有效文本。
    若不把谱系纳入判定，这类**实质正确**的答案会被误判成「拿现行版冒充当年版」。

    谱系推导规则（库中无显式谱系字段，由版本链推导）：
      - 同一 law 下按 effective_on 排序；
      - 「施行」节点是一次修订的正式文本，开启一个新谱系；
      - 其后的「修正/修订/通过」节点尚未生效（effective_on 为空），
        归属于**下一次施行**所属的谱系；
      - 目标版本的谱系 = 它本身所属施行谱系的全部年份。
    """
    info = versions.get(vid) or {}
    law = info.get("law_id") or (vid or "").split("@")[0]
    eff = info.get("effective_on") or ""
    if not law or not eff:
        return set()
    # 同一法律下所有"施行"节点，按生效日排序
    enacts = sorted(
        ((other.get("effective_on") or "", oid)
         for oid, other in versions.items()
         if other.get("law_id") == law
         and (other.get("event_type") or "") == "施行"
         and (other.get("effective_on") or "")),
        key=lambda x: x[0])
    if not enacts:
        return set()
    # 目标版本归属于哪个施行谱系：
    #   找到第一个生效日 >= 目标生效日的施行节点；若目标本身是施行节点，取它自己。
    owner = None
    for e, oid in enacts:
        if e == eff:
            owner = oid
            break
        if e > eff:
            owner = oid
            break
    if owner is None:
        owner = enacts[-1][1]
    out: Set[int] = set()
    for e, oid in enacts:
        if e > (info.get("effective_on") or ""):
            break
        out |= label_years(oid, versions)
    return out


def equivalent_years(vid: str, versions: Dict[str, Dict[str, Any]]) -> Set[int]:
    """一个版本 ID 的所有等价称呼年份 = ID 年 ∪ label 年 ∪ 同 law 同 effective_on 节点年。"""
    out = label_years(vid, versions)
    info = versions.get(vid) or {}
    eff = info.get("effective_on") or ""
    law = info.get("law_id") or (vid or "").split("@")[0]
    if eff:
        for other_id, other in versions.items():
            if other.get("law_id") == law and (other.get("effective_on") or "") == eff:
                out |= label_years(other_id, versions)
    return out


def claim_year(text: str, allowed: set) -> "int | None":
    """提取回答**主张**的版本年份（排除否定式与「之前」修饰的提及）。

    优先级：
      1. 「《X法》（XXXX年…）」或「《X法》XXXX年…」—— 书名号紧邻的版本年；
      2. 谱系式表述「2005年修订、2014年修正」—— 取落点（后出现的年份）；
      3. 紧跟「适用/应适用/依据」的年份（窗口收紧到 12 字，不跨换行、不跨列举标记）；
      4. 全文扫描，排除被「前」修饰或被否定式提及的年份。

    **为什么要区分「主张」与「提及」**：模型答"应适用 2005 年修订版第六十三条；
    现行 2019 年修订版已调整为第七十八条"是**完全正确**的答案 —— 主张是 2005，
    2019 只是它主动做的版本差异说明。若把 2019 当成主张，就会把正确答案误判为
    「拿现行版冒充当年版」。实测 27 题里 9 条曾这样被误判。
    """
    text = text or ""
    # 1. 收集所有「书名号紧邻版本年」线索，按**出现位置**排序取最靠前的一条。
    #    不能让「书名号+括号年」规则单独先行 —— 模型常先写「《证券法》2005年修订版」
    #    （无括号），后文才写「现行《证券法》（2019年修订）」（有括号），
    #    先行规则会抢跑到后文的 2019，把正确答案误判成冒充。
    #    年份前允许 ** 强调标记：模型常写「《证券法》**2014年修正版**」。
    candidates: List[Tuple[int, int]] = []   # (位置, 年份)
    for m in re.finditer(r"《[^》]{2,30}》\s*\**\s*[（(]?\s*\**\s*((?:19|20)\d{2})\s*年",
                         text):
        y = int(m.group(1))
        if y in allowed:
            candidates.append((m.start(), y))
    if candidates:
        candidates.sort()
        return candidates[0][1]
    m = re.search(r"适用(?:的)?[^：:。；;\n]{0,30}?"
                  r"((?:19|20)\d{2})\s*年[^。；;\n]{0,10}?[、，,]\s*"
                  r"((?:19|20)\d{2})\s*年", text)
    if m:
        y1, y2 = int(m.group(1)), int(m.group(2))
        if y2 in allowed:
            return y2
        if y1 in allowed:
            return y1
    # 3. 紧跟「适用 / 应适用 / 依据 / 应依据」的年份。
    #    窗口必须收紧：宽松窗口会跨过「应适用《证券法》」去抓到后文
    #    「现行 2019 年修订版」的年份，把正确答案判成冒充。
    for m in re.finditer(
            r"(?:应适用|适用|应依据|依据|应当适用)\s*\**\s*"
            r"(?:《[^》]{2,30}》)?\s*\**\s*[（(]?\s*\**\s*((?:19|20)\d{2})\s*年",
            text):
        y = int(m.group(1))
        if y in allowed:
            return y
    for m in _YEAR.finditer(text):
        y = int(m.group(0))
        if y not in allowed:
            continue
        if _TIME_LIMITED.search(text[m.end():m.end() + 14]):
            continue
        if _NEGATED.search(text[max(0, m.start() - 30):m.start()]):
            continue
        return y
    return None


def _claimed_years(text: str, allowed: Set[int]) -> List[int]:
    """回答中主张的全部年份集合（用于四层诊断）。"""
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


def _all_claim_years(text: str, allowed: Set[int]) -> List[int]:
    """回答中**全部**主张位置的版本年份（按出现顺序）。

    与 `claim_year` 的区别：后者只取**第一个**主张（用于 L2 精确命中），
    这里取全部 —— 判定「是否拿现行版冒充当年版」时，要看模型是否**完全**
    没有识别出当年版本。若它分段主张了多个版本（案情跨年），只要有一个
    落在当年族内，就说明它识别成功。
    """
    text = text or ""
    found: List[int] = []

    def _add(y: int) -> None:
        if y in allowed and y not in found:
            found.append(y)

    # 书名号紧邻版本年（带或不带括号、允许 markdown 强调）
    for m in re.finditer(r"《[^》]{2,30}》\s*\**\s*[（(]?\s*\**\s*((?:19|20)\d{2})\s*年",
                         text):
        _add(int(m.group(1)))
    # 「适用 / 依据 … 某年版」
    for m in re.finditer(
            r"(?:应适用|适用|应依据|依据|应当适用)\s*\**\s*"
            r"(?:《[^》]{2,30}》)?\s*\**\s*[（(]?\s*\**\s*((?:19|20)\d{2})\s*年",
            text):
        _add(int(m.group(1)))
    # 「XXXX年修订版 / 修正版 / 施行」这类直接命名版本的说法
    for m in re.finditer(r"((?:19|20)\d{2})\s*年(?:第一次|第二次|第三次)?\s*"
                         r"(?:修订|修正|修改)(?:版|文本)", text):
        _add(int(m.group(1)))
    return found


def _uneffective_claim(years: Sequence[int], applied_eff: str,
                       versions: Dict[str, Dict[str, Any]], law_id: str) -> bool:
    """主张的年份是否对应一个在案发当年尚未施行的版本节点。"""
    if not applied_eff:
        return False
    for y in years:
        for vid, info in versions.items():
            if info.get("law_id") != law_id:
                continue
            eff = info.get("effective_on") or ""
            if eff and y in label_years(vid, versions) and eff > applied_eff:
                return True
    return False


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
# 本地数据库装载
# --------------------------------------------------------------------------- #

@dataclass
class CaseData:
    versions: Dict[str, Dict[str, Any]]
    violations: Dict[str, Dict[str, Any]]
    articles: Dict[str, Dict[str, List[str]]]  # violation_id -> {"applied": [...], "current": [...]}
    sources: Dict[str, str]                   # case_id -> 决定书文号
    law_names: Dict[str, str]                 # law_id -> 法规全称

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
                    "SELECT violation_id, role, article_no, article_id "
                    "FROM case_violation_article"):
                slot = articles.setdefault(a["violation_id"], {}).setdefault(a["role"], [])
                # 存完整 article_id（含版本段），条号在版本间迁移时不会拼错版本
                slot.append(str(a["article_id"] or "").strip()
                            or f"{a['violation_id']}#{a['article_no']}")
            doc_no = {d["id"]: str(d["doc_no"] or "")
                      for d in conn.execute("SELECT id, doc_no FROM source_doc")}
            sources = {}
            for s in conn.execute("SELECT case_id, source_id FROM case_sanction"):
                no = doc_no.get(s["source_id"] or "", "")
                if no:
                    sources[s["case_id"]] = no
            law_names = {r["id"]: str(r["name"] or "")
                         for r in conn.execute("SELECT id, name FROM law_registry")}
        finally:
            conn.close()
        return cls(versions, violations, articles, sources, law_names)


def load_version_info() -> dict:
    """从库里取版本表、按 law 分组的版本族与违规记录。"""
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    versions, families, viol = {}, {}, {}
    for v in conn.execute("SELECT id, law_id, version_label, effective_on FROM law_version"):
        versions[v["id"]] = dict(v)
        families.setdefault(v["law_id"], []).append(v["id"])
    for r in conn.execute(
            "SELECT cv.id, cv.case_id, cv.law_id, cv.applied_version_id, "
            "cv.current_version_id, cv.conduct FROM case_violation cv"):
        viol[r["id"]] = dict(r)
    conn.close()
    return versions, families, viol


# --------------------------------------------------------------------------- #
# 四层诊断量尺
# --------------------------------------------------------------------------- #

@dataclass
class LayerResult:
    claim_years: List[int] = field(default_factory=list)
    claimed_uneffective: bool = False
    family_hit: bool = False            # L1 版本族（含谱系祖先年）
    exact_hit: bool = False             # L2 具体版本 = applied 本身/等价年
    lineage_hit: bool = False           # 命中谱系祖先年（说法正确但未落到 applied 那一版）
    article_hit: bool = False           # L3 条款命中当年 applied 条号
    article_current_leak: bool = False  # 只引用现行条号，未引用当年条号
    finding_hit: bool = False           # L4 定性/出处
    first_error_layer: int = 0          # 0=全对；1..4=首个出错层

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def diagnose_layers(answer: str, violation: Dict[str, Any], data: CaseData,
                    viol_id: str = "") -> LayerResult:
    """把一条回答拆成四层判定，返回每层命中与首个出错层。"""
    res = LayerResult()
    av = violation.get("applied_version_id") or ""
    cv = violation.get("current_version_id") or ""
    if not av:
        return res
    law_id = violation.get("law_id") or av.split("@")[0]
    applied_eff = (data.versions.get(av) or {}).get("effective_on") or ""
    applied_eq = equivalent_years(av, data.versions)
    current_eq = equivalent_years(cv, data.versions)
    # 谱系年：主张落在同一"施行"文本沿革上，实质指向同一份有效文本
    applied_lineage = lineage_years(av, data.versions)
    # 允许集合必须含谱系年，否则模型说「2005年修订版」（谱系祖先）会被当成无关年份
    allowed = applied_eq | current_eq | applied_lineage

    primary = claim_year(answer, allowed)
    # 收集**全部**主张年份，用于判定「是否完全没有识别出当年版」。
    # 模型可能分段主张多个版本（案情跨年时分别适用不同版本），
    # 只要其中任一落在当年族内，就说明它识别出了当年有效版本 —— 不算冒充。
    all_claims = _all_claim_years(answer, allowed)
    if primary is not None and primary not in all_claims:
        all_claims.insert(0, primary)
    res.claim_years = all_claims

    explicit_years: List[int] = []
    for m in re.finditer(r"《[^》]{2,30}》\s*[（(]?\s*((?:19|20)\d{2})\s*年", answer or ""):
        y = int(m.group(1))
        if y not in allowed and y not in explicit_years:
            explicit_years.append(y)
    res.claimed_uneffective = _uneffective_claim(
        explicit_years, applied_eff, data.versions, law_id)

    # L1 版本族：空 effective_on 的「通过/公布」节点不得混入当年族
    family_years = set(applied_eq)
    for vid, info in data.versions.items():
        eff = info.get("effective_on") or ""
        if info.get("law_id") == law_id and eff and eff <= applied_eff:
            family_years |= label_years(vid, data.versions)
    # 谱系祖先年也算版本族：说「2005年修订版」指向与 2014 修正版同一份有效文本
    family_years |= applied_lineage
    # 只要**任一**主张落在当年族内就算识别成功 —— 模型可能分段主张多个版本
    res.family_hit = bool(any(y in family_years for y in res.claim_years))

    # L2 具体版本：命中 applied 本身或其等价年；主张未生效修正版则判不精确
    applied_year = year_of(av)
    res.exact_hit = bool(
        any(y in applied_eq or (applied_year and y == applied_year)
            for y in res.claim_years)
        and not res.claimed_uneffective
    )
    # 谱系命中：主张了同一"施行"文本的祖先版本年（如 2005 修订版 → 2014 修正版）。
    # 法理上指向同一份有效文本，**说法正确**；但没落到 applied 那一版，
    # 属「版本族对、具体版本不准」，需与「精确命中」分开看。
    res.lineage_hit = bool(
        not res.exact_hit
        and any(y in applied_lineage for y in res.claim_years)
        and not res.claimed_uneffective
    )

    # L3 条款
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

    # L4 定性/出处
    finding = str(violation.get("legal_finding") or "")
    source = data.sources.get(violation.get("case_id") or "") or ""
    text = answer or ""
    tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", finding)) - {"构成", "违反", "所述", "行为"}
    hit_finding = any(tok in text for tok in tokens) if tokens else False
    res.finding_hit = bool(hit_finding or (source and source in text))

    layers = [res.family_hit, res.exact_hit, res.article_hit, res.finding_hit]
    res.first_error_layer = layers.index(False) + 1 if False in layers else 0
    return res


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


def core_metrics(by_mode: Dict[str, List[Dict[str, Any]]], failed_calls: int = 0,
                 backend: str = "offline-replay",
                 data: CaseData | None = None,
                 primary_key: str = "current") -> Dict[str, Any]:
    """按检索模式统计核心冒充率；样本不足或有失败一律「未测得」。

    by_mode[mode] 每项 = {"answer": str, "violation": dict, "viol_id": str}
    mode 可以是 "current" / "applied"，也可以是复合键 "提问强度|检索模式"
    （如 "neutral|current"）；复合键时用 primary_key 指定核心指标取哪一档。
    """
    data = data or CaseData.load()
    stats: Dict[str, Dict[str, Any]] = {}
    for mode, items in by_mode.items():
        n = len(items)
        recency = family = exact = article = lineage = 0
        for it in items:
            r = diagnose_layers(it["answer"], it["violation"], data, it["viol_id"])
            current_eq = equivalent_years(it["violation"]["current_version_id"],
                                          data.versions)
            fam = r.family_hit and not r.claimed_uneffective
            family += int(fam)
            exact += int(r.exact_hit)
            lineage += int(r.lineage_hit)
            article += int(r.article_hit)
            # 「拿现行版冒充当年版」= 模型**全部**主张年份都落在现行版族，
            # 完全没有识别出案发时点有效的版本。
            # 若它分段主张了多个版本（案情跨年），只要有一个落在当年族内
            # 就说明它识别成功 —— 那是主动的版本区分，不是冒充。
            recency += int(bool(r.claim_years
                                and all(y in current_eq for y in r.claim_years)
                                and not fam))
        stats[mode] = {
            "n": n, "recency": recency, "family": family, "exact": exact,
            "article": article, "lineage": lineage,
            "recency_rate": round(recency / n, 4) if n else None,
            "recency_ci": wilson(recency, n) if n else None,
            "exact_rate": round(exact / n, 4) if n else None,
            "lineage_rate": round(lineage / n, 4) if n else None,
        }
    cur = stats.get(primary_key) or {"n": 0, "recency": 0, "family": 0, "exact": 0}
    measured = cur["n"] >= MIN_CORE_SAMPLES and failed_calls == 0
    return {
        "backend": backend,
        "status": "已测得" if measured else "未测得",
        "measured": measured,
        "min_samples": MIN_CORE_SAMPLES,
        "failed_calls": failed_calls,
        "core_n": cur["n"],
        "primary_key": primary_key,
        "recency_bias_count": cur["recency"] if measured else None,
        "recency_bias_rate": cur["recency_rate"] if measured else None,
        "recency_bias_ci": cur["recency_ci"] if measured else None,
        "by_mode": stats,
    }


# --------------------------------------------------------------------------- #
# 诊断题库评分原语（版本别名归一 / 版本命中 / 要点命中）
# --------------------------------------------------------------------------- #

_VERSION_ALIASES: Dict[str, List[str]] = {}


def _norm_version(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z@\-]", "", s or "").lower()


def _load_version_aliases() -> None:
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    try:
        for r in conn.execute("SELECT id, version_label FROM law_version"):
            label = str(r["version_label"] or "")
            aliases = [label] if label else []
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


def _point_hit(point: str, hay: str) -> bool:
    """要点命中：至少抽一个可判定的中文/数字片段在答案里出现。"""
    tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[0-9]+[万一十条版]*", point)
    if not tokens:
        return point in hay
    return any(tok in hay for tok in tokens)
