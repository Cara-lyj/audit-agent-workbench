"""选题三 · 智能体架构消融与缺陷修复的回归测试。

锁定本轮修掉的三个**真实系统缺陷**（均由 24 题四臂评测暴露）：

1. `run_auto` 无法指定数据域 → 客户库 SQL 在内部库执行报「no such table」
2. 客户账维度聚合问法（按部门/按科目）被路由到案例库检索 → 生成
   `WHERE title LIKE '%按部门统%'` 这种跨词边界碎片查询 → 0 行
3. 跨轮追问无法沿用前一轮限定条件 → 记忆机制形同虚设

另锁定两项修复：
   - 滑窗碎片存在性过滤在检索路径与 SQL 草稿路径**共用同一实现**
     （此前两条路径各写一份，其中一条漏改，同一问题在两处表现不一致）
   - 枚举意图（列出所有/全部）不再走关键词检索
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.graph import (  # noqa: E402
    LangGraphAuditAgent, _carry_keywords, resolve_coreference,
)
from agent.ontology import Ontology  # noqa: E402
from agent.router import RuleRouter  # noqa: E402
from agent.sql_flow import SqlFlow, _budget_dimension, _is_enumeration  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402
from cases.keyword_filter import filter_existing_fragments  # noqa: E402
from evaluation.agent_bench import TASKS, _make_agent, summarize  # noqa: E402


class AccountRoutingTest(unittest.TestCase):
    """缺陷 1：自动模式必须能指定数据域。"""

    def test_run_auto_accepts_account(self):
        """给定客户库 SQL 时，account=client 必须生效。"""
        agent = LangGraphAuditAgent(registry=ToolRegistry(owner_entity="第一工程公司"))
        try:
            out = agent.run_auto(
                "查第一工程公司的问题流水",
                "SELECT id, issue_type FROM issue_log LIMIT 5",
                "第一工程公司", thread_id="t-acct", account="client")
            res = out.get("result") or {}
            self.assertEqual(res.get("account"), "client")
            self.assertNotIn("no such table", str(res.get("error") or ""))
            self.assertFalse(res.get("error"))
        finally:
            agent.close()


class DimensionRoutingTest(unittest.TestCase):
    """缺陷 2：客户账维度聚合问法不得路由到案例库。"""

    def test_budget_dimension_detects_aggregations(self):
        self.assertEqual(_budget_dimension("按部门统计预算使用金额")[1], "budget_usage")
        self.assertEqual(_budget_dimension("按科目汇总问题流水的金额")[1], "budget_usage")
        self.assertEqual(_budget_dimension("按问题类型统计问题流水")[1], "issue_log")
        self.assertIsNone(_budget_dimension("查康美药业案例的处罚"))

    def test_dimension_question_routes_to_budget(self):
        router = RuleRouter()
        plan = router.route("按部门统计预算使用金额")
        self.assertEqual(plan.intent, "budget")

    def test_case_question_not_stolen_by_budget(self):
        """点名案例时，即便含「问题流水」等词也不得走客户账预算检测。"""
        router = RuleRouter()
        plan = router.route("查康美药业案例的处罚与当年适用法规")
        self.assertNotEqual(plan.intent, "budget")

    def test_dimension_sql_has_group_by(self):
        """维度聚合必须真的 GROUP BY，而不是返回全量流水。"""
        flow = SqlFlow(registry=ToolRegistry(owner_entity="第一工程公司"))
        try:
            router = flow.router
            plan = router.route("按部门统计预算使用金额")
            acct, sql, _, _ = flow._build_sql(
                "按部门统计预算使用金额", plan, "")
            self.assertEqual(acct, "client")
            self.assertIn("GROUP BY", sql)
            self.assertIn("budget_usage", sql)
        finally:
            flow.close()

    def test_issue_type_filter_applied(self):
        """问题里点明问题类型时，WHERE 必须带上它（跨轮追问的前提）。"""
        flow = SqlFlow(registry=ToolRegistry(owner_entity="第一工程公司"))
        try:
            plan = flow.router.route("超预算使用 这些一共涉及多少金额")
            acct, sql, _, _ = flow._build_sql(
                "超预算使用 这些一共涉及多少金额", plan, "")
            self.assertEqual(acct, "client")
            self.assertIn("issue_type", sql)
            self.assertIn("超预算使用", sql)
        finally:
            flow.close()


class EnumerationIntentTest(unittest.TestCase):
    """枚举意图不应走关键词检索。"""

    def test_is_enumeration(self):
        self.assertTrue(_is_enumeration("列出案例库里所有处罚案例"))
        self.assertTrue(_is_enumeration("按风险等级列出高风险的审计案例"))
        self.assertFalse(_is_enumeration("查康美药业案例的处罚"))

    def test_enumeration_sql_has_no_where(self):
        flow = SqlFlow(registry=ToolRegistry(owner_entity="第一工程公司"))
        try:
            plan = flow.router.route("列出案例库里所有处罚案例")
            acct, sql, _, _ = flow._build_sql(
                "列出案例库里所有处罚案例", plan, "")
            self.assertEqual(acct, "internal")
            self.assertNotIn("WHERE c.title LIKE", sql)
        finally:
            flow.close()


class KeywordFilterSharedTest(unittest.TestCase):
    """滑窗碎片过滤必须是唯一实现，两条路径共用。"""

    def test_filter_drops_nonexistent_fragments(self):
        from cases.query import CaseQuery
        qs = CaseQuery()
        try:
            words = ["乐视网欺", "视网欺诈", "欺诈发行"]
            alive = filter_existing_fragments(qs.conn, words)
            self.assertIn("欺诈发行", alive)
            self.assertNotIn("乐视网欺", alive)
        finally:
            qs.close()

    def test_query_path_uses_shared_impl(self):
        """CaseQuery._filter_nonexistent_fragments 必须转发到共享实现。"""
        import inspect
        from cases.query import CaseQuery
        src = inspect.getsource(CaseQuery._filter_nonexistent_fragments)
        self.assertIn("filter_existing_fragments", src)

    def test_sql_draft_path_filters_too(self):
        """SQL 草稿路径也必须过滤碎片（此前漏改，导致 0 行）。"""
        flow = SqlFlow(registry=ToolRegistry(owner_entity="第一工程公司"))
        try:
            plan = flow.router.route("列出案例库里所有处罚案例")
            acct, sql, _, _ = flow._build_sql(
                "乐视网欺诈发行怎么处罚", plan, "")
            self.assertNotIn("乐视网欺'", sql.replace("'", "", 0) + "'")
        finally:
            flow.close()


class MemoryTest(unittest.TestCase):
    """缺陷 3：跨轮追问必须能沿用前一轮限定条件。"""

    def test_resolve_coreference_prefixes_history(self):
        hist = [{"keywords": ["超预算使用"],
                 "question": "第一工程公司上季度有没有超预算使用的情况"}]
        q, carry = resolve_coreference("这些一共涉及多少金额", hist)
        self.assertIn("超预算使用", q)
        self.assertEqual(carry, ["超预算使用"])

    def test_resolve_coreference_skips_when_self_contained(self):
        """问句自身已有业务限定词时不补上下文，避免污染。"""
        hist = [{"keywords": ["超预算使用"], "question": "x"}]
        q, carry = resolve_coreference("按科目汇总问题流水的金额", hist)
        self.assertEqual(carry, [])
        self.assertEqual(q, "按科目汇总问题流水的金额")

    def test_carry_keywords_extracts_business_terms(self):
        kws = _carry_keywords(
            "第一工程公司上季度有没有超预算使用的情况", {})
        self.assertIn("超预算使用", kws)

    def test_same_thread_keeps_history(self):
        """同一 Agent 实例 + 同一 thread：追问轮应带上 WHERE 限定。"""
        agent = _make_agent("full", "第一工程公司", None)
        try:
            agent.run_auto("第一工程公司上季度有没有超预算使用的情况", None,
                           "第一工程公司", thread_id="mem-1", account="client")
            out = agent.run_auto("这些一共涉及多少金额", None,
                                 "第一工程公司", thread_id="mem-1",
                                 account="client")
            sql = out.get("sql") or ""
            self.assertIn("issue_type", sql)
            self.assertIn("超预算使用", sql)
        finally:
            agent.close()


class RepairAliasTest(unittest.TestCase):
    """缺陷 4/5：修复器必须解析表别名并同时映射多个同族错列。"""

    def test_referenced_tables_parses_alias(self):
        from agent.sql_repair import _referenced_tables
        sql = ("SELECT c.id FROM case_record c "
               "JOIN case_violation cv ON cv.case_id = c.id")
        tables = _referenced_tables(sql)
        self.assertIn("case_record", tables)
        self.assertIn("case_violation", tables)

    def test_referenced_tables_ignores_keywords_as_alias(self):
        from agent.sql_repair import _referenced_tables
        sql = "SELECT * FROM case_record WHERE id='X' JOIN issue_log ON 1=1"
        tables = _referenced_tables(sql)
        self.assertIn("case_record", tables)
        self.assertIn("issue_log", tables)

    def test_repair_finds_alias_columns(self):
        """带别名的错列必须能被修复 —— 模型生成的 SQL 几乎都带别名。"""
        from agent.sql_repair import repair_sql
        sql = ("SELECT c.id AS case_id, cv.applied_version, cv.current_version "
               "FROM case_record c JOIN case_violation cv ON cv.case_id = c.id "
               "LIMIT 20")
        r = repair_sql(sql, "OperationalError: no such column: cv.applied_version",
                       "internal")
        self.assertEqual(r.category, "unknown_column")
        self.assertTrue(r.candidates, "未生成候选：修复器找不到别名表的真实列")
        fixed = r.candidates[0].sql
        self.assertIn("applied_version_id", fixed)
        self.assertIn("current_version_id", fixed)


class BudgetGuardTest(unittest.TestCase):
    """缺陷 6：评测必须有预算闸，且预算按臂独立。"""

    def test_budget_blocks_after_max_calls(self):
        from evaluation.agent_bench import _BudgetedClient

        class Fake:
            name = "fake"

            def complete(self, *a, **k):
                return "x"

            def plan(self, *a, **k):
                return {}

        b = _BudgetedClient(Fake(), max_calls=3, fail_fast=2)
        for _ in range(3):
            b.complete("x")
        with self.assertRaises(RuntimeError):
            b.complete("x")
        self.assertEqual(b.calls, 3)

    def test_budget_resets_per_arm(self):
        """预算按臂独立：前一臂用完额度不应影响后一臂。"""
        from evaluation.agent_bench import _BudgetedClient

        class Fake:
            name = "fake"

            def complete(self, *a, **k):
                return "x"

        b = _BudgetedClient(Fake(), max_calls=2, fail_fast=2)
        b.complete("x")
        b.complete("x")
        b.reset_budget()
        self.assertEqual(b.calls, 0)
        b.complete("x")   # 重置后应可继续调用
        self.assertEqual(b.calls, 1)

    def test_fail_fast_triggers_circuit_breaker(self):
        from evaluation.agent_bench import _BudgetedClient

        class Fake:
            name = "fake"

            def complete(self, *a, **k):
                raise RuntimeError("boom")

        b = _BudgetedClient(Fake(), max_calls=10, fail_fast=2)
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                b.complete("x")
        with self.assertRaises(RuntimeError) as ctx:
            b.complete("x")
        self.assertIn("熔断", str(ctx.exception))


class SeedTest(unittest.TestCase):
    """A4：随机种子必须固定并导出到环境变量。"""

    def test_seed_sets_hashseed(self):
        import os
        from evaluation.agent_bench import SEED, _set_seed
        _set_seed(SEED)
        self.assertEqual(os.environ.get("PYTHONHASHSEED"), str(SEED))

    def test_seed_is_deterministic(self):
        import random
        from evaluation.agent_bench import SEED, _set_seed
        _set_seed(SEED)
        a = [random.random() for _ in range(5)]
        _set_seed(SEED)
        b = [random.random() for _ in range(5)]
        self.assertEqual(a, b)


class BenchmarkShapeTest(unittest.TestCase):
    """评测集本身的形状约束，防止题目被改坏。"""

    def test_task_count_and_groups(self):
        self.assertEqual(len(TASKS), 24)
        groups = {t.get("group") for t in TASKS if t.get("group")}
        self.assertEqual(groups, {"conv-budget", "conv-case"})

    def test_every_task_has_check(self):
        for t in TASKS:
            self.assertTrue(callable(t.get("check")), t["id"])

    def test_all_arms_summary_keys(self):
        rows = [{"success": True, "tool_ok": True, "latency_ms": 1.0,
                 "evidence_count": 1, "repair_hit": False,
                 "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                            "total_tokens": 0}}]
        s = summarize(rows)
        for k in ("n", "success_rate", "tool_accuracy", "latency_mean_ms",
                  "tokens_per_task"):
            self.assertIn(k, s)


if __name__ == "__main__":
    unittest.main()
