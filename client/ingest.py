#!/usr/bin/env python3
"""甲方数据接入：把一批 JSON 记录清洗后直接写入 DWD（单层）。

用法：
    from client.ingest import ingest

    report = ingest(
        db_path="db/audit_client.db",
        batch_id="CLIENT-A-2026Q1",
        source_system="用友-U8",
        source_name="凭证明细_2026Q1.json",
        rows=[{"公司": "某某科技", "期间": "2026-03", "金额": "1,234.56", ...}],
    )

设计原则：
    - 原始行全文保留在 extra_json._raw，一字不改，可追溯；
    - DWD 字段映射由 FIELD_MAP 显式定义，不在代码里散落；
    - 金额统一转“元”数值，无法解析的记录保留并打质量标记；
    - 批次来源（批次号/系统/文件名）冗余在每一行上，不设批次表；
    - 全部参数化 SQL；失败批次可整批回滚，不产生半截数据。
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List

from db.config import connect_path as _connect

# 甲方常见字段 → DWD 标准字段。甲方字段名不同时，改这张表即可，不动清洗逻辑。
FIELD_MAP: Dict[str, tuple] = {
    "entity_name": ("公司", "公司名称", "被审计单位", "entity_name", "company"),
    "entity_code": ("统一社会信用代码", "纳税人识别号", "entity_code", "credit_code"),
    "period": ("期间", "会计期间", "period", "acct_period"),
    "biz_date": ("业务日期", "发生日期", "日期", "biz_date", "date"),
    "account": ("科目", "会计科目", "account", "subject"),
    "amount_yuan": ("金额", "发生额", "金额（元）", "amount", "amount_yuan"),
    "biz_type": ("业务类型", "凭证类型", "biz_type", "voucher_type"),
    "counterparty": ("对方单位", "交易对手", "counterparty"),
    "voucher_no": ("凭证号", "凭证编号", "voucher_no", "voucher"),
}

AMOUNT_CLEAN_RE = re.compile(r"[,，\s¥￥元]")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def pick(row: Dict[str, Any], standard: str) -> str:
    """按 FIELD_MAP 从原始行取第一个非空值，返回字符串。"""
    for key in FIELD_MAP.get(standard, ()):
        if key in row and row[key] not in (None, ""):
            return str(row[key]).strip()
    return ""


def parse_amount(raw: str) -> float | None:
    """把金额文本转成元数值；支持千分位、货币符号、括号负数。失败返回 None。"""
    if not raw:
        return None
    text = AMOUNT_CLEAN_RE.sub("", raw)
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        value = float(text)
    except ValueError:
        return None
    return -value if negative else value


def normalize_period(raw: str) -> str:
    """期间统一成 YYYY-MM；已是该格式则原样返回。"""
    m = re.match(r"^(\d{4})[-/年.]?(\d{1,2})", raw.strip())
    if not m:
        return ""
    month = int(m.group(2))
    return f"{m.group(1)}-{month:02d}" if 1 <= month <= 12 else ""


def normalize_date(raw: str) -> str:
    """日期统一成 YYYY-MM-DD；无法识别返回空串。"""
    m = re.match(r"^(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", raw.strip())
    if not m:
        return ""
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def row_id(batch_id: str, row_no: int) -> str:
    return f"{batch_id}-R{row_no:05d}"


def ingest(db_path: str | Path, batch_id: str, source_system: str, source_name: str,
           rows: Iterable[Dict[str, Any]], note: str = "") -> Dict[str, Any]:
    """接入一批数据：清洗后直接写 DWD。整批事务，失败全回滚。"""
    rows = list(rows)
    landed_at = now_iso()
    conn = _connect(db_path, readonly=False)
    try:
        conn.execute("BEGIN")
        if conn.execute("SELECT 1 FROM dwd_transaction WHERE batch_id=? LIMIT 1",
                        (batch_id,)).fetchone():
            raise ValueError(f"批次已存在，拒绝重复接入: {batch_id}")

        ok = 0
        amount_missing = 0
        field_missing = 0
        for idx, raw in enumerate(rows, 1):
            rid = row_id(batch_id, idx)

            entity = pick(raw, "entity_name")
            amount_raw = pick(raw, "amount_yuan")
            amount = parse_amount(amount_raw)
            quality = "ok"
            if not entity:
                quality = "field_missing"
                field_missing += 1
            elif amount is None:
                quality = "amount_missing"
                amount_missing += 1
            else:
                ok += 1

            used = set()
            for keys in FIELD_MAP.values():
                used.update(keys)
            extra = {k: v for k, v in raw.items() if k not in used}
            extra["_raw"] = raw  # 原始行全文，一字不改
            if note:
                extra["_note"] = note

            conn.execute(
                "INSERT INTO dwd_transaction(id,batch_id,source_system,source_name,"
                "entity_name,entity_code,period,biz_date,account,amount_yuan,amount_raw,"
                "biz_type,counterparty,voucher_no,extra_json,quality_flag,cleaned_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"D-{rid}", batch_id, source_system, source_name, entity,
                 pick(raw, "entity_code"),
                 normalize_period(pick(raw, "period")), normalize_date(pick(raw, "biz_date")),
                 pick(raw, "account"), amount, amount_raw, pick(raw, "biz_type"),
                 pick(raw, "counterparty"), pick(raw, "voucher_no"),
                 json.dumps(extra, ensure_ascii=False, sort_keys=True), quality, landed_at))

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "batch_id": batch_id,
        "total": len(rows),
        "ok": ok,
        "amount_missing": amount_missing,
        "field_missing": field_missing,
    }


def ingest_json_file(db_path: str | Path, batch_id: str, source_system: str,
                     path: str | Path, note: str = "") -> Dict[str, Any]:
    """从 JSON 文件接入：文件内容应为记录数组。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("甲方数据 JSON 顶层必须是记录数组")
    return ingest(db_path, batch_id, source_system, Path(path).name, data, note)
