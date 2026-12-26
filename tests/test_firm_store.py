"""案例库测试：3NF 结构、完整性、检索与工作台集成。

「内部案例库」与「往期案例库」是同一批数据，已合并为一套查询层与 API：
firm/ 目录、/api/firm/* 路由与兼容视图全部下线，这里只校验真实的
case_* / law_* 表与 cases/query.py 查询层。
"""

from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "cases") not in sys.path:
    sys.path.insert(0, str(ROOT / "cases"))

from query import CaseQuery  # noqa: E402
from db.config import db_path as _db_path  # noqa: E402

DB_PATH = _db_path("internal")
DIST_PATH = ROOT / "web" / "static" / "workbench.html"
TEMPLATE_PATH = ROOT / "web" / "source" / "workbench.template.html"
STORE_JS_PATH = ROOT / "web" / "source" / "case_store.js"

EXPECTED_CASE_COUNT = 20
CASE_TABLES = {
    "case_record", "case_transaction", "case_metric", "case_evidence",
    "case_violation", "case_violation_article", "case_sanction",
    "case_topic", "topic_registry", "law_registry", "law_version",
    "law_chapter", "law_article", "source_doc", "tag_value", "entity_tag",
}
REMOVED_TABLES = {
    "finding", "engagement", "client", "remediation", "review_log",
    "criterion", "finding_fact", "finding_impact", "workpaper",
    "evidence_item", "fraud_signal", "concealment_method", "audit_procedure",
    "finding_topic", "criterion_article", "responsibility", "app_meta",
    "case_detail", "law_library_map",
    # 已下线的内部制度库
    "policy_record", "policy_version", "policy_clause",
}


class CaseDbTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not DB_PATH.exists():
            raise unittest.SkipTest(f"数据库尚未构建：{DB_PATH}")
        cls.conn = sqlite3.connect(DB_PATH)
        cls.conn.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls) -> None:
        cls.conn.close()

    def test_foreign_keys_clean(self) -> None:
        rows = self.conn.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual(list(rows), [], "案例库不应存在外键孤儿记录")

    def test_3nf_tables_present_and_removed_objects_absent(self) -> None:
        objects = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        self.assertTrue(CASE_TABLES <= objects, f"缺少 3NF 表：{CASE_TABLES - objects}")
        self.assertFalse(REMOVED_TABLES & objects,
                         f"已删除的流程表/对象仍存在：{REMOVED_TABLES & objects}")
        views = [r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='view'")]
        self.assertEqual(views, [], "不应保留兼容视图")

    def test_case_children_populated(self) -> None:
        required = {
            "case_record": 20, "case_transaction": 1, "case_metric": 100,
            "case_evidence": 100, "case_violation": 20, "case_violation_article": 40,
            "case_sanction": 50, "case_topic": 50, "source_doc": 20,
            "entity_tag": 80, "law_registry": 10, "law_version": 55,
            "law_article": 1400,
        }
        for table, minimum in required.items():
            count = self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            self.assertGreaterEqual(count, minimum, f"{table} 记录数不足")

    def test_violations_carry_version_foreign_keys(self) -> None:
        """定性直接外键指向法规版本，不再有 label 文本或中间映射表。"""
        rows = self.conn.execute(
            "SELECT v.law_id, v.applied_version_id, v.current_version_id, "
            "av.version_label AS applied_version, av.status AS applied_status "
            "FROM case_violation v "
            "JOIN law_version av ON av.id=v.applied_version_id").fetchall()
        self.assertTrue(rows)
        for row in rows:
            self.assertTrue(row["applied_version"], "每条定性都应标注当年适用版本")
            self.assertTrue(row["applied_status"])
        acc = [r for r in rows if r["law_id"] == "L02"]
        self.assertTrue({r["applied_version_id"] for r in acc}
                        >= {"L02@1993-12-29", "L02@2000-07-01"})


class CaseQueryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not DB_PATH.exists():
            raise unittest.SkipTest(f"数据库尚未构建：{DB_PATH}")
        cls.q = CaseQuery()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.q.close()

    def test_stats_and_schema(self) -> None:
        stats = self.q.stats()
        self.assertGreaterEqual(stats["tables"]["case_record"], EXPECTED_CASE_COUNT)
        self.assertNotIn("finding", stats["tables"])
        names = {t["name"] for t in self.q.schema()}
        self.assertIn("case_record", names)
        self.assertIn("case_evidence", names)
        self.assertNotIn("finding", names)
        self.assertNotIn("criterion", names)

    def test_list_cases_by_topic(self) -> None:
        payload = self.q.list_cases_by_topic()
        self.assertGreaterEqual(payload["count"], EXPECTED_CASE_COUNT)
        ids = {c["id"] for c in payload["cases"]}
        self.assertTrue({f"RCA{i:02d}" for i in range(1, 21)} <= ids)
        for case in payload["cases"]:
            self.assertGreaterEqual(case["evidence_count"], 1)
            self.assertGreaterEqual(case["violation_count"], 1)

    def test_list_cases_by_topic_filter(self) -> None:
        payload = self.q.list_cases_by_topic(topic="CASH")
        self.assertGreaterEqual(payload["count"], 1)
        self.assertTrue(all(c["id"].startswith("RCA") for c in payload["cases"]))
        filtered = self.q.list_cases_by_topic(category="财务审计")
        self.assertGreaterEqual(filtered["count"], 1)

    def test_topic_tree(self) -> None:
        tree = self.q.topic_tree()
        categories = {c["name"] for c in tree["categories"]}
        self.assertIn("财务审计", categories)
        total = sum(c["case_count"] for c in tree["categories"])
        self.assertGreater(total, 0)
        for category in tree["categories"]:
            self.assertTrue(category["topics"])
            for topic in category["topics"]:
                self.assertTrue(topic["name"])

    def test_search_variants(self) -> None:
        cases = [
            ("康美药业货币资金", "RCA01"),
            ("银行函证", "RCA03"),
            ("银广夏跨两个会计法版本", "RCA02"),
            ("斯太尔舞弊信号", "RCA04"),
            ("正中珠江函证程序失效", "RCA03"),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                result = self.q.search(query)
                self.assertGreater(result["count"], 0, f"查询无结果：{query}")
                self.assertIn(expected, [h["case_id"] for h in result["hits"]])

    def test_search_empty_and_unknown(self) -> None:
        self.assertEqual(self.q.search("")["count"], 0)
        self.assertEqual(self.q.search("   ")["count"], 0)
        self.assertEqual(self.q.search("zzzz不存在的词qqqq")["count"], 0)

    def test_case_detail_view_sections(self) -> None:
        detail = self.q.case_detail_view("RCA01")
        for key in ("source_document", "facts", "impacts", "evidence",
                    "criteria", "sanctions", "topics"):
            self.assertIn(key, detail, f"详情缺少 {key} 段")
        self.assertEqual(detail["party"], "康美药业股份有限公司")
        self.assertTrue(detail["criteria"])
        for criterion in detail["criteria"]:
            self.assertTrue(criterion["applied_version"])
            self.assertIn("applied_articles", criterion)
        # 当年适用条款应能取到法规库原文
        applied = detail["criteria"][0]["applied_articles"]
        self.assertTrue(applied)
        self.assertTrue(any(a["article_text"] for a in applied))

    def test_example_questions_all_return_hits(self) -> None:
        for question in self.q.example_questions():
            with self.subTest(question=question):
                self.assertGreater(
                    self.q.search(question)["count"], 0,
                    f"示例问题应能命中：{question}")


class WorkbenchIntegrationTest(unittest.TestCase):
    def test_template_has_cases_page_and_placeholder(self) -> None:
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        self.assertIn('data-page="cases"', template)
        self.assertIn('id="page-cases"', template)
        self.assertNotIn('data-page="firm"', template)
        self.assertNotIn('id="page-firm"', template)
        self.assertIn("__FIRM_STORE_JS__", template)
        self.assertIn("'home','regs','cases'", template)

    def test_store_js_uses_api_not_embedded_data(self) -> None:
        js = STORE_JS_PATH.read_text(encoding="utf-8")
        for endpoint in ("/api/case/topics", "/api/search",
                         "/api/case/", "/api/law/"):
            self.assertIn(endpoint, js)
        for token in ("data-evolution", "data-open-law", "前世今生", "在法规库中打开该版本"):
            self.assertIn(token, js)
        self.assertNotIn("audit_firm.db'", js.replace('"', "'"))

    def test_firm_api_is_gone(self) -> None:
        """旧的 /api/firm/* 路由已下线，页面不得再依赖它。"""
        serve = (ROOT / "web" / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("/api/firm/", serve)
        js = STORE_JS_PATH.read_text(encoding="utf-8")
        self.assertNotIn("/api/firm/", js)

    def test_dist_has_store_module_injected(self) -> None:
        if not DIST_PATH.exists():
            raise unittest.SkipTest("dist 页面尚未构建")
        html = DIST_PATH.read_text(encoding="utf-8")
        self.assertIn('id="page-cases"', html)
        self.assertNotIn("__FIRM_STORE_JS__", html, "占位符应已被替换")
        self.assertNotIn('data-page="firm"', html)
        self.assertNotIn('id="page-firm"', html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
