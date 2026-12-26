"""四步链路贯通单测：trace 留痕 → 编辑差异 → 报告可回溯。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import audit_log as al  # noqa: E402
from agent.docx_report import build_docx  # noqa: E402


def _event(action, ts, trace_id, **kw):
    base = dict(ts=ts, event_id=al.new_event_id(), session_id="s1",
                client_ip="127.0.0.1", action=action, endpoint="/api/test",
                status=200, duration_ms=1, trace_id=trace_id)
    base.update(kw)
    return al.AuditEvent(**base)


class TraceChainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_trace_returns_chain_in_time_order(self):
        for action, ts in [("agent_draft", "2026-01-01T00:00:01Z"),
                           ("agent_execute", "2026-01-01T00:00:02Z"),
                           ("export_word", "2026-01-01T00:00:03Z")]:
            al.append(_event(action, ts, "tr-1"), self.path)
        al.append(_event("agent_ask", "2026-01-01T00:00:00Z", "tr-2"), self.path)
        chain = al.trace("tr-1", self.path)
        self.assertEqual([e["action"] for e in chain],
                         ["agent_draft", "agent_execute", "export_word"])
        rows = al.read_all(self.path, trace_id="tr-2")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "agent_ask")

    def test_edit_note_when_where_changed(self):
        # 惰性导入避免 web.app 导入时触发服务初始化副作用
        from web.app import _sql_edit_note
        draft = "SELECT id FROM case_record WHERE risk_level='重大' LIMIT 20"
        edited = "SELECT id FROM case_record WHERE decision_no='X' LIMIT 20"
        note = _sql_edit_note(draft, edited)
        self.assertIn("WHERE", note)
        self.assertIn("已改", note)

    def test_edit_note_empty_when_unchanged(self):
        from web.app import _sql_edit_note
        sql = "SELECT id FROM case_record LIMIT 10"
        self.assertEqual(_sql_edit_note(sql, sql), "")
        self.assertEqual(_sql_edit_note("  SELECT  id\n FROM case_record LIMIT 10 ", sql), "")

    def test_docx_contains_draft_edit_caliber_and_trace(self):
        answer = {
            "question": "虚增收入的手法？",
            "sql": "SELECT id FROM case_record LIMIT 20",
            "draft_sql": "SELECT title FROM case_record LIMIT 20",
            "edit_note": "SQL 已被人工编辑",
            "semantics": [{
                "name": "case_record", "account": "internal",
                "use": "案例主表：主体、决定书、日期、摘要",
                "matched_columns": ["title", "decision_no"], "why": "表名 case_record",
            }],
            "audit_trace": [
                {"ts": "2026-01-01T00:00:01Z", "action": "agent_draft"},
                {"ts": "2026-01-01T00:00:02Z", "action": "agent_execute",
                 "edit_note": "SQL 已被人工编辑"},
            ],
            "trace_id": "tr-docx",
            "boundary": "本报告不构成审计定性。",
            "answer": "样本结论",
            "tool_calls": [], "evidence": [], "limitations": [],
        }
        data = build_docx(answer)
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as z:
            xml = z.read("word/document.xml").decode("utf-8")
        self.assertIn("草稿 SQL", xml)
        self.assertIn("人工编辑说明", xml)
        self.assertIn("口径依据", xml)
        self.assertIn("案例主表", xml)
        self.assertIn("操作轨迹", xml)
        self.assertIn("tr-docx", xml)


if __name__ == "__main__":
    unittest.main(verbosity=2)
