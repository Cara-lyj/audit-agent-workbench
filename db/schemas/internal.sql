-- 内部库统一结构定义（账户 internal）——往期案例库，第三范式（3NF）。
--
-- 设计原则：
--   1. 一个实体一张表，非主属性完全依赖码、不传递依赖，重复组拆到子表；
--   2. 不使用 JSON 宽表承载 evidence/violation/sanction/流水/指标；
--   3. 不建兼容视图做假删除——旧表名若已废弃即真正移除；
--   4. 外键显式声明，SQLite 下由 PRAGMA foreign_keys=ON 强制；
--   5. 法规层以 laws/registry.py + laws/raw/*.md 为唯一事实源，
--      案例只通过外键引用版本与条文，不再自带法条正文。
--
-- 物理对象：16 张普通表 + case_fts 虚拟表 1 张。
-- SQLite 实现文件 db/audit_internal.db；切 MySQL/Oracle 时按方言改写本文件。

PRAGMA foreign_keys = ON;

-- 旧对象由 build_db.py 在加载本 schema 前按 sqlite_master 的实际类型清理（真删，不留视图）。

-- ---------- 溯源文书 ----------
-- 案例的处罚决定书、法规全文的官方出处都落在这一张表。
CREATE TABLE source_doc (
    id        TEXT PRIMARY KEY,
    title     TEXT NOT NULL,
    doc_no    TEXT NOT NULL,
    issuer    TEXT NOT NULL,
    issued_on TEXT NOT NULL,
    url       TEXT NOT NULL,
    doc_type  TEXT NOT NULL,
    note      TEXT NOT NULL DEFAULT ''
);

-- ---------- 法规名称 ----------
CREATE TABLE law_registry (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    short_name TEXT NOT NULL,
    family     TEXT NOT NULL,
    category   TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT ''
);

-- ---------- 法规版本（沿革节点） ----------
-- 一个版本 = 该法的一次公布/修正/施行节点；当年适用与现行版本都是这里的行。
CREATE TABLE law_version (
    id            TEXT PRIMARY KEY,
    law_id        TEXT NOT NULL REFERENCES law_registry(id),
    version_label TEXT NOT NULL,
    event_type    TEXT NOT NULL,
    event_date    TEXT NOT NULL,
    effective_on  TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL,
    change_note   TEXT NOT NULL DEFAULT '',
    source_id     TEXT REFERENCES source_doc(id),
    sort_no       INTEGER NOT NULL,
    has_full_text INTEGER NOT NULL DEFAULT 0
);

-- ---------- 法规章节 ----------
-- 法条归属于章；章归属于版本。
CREATE TABLE law_chapter (
    id         TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES law_version(id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    sort_no    INTEGER NOT NULL
);

-- ---------- 具体法条 ----------
-- 原文逐字来自 laws/raw/*.md，案例不再自带法条正文。
CREATE TABLE law_article (
    id           TEXT PRIMARY KEY,
    chapter_id   TEXT NOT NULL REFERENCES law_chapter(id) ON DELETE CASCADE,
    article_no   TEXT NOT NULL,
    article_text TEXT NOT NULL,
    source_id    TEXT REFERENCES source_doc(id),
    sort_no      INTEGER NOT NULL
);

-- ---------- 案例主表 ----------
-- 只放案例自身属性；事实、证据、定性、处罚、流水、指标一律拆到从表。
CREATE TABLE case_record (
    id                TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    party             TEXT NOT NULL,
    authority         TEXT NOT NULL,
    decision_no       TEXT NOT NULL,
    decision_date     TEXT NOT NULL,
    period            TEXT NOT NULL,
    audit_area        TEXT NOT NULL,
    risk_level        TEXT NOT NULL,
    case_summary      TEXT NOT NULL,
    scheme            TEXT NOT NULL,
    amount_text       TEXT NOT NULL,
    source_id         TEXT NOT NULL REFERENCES source_doc(id),
    verdict           TEXT NOT NULL DEFAULT '',
    derived_at        TEXT NOT NULL,
    reviewer_note     TEXT NOT NULL DEFAULT '',
    is_public         INTEGER NOT NULL DEFAULT 0,
    violating_company TEXT NOT NULL DEFAULT '',
    -- 主体归属：NULL/空 = 公开参考案例（跨主体可见）；非 NULL = 我司该客户私有历史审计问题，
    -- 只有绑定的被审计主体等于此值时可见。外部网络抓取的案例不入库，不走此字段。
    owner_entity      TEXT NOT NULL DEFAULT '',
    amount_scale      TEXT NOT NULL DEFAULT '',
    era               TEXT NOT NULL DEFAULT '',
    penalty_scale     TEXT NOT NULL DEFAULT '',
    subject_types     TEXT NOT NULL DEFAULT ''
);

-- ---------- 案例流水（凭证级） ----------
CREATE TABLE case_transaction (
    id           TEXT PRIMARY KEY,
    case_id      TEXT NOT NULL REFERENCES case_record(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    period       TEXT NOT NULL DEFAULT '',
    biz_date     TEXT NOT NULL DEFAULT '',
    voucher_no   TEXT NOT NULL DEFAULT '',
    account      TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    counterparty TEXT NOT NULL DEFAULT '',
    amount_yuan  REAL,
    amount_raw   TEXT NOT NULL DEFAULT '',
    direction    TEXT NOT NULL DEFAULT '',
    client_ref   TEXT NOT NULL DEFAULT '',
    source_id    TEXT NOT NULL REFERENCES source_doc(id),
    UNIQUE(case_id, seq)
);

-- ---------- 案例指标（列报/实际/差异） ----------
CREATE TABLE case_metric (
    id        TEXT PRIMARY KEY,
    case_id   TEXT NOT NULL REFERENCES case_record(id) ON DELETE CASCADE,
    sort_no   INTEGER NOT NULL,
    period    TEXT NOT NULL DEFAULT '',
    item      TEXT NOT NULL,
    reported  TEXT NOT NULL DEFAULT '',
    actual    TEXT NOT NULL DEFAULT '',
    variance  TEXT NOT NULL DEFAULT '',
    unit      TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL REFERENCES source_doc(id),
    UNIQUE(case_id, sort_no)
);

-- ---------- 案例证据 ----------
CREATE TABLE case_evidence (
    id          TEXT PRIMARY KEY,
    case_id     TEXT NOT NULL REFERENCES case_record(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    proves      TEXT NOT NULL DEFAULT '',
    is_external INTEGER NOT NULL DEFAULT 0,
    source_id   TEXT NOT NULL REFERENCES source_doc(id),
    UNIQUE(case_id, seq)
);

-- ---------- 案例违规定性 ----------
-- law_id 指向法规，applied_version_id 指向当年适用版本，current_version_id 指向现行对应版本。
-- 条号引用拆到 case_violation_article，可直接挂到法规库原文。
CREATE TABLE case_violation (
    id                 TEXT PRIMARY KEY,
    case_id            TEXT NOT NULL REFERENCES case_record(id) ON DELETE CASCADE,
    seq                INTEGER NOT NULL,
    law_id             TEXT NOT NULL REFERENCES law_registry(id),
    applied_version_id TEXT NOT NULL REFERENCES law_version(id),
    current_version_id TEXT REFERENCES law_version(id),
    article_no      TEXT NOT NULL DEFAULT '',
    conduct            TEXT NOT NULL DEFAULT '',
    legal_finding      TEXT NOT NULL DEFAULT '',
    source_id          TEXT NOT NULL REFERENCES source_doc(id),
    evolution_note     TEXT NOT NULL DEFAULT '',
    current_note       TEXT NOT NULL DEFAULT '',
    UNIQUE(case_id, seq)
);

-- ---------- 定性引用的法条 ----------
-- role=applied 为当年适用版本的条款，role=current 为现行版本对应条款。
-- article_id 命中法规库原文时指向 law_article；引用非法律文件（如审计准则）时为空。
CREATE TABLE case_violation_article (
    id           TEXT PRIMARY KEY,
    violation_id TEXT NOT NULL REFERENCES case_violation(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    role         TEXT NOT NULL CHECK(role IN ('applied','current')),
    article_no   TEXT NOT NULL,
    clause_no    TEXT NOT NULL DEFAULT '',
    article_id   TEXT REFERENCES law_article(id),
    UNIQUE(violation_id, seq)
);

-- ---------- 案例处罚 ----------
CREATE TABLE case_sanction (
    id          TEXT PRIMARY KEY,
    case_id     TEXT NOT NULL REFERENCES case_record(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    subject     TEXT NOT NULL DEFAULT '',
    action      TEXT NOT NULL DEFAULT '',
    amount      TEXT NOT NULL DEFAULT '',
    legal_basis TEXT NOT NULL DEFAULT '',
    source_id   TEXT NOT NULL REFERENCES source_doc(id),
    UNIQUE(case_id, seq)
);

-- ---------- 主题分类 ----------
CREATE TABLE topic_registry (
    id       TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    category TEXT NOT NULL
);

CREATE TABLE case_topic (
    case_id  TEXT NOT NULL REFERENCES case_record(id) ON DELETE CASCADE,
    topic_id TEXT NOT NULL REFERENCES topic_registry(id),
    PRIMARY KEY(case_id, topic_id)
);

-- ---------- 受控标签词表 ----------
CREATE TABLE tag_value (
    id                   TEXT PRIMARY KEY,
    dimension            TEXT NOT NULL,
    dimension_name       TEXT NOT NULL,
    dimension_definition TEXT NOT NULL DEFAULT '',
    value                TEXT NOT NULL,
    definition           TEXT NOT NULL,
    multi_value          INTEGER NOT NULL DEFAULT 0,
    source_kind          TEXT NOT NULL,
    sort_no              INTEGER NOT NULL,
    UNIQUE(dimension, value)
);

-- ---------- 标签标注（案例 / 法规版本） ----------
-- target_type + target_id 是多态外键，无法用单条 REFERENCES 表达；
-- 引用完整性由 cases/build_db.py 的 validate() 在建库时校验。
CREATE TABLE entity_tag (
    target_type  TEXT NOT NULL CHECK(target_type IN ('case','law_version')),
    target_id    TEXT NOT NULL,
    dimension    TEXT NOT NULL,
    value_id     TEXT NOT NULL REFERENCES tag_value(id),
    source       TEXT NOT NULL,
    confidence   TEXT NOT NULL,
    basis        TEXT NOT NULL,
    model        TEXT NOT NULL,
    annotated_at TEXT NOT NULL,
    PRIMARY KEY(target_type, target_id, dimension, value_id)
);

-- ---------- 案例全文检索 ----------
CREATE VIRTUAL TABLE case_fts USING fts5(
    case_id UNINDEXED,
    title, party, summary, scheme, amount,
    metrics, evidence, violations, articles, verdict, transactions,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- ---------- 索引 ----------
CREATE INDEX idx_law_version_law        ON law_version(law_id, sort_no);
CREATE INDEX idx_law_chapter_version    ON law_chapter(version_id, sort_no);
CREATE INDEX idx_law_article_chapter    ON law_article(chapter_id, sort_no);
CREATE INDEX idx_case_transaction_case ON case_transaction(case_id, seq);
CREATE INDEX idx_case_metric_case       ON case_metric(case_id, sort_no);
CREATE INDEX idx_case_evidence_case     ON case_evidence(case_id, seq);
CREATE INDEX idx_case_violation_case    ON case_violation(case_id, seq);
CREATE INDEX idx_case_violation_law     ON case_violation(law_id, applied_version_id);
CREATE INDEX idx_cv_article_violation   ON case_violation_article(violation_id, seq);
CREATE INDEX idx_cv_article_article     ON case_violation_article(article_id);
CREATE INDEX idx_case_sanction_case     ON case_sanction(case_id, seq);
CREATE INDEX idx_entity_tag_target      ON entity_tag(target_type, target_id);
CREATE INDEX idx_entity_tag_value       ON entity_tag(value_id);
