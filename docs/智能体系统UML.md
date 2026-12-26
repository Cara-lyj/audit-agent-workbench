# 智能体系统 UML 图（与代码一致）

本文件对应选题三「小型智能体系统」要求，三类 UML 图均依据 `agent/graph.py`、`agent/sql_flow.py`、`agent/tools.py`、`agent/llm.py`、`web/app.py` 的实际代码绘制，不引入代码中不存在的类或边。

> 渲染方式：支持 Mermaid 的 Markdown 阅读器（VSCode、Typora、GitHub）可直接预览；写入 Word/LaTeX 报告时可导出为 SVG/PNG。

---

## 1. 类图（Class Diagram）

```mermaid
classDiagram
    class AuditState {
        <<TypedDict>>
        +str question
        +str intent
        +str owner_entity
        +List~Dict~ semantics
        +str schema_hint
        +str account
        +str draft_sql
        +str sql
        +List~Dict~ preview
        +str preview_error
        +Optional~Dict~ repair
        +int repair_attempts
        +Optional~Dict~ result
        +List~Dict~ trace
        +str status
    }

    class LangGraphAuditAgent {
        +ToolRegistry registry
        +SqlFlow flow
        +SemanticIndex _semantic
        +InMemorySaver checkpointer
        +CompiledGraph graph
        +CompiledGraph auto_graph
        +int max_repair
        -_observe(state) Dict
        -_plan_draft(state) Dict
        -_preview(state) Dict
        -_repair(state) Dict
        -_human_confirm(state) Dict
        -_execute(state) Dict
        -_finalize(state) Dict
        -_after_preview(state) str
        -_after_repair(state) str
        +draft(question, thread_id, owner) Dict
        +confirm(thread_id, sql) Dict
        +run_auto(question, sql, owner, thread_id) Dict
    }

    class SqlFlow {
        +ToolRegistry registry
        +Callable llm_sql
        +draft(question) SqlDraft
        +run(question, sql, account, match_key, intent) SqlRunResult
        -_build_sql(q, plan, schema_hint) tuple
        -_execute(sql, account) SqlResult
        -_compose(...) str
    }

    class ToolRegistry {
        +str owner_entity
        +Dict~str, Tool~ _tools
        +add(tool) None
        +call(name, **kwargs) ToolResult
        +describe() List~Dict~
    }

    class Tool {
        +str name
        +str description
        +Callable func
        +Dict schema
    }

    class RuleRouter {
        +route(question) Plan
    }

    class SemanticIndex {
        +resolve(question, top_k) List~SemanticHit~
        +compact_hint(hits) str
    }

    class LLMClient {
        <<Protocol>>
        +plan(question, tool_schemas) Dict
        +complete(prompt, system) str
    }

    class OpenAICompatibleRouterLLM {
        +str base_url
        +str api_key
        +str model
        +Dict last_usage
        +plan(...) Dict
        +complete(...) str
    }

    class InMemorySaver {
        <<langgraph.checkpoint>>
        +get_tuple(config) CheckpointTuple
        +put(config, checkpoint, ...) None
    }

    class CaseHandler {
        <<HTTPServer>>
        +_registry() ToolRegistry
        +_graph_agent(owner) LangGraphAuditAgent
        +_get_inner(started) None
        +_post_inner(path, started) None
    }

    LangGraphAuditAgent --> AuditState : 读写 State
    LangGraphAuditAgent --> SqlFlow : 组合（复用草稿/执行/证据回填）
    LangGraphAuditAgent --> SemanticIndex : observe 节点
    LangGraphAuditAgent --> InMemorySaver : checkpointer 记忆与中断恢复
    LangGraphAuditAgent ..> RuleRouter : 经 SqlFlow 路由
    SqlFlow --> ToolRegistry : 工具调用与主体隔离
    SqlFlow ..> LLMClient : llm_sql 回调（可选）
    ToolRegistry *-- Tool : 注册 12 个只读工具
    OpenAICompatibleRouterLLM ..|> LLMClient : 实现
    CaseHandler --> LangGraphAuditAgent : /api/graph/draft, /api/graph/confirm
```

**模块划分说明**

| 层 | 类 | 职责 |
|---|---|---|
| 交互层 | `CaseHandler` | HTTP API、会话绑定主体、审计留痕、Word 导出 |
| Agent 核心层 | `LangGraphAuditAgent`、`AuditState`、`InMemorySaver` | 状态机、节点、条件边、中断恢复、轨迹记录 |
| 工具层 | `ToolRegistry`、`Tool`、`SqlFlow` | 只读工具 schema、白名单 SQL、报错自修复、证据强制挂接 |
| 外部资源层 | `OpenAICompatibleRouterLLM`、`SemanticIndex`、SQLite 双库 | DeepSeek API、按需语义索引、内部库/客户库 |

---

## 2. 时序图（Sequence Diagram）

```mermaid
sequenceDiagram
    autonumber
    actor U as 用户
    participant H as CaseHandler
    participant G as LangGraphAuditAgent
    participant S as SemanticIndex / Router
    participant L as LLMClient(DeepSeek)
    participant F as SqlFlow
    participant T as ToolRegistry / SQLite

    U->>H: GET /api/graph/draft?q=问题（已绑定主体）
    H->>G: draft(question, thread_id, owner)
    G->>S: observe：路由意图 + 按需语义检索
    S-->>G: intent + schema_hint（命中表/字段片段）
    G->>F: plan_draft：_build_sql(q, plan, hint)
    opt 已配置 AUDIT_LLM_API_KEY
        F->>L: complete(prompt, system=SQL_SYSTEM_PROMPT)
        L-->>F: SELECT 草稿 + usage
    end
    F-->>G: account / draft_sql / match_key / note
    G->>F: preview：_execute(draft_sql, account)
    F->>T: scope_sql 注入主体隔离 + 只读白名单执行
    T-->>F: 预览行 / 错误
    F-->>G: preview 或 preview_error + repair 候选

    alt 预览失败且存在可执行候选且重试未超限
        G->>G: 条件边 → repair → 回到 preview
    end

    G->>G: human_confirm：interrupt() 暂停，checkpointer 保存 State
    G-->>H: 草稿 + 预览 + thread_id + trace
    H-->>U: 展示可编辑 SQL（对话框内可改）

    U->>H: POST /api/graph/confirm(thread_id, sql)
    H->>G: confirm(thread_id, sql)
    G->>G: Command(resume=sql) 恢复中断
    G->>F: execute：run(q, sql, account, match_key, intent)
    F->>T: 按确认 SQL 执行（再次强制主体隔离）
    T-->>F: 结果行
    loop 结果行中的 case_id / law_id
        F->>T: case_detail / law_timeline
        T-->>F: 案例详情、当年/现行版本、证据
    end
    F-->>G: SqlRunResult（答案 + tool_calls + evidence）
    G->>G: finalize：status=done，追加 trace
    G-->>H: 完整结果 + 证据链 + 节点轨迹
    H-->>U: 展示结论；可导出 Word（含 trace_id 留痕）
```

---

## 3. 状态图（State Machine）

```mermaid
stateDiagram-v2
    [*] --> observe : START（注入 question / owner_entity）

    observe --> plan_draft : 产出 intent + schema_hint
    plan_draft --> preview : 产出 draft_sql / account / match_key

    state "条件边 after_preview" as cond_preview
    preview --> cond_preview : 预览完成
    cond_preview --> repair : preview_error 非空 且 有已验证候选 且 attempts < max_repair
    cond_preview --> human_confirm : 预览通过 或 无候选 或 已达重试上限

    repair --> preview : 应用候选修正，attempts += 1（回到 preview 复核）

    state "human-in-the-loop 中断" as human_confirm
    human_confirm --> execute : Command(resume=用户确认/编辑后的 SQL)
    note right of human_confirm
        LangGraph interrupt()
        InMemorySaver 按 thread_id
        持久化 AuditState
    end note

    execute --> finalize : run() 返回（含结果/证据/错误）
    finalize --> [*] : END（status = done / failed）

    state "auto_graph（批量评测，无中断）" as auto {
        [*] --> observe_a
        observe_a --> plan_draft_a
        plan_draft_a --> preview_a
        preview_a --> repair_a : 失败且有候选
        repair_a --> preview_a
        preview_a --> execute_a : 通过或放弃修复
        execute_a --> finalize_a
        finalize_a --> [*]
    }
```

**条件边转移规则（对应 `_after_preview` / `_after_repair`）**

| 条件边 | 条件 | 目标节点 |
|---|---|---|
| `after_preview` | `preview_error` 非空，`repair_attempts < max_repair(2)`，`repair.candidates` 非空 | `repair` |
| `after_preview` | 其余情况 | `human_confirm`（交互图）/ `execute`（自动图） |
| `after_repair` | 已应用候选且 `sql` 非空 | `preview`（复核修正是否可执行） |
| `after_repair` | 其余情况 | `human_confirm` / `execute` |

---

## 4. 与评分标准 4.3 的对应关系

| 评分点 | 代码落点 |
|---|---|
| 需求与 Agent 角色定义 | `agent/sql_flow.py::BOUNDARY`（只读、不定性、证据必挂） |
| 工具集设计（schema） | `agent/tools.py::ToolRegistry._register()`，12 个只读工具 + JSON Schema |
| State 定义 | `agent/graph.py::AuditState`（TypedDict，贯穿全图） |
| 图结构设计 | `agent/graph.py::LangGraphAuditAgent._compile()`，add_node / add_edge / add_conditional_edges |
| 提示词与规划 | `agent/llm.py::SQL_SYSTEM_PROMPT`、`SYSTEM_PROMPT` + `plan()` function calling |
| 工具调用与执行 | `agent/graph.py::_execute()` → `SqlFlow.run()` → `ToolRegistry.call()` |
| 记忆系统 | 短期在 `AuditState`；长期/中断恢复用 `InMemorySaver` checkpointer |
| 错误处理与重试 | `agent/sql_repair.py::repair_sql()` + `repair` 条件边（最多 2 次，候选经实测可执行） |
| 人机交互 | `agent/graph.py::_human_confirm()` 的 `interrupt()` / `Command(resume=...)` |
| 评估与测试 | `experiments/agent_eval.py`、`tests/test_langgraph_agent.py`、`scripts/verify_all.py` |
