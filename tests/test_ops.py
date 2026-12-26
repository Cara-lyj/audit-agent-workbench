"""算子树测试：依赖排序、失败传播、数字溯源校验。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.ops import (  # noqa: E402
    Op,
    OpTree,
    check_grounding,
    collect_numbers,
    extract_numbers,
    render_tree,
)


class ExtractNumberTest(unittest.TestCase):
    def test_plain_and_grouped(self) -> None:
        self.assertEqual(extract_numbers("罚款 60万元"), ["60"])
        self.assertEqual(extract_numbers("金额 1,500,000.50 元"), ["1500000.50"])
        self.assertEqual(extract_numbers("第193条"), ["193"])

    def test_ignores_non_numeric_tokens(self) -> None:
        self.assertEqual(extract_numbers("没有任何数字"), [])
        # 标识符里的数字片段不是业务数值，应排除
        self.assertEqual(extract_numbers("RCA01 与 L09"), [])
        # 但独立出现的条号要抽出来
        self.assertEqual(extract_numbers("第193条"), ["193"])

    def test_collect_numbers_walks_structures(self) -> None:
        data = {"hits": [{"budget": 100000, "actual": 150000.0, "note": "超支 2,000"}]}
        found = collect_numbers(data)
        self.assertIn("100000", found)
        self.assertIn("150000", found)
        self.assertIn("2000", found)


class OpTreeTest(unittest.TestCase):
    def _tree(self) -> OpTree:
        tree = OpTree()
        tree.add(Op(op_id="op1", tool="case_search", args={"q": "康美"}))
        tree.add(Op(op_id="op2", tool="case_detail",
                   args={"case_id": "RCA01"}, depends_on=["op1"]))
        tree.add(Op(op_id="op3", tool="law_timeline",
                   args={"law_id": "L09"}, depends_on=["op2"]))
        tree.add(Op(op_id="op4", tool="sql_schema", args={"table": "case_record"}))
        return tree

    def test_topological_order_respects_dependencies(self) -> None:
        order = [op.op_id for op in self._tree().order()]
        self.assertLess(order.index("op1"), order.index("op2"))
        self.assertLess(order.index("op2"), order.index("op3"))
        self.assertIn("op4", order)

    def test_dependents_lookup(self) -> None:
        tree = self._tree()
        self.assertEqual(tree.dependents_of("op1"), ["op2"])
        self.assertEqual(tree.dependents_of("op3"), [])

    def test_cycle_does_not_hang(self) -> None:
        tree = OpTree()
        tree.add(Op(op_id="a", tool="x", depends_on=["b"]))
        tree.add(Op(op_id="b", tool="y", depends_on=["a"]))
        order = [op.op_id for op in tree.order()]
        self.assertEqual(len(order), 2)

    def test_render_tree_shows_dependency(self) -> None:
        lines = render_tree(self._tree().order())
        self.assertTrue(any("op2" in line and "← op1" in line for line in lines))


class GroundingTest(unittest.TestCase):
    def _op(self, numbers, status="ok") -> Op:
        return Op(op_id="op1", tool="budget_detect", status=status,
                  numbers=set(numbers))

    def test_numbers_with_provenance_pass(self) -> None:
        op = self._op(["100000", "150000"])
        result = check_grounding("预算 100,000.00，实际 150,000", [op])
        self.assertTrue(result["ok"])
        self.assertEqual(result["ungrounded"], [])

    def test_number_without_provenance_fails(self) -> None:
        op = self._op(["100000"])
        result = check_grounding("预算 100,000.00，实际 999,999", [op])
        self.assertFalse(result["ok"])
        self.assertIn("999999", result["ungrounded"])

    def test_failed_op_contributes_no_numbers(self) -> None:
        op = self._op(["100000"], status="failed")
        result = check_grounding("预算 100,000", [op])
        self.assertFalse(result["ok"])

    def test_business_amount_requires_provenance(self) -> None:
        """金额类数值必须有算子出处；年份与条号属标识符，不参与算术。"""
        op = self._op(["150000"])
        # 年份与条号放行
        self.assertTrue(check_grounding("2005年版第193条", [op])["ok"])
        # 无出处的金额不通过
        result = check_grounding("虚增利润 88,888 万元", [op])
        self.assertFalse(result["ok"])
        self.assertIn("88888", result["ungrounded"])

    def test_empty_answer_is_grounded(self) -> None:
        result = check_grounding("未检索到相关记录", [])
        self.assertTrue(result["ok"])


class AgentOpTreeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from agent.agent import AuditAgent
        cls.agent = AuditAgent()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.agent.close()

    def test_answer_exposes_op_tree(self) -> None:
        ans = self.agent.ask("康美药业虚增货币资金用了什么手法？")
        self.assertTrue(ans.op_tree)
        self.assertTrue(all("op_id" in op and "tool" in op for op in ans.op_tree))

    def test_grounding_ok_for_normal_questions(self) -> None:
        for question in ("康美药业虚增货币资金用了什么手法？",
                         "审计机构未勤勉尽责会被怎么处罚？",
                         "某科技公司的办公费有问题吗？"):
            with self.subTest(question=question):
                ans = self.agent.ask(question)
                self.assertTrue(ans.grounding["ok"],
                                f"数字无出处：{ans.grounding['ungrounded']}")

    def test_dependencies_are_recorded(self) -> None:
        ans = self.agent.ask("银广夏案触犯了哪一年的会计法？")
        tools = {op["tool"] for op in ans.op_tree}
        self.assertIn("case_detail", tools)
        # 有依赖关系的算子应记录 depends_on
        dependent = [op for op in ans.op_tree if op["depends_on"]]
        self.assertTrue(dependent, "应存在带依赖的算子")


if __name__ == "__main__":
    unittest.main(verbosity=2)
