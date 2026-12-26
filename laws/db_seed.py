"""内部库法规层的行生成器：唯一事实源是 laws/registry.py + data/laws_raw/*.md。

data/generated/laws.json 只是前端页面的产物；内部库直接读源码，
避免「页面一套口径、库里另一套口径」。

产出的物理分层（3NF）：
    law_registry  一部法规一行
    law_version   一个生命周期节点一行（施行/修正/发布…）
    law_chapter   一个版本内的一章一行
    law_article   一条法条一行
每个版本节点若收录了全文，另有一条 source_doc 记录该版本的原文出处。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Dict, List, Tuple

from .builder import build_laws
from .effective import node_effective
from .models import Law

STATUS_CURRENT = "现行有效"
STATUS_REPEALED = "已废止"
STATUS_PENDING = "尚未生效"

# 制定机关：用于原文出处的 source_doc.issuer。
ISSUERS = {
    "L01": "全国人民代表大会常务委员会",
    "L02": "全国人民代表大会常务委员会",
    "L03": "全国人民代表大会常务委员会",
    "L04": "全国人民代表大会",
    "L05": "全国人民代表大会常务委员会",
    "L06": "全国人民代表大会常务委员会",
    "L07": "全国人民代表大会常务委员会",
    "L08": "财政部等五部委",
    "L09": "全国人民代表大会常务委员会",
    "L10": "国务院",
}


@dataclass(frozen=True)
class LawRow:
    id: str
    name: str
    short_name: str
    category: str
    purpose: str
    latest: str


@dataclass(frozen=True)
class VersionRow:
    id: str
    law_id: str
    version_label: str
    event_type: str
    event_date: str
    effective_on: str
    status: str
    change_note: str
    source_id: str
    sort_no: int
    has_full_text: int


@dataclass(frozen=True)
class ChapterRow:
    id: str
    version_id: str
    title: str
    sort_no: int


@dataclass(frozen=True)
class ArticleRow:
    id: str
    version_id: str
    chapter_id: str
    article_no: str
    article_text: str
    source_id: str
    sort_no: int


@dataclass(frozen=True)
class SourceRow:
    id: str
    title: str
    doc_no: str
    issuer: str
    issued_on: str
    url: str
    doc_type: str
    note: str


@dataclass
class LawRows:
    registry: List[LawRow] = None  # type: ignore[assignment]
    versions: List[VersionRow] = None  # type: ignore[assignment]
    chapters: List[ChapterRow] = None  # type: ignore[assignment]
    articles: List[ArticleRow] = None  # type: ignore[assignment]
    sources: List[SourceRow] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.registry = self.registry or []
        self.versions = self.versions or []
        self.chapters = self.chapters or []
        self.articles = self.articles or []
        self.sources = self.sources or []

    def version_id(self, law_id: str, event_date: str) -> str:
        return f"{law_id}@{event_date}"


def _status(law: Law, event_date: str, label: str, has_text: bool,
            effective_on: str, latest_full_date: str, today: str) -> str:
    """判定版本状态。

    口径：
      已废止   —— 该法整体已废止（registry 的 latest 明确写「已废止」），
                 或该节点已被后续版本取代；
      尚未生效 —— 决定/修正已公布但施行日期在未来，或节点标签写明尚未施行；
      现行有效 —— 该法当前有效的完整版本节点（有全文且是最新的一版）。
    """
    if law.latest.startswith("已废止"):
        return STATUS_REPEALED
    if effective_on and effective_on > today:
        return STATUS_PENDING
    if "尚未施行" in label:
        return STATUS_PENDING
    if has_text and event_date == latest_full_date:
        return STATUS_CURRENT
    return STATUS_REPEALED


def build_law_rows(root: Path, today: str | None = None) -> LawRows:
    """从法规源码生成内部库的法规层行。"""
    root = Path(root)
    today = today or date.today().isoformat()
    laws = build_laws(root)

    rows = LawRows()
    for law in laws:
        rows.registry.append(LawRow(
            id=law.id, name=law.name, short_name=law.short, category=law.category,
            purpose=law.purpose, latest=law.latest,
        ))
        full_dates = [e.date for e in law.events if e.full_text and e.date <= today]
        latest_full_date = max(full_dates) if full_dates else ""

        for index, event in enumerate(law.events, start=1):
            has_text = event.full_text is not None
            version_id = rows.version_id(law.id, event.date)
            # 生效日口径统一走 laws/effective.node_effective：
            # 「修正/修订」节点若声明了 effective（如证券法 2013/2014 两次修正
            # 生效日同为 2014-08-31），必须记下来，否则生效链会排错。
            effective_on = node_effective(event)
            source_id = ""
            if has_text:
                source_id = f"S-LAW-{law.id}-{event.date}"
                rows.sources.append(SourceRow(
                    id=source_id,
                    title=f"{law.name}（{event.label}）",
                    doc_no="",
                    issuer=ISSUERS.get(law.id, ""),
                    issued_on=event.date,
                    url=event.full_text.source,
                    doc_type="法规全文",
                    note=event.full_text.promulgation,
                ))

            rows.versions.append(VersionRow(
                id=version_id, law_id=law.id, version_label=event.label,
                event_type=event.type, event_date=event.date,
                effective_on=effective_on,
                status=_status(law, event.date, event.label, has_text,
                               effective_on, latest_full_date, today),
                change_note=event.summary, source_id=source_id,
                sort_no=index, has_full_text=1 if has_text else 0,
            ))

            if not has_text:
                continue
            sort_no = 0
            for c_index, chapter in enumerate(event.full_text.chapters, start=1):
                chapter_id = f"{version_id}#C{c_index:02d}"
                rows.chapters.append(ChapterRow(
                    id=chapter_id, version_id=version_id,
                    title=chapter.title, sort_no=c_index,
                ))
                for article in chapter.articles:
                    sort_no += 1
                    rows.articles.append(ArticleRow(
                        id=f"{version_id}#{article.no}",
                        version_id=version_id, chapter_id=chapter_id,
                        article_no=article.no, article_text=article.text,
                        source_id=source_id, sort_no=sort_no,
                    ))
    return rows


def article_index(rows: LawRows) -> Dict[Tuple[str, str], str]:
    """(version_id, article_no) → article_id，用于把案例条号引用落到库内条文。"""
    return {(a.version_id, a.article_no): a.id for a in rows.articles}
