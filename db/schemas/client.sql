-- 审计业务库（数据集市）SQLite 结构定义
-- 单层 DWD：dwd_transaction 为通用清洗明细；budget_item / budget_usage / issue_log
-- 为按甲方业务表接入的三张专用明细表，不做 ODS / DWS / ADS。
-- 本库用于接甲方业务数据，与内部案例/法规库（db/audit_internal.db）物理隔离。
--
-- 设计原则：
--   1. 一行一条业务记录，金额一律转为数值（元）便于查询；
--   2. 甲方原始行全文保留在 extra_json._raw / raw_json，清洗结果可回溯原文；
--   3. 批次来源信息（批次号/系统/文件名）直接冗余在行上，不设批次表；
--   4. 全部写入使用参数化 SQL，禁止字符串拼接；
--   5. 三张业务表均带 entity_name（主体隔离列）；budget_item 按**预算下达主体**
--      归属，同一预算编号只属于一家公司，跨公司 JOIN 不会串。

PRAGMA foreign_keys = ON;

DROP TABLE IF EXISTS dwd_transaction;

-- ---------------------------------------------------------------
-- DWD 层：清洗明细
-- ---------------------------------------------------------------

-- 审计明细事实表：一行一条业务记录，围绕审计问题查询的公共字段铺开
-- 甲方具体字段通过 extra_json 保留，不丢原始信息
CREATE TABLE dwd_transaction (
    id            TEXT PRIMARY KEY,
    batch_id      TEXT NOT NULL DEFAULT '',  -- 接入批次号（普通列，不设批次表）
    source_system TEXT NOT NULL DEFAULT '',  -- 甲方系统标识，如 "用友-U8" / "SAP"
    source_name   TEXT NOT NULL DEFAULT '',  -- 数据文件名或接口名
    entity_name   TEXT NOT NULL,             -- 被审计主体 / 公司名称
    entity_code   TEXT NOT NULL DEFAULT '',  -- 统一社会信用代码（推荐用于跨库关联）
    period        TEXT NOT NULL DEFAULT '',  -- 会计期间，统一 YYYY-MM
    biz_date      TEXT NOT NULL DEFAULT '',  -- 业务发生日期，统一 YYYY-MM-DD
    account       TEXT NOT NULL DEFAULT '',  -- 会计科目
    amount_yuan   REAL,                      -- 金额数值（元），可为 NULL 表示无法解析
    amount_raw    TEXT NOT NULL DEFAULT '',  -- 原始金额文本，便于核对
    biz_type      TEXT NOT NULL DEFAULT '',  -- 业务类型 / 凭证类型（如 预算 / 报销）
    counterparty  TEXT NOT NULL DEFAULT '',  -- 交易对手方
    voucher_no    TEXT NOT NULL DEFAULT '',  -- 凭证号
    extra_json    TEXT NOT NULL DEFAULT '{}', -- 甲方其余原始字段 + _raw 原始行全文
    quality_flag  TEXT NOT NULL DEFAULT 'ok', -- ok / amount_missing / field_missing
    cleaned_at    TEXT NOT NULL
);

CREATE INDEX idx_dwd_txn_entity_period ON dwd_transaction(entity_name, period);
CREATE INDEX idx_dwd_txn_amount ON dwd_transaction(amount_yuan);
CREATE INDEX idx_dwd_txn_batch ON dwd_transaction(batch_id);

-- ---------------------------------------------------------------
-- 甲方业务表：预算条目（按预算下达主体归属）
-- ---------------------------------------------------------------
CREATE TABLE budget_item (
    id              TEXT PRIMARY KEY,       -- 预算编号，如 BUD-2024-001
    batch_id        TEXT NOT NULL DEFAULT '',
    source_name     TEXT NOT NULL DEFAULT '',
    entity_name     TEXT NOT NULL,          -- 预算归属主体（主体隔离列）
    project_name    TEXT NOT NULL DEFAULT '', -- 预算项目名称
    owner_dept      TEXT NOT NULL DEFAULT '', -- 归口部门
    budget_account  TEXT NOT NULL DEFAULT '', -- 预算科目
    budget_year     TEXT NOT NULL DEFAULT '',
    budget_period   TEXT NOT NULL DEFAULT '',
    amount_yuan     REAL,                    -- 预算金额（元）
    fund_source     TEXT NOT NULL DEFAULT '', -- 资金来源
    approve_date    TEXT NOT NULL DEFAULT '', -- 下达日期 YYYY-MM-DD
    rule_version    TEXT NOT NULL DEFAULT '', -- 适用口径版本
    status          TEXT NOT NULL DEFAULT '',
    remark          TEXT NOT NULL DEFAULT '',
    raw_json        TEXT NOT NULL DEFAULT '{}', -- 原始 Excel 行全文
    cleaned_at      TEXT NOT NULL
);

-- ---------------------------------------------------------------
-- 甲方业务表：预算使用明细（凭证级，使用单位即主体）
-- ---------------------------------------------------------------
CREATE TABLE budget_usage (
    id              TEXT PRIMARY KEY,       -- 凭证号，如 PZ-2024-0001
    batch_id        TEXT NOT NULL DEFAULT '',
    source_name     TEXT NOT NULL DEFAULT '',
    entity_name     TEXT NOT NULL,          -- 使用单位（主体隔离列）
    voucher_no      TEXT NOT NULL DEFAULT '',
    biz_date        TEXT NOT NULL DEFAULT '', -- 记账日期 YYYY-MM-DD
    period          TEXT NOT NULL DEFAULT '', -- 会计期间 YYYY-MM
    budget_no       TEXT NOT NULL DEFAULT '', -- 关联 budget_item.id
    use_dept        TEXT NOT NULL DEFAULT '', -- 使用部门
    expense_account TEXT NOT NULL DEFAULT '', -- 费用科目
    purpose         TEXT NOT NULL DEFAULT '', -- 摘要/用途
    amount_yuan     REAL,                    -- 金额（元）
    counterparty    TEXT NOT NULL DEFAULT '', -- 交易对手
    handler         TEXT NOT NULL DEFAULT '', -- 经办人
    approver        TEXT NOT NULL DEFAULT '', -- 审批人
    doc_type        TEXT NOT NULL DEFAULT '', -- 单据类型
    rule_version    TEXT NOT NULL DEFAULT '', -- 适用口径版本
    remark          TEXT NOT NULL DEFAULT '',
    raw_json        TEXT NOT NULL DEFAULT '{}',
    cleaned_at      TEXT NOT NULL
);

CREATE INDEX idx_budget_usage_entity ON budget_usage(entity_name, period);
CREATE INDEX idx_budget_usage_budget ON budget_usage(budget_no);
CREATE INDEX idx_budget_item_entity ON budget_item(entity_name, budget_year);

-- ---------------------------------------------------------------
-- 甲方业务表：问题流水（不同 sheet 按 issue_type 区分）
-- 口径三列用于审计后复盘：当年适用口径 / 现行口径 / 口径演变
-- ---------------------------------------------------------------
CREATE TABLE issue_log (
    id              TEXT PRIMARY KEY,       -- 问题编号，如 WT-2024-001
    batch_id        TEXT NOT NULL DEFAULT '',
    source_name     TEXT NOT NULL DEFAULT '',
    entity_name     TEXT NOT NULL,          -- 涉及单位（主体隔离列）
    period          TEXT NOT NULL DEFAULT '', -- 检查期间 YYYY-MM
    issue_type      TEXT NOT NULL DEFAULT '', -- 来源 sheet：超预算使用/跨科目列支/重复报销/无预算支出
    voucher_no      TEXT NOT NULL DEFAULT '', -- 涉及凭证号，关联 budget_usage.id
    budget_no       TEXT NOT NULL DEFAULT '', -- 关联 budget_item.id
    amount_yuan     REAL,                    -- 问题金额（元）
    description     TEXT NOT NULL DEFAULT '', -- 问题描述
    applied_rule    TEXT NOT NULL DEFAULT '', -- 当年适用口径
    current_rule    TEXT NOT NULL DEFAULT '', -- 现行口径
    rule_evolution  TEXT NOT NULL DEFAULT '', -- 口径演变
    status          TEXT NOT NULL DEFAULT '', -- 处理状态
    raw_json        TEXT NOT NULL DEFAULT '{}',
    cleaned_at      TEXT NOT NULL
);

CREATE INDEX idx_issue_log_entity ON issue_log(entity_name, period);
CREATE INDEX idx_issue_log_voucher ON issue_log(voucher_no);
