"""操作审计日志单测（临时文件，不碰真实日志）。"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import audit_log as al  # noqa: E402


def event(action="agent_ask", sid="s1", **kw):
    base = dict(ts=al.utc_now(), event_id=al.new_event_id(), session_id=sid,
                client_ip="127.0.0.1", action=action, endpoint="/api/agent/ask",
                status=200, duration_ms=12)
    base.update(kw)
    return al.AuditEvent(**base)


class AuditLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_read(self):
        al.append(event(question="康美药业？", cases=["RCA01"]), self.path)
        al.append(event(action="export_word", exported_file="报告.docx"), self.path)
        rows = al.read_all(self.path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["action"], "agent_ask")
        self.assertEqual(rows[1]["exported_file"], "报告.docx")

    def test_filter_and_limit(self):
        for i in range(5):
            al.append(event(sid="s1" if i < 3 else "s2"), self.path)
        self.assertEqual(len(al.read_all(self.path, session_id="s1")), 3)
        self.assertEqual(len(al.read_all(self.path, limit=2)), 2)

    def test_corrupt_line_tolerated(self):
        self.path.write_text(
            json.dumps(event().to_dict()) + "\n{bad json\n" +
            json.dumps(event(action="export_word").to_dict()) + "\n",
            encoding="utf-8")
        rows = al.read_all(self.path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["action"], "export_word")

    def test_summary(self):
        al.append(event(action="agent_ask"), self.path)
        al.append(event(action="agent_ask"), self.path)
        al.append(event(action="export_word"), self.path)
        s = al.summary(self.path)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["by_action"], {"agent_ask": 2, "export_word": 1})
        self.assertTrue(s["last_ts"])

    def test_concurrent_append(self):
        n = 40
        def worker(i):
            al.append(event(action="sql_run", detail=str(i)), self.path)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rows = al.read_all(self.path)
        self.assertEqual(len(rows), n)
        self.assertEqual(len({r["event_id"] for r in rows}), n)

    def test_missing_file(self):
        self.assertEqual(al.read_all(self.path), [])
        self.assertEqual(al.summary(self.path)["total"], 0)


if __name__ == "__main__":
    unittest.main()
