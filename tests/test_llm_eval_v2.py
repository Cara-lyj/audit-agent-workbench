"""真模型接入 + 人编辑模拟 + 统计口径的单测。"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.llm import (  # noqa: E402
    OpenAICompatibleRouterLLM, from_env, provider_config,
)
from agent.sql_edit import edit_sql, strip_fences  # noqa: E402
from experiments.archive.hypothesis_eval import (  # noqa: E402
    mcnemar_test, significance, wilson_interval,
)


class ProviderConfigTest(unittest.TestCase):
    def test_presets(self):
        with patch.dict(os.environ, {}, clear=True):
            base, model = provider_config("dashscope")
            self.assertIn("dashscope.aliyuncs.com", base)
            self.assertEqual(model, "qwen-plus")
            base2, model2 = provider_config("deepseek")
            self.assertIn("deepseek.com", base2)
            self.assertEqual(model2, "deepseek-flash")

    def test_env_override(self):
        env = {"AUDIT_LLM_BASE_URL": "http://local/v1", "AUDIT_LLM_MODEL": "my-model"}
        with patch.dict(os.environ, env, clear=True):
            base, model = provider_config("openai")
            self.assertEqual(base, "http://local/v1")
            self.assertEqual(model, "my-model")

    def test_from_env_no_key(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(from_env())

    def test_from_env_with_key(self):
        env = {"AUDIT_LLM_API_KEY": "test", "AUDIT_LLM_PROVIDER": "qianwen"}
        with patch.dict(os.environ, env, clear=True):
            client = from_env()
            self.assertIsInstance(client, OpenAICompatibleRouterLLM)
            self.assertIn("dashscope", client.base_url)
            self.assertEqual(client.model, "qwen-plus")


class CompleteTest(unittest.TestCase):
    def test_complete_parses_content(self):
        body = {"choices": [{"message": {"content": "SELECT 1"}}]}
        with patch("urllib.request.urlopen") as mocked:
            mocked.return_value.__enter__.return_value.read.return_value = (
                json.dumps(body).encode("utf-8"))
            client = OpenAICompatibleRouterLLM(
                api_key="test", base_url="http://local/v1")
            out = client.complete("问题")
        self.assertEqual(out, "SELECT 1")


class SqlEditTest(unittest.TestCase):
    def test_strip_fences(self):
        self.assertEqual(strip_fences("```sql\nSELECT 1\n```"), "SELECT 1")
        self.assertEqual(strip_fences("  SELECT 1  "), "SELECT 1")

    def test_exactify_like_uses_visible_question(self):
        class FakeRouter:
            def match_cases(self, question):
                return ["RCA01"] if "康美" in question else []

        sql = ("SELECT c.id AS case_id FROM case_record c "
               "WHERE c.title LIKE '%康美%' LIMIT 20")
        out, edits = edit_sql(sql, "康美药业", FakeRouter())
        self.assertIn("c.id IN ('RCA01')", out)
        self.assertTrue(any("id IN" in e for e in edits))
        # 问题里没点名案例时不做精确化，避免误改
        out2, edits2 = edit_sql(sql, "随便问问", FakeRouter())
        self.assertIn("LIKE", out2)
        self.assertFalse(any("id IN" in e for e in edits2))

    def test_add_limit(self):
        out, edits = edit_sql("SELECT 1", "问题", None)
        self.assertIn("LIMIT 20", out)
        self.assertTrue(any("LIMIT" in e for e in edits))

    def test_no_edit_when_already_limited(self):
        out, edits = edit_sql("SELECT 1 LIMIT 20", "问题", None)
        self.assertEqual(edits, [])
        self.assertEqual(out, "SELECT 1 LIMIT 20")


class StatisticsTest(unittest.TestCase):
    def test_wilson_interval(self):
        ci = wilson_interval(44, 50)
        self.assertEqual(ci["point"], 0.88)
        self.assertLess(ci["low"], 0.88)
        self.assertGreater(ci["high"], 0.88)
        self.assertGreater(ci["high"], ci["low"])

    def test_mcnemar_balanced(self):
        a = [{"passed": True}, {"passed": False}]
        b = [{"passed": False}, {"passed": True}]
        r = mcnemar_test(a, b)
        self.assertEqual(r["b_right_a_wrong"], 1)
        self.assertEqual(r["a_right_b_wrong"], 1)
        self.assertEqual(r["p_value"], 1.0)
        self.assertFalse(r["significant_at_0_05"])

    def test_mcnemar_one_sided_shift(self):
        a = [{"passed": False}] * 10
        b = [{"passed": True}] * 10
        r = mcnemar_test(a, b)
        self.assertEqual(r["b_right_a_wrong"], 10)
        self.assertTrue(r["significant_at_0_05"])

    def test_significance_shape(self):
        report = {
            "arms": {"autonomous": {"passed": 44, "total": 50},
                     "hitl": {"passed": 34, "total": 50}},
            "results": {"autonomous": [{"passed": True}] * 44 + [{"passed": False}] * 6,
                        "hitl": [{"passed": True}] * 34 + [{"passed": False}] * 16},
        }
        s = significance(report)
        self.assertIn("autonomous_pass_rate_ci", s)
        self.assertIn("paired_test", s)


if __name__ == "__main__":
    unittest.main()
