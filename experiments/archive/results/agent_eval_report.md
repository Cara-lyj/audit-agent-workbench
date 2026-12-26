# 智能体系统量化评测报告（选题三）

被测模型：`deepseek-flash`（LangGraph 编排组）；基线：规则草稿 + SqlFlow（无状态机/无记忆/无模型）。
数据说明：业务数据为模拟 Excel、案例库为占位数据；本报告衡量系统能力，不代表真实审计结论。

## 1. 汇总指标

| 指标 | LangGraph 编排组 | 规则基线组 |
|---|---:|---:|
| 任务成功率 | 85.7% (6/7) | 42.9% (3/7) |
| 工具调用正确率 | 85.7% (6/7) | 42.9% (3/7) |
| 平均延迟 | 3269.3 ms | 5.6 ms |
| P50 / 最大延迟 | 1807.2 / 7389.07 ms | 3.0 / 12.81 ms |
| 证据挂载总数 | 12 | 4 |
| 条件边修复触发 | 1 次 | 0 次（基线无修复条件边） |
| Token 消耗 (prompt/completion/total) | 4503 / 1394 / 5897 | 0 / 0 / 0 |

## 2. 逐题明细（LangGraph 组）

| 编号 | 任务 | 成功 | 工具/证据 | 延迟(ms) | 修复 | 节点轨迹 |
|---|---|:---:|:---:|---:|:---:|---|
| T1 | 口径三列复盘对照 | ✓ | ✓ (1) | 788.3 | 否 | observe → plan_draft → preview → execute → finalize |
| T2 | 预算使用明细按部门聚合 | ✓ | ✓ (1) | 1807.18 | 否 | observe → plan_draft → preview → execute → finalize |
| T3 | 按问题类型筛选 | ✓ | ✓ (1) | 5440.44 | 否 | observe → plan_draft → preview → execute → finalize |
| T4 | 案例检索 → 详情/证据回填 | ✗ | ✗ (0) | 7389.07 | 否 | observe → plan_draft → preview → execute → finalize |
| T5 | 法规沿革工具链 | ✓ | ✓ (7) | 4658.78 | 否 | observe → plan_draft → preview → execute → finalize |
| T6 | 主体隔离（应返回 0 行） | ✓ | ✓ (1) | 1249.87 | 否 | observe → plan_draft → preview → execute → finalize |
| T7 | 条件边 repair → preview 复核 | ✓ | ✓ (1) | 1551.16 | 是 | observe → plan_draft → preview → repair → preview → execute → finalize |

## 3. Case Study

### 典型案例（成功） · T1 口径三列复盘对照
- 问题：复盘问题流水的当年适用口径和现行口径
- 实际 SQL：`SELECT id, issue_type, voucher_no, budget_no, applied_rule, current_rule, rule_evolution FROM issue_log LIMIT 20`
- 节点轨迹：observe → plan_draft → preview → execute → finalize
- 结果：成功，8 行，证据 1 条，延迟 788.3 ms
- 错误：无

### 失败/退化案例 · T4 案例检索 → 详情/证据回填
- 问题：查康美药业案例的处罚与当年适用法规
- 实际 SQL：`SELECT c.id AS case_id, c.title, c.party, c.decision_no, c.decision_date, c.case_summary, cv.law_id, r.name AS law_name, cv.applied_version AS applied_version_label, cv.current_version AS current_version_label, lv.event_date, lv.status, lv.version_label FROM case_record c LEFT JO`
- 节点轨迹：observe → plan_draft → preview → execute → finalize
- 结果：失败，0 行，证据 0 条，延迟 7389.07 ms
- 错误：OperationalError: no such column: cv.applied_version
