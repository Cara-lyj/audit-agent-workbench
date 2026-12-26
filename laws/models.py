"""数据模型：法规、版本、生命周期事件、文稿。

用 dataclass 定义强类型结构，所有外部数据必须经 validator 校验后才能进入构建流程。
"""
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass(frozen=True)
class Article:
    """一条完整法条原文。"""

    no: str  # 第X条
    text: str  # 逐条完整原文（可含自然段与款项）

    def to_dict(self) -> dict:
        return {"no": self.no, "text": self.text}


@dataclass(frozen=True)
class Chapter:
    """章（或节）标题及其条文。"""

    title: str
    articles: List[Article] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"title": self.title, "articles": [a.to_dict() for a in self.articles]}


@dataclass(frozen=True)
class FullText:
    """一个版本的完整文稿（逐章逐条原文）。"""

    title: str
    promulgation: str  # 公布/修订说明
    effective: str  # 施行日期
    chapters: List[Chapter] = field(default_factory=list)
    source: str = ""  # 原文来源 URL

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "promulgation": self.promulgation,
            "effective": self.effective,
            "chapters": [c.to_dict() for c in self.chapters],
            "source": self.source,
        }


@dataclass(frozen=True)
class LifeEvent:
    """生命周期中的一个时间节点。

    date 为 YYYY-MM-DD；type ∈ 发布/修正/修订/施行/废止/制定。
    full_text 可为空（此时前端显示"该次为程序性修正，全文见相邻完整版本"）。
    effective 为该节点的**生效日**（YYYY-MM-DD），可为空。

    ★ 为什么需要 effective：节点 date 是"通过/公布"日，不等于"生效"日。
    例如《证券法》2013 年第二次修正是 2013-06-29 通过，但其对证券法的修改
    随 2014-08-31 第三次修正决定一并施行；2014 年第三次修正决定原文
    「本决定自公布之日起施行」—— 两者生效日都是 2014-08-31。
    判断"某行为当时应适用哪一版"必须按**生效日**排序，只按通过日排会把
    生效链排错（本次修正即因此把 19 条证券法案例的适用版本定成了旧版）。
    """

    date: str
    type: str
    label: str
    summary: str
    full_text: Optional[FullText] = None
    effective: str = ""

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "type": self.type,
            "label": self.label,
            "summary": self.summary,
            "full_text": self.full_text.to_dict() if self.full_text else None,
        }


@dataclass(frozen=True)
class Law:
    """一部法规：元数据 + 按时间倒序排列的生命周期节点。"""

    id: str
    name: str
    short: str
    category: str  # 审计类别
    issue: str  # 首次发布
    purpose: str  # 用途（一小段话）
    latest: str  # 最新修订/施行
    events: List[LifeEvent] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "short": self.short,
            "category": self.category,
            "issue": self.issue,
            "purpose": self.purpose,
            "latest": self.latest,
            "events": [e.to_dict() for e in self.events],
        }
