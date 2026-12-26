"""实验二·法规版本感知检索的单测（评分口径与对照臂）。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.archive import version_aware_eval as vae  # noqa: E402


class VersionAwareEvalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        vae._load_version_aliases()

    def test_tasks_file_valid(self):
        tasks = vae._load_tasks()
        self.assertEqual(len(tasks), 24)
        cats = {t["category"] for t in tasks}
        self.assertEqual(cats, {"V1", "V2", "V3", "V4"})
        for t in tasks:
            self.assertTrue(t["expect_applied_version"])
            self.assertTrue(t["expect_current_version"])
            self.assertTrue(t["expect_diff_points"])

    def test_gt_matches_database(self):
        """题库的版本字段必须与库里 case_violation 一致，不能手写错。"""
        tasks = vae._load_tasks()
        for t in tasks:
            v = vae._violation(t["case_id"], t["qualifying_law_id"])
            self.assertTrue(v, f"{t['id']} 找不到违规记录")
            self.assertEqual(t["expect_applied_version"], v["applied_version_id"], t["id"])
            self.assertEqual(t["expect_current_version"], v["current_version_id"], t["id"])

    def test_version_hit_id_and_chinese_label(self):
        self.assertTrue(vae._version_hit("L09@2006-01-01", "L09@2006-01-01"))
        self.assertTrue(vae._version_hit("L09@2006-01-01", "适用2005年第一次修订版施行"))
        self.assertFalse(vae._version_hit("L09@2006-01-01", "现行2019年第二次修订版施行"))

    def test_arm_b_beats_arm_a_on_version_exact(self):
        tasks = vae._load_tasks()
        a = vae.run_arm_a(tasks)
        b = vae.run_arm_b(tasks)
        sa = vae._summarize(a, "A")
        sb = vae._summarize(b, "B")
        self.assertGreater(sb["version_exact_rate"], sa["version_exact_rate"])
        self.assertEqual(sb["version_exact"], sb["total"])

    def test_mcnemar_pairing(self):
        a = [{"id": "1", "version_exact": False}, {"id": "2", "version_exact": True}]
        b = [{"id": "1", "version_exact": True}, {"id": "2", "version_exact": True}]
        st = vae._mcnemar(a, b)
        self.assertEqual(st["b"], 1)
        self.assertEqual(st["c"], 0)
        self.assertAlmostEqual(st["p"], 1.0)

    def test_report_written(self):
        p = ROOT / "experiments" / "results" / "version_aware_report.json"
        self.assertTrue(p.exists())
        d = json.loads(p.read_text(encoding="utf-8"))
        self.assertIn("A_no_version", d["arms"])
        self.assertIn("B_version_aware", d["arms"])
        self.assertIn("paired_test", d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
