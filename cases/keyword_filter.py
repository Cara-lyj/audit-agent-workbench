"""关键词滑窗碎片的**唯一**存在性过滤实现。

背景
----
中文长查询按滑窗切分会产生跨词边界的碎片，例如：

    「乐视网欺诈发行」 → 乐视网欺 / 视网欺诈 / 网欺诈发 / 欺诈发行
    「列出案例库里所有处罚案例」 → 列出案例 / 例库里所 / 库里所有 / 有处罚…

这些碎片在库里根本不存在。用它们做 LIKE 匹配会得到 0 行；
用它们做 AND 组合会把整条查询的结果清空（mode=empty）。

本模块提供**一个**实现，供两条调用链共用：
  1. `cases/query.py` 的检索打分路径（`CaseQuery._filter_nonexistent_fragments`）
  2. `agent/sql_flow.py` 的默认案例检索路径（`_build_sql` 生成 WHERE 条件）

此前两条路径各写一份、其中一条漏改，导致同一问题在检索侧已修、
在 SQL 草稿生成侧仍在发生。此处抽出共享实现，从根上消除口径分裂。
"""

from __future__ import annotations

from typing import Iterable, List, Sequence

# 案例字段中可能被检索命中的列
_CASE_MATCH_COLS = ("c.title", "c.case_summary", "c.scheme", "c.party", "c.audit_area")


def filter_existing_fragments(conn, words: Sequence[str],
                              limit: int = 500) -> List[str]:
    """只保留在案例字段里真的查得到的关键词片段。

    参数
    ----
    conn     : sqlite3 连接（只读）
    words    : 候选关键词片段
    limit    : 探测查询最多取多少行（仅用于判断"是否至少有一条命中"）

    语义
    ----
    - 若某个片段在 title/summary/scheme/party/audit_area 任一字段里 LIKE 命中，
      视为「真实存在」，保留；
    - 若**所有**片段都查不到（库里确实没有这类内容），原样返回全部片段，
      交由后续的兜底路径处理（宁可给出宽泛结果，也不返回空）；
    - 任何异常（表不存在、连接失效）都原样返回，不因探测失败影响主流程。
    """
    if not words or len(words) < 2:
        return list(words)
    try:
        conds, params = [], []
        for w in words:
            like = f"%{w}%"
            for col in _CASE_MATCH_COLS:
                conds.append(f"{col} LIKE ?")
                params.append(like)
        sql = ("SELECT c.id FROM case_record c WHERE " + " OR ".join(conds)
               + f" LIMIT {int(limit)}")
        rows = conn.execute(sql, params).fetchall()
    except Exception:  # noqa: BLE001 - 探测失败不应影响主流程
        return list(words)
    if not rows:
        return list(words)

    alive: List[str] = []
    for w in words:
        like = f"%{w}%"
        try:
            r = conn.execute(
                "SELECT 1 FROM case_record c WHERE "
                + " OR ".join(f"{col} LIKE ?" for col in _CASE_MATCH_COLS)
                + " LIMIT 1",
                tuple([like] * len(_CASE_MATCH_COLS))).fetchone()
        except Exception:  # noqa: BLE001
            r = None
        if r:
            alive.append(w)
    return alive or list(words)
