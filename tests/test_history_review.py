"""往期案例检索（内部案例库）与统一复盘三块的单元测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.history import history_cases, _split_article_nos  # noqa: E402


class TestHistoryCases(unittest.TestCase):
    def test_semantic_match_returns_real_cases(self):
        d = history_cases("超预算使用")
        self.assertIn("语义匹配", d["mode"])
        self.assertTrue(d["cases"])
        for c in d["cases"]:
            # 必须是内部库真实案例：公开判例 RCA* 或主体私有往期案例 PRC-*
            self.assertTrue(c["id"].startswith("RCA") or c["id"].startswith("PRC-"))
            self.assertTrue(c["title"])
            self.assertTrue(c["decision_date"])
            self.assertIn(c["relevance"], ("strong", "related", "similar"))
            self.assertTrue(c["violations"])

    def test_case_has_applied_and_current_version(self):
        d = history_cases("重复报销")
        c = d["cases"][0]
        v = c["violations"][0]
        self.assertTrue(v["law_name"])
        self.assertTrue(v["applied"]["version_label"])
        self.assertIn("same", v)
        # 定性依据必须是案发时有效的当年版本
        self.assertNotEqual(v["applied"]["version_label"], "当年无对应版本")

    def test_exact_case_id_match(self):
        d = history_cases("", case_ids=["RCA01"], limit=2)
        self.assertEqual(d["count"], 1)
        self.assertEqual(d["cases"][0]["id"], "RCA01")
        self.assertIn("精确匹配", d["mode"])

    def test_unknown_case_id_returns_empty(self):
        d = history_cases("", case_ids=["RCA999"], limit=2)
        self.assertEqual(d["count"], 0)

    def test_article_no_split_strips_clause(self):
        # 箭头右半段由调用方切分后再交给本函数；本函数只拆「、」并剥离款/项后缀
        self.assertEqual(
            _split_article_nos("第一百九十三条第一款"), ["第一百九十三条"])
        self.assertEqual(
            _split_article_nos("第六十三条、第六十五条"), ["第六十三条", "第六十五条"])
        self.assertEqual(_split_article_nos("第四条"), ["第四条"])

    def test_sanctions_present_for_penalised_cases(self):
        d = history_cases("跨科目列支")
        with_sanction = [c for c in d["cases"] if c["sanctions"]]
        self.assertTrue(with_sanction)
        s = with_sanction[0]["sanctions"][0]
        self.assertTrue(s.get("action"))


class TestHistoryEntityIsolation(unittest.TestCase):
    """往期案例的主体隔离：A 公司不能看到 B 公司的私有历史问题。

    内部案例库 case_record.owner_entity 的语义：
        ''    → 公开参考案例，跨主体可见
        非空 → 该主体的私有历史审计问题，只有绑定该主体时可见
    """

    ENT_A = "第一工程公司"
    ENT_B = "第二工程公司"

    def test_private_cases_belong_to_owner(self):
        d = history_cases("超预算使用", owner_entity=self.ENT_A)
        priv = [c for c in d["cases"] if c["scope"] == "private"]
        self.assertTrue(priv, "绑定主体应能看到自己的私有往期案例")
        for c in priv:
            self.assertEqual(c["owner_entity"], self.ENT_A)

    def test_other_entity_private_cases_are_hidden(self):
        d = history_cases("超预算使用", owner_entity=self.ENT_A)
        for c in d["cases"]:
            owner = c.get("owner_entity") or ""
            if owner:
                self.assertEqual(owner, self.ENT_A,
                                 f"{c['id']} 属于 {owner}，不应出现在 {self.ENT_A} 的复盘里")

    def test_two_entities_see_different_cases(self):
        a = history_cases("超预算使用", owner_entity=self.ENT_A)
        b = history_cases("超预算使用", owner_entity=self.ENT_B)
        ids_a = {c["id"] for c in a["cases"]}
        ids_b = {c["id"] for c in b["cases"]}
        self.assertTrue(ids_a and ids_b)
        self.assertFalse(ids_a & ids_b, "两家公司的私有案例集合不得重叠")

    def test_unbound_session_sees_no_private_cases(self):
        d = history_cases("超预算使用")
        self.assertEqual([c for c in d["cases"] if c["scope"] == "private"], [])

    def test_exact_case_id_path_also_isolated(self):
        """按 case_id 精确命中同样要过隔离，不能靠猜 ID 越权取数。"""
        other = history_cases("超预算使用", owner_entity=self.ENT_B)
        b_priv = [c for c in other["cases"] if c["scope"] == "private"]
        self.assertTrue(b_priv)
        d = history_cases("", case_ids=[b_priv[0]["id"]], limit=2,
                         owner_entity=self.ENT_A)
        self.assertEqual(d["count"], 0, "越权 case_id 应按不存在处理")

    def test_public_cases_remain_visible_to_both(self):
        a = history_cases("超预算使用", owner_entity=self.ENT_A, limit=20)
        b = history_cases("超预算使用", owner_entity=self.ENT_B, limit=20)
        pub_a = {c["id"] for c in a["cases"] if c["scope"] == "public"}
        pub_b = {c["id"] for c in b["cases"] if c["scope"] == "public"}
        self.assertTrue(pub_a & pub_b, "公开判例应跨主体可见")


class TestHistoryMatchRanking(unittest.TestCase):
    """② 往年的问题：按匹配度排序，同类问题优先，只主推最高的一条。"""

    def test_same_type_ranked_first(self):
        d = history_cases("超预算使用", owner_entity="第一工程公司", limit=6)
        self.assertTrue(d["cases"])
        best = d["cases"][0]
        self.assertEqual(best["rank"], "same")
        self.assertEqual(best["issue_type"], "超预算使用")
        self.assertEqual(d["best_id"], best["id"])

    def test_best_is_most_relevant_not_just_first(self):
        for itype in ("超预算使用", "无预算支出", "跨科目列支", "重复报销"):
            d = history_cases(itype, owner_entity="第一工程公司", limit=6)
            self.assertTrue(d["cases"], itype)
            self.assertEqual(d["cases"][0]["rank"], "same", itype)
            self.assertEqual(d["cases"][0]["issue_type"], itype, itype)
            # 同类问题必须排在近似问题之前
            ranks = [c["rank"] for c in d["cases"]]
            self.assertEqual(ranks, sorted(ranks, key=lambda r: {"same": 0, "close": 1,
                                                                "reference": 2}[r]), itype)

    def test_each_type_has_own_private_case(self):
        for itype in ("超预算使用", "无预算支出", "跨科目列支", "重复报销"):
            d = history_cases(itype, owner_entity="第一工程公司", limit=1)
            self.assertEqual(d["count"], 1, itype)
            self.assertEqual(d["cases"][0]["scope"], "private", itype)

    def test_private_case_carries_applied_and_current_law(self):
        d = history_cases("超预算使用", owner_entity="第一工程公司", limit=1)
        v = d["cases"][0]["violations"][0]
        self.assertTrue(v["applied"]["version_label"])
        self.assertTrue(v["current"]["version_label"])
        self.assertTrue(v["evolution_note"])


class TestStatutePairCollapse(unittest.TestCase):
    """当年版本 = 现行版本时，双栏对照是 100% 冗余，应折叠为单栏。

    全库 43.5% 的违规引用属此类（② 本主体历史问题里高达 66.7%），
    铺开双栏左右逐字相同，纯占版面。反过来版本真变了时条号移动率 100%，
    对照必带新信息，必须展开。
    """

    def test_same_version_is_marked_same(self):
        """同一案例内既有版本一致的引用，也有版本有差异的引用。

        会计法 2022 年度案例：第三十七条 → 第三十五条（版本有差异，展开双栏）；
        预算法引用：2018 年修正版当年至今未修订（版本一致，折叠单栏）。
        """
        d = history_cases("超预算使用", owner_entity="第一工程公司", limit=1)
        vs = d["cases"][0]["violations"]
        flags = {v["same"] for v in vs}
        self.assertIn(True, flags, "应有版本一致的引用")
        self.assertIn(False, flags, "应有版本有差异的引用")
        for v in vs:
            if v["same"]:
                self.assertEqual(v["applied"]["version_label"],
                                 v["current"]["version_label"])

    def test_changed_version_is_not_marked_same(self):
        """公开案例里版本确实变了的（条号移动），必须保持双栏对照。"""
        d = history_cases("信息披露", owner_entity="第一工程公司", limit=5)
        changed = [c for c in d["cases"]
                   for v in c["violations"] if not v["same"]]
        self.assertTrue(changed, "样本里应存在版本有差异的引用")

    def test_frontend_folds_same_into_single_column(self):
        """前端渲染：same 走单栏、changed 走双栏。"""
        import pathlib
        html = (pathlib.Path(__file__).resolve().parents[1] / "web" / "static"
                / "qa.html").read_text(encoding="utf-8")
        fn = html[html.index("function lawPairHtml"):]
        fn = fn[:fn.index("var _REL_TEXT")]
        self.assertIn("if(s.same){", fn)
        self.assertIn("rv-law one", fn)
        # 单栏分支里不能出现双栏容器
        same_branch = fn[fn.index("if(s.same){"):fn.index("rv-law past")]
        self.assertNotIn("rv-law past", same_branch)
        # 双栏分支仍在
        self.assertIn("rv-law past", fn)
        self.assertIn("rv-law now", fn)

    def test_docx_folds_same_into_single_column(self):
        """Word 报告同样折叠。"""
        import pathlib
        src = (pathlib.Path(__file__).resolve().parents[1] / "agent"
               / "docx_report.py").read_text(encoding="utf-8")
        fn = src[src.index("def _statute_pair"):]
        fn = fn[:fn.index("\ndef ")]
        self.assertIn("if st.get(\"same\"):", fn)
        self.assertIn("return", fn)


class TestReviewFullBlocks(unittest.TestCase):
    """统一复盘接口的三块结构（不触网，外部块用缓存/降级路径）。"""

    def _review_full(self):
        import web.app as app
        return app._review_full("第一工程公司", focus_types=["超预算使用"])

    def test_three_blocks_present(self):
        d = self._review_full()
        self.assertTrue(d["company"]["bound"])
        self.assertIn("history", d)
        self.assertIn("external", d)
        self.assertEqual(d["focus_types"], ["超预算使用"])

    def test_unbound_entity_is_isolated(self):
        import web.app as app
        d = app._review_full("", focus_types=[])
        self.assertFalse(d["company"]["bound"])
        self.assertEqual(d["company"]["groups"], [])

    def test_focus_types_filtered_to_known(self):
        import web.app as app
        d = app._review_full("第一工程公司", focus_types=["不存在的类型"])
        for t in d["focus_types"]:
            self.assertIn(t, {"超预算使用", "无预算支出", "跨科目列支", "重复报销"})

    def test_history_groups_by_issue_type_with_best_match(self):
        """② 区块按问题类型分组，每组给出匹配度最高的一条。"""
        import web.app as app
        d = app._review_full("第一工程公司",
                             focus_types=["超预算使用", "重复报销"])
        by_type = d["history"]["by_type"]
        self.assertIn("超预算使用", by_type)
        self.assertIn("重复报销", by_type)
        for itype, res in by_type.items():
            self.assertTrue(res["cases"], itype)
            self.assertEqual(res["cases"][0]["rank"], "same", itype)
            self.assertEqual(res["cases"][0]["issue_type"], itype, itype)

    def test_review_full_isolates_entities(self):
        """复盘接口层同样隔离：A 公司的复盘里不得出现 B 公司的私有案例。"""
        import web.app as app
        a = app._review_full("第一工程公司", focus_types=["超预算使用"])
        b = app._review_full("第二工程公司", focus_types=["超预算使用"])
        ids_a = {c["id"] for c in a["history"]["cases"]}
        ids_b = {c["id"] for c in b["history"]["cases"]}
        self.assertTrue(ids_a and ids_b)
        self.assertFalse(ids_a & ids_b)


if __name__ == "__main__":
    unittest.main()


class TestDocxReviewSection(unittest.TestCase):
    """Word 报告应包含三块复盘章节。"""

    def test_docx_contains_three_blocks(self):
        import web.app as app
        from agent.docx_report import build_docx
        review = app._review_full("第一工程公司", focus_types=["超预算使用"])
        answer = {
            "question": "复盘测试",
            "answer": "结论",
            "sql": "SELECT 1",
            "rows": [],
            "columns": [],
            "count": 0,
            "evidence": [],
            "review": review,
        }
        blob = build_docx(answer, scope_owner="第一工程公司")
        self.assertTrue(blob[:2] == b"PK")
        import zipfile, io
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            xml = z.read("word/document.xml").decode("utf-8")
        for key in ("我司目前的问题", "往年的问题", "外部网络案例检索",
                    "当年有效法规", "现行有效法规"):
            self.assertIn(key, xml)


class TestDocxHistoryFocus(unittest.TestCase):
    """Word 的 ② 章节须与前端一致：按类型分组 + 匹配度聚焦 + 主体隔离。"""

    def _xml(self, entity="第一工程公司"):
        import web.app as app
        from agent.docx_report import build_docx
        review = app._review_full(entity,
                                  focus_types=["超预算使用", "重复报销"])
        answer = {
            "question": "往期问题聚焦测试",
            "answer": "结论",
            "sql": "SELECT 1",
            "rows": [],
            "columns": [],
            "count": 0,
            "evidence": [],
            "review": review,
        }
        blob = build_docx(answer, scope_owner=entity)
        import zipfile, io
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            return z.read("word/document.xml").decode("utf-8"), review

    def test_section_groups_by_issue_type(self):
        xml, review = self._xml()
        for itype in ("超预算使用", "重复报销"):
            self.assertIn(itype, xml)
            self.assertIn(itype, review["history"]["by_type"])

    def test_best_match_is_flagged(self):
        xml, review = self._xml()
        self.assertIn("匹配度最高", xml)
        self.assertIn("【匹配度最高】", xml)
        self.assertIn("同类问题（匹配度最高）", xml)

    def test_isolation_note_present(self):
        xml, _ = self._xml("第一工程公司")
        self.assertIn("数据隔离", xml)
        self.assertIn("第一工程公司", xml)

    def test_no_other_entity_private_cases(self):
        """A 公司报告里不得出现 B 公司的私有案例编号。"""
        xml, _ = self._xml("第一工程公司")
        self.assertNotIn("PRC-B-", xml)
        self.assertIn("PRC-A-", xml)
