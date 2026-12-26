"""审计后复盘对照视图（公司问题 + 当年法规 vs 现行法规 + 外部审计署同类案例）。

设计边界：
  1. 公司问题严格按会话绑定主体隔离，空主体返回空结果，不泄露其他主体；
  2. 「当年法规 / 现行法规」以内部库 law_version 的真实生效日期为准，
     按问题发生日期匹配当年有效版本，与 status='现行有效' 版本对照；
     两版相同时如实标注「当年与现行同为该版本」，不编造差异；
  3. 问题流水里的 applied_rule / current_rule / rule_evolution 是客户内部制度口径，
     与国家法律法规分栏展示，不混为一谈；
  4. 外部审计署案例实时检索、不入库，只做展示与链接溯源。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from db.config import connect

# 问题类型 → 相关国家法律 + 条文检索关键词
_TYPE_LAWS: Dict[str, Tuple[Tuple[str, Tuple[str, ...]], ...]] = {
    "超预算使用": (("L04", ("预算", "支出", "调整", "超预算")),
                 ("L01", ("财政收支", "预算执行", "审计"))),
    "无预算支出": (("L04", ("预算", "纳入预算", "支出", "未列入")),
                 ("L01", ("财政收支", "预算执行", "审计"))),
    "跨科目列支": (("L04", ("预算", "科目", "支出", "用途")),
                 ("L02", ("会计核算", "账簿", "会计科目"))),
    "重复报销": (("L02", ("原始凭证", "审核", "会计机构", "真实")),
               ("L04", ("支出", "预算", "监督"))),
}
_DEFAULT_LAWS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("L04", ("预算", "支出", "监督")),
    ("L01", ("财政收支", "审计", "预算执行")),
    ("L02", ("会计", "凭证", "审核")),
)


def _row(conn: Any, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
    conn.row_factory = None
    cur = conn.execute(sql, tuple(params))
    cols = [d[0] for d in cur.description]
    r = cur.fetchone()
    return dict(zip(cols, r)) if r else None


def _rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    conn.row_factory = None
    cur = conn.execute(sql, tuple(params))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def law_name(conn: Any, law_id: str) -> str:
    r = _row(conn, "SELECT name, short_name FROM law_registry WHERE id=?", (law_id,))
    return (r or {}).get("short_name") or (r or {}).get("name") or law_id


def effective_version(conn: Any, law_id: str, date_str: str) -> Optional[Dict[str, Any]]:
    """按发生日期取当时已施行的最新版本（effective_on 非空且 <= date_str）。"""
    d = (date_str or "")[:10]
    if not d:
        return None
    return _row(conn, """
        SELECT id, law_id, version_label, event_date, effective_on, status, change_note
        FROM law_version
        WHERE law_id=? AND effective_on<>'' AND effective_on<=?
        ORDER BY effective_on DESC LIMIT 1
    """, (law_id, d))


def current_version(conn: Any, law_id: str) -> Optional[Dict[str, Any]]:
    return _row(conn, """
        SELECT id, law_id, version_label, event_date, effective_on, status, change_note
        FROM law_version WHERE law_id=? AND status='现行有效'
        ORDER BY effective_on DESC LIMIT 1
    """, (law_id,))


def version_articles(conn: Any, version_id: str,
                     keywords: Sequence[str], limit: int = 2) -> List[Dict[str, str]]:
    """按关键词挑最相关的条文（不臆造，附条号与原文摘录）。"""
    arts = _rows(conn, """
        SELECT a.article_no, a.article_text
        FROM law_article a
        JOIN law_chapter ch ON a.chapter_id = ch.id
        WHERE ch.version_id = ?
    """, (version_id,))
    scored: List[Tuple[int, Dict[str, str]]] = []
    for a in arts:
        text = a.get("article_text") or ""
        hit = sum(1 for k in keywords if k and k in text)
        if hit:
            scored.append((hit, {
                "article_no": a.get("article_no") or "",
                "text": re.sub(r"\s+", " ", text)[:160],
            }))
    scored.sort(key=lambda x: (-x[0], len(x[1]["text"])))
    return [s[1] for s in scored[:limit]]


def statute_contrast(conn: Any, date_str: str, issue_type: str) -> List[Dict[str, Any]]:
    """同一部法的「当年有效版本」vs「现行有效版本」对照。"""
    laws = _TYPE_LAWS.get(issue_type, _DEFAULT_LAWS)
    out: List[Dict[str, Any]] = []
    for law_id, keywords in laws:
        past = effective_version(conn, law_id, date_str)
        now = current_version(conn, law_id)
        if not past and not now:
            continue
        same = bool(past and now and past["id"] == now["id"])
        out.append({
            "law_id": law_id,
            "law_name": law_name(conn, law_id),
            "same": same,
            "applied": {
                "version_label": (past or {}).get("version_label", "当年无已施行版本"),
                "effective_on": (past or {}).get("effective_on", ""),
                "status": (past or {}).get("status", ""),
                "change_note": (past or {}).get("change_note", ""),
                "articles": version_articles(conn, past["id"], keywords) if past else [],
            },
            "current": {
                "version_label": (now or {}).get("version_label", "无现行版本"),
                "effective_on": (now or {}).get("effective_on", ""),
                "status": (now or {}).get("status", ""),
                "change_note": (now or {}).get("change_note", ""),
                "articles": version_articles(conn, now["id"], keywords) if now else [],
            },
            "evolution": (now or {}).get("change_note") or
                         (past or {}).get("change_note") or "",
        })
    return out


def company_review(entity: str) -> Dict[str, Any]:
    """按主体返回问题清单、按「类型 × 年度」分组及当年/现行法规对照。

    为什么按年度再分一层：
        同一类问题在不同年份发生时，适用的法规版本可能已经不同（例如会计法
        2024 年修改、预算法 2018 年修正）。若把四年问题混在一组、只用最早日期
        去匹配「当年有效版本」，较晚年份的问题就会被套用错误的当年法规，
        恰好毁掉审计后复盘的意义。因此分组键是 (问题类型, 发生年度)，
        每组用该组问题自身的发生日期匹配当年版本，再与现行版本对照。
    """
    entity = (entity or "").strip()
    if not entity:
        return {"entity": "", "bound": False, "summary": {}, "groups": [],
                "note": "未绑定被审计主体，客户账不可用。"}
    client = connect("client", readonly=True)
    internal = connect("internal", readonly=True)
    try:
        rows = _rows(client, """
            SELECT i.id AS issue_id, i.issue_type, i.amount_yuan, i.period, i.status,
                   i.voucher_no, i.budget_no, i.description,
                   i.applied_rule, i.current_rule, i.rule_evolution,
                   u.entity_name, u.use_dept, u.biz_date, u.expense_account,
                   b.project_name, b.budget_account, b.amount_yuan AS budget_amount,
                   u.amount_yuan AS voucher_amount
            FROM issue_log i
            LEFT JOIN budget_usage u ON i.voucher_no = u.id
            LEFT JOIN budget_item  b ON i.budget_no  = b.id
            WHERE i.entity_name = ?
            ORDER BY i.period, i.issue_type, i.id
        """, (entity,))
        # 分组键：问题类型 + 发生年度
        groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for r in rows:
            year = (r.get("biz_date") or (r.get("period") or ""))[:4]
            groups.setdefault((r.get("issue_type") or "其他", year), []).append(r)

        out_groups: List[Dict[str, Any]] = []
        for (itype, year), items in sorted(
                groups.items(), key=lambda kv: (-len(kv[1]), kv[0][0], kv[0][1])):
            sample = items[0]
            dates = [x.get("biz_date") or (x.get("period") or "") + "-15" for x in items]
            dates = [d for d in dates if d]
            ref_date = min(dates) if dates else ""
            statutes = statute_contrast(internal, ref_date, itype)
            out_groups.append({
                "issue_type": itype,
                "year": year,
                "count": len(items),
                "amount": round(sum(float(x.get("amount_yuan") or 0) for x in items), 2),
                "periods": sorted({(x.get("period") or "") for x in items if x.get("period")}),
                "rule": {
                    "applied": sample.get("applied_rule") or "",
                    "current": sample.get("current_rule") or "",
                    "evolution": sample.get("rule_evolution") or "",
                },
                "statutes": statutes,
                "items": [{
                    "issue_id": x.get("issue_id"), "voucher_no": x.get("voucher_no"),
                    "budget_no": x.get("budget_no"), "period": x.get("period"),
                    "biz_date": x.get("biz_date"), "amount_yuan": x.get("amount_yuan"),
                    "status": x.get("status"), "use_dept": x.get("use_dept"),
                    "project_name": x.get("project_name"),
                    "expense_account": x.get("expense_account"),
                    "budget_account": x.get("budget_account"),
                    "budget_amount": x.get("budget_amount"),
                    "voucher_amount": x.get("voucher_amount"),
                    "description": x.get("description"),
                } for x in items],
            })

        by_year: Dict[str, Dict[str, Any]] = {}
        for g in out_groups:
            y = g["year"] or "未知"
            slot = by_year.setdefault(y, {"year": y, "count": 0, "amount": 0.0,
                                          "types": 0})
            slot["count"] += g["count"]
            slot["amount"] = round(slot["amount"] + g["amount"], 2)
            slot["types"] += 1

        return {
            "entity": entity,
            "bound": True,
            "summary": {
                "issue_count": len(rows),
                "total_amount": round(sum(float(x.get("amount_yuan") or 0) for x in rows), 2),
                "type_count": len({(r.get("issue_type") or "") for r in rows}),
                "group_count": len(out_groups),
                "year_count": len(by_year),
                "years": sorted(by_year.values(), key=lambda s: s["year"]),
                "status": {s: sum(1 for x in rows if x.get("status") == s)
                           for s in sorted({(x.get("status") or "") for x in rows})},
            },
            "groups": out_groups,
            "note": "公司问题来自客户库问题流水（本主体隔离）；国家法律法规当年/现行版本取自内部库真实版本按发生日期匹配，内部制度口径与国家法律分栏展示。",
        }
    finally:
        client.close()
        internal.close()
