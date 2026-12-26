"""Web 工作台 LLM 注入点与 .env 配置测试（无需真实 API key）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import llm as _llm  # noqa: E402
import web.app as _app  # noqa: E402


class DotenvTest(unittest.TestCase):
    def test_loads_only_audit_llm_keys_without_overriding(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text(
                "# 注释\nAUDIT_LLM_PROVIDER=deepseek\nAUDIT_LLM_API_KEY=abc123\n"
                "OTHER_SECRET=should_not_load\n", encoding="utf-8")
            clean = {k: v for k, v in os.environ.items() if not k.startswith("AUDIT_LLM_")}
            with mock.patch.dict(os.environ, clean, clear=True):
                _llm.load_dotenv(env)
                self.assertEqual(os.environ.get("AUDIT_LLM_PROVIDER"), "deepseek")
                self.assertEqual(os.environ.get("AUDIT_LLM_API_KEY"), "abc123")
                self.assertNotIn("OTHER_SECRET", os.environ)
                # 已有非空环境变量优先；空值视为未设置，允许 .env 生效
                os.environ["AUDIT_LLM_API_KEY"] = "real-key"
                _llm.load_dotenv(env)
                self.assertEqual(os.environ["AUDIT_LLM_API_KEY"], "real-key")
                os.environ["AUDIT_LLM_API_KEY"] = ""
                _llm.load_dotenv(env)
                self.assertEqual(os.environ["AUDIT_LLM_API_KEY"], "abc123")

    def test_from_env_without_key_returns_none(self) -> None:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AUDIT_LLM_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            # 确保项目根 .env 不影响本用例
            with mock.patch.object(_llm, "ROOT", Path(tempfile.gettempdir())):
                self.assertIsNone(_llm.from_env())


class MakeLlmSqlTest(unittest.TestCase):
    def test_strips_fences_and_passes_system_prompt(self) -> None:
        seen: dict = {}

        class FakeClient:
            def complete(self, prompt: str, system: str = "",
                         max_tokens: int = 0,
                         thinking: str | None = None) -> str:
                seen["prompt"], seen["system"] = prompt, system
                seen["max_tokens"] = max_tokens
                seen["thinking"] = thinking
                return "```sql\nSELECT id FROM issue_log LIMIT 20\n```"

        fn = _llm.make_llm_sql(FakeClient())
        self.assertEqual(fn("复盘口径", "issue_log: id, applied_rule"),
                         "SELECT id FROM issue_log LIMIT 20")
        self.assertIn("复盘口径", seen["prompt"])
        self.assertIn("issue_log", seen["system"])

    def test_passes_max_tokens_and_thinking(self) -> None:
        """token 上限与关思考必须透传到 complete —— 思考链按输出计费。"""
        seen: dict = {}

        class FakeClient:
            def complete(self, prompt: str, system: str = "",
                         max_tokens: int = 0,
                         thinking: str | None = None) -> str:
                seen["max_tokens"] = max_tokens
                seen["thinking"] = thinking
                return "SELECT 1"

        _llm.make_llm_sql(FakeClient(), max_tokens=600,
                           thinking="disabled")("q", "hint")
        self.assertEqual(seen["max_tokens"], 600)
        self.assertEqual(seen["thinking"], "disabled")

    def test_client_without_complete_or_error_falls_back(self) -> None:
        self.assertEqual(_llm.make_llm_sql(object())("q", ""), "")

        class BrokenClient:
            def complete(self, prompt: str, system: str = "") -> str:
                raise RuntimeError("model down")

        self.assertEqual(_llm.make_llm_sql(BrokenClient())("q", ""), "")


class WebInjectionTest(unittest.TestCase):
    def test_flow_llm_sql_respects_key(self) -> None:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AUDIT_LLM_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            with mock.patch.object(_llm, "ROOT", Path(tempfile.gettempdir())):
                self.assertIsNone(_app._flow_llm_sql())
                os.environ["AUDIT_LLM_API_KEY"] = "dummy"
                fn = _app._flow_llm_sql()
                self.assertTrue(callable(fn))


if __name__ == "__main__":
    unittest.main()
