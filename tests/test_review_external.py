"""复盘对照视图与外部审计署案例检索的单元测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.external import external_review  # noqa: E402
from agent.review import company_review, statute_contrast  # noqa: E402


class TestReviewContrast(unittest.TestCase):
    def test_empty_entity_is_isolated(self):
        d = company_review("")
        self.assertFalse(d["bound"])
        self.assertEqual(d["groups"], [])

    def test_company_groups_and_statutes(self):
        d = company_review("第一工程公司")
        self.assertTrue(d["bound"])
        # 2 家公司 × 4 年 × 4 类问题 → 本主体 16 条
        self.assertEqual(d["summary"]["issue_count"], 16)
        self.assertEqual(d["summary"]["type_count"], 4)
        self.assertEqual(d["summary"]["year_count"], 4)
        self.assertEqual([y["year"] for y in d["summary"]["years"]],
                         ["2022", "2023", "2024", "2025"])
        # 分组键是 (问题类型, 发生年度) → 4 类 × 4 年 = 16 组
        self.assertEqual(len(d["groups"]), 16)
        self.assertEqual(d["summary"]["group_count"], 16)
        for g in d["groups"]:
            self.assertTrue(g["year"])
            self.assertTrue(g["rule"]["applied"])
            self.assertTrue(g["rule"]["current"])
            self.assertTrue(g["statutes"])
            for st in g["statutes"]:
                self.assertIn("version_label", st["applied"])
                self.assertIn("version_label", st["current"])
                self.assertIn("same", st)

    def test_applied_rule_follows_group_year(self):
        """组内当年口径必须与该组发生年度一致，不能拿别的年份的版本来套。"""
        d = company_review("第一工程公司")
        for g in d["groups"]:
            self.assertTrue(g["rule"]["applied"].startswith(f"{g['year']}版"),
                            f"{g['issue_type']}/{g['year']}: {g['rule']['applied']}")
            self.assertTrue(g["rule"]["current"].startswith("2025版"),
                            f"{g['issue_type']}/{g['year']}: {g['rule']['current']}")

    def test_older_year_uses_older_statute_version(self):
        """2022 年的问题应当匹配到当年的法规版本，而不是现行版本。"""
        from db.config import connect
        d = company_review("第一工程公司")
        g22 = [g for g in d["groups"] if g["year"] == "2022" and g["issue_type"] == "跨科目列支"]
        self.assertTrue(g22)
        acct = next((s for s in g22[0]["statutes"] if s["law_id"] == "L02"), None)
        self.assertIsNotNone(acct)
        if not acct["same"]:
            self.assertNotEqual(acct["applied"]["version_label"],
                                acct["current"]["version_label"])

    def test_every_issue_is_recomputable_in_review_items(self):
        """复盘明细里应带上复算依据：凭证金额、核定额度、问题描述。"""
        d = company_review("第二工程公司")
        n = 0
        for g in d["groups"]:
            for it in g["items"]:
                n += 1
                self.assertTrue(it["voucher_no"])
                self.assertTrue(it["expense_account"])
                self.assertTrue(it["description"])
                self.assertIsNotNone(it["voucher_amount"])
        self.assertEqual(n, 16)

    def test_statute_contrast_detects_real_version_change(self):
        from db.config import connect
        conn = connect("internal", readonly=True)
        try:
            laws = statute_contrast(conn, "2017-06-01", "超预算使用")
        finally:
            conn.close()
        budget = next(x for x in laws if x["law_id"] == "L04")
        self.assertFalse(budget["same"])
        self.assertIn("2014", budget["applied"]["version_label"])
        self.assertIn("2018", budget["current"]["version_label"])

    def test_external_cases_are_audit_office_and_have_statutes(self):
        d = external_review("超预算使用", live=False)
        self.assertIn("审计署", d["source"])
        self.assertTrue(d["cases"])
        for c in d["cases"]:
            self.assertIn("audit.gov.cn", c["url"])
            self.assertTrue(c["quote"])
            self.assertTrue(c["statutes"])
            self.assertEqual(c["source_mode"], "已核验公开摘录")


if __name__ == "__main__":
    unittest.main()
