"""案例库工程测试：数据库结构、内容完整性、构建集成。"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "cases"
sys.path.insert(0, str(CASES))
sys.path.insert(0, str(ROOT))

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("cases_build_db_test", CASES / "build_db.py")
_cases_build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_cases_build)
collect = _cases_build.collect
validate = _cases_build.validate

from db.config import db_path as _db_path  # noqa: E402


class CaseStoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = _db_path("internal")
        cls.conn = sqlite3.connect(cls.db)
        cls.conn.row_factory = sqlite3.Row
        cls.dist = (ROOT / "web" / "static" / "workbench.html").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def test_database_exists(self):
        self.assertTrue(self.db.exists(), "未构建内部库，请先运行 python scripts/build_db.py")

    def test_internal_schema_is_3nf(self):
        """内部库是 3NF：实体各表独立，无 JSON 宽表，无兼容视图。"""
        rows = self.conn.execute(
            "SELECT type,name FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' AND type IN ('table','view')").fetchall()
        tables = {r["name"] for r in rows if r["type"] == "table"}
        views = {r["name"] for r in rows if r["type"] == "view"}
        self.assertEqual(views, set(), f"不应保留兼容视图：{sorted(views)}")
        # 16 张普通表 + case_fts 及其影子表
        ordinary = {t for t in tables if not t.startswith("case_fts")}
        self.assertLessEqual(len(ordinary), 18, f"物理对象过多：{sorted(ordinary)}")
        for name in ("case_record", "case_transaction", "case_metric", "case_evidence",
                     "case_violation", "case_violation_article", "case_sanction",
                     "law_registry", "law_version", "law_chapter", "law_article",
                     "tag_value", "entity_tag"):
            self.assertIn(name, tables)
        for name in ("case_detail", "finding", "evidence_item", "criterion", "app_meta",
                     "law_library_map", "policy_record"):
            self.assertNotIn(name, tables)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(case_record)")}
        self.assertNotIn("extra_json", cols, "案例主表不应有大宽表 JSON 字段")
        # 法规层不应再有案例自带的法条正文列
        art_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(law_article)")}
        self.assertIn("article_text", art_cols)
        vio_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(case_violation)")}
        self.assertNotIn("article_text", vio_cols)
        self.assertIn("applied_version_id", vio_cols)

    def test_seed_data_valid(self):
        from laws.db_seed import build_law_rows
        validate(collect(), build_law_rows(ROOT))

    def test_real_cases_cover_all_seed_ids(self):
        ids = [r[0] for r in self.conn.execute("SELECT id FROM case_record ORDER BY id")]
        public = [f"RCA{i:02d}" for i in range(1, 25)]
        # 主体私有往期案例：2 个客户 × 6 条，按 owner_entity 归属
        private = [r[0] for r in self.conn.execute(
            "SELECT id FROM case_record WHERE owner_entity<>'' ORDER BY id")]
        self.assertEqual(len(private), 12)
        self.assertEqual(ids, sorted(public + private))

    def test_every_case_has_evidence_and_law(self):
        all_ids = [r[0] for r in self.conn.execute("SELECT id FROM case_record")]
        for case_id in all_ids:
            with self.subTest(case=case_id):
                self.assertGreater(self.conn.execute(
                    "SELECT count(*) FROM case_evidence WHERE case_id=?", (case_id,)).fetchone()[0], 5)
                self.assertGreater(self.conn.execute(
                    "SELECT count(*) FROM case_metric WHERE case_id=?", (case_id,)).fetchone()[0], 5)
                violations = self.conn.execute(
                    "SELECT * FROM case_violation WHERE case_id=?", (case_id,)).fetchall()
                self.assertTrue(violations)
                for v in violations:
                    self.assertTrue(v["evolution_note"])
                    self.assertTrue(v["current_note"])

    def test_law_timeline_has_old_and_current(self):
        versions = [dict(r) for r in self.conn.execute(
            "SELECT * FROM law_version WHERE law_id='L09'")]
        statuses = {v["status"] for v in versions}
        self.assertIn("已废止", statuses)
        self.assertIn("现行有效", statuses)
        labels = {v["version_label"] for v in versions}
        self.assertIn("2005年第一次修订版施行", labels)
        self.assertIn("2019年第二次修订版施行", labels)

    def test_yinguangxia_cites_both_accounting_law_versions(self):
        rows = self.conn.execute(
            "SELECT applied_version_id FROM case_violation "
            "WHERE case_id='RCA02' AND law_id='L02'"
        ).fetchall()
        versions = {r[0] for r in rows}
        self.assertEqual(versions, {"L02@1993-12-29", "L02@2000-07-01"})

    def test_law_layer_comes_from_laws_module(self):
        """法规层以 laws/registry.py + data/laws_raw/*.md 为唯一事实源。"""
        registry = self.conn.execute(
            "SELECT count(*) FROM law_registry").fetchone()[0]
        versions = self.conn.execute(
            "SELECT count(*) FROM law_version").fetchone()[0]
        articles = self.conn.execute(
            "SELECT count(*) FROM law_article").fetchone()[0]
        self.assertEqual(registry, 10)
        self.assertEqual(versions, 55)
        self.assertGreaterEqual(articles, 1400)
        # 条文必须挂在章节下，章节挂在版本下（3NF 链路完整）
        orphans = self.conn.execute(
            "SELECT count(*) FROM law_article a "
            "LEFT JOIN law_chapter c ON c.id=a.chapter_id WHERE c.id IS NULL").fetchone()[0]
        self.assertEqual(orphans, 0)
        # 案例引用的条号应挂到法规库原文
        linked = self.conn.execute(
            "SELECT count(*) FROM case_violation_article WHERE article_id IS NOT NULL"
        ).fetchone()[0]
        total = self.conn.execute(
            "SELECT count(*) FROM case_violation_article").fetchone()[0]
        self.assertGreaterEqual(linked, total * 0.8)

    def test_violation_articles_match_law_article_text(self):
        """案例引用的条号原文必须与法规库逐字一致，不能各写一份。"""
        rows = self.conn.execute(
            "SELECT cva.article_no, cva.clause_no, a.article_no AS lib_no, a.article_text "
            "FROM case_violation_article cva "
            "JOIN law_article a ON a.id=cva.article_id").fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r["article_no"], r["lib_no"])
            self.assertTrue(r["article_text"].strip())

    def test_case_seed_has_no_second_law_source(self):
        """案例种子不得再自带法规登记、版本或法条正文，避免两套事实源分叉。"""
        from cases.seed import common as seed_common
        for gone in ("SeedLaw", "SeedVersion", "SeedArticle", "LawLibraryMap"):
            self.assertFalse(hasattr(seed_common, gone),
                             f"{gone} 应已下线：法规层以 laws/ 为唯一事实源")
        from cases.seed import laws as seed_laws
        bundle = seed_laws.load()
        for gone in ("laws", "versions", "articles", "law_library_map"):
            self.assertFalse(hasattr(bundle, gone),
                             f"SeedBundle 不应再有 {gone}：法规层以 laws/ 为唯一事实源")
        # 库内也不能再有第二套法条正文
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(case_violation)")}
        self.assertNotIn("article_text", cols)

    def test_every_source_has_url(self):
        for row in self.conn.execute("SELECT id, url FROM source_doc"):
            self.assertTrue(row["url"].startswith("https://") or row["url"].startswith("http://"), row["id"])

    def test_fts_index_populated(self):
        count = self.conn.execute("SELECT count(*) FROM case_fts").fetchone()[0]
        case_count = self.conn.execute("SELECT count(*) FROM case_record").fetchone()[0]
        self.assertEqual(count, case_count)
        self.assertGreaterEqual(count, 20)

    def test_case_transactions_and_fts(self):
        txns = self.conn.execute(
            "SELECT * FROM case_transaction WHERE case_id='RCA01' ORDER BY seq").fetchall()
        self.assertGreaterEqual(len(txns), 1)
        self.assertEqual([t["seq"] for t in txns], list(range(1, len(txns) + 1)))
        # source_id 必填；client_ref 允许为空（客户库当前为空库，接入甲方数据后回填）
        self.assertTrue(all(t["source_id"] for t in txns))
        # 流水金额从 case_metric.variance 派生，应可数值求和且为正
        total = sum(t["amount_yuan"] or 0 for t in txns)
        self.assertGreater(total, 0)
        self.assertTrue(all(t["amount_yuan"] and t["amount_raw"] for t in txns))
        voucher = txns[0]["voucher_no"]
        hits = self.conn.execute(
            "SELECT case_id FROM case_fts WHERE case_fts MATCH ?",
            (f'"{voucher}"',)).fetchall()
        self.assertIn("RCA01", [h["case_id"] for h in hits])

    def test_case_detail_includes_transactions(self):
        sys.path.insert(0, str(CASES))
        from query import CaseQuery
        store = CaseQuery(self.db)
        detail = store.case_detail("RCA01")
        self.assertTrue(detail["transactions"])
        self.assertEqual(len(detail["transactions"]),
                         len(store.case_transactions("RCA01")))

    def test_query_engine_search(self):
        sys.path.insert(0, str(CASES))
        from query import CaseQuery
        store = CaseQuery(self.db)
        expectations = {
            "康美药业虚增货币资金用了什么手法": "RCA01",
            "银广夏案触犯了哪一年的会计法": "RCA02",
            "应收账款函证回函比例过低": "RCA03",
            "虚构技术许可收入把亏损披露为盈利": "RCA04",
        }
        for question, expected in expectations.items():
            with self.subTest(question=question):
                result = store.search(question)
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["hits"][0]["case_id"], expected)
        store.close()

    def test_every_violation_maps_to_law_library(self):
        """案例的当年适用版本必须落在法规库的真实版本节点上。

        新结构不再需要 law_library_map 中间表——案例直接外键指向 law_version。
        """
        rows = self.conn.execute(
            "SELECT v.case_id, v.law_id, v.applied_version_id, "
            "lv.law_id AS mapped_law_id, lv.event_date "
            "FROM case_violation v LEFT JOIN law_version lv "
            "ON lv.id=v.applied_version_id"
        ).fetchall()
        self.assertGreater(len(rows), 0)
        for row in rows:
            with self.subTest(case=row["case_id"], law=row["law_id"]):
                self.assertTrue(row["mapped_law_id"],
                                f"缺少版本映射: {row['law_id']}/{row['applied_version_id']}")
                self.assertEqual(row["mapped_law_id"], row["law_id"])
                self.assertTrue(row["event_date"])

    def test_library_mapping_points_to_real_registry_nodes(self):
        """库内版本节点必须与 laws/registry.py 声明的事件一一对应。"""
        from laws.registry import REGISTRY
        specs = {spec.id: spec for spec in REGISTRY}
        rows = self.conn.execute(
            "SELECT id, law_id, event_date, event_type, version_label, has_full_text "
            "FROM law_version"
        ).fetchall()
        self.assertEqual(len(rows), sum(len(s.events) for s in REGISTRY))
        for row in rows:
            with self.subTest(law=row["law_id"], version=row["id"]):
                spec = specs.get(row["law_id"])
                self.assertIsNotNone(spec, f"法规库缺少 {row['law_id']}")
                dates = [e.date for e in spec.events]
                self.assertIn(row["event_date"], dates)
                event = next(e for e in spec.events if e.date == row["event_date"])
                self.assertEqual(row["event_type"], event.event_type)
                self.assertEqual(row["version_label"], event.label)
                # 有全文的节点才允许挂条文
                if row["has_full_text"]:
                    n = self.conn.execute(
                        "SELECT count(*) FROM law_article a "
                        "JOIN law_chapter c ON c.id=a.chapter_id WHERE c.version_id=?",
                        (row["id"],)).fetchone()[0]
                    self.assertGreater(n, 0)

    def test_case_detail_exposes_library_mapping(self):
        sys.path.insert(0, str(CASES))
        from query import CaseQuery
        store = CaseQuery(self.db)
        detail = store.case_detail("RCA02")
        for violation in detail["violations"]:
            self.assertTrue(violation["applied_version"])
            self.assertTrue(violation["applied_status"])
            self.assertTrue(violation["applied_event_date"])
        store.close()

    def test_dist_has_case_store_module(self):
        # 案例库只有一套：页面由 case_store.js 提供，展示 3NF 案例表的结构化案例。
        self.assertIn("按问题查库", self.dist)
        self.assertIn("localhost:8765", self.dist.replace("127.0.0.1", "localhost"))
        self.assertIn("③ 财务影响", self.dist)
        self.assertIn("案例主体", self.dist)
        self.assertNotIn("复核日志", self.dist)
        self.assertNotIn("__CASE_STORE_JS__", self.dist)

    def test_case_law_buttons_in_dist(self):
        for token in ("data-evolution", "data-open-law", "__lawLibraryOpen",
                      "当年触犯版本", "定性依据"):
            with self.subTest(token=token):
                self.assertIn(token, self.dist)

    def test_policy_module_is_removed(self):
        """内部制度库已下线：页面与接口都不应再有残留。"""
        for token in ("page-policies", "polQ", "内部制度库", "/api/policy/"):
            with self.subTest(token=token):
                self.assertNotIn(token, self.dist)

    def test_no_embedded_case_facts_in_template(self):
        template = (ROOT / "web" / "source" / "workbench.template.html").read_text(encoding="utf-8")
        self.assertNotIn("康美药业股份有限公司", template)
        self.assertNotIn("证监罚字[2002]10号", template)

    def test_demo_cases_are_removed(self):
        template = (ROOT / "web" / "source" / "workbench.template.html").read_text(encoding="utf-8")
        for token in ("本地演示数据", "脱敏示例案例", "caseList", "caseAdd", "caseQ", "pinHint"):
            with self.subTest(token=token):
                self.assertNotIn(token, template)
                self.assertNotIn(token, self.dist)

    def test_kb_and_exam_modules_are_removed(self):
        template = (ROOT / "web" / "source" / "workbench.template.html").read_text(encoding="utf-8")
        for text in (template, self.dist):
            for token in ('data-page="kb"', 'data-page="exam"', 'id="page-kb"',
                          'id="page-exam"', 'id="appData"', 'questions:', 'var QS=',
                          'examStats', 'kbList', '题库 · 每次'):
                with self.subTest(token=token):
                    self.assertNotIn(token, text)
        self.assertFalse((ROOT / "内审数据.json").exists())
        self.assertFalse((ROOT / "内审知识库.md").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
