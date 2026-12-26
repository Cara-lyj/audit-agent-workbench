"""Agent 问答冒烟测试：意图路由 / 证据挂接 / 有界自主。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import AuditAgent  # noqa: E402
from agent.ontology import Ontology  # noqa: E402


class AgentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.agent = AuditAgent()
        cls.ontology = Ontology()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.agent.close()

    def test_law_version_answer(self) -> None:
        ans = self.agent.ask("康美药业当时依据哪一版证券法？")
        self.assertEqual(ans.intent, "law_timeline")
        self.assertIn("RCA01", ans.detected_cases)
        # 康美案发 2016—2018 年，2014-08-31 第三次修正后至 2019 年修订前，
        # 有效文本为「第三次修正」版；早前误标「2005年第一次修订版」。
        self.assertIn("第三次修正", ans.answer)
        self.assertIn("2019年第二次修订版", ans.answer)
        self.assertTrue(ans.verified)

    def test_sanction_answer(self) -> None:
        ans = self.agent.ask("正中珠江被罚了多少？")
        self.assertEqual(ans.intent, "sanction")
        self.assertIn("没收1425万元，罚款4275万元", ans.answer)
        self.assertTrue(ans.verified)

    def test_case_set_answer(self) -> None:
        ans = self.agent.ask("历史上收入造假有几个案例？")
        self.assertEqual(ans.intent, "case_set")
        self.assertIn("共检索到", ans.answer)
        self.assertIn("个相关案例", ans.answer)
        self.assertGreaterEqual(len(ans.evidence), 4)
        self.assertTrue(any("RCA01" in e.get("case_id", "") or "康美" in str(e)
                            for e in ans.evidence))

    def test_evidence_always_attached(self) -> None:
        for q in ("康美药业当时依据哪一版证券法？", "正中珠江被罚了多少？",
                  "历史上收入造假有几个案例？", "獐子岛被罚了多少钱？"):
            ans = self.agent.ask(q)
            self.assertTrue(ans.evidence, f"{q} 没有挂证据")
            self.assertTrue(ans.verified)

    def test_boundary_statement(self) -> None:
        ans = self.agent.ask("康美药业当时依据哪一版证券法？")
        d = ans.to_dict()
        self.assertIn("不构成审计定性", d["boundary"])
        self.assertIn("审计人员复核", d["boundary"])

    def test_router_priority(self) -> None:
        cases = [
            ("康美药业当时依据哪一版证券法？", "law_timeline"),
            ("正中珠江被罚了多少？", "sanction"),
            ("历史上收入造假有几个案例？", "case_set"),
            ("虚增货币资金用了什么手法？", "case_facts"),
        ]
        for question, expected in cases:
            self.assertEqual(self.ontology.resolve_mapping(question).intent, expected, question)

    def test_readonly_tools(self) -> None:
        names = self.agent.registry.names()
        self.assertIn("case_detail", names)
        self.assertNotIn("write", " ".join(names))
        self.assertNotIn("delete", " ".join(names))

    def test_tag_based_answer(self) -> None:
        ans = self.agent.ask("广东的案例有哪些")
        self.assertEqual(ans.intent, "case_attr")
        self.assertTrue(ans.verified)
        self.assertIn("康美药业", ans.answer)
        self.assertIn("正中珠江", ans.answer)
        self.assertTrue(any(s["tool"] == "case_tag_filter" for s in ans.plan))

    def test_multi_tag_answer_uses_intersection(self) -> None:
        ans = self.agent.ask("广东财务造假还有资金占用的案例有哪些")
        self.assertEqual(ans.intent, "case_attr")
        self.assertTrue(ans.verified)
        self.assertIn("康美药业", ans.answer)
        # 只命中部分属性的案例不应出现在交集答案里
        self.assertNotIn("中兴财光华", ans.answer)

    def test_unknown_question_is_handled(self) -> None:
        ans = self.agent.ask("今天天气怎么样")
        self.assertIn("intent", ans.to_dict())
        self.assertIsInstance(ans.answer, str)
        self.assertTrue(ans.answer)

    def test_budget_chain_end_to_end(self) -> None:
        """主链路：客户库检测 → 异常 → 往期案例 → 当年法条与处罚参考。"""
        from client.query import MartQuery

        ans = self.agent.ask("第一工程公司有没有超预算")
        self.assertEqual(ans.intent, "budget")
        tools = [c["tool"] for c in ans.tool_calls]
        self.assertIn("budget_detect", tools)
        self.assertIn("case_search", tools)
        # 主体识别：异常必须来自第一工程公司自己的数据
        det = next(c for c in ans.tool_calls if c["tool"] == "budget_detect")
        self.assertTrue(det["ok"], det.get("error"))
        # 金额必须来自本主体的库数据，不能是模型现编的数
        q = MartQuery()
        mine = {f"{h['actual']:,.2f}" for h in q.budget_detect(owner_entity="第一工程公司")
                if h["anomaly"] == "over_budget"}
        self.assertTrue(mine)
        self.assertTrue(any(a in ans.answer for a in mine), ans.answer)
        # 主体隔离：别家主体的异常金额不能出现在答案里
        other = {f"{h['actual']:,.2f}" for h in q.budget_detect(owner_entity="第二工程公司")
                 if h["anomaly"] == "over_budget"}
        self.assertFalse(other & mine)
        self.assertFalse(any(a in ans.answer for a in other - mine), ans.answer)
        # 答案里要有超预算结论、往期案例、当年法条
        self.assertIn("超预算", ans.answer)
        self.assertIn("往期案例", ans.answer)
        self.assertIn("当年适用", ans.answer)
        # 证据必须挂接
        self.assertTrue(ans.verified)
        self.assertTrue(any(e["kind"] == "dwd_transaction" for e in ans.evidence))

    def test_budget_question_without_data_is_handled(self) -> None:
        """客户库为空时也要正常回答，不报错。"""
        ans = self.agent.ask("有没有超预算")
        self.assertIn(ans.intent, ("budget", "general"))
        self.assertIsInstance(ans.answer, str)
        self.assertTrue(ans.answer)


if __name__ == "__main__":
    unittest.main(verbosity=2)
