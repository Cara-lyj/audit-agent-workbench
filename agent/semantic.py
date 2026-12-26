"""按需语义检索（Observer 模式）。

借鉴 EvoOntology 的核心思想：本体/数据字典**不整份塞进 prompt**，
而是让 Agent 在生成 SQL 之前，按当前问题**按需检索**相关的表、字段与业务语义，
只把命中的那一小片作为上下文。这样上下文可控，且"查了哪些语义"对用户透明。

事实源全部来自真实库：
    - 表名 / 列 / 行数：通过 db.dialect 从真实库元数据实时读取（sql_catalog）
    - 中文用途：sql_catalog.TABLE_META（人工维护的说明）
    - 业务术语 → 表/列：SEMANTIC_ALIASES（本文件，可 grew）

检索结果是**提示**不是决策：真正执行仍走 sql_tool 的只读白名单执行器。
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.sql_catalog import TABLE_META  # noqa: E402
from db.config import connect_path, db_path  # noqa: E402
from db import dialect as _dialect  # noqa: E402

# 业务术语 → (表, 相关列)。命中时给该表/列加权，并把列纳入"相关列"。
# 只写真实存在的表/列；新增词表前请核对 PRAGMA。
SEMANTIC_ALIASES: Dict[str, List[tuple]] = {
    # 往期案例事实
    "虚增": [("case_record", "case_summary"), ("case_record", "scheme"),
             ("case_metric", "item"), ("case_metric", "variance")],
    "造假": [("case_record", "scheme"), ("case_record", "case_summary")],
    "手法": [("case_record", "scheme"), ("case_record", "case_summary")],
    "舞弊": [("case_record", "scheme"), ("case_record", "verdict")],
    "金额": [("case_metric", "variance"), ("case_metric", "reported"),
             ("case_sanction", "amount"), ("case_record", "amount_text")],
    "规模": [("case_record", "amount_scale"), ("case_record", "amount_text")],
    "罚款": [("case_sanction", "amount"), ("case_sanction", "action")],
    "被罚": [("case_sanction", "amount"), ("case_sanction", "subject")],
    "罚了": [("case_sanction", "amount"), ("case_sanction", "action")],
    "罚多少": [("case_sanction", "amount")],
    "处罚": [("case_sanction", "subject"), ("case_sanction", "action"),
             ("case_sanction", "legal_basis")],
    "没收": [("case_sanction", "amount"), ("case_sanction", "action")],
    "证据": [("case_evidence", "name"), ("case_evidence", "proves")],
    "定性": [("case_violation", "legal_finding"), ("case_violation", "conduct"),
             ("case_violation_article", "article_no")],
    "违规": [("case_violation", "conduct"), ("case_violation", "legal_finding")],
    "流水": [("case_transaction", "voucher_no"), ("case_transaction", "account"),
             ("case_transaction", "amount_yuan")],
    "凭证": [("case_transaction", "voucher_no"), ("case_transaction", "summary")],
    "主体": [("case_record", "party"), ("case_record", "violating_company"),
             ("case_sanction", "subject")],
    "年份": [("case_record", "decision_date"), ("case_record", "period")],
    "地区": [("case_record", "authority")],
    "标签": [("entity_tag", "value_id"), ("tag_value", "value")],
    # 法规沿革
    "版本": [("law_version", "version_label"), ("law_version", "event_date")],
    "沿革": [("law_version", "event_type"), ("law_version", "change_note")],
    "废止": [("law_version", "status"), ("law_version", "event_date")],
    "生效": [("law_version", "effective_on"), ("law_version", "status")],
    "条文": [("law_article", "article_no"), ("law_article", "article_text")],
    "证券法": [("law_registry", "name"), ("law_version", "law_id")],
    "会计法": [("law_registry", "name"), ("law_version", "law_id")],
    # 客户账 / 预算
    "预算": [("dwd_transaction", "biz_type"), ("dwd_transaction", "amount_yuan"),
             ("dwd_transaction", "period"), ("budget_item", "project_name"),
             ("budget_item", "amount_yuan"), ("budget_usage", "budget_no")],
    "超支": [("dwd_transaction", "biz_type"), ("dwd_transaction", "amount_yuan"),
             ("issue_log", "issue_type"), ("issue_log", "amount_yuan")],
    "报销": [("dwd_transaction", "biz_type"), ("dwd_transaction", "amount_yuan"),
             ("issue_log", "issue_type")],
    "科目": [("dwd_transaction", "account"), ("budget_item", "budget_account"),
             ("budget_usage", "expense_account")],
    "异常": [("dwd_transaction", "quality_flag"), ("dwd_transaction", "amount_yuan"),
             ("issue_log", "description")],
    # 预算三表与口径追溯（审计后复盘）
    "预算条目": [("budget_item", "id"), ("budget_item", "amount_yuan")],
    "部门": [("budget_usage", "use_dept"), ("budget_item", "owner_dept")],
    "使用明细": [("budget_usage", "voucher_no"), ("budget_usage", "entity_name")],
    "问题流水": [("issue_log", "id"), ("issue_log", "issue_type"),
                 ("issue_log", "applied_rule")],
    "口径": [("issue_log", "applied_rule"), ("issue_log", "current_rule"),
             ("issue_log", "rule_evolution"), ("budget_item", "rule_version"),
             ("budget_usage", "rule_version")],
    "复盘": [("issue_log", "applied_rule"), ("issue_log", "current_rule"),
             ("issue_log", "rule_evolution")],
    "当年适用": [("issue_log", "applied_rule")],
    "现行口径": [("issue_log", "current_rule")],
    "超预算": [("issue_log", "issue_type"), ("issue_log", "amount_yuan")],
    "跨科目": [("issue_log", "issue_type"), ("issue_log", "description")],
    "重复报销": [("issue_log", "issue_type"), ("issue_log", "amount_yuan")],
    "无预算支出": [("issue_log", "issue_type"), ("issue_log", "amount_yuan")],
    "出处": [("source_doc", "title"), ("source_doc", "url")],
    "原文": [("source_doc", "title"), ("law_article", "article_text")],
}

# 列名里天然带业务含义的词，直接命中即加权（避免为每个列写别名）
_GENERIC_HINTS = ("id", "no", "date", "name", "amount", "period", "status", "type")


@dataclass
class SemanticHit:
    """一次按需检索命中的表及其相关字段。"""
    name: str
    account: str
    use: str
    layer: str
    score: int
    matched_columns: List[str] = field(default_factory=list)
    why: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name, "account": self.account, "use": self.use,
            "layer": self.layer, "score": self.score,
            "matched_columns": self.matched_columns, "why": self.why,
        }


class SemanticIndex:
    """把真实库的 schema + 中文用途 + 业务别名组织成可按需查询的语义索引。"""

    def __init__(self) -> None:
        self._columns: Dict[str, List[str]] = {}
        self._conns: Dict[str, Any] = {}
        for name, meta in TABLE_META.items():
            acct = meta.get("account", "internal")
            if acct not in self._conns:
                try:
                    self._conns[acct] = connect_path(db_path(acct), readonly=True)
                except Exception:  # noqa: BLE001 - 库缺失时该表不参与检索
                    self._conns[acct] = None
            conn = self._conns[acct]
            if conn is None:
                continue
            dia = _dialect.from_connection(conn)
            if not dia.table_exists(conn, name):
                continue
            self._columns[name] = [c["name"] for c in dia.columns(conn, name)]

    def close(self) -> None:
        for conn in self._conns.values():
            if conn is not None:
                conn.close()

    def columns(self, table: str) -> List[str]:
        return list(self._columns.get(table, []))

    def resolve(self, question: str, top_k: int = 4) -> List[SemanticHit]:
        """按问题检索相关的表/字段；返回按相关度排序的 top_k 项。"""
        q = (question or "").strip()
        if not q:
            return []
        hits: List[SemanticHit] = []
        for name, meta in TABLE_META.items():
            cols = self._columns.get(name)
            if cols is None:
                continue
            score = 0
            reasons: List[str] = []
            matched_cols: List[str] = []

            # 1. 表名直接出现（如 "case_record"）
            if name.lower() in q.lower():
                score += 4
                reasons.append(f"表名 {name}")

            # 2. 中文用途的关键词命中（按标点/空格切词，2 字以上）
            use = meta.get("use", "")
            for token in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z_]{3,}", use):
                if token in q:
                    score += 2
                    reasons.append(f"用途「{token}」")

            # 3. 业务别名 → 表/列
            for term, pairs in SEMANTIC_ALIASES.items():
                if term not in q:
                    continue
                for tbl, col in pairs:
                    if tbl != name:
                        continue
                    score += 3
                    reasons.append(f"术语「{term}」")
                    if col in cols and col not in matched_cols:
                        matched_cols.append(col)

            # 4. 列名直接命中（排除泛化名单，避免 id 到处命中）
            for col in cols:
                if col in _GENERIC_HINTS:
                    continue
                if col.replace("_", "") in q.replace("_", "") or col in q:
                    score += 2
                    if col not in matched_cols:
                        matched_cols.append(col)
                    reasons.append(f"字段 {col}")

            if score > 0:
                layer = "客户库 DWD" if meta.get("account") == "client" else "内部库"
                hits.append(SemanticHit(
                    name=name, account=meta.get("account", "internal"),
                    use=use, layer=layer, score=score,
                    matched_columns=matched_cols[:8],
                    why="；".join(dict.fromkeys(reasons))[:120],
                ))

        hits.sort(key=lambda h: (-h.score, h.name))
        return hits[:top_k]

    def compact_hint(self, hits: List[SemanticHit]) -> str:
        """生成紧凑的 schema hint —— 给 LLM 的是命中片段，不是整份数据字典。"""
        if not hits:
            return "（未命中相关表；可查 SQL 文档页的数据字典）"
        lines = []
        for h in hits:
            cols = ", ".join(h.matched_columns) if h.matched_columns else "（未匹配到具体字段）"
            lines.append(f"- {h.name}｜{h.account}｜{h.use}｜相关列：{cols}")
        return "\n".join(lines)


def resolve_semantics(question: str, top_k: int = 4) -> Dict[str, Any]:
    """便捷入口：返回可序列化的按需语义检索结果（供 API / 前端展示）。"""
    idx = SemanticIndex()
    try:
        hits = idx.resolve(question, top_k)
        return {
            "question": question,
            "hits": [h.to_dict() for h in hits],
            "hint": idx.compact_hint(hits),
            "source": "真实库元数据 + 中文用途表 + 业务术语别名",
        }
    finally:
        idx.close()
