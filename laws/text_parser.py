"""法条原文解析器：把 Markdown 形式的法规全文解析为 Chapter/Article 列表。

支持的输入格式（维基文库/公开文本通用）：
    ## 第一章　总则
    **第一条**　为了……
    正文续行……

    ## 第二章　……
    **第二条**　……

Article 为 frozen dataclass，因此续行先缓存在字符串列表中，遇到新条号或章标题时再实例化。
"""
import re
from typing import List, Optional, Tuple

from .models import Article, Chapter, FullText

CHAPTER_RE = re.compile(r"^#{2,4}\s*(第[一二三四五六七八九十百]+[章节].*?)\s*$")
ARTICLE_RE = re.compile(r"^\*{0,2}(第[一二三四五六七八九十百千零〇]+条)\*{0,2}[\s\u3000]*(.*)$")
EDITOR_RE = re.compile(r"^\[\[编辑.*$")


def parse_full_text(raw: str, title: str, promulgation: str, effective: str,
                    source: str = "") -> Tuple[FullText, int]:
    """解析原文字符串，返回 (full_text, article_count)。"""
    chapters: List[Chapter] = []
    current: Optional[Chapter] = None
    current_no: Optional[str] = None
    current_lines: List[str] = []

    def flush_article() -> None:
        nonlocal current_no, current_lines
        if current is not None and current_no:
            current.articles.append(Article(
                no=current_no,
                text="\n".join(current_lines).strip(),
            ))
        current_no = None
        current_lines = []

    def flush_chapter() -> None:
        nonlocal current
        flush_article()
        if current is not None:
            chapters.append(current)
        current = None

    for line in raw.splitlines():
        line = line.strip()
        if not line or EDITOR_RE.match(line):
            continue
        if line.startswith("|") or line.startswith("![") or "姊妹计划" in line:
            continue

        chapter_match = CHAPTER_RE.match(line)
        if chapter_match:
            heading = chapter_match.group(1).strip()
            if ("节" in heading and current is not None
                    and not current.articles and current_no is None):
                # 「第X章」下的「第Y节」：并到章标题，避免出现空章
                current = Chapter(title=current.title + " · " + heading)
            else:
                flush_chapter()
                current = Chapter(title=heading)
            continue

        article_match = ARTICLE_RE.match(line)
        if article_match:
            flush_article()
            if current is None:
                current = Chapter(title="正文")
            current_no = article_match.group(1)
            current_lines = [article_match.group(2).strip()]
            continue

        if current_no:
            if line.startswith("本作品来自") or line.startswith("Public domain"):
                continue
            if line.startswith("【") and "编辑" in line:
                continue
            current_lines.append(line)

    flush_chapter()

    cleaned: List[Chapter] = []
    for chapter in chapters:
        articles: List[Article] = []
        for article in chapter.articles:
            text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", article.text)
            text = re.sub(r"\*+", "", text)
            articles.append(Article(no=article.no, text=text.strip()))
        cleaned.append(Chapter(
            title=re.sub(r"\*+", "", chapter.title).strip(),
            articles=articles,
        ))

    full_text = FullText(
        title=title,
        promulgation=promulgation,
        effective=effective,
        chapters=cleaned,
        source=source,
    )
    return full_text, sum(len(c.articles) for c in cleaned)
