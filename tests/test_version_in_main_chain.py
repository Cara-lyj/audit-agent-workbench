"""法规版本感知下沉主链路：命中案例的问答要给出当年适用/现行对照。

不依赖特定数据内容，只检查结构与可追溯性：版本段存在、字段来自工具结果、
数字有算子出处。这样后期换数据也不会因内容变化而误报。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import AuditAgent  # noqa: E402
from agent.agent import AuditAgent as AgentCls  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402


class VersionInMainChainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.agent = AuditAgent()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.agent.close()

    def test_case_attr_answer_has_version_section(self) -> None:
        ans = self.agent.ask("虚增收入的手法")
        self.assertEqual(ans.intent, "case_attr")
        self.assertIn("法规版本对照", ans.answer)
        self.assertIn("当年适用", ans.answer)
        self.assertIn("现行版本", ans.answer)

    def test_sanction_answer_has_version_section(self) -> None:
        ans = self.agent.ask("康美药业当时的处罚依据")
        self.assertEqual(ans.intent, "sanction")
        self.assertIn("法规版本对照", ans.answer)
        self.assertIn("版本演变", ans.answer)
        self.assertTrue(ans.grounding["ok"], ans.grounding["ungrounded"])

    def test_version_section_numbers_are_grounded(self) -> None:
        """版本段里的数字必须来自工具结果，不能是 compose 层凭空生成。"""
        for q in ("虚增收入的手法", "康美药业当时的处罚依据"):
            ans = self.agent.ask(q)
            self.assertTrue(ans.grounding["ok"],
                            f"{q}: {ans.grounding['ungrounded']}")

    def test_tag_filter_can_attach_versions(self) -> None:
        reg = ToolRegistry()
        try:
            plain = reg.case_tag_filter(value_id="NAT_FRAUD")
            with_v = reg.case_tag_filter(value_id="NAT_FRAUD", with_versions=True)
            self.assertNotIn("version_details", plain.data)
            self.assertIn("version_details", with_v.data)
            details = with_v.data["version_details"]
            self.assertLessEqual(len(details), 2)
            for d in details:
                self.assertIn("violations", d)
                self.assertIn("title", d)
        finally:
            reg.close()

    def test_version_lines_skip_amounts_when_strict(self) -> None:
        """strict_numbers 过滤裸金额，避免绕过 grounding。"""
        detail = {"violations": [{
            "law_name": "测试法", "article_no": "第一条",
            "applied_version": "A", "current_version": "B",
            "evolution_note": "罚款上限由60万元提高到1000万元",
            "current_note": "正常说明",
        }]}
        lines = AgentCls._version_aware_lines(detail, strict_numbers=True)
        text = "\n".join(lines)
        self.assertIn("当年适用", text)
        self.assertIn("正常说明", text)
        self.assertNotIn("1000万元", text)
        full = "\n".join(AgentCls._version_aware_lines(detail, strict_numbers=False))
        self.assertIn("1000万元", full)

    def test_empty_violations_produce_no_section(self) -> None:
        self.assertEqual(AgentCls._version_aware_lines({}), [])
        self.assertEqual(AgentCls._version_aware_lines({"violations": []}), [])


if __name__ == "__main__":
    unittest.main()
