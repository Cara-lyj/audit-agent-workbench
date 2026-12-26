# 内审工作台

往期案例库 + 法规库 + 客户库检测 + **本地 Agent 问答**，纯 Python 标准库实现，内网可离线运行。

**定位**：审计结束后的复盘 / 质量复核 / 监管追责工具——用当时适用的口径评价过去的处理，
避免拿现行标准倒推（后见偏差）。不是审计现场的作业辅助。实验设计与依据见 `docs/追溯实验_一页纸.md`。

所有数据、代码、文档、实验产物都在本文件夹内，不依赖外部网络，也不向公网发送任何数据。

---

## 1. 怎么运行（先看这里）

### 方式 A：VSCode 里启动（推荐）

用 VSCode 打开 `内审工作台` 文件夹（不是 GNN 根目录），然后：

- `Ctrl+Shift+P` → 输入 `Tasks: Run Task` → 选 **「启动内审工作台服务」**
- 服务在下方专用终端启动后，浏览器打开 **http://127.0.0.1:8765/**

`.vscode/settings.json` 已把解释器指定为 conda 的 `audit` 环境
（`C:\Users\Cara\anaconda3\envs\audit\python.exe`，Python 3.10.21，已验证可跑）。
任务配置在 `.vscode/tasks.json`，另有「运行全部测试」「运行溯源实验」「命令行问答」三个任务。

> 终端面板不要关，关掉 = 服务停止。

### 方式 B：命令行手动启动

在 VSCode 终端（已激活 audit 环境）里：

```bat
python scripts\serve.py
```

浏览器打开 **http://127.0.0.1:8765/**（主工作台，顶部有「Agent 问答」入口）
Agent 工作台：**http://127.0.0.1:8765/agent**（对话式，输入框在底部；两个页签：对话 / 数据字典·查询台）

Agent 工作台的两个页签：
- **对话**（单一入口：发送 → SQL 草稿自检 → 你确认 → 三块复盘）：
  0. 输入框**只有「发送」一个按钮**，不再有额外的复盘入口，也不再按关键词自动分流——
     任何问题都走同一条链路，避免"同一个问题两个答案"。
  1. 输入问题 → 先**按需语义检索**：只从真实库里取与问题相关的表/字段（不是整份数据字典），
     草稿卡里可展开看命中的表和依据；这一步产出的紧凑 `schema_hint` 就是接真 LLM 时喂给模型的唯一 schema 上下文；
  2. 系统**生成 SQL 草稿**并**自检**（走真实只读执行器），草稿卡上明确显示
     「✓ 系统自检通过 · 预览 N 行」或「系统自检未通过 + 可选修复候选」；SQL 可直接编辑，可选库、选匹配方式；
  3. 点「按此 SQL 检索」→ 按你确认的 SQL 执行，并用结果行里的 `case_id` / `law_id`
     **重新匹配往期案例与法规沿革**（改 SQL，匹配结果跟着变）→ 给出结论、证据链、工具调用 SQL；
  4. 结果卡下方自动追加**审计后复盘三块**（`/api/review/full`）：
     ① **我司目前的问题**（按会话主体隔离，含当年制度口径 vs 现行口径、当年法规 vs 现在法规双栏对照）；
     ② **往年的问题**（内部案例库真实往期案例：**按问题类型分组，每组只主推「匹配度最高」的一条**
        ——本主体自己的历史审计问题按「同类问题」优先呈现，他司公开判例降级为参考类附列；
        每条含定性依据的当年版本条文 vs 现行版本条文原文、演变说明、处罚决定；
        优先按 SQL 命中的 `case_id` 精确匹配，无命中才按问题类型语义匹配）；
     ③ **外部网络案例**（实时检索审计署官网同类问题，不入库，带官方原文链接与同样的当年/现行法规对照）；
  5. **SQL 报错时自动诊断并给候选修正**（字段名/表名近似、中文标点、多余逗号等）：
     候选都经只读执行器实测可执行，点「应用并重跑」才生效，**不静默替换**；安全类拒绝（写操作/未登记表）
     不给绕过方案。确认后导出 Word（问题 / 确认的 SQL / 结果表 / 匹配案例 / 结论 / 证据 / 边界声明）。
     顶部有「生成SQL → 按SQL检索 → 导出Word」三阶段进度。`/api/agent/ask` 一步式问答仍保留兼容。
- **数据字典 · SQL 查询台**（两视图合一，避免重复展示表结构）：
  默认按**业务分组**展示真实表（客户账 / 案例库 / 法规库 / 主题·标签·出处，共 17 张，每表只出现一次）——
  表名、字段、DDL、行数从本地库实时读取，点表展开字段并可**一键把标准 SELECT 填进查询台**（自动切对库）；
  查询台支持自己写 SQL 直接运行，安全约束（只读 / 白名单 / LIMIT）紧凑展示在旁。
  数仓分层（ODS / DWD / DIM / ADS）保留为**数据架构折叠区**：给想看血缘与分层逻辑的人按需展开，
  ADS 无独立物理表，如实标注为「查询时生成 · 无物理表」。

支持分享链接：`/agent?q=问题` 直接发起提问，`/agent?view=dictView` 直达数据字典；
`view=sqlView` 为旧链接，自动映射到数据字典页签。

> ⚠️ **不能直接双击 `web/static/workbench.html`**。页面通过 `fetch('http://127.0.0.1:8765/api/...')` 取数据，
> 用 `file://` 打开时没有服务，页面会空白或全部显示"加载失败"。
> 如果地址栏已停在 `file:///...`，关掉那个标签页，重新输入 `http://127.0.0.1:8765/`。

### 方式 C：命令行 Agent 问答（不需要浏览器）

```bat
python -m agent.ask "康美药业当时依据哪一版证券法？"
```

### 验证服务是否正常

```bat
curl http://127.0.0.1:8765/api/health
```

返回 `{"ok": true, ...}` 即正常。若失败：① 端口 8765 被占用；② 没启动服务；③ Python 未加入 PATH。

### 操作审计日志与服务治理

服务给每次查询/导出写一条 **append-only** 审计记录（`data/audit_trail.jsonl`，不写业务库），
记录时间、会话 ID、客户端 IP、端点、问题、实际执行的 SQL、命中案例/法规、导出文件名、证据数、耗时与状态。
证据链从此覆盖"答案"之外的**查询行为本身**。查看：

```bat
curl "http://127.0.0.1:8765/api/audit?limit=50"
```

**四步链路贯穿（trace_id）**：一次问答从「问 → 查（草稿 SQL + 口径依据）→ 改（人工编辑）
→ 出（Word）」用同一个 `trace_id` 串起来。前端在提问时生成链路 ID，`/api/agent/draft`、
`/api/agent/execute`、`/api/report/word` 全程携带；`execute` 会记录「草稿 SQL → 实际执行 SQL」
的编辑差异（`draft_sql` / `edit_note`）。Word 报告据此新增三节：**草稿 SQL 与编辑说明**、
**口径依据**（本次语义检索命中的表/字段用途）、**操作轨迹**（按时间排列的链路留痕）。
按链路回溯：

```bat
curl "http://127.0.0.1:8765/api/audit?trace=<trace_id>&limit=50"
```

治理参数（可用环境变量覆盖，见 `/api/health` 的 `governance` 字段）：
`AUDIT_SESSION_TIMEOUT`（默认 1800 秒空闲）、`AUDIT_MAX_CONCURRENCY`（默认 16）、
`AUDIT_MAX_BODY_BYTES`（默认 2MB）、`AUDIT_TRAIL_PATH`（日志路径）。
会话 cookie 仅用于把同一次浏览的查询关联起来（`HttpOnly`/`SameSite=Lax`，空闲超时自动续期），
**不是身份认证**——当前服务无登录与权限，不要暴露到公网。

---

## 2. 目录结构（代码设计）

系统只有**两个库**（两个账户/连接），地址统一在 `db/config.py` 配置。目录按**技术职责 + 业务域**分层：入口集中在 `scripts/`，HTTP 接口集中在 `web/`，数据与生成产物集中在 `data/`，业务域各自独立。

| 目录 / 文件 | 职责 | 数据文件 |
| --- | --- | --- |
| `scripts/` | **统一可执行入口**：`serve.py` 启服务、`build_db.py` 建库、`build_assets.py` 构建页面、`run_tests.py` 跑全量测试 | — |
| `web/` | **接口层**：`app.py` 放 HTTP 路由、会话与审计治理；`source/` 是页面构建源文件；`static/` 是服务提供的页面 | — |
| `db/` | **存储基础设施**：`config.py` 双库连接与驱动注册、`dialect.py` SQL 方言、`audit_log.py` 审计日志；`schemas/` 存两库 DDL | `db/audit_internal.db`、`db/audit_client.db` |
| `agent/` | **Agent 域**：本体、语义检索、SQL 草稿/执行/修复、路由、工具、Word 导出；`review.py` 公司问题与当年/现行法规对照、`history.py` 往期案例检索、`external.py` 审计署外部检索 | — |
| `cases/` | **历史案例域**：事实、证据、违规、处罚、法规映射、溯源、标签；`seed/` 为案例种子 | — |
| `client/` | **客户数据域**：DWD 清洗明细单层 + 预算条目/使用明细/问题流水三表；`sample_data.py` 生成 2 公司 × 4 年虚构数据，`ingest_excel.py` 接入甲方三张 Excel | — |
| `laws/` | **法规域**：`registry` / `builder` / `validator` / `db_seed` 解析校验代码 | — |
| `data/` | **数据与产物**：`laws_raw/` 法规原文、`generated/` 构建产物、`audit_trail.jsonl` 审计日志 | — |
| `evaluation/` | **唯一评测包**：`version_rules.py` 统一版本口径、`budget.py` 预算护栏与后端、`core.py` 核心冒充率评测、`diagnostic.py` 诊断题库、`conclusion.py` 离线结论；统一入口 `python -m evaluation` | `experiments/results/` |
| `experiments/` | 仅保留 `results/`（当前有效报表与离线回放数据源）与 `archive/`（历史实验脚本、设计文档与历史结果，仍可复跑但不混主线） | `experiments/results/`、`experiments/archive/results/` |
| `tests/` | 全部单元测试、DOM 冒烟、服务 API 与治理测试 | — |
| `docs/` | 设计说明与外部方案摘录 | — |
| `pyproject.toml` / `requirements.txt` | 项目元信息、Python 版本、可选数据库驱动与测试依赖 | — |

服务统一由 `scripts/serve.py` 启动（转发到 `web.app`），旧入口 `cases/serve.py` 已移除。

### 设计原则

- **源码与产物分离**：法规原文在 `data/laws_raw/`，经 `laws/` 构建器校验后生成 `data/generated/` 与 `web/static/workbench.html`。
- **入口与实现分离**：`scripts/` 只负责启动参数与导入路径，路由实现在 `web/app.py`，业务能力分别来自 `agent` / `cases` / `client` / `laws` / `db`。
- **一个功能域一个文件夹**：`cases` / `laws` / `client` / `agent` 各管一类业务；所有 `.db` 与 schema 只在 `db/`。
- **查询层只读**：所有 `query.py` 都开 `PRAGMA query_only = ON`，Agent 只调用查询层，不直接写库。
- **每个结论可溯源**：案例事实 → `source_doc.url`；法规 → `law_version` + `law_article`；定性条款 → `case_violation_article` → 法规库原文。
- **法规 ⇄ 案例双向可查**：案例定性直接外键指向 `law_version`（当年适用版与现行版），条号引用经 `case_violation_article` 挂到 `law_article` 原文；法规也可反查引用过它的全部案件（`GET /api/law/<L09>/cases`）。
- **法规层唯一事实源**：`laws/registry.py` + `data/laws_raw/*.md` 是法规正文与沿革的唯一来源，`laws/db_seed.py` 负责转成库内行；案例种子不再自带法条正文，也不维护第二套法规登记。
- **属性标签受控且瘦身**：标签只留两个需要语义判断的维度（案件性质、地区），不是自由文本，只能取 `tag_value` 里的受控值；每条标注都留 `source`（库内字段抽取 / 模型推断）、`confidence` 和 `basis`（依据案例哪个字段）。地区库内无字段，标为推断且降置信。金额规模、年代、处罚规模、主体类型四个规则维度直接存 `case_record` 普通字段（`amount_scale` / `era` / `penalty_scale` / `subject_types`），不走标签体系。

### 案例属性标签（给大模型用的对应层）

大模型不会凭空知道"这个案例是什么性质、在哪个地区"，所以把这两个语义维度结构化；其余四个维度库里有结构化字段，规则直接算：

| 维度 | 存储 | 受控值 | 来源 |
| --- | --- | --- | --- |
| 案件性质 | `entity_tag`（可多选） | 财务造假 / 资金占用 / 信息披露违规 / 审计未勤勉尽责 / 会计资料虚假 | 库内 `case_summary`、`scheme`、`case_violation`，**模型打标** |
| 当事人所在地区 | `entity_tag` | 广东 / 宁夏 / 北京 / 其他 | **模型推断，需复核**（库内无地区字段） |
| 涉案金额规模 | `case_record.amount_scale` | 超大额 / 大额 / 中额 / 小额 / 不适用 | 库内 `amount_text`、`case_metric`，规则算 |
| 处罚金额规模 | `case_record.penalty_scale` | 重罚 / 中罚 / 轻罚 | 库内 `case_sanction`，规则算 |
| 责任主体类型 | `case_record.subject_types` | 上市公司 / 会计师事务所 / 自然人（逗号分隔多值） | 库内 `party`、`case_sanction.subject`，规则算 |
| 年代 | `case_record.era` | 1990年代 / 2000年代 / 2010年代 / 2020年代 | `decision_date`，规则算 |

**只用两张表**：`tag_value`（词表，维度作为普通列）和 `entity_tag`（标注，案例与法规版本共用，靠 `target_type` 区分）。词表 9 行（2 维度），标注 90 条（案例 70 + 法规版本 20）。删掉了原来的维度表、标签关系表（仅 1 行）、LLM 提案表（0 行），以及 4 个规则维度的 15 个词表值和 122 条标注。

**法规版本也打标签**：20 个重点版本共 20 条标注（case_nature 维度），重点覆盖已废止的往期版本。这样案例和当年适用的法规版本靠**同一个 value_id** 连通——问"财务造假案例当时适用什么法"，`NAT_FRAUD` 同时命中 20 个案例和 4 个法规版本（其中 3 个已废止）。

所有标注固化在 `cases/seed/tags.py`，重跑 `python scripts/build_db.py internal` 完全复现，**不依赖外部 API**；要改标签改种子文件，不要在库里手改。标签只在数据层与问答/API 中使用，前端不展示。

口语到受控值的归一表在 `agent/ontology.py` 的 `TAG_ALIASES`（一处维护），所以问"审计失败的案例""广东的财务造假案例"会归一到标签再筛案例，不让模型自己造标签值。相关接口：

```
GET /api/tags                       # 全部维度与受控值
GET /api/tags/summary               # 各标签值在案例/法规版本上的分布
GET /api/case/<id>/tags             # 单案例标签（含依据/置信度）
GET /api/cases?tag_value=REG_GD     # 按标签筛案例
GET /api/agent/semantics?q=虚增收入的手法  # Observer：按需检索相关表/字段（不做全量注入）
GET /api/agent/draft?q=虚增收入的手法   # SQL 优先流程第一步：生成可编辑 SQL 草稿 + 预览 + 语义命中
POST /api/agent/execute                 # 第二步：按确认 SQL 执行并重新匹配案例/法规；报错附带已验证的修复候选
GET /api/agent/ask?q=审计失败的案例    # 一步式问答（兼容保留）
GET /api/agent/ask?q=财务造假当时适用的法规版本   # 同标签反查法规（含往期）
GET /api/agent/ask?q=已废止的往期法规涉及信息披露违规  # 只看已废止版本

# 审计后复盘三块（对话框确认 SQL 后自动汇总）
GET /api/review/full?types=超预算使用,重复报销   # 一次返回：我司目前的问题 + 往年的问题 + 外部网络案例
GET /api/review/full?cases=RCA01,RCA03           # 按 SQL 命中的 case_id 精确取往期案例
GET /api/review/full?years=2024                  # 把「本次提问命中」精确到年度（其余年度卡折叠）
GET /api/review/company                         # 仅公司问题 + 当年/现行法规（兼容保留）
GET /api/review/external?issue_type=超预算使用    # 仅审计署外部检索（兼容保留）
# 往期案例按会话绑定主体隔离：私有往期案例只对归属主体可见，跨主体按「不存在」处理

# Agent 工作台（透明化与导出）
GET /api/data/catalog             # 业务分组目录（客户账/案例库/法规库/主题标签，页面默认视角）
GET /api/data/layers              # ODS/DWD/DIM/ADS 分层 + 真实表结构（数据架构折叠区，按需加载）
GET /api/sql/document             # 白名单表 + 安全约束（供 SQL 查询台展示）
POST /api/sql/run                 # 执行用户修改后的只读 SQL（走受限执行器）
POST /api/report/word             # 把一次问答导出为 .docx（标准库生成，无第三方依赖）
```

---

## 3. 数据流

```
data/laws_raw/*.md ──laws/builder──> data/generated/laws.json
cases/seed/*.py ──┐
data/laws_raw/*.md ─┐
cases/seed/*  ─┴── scripts/build_db.py ──> db/audit_internal.db ──> web/app.py ─> web/static/workbench.html
                  │   （内部库 16 表 + FTS）    │                   ├─> /api/law/<id>/cases
                  │                            │                   └─> /api/agent/ask ─> agent/
                  └─> tag_value（词表） / entity_tag（案例+法规版本标注）

db/schemas/client.sql ── scripts/build_db.py ──> db/audit_client.db（DWD 单层 + 预算三表）
                                         client/ingest.py 接入甲方数据 → DWD 明细
                                         client/seed_demo.py 演示数据（默认灌入）
                                         client/sample_data.py 生成虚构三张 Excel（2 公司 × 4 年）
                                         client/ingest_excel.py 三张 Excel → 预算条目/使用明细/问题流水
```

所有代码经 `db/config.py` 按 `internal` / `client` 两个名字取库连接，不写死路径；
方言差异集中在 `db/dialect.py`，切 Oracle / MySQL 只需改这两处。

---

## 4. 常用命令

```bat
python scripts/serve.py              :: 启动本地服务（8765 端口）
python scripts/build_assets.py       :: 校验法规源码并重建页面
python scripts/build_db.py           :: 一次重建两个库（内部库 + 客户库）
python scripts/build_db.py internal  :: 只重建内部库
python scripts/build_db.py client    :: 只重建客户库（带演示数据）
python scripts/build_db.py --check-only :: 只校验种子数据，不写库
python scripts/run_tests.py          :: 跑全部回归测试（461 项；需先装 [agent] 依赖组）
python scripts/verify_all.py         :: 构建校验 + 回归测试 + DOM 冒烟（需 node）
python -m evaluation                 :: 核心评测离线回放（默认零网络，出核心报表与四层量尺）
python -m evaluation --dry-run       :: 27 题 × 2 模式调用计划预演（0 请求）
python -m evaluation --self-test     :: 版本判定口径自检
python -m evaluation diagnostic --dry-run :: 诊断评测单模式预演
python -m evaluation conclusion      :: 从已落盘回答重算结论报告（0 请求）
python -m agent.ask "你的问题"        :: Agent 问答
```

历史实验（溯源、50 题金标准、本体门控、人在回路、版本感知 A/B、可追溯性、Agent 编排）
已归入 `experiments/archive/`，命令中的路径相应加 `archive/`（如
`python experiments/archive/run_experiment.py`）；其输出统一写入 `experiments/archive/results/`。

### LangGraph 编排层（选题三交付）

`agent/graph.py` 用 LangGraph `StateGraph` 把「按需语义检索 → 可编辑 SQL 草稿 →
预览校验 → 条件边自修复 → 人工确认（interrupt） → 执行与证据回填」建成状态机；
`AuditState` 贯穿全图，`InMemorySaver` 作 checkpointer 支持中断恢复与记忆。
底层白名单、主体隔离、证据挂接全部复用 `SqlFlow` / `ToolRegistry`，不影响原有两步式接口。

- 交互接口：`GET /api/graph/draft?q=...`（运行至 `human_confirm` 中断，返回 `thread_id`）
  → `POST /api/graph/confirm`（`{"thread_id": ..., "sql": ...}` 恢复执行）
- 三类 UML 图（类图 / 时序图 / 状态图）：`docs/uml/图1_类图.svg`、`图2_时序图.svg`、`图3_状态图.svg`，`python scripts/render_uml.py` 重出 PNG
- 量化评测：`evaluation/agent_bench.py`（24 题 × 4 臂真模型消融），报告 `experiments/results/agent_bench_report.md`
- 依赖：在项目根目录执行 `python -m pip install -e ".[agent]"`（装 `langgraph==1.2.25` 等）；**未安装时 `verify_all.py` 会因 `web/app.py` 及对应测试缺 langgraph 报 17 个 `ModuleNotFoundError`**，复现测试前必须先装

### 接入真模型（可选，规则路由是无 key 时的默认）

不配 key 时全部走规则路由，零外部依赖；配了 key 才启用模型路由与模型生成 SQL。只用标准库发请求。

推荐把 `.env.example` 复制为 `.env`，填入 `AUDIT_LLM_API_KEY`（`.env` 已在 `.gitignore` 中，不会被提交），
保存后下一次请求即生效，无需重启服务；也可用环境变量覆盖：

```bash
export AUDIT_LLM_PROVIDER=deepseek       # openai / dashscope / qianwen / deepseek
export AUDIT_LLM_API_KEY=你的key
export AUDIT_LLM_MODEL=deepseek-flash    # 可选，覆盖 provider 预设
export AUDIT_LLM_BASE_URL=https://.../v1 # 可选，覆盖预设端点
```

`agent/llm.py` 的 `OpenAICompatibleRouterLLM` 同时提供 `plan()`（function calling 挑工具）
和 `complete()`（生成可编辑 SQL），`make_llm_sql()` 把后者适配成 `SqlFlow` 的草稿生成器。
- **Web 工作台**：`web/app.py` 在 `/api/agent/draft` 和 `/api/agent/execute` 注入 `llm_sql`，
  `AuditAgent` 自动读 `from_env()`；草稿由模型按 Observer 给出的 `schema_hint` 生成，
  仍走只读白名单 + 主体隔离；模型不可用时草稿回退规则，不中断问答。
- **对照实验**：`hypothesis_eval.py --llm` / `traceability_eval.py --mode llm` 走同一客户端，
  模型调用失败会重试一次，仍失败则抛错，**不会静默降级成规则路由**——实验必须如实记录实际路由。

---

## 5. 运行不了的排查清单

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 双击 HTML 页面空白 / "加载失败" | 用了 `file://`，没走本地服务 | 用 VSCode 任务启动服务，再访问 `http://127.0.0.1:8765/` |
| 红字 `往期案例库服务不可用：Failed to fetch` | 8765 服务没运行，或页面是用 `file://` 直接打开的 | 用 VSCode 任务「启动内审工作台服务」保持终端面板打开；浏览器地址必须是 `http://127.0.0.1:8765/`，不能是文件路径 |
| 服务没起来 | 解释器不对或端口被占用 | 确认 VSCode 选的是 conda `audit` 环境；任务终端里看报错 |
| 想确认服务是否活着 | — | 访问 `http://127.0.0.1:8765/api/health`，应返回 `{"ok": true}` |
| 端口被占用 | 8765 已被其他程序占用 | `python scripts/serve.py --port 8766`，同时改前端 `API` 常量 |
| 提示数据库不存在 | 没构建过 | 运行 `python scripts/build_db.py` 一次建两个库 |
| Agent 问答提示"未识别意图" | 问题太泛，没命中本体术语 | 试试更具体的说法：案例名、法规名、问题类型（处罚/版本/证据） |

---

## 6. 边界

这是审计后复盘用的**辅助工具**：以当时适用口径核对过去的处理，所有结论都挂证据、数字由代码产生，
但定性、法规适用、处理处罚由复核人员负责，不用现行标准倒推旧案。
当前案例库收录 36 个案例：24 个公开真实案例（2002—2024，含康美药业、瑞幸咖啡、紫晶存储、泽达易盛、高德信等）
+ 12 个**主体私有往期审计案例**（2 家客户 × 6 条，覆盖超预算使用 / 无预算支出 / 跨科目列支 / 重复报销，
用于验证"本主体历史问题按同类问题优先"的匹配与隔离机制）。公开案例用于验证机制可行性，不构成统计结论。
详见 `experiments/archive/results/实验报告.md` §6。

### 主体隔离：私有往期案例不串号

`case_record.owner_entity` 标记案例归属：**空 = 公开参考案例（跨主体可见）**，
**非空 = 该客户的私有历史审计问题，只有绑定的被审计主体等于此值时可见**。

- ② 往期案例区块在服务端就过滤（`agent/history.py::_visible`），越权的 `case_id` 按「不存在」处理，
  **A 公司的复盘里不可能出现 B 公司的私有内容**；
- 未绑定主体时只返回公开案例，不把任何客户的私有问题散给未授权会话；
- 他司公开判例可以展示，但**降级为参考类**并显式标注"他司公开案例"，不冒充本主体的问题；
- 匹配度分三档：**同类问题（本主体同类型历史问题）> 本主体其他类型 > 他司公开案例（仅参考）**，
  同档内按语义得分降序、再按处罚时间倒序。前端与 Word 导出都只主推「匹配度最高」的一条，其余折叠。

### 当年 vs 现行法规对照：按版本是否真变了决定展不展开

「当年有效法规 / 现行有效法规」双栏对照**不是无条件的**。全库 62 条违规引用里 **43.5% 的当年版本与现行版本完全相同**，
双栏左右逐字相同，是纯冗余（② 本主体历史问题里这一比例高达 **66.7%**）；反过来，版本真变了的那 56.5% 里
**条号移动率 100%**（如 2014 版第六十三条 → 2019 版第七十八条、2017 版第三十七条 → 2024 版第三十五条），
对照必带新信息 —— 引用要更新。

因此前端（`web/static/qa.html::lawPairHtml`）与 Word 导出（`agent/docx_report.py::_statute_pair`）都按
`same`（`applied_version_id == current_version_id`）自适应：

- `same = true` → 折叠为**单栏**「适用法规」，保留版本标签、生效日与条文原文（两侧条文合并去重，避免只登记一侧时丢内容），
  并显式标注「当年与现行同为该版本（该期间未修订）」；
- `same = false` → 展开双栏 + 沿革说明，条号迁移一眼可见。

判据在服务端（`agent/history.py::_violations`）算好下发，前端不再重复判断。

Agent 端到端基准为 `experiments/archive/eval_tasks.py` 的 50 题（7 类，覆盖 RCA21–RCA24 新案例）：
除结果召回外，还评工具链是否走对——漏调、误调、调用顺序、SQL 是否落到预期事实表、本体路由意图。
当前规则路由基线 44/50，6 个失败是真实现状（如"北京"地区标签把处罚问题带偏到属性筛选），
换模型/换路由后重跑 `python experiments/archive/eval_benchmark.py --out ...` 即可横向比较。

本体自进化分两级：`ontology_evolve.py` 只从真实库挖候选；`ontology_gate.py` 成对跑
"金标准零退化 + 候选探针严格变好"，通过的候选经 `--apply` 写入 `agent/ontology_overlay.json`
才进入运行时本体，全程留痕可回滚。

可证伪假设实验 `hypothesis_eval.py`（报告 `experiments/archive/results/hypothesis_report.md`）：
同一 50 题上对比「全自主一步式」与「人在回路可编辑 SQL 两步式」，两臂用同一评分器，
检索类期望工具在两臂分别按各自流程等价映射（口径写在 `hitl_expectations()`，可审计）。
当前规则路由 + 草稿原样确认下，B 臂 68% < A 臂 88%，**假设被证伪**——注意这是"人只确认不编辑"
的下界，不代表透明化有害；接 LLM 生成更优草稿后需重跑。报告已加入 Wilson 95% 置信区间
（A 76.2%~94.4%，B 54.2%~79.2%）与 McNemar 精确检验（p=0.0129，配对显著）。
`--edit` 打开可复现的人编辑 SQL 模拟（只用问题/草稿/预览，不读金标准；规则路由下草稿已规范，
编辑触发 0 次，该开关主要为真模型草稿准备）。两项消融：
Observer 语义检索在当前规则生成器下只贡献透明化展示（关掉 pass_rate 不变）；
SQL 自修复用列名笔误故障注入验证，34/34 恢复（无修复层为 0）。
四段实验报告式草稿见 `docs/论文草稿_HITL_SQL.md`（已被下述版本感知方向取代，保留作对照）。

**法规版本感知已下沉到主链路**：类案检索（`case_attr`）与处罚/证据类问答（`sanction`/`general`）现在都会输出「当年适用 / 现行版本」对照段，含条款原文与版本演变说明；版本段走算子树，数字有出处（`grounding.ok`）。`case_tag_filter(with_versions=True)` 一步返回案例与版本详情。不改动任何数据。

**实验二 · 法规版本感知的类案检索**（事前设计见 `experiments/archive/法规版本感知实验设计.md`）：
把案例当"带时间维度的法律事实"评，而不是静态文档。24 题（V1 版本正确性 / V2 差异 / V3 多法规效力 / V4 久远案例），
A 臂 = 现状 `AuditAgent`（不感知版本），B 臂 = 直接读 `case_violation.applied_version_id/current_version_id` + `law_version` 沿革。
题库 GT 的版本字段用单测校验必须与库一致（曾抓出 2 题手写错误并修正）；评分认可 ID 与等价中文版本名，
避免把"答对但格式不同"误判为 0 分。结果（报告 `experiments/results/version_aware_report.md`）：
A 臂 79.2%（19/24），B 臂 100%（24/24），差值 +20.8%，McNemar p=0.0625。
按事前阈值（要求 ≥30 个百分点）**H1 不成立**，但 5 个不一致对全部 B 对 A 错、无一反向；
H2 差异解释（70.8%）、H3 效力辨析、H4 时间稳健性成立。不事后放宽阈值凑结论。
按该方向重写的论文草稿见 `docs/论文草稿_法规版本感知.md`（问题定义/方法/实验/结果/局限，可直接作为投稿初稿骨架）。

**实验三 · 法规版本诊断评测**（`python -m evaluation diagnostic`）——「法规版本感知是必要还是过度设计」的量化判据：

题库 130 题 / 28 个案例，只收 `applied ≠ current` 的违规引用（版本没变的题天然答对，测不出版本感知能力）。
每条违规出四种问法：`applied`（直问当年应适用哪一版）/ `current`（问现行版）/ `diff`（问差异）/ `retrieval`
（**检索增强**：题干摆入检索命中的**现行版本条文原文**，问的却是"当年的定性依据"——真实系统里的高发区）。

三个关键的方法论修正（都写在代码注释里）：
- **题干泄题**：原始 33 条版本差异违规中 13 条的 `legal_finding` 直接写出版本年，模型无需版本感知能力即可答对 `applied` 题，
  会**系统性虚高当年版正确率、低估核心指标**。`_sanitize_finding()` 剥离版本年与"当年/当时有效"措辞，保留案发年份与条号。
- **按问法分派判定**：`version_exact` 原先对三种问法一律要求"当年版+现行版同时命中"，于是问现行版的题模型只答出现行版（完全正确）被判错，
  且被误分类成"现行版冒充当年版"，**凭空制造出一堆核心指标错误**。现按 qtype 分派。
- **区分"主张"与"提及"**：模型写"应适用2019年修订前的《证券法》（即2005年修订、2014年修正的版本）"时，
  纯文本包含判定会把否定式提及的 2019 误算命中。`_extract_claim()` 提取**主张**版本年 + 排除被"修订前/之前"修饰的候选。

核心指标 = **拿现行版冒充当年版**的比例（模型主张的适用版本是现行版而非案发时点有效版），
分"直问"与"检索增强"两场景，各带 Wilson 95% CI；另按**年代**与**法律**分层。

多厂商评测（**先预演、后开跑**）：
```bash
python -m evaluation diagnostic \
  --subject deepseek:deepseek-v4-flash \
  --subject dashscope:qwen-plus \
  --subject openai:gpt-4o \
  --dry-run                                          # 零花费：只打印计划与花费上限
python -m evaluation diagnostic \
  --subject deepseek:deepseek-v4-flash \
  --subject dashscope:qwen-plus \
  --subject openai:gpt-4o \
  --workers 4 --json
```
key 放 `.env`：`AUDIT_LLM_KEY_<PROVIDER>=<key>`（也兼容全局 `AUDIT_LLM_API_KEY` + `AUDIT_LLM_PROVIDER`）。

**成本护栏（防止一次评测烧穿额度）** —— 四道闸，全部默认开启：

| 闸 | 参数 | 默认 | 作用 |
|---|---|---|---|
| 调用次数硬上限 | `--max-calls` | 40 次/模型 | 超限立即拒发剩余请求 |
| 单次输出长度上限 | `--max-tokens` | 600 | `complete()` 下发 `max_tokens`，杜绝超长回复 |
| 零花费预演 | `--dry-run` | — | 只打印计划与花费估算，不发任何请求 |
| 小样本冒烟 | `--smoke N` | — | 只跑 N 题验证管道；预算自动收紧到题数 |

跑完会打印**实际调用次数 / 成功次数 / 被预算拦下的次数 / 消耗 token 数**。
脚本对 **402 欠费 / 401 key 失效 / 404 模型名错** 做了**熔断**：第 1 次硬失败即中止剩余题目并明确报出原因。
**默认只跑核心检索增强场景**（题干摆现行版条文，27 题），需显式加 `--all-qtypes` 才跑全部四问法。
结果另存带时间戳的快照，多模型连跑不会互相覆盖。

> 护栏有单测锁定（`tests/test_diagnostic_budget.py`），并用本地 mock OpenAI 服务
> 在**真实 HTTP 路径**上验证过请求数确实被卡住（`experiments/archive/verify_budget_guard.py`）。

### 立论核心结论（2026-12-25 实测，DeepSeek v4-flash，162 条真实回答）

**检索层喂现行版条文时，模型拿现行版冒充当年版 = 0/27 = 0.0%**
（中性提问档；Wilson 95% CI [0.0%, 12.5%]）。三档提问强度全部为 0 冒充：

| 提问强度 | 说明 | 检索喂现行版 | 检索喂当年版 |
|---|---|---|---|
| strong | 直说「当年的定性依据」（等于把方法告诉模型） | 0/27 | 0/27 |
| neutral | 中性提问「给出该案的定性依据」（真实用户问法） | 0/27 | 0/27 |
| blind | 完全不提版本「违反了哪些规定？依据什么？」 | 0/27 | 0/27 |

**真正的损耗不在版本，在条款**（neutral 档）：

| 检索模式 | 当年族命中 | 精确到当年版 | 条款命中 |
|---|---|---|---|
| 现行版条文（现状） | 27/27 | 12/27 | **19/27** |
| 当年版条文（版本约束下沉） | 27/27 | 10/27 | **27/27** |

模型**自己**选版本的能力不差（当年族 27/27）；但检索层喂哪一版，
直接决定它能不能引对条号（19 → 27）。这支持「把版本约束做进检索层」，
而不是「改造模型」。

> 边界必须写明：27 题 / 25 案例 / 1 模型 / 1 厂商；0/27 的置信上界是 12.5%，
> **不能声称冒充率低于 1%**。题干含案发时间，是模型能选对版本的关键线索。

复算入口：`python evaluation/summarize.py`（从已落盘原文离线复算，0 次 API 调用），
结论落盘在 `experiments/results/core_conclusion.md`；原始回答在
`experiments/results/core_injection_raw-*.json`（每条含 prompt 与 answer 原文）。

对照实验（同批 48 题，A=无版本感知 / B=有版本感知，规则路由）：A 臂 **5/24 = 20.8%** 拿不到
当年适用版，B 臂 **0/24 = 0.0%**；测的是检索层约束，不是模型被现行版带偏的比例。

离线复算入口：`python -m evaluation`（核心报表 `version_core_report.md`
+ 四层误差量尺 `version_layer_report.md`）、`python -m evaluation conclusion`
（结论 `recency_bias_conclusion.md`），均不发任何请求。

判定的坑（已在 `tests/test_core_judgment.py` 与 `tests/test_recency_bias_analysis.py` 锁定）：
- **主张 vs 提及**：模型答「应适用 2005 年修订版第六十三条；现行 2019 年修订版已调整为第七十八条」
  是**完全正确**的答案 —— 主张是 2005，2019 只是它主动做的版本差异说明。
  把 2019 当主张会把正确答案误判成冒充（27 题里曾误判 9 条）；
- **书名号抢跑**：模型先写「《证券法》2005年修订版」（无括号）、后写「《证券法》（2019年修订）」（有括号），
  必须按**出现位置**取最靠前的一条，不能让括号规则单独先行；
- **markdown 强调**：「《证券法》**2014年修正版**」中的 `**` 会挡住正则；
- **谱系年**：2014 年第三次修正版的谱系祖先是 2005 年第一次修订版，
  说「2005 年修订版第六十三条」法理上指向同一份有效文本 —— 算版本族命中，
  但不算「精确到当年版」（属「版本族对、具体版本不准」，与「冒充」是两回事）；
- **分段主张**：案情跨年时模型可能主张多个版本，只要有一个落在当年族就不算冒充；
- **跨法对照题**：当年 L10 条例 / 现行 L09 证券法，答案跨两部法律，无法判对错，
  必须在题库筛选阶段剔除（已加「同一法律」约束）。

**评测系统提示不能沿用 `SQL_SYSTEM_PROMPT`** —— 那会强制模型「只输出一条 SELECT 语句」，
实测 6 次调用全部返回 SQL 片段或空串；且推理模型必须关思考模式
（`thinking={"type":"disabled"}`），否则 reasoning_tokens 会吃光 max_tokens、
`finish_reason=length` 且正文为空。两处都由 `tests/test_core_judgment.py` 锁定。

→「往期案例库」页面由 `web/source/case_store.js` 驱动，数据来自内部库 `db/audit_internal.db` 的 36 条案例
（24 条公开判例 + 12 条主体私有往期审计问题），按业务大类→主题浏览；定性依据直接展示法规库原文
（当年适用版 + 现行版对照）。属性标签供 Agent / 大模型精准匹配，不在前端展示。
私有案例只在 ② 往期案例区块按主体隔离出现，不进入公开浏览页。

**客户库**在 `db/audit_client.db`（账户 client），与内部库物理隔离：只建 DWD（清洗明细）单层，外加预算条目 / 预算使用明细 / 问题流水三张业务表。默认灌入虚构演示数据（2 家公司 × 4 个会计年度，共 123 行凭证明细），让「客户库检测 → 往期案例辅助」这条主链路开箱可跑；接入甲方真实数据前用 `python scripts/build_db.py client --empty-client` 建空库，再走 `client/ingest.py` 接入。甲方原始行全文保留在每行 `extra_json._raw` 里，可追溯。详见 `docs/业务库ODS与DWD说明.md`。

### 测试数据：2 家公司 × 4 个年度，问题可复算

虚构数据由 `client/sample_data.py` 统一生成（固定随机种子 → 结果可复现）：

```bat
python client/sample_data.py --out 测试数据 --print-summary   :: 生成三张 Excel
python client/ingest_excel.py --data-dir 测试数据              :: 接入客户库
```

规模：**2 家公司**（第一工程公司 / 第二工程公司）× **4 个会计年度**（2022–2025）
= 预算条目 32 条 / 凭证明细 123 条 / 问题流水 32 条（4 类问题 × 4 年 × 2 主体）。

数据不是碎片，每一类问题都能从「预算条目 + 预算使用明细」用 SQL **独立复算**：

| 问题类型 | 复算依据 |
| --- | --- |
| 超预算使用 | 该预算条目累计列支 > 核定额度；问题凭证是造成超支的**临界凭证**（此前累计未超） |
| 跨科目列支 | 凭证费用科目 ≠ 所挂预算条目的预算科目，且该科目当年**另有**预算条目 |
| 无预算支出 | 凭证费用科目在该主体当年**无任何**预算条目，凭证与问题行均不挂预算编号 |
| 重复报销 | 同主体 + 同对手方 + 同金额 + 同科目 + 同事由，存在**两张**不同凭证 |

问题金额一律等于所涉凭证金额，不使用合成的等差数列。预算条目按**预算下达主体**归属，
四张客户表（`dwd_transaction` / `budget_item` / `budget_usage` / `issue_log`）全部按主体隔离。

内部制度口径逐年演进（2022→2025 四版，条号本身也可能变更：跨科目第 7 条→第 9 条、
重复报销第 12 条→第 15 条），因此复盘对照的分组键是 **(问题类型, 发生年度)**：
每组用该组自身发生日期去匹配 `law_version` 的真实生效版本，再与现行版本对照，
避免较晚年份的问题被套用早期法规。`tests/test_excel_ingest.py::IssueRecomputeTest`
把上述四类复算规则固化成了回归测试。

### 接入 Oracle / 达梦（DM8）

两个库是两个独立账户（`internal` / `client`），**方言层已实现，业务代码不用改**。默认仍是 SQLite（零配置、评测可复现）；切到企业库时：

1. 安装驱动：**Oracle 的 `oracledb 26.2.0`（Thin 模式）已在 `audit` 环境装好并验证可加载**，无需 Oracle 客户端，填好连接参数即可连真库；达梦用官方 `dmPython`（随 DM8 客户端，需本机编译，尚未安装，步骤见 `docs/达梦DM8安装步骤.md`）。未安装时连接层会给明确提示，不会静默失败。
2. 设环境变量选择驱动与连接参数（不必改代码）：

   | 账户 | 驱动变量 | 连接变量 |
   |---|---|---|
   | internal | `AUDIT_INTERNAL_DRIVER=oracle\|dameng` | `AUDIT_INTERNAL_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_NAME` / `_SERVICE` |
   | client | `AUDIT_CLIENT_DRIVER=oracle\|dameng` | 同上，前缀换成 `AUDIT_CLIENT_` |

   Oracle 的 DSN 是 `host:port/service_name`，达梦走 dmPython 的 host/port/user/password/database 关键字参数。
3. 建表：`db/schemas/internal.sql` / `db/schemas/client.sql` 是 SQLite DDL，需按目标库改写（FTS5 虚表、VACUUM、PRAGMA 换成等价实现）。演示数据灌库脚本 `scripts/build_db.py` 目前直连 SQLite，企业库建议直接用客户现有表，不必重灌。
4. 权限：查询账号只授对应表的 `SELECT`。Oracle/达梦连接以 `SET TRANSACTION READ ONLY` 打开，执行器同时做静态白名单检查；SQLite 额外有 authorizer 在执行层拦截，这层在 Oracle/达梦由数据库权限承担。

方言差异已集中在 `db/dialect.py`：元数据走 `USER_TAB_COLUMNS` / `USER_CONSTRAINTS`，行数上限用 `FETCH FIRST n ROWS ONLY`（Oracle/达梦）或 `LIMIT n`（SQLite），占位符 `?` 统一转 `:n`。`agent/` 的字典、语义检索、SQL 执行器都通过这层读 schema，不再散落 `PRAGMA`。

**验证边界**：方言逻辑、占位符转换、只读检查、驱动注册与缺失提示均有单测（`tests/test_db_adapters.py`，fake connection，无需真实库）。**未在本机真机连过 Oracle/达梦实例**——首次接入时请用只读账号在测试环境验证元数据查询与 `DBMS_METADATA.GET_DDL` 权限（该权限不足时字典页 DDL 会留空，不影响列结构与查询）。

---

## 7. 归档与空间管理

项目内**不保留展开的历史快照**。重构前后的代码树统一压缩留档在项目父目录：

```
../_full_backup_20261225.tar.gz      # 整目录备份（含 .workbuddy/backup_* 全部历史快照）
```

校验归档完整性（逐文件 SHA256 对比原件）：

```bash
tar -tzf ../_full_backup_20261225.tar.gz | head          # 索引可读
python scripts/recycle_bin.py <待删路径...>                # 移入回收站，不永久删除
```

`scripts/recycle_bin.py` 用 `shell32.SHFileOperationW` 的 `FO_DELETE + FOF_ALLOWUNDO`，
被删文件进 Windows 回收站，**可还原**。批量操作按 ≤10 个一批、逐批校验。

会占空间且可再生的中间产物（`__pycache__/`、`*.pyc`、`*.tar.gz`、预览图、`.bak`）已在
`.gitignore` 中排除，不会进版本库。运行时真正依赖的两个大文件**不要删**：
`data/generated/laws.json`（`agent/tools.py` 直接读取）与 `web/static/workbench.html`
（服务直接提供），二者均可由 `python scripts/build_assets.py` 一键重建。
