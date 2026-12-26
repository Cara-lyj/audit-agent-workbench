"""LLM 路由接口测试：解析、白名单、注入、回退。

全部用 mock，不发起任何网络请求。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.llm import (LLMClient, OpenAICompatibleRouterLLM, PlaceholderLLM,  # noqa: E402
                       function_schema, from_env)
from agent.router import LLMRouter  # noqa: E402
from agent.tools import ToolRegistry  # noqa: E402


def _body(tool_calls, content=""):
    return {"choices": [{"message": {"content": content, "tool_calls": tool_calls}}]}


class LLMRouterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = ToolRegistry()

    def tearDown(self) -> None:
        self.registry.close()

    def test_parse_tool_calls(self) -> None:
        body = _body([
            {"function": {"name": "case_search", "arguments": '{"q":"康美"}'}},
            {"function": {"name": "case_detail", "arguments": '{"case_id":"RCA01"}'}},
        ], content="intent=case_facts")
        plan = OpenAICompatibleRouterLLM._parse(body)
        self.assertEqual(plan["intent"], "case_facts")
        self.assertEqual([s["tool"] for s in plan["steps"]],
                         ["case_search", "case_detail"])
        self.assertEqual(plan["steps"][0]["args"]["q"], "康美")

    def test_parse_tolerates_bad_arguments(self) -> None:
        body = _body([{"function": {"name": "case_search", "arguments": "not-json"}}])
        plan = OpenAICompatibleRouterLLM._parse(body)
        self.assertEqual(plan["steps"][0]["args"], {})

    def test_whitelist_blocks_unknown_tool(self) -> None:
        class Fake:
            name = "fake"

            def plan(self, q, schemas):
                return {"intent": "general", "steps": [
                    {"tool": "case_search", "args": {"q": q}},
                    {"tool": "DROP TABLE case_record", "args": {}},
                ]}

        router = LLMRouter(Fake(), registry=self.registry)
        plan = router.route("随便问问")
        self.assertEqual([s.tool for s in plan.steps], ["case_search"])

    def test_schemas_are_passed_to_model(self) -> None:
        seen = {}

        class Fake:
            name = "fake"

            def plan(self, q, schemas):
                seen["schemas"] = schemas
                return {"intent": "general", "steps": []}

        router = LLMRouter(Fake(), registry=self.registry)
        router.route("康美")
        self.assertEqual(len(seen["schemas"]), len(self.registry.names()))
        first = seen["schemas"][0]
        self.assertIn("function", first)
        self.assertIn("parameters", first["function"])

    def test_fallback_to_rule_router_when_model_returns_nothing(self) -> None:
        class Empty:
            name = "empty"

            def plan(self, q, schemas):
                return {"intent": "general", "steps": []}

        router = LLMRouter(Empty(), registry=self.registry)
        plan = router.route("康美药业虚增货币资金")
        self.assertTrue(plan.steps, "模型无输出时应回退规则路由")
        # 规则路由：点名了案例 → 直接取详情
        self.assertIn("case_detail", [s.tool for s in plan.steps])

    def test_placeholder_raises_not_implemented(self) -> None:
        with self.assertRaises(NotImplementedError):
            PlaceholderLLM().plan("问题", [])

    def test_from_env_returns_none_without_credentials(self) -> None:
        import os
        old = os.environ.pop("AUDIT_LLM_API_KEY", None)
        try:
            self.assertIsNone(from_env())
        finally:
            if old is not None:
                os.environ["AUDIT_LLM_API_KEY"] = old

    def test_llm_client_protocol(self) -> None:
        self.assertIsInstance(PlaceholderLLM(), LLMClient)

    def test_function_schema_shape(self) -> None:
        s = function_schema("t", "desc", {"q": {"type": "string"}}, ["q"])
        self.assertEqual(s["type"], "function")
        self.assertEqual(s["function"]["name"], "t")
        self.assertEqual(s["function"]["parameters"]["required"], ["q"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
