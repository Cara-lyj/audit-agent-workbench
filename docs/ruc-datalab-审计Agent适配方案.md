# 人大 ruc-datalab 开源体系 → 审计 Agent 适配方案（摘录与本项目映射）

> 来源：浙江财经大学讲座 PPT + GitHub/HuggingFace/arXiv 公开信息，核实时间 2026-11-22。
> 本文件是**设计参考**，不是本项目的运行依赖。原文由用户提供，这里保留核心结论与可复用点。

---

## 1. 核心结论

- **可行**：DeepAnalyze、EvoOntology 均为 MIT 许可，模型/代码/数据全开源；基座 Qwen3-8B/DeepSeek-R1 系，8B 单卡可跑，适合审计局"数据不出域"。
- **但它们是通用数据科学 Agent，不是审计产品**：主要工作量在审计本体、工具链、语料、工程集成，而非从零造模型。
- **定位**：人机协同辅助（疑点筛查、法规检索、底稿与报告草拟），**定性责任始终在审计人员**。

## 2. 可复用项目

| 项目 | 定位 | 许可 | 本项目怎么用 |
| --- | --- | --- | --- |
| DeepAnalyze | 8B 自主数据科学 Agent，SQL/Python/文件/报告全流程 | MIT | 后续接"模型层"；当前阶段用规则路由占位，接口可插拔 |
| EvoOntology | 自进化本体层，MCP Server，Content/Schema/Tool 三层 | MIT | 借鉴其 Term / Mapping / Constraint / Evidence 四类节点思想 → 本项目 `agent/ontology.py` |
| DeepPrep | 自主数据准备，算子树 + 回滚 | MIT | 仅借鉴思路，不依赖（仓库刚公开） |
| CoDA-Bench | 1009 任务、Linux 沙箱评测基准 | MIT | 借鉴评测方法论 → 本项目 `experiments/` 的做法 |

链接：
- https://github.com/ruc-datalab/DeepAnalyze
- https://huggingface.co/RUC-DataLab/DeepAnalyze-8B
- https://github.com/ruc-datalab/EvoOntology
- https://github.com/ruc-datalab/CoDA-Bench

## 3. 架构映射（原文三层 → 本项目的落地位置）

```
原文：Agent + Ontology + Environment
本项目：
  Agent 层    → agent/router.py + agent/agent.py（当前规则版，预留 LLM 接口）
  Ontology 层 → agent/ontology.py（Term/Mapping/Constraint/Evidence）
  Environment → cases/query.py、client/query.py、laws/registry.py（已建好的只读查询层）
  Data        → 本文件夹内 3 个 SQLite + laws.json
```

## 4. 有界自主（Bounded Autonomy）

原文要点，本项目已贯彻：

- **执行自主**：只读查询自动完成，无需逐步指挥。
- **决策自主收归人**：不定性、不给处理处罚意见、不签发文书；只给证据和检索结论。
- **算子算数、模型定性**：金额与数字一律由代码/算子从库里取，不让模型口算。
- **Evidence 强制挂接**：每条回答带 `source_doc.url` / 版本 / 条号 / 表名，支持事后复核。
- **工具白名单**：只调用已注册的只读查询工具，不执行任意代码，不访问网络。

原文的完整十档硬件配置、信创路线、成本估算等见用户原始材料；本阶段不涉及 GPU 部署。

## 5. 本项目的阶段对应关系

| 原文阶段 | 本项目状态 |
| --- | --- |
| 阶段 0 选型验证 | ✅ 已完成：本地案例库/法规库/客户库检测骨架 + 回归测试 |
| 实验基线 | ✅ 已完成：`experiments/` 溯源对照实验，4/4 判据通过 |
| 阶段 1 单场景 POC | 🔄 进行中：法规检索 + 案例溯源的 **Agent 问答原型**（`agent/`） |
| 阶段 2 接 DeepAnalyze-8B | ⏸ 未开始：需 GPU / vLLM / 内网模型，等 POC 验证后再谈 |

**下一步（原文路线）**：POC 稳定后，把 `agent/router.py` 的规则路由替换成 DeepAnalyze-8B 的函数调用/工具调用，
`agent/tools.py` 改造成标准 MCP Tool，即可平滑升级，不必重做数据层。
