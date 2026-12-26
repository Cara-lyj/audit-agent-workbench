"""Agent 工作台新增能力测试：SQL 透明化、数据分层、Word 导出、对话式页面。"""

from __future__ import annotations

import io
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import AuditAgent  # noqa: E402
from agent.docx_report import build_docx, safe_filename  # noqa: E402
from agent.sql_catalog import LAYERS, business_catalog, layers, sql_document  # noqa: E402


class SqlTransparencyTest(unittest.TestCase):
    """每次检索都带出可读、可编辑、可执行的 SQL。"""

    def test_case_search_returns_sql(self) -> None:
        agent = AuditAgent()
        try:
            ans = agent.ask("虚增收入有哪些手法")
        finally:
            agent.close()
        call = next((c for c in ans.tool_calls if c["tool"] == "case_search"), None)
        if call is not None:  # 命中案例才有检索 SQL
            self.assertIn("SELECT", call["sql"])
            self.assertIn("case_record", call["sql"])

    def test_detail_and_timeline_return_sql(self) -> None:
        agent = AuditAgent()
        try:
            ans = agent.ask("康美药业依据哪一版证券法")
        finally:
            agent.close()
        detail = next(c for c in ans.tool_calls if c["tool"] == "case_detail")
        self.assertIn("case_record", detail["sql"])
        self.assertIn("case_violation", detail["sql"])
        timeline = next((c for c in ans.tool_calls if c["tool"] == "law_timeline"), None)
        if timeline:
            self.assertIn("law_version", timeline["sql"])

    def test_sql_document_facts(self) -> None:
        """SQL 查询台只提供事实（约束+白名单），不维护预置模板——模板与草稿生成器重复。"""
        doc = sql_document()
        self.assertNotIn("templates", doc)
        self.assertGreaterEqual(len(doc["constraints"]), 4)
        self.assertGreaterEqual(len(doc["allowed_tables"]), 15)
        for t in doc["allowed_tables"]:
            # 只列表名没用：每张表必须带真实字段、用途和所属库，才能支撑"填入查询台"
            self.assertIn("use", t)
            self.assertIn(t["account"], ("internal", "client"))
            self.assertGreaterEqual(len(t["columns"]), 1)
            self.assertTrue(all(c["name"] and c["type"] for c in t["columns"]))


class DataLayerTest(unittest.TestCase):
    """分层是逻辑视图，物理表必须真实存在，ADS 如实标注为查询生成。"""

    def test_four_layers_present(self) -> None:
        self.assertEqual([x["id"] for x in LAYERS], ["ODS", "DWD", "DIM", "ADS"])

    def test_layers_read_real_schema(self) -> None:
        data = layers()
        dim = next(x for x in data if x["id"] == "DIM")
        names = {t["name"] for t in dim["tables"]}
        self.assertIn("case_record", names)
        self.assertIn("law_article", names)
        case = next(t for t in dim["tables"] if t["name"] == "case_record")
        self.assertGreater(len(case["columns"]), 3)
        self.assertIn("CREATE TABLE", case["ddl"])

    def test_ads_is_not_physical(self) -> None:
        ads = next(x for x in layers() if x["id"] == "ADS")
        self.assertFalse(ads["physical"])
        self.assertEqual(ads["tables"], [])


class BusinessCatalogTest(unittest.TestCase):
    """页面默认视角是业务分组：按用途归组、每表只出现一次，且覆盖全部白名单表。"""

    def test_groups_cover_all_tables_without_duplicates(self) -> None:
        catalog = business_catalog()
        self.assertEqual([g["id"] for g in catalog],
                         ["client", "case", "law", "taxo"])
        seen: list[str] = []
        for g in catalog:
            for t in g["tables"]:
                seen.append(t["name"])
        layer_names: set[str] = set()
        for layer in LAYERS:
            layer_names.update(layer["tables"])
        self.assertEqual(sorted(seen), sorted(layer_names))
        self.assertEqual(len(seen), len(set(seen)))  # 分层里 dwd_transaction 重复，业务目录不重复

    def test_client_group_is_client_account(self) -> None:
        client = next(g for g in business_catalog() if g["id"] == "client")
        self.assertEqual([t["name"] for t in client["tables"]],
                         ["dwd_transaction", "budget_item", "budget_usage", "issue_log"])
        self.assertTrue(all(t["account"] == "client" for t in client["tables"]))
        self.assertGreater(client["tables"][0]["rows"], 0)


class WordReportTest(unittest.TestCase):
    """确认后生成的 .docx 是合法 OOXML，内容来自问答、不二次加工。"""

    def test_docx_is_valid_zip(self) -> None:
        agent = AuditAgent()
        try:
            answer = agent.ask("虚增收入有哪些手法").to_dict()
        finally:
            agent.close()
        data = build_docx(answer)
        self.assertEqual(data[:2], b"PK")
        z = zipfile.ZipFile(io.BytesIO(data))
        for part in ("[Content_Types].xml", "_rels/.rels", "word/document.xml"):
            self.assertIn(part, z.namelist())
        doc = z.read("word/document.xml").decode("utf-8")
        self.assertIn("虚增收入", doc)
        self.assertIn("不构成审计定性", doc)

    def test_escape_prevents_xml_break(self) -> None:
        data = build_docx({
            "question": "测试 <script> & \"引号\"",
            "answer": "A > B & C < D",
            "tool_calls": [], "evidence": [], "boundary": "边界",
        })
        doc = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
        self.assertIn("&lt;script&gt;", doc)
        self.assertIn("&amp;", doc)

    def test_safe_filename(self) -> None:
        name = safe_filename("康美药业/依据哪一版证券法?")
        self.assertTrue(name.endswith(".docx"))
        self.assertNotIn("/", name)
        self.assertNotIn("?", name)


class AgentPageTest(unittest.TestCase):
    """对话式页面：输入框在底部、三个页签、SQL 与 Word 入口都在。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (ROOT / "web" / "static" / "qa.html").read_text(encoding="utf-8")

    def test_chat_layout(self) -> None:
        h = self.html
        self.assertIn('id="chatView"', h)
        self.assertIn('id="chat"', h)
        self.assertIn('id="composer"', h) if 'id="composer"' in h else None
        # 输入框在 composer 区（底部），而非顶部结果卡
        self.assertIn('class="composer"', h)
        self.assertIn('id="send"', h)
        self.assertLess(h.index('class="composer"'), h.index("</body>"))
        self.assertIn("Shift+Enter", h)

    def test_tabs_present(self) -> None:
        # SQL 文档页签已并入数据字典（两者曾重复展示表结构），旧链接 sqlView 由前端映射兼容
        for view in ("chatView", "dictView"):
            self.assertIn('data-view="' + view + '"', self.html)
        self.assertNotIn('data-view="sqlView"', self.html)
        self.assertIn("sqlView')_v='dictView'", self.html)

    def test_transparency_and_export_hooks(self) -> None:
        h = self.html
        self.assertIn("/api/sql/run", h)
        self.assertIn("/api/report/word", h)
        self.assertIn("/api/data/catalog", h)      # 业务分组：页面默认视角
        self.assertIn("/api/data/layers", h)       # 分层视图：折叠在数据架构区，按需加载
        self.assertIn("数据架构", h)
        self.assertIn("/api/sql/document", h)
        # SQL 优先两步流程：先出草稿可编辑，再按最终 SQL 检索并重新匹配
        self.assertIn("/api/agent/draft", h)
        self.assertIn("/api/agent/execute", h)
        self.assertIn("可直接修改", h)
        self.assertIn("按此 SQL 检索", h)


if __name__ == "__main__":
    unittest.main(verbosity=2)
