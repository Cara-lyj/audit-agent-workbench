"""配对门控测试：候选必须在回归集零退化且探针严格变好才晋升。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent.ontology as onto_mod  # noqa: E402
from agent import AuditAgent  # noqa: E402
from experiments.archive.ontology_evolve import Candidate  # noqa: E402
from experiments.archive import ontology_gate as gate  # noqa: E402


class GateDecisionTest(unittest.TestCase):
    def test_regression_must_not_degrade(self):
        ok, why = gate.decide(True, 33, 32, False, True)
        self.assertFalse(ok)
        self.assertIn("退化", why)

    def test_no_gain_over_baseline_rejected(self):
        ok, why = gate.decide(True, 33, 33, True, True)
        self.assertFalse(ok)
        self.assertIn("无增益", why)

    def test_probe_must_improve(self):
        ok, why = gate.decide(True, 33, 33, False, False)
        self.assertFalse(ok)
        self.assertIn("探针未通过", why)

    def test_junk_rejected_by_quality(self):
        ok, why = gate.decide(False, 33, 33, False, True)
        self.assertFalse(ok)
        self.assertIn("词面", why)

    def test_promote_when_no_regression_and_probe_gain(self):
        ok, why = gate.decide(True, 33, 33, False, True)
        self.assertTrue(ok)
        self.assertIn("零退化", why)


class TargetInferenceTest(unittest.TestCase):
    def test_junk_candidate_skipped(self):
        c = Candidate("万元并处罚款", "case_term", 2)
        target, why = gate.infer_target(c)
        self.assertIsNone(target)
        self.assertIn("碎片", why)

    def test_tag_pair_not_auto_promoted(self):
        c = Candidate("NAT_FRAUD × NAT_DISCLOSE", "tag_pair", 18)
        target, why = gate.infer_target(c)
        self.assertIsNone(target)
        self.assertIn("人工判定", why)

    def test_revenue_term_maps_to_case_facts(self):
        c = Candidate("销售退回", "case_term", 2)
        target, why = gate.infer_target(c)
        self.assertIsNotNone(target)
        self.assertEqual(target.term_id, "T_REVENUE")
        self.assertEqual(target.intent, "case_facts")
        self.assertIn("销售退回", target.probe)


class PatchIsolationTest(unittest.TestCase):
    def test_patch_applies_only_inside_context(self):
        target = gate.Target("T_REVENUE", "case_facts", "说说「销售退回」的具体情况")
        agent = AuditAgent()
        try:
            before = agent.ask(target.probe).intent
        finally:
            agent.close()
        with gate._patched_ontology(target, "销售退回"):
            agent = AuditAgent()
            try:
                during = agent.ask(target.probe).intent
            finally:
                agent.close()
        agent = AuditAgent()
        try:
            after = agent.ask(target.probe).intent
        finally:
            agent.close()
        self.assertNotEqual(before, "case_facts")
        self.assertEqual(during, "case_facts")
        self.assertEqual(after, before)   # 上下文退出后必须还原


class ApplyTest(unittest.TestCase):
    def test_apply_writes_provenanced_overlay(self):
        record = {
            "decision": "PROMOTE", "term": "测试术语", "target": "T_REVENUE",
            "reason": "测试", "baseline_passed": 33, "patched_passed": 33,
            "probe": "测试探针", "examples": ["RCA01"],
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "overlay.json"
            path.write_text(json.dumps({"terms": {}, "tag_aliases": {}}), encoding="utf-8")
            with mock.patch.object(onto_mod, "OVERLAY_PATH", path):
                gate.apply_promotion([record])
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["terms"]["T_REVENUE"], ["测试术语"])
                self.assertEqual(data["_provenance"]["测试术语"]["reason"], "测试")
                rev = next(t for t in onto_mod.effective_terms() if t.id == "T_REVENUE")
                self.assertIn("测试术语", rev.aliases)

    def test_reject_not_written(self):
        record = {"decision": "REJECT", "term": "垃圾词", "target": "T_REVENUE"}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "overlay.json"
            path.write_text(json.dumps({"terms": {}, "tag_aliases": {}}), encoding="utf-8")
            with mock.patch.object(onto_mod, "OVERLAY_PATH", path):
                gate.apply_promotion([record])
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["terms"], {})


class PairWiringTest(unittest.TestCase):
    def test_evaluate_pair_uses_same_probe_and_decides(self):
        c = Candidate("销售退回", "case_term", 2)

        def fake_run(target, term, patch):
            return {
                "regression": [{"id": "L01", "passed": True}],
                "probe": {"question": target.probe,
                          "passed": not patch,
                          "intent": "general" if patch else "case_facts"},
            }

        with mock.patch.object(gate, "_run_suite", side_effect=fake_run):
            r = gate.evaluate_pair(c)
        self.assertEqual(r["decision"], "REJECT")  # 基线已会路由 → 无增益
        self.assertEqual(r["baseline_probe"]["question"], r["probe"])


if __name__ == "__main__":
    unittest.main()
