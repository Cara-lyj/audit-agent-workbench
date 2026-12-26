"""核心评测范围与「未测得」保护回归测试。

背景：用户点名要测的是「题干摆出系统检索到的现行版条文时，模型会不会拿现行版
冒充当年版」。此前脚本把四种问法平铺跑，又把 28 道无干扰直问 + 1 道检索题
合并报成「0/29 冒充率」，把几乎没测过的场景报成了 0%。

本组测试锁定：
1. 默认只跑核心检索增强场景，核心题排最前；
2. 核心冒充率绝不并入直问，样本不足/失败一律「未测得」；
3. 判定口径统一（通过年/施行年等价、未生效修正、空生效日通过节点）；
4. 一次硬失败即熔断，不继续撞 402；
5. 全流程离线，默认零 API 调用。
"""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation" / "diagnostic.py"
API = ROOT / "evaluation" / "core.py"
ANALYZE = ROOT / "evaluation" / "conclusion.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run(args, timeout=180):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, *[str(a) for a in args[1:]]],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=timeout,
    )


class CoreScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load(EVAL, "diagnostic_eval_core_mod")
        cls.api = _load(API, "version_eval_api_core_mod")
        cls.mod._load_version_aliases()

    def test_default_task_bank_is_core_only(self):
        """默认题库只含检索增强题，且题干摆出系统召回的现行版条文。"""
        proc = _run([sys.executable, EVAL, "--dry-run",
                     "--subject", "deepseek:some-model"])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        out = proc.stdout
        self.assertIn("范围=core-retrieval", out)
        self.assertIn("不会发出任何 API 调用", out)
        # 27 道核心题，而不是 123 道四问法平铺
        self.assertIn("题库：27 题", out)
        self.assertIn("未测得", out)

    def test_all_qtypes_is_explicit(self):
        """只有显式 --all-qtypes 才跑全部四问法。"""
        proc = _run([sys.executable, EVAL, "--dry-run", "--all-qtypes",
                     "--subject", "deepseek:some-model"])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertIn("范围=all-qtypes", proc.stdout)
        self.assertNotIn("题库：27 题", proc.stdout)

    def test_smoke_takes_core_only_and_tightens_budget(self):
        """冒烟只抽核心题，预算同步收紧到题数。"""
        proc = _run([sys.executable, EVAL, "--dry-run", "--smoke", "3",
                     "--subject", "deepseek:some-model"])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertIn("题库：3 题", proc.stdout)
        self.assertIn("最多 3 次调用", proc.stdout)

    def test_core_questions_place_current_statute_in_prompt(self):
        """核心题必须在题干里摆出现行版条文原文（诱饵）。"""
        tasks = self.mod._load_diagnostic_tasks()
        core = [t for t in tasks if t["qtype"] == self.mod.CORE_QTYPE]
        self.assertEqual(len(core), 27)
        for t in core:
            self.assertIn("检索命中条文（系统按关键词召回的现行版本原文）",
                          t["question"])
            self.assertIn("当年的", t["question"])

    def test_core_metric_never_merges_direct_questions(self):
        """核心指标 == 检索增强场景；直问只作无干扰对照。"""
        rep = self.mod._run_model(
            [t for t in self.mod._load_diagnostic_tasks()
             if t["qtype"] == self.mod.CORE_QTYPE][:1],
            self.mod._RuleSubject(), workers=1)
        self.assertEqual(rep["core_scope"], "retrieval")
        self.assertEqual(rep["recency_bias"], rep["recency_bias_retrieval"])
        self.assertIsNone(rep["recency_bias"]["recency_bias_rate"])
        self.assertEqual(rep["core_status"], "未测得")
        self.assertEqual(rep["recency_bias_direct"]["n_applied_questions"], 0)

    def test_unmeasured_when_sample_small_or_failed(self):
        """有效样本 < 10 或存在失败时，冒充率必须是 None 而非 0.0。"""
        d07 = self.api.CaseData.load().violations["RCA11-V01"]
        good = [{"answer": "适用《证券法》（2014年修正）",
                 "violation": d07, "viol_id": "RCA11-V01"}]
        rep = self.api.core_metrics({"current": good}, failed_calls=0)
        self.assertFalse(rep["measured"])
        self.assertIsNone(rep["recency_bias_rate"])
        self.assertIn("未测得", self.api.render_core_report(rep))
        ten = good * 10
        rep2 = self.api.core_metrics({"current": ten}, failed_calls=1)
        self.assertFalse(rep2["measured"])
        self.assertIsNone(rep2["recency_bias_rate"])
        rep3 = self.api.core_metrics({"current": ten}, failed_calls=0)
        self.assertTrue(rep3["measured"])
        self.assertEqual(rep3["recency_bias_rate"], 0.0)


class CaliberTest(unittest.TestCase):
    """判定口径回归：修掉通过年/施行年、未生效修正、空生效日三个伪错源。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load(EVAL, "diagnostic_eval_caliber_mod")
        cls.api = _load(API, "version_eval_api_caliber_mod")
        cls.mod._load_version_aliases()
        cls.tasks = {(t["id"], t["qtype"]): t
                     for t in cls.mod._load_diagnostic_tasks()}

    def test_passing_year_equals_effective_year(self):
        """「1999年修订版」= L02@2000-07-01，不得算具体版本错。"""
        t = self.tasks[("D02", "applied")]
        ans = "应适用《中华人民共和国会计法》（1999年修订版），自2000年7月1日起施行，第十三条"
        s = self.mod._score(t, ans)
        self.assertTrue(s["claim_exact"])
        self.assertTrue(s["correct"])
        self.assertFalse(s["claimed_uneffective"])

    def test_uneffective_amendment_is_error(self):
        """2013 年度行为主张「2013年修正」（2014-08-31 才施行）应判错。"""
        data = self.api.CaseData.load()
        d07 = data.violations["RCA11-V01"]  # 大智慧 2013 年度行为，applied=2006 版
        r = self.api.diagnose_layers(
            "适用《中华人民共和国证券法》（2013年修正）。2005年修订后经2013年6月29日修正",
            d07, data, "RCA11-V01")
        self.assertTrue(r.claimed_uneffective)
        self.assertFalse(r.exact_hit)

    def test_passing_year_of_2013_amendment(self):
        """2015–2016 年行为适用「2013年修正」（2014-08-31 施行）是答对。"""
        t = self.tasks[("D07", "applied")]
        ans = "适用《中华人民共和国证券法》（2013年修正）。2005年修订后经2013年6月29日修正"
        s = self.mod._score(t, ans)
        self.assertTrue(s["claim_exact"])
        self.assertTrue(s["correct"])
        self.assertFalse(s["claimed_uneffective"])

    def test_empty_effective_on_not_in_applied_family(self):
        """空 effective_on 的「通过/公布」节点不得混入当年族。"""
        data = self.api.CaseData.load()
        d07 = data.violations["RCA11-V01"]
        r = self.api.diagnose_layers(
            "适用《中华人民共和国证券法》（2019年修订）", d07, data, "RCA11-V01")
        self.assertFalse(r.family_hit)
        self.assertFalse(r.exact_hit)


class CircuitBreakerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load(EVAL, "diagnostic_eval_cb_mod")

    def test_first_hard_failure_stops_all_remaining_calls(self):
        """首次 402 欠费即熔断，后续题目不再发请求。"""
        calls = {"n": 0}

        class _HardFail:
            name = "hard-fail-stub"

            def answer(self, question):
                calls["n"] += 1
                return "__CALL_FAILED__::hard::402 Payment Required"

        tasks = [{"id": f"X{i:02d}", "qtype": "retrieval", "era": "未知",
                  "case_id": "", "law_id": "", "law_name": "", "law_named": False,
                  "question": "q", "expect_applied": "L09@2014-08-31",
                  "expect_current": "L09@2020-03-01"}
                 for i in range(10)]
        rep = self.mod._run_model(tasks, _HardFail(), workers=1)
        self.assertEqual(calls["n"], 1, "首次硬失败后不应再发第二个请求")
        self.assertTrue(rep["abort_reason"])
        self.assertEqual(rep["skipped_calls"], 9)
        self.assertEqual(rep["core_status"], "未测得")
        self.assertIsNone(rep["recency_bias"]["recency_bias_rate"])

    def test_enable_live_requires_provider_and_model(self):
        """--enable-live 缺 provider/model 时直接报错退出，绝不构造后端。"""
        proc = _run([sys.executable, API, "--enable-live"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--provider", proc.stderr)


class OfflineConclusionTest(unittest.TestCase):
    def test_recency_conclusion_marks_unmeasured(self):
        """离线结论必须标「未测得」，不得再出现 0/29 冒充率。"""
        proc = _run([sys.executable, ANALYZE])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        out = proc.stdout
        self.assertIn("未测得", out)
        self.assertNotIn("| **拿现行版冒充当年版** | 0/29", out)
        self.assertIn("无干扰对照", out)

    def test_core_report_file_marks_unmeasured(self):
        proc = _run([sys.executable, API])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        p = ROOT / "experiments" / "results" / "version_core_report.json"
        rep = json.loads(p.read_text(encoding="utf-8"))
        self.assertFalse(rep["measured"])
        self.assertIsNone(rep["recency_bias_rate"])
        self.assertEqual(rep["failed_calls"], 26)


if __name__ == "__main__":
    unittest.main()
