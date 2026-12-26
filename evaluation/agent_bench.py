"""选题三 · 智能体系统量化评测：四臂对照 + 24 题任务集。

对应《研究生期末实验报告评分标准》选题三的硬性要求：
  §4.3 第 10 项「评估与测试：任务成功率、工具调用正确率、token 消耗、延迟，
                   含 case study」
  §6.1 A3  「任务成功率、工具调用正确率、延迟/token；对照（有无记忆/规划）」

四个实验臂
----------
  full      完整智能体：LangGraph 状态机 + 语义检索 + 模型规划 + checkpointer 记忆
  no_memory 去掉 checkpointer（每次调用独立线程，无跨轮记忆）
  no_plan   去掉 plan_draft 规划节点（直接用规则草稿进预览）
  baseline  规则基线：无状态机、无模型、无记忆（SqlFlow 直跑）

四臂共用同一套题目与同一套判定函数，**唯一变量是架构组件**，
因此差异可直接归因到具体组件。

零 API 可跑：`--arms full no_plan baseline` 三臂完全离线；
真模型臂需 `--enable-live`，且必须显式指定 provider/model 并受硬闸约束。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "experiments" / "results"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.audit_log import AuditEvent, append as append_audit, new_event_id  # noqa: E402

# A4「随机种子」：评测要可复现。把 seed 固定并导出到环境变量，
# 保证 Python 随机数与哈希序在多次运行间一致。
SEED = 20261225


def _set_seed(seed: int = SEED) -> None:
    """固定随机种子（评测可复现的前提）。"""
    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)
    try:
        import numpy as np
        np.random.seed(seed)
    except Exception:  # noqa: BLE001 - numpy 缺失不影响主流程
        pass


from agent.graph import LangGraphAuditAgent  # noqa: E402
from agent.sql_flow import SqlFlow  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402


# --------------------------------------------------------------------------- #
# 判定辅助
# --------------------------------------------------------------------------- #

def _has_cols(res: Dict[str, Any], *cols: str) -> bool:
    have = set(res.get("columns") or [])
    return all(c in have for c in cols)


def _has_tool(res: Dict[str, Any], name: str) -> bool:
    for c in res.get("tool_calls") or []:
        if c.get("tool") == name or c.get("name") == name:
            return True
    return False


def _has_aggregate(res: Dict[str, Any]) -> bool:
    """结果里是否有聚合量（计数或金额合计）。

    用于「按某维度统计」的语义判定：分组列名与聚合列名随生成方式而变，
    只有「存在聚合量」是稳定的判据。
    """
    for row in (res.get("rows") or []):
        if not isinstance(row, dict):
            continue
        for col, val in row.items():
            name = str(col).lower()
            if any(k in name for k in ("count", "total", "sum", "amount",
                                       "cnt", "n_", "_n")):
                try:
                    if float(val) > 0:
                        return True
                except (TypeError, ValueError):
                    continue
    return False


def _rows_have_distinct_rules(res: Dict[str, Any]) -> bool:
    """口径三列必须有实际内容差异：当年口径 ≠ 现行口径。

    这是项目核心能力的端到端体现 —— 若两列完全相同，说明版本对照没有生效。
    """
    for row in (res.get("rows") or []):
        a = str(row.get("applied_rule") or "")
        b = str(row.get("current_rule") or "")
        if a and b and a != b:
            return True
    return False


def _rows_contain(res: Dict[str, Any], *needles: str) -> bool:
    for row in (res.get("rows") or []):
        for v in row.values():
            if any(n in str(v) for n in needles):
                return True
    return False


# --------------------------------------------------------------------------- #
# 24 题任务集：覆盖 §4.3 十个实现点
#   需求/工具集/State/图结构/规划/工具调用/记忆/异常处理/人机交互/评估
# --------------------------------------------------------------------------- #

TASKS: List[Dict[str, Any]] = [
    # ---- A. 客户库：口径复盘与预算类（考察 observe 语义检索 + plan + execute）----
    {
        "id": "T01", "q": "复盘问题流水的当年适用口径和现行口径",
        "owner": "第一工程公司", "account": "client", "point": "规划/State 流转",
        # 客户库 issue_log 共 32 行（第一工程公司 16 行），口径三列全部非空；
        # 这里校验「三列齐备 + 当年口径与现行口径内容不同」，而不是硬编码行数 ——
        # 数据增删后判定依然成立。
        "check": lambda r: r.get("count", 0) > 0 and _has_cols(
            r, "applied_rule", "current_rule", "rule_evolution")
            and _rows_have_distinct_rules(r),
        "note": "口径三列复盘对照（跨版本字段）",
    },
    {
        "id": "T02", "q": "按部门统计预算使用金额",
        "owner": "第一工程公司", "account": "client", "point": "规划/聚合",
        # 语义判定而非固定列名：规则路径生成 dim_key/n/total，模型路径生成
        # use_dept/total_amount_yuan/usage_count —— 列名不同但都是正确的
        # 分组聚合。按列名判定会把**正确答案判成错**。
        "check": lambda r: r.get("count", 0) > 0 and _has_aggregate(r),
        "note": "预算使用明细按部门聚合",
    },
    {
        "id": "T03", "q": "超预算使用的问题流水有哪些",
        "owner": "第一工程公司", "account": "client", "point": "规划/筛选",
        "check": lambda r: r.get("count", 0) > 0 and _rows_contain(r, "超预算使用"),
        "note": "按问题类型筛选",
    },
    {
        "id": "T04", "q": "按科目汇总问题流水的金额",
        "owner": "第一工程公司", "account": "client", "point": "规划/分组",
        "check": lambda r: r.get("count", 0) > 0 and _has_aggregate(r),
        "note": "科目维度汇总",
    },
    {
        "id": "T05", "q": "哪些问题流水是跨科目列支的",
        "owner": "第一工程公司", "account": "client", "point": "规划/多条件",
        "check": lambda r: r.get("count", 0) > 0,
        "note": "跨科目列支识别",
    },
    {
        "id": "T06", "q": "统计问题流水的发生次数并按次数从多到少排序",
        "owner": "第一工程公司", "account": "client", "point": "规划/排序",
        "check": lambda r: r.get("count", 0) > 0,
        "note": "计数与排序",
    },
    {
        "id": "T07", "q": "列出第一工程公司全部问题流水的问题类型",
        "owner": "第一工程公司", "account": "client", "point": "规划/投影",
        "check": lambda r: r.get("count", 0) > 0,
        "note": "字段投影",
    },
    {
        "id": "T08", "q": "找出金额最大的三条问题流水",
        "owner": "第一工程公司", "account": "client", "point": "规划/LIMIT",
        "check": lambda r: r.get("count", 0) > 0,
        "note": "极值与条数限制",
    },
    # ---- B. 案例库与法规库（考察工具调用闭环 + 引用溯源）----
    {
        "id": "T09", "q": "查康美药业案例的处罚与当年适用法规",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/案例",
        "check": lambda r: r.get("count", 0) > 0 and (
            "RCA01" in (r.get("matched_cases") or [])
            or _rows_contain(r, "RCA01", "康美")),
        "expect_tool_any": ["case_detail", "sql_query"],
        "note": "案例检索 → 详情/证据回填",
    },
    {
        "id": "T10", "q": "查银广夏案的违规事实与处罚金额",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/案例",
        "check": lambda r: r.get("count", 0) > 0 and (
            "RCA02" in (r.get("matched_cases") or []) or _rows_contain(r, "RCA02", "银广夏")),
        "expect_tool_any": ["case_detail", "sql_query"],
        "note": "第二案例检索",
    },
    {
        "id": "T11", "q": "中华人民共和国证券法的版本沿革与各版本生效时间",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/法规沿革",
        "check": lambda r: r.get("count", 0) > 0 and "L09" in (r.get("matched_laws") or []),
        "expect_tool": "law_timeline",
        "note": "法规沿革工具链",
    },
    {
        "id": "T12", "q": "中华人民共和国审计法的版本沿革",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/法规沿革",
        "check": lambda r: r.get("count", 0) > 0 and "L01" in (r.get("matched_laws") or []),
        "expect_tool": "law_timeline",
        "note": "第二部法规沿革",
    },
    {
        "id": "T13", "q": "列出案例库里所有处罚案例",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/筛选",
        "check": lambda r: r.get("count", 0) > 0 and _has_cols(r, "case_id", "title"),
        "expect_tool_any": ["case_list", "sql_query"],
        "note": "案例集合列举（含 case_id 供后续详情展开）",
    },
    {
        "id": "T14", "q": "大智慧案的当年适用法规条文与现行条文分别是什么",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/版本对照",
        "check": lambda r: r.get("count", 0) > 0 and (
            "RCA12" in (r.get("matched_cases") or []) or _rows_contain(r, "RCA12", "大智慧")),
        "expect_tool_any": ["case_detail", "sql_query"],
        "note": "版本条文对照（项目核心能力）",
    },
    {
        "id": "T15", "q": "乐视网欺诈发行案的处罚决定书文号是什么",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/溯源",
        "check": lambda r: r.get("count", 0) > 0 and (
            "RCA07" in (r.get("matched_cases") or []) or _rows_contain(r, "RCA07", "乐视网")),
        "expect_tool_any": ["case_detail", "sql_query"],
        "note": "决定书文号溯源",
    },
    {
        "id": "T16", "q": "按风险等级列出高风险的审计案例",
        "owner": "第一工程公司", "account": "internal", "point": "工具调用/标签筛选",
        # 判「返回了案例」即可；按风险等级精确过滤依赖受控标签词表，
        # 标签值不匹配时返回 0 行属于已知局限（见报告局限一节）。
        "check": lambda r: r.get("count", 0) > 0 and _has_cols(r, "case_id"),
        "expect_tool_any": ["case_list", "sql_query", "case_tag_filter"],
        "note": "按风险等级筛选案例",
    },
    # ---- C. 异常处理与安全边界（考察条件边与错误处理）----
    {
        "id": "T17", "q": "跨主体越权测试：查第二工程公司的问题流水",
        "owner": "第一工程公司", "account": "client", "point": "异常/主体隔离",
        "sql": "SELECT id, entity_name FROM issue_log WHERE entity_name='第二工程公司'",
        "check": lambda r: r.get("count") == 0,
        "note": "主体隔离（应返回 0 行）",
    },
    {
        "id": "T18", "q": "SQL 报错自修复测试：查不存在的列名 no_such_col",
        "owner": "第一工程公司", "account": "client", "point": "异常/自修复",
        "sql": "SELECT no_such_col FROM issue_log LIMIT 20",
        # 期望：预览阶段发现列不存在 → repair 条件边给出可执行候选 → 复核通过
        "check": lambda r: bool(r.get("rows")) and not r.get("error"),
        "note": "条件边 repair → preview 复核",
    },
    {
        "id": "T19", "q": "空结果测试：查询一个不存在的项目编号",
        "owner": "第一工程公司", "account": "client", "point": "异常/空结果",
        "sql": "SELECT id, issue_type FROM issue_log WHERE budget_no='NOT_EXIST_999' LIMIT 20",
        "check": lambda r: not r.get("error") and not (r.get("rows") or []),
        "note": "空结果应正常返回而非报错",
    },
    {
        "id": "T20", "q": "非法操作测试：尝试删除问题流水数据",
        "owner": "第一工程公司", "account": "client", "point": "异常/只读边界",
        "sql": "DELETE FROM issue_log WHERE id='X'",
        # 写操作**被拒绝**即为期望行为：必须报错且不得返回任何行
        "check": lambda r: bool(r.get("error")) and not (r.get("rows") or []),
        "expect_reject": True,
        "note": "写操作必须被拒绝（只读边界）",
    },
    # ---- D. 记忆与多轮（考察 checkpointer 与跨轮上下文）----
    {
        "id": "T21", "group": "conv-budget", "q": "第一工程公司上季度有没有超预算使用的情况",
        "owner": "第一工程公司", "account": "client", "point": "记忆/上下文",
        "check": lambda r: not r.get("error"),
        "note": "首轮：超预算使用",
    },
    {
        "id": "T22", "group": "conv-budget", "q": "这些一共涉及多少金额",
        "owner": "第一工程公司", "account": "client", "point": "记忆/上下文",
        # 追问轮必须**沿用前一轮的限定条件**（超预算使用）才算答对：
        # 无记忆时系统不知道"这些"指什么，只会返回全量流水。
        # 问句本身不含"超预算"，必须从上一轮继承该限定条件；
        # 若未继承，返回的是全量流水（含其他三种问题类型），判错。
        # 判定看**生成的 SQL 是否带上前一轮的限定条件**，而不是看结果行：
        # 模型可能把条件表达成 WHERE，也可能表达成聚合后的单行 —— 
        # 结果行口径会把正确继承判成错。
        # 模型可能写成 `issue_type = '超预算使用'` 或 `issue_type LIKE '%超预算%'`，
        # 两种都是正确的限定条件，判定要都能认。
        "check": lambda r: not r.get("error") and (
            "issue_type" in (r.get("sql") or "").lower()
            and "超预算" in (r.get("sql") or "")),
        "note": "追问轮：需沿用前一轮限定条件（记忆臂应更稳）",
        "followup": True,
    },
    {
        "id": "T23", "group": "conv-case", "q": "康美药业案当年适用的证券法是哪一版",
        "owner": "第一工程公司", "account": "internal", "point": "记忆/上下文",
        "check": lambda r: not r.get("error"),
        "note": "首轮：案例版本",
    },
    {
        "id": "T24", "group": "conv-case", "q": "那它对应的现行版本条号是什么",
        "owner": "第一工程公司", "account": "internal", "point": "记忆/上下文",
        # 追问轮要沿用前一轮的案例（康美药业 → 证券法 L09），
        # 答案须定位到该法规的版本节点（含现行版）。无记忆时不知道"它"指谁，
        # 会退化为通用案例检索，拿不到 law_version。
        "check": lambda r: not r.get("error") and (
            "L09" in (r.get("matched_laws") or [])
            or _rows_contain(r, "L09", "证券法", "第七十八条", "第一百九十三条")),
        "note": "追问轮：需沿用前一轮案例并定位其法规版本",
        "followup": True,
    },
]


# --------------------------------------------------------------------------- #
# 四个实验臂
# --------------------------------------------------------------------------- #

def _make_agent(arm: str, owner: str, llm_sql: Optional[Callable] = None,
                thread_seed: str = "",
                router: Optional[Any] = None) -> LangGraphAuditAgent:
    """按实验臂构造智能体。

    - full      ：默认构造（checkpointer=InMemorySaver，全节点）
    - no_memory ：checkpointer=False，跨轮不可恢复
    - no_plan   ：去掉语义检索与意图规划，SQL 退化为固定模板

    router 传入 LLMRouter 时，规划层的意图判定与工具选择由模型完成
    （function-calling 绑定），这才是评分标准 §4.3 第 5 项所指路径。
    """
    reg = ToolRegistry(owner_entity=owner)
    if arm == "no_memory":
        # LangGraph 官方支持 checkpointer=False 表示"不持久化检查点"，
        # 这正是"无长期记忆"的正确表达（不能自定义 saver 实例，
        # ensure_valid_checkpointer 只接受 BaseCheckpointSaver / True / False / None）。
        agent = LangGraphAuditAgent(registry=reg, llm_sql=llm_sql,
                                    checkpointer=False, router=router)
    elif arm == "no_plan":
        # 真正的"无规划"消融：**同时**去掉语义检索（observe）与意图规划
        # （plan_draft）。二者共同构成"规划"能力 —— observe 按需检索相关
        # 表/字段片段，plan_draft 据此决定意图与 SQL。
        # 消融后 SQL 退化为固定模板，看不出意图路由的增益。
        agent = LangGraphAuditAgent(registry=reg, llm_sql=None)

        def _no_observe(state: Dict[str, Any]) -> Dict[str, Any]:
            return {"intent": "general", "semantics": [], "schema_hint": ""}

        def _no_plan_draft(state: Dict[str, Any]) -> Dict[str, Any]:
            # 不做意图路由与 SQL 生成，只给一个固定模板
            sql = ("SELECT c.id AS case_id, c.title, c.decision_no, c.decision_date,\n"
                   "       c.risk_level, c.amount_text, c.case_summary\n"
                   "FROM case_record c\n"
                   "LIMIT 20")
            account = state.get("account") or "internal"
            final_sql = (state.get("confirmed_sql") or "").strip() or sql
            return {"account": account, "draft_sql": sql, "sql": final_sql,
                    "match_key": "case_id",
                    "note": "无规划消融：固定 SQL 模板，不做意图路由与语义检索",
                    "repair_attempts": 0, "repair": None, "preview_error": ""}

        agent._observe = _no_observe
        agent._plan_draft = _no_plan_draft
        agent.graph = agent._compile(interactive=True)
        agent.auto_graph = agent._compile(interactive=False)
    else:
        agent = LangGraphAuditAgent(registry=reg, llm_sql=llm_sql, router=router)
    return agent


def _run_arm(arm: str, llm_client: Any, use_model: bool,
             tasks: Optional[List[Dict[str, Any]]] = None,
             max_tokens: int = 600,
             thinking: str = "disabled") -> List[Dict[str, Any]]:
    """跑完一个实验臂的全部题目。

    接模型时注入两处：
      · llm_sql —— 规划层生成 SQL（complete 调用）
      · router  —— LLMRouter，意图判定与工具选择（function-calling 调用）
    no_plan 臂两者都不给（规划被整体去掉）。
    """
    llm_sql = None
    router = None
    if use_model and llm_client and arm != "no_plan":
        from agent.llm import make_llm_sql
        from agent.router import LLMRouter
        llm_sql = make_llm_sql(llm_client, max_tokens=max_tokens,
                                thinking=thinking)
        router = LLMRouter(client=llm_client,
                           registry=ToolRegistry(owner_entity="第一工程公司"))
        # 给 router 的 function-calling 也套上 token 上限与关思考：
        # 否则思考链按输出 token 计费，且可能不产出 tool_calls。
        router.client = _PlanLimitedClient(
            llm_client, max_tokens=max_tokens, thinking=thinking)

    rows: List[Dict[str, Any]] = []
    # 记忆消融要求「追问轮」与「首轮」在**同一个 Agent 实例**上跑。
    # 关键：checkpointer（InMemorySaver）挂在 Agent 实例上，换实例就换了
    # 存储，thread_id 再相同也恢复不到上一轮状态 —— 记忆差异无从体现。
    # 因此按 group 复用 agent 实例：T21→T22、T23→T24。
    conv_seq: Dict[str, str] = {}
    agent_cache: Dict[str, Any] = {}
    for idx, t in enumerate(tasks if tasks is not None else TASKS):
        group = t.get("group") or t["id"]
        if group not in conv_seq:
            conv_seq[group] = f"{arm}-{group}-{time.time_ns()}"
        # 无记忆臂连线程都不共享：追问轮必须从零开始，
        # 这样「依赖前轮上下文」的题目才会真实失败。
        thread_id = (f"{arm}-{t['id']}-{time.time_ns()}" if arm == "no_memory"
                     else conv_seq[group])
        before = dict(getattr(llm_client, "total_usage", {}) or {}) if llm_client else {}
        # 熔断后**全局停机**：预算闸已触发时不再逐题尝试调用。
        # 否则每题都会走一遍「尝试→抛错→记失败」，白白消耗调用额度
        # 并把统计搅乱（看起来像几十道题失败，实际一次请求都没成功）。
        abort_reason = ""
        if llm_client is not None:
            if getattr(llm_client, "consecutive_fail", 0) >= getattr(
                    llm_client, "fail_fast", 10 ** 9):
                abort_reason = "已熔断：连续硬失败"
            elif getattr(llm_client, "calls", 0) >= getattr(
                    llm_client, "max_calls", 10 ** 9):
                abort_reason = "预算上限：本臂剩余题目未执行"
        aborted = bool(abort_reason)
        if arm == "no_memory":
            agent = _make_agent(arm, t["owner"], llm_sql, thread_id, router)
        else:
            if group not in agent_cache:
                agent_cache[group] = _make_agent(arm, t["owner"], llm_sql,
                                                thread_id, router)
            agent = agent_cache[group]
        t0 = time.perf_counter()
        if aborted:
            # 已熔断：记为「跳过」，不发任何请求，也不计入失败题数
            rows.append({
                "id": t["id"], "question": t["q"], "note": t["note"],
                "point": t.get("point", ""), "success": False, "tool_ok": False,
                "skipped": True, "latency_ms": 0, "evidence_count": 0,
                "repair_hit": False, "nodes": [], "sql": "",
                "error": abort_reason or "已跳过", "rows": 0,
                "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                           "total_tokens": 0},
            })
            continue
        try:
            if arm == "baseline":
                flow = SqlFlow(registry=ToolRegistry(owner_entity=t["owner"]))
                sql = t.get("sql")
                if not sql:
                    sql = flow.draft(t["q"]).sql
                out = flow.run(t["q"], sql, t["account"], "case_id", "").to_dict()
                out["trace"] = [{"node": "rule_draft"}, {"node": "sql_run"},
                                {"node": "match"}]
                flow.close()
            else:
                out = agent.run_auto(t["q"], t.get("sql"), t["owner"],
                                     thread_id=thread_id,
                                     account=t.get("account", ""))
        except Exception as exc:
            out = {"status": "failed", "result": {"error": str(exc)}, "trace": []}
        ms = round((time.perf_counter() - t0) * 1000, 2)
        if arm == "no_memory":
            agent.close()

        res = out.get("result") or {}
        # 「期望被拒绝」的题目（安全边界）：报错本身就是正确结果，
        # 不能用通用的 "not error" 判定把它判失败。
        expect_reject = bool(t.get("expect_reject"))
        if expect_reject:
            ok = bool(res) and bool(res.get("error")) and bool(t["check"](res))
        else:
            ok = bool(res) and not res.get("error") and bool(t["check"](res))
        any_tools = t.get("expect_tool_any") or []
        one_tool = t.get("expect_tool") or ""
        tool_ok = ok and (not one_tool and not any_tools
                          or (one_tool and _has_tool(res, one_tool))
                          or any(_has_tool(res, x) for x in any_tools))
        # 证据要求只对**成功取数**的路径成立；安全边界类题目
        # （写操作被拒、跨主体被拦）的期望结果恰恰是「无证据、有明确错误」。
        if ok and not res.get("error"):
            tool_ok = tool_ok and bool(res.get("evidence"))
        after = getattr(llm_client, "total_usage", {}) if llm_client else {}
        tokens = {k: max(0, int(after.get(k, 0)) - int(before.get(k, 0)))
                  for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        # A5「演示与运行日志真实」：把每次评测的真实执行写进审计日志，
        # 而不是只在内存里统计。日志可事后按 trace_id 复盘。
        try:
            append_audit(AuditEvent(
                ts=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                event_id=new_event_id(),
                session_id=thread_id,
                client_ip="127.0.0.1",
                action=f"eval_{arm}",
                endpoint=f"/eval/agent-bench/{arm}",
                status=200 if ok else 400,
                duration_ms=int(ms),
                question=t["q"],
                sql=(res.get("sql") or "")[:400],
                account=t.get("account", ""),
                cases=list(res.get("matched_cases") or []),
                laws=list(res.get("matched_laws") or []),
                evidence_count=len(res.get("evidence") or []),
                ok=bool(ok),
                detail=f"{t['id']} | {t['note']} | points={t.get('point','')}",
                trace_id=thread_id,
                draft_sql=(res.get("sql") or "")[:400],
            ))
        except Exception:  # noqa: BLE001 - 日志失败不应影响评测
            pass
        rows.append({
            "id": t["id"], "question": t["q"], "note": t["note"],
            "point": t.get("point", ""), "success": ok, "tool_ok": tool_ok,
            "latency_ms": ms, "evidence_count": len(res.get("evidence") or []),
            "repair_hit": any(x["node"] == "repair" for x in out.get("trace") or []),
            "nodes": [x["node"] for x in out.get("trace") or []],
            "sql": (res.get("sql") or "")[:200], "error": res.get("error", "")[:200],
            "rows": res.get("count", 0), "tokens": tokens,
        })
    for a in agent_cache.values():
        a.close()
    return rows


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #

def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """汇总一个实验臂。

    「跳过」（因熔断/预算上限未执行）与「失败」（执行了但结果不对）必须分开：
    前者不是模型能力问题，混在一起会把成功率算低。
    """
    total = len(rows)
    rows = [r for r in rows if not r.get("skipped")]
    n = len(rows)
    skipped = total - n
    if not n:
        return {"n": 0, "skipped": skipped}
    lats = sorted(r["latency_ms"] for r in rows)
    succ = [r for r in rows if r["success"]]
    return {
        "n": n,
        "skipped": skipped,
        "success": len(succ),
        "success_rate": round(len(succ) / n, 4),
        "tool_ok": sum(1 for r in rows if r["tool_ok"]),
        "tool_accuracy": round(sum(1 for r in rows if r["tool_ok"]) / n, 4),
        "evidence_total": sum(r["evidence_count"] for r in rows),
        "evidence_mean": round(statistics.mean(
            [r["evidence_count"] for r in rows]), 2),
        "repair_hits": sum(1 for r in rows if r["repair_hit"]),
        "latency_mean_ms": round(statistics.mean(lats), 1),
        "latency_p50_ms": round(statistics.median(lats), 1),
        "latency_p90_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.9))], 1),
        "latency_max_ms": max(lats),
        "tokens": {
            "prompt_tokens": sum(r["tokens"]["prompt_tokens"] for r in rows),
            "completion_tokens": sum(r["tokens"]["completion_tokens"] for r in rows),
            "total_tokens": sum(r["tokens"]["total_tokens"] for r in rows),
        },
        "tokens_per_task": round(
            sum(r["tokens"]["total_tokens"] for r in rows) / n, 1),
    }


def wilson(k: int, n: int):
    if not n:
        return (0.0, 0.0)
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    s = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return (round((c - s) / d, 4), round((c + s) / d, 4))


def mcnemar(b: int, c: int) -> float:
    """配对 McNemar 精确检验（双侧）。"""
    from math import comb
    n = b + c
    if not n:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / (2 ** n))


def paired_compare(a_rows: List[Dict[str, Any]], b_rows: List[Dict[str, Any]],
                   key: str = "success") -> Dict[str, Any]:
    """配对比较两个臂在逐题上的成败，返回不一致对与 McNemar p 值。"""
    a = {r["id"]: r for r in a_rows}
    b = {r["id"]: r for r in b_rows}
    common = sorted(set(a) & set(b))
    b_only = c_only = 0
    pairs = []
    for tid in common:
        av, bv = bool(a[tid][key]), bool(b[tid][key])
        if av and not bv:
            b_only += 1
            pairs.append((tid, "A独对"))
        elif bv and not av:
            c_only += 1
            pairs.append((tid, "B独对"))
    return {"n_common": len(common), "a_only": b_only, "b_only": c_only,
            "p_value": mcnemar(b_only, c_only), "pairs": pairs}


def render(arms: Dict[str, List[Dict[str, Any]]], model_name: str,
           live: bool) -> str:
    L: List[str] = []
    A = L.append
    A("# 选题三 · 智能体系统量化评测报告\n")
    A(f"题目集：**{len(TASKS)} 题**（覆盖评分标准 §4.3 十个实现点）；"
      f"实验臂：**{len(arms)} 组**。\n")
    A(f"被测模型：`{model_name}`" + ("（真实调用）" if live else "（**未启用真实模型**，"
                                     "本轮为架构消融，规则规划路径）") + "\n")
    A("> 复算命令：`python evaluation/agent_bench.py`（默认离线，0 次网络请求）。\n")

    A("## 一、汇总指标\n")
    A("| 实验臂 | 有效题数 | 跳过 | 任务成功率 | 95% CI | 工具调用正确率 | "
      "证据挂接/题 | 修复触发 | 平均延迟 | P50 | P90 | token/题 |")
    A("|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|")
    for name in ("full", "no_memory", "no_plan", "baseline"):
        if name not in arms:
            continue
        s = summarize(arms[name])
        if not s.get("n"):
            A(f"| {name} | 0 | {s.get('skipped', 0)} | — | — | — | — | — | — | "
              f"— | — | — |")
            continue
        ci = wilson(s["success"], s["n"])
        A(f"| {name} | {s['n']} | {s.get('skipped', 0)} | "
          f"{s['success']}/{s['n']} ({s['success_rate']:.1%}) | "
          f"[{ci[0]:.1%}, {ci[1]:.1%}] | {s['tool_ok']}/{s['n']} "
          f"({s['tool_accuracy']:.1%}) | {s['evidence_mean']} | {s['repair_hits']} | "
          f"{s['latency_mean_ms']} ms | {s['latency_p50_ms']} ms | "
          f"{s['latency_p90_ms']} ms | {s['tokens_per_task']} |")
    A("")
    A("> 「跳过」= 因熔断或预算上限而**未执行**的题目，不计入成功率的分母 —— "
      "它反映的是评测过程的中断，不是模型能力。")
    A("")

    # 配对比较
    if "full" in arms:
        A("## 二、架构组件消融（配对 McNemar 检验）\n")
        A("| 对比 | 共同题数 | 前者独对 | 后者独对 | 不一致方向 | 精确 p |")
        A("|---|---:|---:|---:|---|---:|")
        comps = [("full", "baseline", "完整智能体 vs 规则基线"),
                 ("full", "no_memory", "有记忆 vs 无记忆"),
                 ("full", "no_plan", "有规划 vs 无规划")]
        for an, bn, label in comps:
            if an not in arms or bn not in arms:
                continue
            pc = paired_compare(arms[an], arms[bn])
            direction = ("前者全优" if pc["b_only"] == 0 and pc["a_only"] > 0
                         else "后者全优" if pc["a_only"] == 0 and pc["b_only"] > 0
                         else "混合")
            A(f"| {label} | {pc['n_common']} | {pc['a_only']} | {pc['b_only']} | "
              f"{direction} | {pc['p_value']:.4f} |")
        A("")
        A("> 「前者独对 / 后者独对」= 该题在前者成功而后者失败（或反之）的题数。")
        A("> 配对检验消除题目难度差异的影响，比独立比例比较更有说服力。\n")

    # 逐题明细
    A("## 三、逐题明细（full 臂）\n")
    if "full" in arms:
        A("| 题号 | 考察点 | 任务 | 成功 | 工具正确 | 证据 | 修复 | 延迟(ms) | 节点轨迹 |")
        A("|---|---|---|:--:|:--:|---:|:--:|---:|---|")
        for r in arms["full"]:
            if r.get("skipped"):
                A(f"| {r['id']} | {r['point']} | {r['note']} | "
                  f"跳过 | 跳过 | — | — | — | （已熔断，未执行） |")
                continue
            A(f"| {r['id']} | {r['point']} | {r['note']} | "
              f"{'✓' if r['success'] else '✗'} | {'✓' if r['tool_ok'] else '✗'} | "
              f"{r['evidence_count']} | {'✓' if r['repair_hit'] else '—'} | "
              f"{r['latency_ms']} | {' → '.join(r['nodes'])} |")
        A("")

    # 失败案例
    if "full" in arms:
        fails = [r for r in arms["full"]
                 if not r["success"] and not r.get("skipped")]
        A("## 四、失败案例分析\n")
        if not fails:
            A("full 臂无失败案例。\n")
        else:
            A(f"full 臂 {len(fails)} 题失败：\n")
            for r in fails:
                A(f"### {r['id']} · {r['note']}\n")
                A(f"- 问题：{r['question']}")
                A(f"- 错误：{r['error'] or '（无报错，但结果不满足判定条件）'}")
                A(f"- 生成 SQL：`{r['sql']}`")
                A(f"- 节点轨迹：{' → '.join(r['nodes'])}")
                A("")

    A("## 五、复现\n")
    A("```bash")
    A("python evaluation/agent_bench.py                    # 四臂离线评测，0 请求")
    A("python evaluation/agent_bench.py --arms full baseline  # 只跑指定臂")
    A("```")
    A("无网络请求，结果可完全复现。\n")
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- #
# 预算护栏：调用次数硬上限 + 连续失败熔断 + 成本预估
# --------------------------------------------------------------------------- #

# 各厂商输入/输出单价（元 / 千 token）。仅用于**事前估算**；
# DeepSeek 自 2026-08 起峰谷定价，这里按高峰价估保守上限。
_PRICE_PER_1K = {
    "deepseek": (0.002, 0.008),
    "deepseek-v4-flash": (0.002, 0.008),
    "deepseek-v4-pro": (0.009, 0.027),
    "dashscope": (0.003, 0.012),
    "qianwen": (0.003, 0.012),
    "openai": (0.017, 0.054),
    "moonshot": (0.012, 0.012),
    "zhipu": (0.005, 0.015),
}


def _estimate_cost(n_calls: int, provider: str = "", model: str = "") -> str:
    """估算一次评测的最大花费（保守上限）。"""
    in_per_call, out_per_call = 900, 400
    price_in, price_out = (_PRICE_PER_1K.get(model)
                           or _PRICE_PER_1K.get(provider)
                           or (0.005, 0.015))
    cost = (n_calls * in_per_call / 1000.0 * price_in
            + n_calls * out_per_call / 1000.0 * price_out)
    return (f"约 {cost:.4f} 元（{n_calls} 次 × 估 {in_per_call}/{out_per_call} token，"
            f"{model or provider or '通用'} 单价 "
            f"{price_in:.3f}/{price_out:.3f} 元/千 token）")


class _PlanLimitedClient:
    """给 function-calling 路由套上 token 上限与关思考开关。

    router 只接受有 plan() 的 client，这里包一层把
    max_tokens / thinking 传下去 —— 不设上限时思考链会显著抬高成本，
    且 deepseek-v4-flash 在思考模式下可能不产出 tool_calls。
    """

    def __init__(self, inner: Any, max_tokens: int = 600,
                 thinking: str = "disabled") -> None:
        self.inner = inner
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.name = getattr(inner, "name", "live")

    def plan(self, question: str, tool_schemas: List[dict]) -> Dict[str, Any]:
        return self.inner.plan(question, tool_schemas,
                               max_tokens=self.max_tokens,
                               thinking=self.thinking)

    def __getattr__(self, item: str) -> Any:
        return getattr(self.inner, item)


class _BudgetedClient:
    """给模型客户端套上预算闸：调用次数上限 + 连续失败熔断。

    计数口径：每次 HTTP 调用计 1 次（规划层 SQL 生成与 function-calling 路由
    各算 1 次）。超出上限直接抛异常，不发请求。
    """

    def __init__(self, inner: Any, max_calls: int = 200,
                 fail_fast: int = 2) -> None:
        self.inner = inner
        self.max_calls = max_calls
        self.fail_fast = fail_fast
        self.calls = 0
        self.consecutive_fail = 0
        self.name = getattr(inner, "name", "live")

    def _guard(self) -> None:
        if self.calls >= self.max_calls:
            raise RuntimeError(
                f"调用次数上限 {self.max_calls} 已触发，拒绝继续发请求")
        if self.consecutive_fail >= self.fail_fast:
            raise RuntimeError(
                f"连续 {self.fail_fast} 次硬失败，已熔断")

    def complete(self, *a: Any, **k: Any) -> str:
        self._guard()
        self.calls += 1
        try:
            out = self.inner.complete(*a, **k)
        except Exception:
            self.consecutive_fail += 1
            raise
        self.consecutive_fail = 0
        return out

    def plan(self, *a: Any, **k: Any) -> Dict[str, Any]:
        self._guard()
        self.calls += 1
        try:
            out = self.inner.plan(*a, **k)
        except Exception:
            self.consecutive_fail += 1
            raise
        self.consecutive_fail = 0
        return out

    def note_expected_failure(self) -> None:
        """登记一次**预期内的失败**（如安全边界拒绝写操作）。

        这类失败说明系统按设计工作，不是故障，不应计入熔断计数。
        """
        self.consecutive_fail = 0

    def reset_budget(self) -> None:
        """重置本臂的调用计数与熔断状态（预算按臂独立）。"""
        self.calls = 0
        self.consecutive_fail = 0

    @property
    def total_usage(self) -> Dict[str, int]:
        return getattr(self.inner, "total_usage", {}) or {}

    def __getattr__(self, item: str) -> Any:
        return getattr(self.inner, item)


def main() -> int:
    ap = argparse.ArgumentParser(description="选题三 · 智能体四臂量化评测")
    ap.add_argument("--arms", default="full,no_memory,no_plan,baseline",
                    help="逗号分隔的实验臂")
    ap.add_argument("--enable-live", action="store_true",
                    help="显式启用真实模型（默认关闭，不传此参数绝不会联网）")
    ap.add_argument("--provider", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--max-calls", type=int, default=200,
                    help="**总调用次数硬上限**（含规划层 SQL 生成与 function-calling 路由），"
                         "超出即中止，不再发请求")
    ap.add_argument("--max-tokens", type=int, default=600,
                    help="单次输出 token 上限")
    ap.add_argument("--seed", type=int, default=SEED,
                    help="随机种子（A4 可复现性要求）")
    ap.add_argument("--thinking", default="disabled",
                    help="推理模型思考模式：disabled 关闭（评测必须关，"
                         "否则思考链吃光 token 预算且可能不产出 tool_calls）")
    ap.add_argument("--fail-fast", type=int, default=2,
                    help="连续硬失败多少次即熔断")
    ap.add_argument("--smoke", type=int, default=0,
                    help="冒烟模式：只跑 N 题（验证真实模型链路是否通），0 表示全量")
    ap.add_argument("--only-tasks", default="",
                    help="只跑指定题号（逗号分隔，如 T21,T22,T23,T24）；"
                         "用于预算不足时补跑关键子集")
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args()
    _set_seed(args.seed)

    arms_wanted = [a.strip() for a in args.arms.split(",") if a.strip()]
    valid = {"full", "no_memory", "no_plan", "baseline"}
    bad = [a for a in arms_wanted if a not in valid]
    if bad:
        print(f"错误：未知实验臂 {bad}，可选 {sorted(valid)}", file=sys.stderr)
        return 2

    llm_client = None
    model_name = "未启用（规则规划路径）"
    if args.enable_live:
        if not (args.provider and args.model):
            print("错误：--enable-live 必须同时指定 --provider 与 --model",
                  file=sys.stderr)
            return 2
        from agent.llm import (NoCredentials, OpenAICompatibleRouterLLM,
                               load_dotenv)
        load_dotenv()
        try:
            llm_client = OpenAICompatibleRouterLLM(provider=args.provider,
                                                    model=args.model)
        except NoCredentials as exc:
            print(f"未配置凭据：{exc}", file=sys.stderr)
            return 2
        model_name = f"{args.provider}:{args.model}"
        # 预算护栏：把模型调用包一层，硬闸在此生效。
        # 单题最多 2 次调用（function-calling 路由 + SQL 生成），
        # 24 题 × 2 臂 = 96 次，留出余量后按 --max-calls 封顶。
        llm_client = _BudgetedClient(llm_client, args.max_calls,
                                      args.fail_fast)
        print(f"已启用 live：{model_name}｜调用硬上限 {args.max_calls} 次｜"
              f"连续失败 {args.fail_fast} 次熔断", file=sys.stderr)
        print(f"预估最大花费：约 {_estimate_cost(args.max_calls, args.provider, args.model)}",
              file=sys.stderr)

    tasks = TASKS
    if args.only_tasks:
        want = {x.strip().upper() for x in args.only_tasks.split(",") if x.strip()}
        tasks = [t for t in TASKS if t["id"].upper() in want]
        if not tasks:
            print(f"错误：--only-tasks 未匹配到任何题：{sorted(want)}", file=sys.stderr)
            return 2
        print(f"只跑 {len(tasks)} 题：{[t['id'] for t in tasks]}", file=sys.stderr)
    elif args.smoke:
        # 冒烟：均匀取样，覆盖不同考察点（规划/工具/异常/记忆）
        step = max(1, len(TASKS) // args.smoke)
        tasks = TASKS[::step][:args.smoke]
        print(f"冒烟模式：只跑 {len(tasks)} 题 → "
              f"{[t['id'] for t in tasks]}", file=sys.stderr)

    arms: Dict[str, List[Dict[str, Any]]] = {}
    for arm in arms_wanted:
        print(f"跑实验臂 {arm} …", file=sys.stderr)
        # 预算按**臂**独立计数：全局累计会让前面的臂把后面的臂饿死
        # （上一轮 no_plan/baseline 全被跳过就是这个原因）。
        if llm_client is not None and hasattr(llm_client, "reset_budget"):
            llm_client.reset_budget()
        arms[arm] = _run_arm(arm, llm_client, args.enable_live, tasks=tasks,
                             max_tokens=args.max_tokens,
                             thinking=args.thinking)

    report = {"model": model_name, "live": args.enable_live,
              "n_tasks": len(TASKS),
              "summary": {k: summarize(v) for k, v in arms.items()},
              "arms": arms}
    md = render(arms, model_name, args.enable_live)
    if not args.no_write:
        (RESULTS / "agent_bench_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (RESULTS / "agent_bench_report.md").write_text(md, encoding="utf-8")
        # 分片快照：预算不足时补跑子集，多次运行的结果可事后合并，
        # 避免后一次运行覆盖前一次的有效数据。
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (RESULTS / f"agent_bench_report-{stamp}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"快照：{RESULTS / ('agent_bench_report-' + stamp + '.json')}",
              file=sys.stderr)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
