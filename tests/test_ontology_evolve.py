"""本体自进化模块测试：发现器能跑、候选合理、不自动改本体。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.config import db_path as _db_path  # noqa: E402
from experiments.archive.ontology_evolve import (discover_all, discover_case_terms,  # noqa: E402
                                          discover_subject_types,
                                          discover_tag_cooccurrence)
import sqlite3  # noqa: E402


class OntologyEvolveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.conn = sqlite3.connect(_db_path("internal"))
        cls.conn.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls) -> None:
        cls.conn.close()

    def test_case_term_discovery(self) -> None:
        items = discover_case_terms(self.conn)
        self.assertTrue(items, "应发现候选术语")
        terms = {c.term for c in items}
        # 已并入本体的词不应再作为候选（发现器要排除已有术语）
        from agent.ontology import Ontology
        existing = set()
        for t in Ontology().terms.values():
            existing.update(t.aliases)
        self.assertFalse(terms & existing, f"不应重复建议已有术语：{terms & existing}")
        # 候选不能是停用词
        self.assertNotIn("公司", terms)
        self.assertNotIn("万元", terms)
        # 库里的高频业务词应被发现（销售退回等尚未入本体）
        self.assertTrue(terms & {"销售退回", "财务报告审计", "审计执业质量"},
                        f"应发现库内高频词，实际：{sorted(terms)}")

    def test_candidate_carries_examples_and_suggestion(self) -> None:
        items = discover_case_terms(self.conn)
        c = items[0]
        self.assertGreaterEqual(c.count, 2)
        self.assertTrue(c.examples)
        self.assertTrue(c.suggestion)

    def test_tag_cooccurrence(self) -> None:
        items = discover_tag_cooccurrence(self.conn)
        self.assertTrue(items)
        # 财务造假与信息披露违规常共现
        pairs = {c.term for c in items}
        self.assertTrue(any("NAT_FRAUD" in p and "NAT_DISCLOSE" in p for p in pairs),
                        pairs)

    def test_subject_discovery(self) -> None:
        items = discover_subject_types(self.conn)
        # 已知主体类型不应再作为候选
        self.assertNotIn("事务所", {c.term for c in items})

    def test_discover_all_returns_three_kinds(self) -> None:
        res = discover_all()
        self.assertEqual(set(res), {"case_term", "tag_pair", "subject"})

    def test_evolution_does_not_modify_ontology(self) -> None:
        """发现器只出候选，绝不自动改本体——否则会造出无法追溯的术语。"""
        from agent.ontology import Ontology
        before = len(Ontology().terms)
        discover_all()
        self.assertEqual(len(Ontology().terms), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
