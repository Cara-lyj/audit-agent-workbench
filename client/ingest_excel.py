#!/usr/bin/env python3
"""把甲方三张业务 Excel 接入客户库（budget_item / budget_usage / issue_log）。

用法：
    from client.ingest_excel import ingest_excel_dir

    report = ingest_excel_dir("db/audit_client.db", "测试数据/")

特性：
    - 仅用 Python 标准库解析 .xlsx（zipfile + xml.etree），不依赖 openpyxl；
    - 第 1 行为示例说明、第 2 行表头、第 3 行起为数据；
    - 金额统一转元数值、Excel 日期序列号转 YYYY-MM-DD；
    - 原始 Excel 行全文保存在 raw_json，可回溯；
    - 按 batch_id 幂等校验，整批事务，失败全回滚。
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from client.ingest import normalize_period, now_iso, parse_amount  # noqa: E402
from db.config import connect_path as _connect, db_path as _db_path

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
_CELL_RE = re.compile(r"^([A-Z]+)([0-9]+)$")
_EXCEL_EPOCH = date(1899, 12, 30)  # Excel 1900 日期系统的实际基准（含闰年 bug 补偿）

# 中文表头 → 物理表列名（字段映射集中在此，不在解析逻辑里散落）
COLS_BUDGET_ITEM: Dict[str, str] = {
    "预算编号": "id", "预算归属单位": "entity_name", "预算项目名称": "project_name",
    "归口部门": "owner_dept",
    "预算科目": "budget_account", "预算年度": "budget_year", "预算期间": "budget_period",
    "预算金额（元）": "amount_yuan", "资金来源": "fund_source", "下达日期": "approve_date",
    "适用口径版本": "rule_version", "状态": "status", "备注": "remark",
}
COLS_BUDGET_USAGE: Dict[str, str] = {
    "凭证号": "id", "凭证号_": "voucher_no", "记账日期": "biz_date", "会计期间": "period",
    "预算编号": "budget_no", "使用单位": "entity_name", "使用部门": "use_dept",
    "费用科目": "expense_account", "摘要/用途": "purpose", "金额（元）": "amount_yuan",
    "交易对手": "counterparty", "经办人": "handler", "审批人": "approver",
    "单据类型": "doc_type", "适用口径版本": "rule_version", "备注": "remark",
}
COLS_ISSUE_LOG: Dict[str, str] = {
    "问题编号": "id", "检查期间": "period", "问题类型": "issue_type",
    "涉及单位": "entity_name", "涉及凭证号": "voucher_no", "预算编号": "budget_no",
    "问题金额（元）": "amount_yuan", "问题描述": "description",
    "当年适用口径": "applied_rule", "现行口径": "current_rule",
    "口径演变": "rule_evolution", "处理状态": "status",
}

# 文件 → (目标表, 字段映射, 来源系统, entity_name 默认策略)
EXCEL_KINDS: Dict[str, Tuple[str, Dict[str, str], str, str]] = {
    "预算条目": ("budget_item", COLS_BUDGET_ITEM, "预算管理系统", "public"),
    "预算使用明细": ("budget_usage", COLS_BUDGET_USAGE, "财务核算系统", "row"),
    "问题流水": ("issue_log", COLS_ISSUE_LOG, "审计复盘台账", "row"),
}

_SQL_INSERT: Dict[str, str] = {
    "budget_item": (
        "INSERT INTO budget_item(id,batch_id,source_name,entity_name,project_name,"
        "owner_dept,budget_account,budget_year,budget_period,amount_yuan,fund_source,"
        "approve_date,rule_version,status,remark,raw_json,cleaned_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    ),
    "budget_usage": (
        "INSERT INTO budget_usage(id,batch_id,source_name,entity_name,voucher_no,"
        "biz_date,period,budget_no,use_dept,expense_account,purpose,amount_yuan,"
        "counterparty,handler,approver,doc_type,rule_version,remark,raw_json,cleaned_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    ),
    "issue_log": (
        "INSERT INTO issue_log(id,batch_id,source_name,entity_name,period,issue_type,"
        "voucher_no,budget_no,amount_yuan,description,applied_rule,current_rule,"
        "rule_evolution,status,raw_json,cleaned_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    ),
}

_TEXT_COLS: Dict[str, Tuple[str, ...]] = {
    "budget_item": ("id", "entity_name", "project_name", "owner_dept", "budget_account",
                    "budget_year", "budget_period", "fund_source", "approve_date",
                    "rule_version", "status", "remark"),
    "budget_usage": ("id", "entity_name", "voucher_no", "biz_date", "period", "budget_no",
                     "use_dept", "expense_account", "purpose", "counterparty", "handler",
                     "approver", "doc_type", "rule_version", "remark"),
    "issue_log": ("id", "entity_name", "period", "issue_type", "voucher_no", "budget_no",
                  "description", "applied_rule", "current_rule", "rule_evolution", "status"),
}


def _col_index(ref: str) -> int:
    """Excel 单元格引用转 0-based 列号，如 AB12 -> 27。"""
    m = _CELL_RE.match(ref or "")
    if not m:
        return -1
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def excel_date(raw: Any) -> str:
    """把 Excel 日期序列号或文本转成 YYYY-MM-DD；无法识别返回空串。"""
    if raw is None or raw == "":
        return ""
    text = str(raw).strip()
    if text.isdigit():
        num = float(text)
        if 1 <= num <= 80000:
            return (_EXCEL_EPOCH + timedelta(days=int(num))).isoformat()
    if isinstance(raw, (int, float)) and 1 <= float(raw) <= 80000:
        return (_EXCEL_EPOCH + timedelta(days=int(float(raw)))).isoformat()
    m = re.match(r"^(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return ""


def read_xlsx(path: str | Path) -> Dict[str, List[Dict[str, Any]]]:
    """读取示例数据格式 xlsx：第 1 行说明、第 2 行表头、第 3 行起数据。"""
    with zipfile.ZipFile(path) as z:
        shared: List[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.findall(".//m:t", _NS))
                      for si in root.findall("m:si", _NS)]
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rid_map = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels}
        out: Dict[str, List[Dict[str, Any]]] = {}
        for sh in wb.findall("m:sheets/m:sheet", _NS):
            name = sh.attrib["name"]
            rid = sh.attrib[f"{{{_NS['r']}}}id"]
            target = rid_map[rid].lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            sheet = ET.fromstring(z.read(target))
            rows: Dict[int, Dict[int, Any]] = {}
            for c in sheet.findall("m:sheetData/m:row/m:c", _NS):
                ref = c.attrib.get("r", "")
                m = _CELL_RE.match(ref)
                if not m:
                    continue
                row_no, col_no = int(m.group(2)), _col_index(ref)
                ctype = c.attrib.get("t", "")
                if ctype == "inlineStr":
                    val = "".join(t.text or "" for t in c.findall(".//m:t", _NS))
                else:
                    v = c.find("m:v", _NS)
                    if v is None or v.text is None:
                        continue
                    val = shared[int(v.text)] if ctype == "s" else v.text
                    if ctype not in ("s", "str", "b", "e"):
                        try:
                            f = float(val)
                            val = int(f) if f.is_integer() else f
                        except ValueError:
                            pass
                rows.setdefault(row_no, {})[col_no] = val
            if not rows:
                out[name] = []
                continue
            header_row = rows.get(2, {})
            headers = {idx: str(val).strip() for idx, val in header_row.items()
                       if str(val).strip()}
            records = []
            for row_no in sorted(r for r in rows if r >= 3):
                cells = rows[row_no]
                if not any(str(v).strip() for v in cells.values()):
                    continue
                records.append({headers.get(idx, f"列{idx + 1}"): val
                                for idx, val in cells.items() if idx in headers})
            out[name] = records
        return out


def _map_row(raw: Dict[str, Any], table: str, cols: Dict[str, str],
             batch_id: str, source_name: str, sheet_name: str,
             cleaned_at: str) -> Tuple[Any, ...]:
    mapped: Dict[str, Any] = {}
    for cn, col in cols.items():
        if cn in raw and raw[cn] not in (None, ""):
            mapped[col] = str(raw[cn]).strip()
    # 凭证号列在预算使用明细里同时是主键 id 与业务凭证号
    if table == "budget_usage":
        mapped["voucher_no"] = mapped.get("id", "")
    if table == "issue_log" and not mapped.get("issue_type"):
        mapped["issue_type"] = sheet_name

    for col in _TEXT_COLS[table]:
        mapped.setdefault(col, "")
    mapped["id"] = mapped.get("id", "")
    mapped["batch_id"] = batch_id
    mapped["source_name"] = f"{source_name}#{sheet_name}"
    mapped["raw_json"] = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    mapped["cleaned_at"] = cleaned_at

    amount_col = "amount_yuan"
    if table == "budget_item":
        mapped["amount_yuan"] = parse_amount(
            next((str(v) for k, v in raw.items() if "预算金额" in k), ""))
    elif table == "budget_usage":
        mapped["amount_yuan"] = parse_amount(
            next((str(v) for k, v in raw.items() if k == "金额（元）"), ""))
    else:
        mapped["amount_yuan"] = parse_amount(
            next((str(v) for k, v in raw.items() if "问题金额" in k), ""))

    if table == "budget_item":
        # entity_name 来自 Excel「预算归属单位」列：每条预算下达给哪家公司，
        # 就归哪家公司所有，不再是全局公共盘子。
        mapped["approve_date"] = excel_date(mapped.get("approve_date"))
    elif table == "budget_usage":
        mapped["biz_date"] = excel_date(mapped.get("biz_date"))
        mapped["period"] = normalize_period(mapped.get("period"))
    else:
        mapped["period"] = normalize_period(mapped.get("period"))

    cols_order = {
        "budget_item": ("id", "batch_id", "source_name", "entity_name", "project_name",
                        "owner_dept", "budget_account", "budget_year", "budget_period",
                        "amount_yuan", "fund_source", "approve_date", "rule_version",
                        "status", "remark", "raw_json", "cleaned_at"),
        "budget_usage": ("id", "batch_id", "source_name", "entity_name", "voucher_no",
                         "biz_date", "period", "budget_no", "use_dept", "expense_account",
                         "purpose", "amount_yuan", "counterparty", "handler", "approver",
                         "doc_type", "rule_version", "remark", "raw_json", "cleaned_at"),
        "issue_log": ("id", "batch_id", "source_name", "entity_name", "period",
                      "issue_type", "voucher_no", "budget_no", "amount_yuan",
                      "description", "applied_rule", "current_rule", "rule_evolution",
                      "status", "raw_json", "cleaned_at"),
    }[table]
    return tuple(mapped.get(c) for c in cols_order)


def ingest_excel_file(db_path: str | Path, kind: str, path: str | Path,
                      batch_id: str, note: str = "") -> Dict[str, Any]:
    """把一个 Excel 文件接入对应表；多 sheet 文件（问题流水）逐 sheet 写入。"""
    if kind not in EXCEL_KINDS:
        raise KeyError(f"未登记的 Excel 类型：{kind}（可用：{'、'.join(EXCEL_KINDS)}）")
    table, cols, system, _ = EXCEL_KINDS[kind]
    sheets = read_xlsx(path)
    cleaned_at = now_iso()
    conn = _connect(db_path, readonly=False)
    try:
        conn.execute("BEGIN")
        if conn.execute(f"SELECT 1 FROM {table} WHERE batch_id=? LIMIT 1",
                        (batch_id,)).fetchone():
            raise ValueError(f"批次已存在，拒绝重复接入：{batch_id}（{table}）")
        total = 0
        for sheet_name, rows in sheets.items():
            for raw in rows:
                params = _map_row(raw, table, cols, batch_id, Path(path).name,
                                  sheet_name, cleaned_at)
                if not params[0]:
                    continue
                if note:
                    extra = json.loads(params[-2])
                    extra["_note"] = note
                    params = list(params)
                    params[-2] = json.dumps(extra, ensure_ascii=False, sort_keys=True)
                conn.execute(_SQL_INSERT[table], params)
                total += 1
        conn.commit()
        return {"table": table, "batch_id": batch_id, "total": total,
                "sheets": list(sheets)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ingest_excel_dir(db_path: str | Path, data_dir: str | Path,
                     batch_id: str = "EXCEL-BUDGET-2024",
                     note: str = "Excel 测试数据表（虚构示例）") -> Dict[str, Any]:
    """一次接入目录下的三张 Excel 表，整批按同一 batch_id 登记。"""
    base = Path(data_dir)
    report: Dict[str, Any] = {"batch_id": batch_id, "tables": {}, "total": 0}
    for kind in EXCEL_KINDS:
        path = base / f"{kind}.xlsx"
        if not path.exists():
            raise FileNotFoundError(f"缺少 Excel 文件：{path}")
        r = ingest_excel_file(db_path, kind, path, batch_id, note=note)
        report["tables"][kind] = r
        report["total"] += r["total"]
    return report


def verify_links(db_path: str | Path) -> Dict[str, Any]:
    """校验三表关联的完整性与主体分布（接入后自检）。"""
    conn = _connect(db_path, readonly=True)
    try:
        items = conn.execute("SELECT COUNT(*) FROM budget_item").fetchone()[0]
        usages = conn.execute("SELECT COUNT(*) FROM budget_usage").fetchone()[0]
        issues = conn.execute("SELECT COUNT(*) FROM issue_log").fetchone()[0]
        orphan_usage = conn.execute(
            "SELECT COUNT(*) FROM budget_usage u "
            "LEFT JOIN budget_item b ON b.id=u.budget_no "
            "WHERE u.budget_no<>'' AND b.id IS NULL"
        ).fetchone()[0]
        orphan_issue = conn.execute(
            "SELECT COUNT(*) FROM issue_log i "
            "LEFT JOIN budget_usage u ON u.id=i.voucher_no WHERE u.id IS NULL"
        ).fetchone()[0]
        entities = [r[0] for r in conn.execute(
            "SELECT DISTINCT entity_name FROM budget_usage WHERE entity_name<>'' "
            "UNION SELECT DISTINCT entity_name FROM issue_log WHERE entity_name<>'' "
            "ORDER BY 1")]
        return {"budget_item": items, "budget_usage": usages, "issue_log": issues,
                "orphan_usage": orphan_usage, "orphan_issue": orphan_issue,
                "entities": entities}
    finally:
        conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="接入预算/使用/问题三张 Excel")
    parser.add_argument("--data-dir", default="测试数据")
    parser.add_argument("--db", default="")
    parser.add_argument("--batch-id", default="EXCEL-BUDGET-2024")
    args = parser.parse_args()
    target = Path(args.db) if args.db else _db_path("client")
    print(json.dumps(ingest_excel_dir(target, args.data_dir, args.batch_id),
                     ensure_ascii=False, indent=2))
    print(json.dumps(verify_links(target), ensure_ascii=False, indent=2))
