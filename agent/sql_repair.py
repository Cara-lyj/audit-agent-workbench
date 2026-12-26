"""SQL 报错自修复（人在回路，不静默改写）。

借鉴 DeepAnalyze 的"遇到报错会 debug 而不是盲目重试"，但按本项目的
「有界自主」约束收紧：

    1. 只诊断**语法/字段名/表名**这类可机械修复的错误；
       安全类拒绝（写操作、未登记表、多语句）**不提供"修复"**——那是绕过边界；
    2. 候选 SQL 用真实 PRAGMA schema 做列名/表名近似匹配生成，不靠臆测；
    3. 每个候选都实际用受限执行器跑一遍验证，**跑不通的不给出来**；
    4. 返回候选而非直接替换——用户点"应用并重跑"才生效，全程透明。

错误分类：
    - unknown_column：no such column: X → 找最相近的真实列名
    - unknown_table：no such table: X → 找白名单里最相近的表名
    - syntax：near "X": syntax error → 常见拼写/缺逗号/中文符号/缺引号
    - ambiguous：ambiguous column name → 提示加表别名
    - aggregate：misuse of aggregate → 提示补 GROUP BY
    - other：如实说明，不硬修
"""

from __future__ import annotations

import difflib
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.semantic import SemanticIndex  # noqa: E402
from agent.sql_tool import ALLOWED_TABLES, SqlResult, execute_sql  # noqa: E402
from db.config import connect  # noqa: E402

# 安全类错误特征：这些是边界拒绝，禁止生成"修复候选"来绕过。
_SECURITY_MARKERS = (
    "只允许 SELECT", "不允许一次执行多条", "被禁止的关键字",
    "查询了未登记的表", "SQL 为空", "SQL 过长",
)


@dataclass
class RepairCandidate:
    """一条经过验证的候选修正 SQL。"""
    sql: str
    why: str
    kind: str = "fix"

    def to_dict(self) -> Dict[str, Any]:
        return {"sql": self.sql, "why": self.why, "kind": self.kind}


@dataclass
class RepairResult:
    error: str
    category: str
    diagnosis: str
    candidates: List[RepairCandidate] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": self.error, "category": self.category,
            "diagnosis": self.diagnosis,
            "candidates": [c.to_dict() for c in self.candidates],
            "note": self.note,
        }


def _classify(error: str) -> tuple[str, str]:
    """把 SQLite / 执行器报错归到可处理的类别。"""
    e = error or ""
    if any(m in e for m in _SECURITY_MARKERS):
        return "security", "这是安全边界拒绝，不提供绕过方案。请按提示修改 SQL。"
    # SQLite 报 c.bad_col / 表.列名 两种形式；修复用最后一段列名，
    # 否则会把别名 c 当成"不存在的列"去找近似列，候选永远为空。
    m = re.search(r"no such column:\s*([\w`\"']+(?:\.[\w`\"']+)*)", e, re.I)
    if m:
        name = m.group(1).replace("`", "").replace('"', "").replace("'", "")
        return "unknown_column", name.split(".")[-1]
    m = re.search(r"no such table:\s*([\w`\"']+(?:\.[\w`\"']+)*)", e, re.I)
    if m:
        name = m.group(1).replace("`", "").replace('"', "").replace("'", "")
        return "unknown_table", name.split(".")[-1]
    if "ambiguous column name" in e.lower():
        return "ambiguous", "列名在多表同名，需要加表别名限定"
    if "misuse of aggregate" in e.lower():
        return "aggregate", "聚合函数与普通过滤混用，需要 GROUP BY + HAVING"
    if "syntax error" in e.lower() or "unrecognized token" in e.lower():
        m = re.search(r'near\s+"?([^"\']+?)"?\s*:\s*syntax', e, re.I)
        return "syntax", (m.group(1).strip() if m else "语法错误")
    m = re.search(r"no such function:\s*([\w`\"']+)", e, re.I)
    if m:
        return "unknown_function", m.group(1).replace("`", "").replace('"', "").replace("'", "")
    if "no such function" in e.lower():
        return "unknown_function", "用了 SQLite 不支持的函数"
    return "other", e[:120]


def _verify(sql: str, account: str) -> bool:
    """候选必须真的能在受限执行器里跑通，才交给用户。"""
    acct = account if account in ("internal", "client") else "internal"
    try:
        conn = connect(acct, readonly=True)
    except Exception:  # noqa: BLE001 - 库/驱动不可用时该候选不验证
        return False
    try:
        res: SqlResult = execute_sql(conn, sql)
        return res.ok
    finally:
        conn.close()


def repair_sql(sql: str, error: str, account: str = "internal",
               max_candidates: int = 3) -> RepairResult:
    """诊断报错并生成（经过验证的）候选修正 SQL。

    不修改原 SQL；候选都要过 check_sql + 实际执行，保证不破坏只读白名单。
    """
    category, detail = _classify(error)
    result = RepairResult(error=error, category=category, diagnosis=detail)

    if category == "security":
        result.note = "安全边界不可绕过：请改用白名单表、只读 SELECT，或去掉多语句。"
        return result
    if category in ("other", "ambiguous", "aggregate"):
        result.note = {
            "ambiguous": "手动给列加表别名，例如 c.title、s.amount。",
            "aggregate": "把聚合条件从 WHERE 移到 HAVING，并补 GROUP BY。",
            "other": "该错误无法机械修复，请按报错信息人工调整。",
        }[category]
        return result

    idx = SemanticIndex()
    try:
        candidates: List[RepairCandidate] = []
        seen = set()

        def add(candidate: str, why: str, kind: str = "fix") -> None:
            if candidate in seen or len(candidates) >= max_candidates:
                return
            if candidate.strip().lower() == (sql or "").strip().lower():
                return
            if _verify(candidate, account):
                seen.add(candidate)
                candidates.append(RepairCandidate(candidate, why, kind))

        if category == "unknown_column":
            bad = detail
            m_ref = re.search(r"no such column:\s*([\w`\"']+(?:\.[\w`\"']+)*)", error, re.I)
            full_ref = (m_ref.group(1).replace("`", "").replace('"', "")
                        .replace("'", "") if m_ref else bad)
            # 找出 SQL 里提到的表，从这些表的真实列里找最相近的。
            # 必须解析**表别名**：`FROM case_violation cv` 里的 cv 指代
            # case_violation，若只按裸表名匹配会漏掉它 —— 而模型生成的
            # SQL 几乎都带别名，漏掉就等于修复器永远找不到候选列。
            tables = _referenced_tables(sql)
            if not tables:
                tables = list(ALLOWED_TABLES)
            all_cols: List[str] = []
            for t in tables:
                for c in idx.columns(t):
                    if c not in all_cols:
                        all_cols.append(c)

            # 找出 SQL 里所有"不存在但与真实列近似"的字段。
            # 模型常同时写错同族字段（cv.applied_version 与 cv.current_version），
            # 只修一个仍然跑不通，候选会被 _verify 判掉。
            wrong_cols = _unknown_columns(sql, tables, all_cols)
            if not wrong_cols:
                wrong_cols = [bad]

            # 候选 1：带表别名的报错 —— 去掉别名前缀试一次
            if "." in full_ref:
                add(sql.replace(full_ref, bad),
                    f"字段 {full_ref} 不存在；改用 {bad}（已验证可执行）")

            # 候选 2：把所有错列**各自**映射到与其最接近的真实列
            cand_sql = sql
            for wrong in wrong_cols:
                tgt = _closest_column(wrong, all_cols)
                if not tgt:
                    continue
                cand_sql = re.sub(rf"\b{re.escape(wrong)}\b", tgt, cand_sql)
            if cand_sql != sql:
                add(cand_sql,
                    f"字段名 {'、'.join(wrong_cols)} 不存在；"
                    f"改用对应的真实字段（已验证可执行）")

            # 候选 3：兜底 —— 统一替换成同一个最相近的列
            near = difflib.get_close_matches(bad, all_cols,
                                             n=max_candidates + 1, cutoff=0.4)
            if "." in bad:
                near.append(bad.split(".")[-1])
            for cand_col in near:
                add(sql.replace(bad, cand_col),
                    f"字段名 {bad} 不存在；改用真实字段 {cand_col}（已验证可执行）")

        elif category == "unknown_table":
            bad = detail
            near = difflib.get_close_matches(bad, list(ALLOWED_TABLES),
                                             n=max_candidates + 1, cutoff=0.35)
            for cand_tbl in near:
                add(re.sub(rf"\b{re.escape(bad)}\b", cand_tbl, sql, flags=re.I),
                    f"表 {bad} 不在白名单/不存在；改用登记过的表 {cand_tbl}（已验证可执行）")

        elif category == "unknown_function":
            # 常见跨库函数 → SQLite 内置函数的机械替换（候选仍需实测可执行）
            fn = detail.upper()
            if fn in ("LEFT", "RIGHT", "SUBSTR", "SUBSTRING"):
                left_re = re.compile(
                    r"\bLEFT\s*\(\s*([^(),]+?)\s*,\s*(\d+)\s*\)", re.I)
                right_re = re.compile(
                    r"\bRIGHT\s*\(\s*([^(),]+?)\s*,\s*(\d+)\s*\)", re.I)
                if fn in ("LEFT", "SUBSTR", "SUBSTRING"):
                    add(left_re.sub(r"substr(\1, 1, \2)", sql),
                        "SQLite 不支持 LEFT/SUBSTRING；改用 substr(col, 1, n)（已验证可执行）")
                if fn in ("RIGHT", "SUBSTR", "SUBSTRING"):
                    add(right_re.sub(r"substr(\1, -\2)", sql),
                        "SQLite 不支持 RIGHT；改用 substr(col, -n)（已验证可执行）")
            if not candidates:
                result.note = (f"SQLite 不支持函数 {detail}；"
                               "请改用 SQLite 内置函数（如 substr、SUM、COUNT）。")
                return result

        elif category == "syntax":
            # 常见机械修复：中文标点 → 英文、补缺的右引号、去尾随逗号
            fixes = [
                (sql.replace("，", ", ").replace("（", "(").replace("）", ")"),
                 "把中文标点替换为英文标点"),
                (re.sub(r",\s*(FROM|WHERE|LIMIT|ORDER\s+BY|GROUP\s+BY)\b", r" \1",
                        sql, flags=re.I),
                 "去掉子句前的多余逗号"),
            ]
            for cand, why in fixes:
                add(cand, why + "（已验证可执行）")

        result.candidates = candidates
        result.note = ("候选均已通过只读白名单执行器验证；需你点『应用并重跑』才生效，"
                       "不会静默替换你的 SQL。") if candidates else \
                      "未能生成可执行的候选修正；请按诊断信息人工调整。"
    finally:
        idx.close()
    return result


# 与 sql_tool 保持同一套表名识别正则，避免重复定义漂移
_TABLE_REF_RE = re.compile(
    r"\b(?:from|join)\s+[\"'`\[]?([A-Za-z_][A-Za-z0-9_]*)[\"'`\]]?"
    r"(?:\s+(?:as\s+)?[\"'`\[]?([A-Za-z_][A-Za-z0-9_]*)[\"'`\]]?)?",
    re.IGNORECASE,
)

# JOIN/子查询等关键字后不应被当成别名
_NOT_ALIAS = {"on", "where", "group", "order", "limit", "join", "left",
              "right", "inner", "outer", "cross", "union", "and", "or",
              "having", "inner", "natural", "using", "as", "select", "from"}


def _referenced_tables(sql: str) -> List[str]:
    """解析 SQL 里引用的白名单表，**含表别名**。

    模型生成的 SQL 几乎总带别名（`FROM case_violation cv`），
    只按裸表名匹配会漏掉别名对应的表 —— 那样修复器就找不到该表的真实列，
    候选永远为空，repair 条件边形同虚设。

    返回保持出现顺序、去重后的白名单表名列表。
    """
    out: List[str] = []
    for m in _TABLE_REF_RE.finditer(sql or ""):
        table = m.group(1)
        alias = m.group(2)
        if alias and alias.lower() in _NOT_ALIAS:
            alias = None
        if table in ALLOWED_TABLES and table not in out:
            out.append(table)
        # 别名本身也可能是真实表名（`FROM case_record case_record`）
        if alias and alias in ALLOWED_TABLES and alias not in out:
            out.append(alias)
    return out


# SQL 里出现的"表.列"引用
_COL_REF_RE = re.compile(r"\b[A-Za-z_][\w]*\.([A-Za-z_][\w]*)\b")


def _unknown_columns(sql: str, tables: List[str],
                     all_cols: List[str]) -> List[str]:
    """找出 SQL 里引用了、但在这些表的真实列里不存在的字段名。

    只看 `表.列` 形式的引用（模型生成的 SQL 基本都带别名），
    排除 SQL 函数与关键字。对每个不存在的列，用相似度判断它是否
    "像是"某个真实列的笔误 —— 只有像的才纳入修复范围，避免误改
    真正不存在的字段。
    """
    real = set(all_cols)
    bad: List[str] = []
    for m in _COL_REF_RE.finditer(sql or ""):
        col = m.group(1)
        if col in real or col in bad:
            continue
        if col.lower() in _NOT_ALIAS or col.upper() in _SQL_WORDS:
            continue
        if _closest_column(col, all_cols):
            bad.append(col)
    return bad


_SQL_WORDS = {
    "SELECT", "FROM", "WHERE", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER",
    "ON", "GROUP", "BY", "ORDER", "LIMIT", "OFFSET", "AND", "OR", "NOT",
    "AS", "CASE", "WHEN", "THEN", "ELSE", "END", "COUNT", "SUM", "AVG",
    "MIN", "MAX", "DISTINCT", "IN", "LIKE", "BETWEEN", "IS", "NULL",
    "UNION", "ALL", "HAVING", "WITH", "EXISTS", "CAST", "COALESCE",
    "SUBSTR", "IFNULL", "ROWID",
}


def _closest_column(col: str, all_cols: List[str]) -> str:
    """找出与 col 最接近的真实列名（相似度阈值 0.5），找不到返回空串。"""
    if not col or not all_cols:
        return ""
    near = difflib.get_close_matches(col, all_cols, n=1, cutoff=0.5)
    return near[0] if near else ""
