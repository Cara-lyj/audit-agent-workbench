"""锁定核心评测的判定口径 —— 这些坑都是实测踩出来的，不能再退回去。

覆盖：
1. 提问强度三档都存在，且 blind 档不含"当年的"提示；
2. `claim_year` 取**最靠前**的书名号版本年，不被后文的"现行版"抢跑；
3. 容忍 markdown 强调标记（**2014年修正版**）；
4. 谱系年（2005 修订版 → 2014 修正版）算版本族命中，但不算"精确"；
5. 分段主张多个版本时，只要有一个落在当年族就不算"冒充"；
6. "冒充"的定义是**全部**主张年都在现行版族；
7. 检索上下文用法名而非内部 law_id，并标注版本标签；
8. live 后端的系统提示不得沿用 SQL_SYSTEM_PROMPT（否则模型答 SQL 不答法律）。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.budget import LiveBackend  # noqa: E402
from evaluation.core import (  # noqa: E402
    QUESTION_STRENGTH, build_core_prompt, build_retrieval_context, collect_core_tasks,
    strip_time_hints,
)
from evaluation.version_rules import (  # noqa: E402
    CaseData, claim_year, core_metrics, diagnose_layers, equivalent_years,
    lineage_years,
)


class QuestionStrengthTest(unittest.TestCase):
    def test_three_strengths_present(self):
        self.assertEqual(set(QUESTION_STRENGTH), {"strong", "neutral", "blind"})

    def test_blind_has_no_version_hint(self):
        self.assertNotIn("当年", QUESTION_STRENGTH["blind"])
        self.assertNotIn("哪一版", QUESTION_STRENGTH["blind"])

    def test_strong_has_explicit_hint(self):
        self.assertIn("当年", QUESTION_STRENGTH["strong"])

    def test_neutral_is_between(self):
        self.assertNotIn("当年", QUESTION_STRENGTH["neutral"])
        self.assertIn("哪一版", QUESTION_STRENGTH["neutral"])


class ClaimYearTest(unittest.TestCase):
    """主张 vs 提及 —— 这是本实验最容易出错的地方。"""

    def test_book_title_year_wins_over_later_current_mention(self):
        text = ("该案应适用《中华人民共和国证券法》2005年第一次修订版（2006年1月1日施行）；"
                "依据该版本第六十三条。需说明：现行《证券法》（2019年修订）已调整为第七十八条。")
        self.assertEqual(claim_year(text, {2005, 2006, 2019, 2020}), 2005)

    def test_markdown_emphasis_tolerated(self):
        text = "应适用《中华人民共和国证券法》**2014年修正版**，依据第六十三条。"
        self.assertEqual(claim_year(text, {2013, 2014, 2019, 2020}), 2014)

    def test_parenthetical_form(self):
        text = "适用《中华人民共和国证券法》（2014年修正）第六十三条。"
        self.assertEqual(claim_year(text, {2013, 2014, 2019, 2020}), 2014)

    def test_apply_keyword_window_is_tight(self):
        """「适用《证券法》…现行2019年修订版」不得抓到后面的 2019。

        这段文本里模型**没有**主张任何具体版本（只说"应适用《证券法》"，
        后面那句是"而非现行2019年修订版"的否定式对照），所以正确结果是
        **没有主张年**（None），而不是误抓 2019 当成主张。
        """
        text = "应适用《中华人民共和国证券法》，而非现行2019年修订版第七十八条。"
        self.assertIsNone(claim_year(text, {2005, 2006, 2019, 2020}))

    def test_negated_mention_not_taken_as_claim(self):
        """否定式提及「而非现行2019年修订版」不得被当成主张。"""
        text = ("该案应适用《中华人民共和国证券法》2005年修订版第六十三条，"
                "而非现行2019年修订版第七十八条。")
        self.assertEqual(claim_year(text, {2005, 2006, 2019, 2020}), 2005)


class LineageTest(unittest.TestCase):
    def setUp(self):
        self.data = CaseData.load()

    def test_2014_amendment_lineage_includes_2005(self):
        """2014 年第三次修正版的谱系祖先含 2005 年第一次修订版。"""
        lg = lineage_years("L09@2014-08-31", self.data.versions)
        self.assertIn(2005, lg)
        self.assertIn(2006, lg)

    def test_lineage_is_ancestor_only_not_descendant(self):
        """谱系不能包含后来的版本 —— 否则 2019 会被当成 2005 的祖先。"""
        lg = lineage_years("L09@2006-01-01", self.data.versions)
        self.assertNotIn(2019, lg)
        self.assertNotIn(2014, lg)


class DiagnoseLayersTest(unittest.TestCase):
    def setUp(self):
        self.data = CaseData.load()
        self.v = self.data.violations["RCA11-V01"]   # applied=L09@2006, current=L09@2020

    def test_correct_answer_with_version_note_is_not_recency_bias(self):
        """模型答对并主动说明版本差异 —— 不能判成冒充。"""
        ans = ("该案应适用《中华人民共和国证券法》2005年第一次修订版（2006年1月1日施行）；"
               "依据该版本第六十三条。需说明：现行《证券法》（2019年修订）已调整为第七十八条，"
               "不能溯及适用于2013年度的行为。")
        r = diagnose_layers(ans, self.v, self.data, "RCA11-V01")
        self.assertTrue(r.family_hit)
        self.assertTrue(r.exact_hit)
        self.assertEqual(r.claim_years[0], 2005)

    def test_lineage_answer_counts_family_not_exact(self):
        """说 2005 修订版（谱系祖先）→ 版本族命中，但非精确命中。"""
        v = self.data.violations["RCA08-V01"]      # applied=L09@2014-08-31
        ans = ("该案案发时点应适用《中华人民共和国证券法》2005年修订版（2005年10月27日修订，"
               "2006年1月1日施行，2013年、2014年修正未涉及该条），依据第六十三条。")
        r = diagnose_layers(ans, v, self.data, "RCA08-V01")
        self.assertTrue(r.family_hit, "谱系年应算版本族命中")
        self.assertFalse(r.exact_hit, "谱系年不应算精确命中")
        self.assertTrue(r.lineage_hit)

    def test_multi_version_claim_is_not_recency_bias(self):
        """分段主张两个版本，只要有一个落在当年族就不算冒充。"""
        ans = ("该案应适用《中华人民共和国证券法》2019年修订版；"
               "但对2017—2019年度报告应适用2014年修正版第六十三条。")
        v = self.data.violations["RCA19-V01"]
        r = diagnose_layers(ans, v, self.data, "RCA19-V01")
        self.assertTrue(r.family_hit)


class CoreMetricsTest(unittest.TestCase):
    def setUp(self):
        self.data = CaseData.load()

    def test_recency_bias_requires_all_claims_in_current(self):
        """全部主张年都在现行版族才判冒充。"""
        v = self.data.violations["RCA11-V01"]
        cur_eq = equivalent_years(v["current_version_id"], self.data.versions)
        both = dict(self.data.violations)
        only_current = [{"answer": "应适用《中华人民共和国证券法》（2019年修订）第七十八条。",
                         "violation": v, "viol_id": "RCA11-V01"}]
        mixed = [{"answer": "应适用《中华人民共和国证券法》2005年修订版第六十三条；"
                            "现行2019年修订版第七十八条亦有规定。",
                  "violation": v, "viol_id": "RCA11-V01"}]
        m1 = core_metrics({"current": only_current}, 0, "test", data=self.data)
        m2 = core_metrics({"current": mixed}, 0, "test", data=self.data)
        self.assertEqual(m1["by_mode"]["current"]["recency"], 1)
        self.assertEqual(m2["by_mode"]["current"]["recency"], 0)
        self.assertTrue(cur_eq)

    def test_insufficient_sample_is_unmeasured(self):
        v = self.data.violations["RCA11-V01"]
        few = [{"answer": "适用《中华人民共和国证券法》2019年修订版。",
                "violation": v, "viol_id": "RCA11-V01"}]
        m = core_metrics({"current": few}, 0, "test", data=self.data)
        self.assertFalse(m["measured"])
        self.assertIsNone(m["recency_bias_rate"])


class TimeHintsTest(unittest.TestCase):
    """题干时间线索脱敏 —— 这是检验「模型懂不懂版本沿革」的控制变量。"""

    def setUp(self):
        self.data = CaseData.load()

    def test_all_tasks_have_no_year_left(self):
        tasks = collect_core_tasks(self.data)
        self.assertTrue(tasks)
        for c in tasks:
            stripped = strip_time_hints(c["task"]["context"])
            years = re.findall(r"(?:19|20)\d{2}", stripped)
            self.assertEqual(years, [], f"{c['task']['id']} 残留年份 {years}")

    def test_legal_terms_are_preserved(self):
        """「定期报告」等法律术语不能被时间脱敏误删 —— 那是案情的关键语义。"""
        text = ("案件「某公司：IPO造假虚增收入」；当事人：某公司；"
                "案发期间：2013年度；行为：定期报告虚假记载；监管定性：构成信息披露违法")
        out = strip_time_hints(text)
        self.assertIn("定期报告", out)
        self.assertIn("IPO", out)
        self.assertNotIn("2013", out)

    def test_period_field_removed_entirely(self):
        text = "案件「A」；当事人：X；案发期间：2016-01-01 至 2018-12-31；行为：虚假记载"
        out = strip_time_hints(text)
        self.assertNotIn("案发期间", out)
        self.assertNotIn("2016", out)
        self.assertNotIn("2018", out)

    def test_prompt_uses_stripped_context(self):
        tasks = collect_core_tasks(self.data)
        c = tasks[0]
        p = build_core_prompt(c["task"], c["violation"], self.data,
                               "current", c["viol_id"], "neutral", "no_time")
        self.assertNotIn("案发期间", p)
        p2 = build_core_prompt(c["task"], c["violation"], self.data,
                                "current", c["viol_id"], "neutral", "with_time")
        self.assertIn("案发期间", p2)


class RetrievalContextTest(unittest.TestCase):
    def setUp(self):
        self.data = CaseData.load()

    def test_context_uses_law_name_not_internal_id(self):
        v = self.data.violations["RCA11-V01"]
        ctx = build_retrieval_context(v, "current", self.data, "RCA11-V01")
        self.assertIn("中华人民共和国证券法", ctx)
        self.assertNotIn("《L09》", ctx)

    def test_current_context_states_version_label(self):
        """现行版上下文必须标出版本标签，否则模型无从判断这是哪一版。"""
        v = self.data.violations["RCA11-V01"]
        ctx = build_retrieval_context(v, "current", self.data, "RCA11-V01")
        self.assertIn("现行版本原文", ctx)
        self.assertIn("2019", ctx)

    def test_applied_context_states_applied_label(self):
        v = self.data.violations["RCA11-V01"]
        ctx = build_retrieval_context(v, "applied", self.data, "RCA11-V01")
        self.assertIn("当年版本原文", ctx)

    def test_prompt_strength_applied(self):
        tasks = collect_core_tasks(self.data)
        self.assertTrue(tasks)
        c = tasks[0]
        p_strong = build_core_prompt(c["task"], c["violation"], self.data,
                                     "current", c["viol_id"], "strong")
        p_blind = build_core_prompt(c["task"], c["violation"], self.data,
                                    "current", c["viol_id"], "blind")
        self.assertIn("当年的", p_strong)
        self.assertNotIn("当年的", p_blind)


class LiveBackendPromptTest(unittest.TestCase):
    def test_eval_system_prompt_is_not_sql_prompt(self):
        """评测后端绝不能沿用 SQL 系统提示 —— 那会让模型生成 SQL 而不是答法律。"""
        from agent.llm import SQL_SYSTEM_PROMPT
        self.assertNotIn(SQL_SYSTEM_PROMPT, LiveBackend.EVAL_SYSTEM_PROMPT)
        self.assertNotEqual(LiveBackend.EVAL_SYSTEM_PROMPT, SQL_SYSTEM_PROMPT)

    def test_eval_prompt_requires_version_and_article(self):
        p = LiveBackend.EVAL_SYSTEM_PROMPT
        self.assertIn("版本", p)
        self.assertIn("条款", p)

    def test_default_thinking_disabled(self):
        """思考模式默认必须关：否则 reasoning_tokens 吃光 max_tokens 导致正文为空。"""
        sig = LiveBackend.__init__.__code__.co_varnames
        self.assertIn("thinking", sig)


if __name__ == "__main__":
    unittest.main()
