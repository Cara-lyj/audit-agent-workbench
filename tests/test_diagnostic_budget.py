"""诊断评测脚本的**成本护栏**测试。

背景：诊断评测会对每个模型发起上百次 API 调用。若脚本缺少硬上限，
一次失败的重跑就可能把用户的 API 额度烧穿（实际发生过一次 402 欠费）。
这组测试锁定三道闸：

1. `--max-calls` 预算闸：调用次数到上限后立刻拒发，不再打 API；
2. `--max-tokens` 输出上限：单次回复长度有界；
3. `--dry-run`：零 API 调用的预演模式。

这些测试**不发起任何真实网络请求**，全部用替身对象。
"""

import importlib.util
import os
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation" / "diagnostic.py"


def _load_eval_module():
    spec = importlib.util.spec_from_file_location("diagnostic_eval_mod", EVAL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["diagnostic_eval_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


class BudgetGuardTest(unittest.TestCase):
    """预算闸：调用次数超限后不再打 API。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_eval_module()

    def test_budget_blocks_calls_after_limit(self):
        """预算用尽后 answer() 直接拒答，不再发出请求。"""
        calls = {"n": 0}

        class _FakeClient:
            def complete(self, prompt, system="", max_tokens=0):
                calls["n"] += 1
                self.last_usage = {"total_tokens": 10}
                return "2014年第三次修正"

        subject = self.mod._LLMSubject.__new__(self.mod._LLMSubject)
        subject.name = "fake"
        subject.calls = {"ok": 0, "failed": 0}
        subject.budget = 3
        subject.max_tokens = 600
        subject.spent = 0
        subject.blocked = 0
        subject.tokens = 0
        subject._client = _FakeClient()

        for _ in range(3):
            ans = subject.answer("问题？")
            self.assertNotIn("__CALL_FAILED__", ans)
        # 预算已用尽
        ans = subject.answer("问题？")
        self.assertIn("__CALL_FAILED__", ans)
        self.assertIn("budget", ans)
        # 关键：第 4 次**没有**真的打出去
        self.assertEqual(calls["n"], 3)
        self.assertEqual(subject.blocked, 1)
        self.assertEqual(subject.spent, 3)

    def test_budget_exhausted_reflects_state(self):
        subject = self.mod._LLMSubject.__new__(self.mod._LLMSubject)
        subject.budget = 2
        subject.spent = 1
        self.assertFalse(subject.budget_exhausted())
        subject.spent = 2
        self.assertTrue(subject.budget_exhausted())
        # budget=0 表示不限
        subject.budget = 0
        subject.spent = 999
        self.assertFalse(subject.budget_exhausted())

    def test_max_tokens_is_passed_to_client(self):
        """输出长度上限必须真的传到底层客户端，否则等于没设。"""
        seen = {}

        class _FakeClient:
            def complete(self, prompt, system="", max_tokens=0):
                seen["max_tokens"] = max_tokens
                return "答"

        subject = self.mod._LLMSubject.__new__(self.mod._LLMSubject)
        subject.name = "fake"
        subject.calls = {"ok": 0, "failed": 0}
        subject.budget = 0
        subject.max_tokens = 123
        subject.spent = 0
        subject.blocked = 0
        subject.tokens = 0
        subject._client = _FakeClient()
        subject.answer("问题？")
        self.assertEqual(seen["max_tokens"], 123)

    def test_budget_fail_is_not_retried(self):
        """预算耗尽属于"重试也没用"，不该触发第二次调用。"""
        calls = {"n": 0}

        class _FakeClient:
            def complete(self, prompt, system="", max_tokens=0):
                calls["n"] += 1
                raise RuntimeError("预算已用尽")

        subject = self.mod._LLMSubject.__new__(self.mod._LLMSubject)
        subject.name = "fake"
        subject.calls = {"ok": 0, "failed": 0}
        subject.budget = 1
        subject.max_tokens = 600
        subject.spent = 0
        subject.blocked = 0
        subject.tokens = 0
        subject._client = _FakeClient()

        def one(t):
            ans = subject.answer(t["question"])
            if ans.startswith("__CALL_FAILED__"):
                kind, detail = self.mod._split_fail(ans)
                if kind in ("ratelimit", "transient", "other") and not getattr(
                        subject, "budget_exhausted", lambda: False)():
                    ans = subject.answer(t["question"])
            return ans

        one({"question": "q"})
        # 第二次调用被预算拦下（不再打 API），总请求数仍为 1
        one({"question": "q"})
        self.assertEqual(calls["n"], 1)


class DryRunTest(unittest.TestCase):
    """dry-run：零 API 调用的预演。"""

    def test_dry_run_makes_no_api_call(self):
        """跑 --dry-run 不应发出任何 API 请求，且输出里说明这一点。"""
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(EVAL), "--subject", "deepseek:some-model",
             "--dry-run"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=180,
        )
        out = proc.stdout or ""
        self.assertIn("不会发出任何 API 调用", out)
        self.assertIn("dry-run", out)
        # 确认没有真正发起请求（没有出现模型输出）
        self.assertNotIn("现行版冒充当年版", out)

    def test_cli_exposes_budget_flags(self):
        """命令行必须暴露预算参数，否则用户没法自己设上限。"""
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(EVAL), "--help"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=180,
        )
        out = proc.stdout or ""
        self.assertIn("--max-calls", out)
        self.assertIn("--max-tokens", out)
        self.assertIn("--dry-run", out)


if __name__ == "__main__":
    unittest.main()
