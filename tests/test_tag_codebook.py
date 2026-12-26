"""标注准则与受控词表的隔离测试。

全部使用临时 SQLite 文件，不碰真实 gold 库。
验证：准则可加载、prompt 带准则、词表单表可解析、标签精确匹配不误命中。
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cases.query import CaseQuery  # noqa: E402
from cases.tagger import build_prompt, load_codebook, load_vocab  # noqa: E402

SCHEMA = ROOT / "db" / "schemas" / "internal.sql"


class TagCodebookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "tag.db"
        conn = sqlite3.connect(self.db)
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO source_doc VALUES('S1','sample','D1','x','2020-01-01','','行政处罚决定','')")
        # 词表只有一张表：维度信息冗余在取值行上
        conn.execute(
            "INSERT INTO tag_value VALUES('AMT_LARGE','amount','涉案金额','阈值',"
            "'大额','10亿—100亿',0,'from_db',1)")
        conn.execute(
            "INSERT INTO tag_value VALUES('AMT_MEGA','amount','涉案金额','阈值',"
            "'超大额','≥100亿',0,'from_db',2)")
        for i, (cid, value) in enumerate((("C1", "AMT_LARGE"), ("C2", "AMT_MEGA")), 1):
            conn.execute(
                "INSERT INTO case_record(id,title,party,authority,decision_no,decision_date,period,"
                "audit_area,risk_level,case_summary,scheme,amount_text,source_id,verdict,derived_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, f"案例{i}", "某公司", "证监会", "D", "2020-01-01", "2018", "财务", "高",
                 "虚增收入", "虚构业务", "50亿元", "S1", "", "2026-01-01"))
            conn.execute(
                "INSERT INTO entity_tag VALUES('case',?,?,?,?,?,?,?,?)",
                (cid, "amount", value, "llm_from_db", "高", "测试", "test", "2026-01-01"))
        conn.commit()
        conn.close()
        self.q = CaseQuery(self.db)

    def tearDown(self) -> None:
        self.q.close()
        self.tmp.cleanup()

    def test_codebook_has_actionable_rules(self) -> None:
        nature = load_codebook("case_nature")
        region = load_codebook("region")
        for text in (nature, region):
            self.assertTrue(text)
            self.assertNotIn("<!-- CODEBOOK", text)
            self.assertIn("不打这个标签", text)
            self.assertIn("冲突时怎么选", text)
            self.assertIn("兜底", text)
        self.assertIn("RCA01", nature)
        self.assertIn("RCA20", region)

    def test_prompt_carries_codebook(self) -> None:
        vocab = load_vocab(self.q.conn)
        case = dict(self.q.conn.execute("SELECT * FROM case_record WHERE id='C1'").fetchone())
        prompt = build_prompt(case, "amount", vocab, codebook="测试准则：大额不含超大额")
        self.assertIn("AMT_MEGA", prompt)
        self.assertIn("测试准则：大额不含超大额", prompt)
        self.assertIn("只输出 JSON", prompt)

    def test_vocab_from_single_table(self) -> None:
        """词表只有 tag_value 一张表，维度从取值行分组还原。"""
        dims = self.q.tag_dimensions()
        self.assertEqual([d["id"] for d in dims], ["amount"])
        self.assertEqual(dims[0]["name"], "涉案金额")
        self.assertEqual([v["id"] for v in dims[0]["values"]], ["AMT_LARGE", "AMT_MEGA"])

    def test_tag_match_is_exact(self) -> None:
        """精确匹配：大额只命中 C1，不再因逗号串/模糊匹配误命中。"""
        self.assertEqual({h["id"] for h in self.q.cases_by_tag(value_id="AMT_LARGE")}, {"C1"})
        self.assertEqual({h["id"] for h in self.q.cases_by_tag(value_id="AMT_MEGA")}, {"C2"})
        self.assertEqual({c["id"] for c in self.q.list_cases(tag_value="AMT_LARGE")}, {"C1"})


if __name__ == "__main__":
    unittest.main()
