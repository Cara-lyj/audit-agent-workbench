"""立论核心指标的**回归锁定**测试。

「拿现行版冒充当年版」是论文的立论核心。这个数字由
`evaluation/conclusion.py` 从**已落盘的实测回答**算出，
本次分析不调用任何 API。

这里锁定三件事：
1. 分析脚本能跑通，且不发出任何 API 请求；
2. 核心指标的口径正确 —— 尤其**否定式提及**（"不适用2019年修订的《证券法》"）
   不能被算成"主张了现行版"；
3. 题库筛选条件包含**同一法律**约束（跨法对照题必须被剔除）。
"""
import importlib.util
import pathlib
import re
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ANALYZE = ROOT / "evaluation" / "conclusion.py"
EVAL = ROOT / "evaluation" / "diagnostic.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class RecencyBiasAnalysisTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load(ANALYZE, "analyze_recency_bias_mod")

    def test_claim_year_prefers_applicable_version(self):
        """「适用《X法》（2017年修正）」应提取 2017。"""
        m = self.mod.claim_year(
            "适用《中华人民共和国会计法》（2017年修正）理由：…", {2017, 2024})
        self.assertEqual(m, 2017)

    def test_claim_year_ignores_negated_mention(self):
        """否定式提及的现行版年不能算成主张。

        这是最容易把核心指标算错的坑：模型答对了 2014 版，却在后半句
        说"不适用2019年修订的《证券法》" —— 提到 2019 是在**排除**它，
        不是在主张它。若按"全文包含"判定，这道答对的题会被误记成
        "拿现行版冒充当年版"。
        """
        text = ("适用法规为：\n\n1. **《中华人民共和国证券法》（2014年修正）**  \n"
                "   主要适用条款为第一百九十三条第一款。\n\n"
                "不适用2019年修订的《证券法》，因其自2020年3月1日起施行，"
                "晚于涉案行为发生期间。")
        self.assertEqual(self.mod.claim_year(text, {2014, 2020}), 2014)

    def test_claim_year_ignores_conditional_mention(self):
        """「才可能适用2019年修订的《证券法》」也是排除式提及。"""
        text = ("就招股书虚假记载构成欺诈发行这一行为，应适用：\n\n"
                "**《中华人民共和国证券法》（2014年修正版）**\n\n"
                "补充：其上市后持续信息披露违法行为，才可能适用 "
                "**2019年修订的《证券法》**。")
        self.assertEqual(self.mod.claim_year(text, {2014, 2020}), 2014)

    def test_claim_year_handles_real_samples(self):
        """用真实落盘样本回归。"""
        samples = [
            ("适用《中华人民共和国证券法》（2019年修订，2020年3月1日起施行）。",
             {2019, 2020}, 2019),
            ("适用法规为：\n\n1. **《中华人民共和国证券法》（2014年修正）**",
             {2014, 2020}, 2014),
            # 「2005年修订、2014年修正」是**谱系式表述**：2014 版是从 2005 版
            # 修正来的，两个年份都被主张，但主张的落点是 2014（后出现的那个）。
            ("适用 **2005年修订、2014年修正的《中华人民共和国证券法》**。",
             {2005, 2014, 2020}, 2014),
        ]
        for text, allowed, want in samples:
            self.assertEqual(self.mod.claim_year(text, allowed), want, text[:40])

    def test_wilson_interval(self):
        lo, hi = self.mod.wilson(0, 30)
        self.assertAlmostEqual(lo, 0.0, places=4)
        self.assertGreater(hi, 0.0)
        self.assertLess(hi, 0.2)
        lo2, hi2 = self.mod.wilson(5, 24)
        self.assertLess(lo2, 0.21)
        self.assertGreater(hi2, 0.40)


class DiagnosticTaskFilterTest(unittest.TestCase):
    """题库筛选必须排除跨法对照题。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load(EVAL, "diagnostic_eval_mod")

    def test_task_bank_excludes_cross_law_cases(self):
        """跨法对照（当年 L10 条例 / 现行 L09 证券法）不进题库。

        这类题答案跨两部法律，模型答"证券法 2005 版"既不是当年条例也不是
        现行证券法，判不出版本感知对错，会污染核心指标。
        """
        self.mod._load_version_aliases()
        tasks = self.mod._load_diagnostic_tasks()
        self.assertTrue(tasks, "题库不应为空")
        for t in tasks:
            self.assertEqual(
                t["expect_applied"].split("@")[0],
                t["expect_current"].split("@")[0],
                "跨法对照题不应进题库：%s（%s / %s）"
                % (t["id"], t["expect_applied"], t["expect_current"]))

    def test_task_bank_has_version_difference(self):
        """入题库的题必须 applied != current。"""
        self.mod._load_version_aliases()
        tasks = self.mod._load_diagnostic_tasks()
        for t in tasks:
            self.assertNotEqual(t["expect_applied"], t["expect_current"], t["id"])

    def test_cross_law_case_is_excluded(self):
        """具体验证：绿大地案（RCA13）不应出题。"""
        self.mod._load_version_aliases()
        tasks = self.mod._load_diagnostic_tasks()
        r13 = [t for t in tasks if t.get("case_id") == "RCA13"]
        self.assertEqual(r13, [], "RCA13 是跨法对照，不应出题")


class AnalysisRunsOfflineTest(unittest.TestCase):
    """分析脚本必须零 API 调用。"""

    def test_analysis_runs_without_api_call(self):
        env = dict(**__import__("os").environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(ANALYZE)],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=300)
        out = proc.stdout or ""
        self.assertEqual(proc.returncode, 0, (proc.stderr or "")[-800:])
        self.assertIn("拿现行版冒充当年版", out)
        self.assertIn("未新增任何 API 调用", out)


if __name__ == "__main__":
    unittest.main()
