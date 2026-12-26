"""案例条号引用 → 法规库条文的解析。

案例种子用一条自然语言串记录决定书里的条号引用，例如：
    "第六十三条、第六十五条、第六十六条 → 第一百九十三条第一款"
左边是当年适用版本的条款，右边是现行版本的对照条款（箭头分隔，可缺省）。

这里把它解析成结构化引用，并尽量落到法规库的 law_article 上：
    第六十三条            → article_no=第六三条, clause_no=''
    第六十八条第三款      → article_no=第六十八条, clause_no='第三款'
命中法规库原文时给出 article_id；引用的是非法律文件（如审计准则）时留空，
但仍保留条号原文，避免丢失事实。
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Tuple

# 条号：第X条（X 为中文数字或阿拉伯数字）
_ARTICLE_RE = re.compile(r"^(第[〇零一二三四五六七八九十百千两0-9]+条)(.*)$")
# 款/项：第三款、第四项、第一款第三项
_CLAUSE_RE = re.compile(r"^((?:第[〇零一二三四五六七八九十百千两0-9]+[款项])+)")


def split_sides(article_text: str) -> Tuple[str, str]:
    """按箭头拆成 (当年适用, 现行对照) 两段。"""
    if not article_text:
        return "", ""
    if "→" in article_text:
        left, right = article_text.split("→", 1)
        return left.strip(), right.strip()
    return article_text.strip(), ""


def parse_one(token: str) -> Tuple[str, str]:
    """把单个条号写法拆成 (条号, 款/项)。"""
    token = token.strip().rstrip("；;，,。")
    match = _ARTICLE_RE.match(token)
    if not match:
        return token, ""
    article_no, rest = match.group(1), match.group(2)
    clause_match = _CLAUSE_RE.match(rest)
    clause_no = clause_match.group(1) if clause_match else ""
    return article_no, clause_no


def parse_articles(article_text: str) -> List[Tuple[str, str, str]]:
    """展开条号串，返回 [(role, article_no, clause_no)]。

    role: 'applied' 当年适用版本；'current' 现行版本对照。
    """
    applied_text, current_text = split_sides(article_text)
    result: List[Tuple[str, str, str]] = []
    for role, part in (("applied", applied_text), ("current", current_text)):
        if not part:
            continue
        for token in part.split("、"):
            token = token.strip()
            if not token:
                continue
            article_no, clause_no = parse_one(token)
            if not article_no:
                continue
            result.append((role, article_no, clause_no))
    return result


def resolve_article_ids(
    refs: Iterable[Tuple[str, str, str]],
    applied_version_id: str,
    current_version_id: str,
    article_index: Dict[Tuple[str, str], str],
) -> List[Tuple[str, str, str, str]]:
    """给引用补上 article_id。

    article_index: (version_id, article_no) → article_id。
    当年条款在 applied_version_id 里找，现行条款在 current_version_id 里找；
    找不到时 article_id 留空（引用的是非法律文件或该版本未收录该条）。
    """
    resolved: List[Tuple[str, str, str, str]] = []
    for role, article_no, clause_no in refs:
        version_id = applied_version_id if role == "applied" else current_version_id
        article_id = ""
        if version_id:
            article_id = article_index.get((version_id, article_no), "")
        resolved.append((role, article_no, clause_no, article_id))
    return resolved


def find_article_id(version_id: str, article_no: str,
                    article_index: Dict[Tuple[str, str], str]) -> Optional[str]:
    """按版本与条号查法规库原文 ID。"""
    return article_index.get((version_id, article_no))
