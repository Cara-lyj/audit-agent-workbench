"""往期案例检索（内部案例库）与「当年法规 vs 现行法规」对照。

设计边界：
  1. 「往年的问题」来自内部案例库 case_record / case_violation / case_sanction，
     是**已经发生并被处罚过的真实往期案例**，不是模拟数据；
  2. 每个案例的定性依据直接取 case_violation.applied_version_id（当年适用版本）
     与 current_version_id（现行版本），条文原文从 law_article 按
     case_violation_article 的 article_id 精确取出，不做二次推测；
  3. 案例按问题类型做**加权语义匹配**：核心违规手法权重高、辅助词权重低；
     得分不足时如实说明「无同类往期案例」，不硬凑；
  4. 若调用方已经通过 SQL 命中了具体 case_id，则走精确匹配优先路径。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from db.config import connect

# 问题类型 → (核心关键词, 辅助关键词)
# 核心词命中表示案件性质直接同类；辅助词只做弱相关补充。
_TYPE_WEIGHTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "超预算使用": (("超预算", "超范围列支", "超标准列支", "扩大支出范围"),
                 ("支出", "费用", "预算", "列支", "资金占用")),
    "无预算支出": (("无预算", "未列入预算", "未纳入预算", "结存资金安排支出"),
                 ("支出", "费用", "预算", "资金占用", "挤占")),
    "跨科目列支": (("跨科目", "科目调剂", "直接列支费用", "计入固定资产", "会计核算"),
                 ("科目", "成本", "费用", "账簿", "会计资料")),
    "重复报销": (("重复支付", "重复报销", "重复申报", "虚列费用", "虚增费用"),
                ("报销", "费用", "支付", "关联方", "资金占用", "审核不严")),
}
_DEFAULT_WEIGHTS: Tuple[Tuple[str, ...], Tuple[str, ...]] = (
    ("虚增", "虚假", "关联方资金占用", "未勤勉尽责"),
    ("费用", "支出", "资金", "凭证", "审核"),
)

# 问题类型 → 内部案例库主题（case_topic）。主题命中说明案件性质同类，
# 即使关键词不同也能建立关联（例如预算执行类问题对应"审计未勤勉尽责"类案例）。
_TYPE_TOPICS: Dict[str, Tuple[str, ...]] = {
    "超预算使用": ("AUDIT", "EVIDENCE", "ASSET"),
    "无预算支出": ("AUDIT", "EVIDENCE", "RELATED"),
    "跨科目列支": ("ASSET", "AUDIT", "REVENUE"),
    "重复报销": ("REVENUE", "RELATED", "AUDIT"),
}
_DEFAULT_TOPICS: Tuple[str, ...] = ("AUDIT", "REVENUE", "ASSET")

# 最低得分：低于此值视为「无同类往期案例」
_MIN_SCORE = 2

# 匹配度分档（分值越高越贴近所问问题类型）：
#   同类问题   —— 案例本身就是该问题类型的历史审计问题，性质完全一致
#   近似问题   —— 核心违规手法命中，但问题类型不同
#   同类责任   —— 仅主题/案件性质命中（他司公开判例），只作参考
_RANK_SAME = "same"        # 同类问题（私有案例，类型完全一致）
_RANK_CLOSE = "close"      # 近似问题
_RANK_REF = "reference"    # 参考类（他司公开判例）


def _rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    conn.row_factory = None
    cur = conn.execute(sql, tuple(params))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _row(conn: Any, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
    r = _rows(conn, sql, params)
    return r[0] if r else None


def _score(blob: str, core: Sequence[str], weak: Sequence[str]) -> Tuple[int, List[str]]:
    score = 0
    hits: List[str] = []
    for kw in core:
        if kw and kw in blob:
            score += 3
            hits.append(kw)
    for kw in weak:
        if kw and kw in blob:
            score += 1
            hits.append(kw)
    return score, hits


def _topics_of(conn: Any, case_id: str) -> List[str]:
    return [r["name"] for r in _rows(conn, """
        SELECT t.name FROM case_topic ct JOIN topic_registry t ON t.id=ct.topic_id
        WHERE ct.case_id=? ORDER BY t.name
    """, (case_id,))]


def _topic_ids(conn: Any, case_id: str) -> List[str]:
    return [r["topic_id"] for r in _rows(conn, """
        SELECT topic_id FROM case_topic WHERE case_id=?
    """, (case_id,))]


def _relevance(score: int, topic_hit: bool, core_hit: bool) -> str:
    """相关性分级，如实标注，不夸大。

    strong   —— 核心违规手法直接命中，案件性质同类
    related  —— 主题或案件性质命中，属同类审计责任但非同一违规手法
    similar  —— 仅关键词弱相关，供对照参考
    """
    if core_hit:
        return "strong"
    if topic_hit:
        return "related"
    return "similar"


def _case_issue_type(row: Dict[str, Any]) -> str:
    """从案例的审计领域字段里取结构化的问题类型标记。

    私有往期案例在 audit_area 末尾写「问题类型:XXX」，据此做同类问题精确匹配；
    公开判例没有这个标记，返回空串。
    """
    area = str((row or {}).get("audit_area") or "")
    # 分隔符为全角竖线｜（种子数据里与其他字段的写法一致）
    for part in re.split(r"[|｜]", area):
        part = part.strip()
        if part.startswith("问题类型:"):
            return part.split(":", 1)[1].strip()
    return ""


def _version_info(conn: Any, version_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not version_id:
        return None
    return _row(conn, """
        SELECT id, law_id, version_label, event_date, effective_on, status, change_note
        FROM law_version WHERE id=?
    """, (version_id,))


def _law_name(conn: Any, law_id: str) -> str:
    r = _row(conn, "SELECT name, short_name FROM law_registry WHERE id=?", (law_id,))
    return (r or {}).get("short_name") or (r or {}).get("name") or law_id


def _article_text(conn: Any, article_id: str) -> str:
    r = _row(conn, "SELECT article_no, article_text FROM law_article WHERE id=?", (article_id,))
    if not r:
        return ""
    txt = re.sub(r"\s+", " ", r.get("article_text") or "").strip()
    return txt[:220]


_CLAUSE_RE = re.compile(r"(第[一二三四五六七八九十百零]+款)$")
_ARTICLE_RE = re.compile(r"^(第[一二三四五六七八九十百零]+条)")


def _split_article_nos(text: str) -> List[str]:
    """从 '第六十三条、第六十五条 → 第一百九十三条第一款' 中拆出条号列表。

    只保留「第X条」形式，款/项等细分后缀剥离。
    """
    out: List[str] = []
    for raw in re.split(r"[、,，;；]", text or ""):
        s = raw.strip().replace(" ", "")
        if not s:
            continue
        m = _ARTICLE_RE.match(s)
        if not m:
            continue
        out.append(m.group(1))
    return out


def _backfill_current_articles(conn: Any, current_version_id: Optional[str],
                                article_no: str) -> List[Dict[str, str]]:
    """现行侧未登记条文时，用 case_violation.article_no 里的「→ 现行条号」回查原文。

    只按 law_article.id（版本号#条号）精确命中，查不到就不编造。
    """
    if not current_version_id or not article_no or "→" not in article_no:
        return []
    right = article_no.split("→", 1)[1]
    out: List[Dict[str, str]] = []
    for no in _split_article_nos(right):
        r = _row(conn, "SELECT article_no, article_text FROM law_article WHERE id=?",
                 (f"{current_version_id}#{no}",))
        if not r:
            continue
        out.append({
            "article_no": no,
            "text": re.sub(r"\s+", " ", r.get("article_text") or "").strip()[:220],
        })
    return out


def _violations(conn: Any, case_id: str) -> List[Dict[str, Any]]:
    """取案例的违法定性：当年适用版本 vs 现行版本 + 条文原文。"""
    out: List[Dict[str, Any]] = []
    rows = _rows(conn, """
        SELECT id, law_id, applied_version_id, current_version_id, article_no,
               conduct, legal_finding, evolution_note, current_note
        FROM case_violation WHERE case_id=? ORDER BY seq
    """, (case_id,))
    for v in rows:
        arts = _rows(conn, """
            SELECT role, article_no, clause_no, article_id
            FROM case_violation_article WHERE violation_id=? ORDER BY seq
        """, (v["id"],))
        applied_articles: List[Dict[str, str]] = []
        current_articles: List[Dict[str, str]] = []
        for a in arts:
            text = _article_text(conn, a["article_id"])
            item = {
                "article_no": (a.get("article_no") or "") +
                              (("" if not a.get("clause_no") else " " + a["clause_no"]) or ""),
                "text": text,
            }
            if a.get("role") == "applied":
                applied_articles.append(item)
            elif a.get("role") == "current":
                current_articles.append(item)
        applied_v = _version_info(conn, v.get("applied_version_id"))
        current_v = _version_info(conn, v.get("current_version_id"))
        if not current_articles and current_v:
            current_articles = _backfill_current_articles(
                conn, current_v.get("id"), v.get("article_no") or "")
        out.append({
            "law_id": v.get("law_id"),
            "law_name": _law_name(conn, v.get("law_id") or ""),
            "article_no": v.get("article_no") or "",
            "conduct": v.get("conduct") or "",
            "legal_finding": v.get("legal_finding") or "",
            "evolution_note": v.get("evolution_note") or "",
            "current_note": v.get("current_note") or "",
            "same": bool(applied_v and current_v and applied_v["id"] == current_v["id"]),
            "applied": {
                "version_label": (applied_v or {}).get("version_label", "当年无对应版本"),
                "effective_on": (applied_v or {}).get("effective_on", ""),
                "status": (applied_v or {}).get("status", ""),
                "change_note": (applied_v or {}).get("change_note", ""),
                "articles": applied_articles,
            },
            "current": {
                "version_label": (current_v or {}).get("version_label", "现行无对应版本"),
                "effective_on": (current_v or {}).get("effective_on", ""),
                "status": (current_v or {}).get("status", ""),
                "change_note": (current_v or {}).get("change_note", ""),
                "articles": current_articles,
            },
        })
    return out


def _sanctions(conn: Any, case_id: str) -> List[Dict[str, Any]]:
    return _rows(conn, """
        SELECT subject, action, amount, legal_basis
        FROM case_sanction WHERE case_id=? ORDER BY seq
    """, (case_id,))


def _visible(row: Dict[str, Any], owner_entity: str) -> bool:
    """案例可见性判定：公开案例人人可见，私有案例只对本主体可见。

    与 cases/query.py::_owner_clause 保持同一套语义：
        owner_entity 为空  → 公开参考案例，跨主体可见
        owner_entity 非空  → 该主体的私有历史审计问题，只有绑定的被审计主体
                             等于此值时才可见；未绑定主体时不可见。
    """
    owner = str((row or {}).get("owner_entity") or "").strip()
    if not owner:
        return True
    if not owner_entity:
        return False
    return owner == owner_entity


def _case_brief(conn: Any, case_id: str) -> Optional[Dict[str, Any]]:
    c = _row(conn, """
        SELECT id, title, party, authority, decision_no, decision_date, period,
               audit_area, risk_level, case_summary, scheme, amount_text, verdict,
               reviewer_note, era, violating_company, owner_entity
        FROM case_record WHERE id=?
    """, (case_id,))
    if not c:
        return None
    c["violations"] = _violations(conn, case_id)
    c["sanctions"] = _sanctions(conn, case_id)
    c["topics"] = [r["name"] for r in _rows(conn, """
        SELECT t.name FROM case_topic ct JOIN topic_registry t ON t.id=ct.topic_id
        WHERE ct.case_id=? ORDER BY t.name
    """, (case_id,))]
    c["case_summary"] = re.sub(r"\s+", " ", c.get("case_summary") or "")[:400]
    c["scheme"] = re.sub(r"\s+", " ", c.get("scheme") or "")[:400]
    return c


def history_cases(issue_type: str = "", case_ids: Optional[Iterable[str]] = None,
                  limit: int = 3, owner_entity: str = "") -> Dict[str, Any]:
    """返回往期案例列表。

    case_ids 非空时走精确路径（SQL 已命中的案例）；否则按 issue_type 语义匹配。

    owner_entity 是会话绑定的被审计主体，用于**主体隔离**：
        案例库中 owner_entity 为空的公开参考案例跨主体可见；
        owner_entity 等于本主体的私有案例只对本主体可见；
        其他主体的私有案例一律不得出现（A 公司看不到 B 公司的问题）。
        未绑定主体时只返回公开案例，避免把某家客户的私有历史问题散给未授权会话。
    """
    conn = connect("internal", readonly=True)
    try:
        matched: List[Dict[str, Any]] = []
        mode = ""
        if case_ids:
            mode = "按 SQL 命中的案例精确匹配"
            for cid in list(case_ids)[:max(limit, 1)]:
                b = _case_brief(conn, cid)
                if not b:
                    continue
                if not _visible(b, owner_entity):
                    continue  # 越权案例按"不存在"处理，不泄露他司内容
                b["match_score"] = None
                b["match_hits"] = []
                b["scope"] = "private" if (b.get("owner_entity") or "") else "public"
                matched.append(b)
        else:
            mode = "按问题类型语义匹配内部案例库"
            core, weak = _TYPE_WEIGHTS.get(issue_type, _DEFAULT_WEIGHTS)
            want_topics = set(_TYPE_TOPICS.get(issue_type, _DEFAULT_TOPICS))
            rows = _rows(conn, """
                SELECT id, title, party, decision_date, period, audit_area,
                       case_summary, scheme, verdict, amount_text, owner_entity
                FROM case_record
            """)
            # (排序键, 得分, 命中词, 原始行)
            # 排序键第一项是匹配档位：同类问题(same) > 近似问题(close) > 参考类(reference)。
            # 主体自己的历史问题天然是"同类问题"，他司公开判例只能是参考类。
            scored: List[Tuple[Tuple[int, int, str], int, List[str], Dict[str, Any]]] = []
            for r in rows:
                if not _visible(r, owner_entity):
                    continue
                blob = " ".join(str(r.get(k) or "") for k in
                                ("title", "case_summary", "scheme", "audit_area", "verdict"))
                s, hits = _score(blob, core, weak)
                topic_hit = bool(want_topics & set(_topic_ids(conn, r["id"])))
                core_hit = any(k in core and k in blob for k in core)
                if topic_hit:
                    s += 2
                    hits = hits + ["主题关联"]
                if s < _MIN_SCORE:
                    continue
                same_type = bool(issue_type) and _case_issue_type(r) == issue_type
                is_private = bool((r.get("owner_entity") or "").strip())
                if same_type:
                    rank = _RANK_SAME
                    s += 100          # 同类问题压倒性优先
                elif is_private:
                    rank = _RANK_CLOSE
                    s += 10           # 本主体其他类型的历史问题次之
                else:
                    rank = _RANK_REF
                scored.append(((0 if rank == _RANK_SAME else (1 if rank == _RANK_CLOSE else 2),
                                -s, _neg_date(r.get("decision_date"))), s, hits, r))
            # 先按匹配档位，再按得分降序，同分按处罚时间倒序（越近越有参考价值）
            scored.sort(key=lambda x: x[0])
            for _key, s, hits, r in scored[:limit]:
                b = _case_brief(conn, r["id"])
                if b:
                    b["match_score"] = s
                    b["match_hits"] = sorted(set(hits))
                    b["relevance"] = _relevance(
                        s, "主题关联" in hits, any(k in core for k in hits))
                    b["scope"] = "private" if (b.get("owner_entity") or "") else "public"
                    b["rank"] = (_RANK_SAME if (issue_type and
                                                _case_issue_type(r) == issue_type)
                                 else (_RANK_CLOSE if b["scope"] == "private"
                                       else _RANK_REF))
                    b["issue_type"] = _case_issue_type(r)
                    matched.append(b)

        # 主推一条：同类问题优先，其次得分最高者。前端只把它展开成主卡片，
        # 其余折叠，避免"匹配度最高"被一堆弱相关案例淹没。
        best = next((c for c in matched if c.get("rank") == _RANK_SAME), None)
        if best is None and matched:
            best = matched[0]
        return {
            "issue_type": issue_type,
            "mode": mode,
            "count": len(matched),
            "owner_entity": owner_entity,
            "best_id": (best or {}).get("id", ""),
            "best_rank": (best or {}).get("rank", ""),
            "cases": matched,
            "note": ("往期案例取自内部案例库。主体自己的历史审计问题按「同类问题」"
                     "优先呈现（定性依据为问题发生当年有效的法规版本，与现行版本"
                     "逐条对照）；他司公开判例仅作参考类附列，不作为本主体的问题。"),
        }
    finally:
        conn.close()


def _neg_date(date_str: Optional[str]) -> str:
    """把日期转成可降序排序的字符串（空值排最后）。"""
    d = (date_str or "").strip()
    return d if d else "0000-00-00"
