"""案例库种子数据的公共类型与校验工具。

所有种子模块返回普通字典，由 build_db.py 统一校验并参数化写入 SQLite。
禁止在种子数据中直接拼接 SQL。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass(frozen=True)
class SeedSource:
    id: str
    title: str
    doc_no: str
    issuer: str
    issued_on: str
    url: str
    doc_type: str
    note: str = ""


@dataclass(frozen=True)
class SeedMetric:
    case_id: str
    period: str
    item: str
    reported: str
    actual: str
    variance: str
    unit: str
    sort_no: int


@dataclass(frozen=True)
class SeedEvidence:
    case_id: str
    seq: int
    name: str
    kind: str
    proves: str
    is_external: int
    source_id: str


@dataclass(frozen=True)
class SeedViolation:
    """案例对某部法规某一版本的违规定性。

    law_id / applied_version_id / current_version_id 指向 laws/ 生成的法规层；
    article_no 与 clause_no 记录决定书里的条号原文（含"第X款"层级），
    具体条文正文由 law_article 提供，不在案例侧重复抄写。
    """

    case_id: str
    seq: int
    law_id: str
    applied_version_id: str
    current_version_id: str
    article_no: str
    conduct: str
    legal_finding: str
    source_id: str
    evolution_note: str = ""
    current_note: str = ""


@dataclass(frozen=True)
class SeedViolationArticle:
    """违规定性引用的具体法条。

    role='applied' 为当年适用版本的条款，'current' 为现行版本对应条款；
    article_no 保留决定书原文写法，clause_no 记录"第X款/项"层级；
    article_id 指向法规库原文（命中时），非法律文件引用（如审计准则）留空。
    """

    case_id: str
    seq: int
    role: str
    article_no: str
    clause_no: str = ""
    article_id: str = ""


@dataclass(frozen=True)
class SeedSanction:
    case_id: str
    seq: int
    subject: str
    action: str
    amount: str
    legal_basis: str
    source_id: str


@dataclass(frozen=True)
class SeedTransaction:
    """案例流水明细：一个审计问题对应多笔凭证级流水（1:N）。

    字段与客户库 dwd_transaction 对齐；client_ref 逻辑回指客户库流水（跨库不做外键）。
    """
    case_id: str
    seq: int
    period: str
    biz_date: str
    voucher_no: str
    account: str
    summary: str
    counterparty: str
    amount_yuan: float | None
    amount_raw: str
    direction: str
    client_ref: str
    source_id: str


@dataclass(frozen=True)
class SeedCase:
    id: str
    title: str
    party: str
    authority: str
    decision_no: str
    decision_date: str
    period: str
    audit_area: str
    risk_level: str
    case_summary: str
    scheme: str
    amount_text: str
    source_id: str
    verdict: str
    derived_at: str
    topics: List[str] = field(default_factory=list)
    metrics: List[SeedMetric] = field(default_factory=list)
    evidence: List[SeedEvidence] = field(default_factory=list)
    violations: List[SeedViolation] = field(default_factory=list)
    violation_articles: List[SeedViolationArticle] = field(default_factory=list)
    sanctions: List[SeedSanction] = field(default_factory=list)
    reviewer_note: str = ""
    is_public: int = 0
    violating_company: str = ""
    amount_scale: str = ""
    era: str = ""
    penalty_scale: str = ""
    subject_types: str = ""
    # 主体归属：空 = 公开参考案例（跨主体可见）；非空 = 该主体的私有历史审计问题，
    # 只有绑定的被审计主体等于此值时可见。外部网络抓取的案例不入库，不走此字段。
    owner_entity: str = ""


@dataclass(frozen=True)
class SeedBundle:
    sources: List[SeedSource] = field(default_factory=list)
    cases: List[SeedCase] = field(default_factory=list)
    topics: List[Any] = field(default_factory=list)
    transactions: List[SeedTransaction] = field(default_factory=list)
    tag_values: List[Any] = field(default_factory=list)
    entity_tags: List[Any] = field(default_factory=list)


def to_row(obj: Any) -> tuple:
    """把 dataclass 转成字段元组（字段顺序即 schema 列顺序）。"""
    return tuple(getattr(obj, f) for f in obj.__dataclass_fields__)
