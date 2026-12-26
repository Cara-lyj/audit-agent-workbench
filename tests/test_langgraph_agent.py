"""LangGraph 编排层测试：State / Node / Conditional Edge / interrupt / 主体隔离。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.graph import LangGraphAuditAgent  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402


class LangGraphAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = LangGraphAuditAgent(
            registry=ToolRegistry(owner_entity="第一工程公司"))

    def tearDown(self) -> None:
        self.agent.close()

    def test_state_graph_nodes_and_interrupt_resume(self) -> None:
        q = "复盘问题流水的当年适用口径和现行口径"
        draft = self.agent.draft(q, "t-normal", "第一工程公司")
        self.assertEqual(draft["account"], "client")
        self.assertEqual(draft["count"], 16)   # 第一工程公司 4 年 × 4 类问题
        self.assertEqual(draft["preview_error"], "")
        self.assertEqual([t["node"] for t in draft["trace"]],
                         ["observe", "plan_draft", "preview"])
        self.assertTrue(draft["schema_hint"])

        out = self.agent.confirm("t-normal", draft["draft_sql"])
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["result"]["count"], 16)
        self.assertTrue(out["result"]["evidence"])
        self.assertIn("不构成审计定性", out["result"]["answer"])
        nodes = [t["node"] for t in out["trace"]]
        self.assertEqual(nodes, ["observe", "plan_draft", "preview",
                                 "human_confirm", "execute", "finalize"])

    def test_conditional_edge_repairs_invalid_sql(self) -> None:
        """非法列触发 preview 失败 → 条件边 repair → 回到 preview 复核。"""
        out = self.agent.run_auto("查问题流水", "SELECT no_such_col FROM issue_log",
                                  owner_entity="第一工程公司")
        nodes = [t["node"] for t in out["trace"]]
        self.assertIn("repair", nodes)
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["result"]["count"], 16)

    def test_auto_mode_and_tenant_isolation(self) -> None:
        sql = "SELECT id, entity_name FROM issue_log"
        out = self.agent.run_auto("复盘当年口径", sql, owner_entity="第一工程公司")
        self.assertEqual(out["status"], "done")
        rows = out["result"]["rows"]
        self.assertEqual(len(rows), 16)
        self.assertTrue(all(r["entity_name"] == "第一工程公司" for r in rows))
        self.assertEqual([t["node"] for t in out["trace"]],
                         ["observe", "plan_draft", "preview", "execute", "finalize"])

    def test_edge_mapping_exposes_state_graph(self) -> None:
        graph = self.agent.graph.get_graph()
        self.assertIn("observe", graph.nodes)
        self.assertIn("human_confirm", graph.nodes)
        self.assertIn("plan_draft", graph.nodes)
        branches = graph.edges
        self.assertTrue(any("preview" in str(e) for e in branches))


if __name__ == "__main__":
    unittest.main()
