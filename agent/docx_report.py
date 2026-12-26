"""把一次 Agent 问答导出为 Word（.docx）报告——零第三方依赖。

用标准库 zipfile 直接写 OOXML（Word 2007+ 的 .docx 就是若干 XML 打成的 zip）。
不装 python-docx：本地服务应开箱即用，不引入运行时依赖。

导出内容固定为：问题、回答、工具调用与 SQL、证据链、边界声明。
数字与结论全部来自 AgentAnswer，本模块不重新计算、不改写。
"""

from __future__ import annotations

import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from xml.sax.saxutils import escape


def _p(text: str, *, style: str = "", bold: bool = False) -> str:
    """一个段落。保留换行（转成 <w:br/>），粗体可选。"""
    parts = str(text or "").split("\n")
    runs = []
    for i, part in enumerate(parts):
        if i:
            runs.append("<w:r><w:br/></w:r>")
        if part:
            rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
            runs.append(f"<w:r>{rpr}<w:t xml:space='preserve'>{escape(part)}</w:t></w:r>")
    ppr = f"<w:pPr><w:pStyle w:val='{style}'/></w:pPr>" if style else ""
    return f"<w:p>{ppr}{''.join(runs)}</w:p>"


def _heading(text: str, level: int = 1) -> str:
    return _p(text, style=f"Heading{level}", bold=True)


def build_docx(answer: Dict[str, Any], scope_owner: str = "") -> bytes:
    """由 AgentAnswer.to_dict() 生成 .docx 字节。

    scope_owner 由服务端从会话绑定主体注入（前端不可伪造），用于报告首页
    写明数据隔离范围：绑定主体=客户版，只含公开案例+本主体案例；未绑定=
    内部审计视角，显著标注"仅供内部、不得对外"。
    """
    body: List[str] = []
    body.append(_p("内审工作台 · 审计复盘检索报告", style="Title", bold=True))
    body.append(_p("用途：审计结束后的复盘 / 质量复核 / 监管追责——以当时适用口径评价过去的处理，"
                   "避免用现行标准倒推（后见偏差）。"))
    body.append(_p(f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"))
    if scope_owner:
        body.append(_p(
            f"数据范围：已按被审计主体「{scope_owner}」隔离——"
            "本报告仅含公开案例与该主体的往期案例，不含其他主体私有案例。",
            bold=True))
    else:
        body.append(_p(
            "【内部审计视角 · 仅供内部参考，不得对外提供】"
            "本次检索未绑定被审计主体，结果可能跨多个主体；"
            "对外报告须绑定主体后重新检索导出。", bold=True))
    body.append(_p("本报告仅基于本地结构化库的检索结果，不构成审计定性；"
                   "各结论对应的适用版本以文中「口径依据」一节列出的当年版为准。"))

    body.append(_heading("一、问题", 1))
    body.append(_p(answer.get("question", "")))

    meta = []
    if answer.get("intent"):
        meta.append(f"检索意图：{answer['intent']}")
    if answer.get("detected_cases"):
        meta.append("识别案例：" + "、".join(answer["detected_cases"]))
    if answer.get("detected_laws"):
        meta.append("识别法规：" + "、".join(answer["detected_laws"]))
    if answer.get("matched_cases"):
        meta.append("SQL 匹配案例：" + "、".join(answer["matched_cases"]))
    if answer.get("matched_laws"):
        meta.append("SQL 匹配法规：" + "、".join(answer["matched_laws"]))
    meta.append(f"证据：{len(answer.get('evidence', []))} 条｜"
                f"{'已核实' if answer.get('verified') else '未完全核实'}")
    if meta:
        body.append(_p("　".join(meta)))

    # 用户确认的 SQL 与结果表（SQL 优先流程的核心证据）
    if answer.get("sql"):
        body.append(_heading("二、草稿 SQL、编辑说明与执行结果", 1))
        draft_sql = str(answer.get("draft_sql", ""))
        if draft_sql:
            body.append(_p("系统生成的草稿 SQL：", bold=True))
            for line in draft_sql.splitlines():
                body.append(_p("   " + line))
            note = str(answer.get("edit_note", ""))
            body.append(_p("人工编辑说明：" + (note if note else "未修改，按原草稿执行。"),
                           bold=bool(note)))
        body.append(_p("实际执行 SQL：", bold=True))
        for line in str(answer["sql"]).splitlines():
            body.append(_p("   " + line))
        cols = answer.get("columns") or []
        rows = answer.get("rows") or []
        if cols and rows:
            body.append(_p(f"结果（共 {answer.get('count', len(rows))} 行，展示前 20 行）：", bold=True))
            body.append(_p("   " + " | ".join(str(c) for c in cols)))
            for row in rows[:20]:
                if isinstance(row, dict):
                    body.append(_p("   " + " | ".join(
                        str(row.get(c, ""))[:60] for c in cols)))
        body.append(_p(""))

    body.append(_heading("三、检索结论", 1))
    body.append(_p(answer.get("answer", "")))

    limitations = answer.get("limitations") or []
    if limitations:
        body.append(_heading("四、检索限制", 1))
        for item in limitations:
            body.append(_p("· " + item))

    # 审计后复盘三块：公司目前的问题 / 往年的问题 / 外部网络案例
    review = answer.get("review") or {}
    if review:
        body.extend(_review_sections(review))

    calls = answer.get("tool_calls") or []
    body.append(_heading("五、工具调用与 SQL（可复核）", 1))
    if not calls:
        body.append(_p("（本次无工具调用）"))
    for i, c in enumerate(calls, 1):
        body.append(_p(f"{i}. {c.get('tool', '')}　状态：{'成功' if c.get('ok') else '失败'}", bold=True))
        if c.get("args"):
            body.append(_p("   参数：" + str(c["args"])))
        sql = c.get("sql") or ""
        if sql:
            body.append(_p("   执行 SQL：", bold=True))
            for line in sql.splitlines():
                body.append(_p("     " + line))

    evidence = answer.get("evidence") or []
    body.append(_heading("六、证据链", 1))
    if not evidence:
        body.append(_p("（无可挂接证据）"))
    for e in evidence[:30]:
        line = f"[{e.get('kind', '')}] {e.get('ref_id', '')}｜{e.get('detail', '')}"
        body.append(_p("· " + line))
        if e.get("url"):
            body.append(_p("  出处：" + e["url"]))

    # 口径依据：本次 SQL 命中的表/字段用途（Observer 语义检索结果）
    semantics = answer.get("semantics") or []
    if semantics:
        body.append(_heading("七、口径依据（本次 SQL 命中的口径）", 1))
        body.append(_p("下列表/字段由语义检索按问题命中，是本次查询选取口径的依据；"
                       "如业务口径不一致，可在对话框编辑 SQL 后重查。"))
        for h in semantics:
            head = f"· {h.get('name', '')}（{h.get('account', '')}）｜用途：{h.get('use', '')}"
            body.append(_p(head, bold=True))
            cols = h.get("matched_columns") or []
            if cols:
                body.append(_p("  相关字段：" + "、".join(str(c) for c in cols[:8])))
            why = h.get("why", "")
            if why:
                body.append(_p("  命中原因：" + str(why)))

    # 操作轨迹：同一 trace_id 下 ask/draft → execute → export 的完整留痕
    audit_trace = answer.get("audit_trace") or []
    body.append(_heading("八、操作轨迹（可回溯）", 1))
    tid = str(answer.get("trace_id", ""))
    body.append(_p(f"链路 ID：{tid or '（未提供）'}"))
    if not audit_trace:
        body.append(_p("（本次无可回溯的审计留痕）"))
    for ev in audit_trace:
        action = ev.get("action", "")
        ts = ev.get("ts", "")
        note = ev.get("edit_note", "")
        detail = ev.get("detail", "")
        line = f"· [{ts}] {action}"
        if note:
            line += f"｜{note}"
        elif detail:
            line += f"｜{str(detail)[:80]}"
        body.append(_p(line))

    body.append(_heading("九、边界声明", 1))
    body.append(_p(answer.get("boundary", "")))

    document_xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
        "<w:body>" + "".join(body) +
        "<w:sectPr><w:pgSz w:w='11906' w:h='16838'/>"
        "<w:pgMar w:top='1440' w:right='1440' w:bottom='1440' w:left='1440' "
        "w:header='720' w:footer='720' w:gutter='0'/></w:sectPr>"
        "</w:body></w:document>"
    )

    styles_xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<w:styles xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
        "<w:docDefaults><w:rPrDefault><w:rPr>"
        "<w:rFonts w:ascii='Calibri' w:hAnsi='Calibri' w:eastAsia='SimSun'/>"
        "<w:sz w:val='21'/></w:rPr></w:rPrDefault></w:docDefaults>"
        "<w:style w:type='paragraph' w:styleId='Title'><w:name w:val='Title'/><w:rPr><w:b/>"
        "<w:sz w:val='36'/></w:rPr></w:style>"
        "<w:style w:type='paragraph' w:styleId='Heading1'><w:name w:val='heading 1'/><w:rPr><w:b/>"
        "<w:sz w:val='28'/></w:rPr></w:style>"
        "</w:styles>"
    )

    content_types = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
        "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
        "<Default Extension='xml' ContentType='application/xml'/>"
        "<Override PartName='/word/document.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'/>"
        "<Override PartName='/word/styles.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml'/>"
        "</Types>"
    )

    rels = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
        "<Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument' Target='word/document.xml'/>"
        "</Relationships>"
    )

    doc_rels = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
        "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
        "<Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles' Target='styles.xml'/>"
        "</Relationships>"
    )

    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document_xml)
        z.writestr("word/styles.xml", styles_xml)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
    return buf.getvalue()


# ---- 审计后复盘三块（公司问题 / 往期案例 / 外部案例）----

_REL_LABEL = {"strong": "同类违规手法", "related": "同类审计责任", "similar": "语义相近"}

# 匹配度档位：同类问题 > 本主体其他类型 > 他司公开案例（仅参考）
_RANK_LABEL = {
    "same": "同类问题（匹配度最高）",
    "close": "本主体其他类型",
    "reference": "他司公开案例（仅参考）",
}
_SCOPE_LABEL = {
    "private": "本主体历史审计问题",
    "public": "他司公开案例",
}


def _statute_pair(body: List[str], st: Dict[str, Any]) -> None:
    """一组「当年有效法规 vs 现行有效法规」对照。

    当年版本与现行版本一致时双栏逐字相同，是 100% 冗余（全库 43.5% 的违规
    引用属此类），折叠为单栏；版本真变了才展开 —— 实测版本差异引用中
    条号移动率 100%，对照必带新信息。
    """
    body.append(_p("%s（%s）" % (st.get("law_name", ""), st.get("law_id", "")), bold=True))
    if st.get("same"):
        body.append(_p("当年与现行同为该版本（该期间未修订）"))
        v = st.get("applied") or {}
        head = "适用法规：%s" % v.get("version_label", "")
        if v.get("effective_on"):
            head += "（%s 施行）" % v["effective_on"]
        body.append(_p(head, bold=True))
        arts = v.get("articles") or []
        if not arts:
            body.append(_p("   （未登记该版本条文原文）"))
        for a in arts:
            body.append(_p("   %s　%s" % (a.get("article_no", ""), a.get("text", ""))))
        return
    for key, label in (("applied", "当年有效法规"), ("current", "现行有效法规")):
        v = st.get(key) or {}
        head = "%s：%s" % (label, v.get("version_label", ""))
        if v.get("effective_on"):
            head += "（%s 施行）" % v["effective_on"]
        body.append(_p(head, bold=True))
        arts = v.get("articles") or []
        if not arts:
            body.append(_p("   （未登记该版本条文原文）"))
        for a in arts:
            body.append(_p("   %s　%s" % (a.get("article_no", ""), a.get("text", ""))))


def _history_case_block(body: List[str], c: Dict[str, Any], *, is_best: bool) -> None:
    """渲染一条往期案例。is_best=True 时标注「匹配度最高 · 同类问题」。"""
    rank = c.get("rank", "")
    scope = c.get("scope", "")
    tag = _RANK_LABEL.get(rank, "")
    if scope:
        tag = "%s（%s）" % (tag, _SCOPE_LABEL.get(scope, scope))
    title = c.get("title", "")
    head = "· %s（%s）" % (title, c.get("id", ""))
    if is_best:
        head += "　【匹配度最高】"
    body.append(_p(head, bold=True))
    if tag:
        body.append(_p("   匹配度：%s" % tag))
    body.append(_p(
        "   %s｜%s｜%s｜%s｜期间 %s" % (
            c.get("party", ""), c.get("authority", ""), c.get("decision_no", ""),
            c.get("decision_date", ""), c.get("period", ""))))
    rel = _REL_LABEL.get(c.get("relevance", ""), "语义相近")
    hits = c.get("match_hits") or []
    body.append(_p("   相关性：%s%s" % (
        rel, ("（命中：%s）" % "、".join(hits)) if hits else "")))
    if c.get("issue_type"):
        body.append(_p("   所属问题类型：%s" % c["issue_type"]))
    if c.get("case_summary"):
        body.append(_p("   案情：" + c["case_summary"]))
    if c.get("scheme"):
        body.append(_p("   违规手法：" + str(c["scheme"])))
    if c.get("verdict"):
        body.append(_p("   处理结果：" + c["verdict"]))
    for s in c.get("sanctions") or []:
        body.append(_p("   处罚：%s %s %s" % (
            s.get("subject", ""), s.get("action", ""), s.get("amount", ""))))
    for v in c.get("violations") or []:
        body.append(_p(
            "   定性依据：%s — %s" % (v.get("conduct", ""), v.get("legal_finding", "")),
            bold=True))
        _statute_pair(body, v)
        if v.get("evolution_note"):
            body.append(_p("   口径演变：" + v["evolution_note"]))


def _review_sections(review: Dict[str, Any]) -> List[str]:
    """把三块复盘渲染成报告章节。数据全部来自 review，不在文档层重新计算。"""
    body: List[str] = []
    company = review.get("company") or {}
    history = review.get("history") or {}
    external = review.get("external") or {}

    body.append(_heading("四、审计后复盘三块对照", 1))

    body.append(_heading("（一）我司目前的问题", 2))
    if not company.get("bound"):
        body.append(_p("未绑定被审计主体，客户账不可用，本节无数据。"))
    else:
        s = company.get("summary") or {}
        body.append(_p(
            "被审计主体：%s｜问题合计 %d 条，%s 元，共 %d 类。" % (
                company.get("entity", ""), s.get("issue_count", 0),
                format(float(s.get("total_amount", 0)), ",.2f"), s.get("type_count", 0)),
            bold=True))
        for g in company.get("groups") or []:
            body.append(_p(
                "· %s：%d 条，%s 元，期间 %s" % (
                    g.get("issue_type", ""), g.get("count", 0),
                    format(float(g.get("amount", 0)), ",.2f"),
                    " / ".join(g.get("periods") or [])), bold=True))
            rule = g.get("rule") or {}
            body.append(_p("   当年适用口径：%s" % rule.get("applied", "")))
            body.append(_p("   现行口径：%s" % rule.get("current", "")))
            if rule.get("evolution"):
                body.append(_p("   演变：%s" % rule["evolution"]))
            for st in g.get("statutes") or []:
                body.append(_p("   当年法规 vs 现在法规：%s" % st.get("law_name", "")))
                _statute_pair(body, st)
            for it in g.get("items") or []:
                body.append(_p(
                    "   - %s｜%s｜凭证 %s｜预算 %s｜%s 元｜%s｜%s" % (
                        it.get("issue_id", ""), it.get("period", ""),
                        it.get("voucher_no", ""), it.get("budget_no", ""),
                        format(float(it.get("amount_yuan", 0)), ",.2f"),
                        it.get("status", ""), it.get("use_dept", ""))))

    body.append(_heading("（二）往年的问题（内部案例库往期案例 · 本主体历史问题按匹配度聚焦）", 2))
    owner = history.get("owner_entity") or ""
    if owner:
        body.append(_p(
            "数据隔离：仅展示被审计主体「%s」自己的历史审计问题；"
            "其他主体的私有往期案例不在本报告内。" % owner, bold=True))
    else:
        body.append(_p(
            "本次未绑定被审计主体，下列为公开参考判例（不含任何主体的私有往期案例）。",
            bold=True))
    body.append(_p("匹配方式：%s" % history.get("mode", "")))
    if history.get("note"):
        body.append(_p("口径说明：%s" % history["note"]))

    by_type = history.get("by_type") or {}
    if by_type:
        # 按问题类型分组：每组只主推「匹配度最高」的一条，其余降级简列。
        for itype, res in by_type.items():
            cs = res.get("cases") or []
            if not cs:
                continue
            best = cs[0]
            body.append(_p(
                "· %s ｜ 匹配度最高：%s" % (
                    itype, _RANK_LABEL.get(best.get("rank", ""), "语义相近")),
                bold=True))
            _history_case_block(body, best, is_best=True)
            rest = cs[1:]
            if rest:
                body.append(_p("   其余匹配项（按匹配度降序，供参考）："))
                for c in rest:
                    body.append(_p("     - %s｜%s｜%s" % (
                        c.get("id", ""), c.get("title", ""),
                        _RANK_LABEL.get(c.get("rank", ""), "语义相近"))))
    else:
        # 精确命中路径（SQL 已锁定案例）：无分组，直接按顺序渲染。
        cs = history.get("cases") or []
        if not cs:
            body.append(_p("未匹配到往期案例。"))
        for c in cs:
            _history_case_block(body, c, is_best=False)

    body.append(_heading("（三）外部网络案例检索（审计署公开案例，不入库）", 2))
    for itype, ext in (external or {}).items():
        body.append(_p("· %s" % itype, bold=True))
        body.append(_p("   检索方式：" + ("实时联网命中官网页面"
                             if ext.get("live_ok") else "官网实时页暂不可用，用已核验公开摘录")))
        for cs in (ext.get("cases") or [])[:3]:
            body.append(_p("   %s｜%s｜%s" % (
                cs.get("title", ""), cs.get("published", cs.get("year", "")),
                cs.get("unit", ""))))
            body.append(_p("   " + str(cs.get("quote", ""))))
            body.append(_p("   审计署原文：" + str(cs.get("url", ""))))
            for st in (cs.get("statutes") or [])[:2]:
                body.append(_p("   该外部案例的当年法规 vs 现在法规："))
                _statute_pair(body, st)
    if not external:
        body.append(_p("（无外部检索结果）"))
    return body

def safe_filename(question: str) -> str:
    base = re.sub(r"[^\w\u4e00-\u9fff]+", "_", (question or "检索报告").strip())[:24]
    return f"{base or '检索报告'}.docx"
