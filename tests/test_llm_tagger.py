"""LLM 打标流水线单测：词表约束、解析容错、gold 隔离、晋升不覆盖。

所有写操作都在内存库里做，不触碰内部库 db/audit_internal.db 的 175 条 gold。
提案只存内存，不再有 case_tag_proposal 表。
"""

from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cases.tagger import (DB_PATH, GOLD_SOURCES, ScriptedLLM,
                          TagPipeline, build_prompt, evaluate, load_vocab,
                          parse_response, promote, validate)


def memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE tag_value (id TEXT PRIMARY KEY, dimension TEXT,
                                dimension_name TEXT, dimension_definition TEXT,
                                value TEXT, definition TEXT, multi_value INTEGER,
                                source_kind TEXT, sort_no INTEGER);
        CREATE TABLE case_record (id TEXT PRIMARY KEY, title TEXT, party TEXT,
                                  case_summary TEXT, scheme TEXT);
        CREATE TABLE case_violation (case_id TEXT, legal_finding TEXT);
        CREATE TABLE entity_tag (target_type TEXT, target_id TEXT, dimension TEXT,
                                 value_id TEXT, source TEXT, confidence TEXT, basis TEXT,
                                 model TEXT, annotated_at TEXT,
                                 PRIMARY KEY (target_type, target_id, dimension, value_id));
    """)
    conn.executescript("""
        INSERT INTO tag_value VALUES
          ('NAT_FRAUD','case_nature','案件性质','依据案情认定','财务造假','虚增收入利润',1,'from_db',1),
          ('NAT_OCCUPY','case_nature','案件性质','依据案情认定','资金占用','关联方占用',1,'from_db',2),
          ('NAT_DISCLOSE','case_nature','案件性质','依据案情认定','信息披露违规','虚假记载',1,'from_db',3),
          ('REG_GD','region','所在地区','库内无字段','广东','广东',0,'inferred',1),
          ('REG_OTHER','region','所在地区','库内无字段','其他','其它',0,'inferred',2);
        INSERT INTO case_record VALUES
          ('C01','某药业虚增收入案','某药业股份有限公司',
           '系统性虚增营业收入，且未披露关联方非经营性资金占用','伪造银行对账单');
        INSERT INTO case_violation VALUES ('C01','构成信息披露违法行为');
        INSERT INTO entity_tag VALUES ('case','C01','case_nature','NAT_FRAUD','llm_from_db',
                                      '高','依据 case_summary','gold-model','2026-11-27');
        INSERT INTO entity_tag VALUES ('case','C01','region','REG_GD','llm_inferred',
                                      '中','需人工复核','gold-model','2026-11-27');
    """)
    conn.commit()
    return conn


class TaggerUnitTest(unittest.TestCase):
    def test_vocab_read_from_db_and_prompt_lists_all_legal_ids(self) -> None:
        real = sqlite3.connect(DB_PATH)
        vocab = load_vocab(real)
        self.assertIn("case_nature", vocab)
        self.assertEqual(len(vocab["case_nature"]["values"]), 6)
        self.assertTrue(len(vocab["region"]["values"]) >= 4)
        row = real.execute("SELECT * FROM case_record WHERE id='RCA01'").fetchone()
        prompt = build_prompt(row, "case_nature", vocab)
        for v in vocab["case_nature"]["values"]:
            self.assertIn(v["id"], prompt)
        real.close()

    def test_parse_response_tolerates_fence_and_bad_json(self) -> None:
        ids, basis = parse_response('```json\n{"value_ids":["NAT_FRAUD"],"basis":"有据"}\n```')
        self.assertEqual(ids, ["NAT_FRAUD"])
        self.assertEqual(basis, "有据")
        self.assertEqual(parse_response("模型拒绝回答"), ([], ""))
        self.assertEqual(parse_response('{"value_ids":"NAT_FRAUD"}')[0], ["NAT_FRAUD"])

    def test_validate_rejects_out_of_vocab_and_truncates_single_value(self) -> None:
        conn = memory_db()
        vocab = load_vocab(conn)
        accepted, rejected = validate(["NAT_FRAUD", "REG_SH", "NAT_FRAUD"],
                                      "case_nature", vocab)
        self.assertEqual(accepted, ["NAT_FRAUD"])
        self.assertIn("REG_SH", rejected)
        accepted, rejected = validate(["REG_GD", "REG_OTHER"], "region", vocab)
        self.assertEqual(accepted, ["REG_GD"])
        self.assertEqual(rejected, ["REG_OTHER"])
        conn.close()


class TaggerPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = memory_db()
        self.gold_before = [tuple(r) for r in self.conn.execute(
            "SELECT * FROM entity_tag ORDER BY 1,2,3").fetchall()]

    def tearDown(self) -> None:
        self.conn.close()

    def test_pipeline_keeps_proposals_in_memory_and_never_touches_gold(self) -> None:
        outputs = {
            ("C01", "case_nature"): '{"value_ids":["NAT_FRAUD","NAT_DISCLOSE","REG_SH"],'
                                    '"basis":"案情关键词"}',
            ("C01", "region"): '{"value_ids":["REG_GD"],"basis":"名称推断"}',
        }
        pipeline = TagPipeline(self.conn, ScriptedLLM(outputs))
        stat = pipeline.run(["C01"])
        self.assertEqual(stat["calls"], 2)
        self.assertEqual(stat["rejected"], 1)  # REG_SH 越界
        # gold 表一行都没被改动
        self.assertEqual([tuple(r) for r in self.conn.execute(
            "SELECT * FROM entity_tag ORDER BY 1,2,3").fetchall()], self.gold_before)
        accepted = [(p["dimension"], p["value_id"], p["accepted"])
                    for p in pipeline.proposals if p["accepted"] == 1]
        self.assertIn(("case_nature", "NAT_DISCLOSE", 1), accepted)
        self.assertIn(("region", "REG_GD", 1), accepted)
        nature = next(p for p in pipeline.proposals if p["dimension"] == "case_nature")
        self.assertIn("REG_SH", nature["rejected"])

    def test_evaluate_excludes_llm_api_rows_from_gold(self) -> None:
        # 一条伪装成 gold 的模型产出，评测时必须被排除
        self.conn.execute(
            "INSERT INTO entity_tag VALUES ('case','C01','case_nature','NAT_OCCUPY','llm_api',"
            "'中','模型自评','m','2026-11-27')")
        proposals = [
            {"case_id": "C01", "dimension": "case_nature", "value_id": "NAT_FRAUD",
             "accepted": 1},
            {"case_id": "C01", "dimension": "region", "value_id": "REG_GD",
             "accepted": 1},
        ]
        report = evaluate(self.conn, proposals)
        self.assertEqual(report["dimensions"]["case_nature"]["fp"], 0)
        self.assertEqual(report["dimensions"]["case_nature"]["fn"], 0)
        self.assertEqual(report["dimensions"]["case_nature"]["f1"], 1.0)
        self.assertEqual(report["overall"]["f1"], 1.0)

    def test_promote_adds_only_and_never_overwrites_gold(self) -> None:
        proposals = [
            {"case_id": "C01", "dimension": "case_nature", "value_id": "NAT_DISCLOSE",
             "confidence": "中", "basis": "模型依据", "model": "llm-x", "accepted": 1},
            # 与已有 gold 完全相同的组合，晋升不能改写 gold 的 basis/model
            {"case_id": "C01", "dimension": "region", "value_id": "REG_GD",
             "confidence": "中", "basis": "模型依据", "model": "llm-x", "accepted": 1},
        ]
        added = promote(self.conn, proposals, "case_nature", 0.95)
        self.assertEqual(added, 1)
        gold = self.conn.execute(
            "SELECT basis,model FROM entity_tag WHERE target_id='C01' "
            "AND dimension='case_nature' AND value_id='NAT_FRAUD'").fetchone()
        self.assertEqual(tuple(gold), ("依据 case_summary", "gold-model"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM entity_tag").fetchone()[0], 3)
        new = self.conn.execute(
            "SELECT source,model FROM entity_tag WHERE value_id='NAT_DISCLOSE'").fetchone()
        self.assertEqual(tuple(new), ("llm_api", "llm-x"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
