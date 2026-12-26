"""案例分类浏览测试：分类树接口、筛选、前端分类导航与产物集成。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cases.query import CaseQuery  # noqa: E402
from db.config import db_path as _db_path  # noqa: E402

DIST_PATH = ROOT / "web" / "static" / "workbench.html"


class CaseCategoriesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.q = CaseQuery()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.q.close()

    def test_categories_have_three_groups(self) -> None:
        data = self.q.categories()
        groups = {g["name"]: g for g in data["categories"]}
        self.assertEqual(set(groups), {"财务审计", "合规审计", "审计管理"})
        self.assertGreaterEqual(groups["财务审计"]["case_count"], 4)
        self.assertGreaterEqual(groups["审计管理"]["case_count"], 2)
        total = sum(g["case_count"] for g in groups.values())
        self.assertGreaterEqual(total, 20)

    def test_topics_have_cases(self) -> None:
        # 案例集合以库内实际为准（24 条公开判例 + 主体私有往期案例）
        all_ids = {r[0] for r in self.q.conn.execute("SELECT id FROM case_record")}
        for group in self.q.categories()["categories"]:
            for topic in group["topics"]:
                self.assertEqual(topic["case_count"], len(topic["cases"]))
                for case in topic["cases"]:
                    self.assertIn(case["id"], all_ids)

    def test_filter_by_topic(self) -> None:
        rows = self.q.list_cases(topic="CASH")
        ids = {r["id"] for r in rows}
        self.assertIn("RCA01", ids)
        self.assertIn("RCA03", ids)
        self.assertNotIn("RCA04", ids)

    def test_filter_by_category(self) -> None:
        ids = {r["id"] for r in self.q.list_cases(category="审计管理")}
        self.assertTrue({"RCA03", "RCA04"} <= ids)

    def test_combined_filters(self) -> None:
        # RCA03 同时属于「财务审计/货币资金」与「审计管理/审计执业质量」，
        # 因此按 category=财务审计 + topic=CASH 交叉筛选应命中 RCA01 与 RCA03。
        ids = {r["id"] for r in self.q.list_cases(category="财务审计", topic="CASH")}
        self.assertTrue({"RCA01", "RCA03"} <= ids)


class FirmCategoriesTest(unittest.TestCase):
    """分类树视图：与案例库同源，不再有独立的 firm 查询层。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.q = CaseQuery()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.q.close()

    def test_categories_have_groups(self) -> None:
        groups = {g["name"]: g for g in self.q.topic_tree()["categories"]}
        self.assertEqual(set(groups), {"财务审计", "合规审计", "审计管理"})
        self.assertGreaterEqual(groups["财务审计"]["case_count"], 4)
        self.assertGreaterEqual(groups["审计管理"]["case_count"], 2)
        total = sum(g["case_count"] for g in groups.values())
        self.assertGreaterEqual(total, 20)  # 跨主题案例重复计数

    def test_filter_by_topic_and_category(self) -> None:
        topic_ids = {c["id"] for c in self.q.list_cases_by_topic(topic="AUDIT")["cases"]}
        self.assertTrue({"RCA03", "RCA04"} <= topic_ids)
        cat_ids = {c["id"] for c in self.q.list_cases_by_topic(category="审计管理")["cases"]}
        self.assertTrue({"RCA03", "RCA04"} <= cat_ids)


class CategoryFrontendTest(unittest.TestCase):
    def test_single_case_entry_has_classification_navigation(self) -> None:
        # 案例库只有一套：分类导航由 case_store.js 提供。
        js = (ROOT / "web" / "source" / "case_store.js").read_text(encoding="utf-8")
        for kw in ("/api/case/topics", "renderCatalog", "data-cat", "data-topic",
                   "返回分类浏览", "按业务大类浏览"):
            self.assertIn(kw, js)
        template = (ROOT / "web" / "source" / "workbench.template.html").read_text(encoding="utf-8")
        self.assertNotIn("__CASE_STORE_JS__", template)

    def test_store_js_has_classification_navigation(self) -> None:
        js = (ROOT / "web" / "source" / "case_store.js").read_text(encoding="utf-8")
        for kw in ("/api/case/topics", "renderCatalog", "data-cat", "data-topic",
                   "返回分类浏览", "按业务大类浏览"):
            self.assertIn(kw, js)
        # 旧的 /api/firm/* 路由已下线
        self.assertNotIn("/api/firm/", js)

    def test_template_has_category_styles(self) -> None:
        template = (ROOT / "web" / "source" / "workbench.template.html").read_text(encoding="utf-8")
        self.assertIn(".cs-catcard", template)
        self.assertIn(".cs-topchip", template)

    def test_dist_has_classification(self) -> None:
        if not DIST_PATH.exists():
            raise unittest.SkipTest("dist 页面尚未构建")
        html = DIST_PATH.read_text(encoding="utf-8")
        self.assertIn("按业务大类浏览", html)
        self.assertIn(".cs-catcard", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
