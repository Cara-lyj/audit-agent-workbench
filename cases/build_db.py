#!/usr/bin/env python3
"""从 cases/seed/ 模块构建审计案例 SQLite 数据库。

用法：
    python scripts/build_db.py internal      # 统一入口：重建内部库（含案例数据）
    python cases/build_db.py --check-only    # 只校验种子数据，不写库

设计原则：
    - 所有写入使用参数化 SQL，禁止字符串拼接；
    - 每行数据的字段映射显式声明，不依赖 dataclass 字段顺序；
    - 种子模块只描述事实，不关心存储细节。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from db.config import db_path as _db_path  # noqa: E402

DB_PATH = _db_path("internal")
SCHEMA_PATH = ROOT / "db" / "schemas" / "internal.sql"  # 统一 3NF schema（无宽表/视图）

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from cases.seed import (  # noqa: E402
    SeedBundle,
    SeedCase,
    cases,
    sources,
    tags,
)
from cases.seed import article_refs as _refs  # noqa: E402
from laws.db_seed import build_law_rows  # noqa: E402


class SeedError(ValueError):
    """种子数据不符合结构约束时抛出。"""


TOPICS = [
    ("CASH", "货币资金", "财务审计"),
    ("REVENUE", "营业收入", "财务审计"),
    ("RELATED", "关联交易", "财务审计"),
    ("ASSET", "资产确认", "财务审计"),
    ("DISCLOSE", "信息披露", "合规审计"),
    ("AUDIT", "审计执业质量", "审计管理"),
    ("EVIDENCE", "审计证据", "审计管理"),
    ("BUDGET", "预算执行", "审计管理"),
]


def collect() -> SeedBundle:
    """按数据类型汇总：溯源文书、案例、标签。

    法规层不在这里汇总——它由 laws/ 模块生成（唯一事实源），
    见 build_internal() 里对 build_law_rows() 的调用。
    """
    bundles = [
        sources.load(),
        cases.load(),
        tags.load(),
    ]
    total = SeedBundle()
    seen: set[tuple[str, Any]] = set()
    for bundle in bundles:
        for attr in ("sources", "cases", "topics", "transactions",
                     "tag_values", "entity_tags"):
            for item in getattr(bundle, attr):
                if attr == "topics":
                    key = (attr, item)
                elif attr == "entity_tags":
                    key = (attr, (item.target_type, item.target_id,
                                  item.dimension, item.value_id))
                elif attr == "transactions":
                    key = (attr, (item.case_id, item.seq))
                else:
                    key = (attr, item.id)
                if key in seen:
                    raise SeedError(f"重复种子标识: {key}")
                seen.add(key)
                getattr(total, attr).append(item)
    return total


def validate(bundle: SeedBundle, law_rows) -> None:
    """校验案例侧种子 + 法规层的一致性。

    law_rows 为 laws/db_seed.build_law_rows() 的结果，提供版本与条文的真实 ID。
    """
    source_ids = {s.id for s in bundle.sources}
    law_ids = {law.id for law in law_rows.registry}
    version_ids = {v.id for v in law_rows.versions}
    version_law = {v.id: v.law_id for v in law_rows.versions}
    article_ids = {a.id for a in law_rows.articles}
    case_ids = {c.id for c in bundle.cases}
    topic_ids = {t[0] for t in TOPICS}

    # 法规层自身：版本必须挂在已登记法规下，全文版本必须有出处
    for version in law_rows.versions:
        if version.law_id not in law_ids:
            raise SeedError(f"版本 {version.id} 引用了不存在的法规 {version.law_id}")
        if version.source_id and version.source_id not in {s.id for s in law_rows.sources}:
            raise SeedError(f"版本 {version.id} 引用了不存在的溯源 {version.source_id}")
    for chapter in law_rows.chapters:
        if chapter.version_id not in version_ids:
            raise SeedError(f"章节 {chapter.id} 引用了不存在的版本 {chapter.version_id}")
    for article in law_rows.articles:
        if article.chapter_id not in {c.id for c in law_rows.chapters}:
            raise SeedError(f"条文 {article.id} 引用了不存在的章节 {article.chapter_id}")

    for case in bundle.cases:
        if case.source_id not in source_ids:
            raise SeedError(f"{case.id} 引用了不存在的溯源 {case.source_id}")
        if case.risk_level not in {"高", "中", "低"}:
            raise SeedError(f"{case.id} 风险等级非法: {case.risk_level}")
        if not case.evidence:
            raise SeedError(f"{case.id} 缺少证据链")
        if not case.violations:
            raise SeedError(f"{case.id} 缺少法规引用")
        if not case.metrics:
            raise SeedError(f"{case.id} 缺少结构化数据")
        if not case.violating_company.strip():
            raise SeedError(f"{case.id} 缺少违法公司")
        if case.is_public not in (0, 1):
            raise SeedError(f"{case.id} is_public 必须为 0/1")
        for field in ("amount_scale", "era", "penalty_scale", "subject_types"):
            if not getattr(case, field).strip():
                raise SeedError(f"{case.id} 规则维度字段 {field} 为空")
        children = (list(case.evidence) + list(case.violations)
                    + list(case.sanctions) + list(case.metrics))
        if any(row.case_id != case.id for row in children):
            raise SeedError(f"{case.id} 存在 case_id 不匹配的子表行")
        for violation in case.violations:
            if violation.law_id not in law_ids:
                raise SeedError(f"{violation.case_id} 引用了不存在的法规 {violation.law_id}")
            if violation.applied_version_id not in version_ids:
                raise SeedError(
                    f"{violation.case_id} 引用了不存在的当年版本 {violation.applied_version_id}")
            if violation.current_version_id and violation.current_version_id not in version_ids:
                raise SeedError(
                    f"{violation.case_id} 引用了不存在的现行版本 {violation.current_version_id}")
            if violation.source_id not in source_ids:
                raise SeedError(f"{violation.case_id} 引用了不存在的溯源")
            if not violation.evolution_note or not violation.current_note:
                raise SeedError(f"{violation.case_id} 缺少法规沿革说明")

    for case_id, topic_id in bundle.topics:
        if case_id not in case_ids:
            raise SeedError(f"主题关联引用了不存在的案例 {case_id}")
        if topic_id not in topic_ids:
            raise SeedError(f"主题关联引用了不存在的主题 {topic_id}")

    # 流水明细：case_id / source_id 引用完整性
    for txn in bundle.transactions:
        if txn.case_id not in case_ids:
            raise SeedError(f"流水明细引用了不存在的案例 {txn.case_id}")
        if txn.source_id not in source_ids:
            raise SeedError(f"流水明细引用了不存在的溯源 {txn.source_id}")

    # 标签：词表 → 统一标注表（案例 + 法规版本），校验引用完整性
    value_ids = {v.id for v in bundle.tag_values}
    value_dim = {v.id: v.dimension for v in bundle.tag_values}
    if bundle.tag_values or bundle.entity_tags:
        if not value_ids:
            raise SeedError("标签词表为空")
        for tag in bundle.entity_tags:
            if tag.target_type not in ("case", "law_version"):
                raise SeedError(f"标注对象类型非法: {tag.target_type}")
            if tag.target_type == "case" and tag.target_id not in case_ids:
                raise SeedError(f"案例标签引用了不存在的案例 {tag.target_id}")
            if tag.target_type == "law_version" and tag.target_id not in version_ids:
                raise SeedError(f"法规标签引用了不存在的版本 {tag.target_id}")
            if tag.value_id not in value_ids:
                raise SeedError(f"标签 {tag.target_id} 引用了不存在的值 {tag.value_id}")
            if value_dim[tag.value_id] != tag.dimension:
                raise SeedError(f"标签 {tag.target_id}/{tag.value_id} 的维度与取值不匹配")
            if tag.source not in ("llm_from_db", "llm_inferred", "llm_api"):
                raise SeedError(f"标签来源非法: {tag.source}")
            if tag.confidence not in ("高", "中", "低"):
                raise SeedError(f"标签置信度非法: {tag.confidence}")
            if not tag.basis.strip():
                raise SeedError(f"标签 {tag.target_id}/{tag.value_id} 缺少标注依据")

    law_tags = sum(1 for t in bundle.entity_tags if t.target_type == "law_version")
    print(
        f"校验通过：法规 {len(law_rows.registry)} 部 / 版本 {len(law_rows.versions)} 个 / "
        f"条文 {len(law_rows.articles)} 条，案例 {len(bundle.cases)}，"
        f"证据 {sum(len(c.evidence) for c in bundle.cases)}，"
        f"数据项 {sum(len(c.metrics) for c in bundle.cases)}，"
        f"法规引用 {sum(len(c.violations) for c in bundle.cases)}，"
        f"溯源 {len(bundle.sources)}，标注 {len(bundle.entity_tags)}"
        f"（案例 {len(bundle.entity_tags) - law_tags}，法规版本 {law_tags}）"
    )
    return law_ids, version_ids, article_ids


def insert(conn: sqlite3.Connection, sql: str, rows: Iterable[tuple]) -> None:
    conn.executemany(sql, list(rows))


def row_metric(prefix: str):
    def build(index: int, m) -> tuple:
        return (f"{prefix}-M{index:02d}", m.case_id, m.period, m.item,
                m.reported, m.actual, m.variance, m.unit, m.sort_no)
    return build


def row_evidence(e) -> tuple:
    return (f"{e.case_id}-E{e.seq:02d}", e.case_id, e.seq, e.name,
            e.kind, e.proves, e.is_external, e.source_id)


def row_violation(v) -> tuple:
    return (f"{v.case_id}-V{v.seq:02d}", v.case_id, v.seq, v.law_id,
            v.applied_version_id, v.current_version_id or None, v.article_no, v.conduct,
            v.legal_finding, v.source_id, v.evolution_note, v.current_note)


def row_violation_article(violation_id: str, seq: int, role: str, article_no: str,
                          clause_no: str, article_id: str) -> tuple:
    return (f"{violation_id}-A{seq:02d}", violation_id, seq, role,
            article_no, clause_no, article_id or None)


def row_sanction(s) -> tuple:
    return (f"{s.case_id}-S{s.seq:02d}", s.case_id, s.seq, s.subject,
            s.action, s.amount, s.legal_basis, s.source_id)


def row_case(c) -> tuple:
    """案例主表：只写案例自身属性，子实体各归各表（3NF）。"""
    return (c.id, c.title, c.party, c.authority, c.decision_no, c.decision_date,
            c.period, c.audit_area, c.risk_level, c.case_summary, c.scheme,
            c.amount_text, c.source_id, c.verdict, c.derived_at, c.reviewer_note,
            c.is_public, c.violating_company,
            c.amount_scale, c.era, c.penalty_scale, c.subject_types,
            c.owner_entity)


def row_txn_detail(t) -> tuple:
    return (f"{t.case_id}-T{t.seq:02d}", t.case_id, t.seq, t.period,
            t.biz_date, t.voucher_no, t.account, t.summary, t.counterparty,
            t.amount_yuan, t.amount_raw, t.direction, t.client_ref, t.source_id)


def row_metric_detail(case, index: int, m) -> tuple:
    return (f"{case.id}-M{index:02d}", case.id, index, m.period, m.item,
            m.reported, m.actual, m.variance, m.unit, case.source_id)


def build_fts(conn: sqlite3.Connection, cases: List[SeedCase],
              transactions: List[Any] | None = None) -> None:
    conn.execute("DELETE FROM case_fts")
    txn_by_case: Dict[str, List[Any]] = {}
    for t in transactions or []:
        txn_by_case.setdefault(t.case_id, []).append(t)
    # 全文索引里的条文来自案例实际引用的法条（case_violation_article → law_article），
    # 而不是按法规粗筛，这样索引内容与定性链路完全一致。
    sql = (
        "SELECT a.article_text FROM case_violation_article cva "
        "JOIN case_violation cv ON cv.id = cva.violation_id "
        "JOIN law_article a ON a.id = cva.article_id "
        "WHERE cv.case_id = ? LIMIT 12"
    )
    for case in cases:
        metrics = " ".join(f"{m.period} {m.item} {m.variance}" for m in case.metrics)
        evidence = " ".join(f"{e.name} {e.kind} {e.proves}" for e in case.evidence)
        violations = " ".join(
            f"{v.law_id} {v.applied_version_id} {v.current_version_id} {v.article_no} "
            f"{v.conduct} {v.legal_finding}" for v in case.violations
        )
        articles = " ".join(row[0][:200] for row in conn.execute(sql, (case.id,)))
        transactions = " ".join(
            f"{t.voucher_no} {t.summary} {t.account} {t.counterparty} {t.amount_raw}"
            for t in sorted(txn_by_case.get(case.id, []), key=lambda x: x.seq)
        )
        conn.execute(
            "INSERT INTO case_fts(case_id,title,party,summary,scheme,amount,"
            "metrics,evidence,violations,articles,verdict,transactions) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (case.id, case.title, case.party, case.case_summary, case.scheme,
             case.amount_text, metrics, evidence, violations, articles, case.verdict,
             transactions),
        )


def build(check_only: bool = False, db_path: str | Path | None = None,
          create_schema: bool = True) -> None:
    """构建案例数据。

    db_path: 指定目标库，默认本模块库；统一构建时由根目录 build_db.py 传入内部库路径。
    create_schema: 是否在目标库执行本模块 schema。统一构建时表已由总 schema 建好，传 False。
    """
    bundle = collect()
    law_rows = build_law_rows(ROOT)
    validate(bundle, law_rows)
    if check_only:
        return

    target = Path(db_path) if db_path is not None else DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target)
    conn.execute("PRAGMA foreign_keys = ON")
    if create_schema:
        # 按 sqlite_master 实际类型真删旧对象（表/视图），不留兼容视图。
        conn.execute("PRAGMA foreign_keys = OFF")
        old = conn.execute(
            "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
            "AND type IN ('table','view')").fetchall()
        for kind, name in old:
            conn.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute("PRAGMA foreign_keys = ON")

    # 溯源文书：案例处罚决定书 + 法规全文出处
    insert(conn,
           "INSERT INTO source_doc(id,title,doc_no,issuer,issued_on,url,doc_type,note) VALUES(?,?,?,?,?,?,?,?)",
           [(s.id, s.title, s.doc_no, s.issuer, s.issued_on, s.url, s.doc_type, s.note)
            for s in bundle.sources]
           + [(s.id, s.title, s.doc_no, s.issuer, s.issued_on, s.url, s.doc_type, s.note)
              for s in law_rows.sources])
    insert(conn,
           "INSERT INTO law_registry(id,name,short_name,family,category,note) VALUES(?,?,?,?,?,?)",
           ((law.id, law.name, law.short_name, law.category, law.category, law.purpose)
            for law in law_rows.registry))
    conn.executemany("INSERT INTO topic_registry(id,name,category) VALUES(?,?,?)", TOPICS)
    insert(conn,
           "INSERT INTO law_version(id,law_id,version_label,event_type,event_date,effective_on,status,"
           "change_note,source_id,sort_no,has_full_text) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
           ((v.id, v.law_id, v.version_label, v.event_type, v.event_date, v.effective_on,
             v.status, v.change_note, v.source_id or None, v.sort_no, v.has_full_text)
            for v in law_rows.versions))
    insert(conn,
           "INSERT INTO law_chapter(id,version_id,title,sort_no) VALUES(?,?,?,?)",
           ((c.id, c.version_id, c.title, c.sort_no) for c in law_rows.chapters))
    insert(conn,
           "INSERT INTO law_article(id,chapter_id,article_no,article_text,source_id,sort_no) "
           "VALUES(?,?,?,?,?,?)",
           ((a.id, a.chapter_id, a.article_no, a.article_text, a.source_id or None, a.sort_no)
            for a in law_rows.articles))
    insert(conn,
           "INSERT INTO case_record(id,title,party,authority,decision_no,decision_date,period,audit_area,"
           "risk_level,case_summary,scheme,amount_text,source_id,verdict,derived_at,reviewer_note,"
           "is_public,violating_company,amount_scale,era,penalty_scale,subject_types,owner_entity) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (row_case(c) for c in bundle.cases))
    insert(conn,
           "INSERT INTO case_transaction(id,case_id,seq,period,biz_date,voucher_no,account,"
           "summary,counterparty,amount_yuan,amount_raw,direction,client_ref,source_id) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (row_txn_detail(t) for t in bundle.transactions))
    insert(conn,
           "INSERT INTO case_metric(id,case_id,sort_no,period,item,reported,actual,variance,unit,source_id) "
           "VALUES(?,?,?,?,?,?,?,?,?,?)",
           (row_metric_detail(c, i, m) for c in bundle.cases
            for i, m in enumerate(c.metrics, 1)))
    insert(conn,
           "INSERT INTO case_evidence(id,case_id,seq,name,kind,proves,is_external,source_id) "
           "VALUES(?,?,?,?,?,?,?,?)",
           (row_evidence(e) for c in bundle.cases for e in c.evidence))
    insert(conn,
           "INSERT INTO case_violation(id,case_id,seq,law_id,applied_version_id,current_version_id,"
           "article_no,conduct,legal_finding,source_id,evolution_note,current_note) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
           (row_violation(v) for c in bundle.cases for v in c.violations))
    # 条号引用：把决定书里的条号串展开为结构化引用，并挂到法规库原文
    article_index = {(a.version_id, a.article_no): a.id for a in law_rows.articles}
    article_rows: List[tuple] = []
    for case in bundle.cases:
        for violation in case.violations:
            violation_id = f"{case.id}-V{violation.seq:02d}"
            refs = _refs.parse_articles(violation.article_no)
            resolved = _refs.resolve_article_ids(
                refs, violation.applied_version_id, violation.current_version_id,
                article_index)
            for seq, (role, article_no, clause_no, article_id) in enumerate(resolved, 1):
                article_rows.append(
                    row_violation_article(violation_id, seq, role, article_no,
                                          clause_no, article_id))
    insert(conn,
           "INSERT INTO case_violation_article(id,violation_id,seq,role,article_no,clause_no,article_id) "
           "VALUES(?,?,?,?,?,?,?)",
           article_rows)
    insert(conn,
           "INSERT INTO case_sanction(id,case_id,seq,subject,action,amount,legal_basis,source_id) "
           "VALUES(?,?,?,?,?,?,?,?)",
           (row_sanction(s) for c in bundle.cases for s in c.sanctions))
    conn.executemany("INSERT INTO case_topic(case_id,topic_id) VALUES(?,?)", bundle.topics)
    insert(conn,
           "INSERT INTO tag_value(id,dimension,dimension_name,dimension_definition,value,"
           "definition,multi_value,source_kind,sort_no) VALUES(?,?,?,?,?,?,?,?,?)",
           ((v.id, v.dimension, v.dimension_name, v.dimension_definition,
             v.value, v.definition, v.multi_value, v.source_kind, v.sort_no)
            for v in bundle.tag_values))
    insert(conn,
           "INSERT INTO entity_tag(target_type,target_id,dimension,value_id,source,"
           "confidence,basis,model,annotated_at) VALUES(?,?,?,?,?,?,?,?,?)",
           ((t.target_type, t.target_id, t.dimension, t.value_id,
             t.source, t.confidence, t.basis, t.model, t.annotated_at)
            for t in bundle.entity_tags))

    build_fts(conn, bundle.cases, bundle.transactions)
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    print(f"案例数据已写入：{target} ({target.stat().st_size:,} bytes)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建审计案例 SQLite 数据库")
    parser.add_argument("--check-only", action="store_true", help="只校验不写库")
    args = parser.parse_args()
    build(check_only=args.check_only)
