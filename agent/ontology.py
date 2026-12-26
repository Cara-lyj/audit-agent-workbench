"""审计本体层：Term / Mapping / Constraint / Evidence 四类节点。

对应 EvoOntology 的 Content Layer 思想，但用纯 Python dataclass 实现，
运行时零依赖，便于后续改成 MCP Server 对外提供 browse/resolve 工具。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Tuple


@dataclass(frozen=True)
class Term:
    """业务术语：把口语化提问归一到审计对象。"""
    id: str
    name: str
    aliases: Tuple[str, ...]
    category: str
    note: str = ""


@dataclass(frozen=True)
class Mapping:
    """字段/术语 → 工具映射：一个问题该查哪个库、哪类字段。"""
    intent: str
    terms: Tuple[str, ...]
    tools: Tuple[str, ...]
    note: str = ""
    priority: int = 0   # 具体业务意图优先于通用集合意图，避免"被罚了多少"被判成案例统计


@dataclass(frozen=True)
class Constraint:
    """约束：Agent 行为的硬边界。"""
    id: str
    rule: str
    enforcement: str


@dataclass(frozen=True)
class Evidence:
    """证据：每条结论必须挂接的来源。"""
    kind: str            # case / source_doc / law_version / law_article / finding
    ref_id: str
    detail: str
    url: str = ""


# 属性标签口语 → 受控标签值 ID（与 cases/seed/tags.py 的 VALUES 对应）。
# 这是「大模型按属性对应案例」的归一表：用户说「审计失败」「广东」，
# 先归一到受控标签，再按标签筛案例，不让模型自己造标签值。
# 只保留两个语义维度（案件性质 / 地区）；金额规模、年代、处罚规模、主体类型
# 已迁移为 case_record 普通字段，由结构化查询处理，不走标签。
TAG_ALIASES: Dict[str, str] = {
    # 地区
    "广东": "REG_GD", "宁夏": "REG_NX", "银川": "REG_NX", "北京": "REG_BJ",
    # 案件性质
    "财务造假": "NAT_FRAUD", "财务舞弊": "NAT_FRAUD",
    "虚增收入": "NAT_FRAUD", "虚增利润": "NAT_FRAUD", "虚增": "NAT_FRAUD",
    "资金占用": "NAT_OCCUPY", "占用资金": "NAT_OCCUPY", "关联方占用": "NAT_OCCUPY",
    "信息披露违规": "NAT_DISCLOSE", "信披违规": "NAT_DISCLOSE", "虚假陈述": "NAT_DISCLOSE",
    "审计失败": "NAT_AUDIT", "未勤勉尽责": "NAT_AUDIT", "执业质量": "NAT_AUDIT",
    "审计机构被罚": "NAT_AUDIT", "事务所被罚": "NAT_AUDIT",
    "会计资料虚假": "NAT_ACCOUNT", "会计资料造假": "NAT_ACCOUNT",
}

# --------------------------------------------------------------------------- #
# Content Layer：术语节点
# --------------------------------------------------------------------------- #
TERMS: Tuple[Term, ...] = (
    Term("T_CASE", "审计案例", ("案例", "处罚决定", "处罚案例", "被罚", "案件"), "审计对象"),
    Term("T_CASH", "货币资金", ("货币资金", "资金占用", "存单", "银行对账"), "问题类型"),
    Term("T_REVENUE", "收入确认", ("收入", "虚增", "销售收入", "营业收入", "利润",
                                    "收入确认", "提前确认", "关联交易", "空壳公司"), "问题类型"),
    Term("T_IPO", "欺诈发行", ("欺诈发行", "IPO造假", "IPO欺诈", "虚假发行", "粉饰业绩"), "问题类型"),
    Term("T_AUDIT", "审计执业质量", ("审计机构", "会计师事务所", "未勤勉尽责", "函证", "职业怀疑"), "问题类型"),
    Term("T_EVIDENCE", "审计证据", ("证据", "报关单", "凭证", "对账单"), "案例要素"),
    Term("T_SANCTION", "处理处罚", ("处罚", "罚款", "没收", "罚没", "警告", "责任人员",
                                    "被罚", "罚了", "罚多少", "罚"), "处罚"),
    Term("T_LAW_VERSION", "法规版本", ("证券法", "会计法", "注册会计师法", "版本", "当年", "现行", "修订", "生效"), "法规"),
    Term("T_TIMELINE", "法规沿革", ("前世今生", "演变", "沿革", "变化", "上限", "旧法", "新法"), "法规"),
    Term("T_FIRM", "案例库", ("事务所", "内部案例", "内部库", "案例库"), "案例检索"),
    Term("T_BUDGET", "预算异常",
         ("超支", "超预算", "跨预算", "预算超额", "预算不足", "超出预算", "预算执行",
          "预算", "费用超", "有无超", "有没有超",
          "口径", "复盘", "问题流水", "当年适用", "现行口径",
          # 客户库维度聚合类问法：这些词本身不指案例，而是指客户账上的流水表，
          # 若不归入本意图会被「统计/汇总」抢到案例库检索上去。
          "按部门", "部门统计", "按科目", "科目汇总", "按用途", "按凭证",
          "问题类型", "发生次数", "取金额最大", "金额最大",
          "问题流水有哪些", "问题流水有多少"),
         "客户数据检测"),
    Term("T_STATS", "统计分布", ("多少", "几个", "统计", "分布", "汇总", "占比"), "查询意图"),
    Term("T_COMPARE", "对比", ("区别", "差异", "对比", "一样吗", "不同"), "查询意图"),
    Term("T_ATTR", "案例属性", tuple(TAG_ALIASES.keys()), "属性标签"),
)

# --------------------------------------------------------------------------- #
# Schema Layer：意图 → 工具映射
# --------------------------------------------------------------------------- #
MAPPINGS: Tuple[Mapping, ...] = (
    Mapping("law_timeline", ("T_LAW_VERSION", "T_TIMELINE"),
            ("case_search", "case_detail", "law_timeline"),
            "查法规版本/沿革：先定位案例，再取 case_violation 的 applied_version/current_version", 3),
    Mapping("sanction", ("T_SANCTION",),
            ("case_search", "case_detail"),
            "查处罚：从 case_sanction 取金额与对象，不让模型口算", 3),
    Mapping("evidence", ("T_EVIDENCE",),
            ("case_search", "case_detail"),
            "查证据：从 case_evidence 取证据名与证明事项", 3),
    Mapping("case_facts", ("T_CASH", "T_REVENUE", "T_AUDIT", "T_FIRM"),
            ("case_search", "case_detail"),
            "查案例事实：返回事实 + 证据 + 违规 + 处罚", 2),
    Mapping("ipo_fraud", ("T_IPO",),
            ("case_search", "case_detail"),
            "查IPO欺诈发行：定位相关案例并取造假手法与处罚", 3),
    Mapping("case_set", ("T_CASE", "T_STATS"),
            ("case_search", "case_list"),
            "查案例集合/统计：返回检索到的全部案例，而非单个", 0),
    Mapping("case_attr", ("T_ATTR",),
            ("case_tag_filter", "law_tag_filter"),
            "按属性标签筛案例，并可反查同标签的法规版本（含往期），标签值须归一到受控词表", 3),
    Mapping("budget", ("T_BUDGET",),
            ("budget_detect", "case_search"),
            "客户库预算检测：先查超支/跨预算异常，再拉往期相似案例辅助定性", 4),
    Mapping("compare", ("T_COMPARE",),
            ("case_search", "case_detail"),
            "对比：列出各案例的对应字段，由人做判断", 2),
)

DEFAULT_MAPPING = Mapping("general", (), ("case_search",),
                          "未命中本体术语时，按问题检索往期案例")

# --------------------------------------------------------------------------- #
# Constraint Layer：硬边界
# --------------------------------------------------------------------------- #
CONSTRAINTS: Tuple[Constraint, ...] = (
    Constraint("C_READONLY", "只读查询，不写任何数据库", "工具层仅注册 query 类方法"),
    Constraint("C_NO_CALC", "金额与数字必须由代码从库里取，不由模型口算", "答案模板只输出工具返回值"),
    Constraint("C_EVIDENCE", "每条结论必须挂接来源", "answer() 强制校验 evidence 非空，否则标记 unverified"),
    Constraint("C_BOUNDED", "不定性、不给处理处罚意见、不签发文书", "答案末尾固定输出边界声明"),
    Constraint("C_TRACE", "全程可追溯", "每次问答记录 intent / 工具调用 / 命中证据"),
)


# 问"手法/怎么做的"这类词的识别：这些问法要案例事实，不要标签筛选
_METHOD_WORDS = ("用了什么手法", "什么手法", "怎么做的", "如何操作", "怎么操作",
                 "怎么舞弊", "如何舞弊", "怎么造假", "如何造假", "什么手段",
                 "用的什么手段", "怎么虚增", "如何虚增", "怎么实现的")


def _asks_for_method(question: str) -> bool:
    """问法里出现"手法/手段/怎么做的"这类词 → 要事实细节，不走标签筛选。"""
    return any(w in question for w in _METHOD_WORDS)


# --------------------------------------------------------------------------- #
# 配对门控晋升层：只有通过评测的候选别名才进入运行时本体
# --------------------------------------------------------------------------- #
OVERLAY_PATH = Path(__file__).with_name("ontology_overlay.json")


def load_overlay() -> Dict[str, Any]:
    """读取已晋升的别名覆盖层。文件缺失/损坏时退回空覆盖层，不影响主流程。"""
    try:
        data = json.loads(OVERLAY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"terms": {}, "tag_aliases": {}}
    return {
        "terms": data.get("terms", {}) if isinstance(data, dict) else {},
        "tag_aliases": data.get("tag_aliases", {}) if isinstance(data, dict) else {},
    }


def effective_terms() -> Tuple[Term, ...]:
    """基础术语 + 已晋升别名；每次读取覆盖层，晋升后无需重启改代码。

    T_ATTR 的别名在模块加载时由 TAG_ALIASES 展开，晋升的标签别名也要补进去，
    否则标签候选通过了门控却依然命不中 T_ATTR。
    """
    overlay = load_overlay()["terms"]
    tag_keys = set(effective_tag_aliases())
    out = []
    for t in TERMS:
        extra = tuple(a for a in overlay.get(t.id, []) if a not in t.aliases)
        if t.id == "T_ATTR":
            extra += tuple(a for a in tag_keys if a not in t.aliases and a not in extra)
        out.append(replace(t, aliases=t.aliases + extra) if extra else t)
    return tuple(out)


def effective_tag_aliases() -> Dict[str, str]:
    """基础标签别名 + 已晋升别名（基础优先，防止覆盖层改写既有映射）。"""
    merged = dict(load_overlay()["tag_aliases"])
    merged.update(TAG_ALIASES)
    return merged


class Ontology:
    """本体查询入口：后续可改为 MCP Server 的 browse/resolve 工具。"""

    def __init__(self) -> None:
        self.terms = {t.id: t for t in effective_terms()}
        self.tag_aliases = effective_tag_aliases()
        self.mappings = {m.intent: m for m in MAPPINGS}

    def resolve_terms(self, question: str) -> List[Term]:
        """从问题文本里解析命中的术语（长别名优先，避免短词误命中）。"""
        hits: List[Term] = []
        for term in sorted(self.terms.values(),
                           key=lambda t: -max((len(a) for a in t.aliases), default=0)):
            if any(alias in question for alias in term.aliases):
                hits.append(term)
        return hits

    def resolve_tags(self, question: str) -> List[str]:
        """把问题里的属性口语归一到受控标签值 ID（长别名优先、短别名被覆盖则跳过）。

        例：「信息披露违规」包含「违规」，若两个别名都算命中，就会生成
        同维度 AND 这种永远查不到案例的条件，因此长别名命中后
        其覆盖区间内的短别名必须跳过。
        """
        found: List[str] = []
        spans: List[tuple] = []
        for alias in sorted(self.tag_aliases, key=len, reverse=True):
            start = question.find(alias)
            if start < 0:
                continue
            if any(start >= s and start + len(alias) <= e for s, e in spans):
                continue
            spans.append((start, start + len(alias)))
            value_id = self.tag_aliases[alias]
            if value_id not in found:
                found.append(value_id)
        return found

    def resolve_mapping(self, question: str) -> Mapping:
        hits = self.resolve_terms(question)
        if not hits:
            return DEFAULT_MAPPING
        hit_ids = {t.id for t in hits}

        # 查"手法/怎么做的/如何操作"要的是案例事实，不是标签筛选。
        # 「虚增货币资金用了什么手法」里的"虚增"会命中 NAT_FRAUD 标签，
        # 但用户要的是具体手法，不能被标签带偏。
        if _asks_for_method(question):
            for m in MAPPINGS:
                if "T_REVENUE" in m.terms or "T_CASH" in m.terms or "T_AUDIT" in m.terms:
                    return m

        # 属性标签词命中即走 case_attr：金额/地区/性质这类筛选用例优先按受控标签处理，
        # 否则「大额的财务造假案例」会被 T_REVENUE 带偏到 case_facts。
        if "T_ATTR" in hit_ids:
            return self.mappings["case_attr"]

        # 强业务术语一旦命中，就走具体业务意图，且只允许真正命中的 mapping 参与竞争；
        # 否则「被罚了多少」会因 law_timeline 的 priority 高而被误判。
        strong = {"T_SANCTION", "T_EVIDENCE", "T_LAW_VERSION", "T_TIMELINE",
                  "T_COMPARE", "T_IPO"}
        if hit_ids & strong:
            best, best_score = DEFAULT_MAPPING, -1
            for m in MAPPINGS:
                score = len(hit_ids & set(m.terms))
                if score == 0:        # 没命中就不能靠 priority 胜出
                    continue
                rank = score + m.priority
                if rank > best_score:
                    best, best_score = m, rank
            return best

        # 只问「有几个/哪些案例」时走集合意图，不要被问题类型词带偏到案例事实。
        # 但若同时出现客户账语境词（部门/科目/预算/流水/凭证），说明问的是
        # **客户库流水表**而不是案例库 —— 此时必须走 budget 意图，
        # 否则「按部门统计预算使用金额」会被带去查 case_record。
        if "T_STATS" in hit_ids or "T_CASE" in hit_ids:
            if "T_BUDGET" in hit_ids:
                return self.mappings["budget"]
            return self.mappings["case_set"]

        best, best_score = DEFAULT_MAPPING, -1
        for m in MAPPINGS:
            score = len(hit_ids & set(m.terms))
            if score == 0:
                continue
            rank = score + m.priority
            if rank > best_score:
                best, best_score = m, rank
        return best

    def evidence(self, kind: str, ref_id: str, detail: str, url: str = "") -> Evidence:
        return Evidence(kind=kind, ref_id=ref_id, detail=detail, url=url)

    def constraints(self) -> Tuple[Constraint, ...]:
        return CONSTRAINTS
