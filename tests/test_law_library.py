"""法规库单元测试：校验源码、生成数据与交付页面的一致性。

运行：python -m unittest discover -s tests -v
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from laws.builder import DATA_PATH, DIST_PATH, build_laws, build_report  # noqa: E402
from laws.validator import ValidationError, validate_laws  # noqa: E402


class LawLibraryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.laws = build_laws(ROOT)
        cls.report = build_report(cls.laws)
        cls.generated = json.loads((ROOT / DATA_PATH).read_text(encoding="utf-8"))
        cls.dist = (ROOT / DIST_PATH).read_text(encoding="utf-8")

    def test_registry_has_audit_laws(self):
        self.assertEqual(self.report["laws"], 10)
        # 15 = 有全文的版本节点数（证券法 2014 年第三次修正版登记了生效日
        # 并复用 2005 年修订版全文，该次修正未改动本案引用的条款）
        self.assertEqual(self.report["versions"], 15)
        self.assertGreaterEqual(self.report["articles"], 788)
        self.assertEqual(
            set(self.report["categories"]),
            {"审计核心", "财政审计", "企业治理", "采购工程", "财税合规", "内部控制", "资本市场"},
        )

    def test_company_law_has_all_266_articles(self):
        company = next(law for law in self.laws if law.id == "L05")
        full = next(ev.full_text for ev in company.events if ev.full_text)
        self.assertEqual(len(full.chapters), 15)
        self.assertEqual(sum(len(ch.articles) for ch in full.chapters), 266)
        self.assertEqual(full.chapters[-1].articles[-1].no, "第二百六十六条")

    def test_events_are_reverse_chronological(self):
        for law in self.laws:
            dates = [ev.date for ev in law.events]
            self.assertEqual(dates, sorted(dates, reverse=True), law.id)

    def test_lifecycle_nodes_never_have_summary_sections(self):
        for law in self.generated:
            for event in law["events"]:
                full = event["full_text"]
                if full is None:
                    continue
                self.assertNotIn("sections", full)
                self.assertIn("chapters", full)
                self.assertTrue(full["chapters"])
                for chapter in full["chapters"]:
                    self.assertTrue(chapter["title"])
                    self.assertTrue(chapter["articles"])
                    for article in chapter["articles"]:
                        self.assertTrue(article["no"])
                        self.assertGreaterEqual(len(article["text"]), 10)

    def test_accounting_law_has_four_full_versions(self):
        accounting = next(law for law in self.generated if law["id"] == "L02")
        full_dates = [ev["date"] for ev in accounting["events"] if ev["full_text"]]
        self.assertEqual(full_dates, ["2024-07-01", "2017-11-04", "2000-07-01", "1993-12-29"])

    def test_securities_law_has_old_and_current_full_text(self):
        securities = next(law for law in self.laws if law.id == "L09")
        full = {ev.date: ev.full_text for ev in securities.events if ev.full_text}
        self.assertIn("2020-03-01", full)
        self.assertIn("2006-01-01", full)
        self.assertEqual(sum(len(ch.articles) for ch in full["2020-03-01"].chapters), 226)
        self.assertEqual(sum(len(ch.articles) for ch in full["2006-01-01"].chapters), 240)

    def test_generated_data_matches_build_output(self):
        rebuilt = [law.to_dict() for law in self.laws]
        self.assertEqual(rebuilt, self.generated)

    def test_dist_contains_generated_data_not_placeholder(self):
        self.assertNotIn("__LAWS_DATA__", self.dist)
        first_law = self.generated[0]
        self.assertIn(first_law["name"], self.dist)
        self.assertIn("lw-art", self.dist)

    def test_legacy_timeline_module_is_removed(self):
        for token in ("法规沿革", "timelineData", "page-timeline",
                      "tlJump", "openTlReg", "initTimeline", "sheetbar"):
            self.assertNotIn(token, self.dist, f"残留旧沿革模块标记: {token}")

    def test_validator_rejects_broken_sequence(self):
        from dataclasses import replace
        from laws.models import Article, Chapter, FullText, Law, LifeEvent

        law = self.laws[0]
        event = next(ev for ev in law.events if ev.full_text)
        full = event.full_text
        broken_chapters = [replace(ch) for ch in full.chapters]
        broken_chapters[0] = Chapter(
            title=full.chapters[0].title,
            articles=[Article(no="第三条", text="错误条号")],
        )
        broken = replace(full, chapters=broken_chapters)
        bad_law = replace(law, events=[replace(event, full_text=broken)])
        with self.assertRaises(ValidationError):
            validate_laws([bad_law])


if __name__ == "__main__":
    unittest.main()
