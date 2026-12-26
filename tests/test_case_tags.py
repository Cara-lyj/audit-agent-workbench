"""案例属性标签测试：受控词表完整性 / 筛选 / 依据留痕 / Agent 归一。"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "cases"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 用独立别名加载 cases/query.py：不把 cases 目录塞进 sys.path，
# 否则 policies/query.py 里的 `seed` 重名解析到 cases/seed 而冲突。
_spec = importlib.util.spec_from_file_location("case_query_tags_test", CASES / "query.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
CaseQuery = _module.CaseQuery

from agent.ontology import Ontology  # noqa: E402
from db.config import db_path as _db_path  # noqa: E402


class CaseTagTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = CaseQuery(_db_path("internal"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def test_dimensions_and_values(self) -> None:
        dims = self.store.tag_dimensions()
        self.assertEqual(len(dims), 2)
        self.assertEqual([d["id"] for d in dims], ["region", "case_nature"])
        for dim in dims:
            self.assertTrue(dim["values"], f"{dim['id']} 没有受控值")
            self.assertTrue(dim["definition"])

    def test_every_case_has_required_tags_with_basis(self) -> None:
        cases = self.store.list_cases()
        self.assertGreaterEqual(len(cases), 20)
        # 语义维度走标签，必须每案齐全且有依据
        required = {"region", "case_nature"}
        for case in cases:
            tags = self.store.tags_for_case(case["id"])
            dims = {t["dimension"] for t in tags}
            self.assertTrue(required <= dims, f"{case['id']} 缺少维度：{required - dims}")
            for tag in tags:
                self.assertTrue(tag["basis"].strip(), f"{case['id']} 标签缺少依据")
                self.assertIn(tag["confidence"], ("高", "中", "低"))
                self.assertIn(tag["source"], ("llm_from_db", "llm_inferred"))
                self.assertTrue(tag["model"])

    def test_every_case_has_dim_fields(self) -> None:
        # 规则维度迁移为 case_record 字段，必须每案齐全
        cases = self.store.list_cases()
        for case in cases:
            for field in ("amount_scale", "era", "penalty_scale", "subject_types"):
                self.assertTrue(case[field].strip(),
                                f"{case['id']} 规则维度字段 {field} 为空")

    def test_filter_by_tag_value(self) -> None:
        gd = {c["id"] for c in self.store.cases_by_tag(value_id="REG_GD")}
        self.assertTrue({"RCA01", "RCA03"} <= gd)  # 原始两案 + 新增广东案例
        audit = {c["id"] for c in self.store.cases_by_tag(value_id="NAT_AUDIT")}
        self.assertTrue({"RCA03", "RCA04"} <= audit)
        fraud = {c["id"] for c in self.store.cases_by_tag(value_id="NAT_FRAUD")}
        self.assertIn("RCA02", fraud)
        self.assertEqual([], self.store.cases_by_tag(value_id="NOT_EXIST"))

    def test_list_cases_tag_filter(self) -> None:
        hits = self.store.list_cases(tag_dimension="region", tag_value="REG_GD")
        ids = {h["id"] for h in hits}
        self.assertTrue({"RCA01", "RCA03"} <= ids)
        self.assertTrue(all("tags" in h for h in hits))

    def test_case_detail_carries_tags_and_dim_fields(self) -> None:
        detail = self.store.case_detail("RCA01")
        self.assertTrue(detail["tags"])
        self.assertTrue(any(t["value"] == "资金占用" for t in detail["tags"]))
        # 规则维度已迁移为 case_record 字段
        self.assertEqual(detail["amount_scale"], "超大额")
        self.assertEqual(detail["era"], "2020年代")
        self.assertEqual(detail["penalty_scale"], "中罚")
        self.assertEqual(detail["subject_types"], "上市公司,自然人")

    def test_tag_summary_counts(self) -> None:
        summary = {v["value_id"]: v["case_count"] for v in self.store.tag_summary()}
        self.assertGreaterEqual(summary["REG_GD"], 2)
        self.assertGreaterEqual(summary["NAT_FRAUD"], 1)
        self.assertEqual(summary["REG_GD"], len(self.store.cases_by_tag(value_id="REG_GD")))

    def test_tag_aliases_normalize_to_controlled_values(self) -> None:
        onto = Ontology()
        self.assertEqual(onto.resolve_tags("审计失败案例"), ["NAT_AUDIT"])
        self.assertEqual(sorted(onto.resolve_tags("广东的财务造假案例")),
                         ["NAT_FRAUD", "REG_GD"])
        self.assertEqual(onto.resolve_tags("今天天气"), [])

    def test_longer_alias_suppresses_overlapping_short_alias(self) -> None:
        # 「信息披露违规」包含「违规」（经「信披违规」等长别名），长别名命中后
        # 其覆盖区间内的短别名必须跳过，否则同维度 AND 永远查不到案例。
        onto = Ontology()
        self.assertEqual(sorted(onto.resolve_tags("信息披露违规的财务造假案例")),
                         ["NAT_DISCLOSE", "NAT_FRAUD"])
        self.assertEqual(sorted(onto.resolve_tags("广东那边财务造假、还有资金占用的案例")),
                         ["NAT_FRAUD", "NAT_OCCUPY", "REG_GD"])

    def test_inferred_region_is_marked_for_review(self) -> None:
        tags = self.store.tags_for_case("RCA01")
        region = next(t for t in tags if t["dimension"] == "region")
        self.assertEqual(region["source"], "llm_inferred")
        self.assertEqual(region["confidence"], "中")
        self.assertIn("需人工复核", region["basis"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
