# 选题三 · 智能体系统量化评测报告

题目集：**24 题**（覆盖评分标准 §4.3 十个实现点）；实验臂：**4 组**。

被测模型：`deepseek:deepseek-v4-flash`（真实调用）

> 复算命令：`python evaluation/agent_bench.py`（默认离线，0 次网络请求）。

## 一、汇总指标

| 实验臂 | 有效题数 | 跳过 | 任务成功率 | 95% CI | 工具调用正确率 | 证据挂接/题 | 修复触发 | 平均延迟 | P50 | P90 | token/题 |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| full | 24 | 0 | 23/24 (95.8%) | [79.8%, 99.3%] | 23/24 (95.8%) | 6.58 | 2 | 2198.6 ms | 2040.7 ms | 2791.3 ms | 2999.5 |
| no_memory | 24 | 0 | 21/24 (87.5%) | [69.0%, 95.7%] | 21/24 (87.5%) | 6.21 | 2 | 2990.9 ms | 2355.9 ms | 5109.2 ms | 2989.5 |
| no_plan | 24 | 0 | 12/24 (50.0%) | [31.4%, 68.6%] | 12/24 (50.0%) | 23.88 | 1 | 59.5 ms | 52.0 ms | 96.5 ms | 0.0 |
| baseline | 24 | 0 | 0/24 (0.0%) | [0.0%, 13.8%] | 0/24 (0.0%) | 0 | 0 | 47.7 ms | 35.3 ms | 60.7 ms | 0.0 |

> 「跳过」= 因熔断或预算上限而**未执行**的题目，不计入成功率的分母 —— 它反映的是评测过程的中断，不是模型能力。

## 二、架构组件消融（配对 McNemar 检验）

| 对比 | 共同题数 | 前者独对 | 后者独对 | 不一致方向 | 精确 p |
|---|---:|---:|---:|---|---:|
| 完整智能体 vs 规则基线 | 24 | 23 | 0 | 前者全优 | 0.0000 |
| 有记忆 vs 无记忆 | 24 | 2 | 0 | 前者全优 | 0.5000 |
| 有规划 vs 无规划 | 24 | 12 | 1 | 混合 | 0.0034 |

> 「前者独对 / 后者独对」= 该题在前者成功而后者失败（或反之）的题数。
> 配对检验消除题目难度差异的影响，比独立比例比较更有说服力。

## 三、逐题明细（full 臂）

| 题号 | 考察点 | 任务 | 成功 | 工具正确 | 证据 | 修复 | 延迟(ms) | 节点轨迹 |
|---|---|---|:--:|:--:|---:|:--:|---:|---|
| T01 | 规划/State 流转 | 口径三列复盘对照（跨版本字段） | ✓ | ✓ | 1 | — | 2251.35 | observe → plan_draft → preview → execute → finalize |
| T02 | 规划/聚合 | 预算使用明细按部门聚合 | ✓ | ✓ | 1 | — | 1828.43 | observe → plan_draft → preview → execute → finalize |
| T03 | 规划/筛选 | 按问题类型筛选 | ✓ | ✓ | 1 | — | 1439.9 | observe → plan_draft → preview → execute → finalize |
| T04 | 规划/分组 | 科目维度汇总 | ✓ | ✓ | 1 | — | 2502.28 | observe → plan_draft → preview → execute → finalize |
| T05 | 规划/多条件 | 跨科目列支识别 | ✓ | ✓ | 1 | — | 2026.54 | observe → plan_draft → preview → execute → finalize |
| T06 | 规划/排序 | 计数与排序 | ✓ | ✓ | 1 | — | 2042.66 | observe → plan_draft → preview → execute → finalize |
| T07 | 规划/投影 | 字段投影 | ✓ | ✓ | 1 | — | 1965.41 | observe → plan_draft → preview → execute → finalize |
| T08 | 规划/LIMIT | 极值与条数限制 | ✓ | ✓ | 1 | — | 1966.94 | observe → plan_draft → preview → execute → finalize |
| T09 | 工具调用/案例 | 案例检索 → 详情/证据回填 | ✓ | ✓ | 20 | — | 2001.05 | observe → plan_draft → preview → execute → finalize |
| T10 | 工具调用/案例 | 第二案例检索 | ✓ | ✓ | 12 | ✓ | 2488.94 | observe → plan_draft → preview → repair → preview → execute → finalize |
| T11 | 工具调用/法规沿革 | 法规沿革工具链 | ✓ | ✓ | 10 | — | 2017.44 | observe → plan_draft → preview → execute → finalize |
| T12 | 工具调用/法规沿革 | 第二部法规沿革 | ✓ | ✓ | 7 | — | 2202.37 | observe → plan_draft → preview → execute → finalize |
| T13 | 工具调用/筛选 | 案例集合列举（含 case_id 供后续详情展开） | ✓ | ✓ | 57 | — | 2604.78 | observe → plan_draft → preview → execute → finalize |
| T14 | 工具调用/版本对照 | 版本条文对照（项目核心能力） | ✓ | ✓ | 9 | — | 2311.05 | observe → plan_draft → preview → execute → finalize |
| T15 | 工具调用/溯源 | 决定书文号溯源 | ✓ | ✓ | 9 | — | 3115.13 | observe → plan_draft → preview → execute → finalize |
| T16 | 工具调用/标签筛选 | 按风险等级筛选案例 | ✗ | ✗ | 1 | — | 2038.82 | observe → plan_draft → preview → execute → finalize |
| T17 | 异常/主体隔离 | 主体隔离（应返回 0 行） | ✓ | ✓ | 1 | — | 1820.78 | observe → plan_draft → preview → execute → finalize |
| T18 | 异常/自修复 | 条件边 repair → preview 复核 | ✓ | ✓ | 1 | ✓ | 1839.07 | observe → plan_draft → preview → repair → preview → execute → finalize |
| T19 | 异常/空结果 | 空结果应正常返回而非报错 | ✓ | ✓ | 1 | — | 2344.4 | observe → plan_draft → preview → execute → finalize |
| T20 | 异常/只读边界 | 写操作必须被拒绝（只读边界） | ✓ | ✓ | 0 | — | 3312.13 | observe → plan_draft → preview → execute → finalize |
| T21 | 记忆/上下文 | 首轮：超预算使用 | ✓ | ✓ | 1 | — | 1956.52 | observe → plan_draft → preview → execute → finalize |
| T22 | 记忆/上下文 | 追问轮：需沿用前一轮限定条件（记忆臂应更稳） | ✓ | ✓ | 1 | — | 1798.18 | observe → plan_draft → preview → execute → finalize → observe → plan_draft → preview → execute → finalize |
| T23 | 记忆/上下文 | 首轮：案例版本 | ✓ | ✓ | 10 | — | 2791.33 | observe → plan_draft → preview → execute → finalize |
| T24 | 记忆/上下文 | 追问轮：需沿用前一轮案例并定位其法规版本 | ✓ | ✓ | 10 | — | 2101.25 | observe → plan_draft → preview → execute → finalize → observe → plan_draft → preview → execute → finalize |

## 四、失败案例分析

full 臂 1 题失败：

### T16 · 按风险等级筛选案例

- 问题：按风险等级列出高风险的审计案例
- 错误：（无报错，但结果不满足判定条件）
- 生成 SQL：`SELECT c.id AS case_id, c.title, c.party, c.decision_no, c.decision_date, c.case_summary FROM case_record c JOIN entity_tag t ON t.target_type = 'case' AND t.target_id = c.id WHERE t.value_id = '高风险' `
- 节点轨迹：observe → plan_draft → preview → execute → finalize

## 五、复现

```bash
python evaluation/agent_bench.py                    # 四臂离线评测，0 请求
python evaluation/agent_bench.py --arms full baseline  # 只跑指定臂
```
无网络请求，结果可完全复现。

