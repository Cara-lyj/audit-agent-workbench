# 面向审计场景的法规版本感知类案检索智能体

研究生期末实验**选题三「小型智能体系统（LangGraph / LangChain）」**的可运行代码与评测产物。
以 LangGraph `StateGraph` 编排七节点状态机，围绕「案发当年适用哪一版法规、依据哪一条」组织
类案检索、SQL 只读执行、证据挂接与当年/现行版本对照；底层为 SQLite + FTS5，双库（内部案例/法规库 + 客户业务库）隔离。

配套报告：`审计场景法规版本感知类案检索智能体_期末实验报告.docx`（单独提交，不在本仓库）。
三类 UML 与运行界面截图见 `docs/uml/`，运行日志见 `data/audit_trail.jsonl`。

---

## 1. 环境准备

```bash
cd <项目目录>
conda create -n audit python=3.10 -y
conda activate audit
python -m pip install -e ".[agent]"
```

Python 3.10 + `langgraph==1.2.25`（见 `pyproject.toml` 的 `[agent]` 组）。
**不配置 API key 时全部走规则链路，零网络请求、零费用**；配置 key 才会调用外部模型并产生计费（见 §5）。

## 2. 一键校验（克隆后先跑这条）

```bash
python scripts/verify_all.py
```

脚本会在本地数据库不存在时自动执行 `python scripts/build_db.py` 构建双库，
并按固定种子灌入 36 条往期案例、10 部法规（55 个版本 / 1660 条条文）与 2 公司 × 4 年虚构客户数据，
然后依次完成法规源码校验、全量单元测试与 DOM 冒烟测试。

单独建库或重建：`python scripts/build_db.py`（`--empty-client` 可建空客户库）。

## 3. 网页演示（老师演示入口）

```bash
python scripts/serve.py --port 8765
```

浏览器打开：

- **`http://127.0.0.1:8765/`** —— 主工作台，可切换「往期案例库」，按业务大类浏览 36 条案例与当年/现行法规对照
- **`http://127.0.0.1:8765/agent`** —— Agent 问答界面，输入问题 → 生成可编辑 SQL 草稿并自检 → 确认执行 → 三块复盘（我司目前的问题 / 往年的问题 / 外部网络案例）→ 导出 Word

健康检查：`curl http://127.0.0.1:8765/api/health`。
> 不能直接双击 `web/static/workbench.html` 或 `qa.html` 用 `file://` 打开，页面需经本地服务取 `/api/...`。

命令行问答（可选）：`python -m agent.ask "康美药业当时依据哪一版证券法？"`

## 4. 复现评测（对应报告第 7 章）

离线、零网络请求，直接产出报告中的检索/端到端/生成/四臂消融数字：

```bash
python evaluation/agent_bench.py                    # 24 题 × 4 臂消融，SEED=20261225
python evaluation/retrieval_eval.py --ablation      # 检索评估与消融
python evaluation/e2e_qa_eval.py                    # 端到端问答准确率（151 题）
python evaluation/generation_eval.py                # 生成端 RAGAS 四维（本地确定性实现）
python -m evaluation                                # 法规版本核心离线评测
```

`agent_bench.py` 默认走规则路径，**不联网**；结果写入 `experiments/results/agent_bench_report.{json,md}`
并追加 `data/audit_trail.jsonl`。报告表 1 的 23/24、21/24、12/24、0/24 与 2999.5 token/题、
2198.6 ms 来自真实模型路径，复现需先预演再开跑：

```bash
python evaluation/agent_bench.py --dry-run --enable-live \
    --provider deepseek --model deepseek-v4-flash --max-calls 80
python evaluation/agent_bench.py --enable-live \
    --provider deepseek --model deepseek-v4-flash \
    --max-calls 80 --max-tokens 600 --fail-fast 3
```

**成本护栏**：`--max-calls`（调用次数硬上限）、`--max-tokens`（输出长度上限）、
`--dry-run`（零花费预演）、`--fail-fast`（连续失败熔断）；开跑前务必先 `--dry-run`。

## 5. API 配置与费用说明

复制 `.env.example` 为 `.env`，填入 `AUDIT_LLM_API_KEY`（`.env` 已由 `.gitignore` 排除，不入库）。
一旦配置 key，网页问答与 `--enable-live` 评测都会向对应 provider 发送请求并计费；
**演示前若不想产生费用，请将 `.env` 中的 `AUDIT_LLM_API_KEY` 留空**，系统自动回退规则链路。

## 6. 目录结构

| 目录 | 职责 |
| --- | --- |
| `agent/` | LangGraph 状态机（`graph.py`）、10 个只读工具（`tools.py`）、SQL 草稿/执行/修复、LLM 客户端、复盘与 Word 导出 |
| `cases/` | 往期案例库与法规库种子、FTS5 检索、标签与标注准则读取 |
| `client/` | 客户库数据模型、虚构测试数据生成器（`sample_data.py`）、Excel 接入 |
| `laws/` | 法规原文解析、版本沿革与生效日判定 |
| `db/` | 双库连接配置、方言适配、审计日志、两库 DDL |
| `evaluation/` | 四臂消融、检索/端到端/生成评估、版本对照与预算护栏 |
| `web/` | HTTP 服务（`app.py`）、页面构建源与静态页面 |
| `scripts/` | 建库、构建资源、启动服务、渲染 UML、完整校验 |
| `tests/` | 单元测试与 DOM 冒烟测试 |
| `docs/uml/` | 类图 / 时序图 / 状态图（SVG + PNG）与工作台运行界面截图 |
| `docs/标注准则.md` | 案例标签判题标准（`cases/tagger.py` 运行时读取） |
| `data/` | 法规原文、构建产物、操作审计日志 `audit_trail.jsonl` |
| `experiments/results/` | 最终评测报表与原始 JSON |

## 7. 运行日志与证据链

`data/audit_trail.jsonl` 记录每次评测/查询的时间、端点、实际 SQL、命中案例与法规、
耗时、状态以及 `session_id` / `trace_id`，可按 `trace_id` 回溯单次四臂评测或一次网页问答。
报告中的量化结论均由 `experiments/results/*.json` 与该文件复算核对。
