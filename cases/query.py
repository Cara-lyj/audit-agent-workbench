"""审计案例库查询引擎。

所有查询只读 SQLite；按问题查库使用 FTS5 全文索引，
并对中文短语查询做降级处理（拆字后逐词 AND 检索）。
"""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from cases.keyword_filter import filter_existing_fragments  # noqa: E402
from db.config import db_path as _db_path, connect_path as _connect  # noqa: E402
from db import dialect as _dialect  # noqa: E402

DB_PATH = _db_path("internal")

MAX_HITS = 50
STOP_CHARS = set("的了和与及在是对为以本该此其从到将把被并或者一个年案什么怎么哪些用了哪这部变成怎样的吗呢请帮我查一下说明")
STOP_WORDS = {"案例", "问题", "法规", "审计", "现金", "资金", "公司", "年度", "处罚", "条款", "规定", "什么", "怎么", "哪些", "当年", "现在"}


class CaseQuery:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = str(db_path)
        # 统一走连接工厂：生产库按账户驱动，测试临时库走 SQLite 直连
        self.conn = _connect(self.db_path, readonly=True)
        # 最近一次可复核 SQL（检索透明化用；只记录，不改变查询行为）
        self.last_sql: str = ""

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _rows(rows) -> List[Dict[str, Any]]:
        return [dict(r) for r in rows]

    def _has_owner_column(self) -> bool:
        """旧库可能未迁移 owner_entity 列；没有就跳过主体过滤，避免查不存在的列。"""
        return "owner_entity" in {r[1] for r in
                                  self.conn.execute("PRAGMA table_info(case_record)")}

    @staticmethod
    def _owner_clause(alias: str, owner_entity: str) -> tuple[str, list]:
        """主体可见性子句：公开案例（空）永远可见，私有仅归属主体可见。

        owner_entity 为空表示不做主体过滤（管理视角/公开检索）。
        """
        if not owner_entity:
            return "", []
        safe = owner_entity.replace("'", "''")
        return (f" AND ({alias}.owner_entity = '' OR {alias}.owner_entity = '{safe}')"), []

    def stats(self) -> Dict[str, Any]:
        tables = ["case_record", "case_transaction", "case_metric", "case_evidence",
                  "case_violation", "case_violation_article", "case_sanction",
                  "law_registry", "law_version", "law_chapter", "law_article",
                  "source_doc", "topic_registry", "case_topic",
                  "tag_value", "entity_tag"]
        return {
            "tables": {t: self.conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables},
            "views": self.conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='view'").fetchone()[0],
            "version": self.conn.execute("SELECT sqlite_version()").fetchone()[0],
        }

    def schema(self) -> List[Dict[str, Any]]:
        result = []
        for name, sql in self.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            ddl = sql or ""
            columns = []
            match = re.search(r"\((.*)\)\s*$", ddl, re.S)
            if match:
                for line in match.group(1).split("\n"):
                    line = line.strip().rstrip(",")
                    if not line or line.startswith(("PRIMARY", "FOREIGN", "CHECK", "UNIQUE")):
                        continue
                    parts = line.split()
                    if len(parts) >= 2:
                        columns.append({"name": parts[0].strip('"`'), "type": parts[1]})
            result.append({"name": name, "columns": columns, "ddl": ddl})
        return result

    def list_cases(self, area: str = "", level: str = "", law: str = "",
                   topic: str = "", category: str = "", year_from: str = "",
                   year_to: str = "", amount_keyword: str = "",
                   tag_dimension: str = "", tag_value: str = "",
                   owner_entity: str = "") -> List[Dict[str, Any]]:
        sql = (
            "SELECT c.id,c.title,c.party,c.violating_company,c.authority,c.decision_no,c.decision_date,c.period,"
            "c.audit_area,c.risk_level,c.amount_text,c.case_summary,c.amount_scale,c.era,c.penalty_scale,"
            "c.subject_types,s.doc_no AS source_doc_no,"
            "(SELECT count(*) FROM case_evidence e WHERE e.case_id=c.id) AS evidence_count,"
            "(SELECT count(*) FROM case_violation v WHERE v.case_id=c.id) AS violation_count "
            "FROM case_record c JOIN source_doc s ON s.id=c.source_id WHERE 1=1"
        )
        if owner_entity and self._has_owner_column():
            clause, _ = self._owner_clause("c", owner_entity)
            sql += clause
        params: List[Any] = []
        if area:
            sql += " AND c.audit_area LIKE ?"
            params.append(f"%{area}%")
        if level:
            sql += " AND c.risk_level = ?"
            params.append(level)
        if law:
            sql += " AND EXISTS (SELECT 1 FROM case_violation v WHERE v.case_id=c.id AND v.law_id=?)"
            params.append(law)
        if topic:
            sql += (" AND EXISTS (SELECT 1 FROM case_topic ct "
                    "WHERE ct.case_id=c.id AND ct.topic_id=?)")
            params.append(topic)
        if category:
            sql += (" AND EXISTS (SELECT 1 FROM case_topic ct "
                    "JOIN topic_registry tr ON tr.id=ct.topic_id "
                    "WHERE ct.case_id=c.id AND tr.category=?)")
            params.append(category)
        if year_from:
            sql += " AND c.decision_date >= ?"
            params.append(year_from)
        if year_to:
            sql += " AND c.decision_date <= ?"
            params.append(year_to)
        if amount_keyword:
            sql += " AND c.amount_text LIKE ?"
            params.append(f"%{amount_keyword}%")
        if tag_dimension:
            sql += (" AND EXISTS (SELECT 1 FROM entity_tag et "
                    "WHERE et.target_type='case' AND et.target_id=c.id "
                    "AND et.dimension=?)")
            params.append(tag_dimension)
        if tag_value:
            marks = ",".join("?" for _ in [tag_value])
            sql += (" AND EXISTS (SELECT 1 FROM entity_tag et "
                    "WHERE et.target_type='case' AND et.target_id=c.id "
                    f"AND et.value_id IN ({marks}))")
            params.extend([tag_value])
        sql += " ORDER BY c.decision_date DESC LIMIT ?"
        params.append(MAX_HITS)
        cases = self._rows(self.conn.execute(sql, params))
        if cases:
            ids = [c["id"] for c in cases]
            marks = ",".join("?" for _ in ids)
            tag_rows = self._rows(self.conn.execute(
                "SELECT et.target_id AS case_id, tv.dimension_name, tv.value, tv.sort_no "
                "FROM entity_tag et JOIN tag_value tv ON tv.id=et.value_id "
                f"WHERE et.target_type='case' AND et.target_id IN ({marks}) "
                "ORDER BY et.target_id, tv.sort_no", ids))
            by_case: Dict[str, List[Dict[str, str]]] = {i: [] for i in ids}
            for row in tag_rows:
                by_case[row["case_id"]].append(
                    {"dimension": row["dimension_name"], "value": row["value"]})
            for case in cases:
                case["tags"] = by_case[case["id"]]
        return cases

    def tag_dimensions(self) -> List[Dict[str, Any]]:
        """受控词表：维度信息从取值行上取（字典只有一张表），每个维度带全部取值。"""
        # rowid 是 SQLite 专有——排序用方言层声明的稳定字段（标准库用 ORDER BY 列名）
        rowid = _dialect.SQLITE.rowid_alias
        dims = self._rows(self.conn.execute(
            "SELECT dimension AS id, dimension_name AS name, dimension_definition AS definition,"
            "MAX(multi_value) AS multi_value, MAX(source_kind) AS source_kind,"
            f"MIN({rowid}) AS sort_no "
            "FROM tag_value GROUP BY dimension, dimension_name, dimension_definition "
            "ORDER BY sort_no"))
        for dim in dims:
            dim["values"] = self._rows(self.conn.execute(
                "SELECT id,value,definition FROM tag_value WHERE dimension=? ORDER BY sort_no",
                (dim["id"],)))
        return dims

    def tags_for(self, target_type: str, target_id: str) -> List[Dict[str, Any]]:
        """任一对象（案例/法规版本）的全部标签，含依据与置信度。"""
        return self._rows(self.conn.execute(
            "SELECT et.target_type,et.target_id,et.dimension,tv.dimension_name,"
            "tv.source_kind,et.value_id,tv.value,et.source,et.confidence,et.basis,"
            "et.model,et.annotated_at "
            "FROM entity_tag et JOIN tag_value tv ON tv.id=et.value_id "
            "WHERE et.target_type=? AND et.target_id=? "
            "ORDER BY tv.sort_no", (target_type, target_id)))

    def case_transactions(self, case_id: str) -> List[Dict[str, Any]]:
        """单案例的凭证级流水明细：一行一笔，client_ref 回指客户库 DWD。"""
        return self._rows(self.conn.execute(
            "SELECT * FROM case_transaction WHERE case_id=? ORDER BY seq", (case_id,)))

    def tags_for_case(self, case_id: str) -> List[Dict[str, Any]]:
        """单案例的全部属性标签。"""
        return self.tags_for("case", case_id)

    def tags_for_law_version(self, version_id: str) -> List[Dict[str, Any]]:
        """单个法规版本的属性标签（含往期已废止版本）。"""
        return self.tags_for("law_version", version_id)

    def cases_by_tag(self, dimension: str = "", value_id: str = "",
                     owner_entity: str = "") -> List[Dict[str, Any]]:
        """按属性标签筛案例：可只给维度列全部，也可维度+取值精确筛。"""
        clauses, params = ["et.target_type='case'"], []
        if dimension:
            clauses.append("et.dimension=?")
            params.append(dimension)
        if value_id:
            clauses.append("et.value_id=?")
            params.append(value_id)
        where = " WHERE " + " AND ".join(clauses)
        if owner_entity and self._has_owner_column():
            where += self._owner_clause("c", owner_entity)[0]
        return self._rows(self.conn.execute(
            "SELECT DISTINCT c.id,c.title,c.party,c.decision_date,c.risk_level,"
            "c.amount_text,c.audit_area "
            "FROM entity_tag et JOIN case_record c ON c.id=et.target_id" + where +
            " ORDER BY c.decision_date DESC LIMIT ?", (*params, MAX_HITS)))

    def law_versions_by_tag(self, dimension: str = "", value_id: str = "",
                            include_current: bool = True) -> List[Dict[str, Any]]:
        """按属性标签反查法规版本；默认含现行版本，可只看往期。"""
        clauses, params = ["et.target_type='law_version'"], []
        if dimension:
            clauses.append("et.dimension=?")
            params.append(dimension)
        if value_id:
            clauses.append("et.value_id=?")
            params.append(value_id)
        if not include_current:
            clauses.append("v.status='已废止'")
        where = " WHERE " + " AND ".join(clauses)
        return self._rows(self.conn.execute(
            "SELECT DISTINCT v.id,v.law_id,l.short_name,v.version_label,v.event_date,"
            "v.status,v.change_note "
            "FROM entity_tag et JOIN law_version v ON v.id=et.target_id "
            "JOIN law_registry l ON l.id=v.law_id" + where +
            " ORDER BY v.event_date DESC LIMIT ?", (*params, MAX_HITS)))

    def tag_summary(self) -> List[Dict[str, Any]]:
        """每个标签值在案例/法规版本上的分布，用于查看标签是否连通两类对象。"""
        return self._rows(self.conn.execute(
            "SELECT tv.dimension,tv.dimension_name,tv.id AS value_id,tv.value,"
            "SUM(CASE WHEN et.target_type='case' THEN 1 ELSE 0 END) AS case_count,"
            "SUM(CASE WHEN et.target_type='law_version' THEN 1 ELSE 0 END) AS version_count "
            "FROM tag_value tv LEFT JOIN entity_tag et ON et.value_id=tv.id "
            "GROUP BY tv.id ORDER BY tv.sort_no"))

    def categories(self) -> Dict[str, Any]:
        """按主题大类构建案例导航：大类 → 主题 → 案例概要。

        一个案例可归入多个主题，因此跨主题会重复出现；每个大类的 case_ids
        单独去重，便于前端显示准确的「本类案例数」。
        """
        rows = self._rows(self.conn.execute(
            "SELECT tr.category AS category, tr.id AS topic_id, tr.name AS topic_name, "
            "c.id AS case_id, c.title, c.decision_no, c.decision_date, c.risk_level "
            "FROM topic_registry tr "
            "LEFT JOIN case_topic ct ON ct.topic_id=tr.id "
            "LEFT JOIN case_record c ON c.id=ct.case_id "
            "ORDER BY tr.category, tr.id, c.decision_date DESC"))
        groups: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            category = row["category"]
            group = groups.setdefault(category, {"topics": {}, "case_ids": set()})
            topic = group["topics"].setdefault(
                row["topic_id"], {"id": row["topic_id"], "name": row["topic_name"], "cases": []})
            if row["case_id"]:
                group["case_ids"].add(row["case_id"])
                topic["cases"].append({
                    "id": row["case_id"], "title": row["title"],
                    "decision_no": row["decision_no"], "decision_date": row["decision_date"],
                    "risk_level": row["risk_level"],
                })
        result = []
        for category in sorted(groups):
            group = groups[category]
            result.append({
                "name": category,
                "case_count": len(group["case_ids"]),
                "topics": [
                    {"id": t["id"], "name": t["name"], "case_count": len(t["cases"]),
                     "cases": t["cases"]}
                    for _, t in sorted(group["topics"].items())
                ],
            })
        return {"categories": result}

    def search(self, question: str, owner_entity: str = "") -> Dict[str, Any]:
        query = (question or "").strip()
        if not query:
            return {"query": query, "mode": "empty", "hits": [], "count": 0, "sql": ""}

        keywords = self._keywords(query)
        keywords = self._filter_nonexistent_fragments(keywords)
        # 主体可见性子句：公开案例 + 本主体私有案例。旧库无该列时跳过。
        oc = (self._owner_clause("c", owner_entity)[0]
              if owner_entity and self._has_owner_column() else "")

        # 优先 FTS5（适合英文与数字），中文提问主要走下面的 LIKE 加权检索。
        # MATCH 语法各方言不同，走方言层模板。
        if keywords and not any("\u4e00" <= ch <= "\u9fff" for ch in query):
            match_expr = " AND ".join(f'"{t}"' for t in keywords)
            try:
                dia = _dialect.from_connection(self.conn)
                fts_sql = dia.fts_match_sql.format(
                    cols="f.case_id, bm25(case_fts) AS score, c.title, c.party, c.decision_no,"
                         "c.decision_date, c.audit_area, c.risk_level, c.amount_text, c.case_summary",
                    fts="case_fts")
                # 方言模板需要 JOIN 补充案例字段：SQLite 版在模板外拼接
                if dia.name == "sqlite":
                    fts_sql = (
                        "SELECT f.case_id, bm25(case_fts) AS score, c.title, c.party, c.decision_no,"
                        "c.decision_date, c.audit_area, c.risk_level, c.amount_text, c.case_summary "
                        "FROM case_fts f JOIN case_record c ON c.id=f.case_id "
                        "WHERE case_fts MATCH ?" + oc + " ORDER BY score LIMIT ?")
                rows = self.conn.execute(fts_sql, (match_expr, MAX_HITS)).fetchall()
                if rows:
                    return {
                        "query": query, "mode": "fts", "keywords": keywords,
                        "hits": self._rows(rows), "count": len(rows),
                        "sql": f"SELECT ... FROM case_fts WHERE case_fts MATCH '{match_expr}'",
                    }
            except sqlite3.OperationalError:
                pass

        # 中文按关键片段 AND 匹配，逐字段打分排序。
        if keywords:
            conditions, params = [], []
            for kw in keywords:
                like = f"%{kw}%"
                conditions.append(
                    "(c.title LIKE ? OR c.case_summary LIKE ? OR c.scheme LIKE ? OR c.party LIKE ? "
                    "OR c.amount_text LIKE ? "
                    "OR EXISTS (SELECT 1 FROM case_metric m WHERE m.case_id=c.id AND "
                    "(m.item LIKE ? OR m.variance LIKE ?)) "
                    "OR EXISTS (SELECT 1 FROM case_evidence e WHERE e.case_id=c.id AND "
                    "(e.name LIKE ? OR e.proves LIKE ?)) "
                    "OR EXISTS (SELECT 1 FROM case_violation v WHERE v.case_id=c.id AND "
                    "(v.conduct LIKE ? OR v.legal_finding LIKE ? OR v.article_no LIKE ?)))"
                )
                params.extend([like] * 12)
            sql = (
                "SELECT c.id AS case_id, 0.0 AS score, c.title, c.party, c.decision_no,"
                "c.decision_date, c.audit_area, c.risk_level, c.amount_text, c.case_summary "
                "FROM case_record c WHERE " + " AND ".join(f"({c})" for c in conditions) +
                oc + " LIMIT ?"
            )
            rows = self.conn.execute(sql, params + [MAX_HITS]).fetchall()
            if rows:
                return {
                    "query": query, "mode": "keywords", "keywords": keywords,
                    "hits": self._rows(rows), "count": len(rows),
                    "sql": "SELECT ... FROM case_record WHERE (字段 LIKE ?) AND (字段 LIKE ?) ...",
                }

        # 兜底：任一关键词命中即可，避免用户用口语提问时无结果。
        if keywords:
            like = f"%{keywords[0]}%"
            ors = ["c.title LIKE ?", "c.case_summary LIKE ?", "c.scheme LIKE ?", "c.party LIKE ?"]
            rows = self.conn.execute(
                "SELECT c.id AS case_id, 0.0 AS score, c.title, c.party, c.decision_no,"
                "c.decision_date, c.audit_area, c.risk_level, c.amount_text, c.case_summary "
                "FROM case_record c WHERE (" + " OR ".join(ors) + ")" + oc + " LIMIT ?",
                [like] * len(ors) + [MAX_HITS],
            ).fetchall()
            if rows:
                return {
                    "query": query, "mode": "any-keyword", "keywords": keywords,
                    "hits": self._rows(rows), "count": len(rows),
                    "sql": "SELECT ... WHERE title LIKE ? OR summary LIKE ? ...",
                }
        return {"query": query, "mode": "empty", "keywords": keywords,
                "hits": [], "count": 0, "sql": ""}

    @classmethod
    def _keywords(cls, query: str) -> List[str]:
        """从自然语言中抽取检索片段：优先 2-6 字中文词块，去掉常见停用词。"""
        text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", " ", query)
        parts = [p for p in text.split() if p]
        words: List[str] = []

        # 预置高价值专名表：确保口语提问中的人名/公司名/术语能整词命中。
        known_terms = [
            "康美药业", "银广夏", "正中珠江", "中兴财光华", "斯太尔", "马兴田",
            "虚增货币资金", "虚增营业收入", "虚构销售收入", "关联方资金占用",
            "海关出口报关单", "银行对账单", "定期存单", "伪造合同", "发票",
            "审计准则", "未勤勉尽责", "职业怀疑", "函证", "应收账款", "营业收入",
            "会计法", "证券法", "注册会计师法", "审计法", "存货盘点", "串标",
            "2005年证券法", "1993年会计法", "1999年会计法", "技术许可",
        ]
        for term in known_terms:
            if term in query and term not in words:
                words.append(term)
        if words:
            return words[:8]

        for part in parts:
            if re.fullmatch(r"[A-Za-z0-9]+", part):
                if part.lower() not in STOP_WORDS:
                    words.append(part)
                continue
            trimmed = re.sub(r"(案|案例|问题中|的)$", "", part)
            if len(trimmed) <= 6:
                if trimmed not in STOP_WORDS and trimmed not in STOP_CHARS:
                    words.append(trimmed)
                continue
            # 长句按 4-2 字滑窗切分，优先取更长的有意义块
            for size in (4, 3, 2):
                chunks = [trimmed[i:i + size] for i in range(len(trimmed) - size + 1)]
                useful = [c for c in chunks if c not in STOP_WORDS and c[0] not in STOP_CHARS]
                if useful:
                    words.extend(useful[:6])
                    break
        # 滑窗碎片常常跨越词边界（"乐视网欺诈发行" 切出 "乐视网欺"/"视网欺诈"），
        # 这些碎片在库里不存在，在 AND 语义下会把整条查询的结果清空。
        # 用库内存在性校验剔除它们（_keywords 是 classmethod，无实例连接，
        # 故过滤放到 search() 里做，见 _filter_nonexistent_fragments）。
        return words
        # 去重并限制数量，避免条件爆炸
        seen, result = set(), []
        for w in words:
            if w not in seen:
                seen.add(w)
                result.append(w)
            if len(result) >= 8:
                break
        return result

    def _filter_nonexistent_fragments(self, words: List[str]) -> List[str]:
        """剔除在库里查不到的滑窗碎片。

        背景：长查询按滑窗切成 4/3/2 字片段后，相邻片段会重叠，
        例如「乐视网欺诈发行」切出「乐视网欺」「视网欺诈」「网欺诈发」「欺诈发行」。
        其中「乐视网欺」这类碎片在案例字段里根本不存在，在 AND 语义下会把
        整条查询的结果清空（mode=empty）。

        做法：对每个候选片段做一次存在性探测（命中任一案例字段即算存在），
        只保留查得到的片段。探测用一条带 OR 的轻量查询，一次查完所有片段，
        不产生 N+1 查询。

        若所有片段都查不到（库里确实没有），则原样返回，交给后续的
        "任一关键词命中"兜底路径处理。
        """
        return filter_existing_fragments(self.conn, words)

    def case_detail(self, case_id: str, owner_entity: str = "") -> Dict[str, Any]:
        """案例详情：事实、指标、流水、证据、定性（含条号原文）、处罚、溯源。

        历史上「内部案例库」与「往期案例库」是同一批数据，已合并为一套结构：
        定性条款直接来自法规库原文，处罚与证据来自案例自身。

        owner_entity 非空时，私有案例只有归属主体本人可见；越权按"不存在"处理。
        """
        base = self.conn.execute("SELECT * FROM case_record WHERE id=?", (case_id,)).fetchone()
        if not base:
            return {}
        if owner_entity and self._has_owner_column():
            owner = str(base["owner_entity"] or "")
            if owner and owner != owner_entity:
                return {}
        case = dict(base)
        case["source"] = dict(self.conn.execute(
            "SELECT * FROM source_doc WHERE id=?", (case["source_id"],)).fetchone())
        case["metrics"] = self._rows(self.conn.execute(
            "SELECT * FROM case_metric WHERE case_id=? ORDER BY sort_no", (case_id,)))
        case["transactions"] = self.case_transactions(case_id)
        case["evidence"] = self._rows(self.conn.execute(
            "SELECT * FROM case_evidence WHERE case_id=? ORDER BY seq", (case_id,)))
        case["sanctions"] = self._rows(self.conn.execute(
            "SELECT * FROM case_sanction WHERE case_id=? ORDER BY seq", (case_id,)))
        topics = self._rows(self.conn.execute(
            "SELECT t.* FROM topic_registry t JOIN case_topic ct ON ct.topic_id=t.id "
            "WHERE ct.case_id=?", (case_id,)))
        case["topics"] = topics
        case["tags"] = self.tags_for_case(case_id)

        violations = self._rows(self.conn.execute(
            "SELECT v.*, l.name AS law_name, l.short_name AS law_short, "
            "av.version_label AS applied_version, cv.version_label AS current_version, "
            "av.status AS applied_status, cv.status AS current_status, "
            "av.event_date AS applied_event_date, s.title AS source_title, "
            "s.doc_no AS source_doc_no, s.issuer AS source_issuer, s.url AS source_url "
            "FROM case_violation v "
            "JOIN law_registry l ON l.id=v.law_id "
            "JOIN law_version av ON av.id=v.applied_version_id "
            "LEFT JOIN law_version cv ON cv.id=v.current_version_id "
            "JOIN source_doc s ON s.id=v.source_id "
            "WHERE v.case_id=? ORDER BY v.seq", (case_id,)))
        for v in violations:
            v["timeline"] = self.law_timeline(v["law_id"])
            # 当年适用版本的条号引用 + 原文
            v["applied_articles"] = self._rows(self.conn.execute(
                "SELECT cva.article_no, cva.clause_no, a.article_text, a.article_no AS lib_no "
                "FROM case_violation_article cva "
                "LEFT JOIN law_article a ON a.id=cva.article_id "
                "WHERE cva.violation_id=? AND cva.role='applied' ORDER BY cva.seq",
                (v["id"],)))
            # 现行版本对照条款的原文
            v["current_articles"] = self._rows(self.conn.execute(
                "SELECT cva.article_no, cva.clause_no, a.article_text, a.article_no AS lib_no "
                "FROM case_violation_article cva "
                "LEFT JOIN law_article a ON a.id=cva.article_id "
                "WHERE cva.violation_id=? AND cva.role='current' ORDER BY cva.seq",
                (v["id"],)))
        case["violations"] = violations

        ev_sources = {e["source_id"] for e in case["evidence"]}
        if ev_sources:
            placeholders = ",".join("?" for _ in ev_sources)
            case["evidence_sources"] = self._rows(self.conn.execute(
                f"SELECT * FROM source_doc WHERE id IN ({placeholders})", tuple(ev_sources)))
        else:
            case["evidence_sources"] = []
        return case

    def law_timeline(self, law_id: str) -> List[Dict[str, Any]]:
        """一部法规的沿革节点与各版本收录的条文。"""
        law = self.conn.execute("SELECT * FROM law_registry WHERE id=?", (law_id,)).fetchone()
        versions = self._rows(self.conn.execute(
            "SELECT v.*, s.title AS source_title, s.doc_no AS source_doc_no, "
            "s.url AS source_url, s.issuer AS source_issuer "
            "FROM law_version v LEFT JOIN source_doc s ON s.id=v.source_id "
            "WHERE v.law_id=? ORDER BY v.sort_no", (law_id,)))
        for v in versions:
            v["law_name"] = law["name"] if law else law_id
            v["articles"] = self._rows(self.conn.execute(
                "SELECT a.article_no, a.article_text FROM law_article a "
                "JOIN law_chapter c ON c.id=a.chapter_id "
                "WHERE c.version_id=? ORDER BY c.sort_no, a.sort_no",
                (v["id"],)))
        return versions

    def laws(self) -> List[Dict[str, Any]]:
        return self._rows(self.conn.execute("SELECT * FROM law_registry ORDER BY id"))

    def law_cases(self, law_ref: str) -> Dict[str, Any]:
        """按法规反查引用过它的案例（溯源反向链路）。

        law_ref 支持法规 ID（L09）、简称（证券法）与全称。
        关联路径：law_registry → case_violation → case_record → case_sanction。
        版本、条号、金额一律从库里搬运，不做推断。
        """
        reg = self._rows(self.conn.execute(
            "SELECT id, name, short_name FROM law_registry WHERE id=? OR short_name=? OR name=?",
            (law_ref, law_ref, law_ref)))
        law_ids = [r["id"] for r in reg]
        if not law_ids:
            return {"law_ref": law_ref, "found": False, "law_ids": [], "count": 0, "cases": []}

        holes = ",".join("?" for _ in law_ids)
        violations = self._rows(self.conn.execute(
            f"""SELECT v.case_id, v.law_id, v.applied_version_id, v.current_version_id,
                       av.version_label AS applied_version,
                       cv.version_label AS current_version,
                       v.article_no, v.conduct, v.legal_finding, v.evolution_note,
                       c.title, c.decision_date, c.party, c.authority, c.decision_no,
                       s.url AS source_url, s.title AS source_title
                FROM case_violation v
                JOIN case_record c ON c.id = v.case_id
                JOIN law_version av ON av.id = v.applied_version_id
                LEFT JOIN law_version cv ON cv.id = v.current_version_id
                LEFT JOIN source_doc s ON s.id = v.source_id
                WHERE v.law_id IN ({holes})
                ORDER BY c.decision_date DESC, v.seq""", law_ids))

        by_case: Dict[str, Dict[str, Any]] = {}
        for v in violations:
            cid = v["case_id"]
            if cid not in by_case:
                by_case[cid] = {
                    "case_id": cid, "title": v["title"], "decision_date": v["decision_date"],
                    "party": v["party"], "authority": v["authority"], "decision_no": v["decision_no"],
                    "source_url": v["source_url"] or "", "source_title": v["source_title"] or "",
                    "violations": [],
                }
            by_case[cid]["violations"].append({
                "law_id": v["law_id"], "applied_version": v["applied_version"],
                "current_version": v["current_version"] or "", "article_no": v["article_no"],
                "conduct": v["conduct"], "legal_finding": v["legal_finding"],
                "evolution_note": v["evolution_note"],
            })

        for cid, case in by_case.items():
            case["sanctions"] = self._rows(self.conn.execute(
                "SELECT subject, action, amount, legal_basis FROM case_sanction "
                "WHERE case_id=? ORDER BY seq", (cid,)))

        cases = sorted(by_case.values(), key=lambda x: x["decision_date"], reverse=True)
        return {
            "law_ref": law_ref, "found": True, "law_ids": law_ids,
            "count": len(cases), "cases": cases,
        }

    def aggregate_violations(self) -> Dict[str, Any]:
        """跨案例聚合全部违规条款，展示分布而非只取主定性。"""
        items = self._rows(self.conn.execute(
            "SELECT v.case_id, v.seq, v.law_id, "
            "av.version_label AS applied_version, cv.version_label AS current_version, "
            "v.article_no, v.conduct, v.legal_finding "
            "FROM case_violation v "
            "JOIN law_version av ON av.id=v.applied_version_id "
            "LEFT JOIN law_version cv ON cv.id=v.current_version_id "
            "ORDER BY v.case_id, v.seq"))
        cases = sorted({i["case_id"] for i in items})
        by_case: Dict[str, List[Dict[str, Any]]] = {cid: [] for cid in cases}
        for i in items:
            by_case[i["case_id"]].append(i)
        return {
            "items": items, "total": len(items), "case_count": len(cases),
            "by_case": by_case,
            "main_only_loss": len(items) - len(cases),
            "law_ids": sorted({i["law_id"] for i in items}),
        }

    def aggregate_sanctions(self) -> Dict[str, Any]:
        """跨案例聚合全部处罚记录，展示分布而非只取主定性。"""
        items = self._rows(self.conn.execute(
            "SELECT case_id, seq, subject, action, amount, legal_basis "
            "FROM case_sanction ORDER BY case_id, seq"))
        cases = sorted({i["case_id"] for i in items})
        by_case: Dict[str, List[Dict[str, Any]]] = {cid: [] for cid in cases}
        for i in items:
            by_case[i["case_id"]].append(i)
        return {
            "items": items, "total": len(items), "case_count": len(cases),
            "by_case": by_case,
            "main_only_loss": len(items) - len(cases),
            "subjects": sorted({i["subject"] for i in items if i["subject"]}),
        }

    def sources(self) -> List[Dict[str, Any]]:
        return self._rows(self.conn.execute("SELECT * FROM source_doc ORDER BY id"))

    def case_detail_view(self, case_id: str, owner_entity: str = "") -> Dict[str, Any]:
        """按页面分块组织案例详情。

        块名沿用「案例库」语义，不引入那套编造的内部流程结构：
        主体 → 事实 → 财务影响 → 证据 → 定性依据 → 处罚 → 主题 → 溯源。
        """
        detail = self.case_detail(case_id, owner_entity=owner_entity)
        if not detail:
            return {}
        view: Dict[str, Any] = {
            "id": detail["id"],
            "case_id": detail["id"],
            "title": detail["title"],
            "decision_no": detail["decision_no"],
            "decision_date": detail["decision_date"],
            "risk_level": detail["risk_level"],
            "party": detail["party"],
            "violating_company": detail["violating_company"],
            "authority": detail["authority"],
            "audit_area": detail["audit_area"],
            "period": detail["period"],
            "amount_summary": detail["amount_text"],
            "case_summary": detail["case_summary"],
            "scheme": detail["scheme"],
            "review_status": detail["verdict"],
            "source_document": {
                "id": detail["source"]["id"],
                "title": detail["source"]["title"],
                "doc_no": detail["source"]["doc_no"],
                "issuer": detail["source"]["issuer"],
                "url": detail["source"]["url"],
            },
            "facts": [
                {"seq": 1, "period": detail["period"], "description": detail["case_summary"]},
                {"seq": 2, "period": detail["period"], "description": detail["scheme"]},
            ],
            "impacts": detail["metrics"],
            "evidence": detail["evidence"],
            "criteria": detail["violations"],
            "sanctions": detail["sanctions"],
            "topics": detail["topics"],
            "tags": detail["tags"],
        }
        return view

    # ---------- 案例集合视图（按主题 / 大类筛选） ----------

    def example_questions(self) -> List[str]:
        return [
            "康美药业虚增货币资金用了什么手法？当年依据哪一版证券法？",
            "银广夏案触犯了哪一年的会计法？现在这部法规变成什么样了？",
            "审计机构未勤勉尽责会被怎么处罚？",
            "伪造海关出口报关单造假的是哪个案例？",
            "虚构技术许可收入把亏损披露为盈利",
            "应收账款函证回函比例过低说明了什么",
        ]

    def list_cases_by_topic(self, topic: str = "", category: str = "") -> Dict[str, Any]:
        """按主题或大类列出案例集合。"""
        sql = (
            "SELECT c.id, c.title, c.party, c.decision_no, c.decision_date, "
            "c.audit_area, c.risk_level, c.amount_text, c.case_summary, "
            "c.violating_company, c.authority, "
            "(SELECT count(*) FROM case_evidence e WHERE e.case_id=c.id) AS evidence_count, "
            "(SELECT count(*) FROM case_violation v WHERE v.case_id=c.id) AS violation_count "
            "FROM case_record c JOIN source_doc s ON s.id=c.source_id WHERE 1=1"
        )
        params: List[Any] = []
        if topic:
            sql += (" AND EXISTS (SELECT 1 FROM case_topic ct "
                    "WHERE ct.case_id=c.id AND ct.topic_id=?)")
            params.append(topic)
        if category:
            sql += (" AND EXISTS (SELECT 1 FROM case_topic ct "
                    "JOIN topic_registry t ON t.id=ct.topic_id "
                    "WHERE ct.case_id=c.id AND t.category=?)")
            params.append(category)
        sql += " ORDER BY c.decision_date DESC, c.id"
        rows = self._rows(self.conn.execute(sql, params))
        return {"count": len(rows), "cases": rows}

    def topic_tree(self) -> Dict[str, Any]:
        """按业务大类 → 主题 → 案例构建导航树。"""
        rows = self._rows(self.conn.execute(
            "SELECT t.category AS category, t.id AS topic_id, t.name AS topic_name, "
            "c.id AS case_id, c.title, c.decision_no, c.decision_date, c.risk_level, "
            "c.party AS violating_company "
            "FROM topic_registry t "
            "LEFT JOIN case_topic ct ON ct.topic_id=t.id "
            "LEFT JOIN case_record c ON c.id=ct.case_id "
            "ORDER BY t.category, t.id, c.decision_date DESC"))
        groups: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            category = row["category"]
            group = groups.setdefault(category, {"topics": {}, "case_ids": set()})
            topic = group["topics"].setdefault(
                row["topic_id"], {"id": row["topic_id"], "name": row["topic_name"], "cases": []})
            if row["case_id"]:
                group["case_ids"].add(row["case_id"])
                topic["cases"].append({
                    "id": row["case_id"], "title": row["title"],
                    "decision_no": row["decision_no"], "decision_date": row["decision_date"],
                    "risk_level": row["risk_level"], "violating_company": row["violating_company"],
                })
        result = []
        for category in sorted(groups):
            group = groups[category]
            result.append({
                "name": category,
                "case_count": len(group["case_ids"]),
                "topics": [
                    {"id": t["id"], "name": t["name"], "case_count": len(t["cases"]),
                     "cases": t["cases"]}
                    for _, t in sorted(group["topics"].items())
                ],
            })
        return {"categories": result}
