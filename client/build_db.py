#!/usr/bin/env python3
"""从 db/schemas/client.sql 重建客户库（数据集市）SQLite 数据库。

用法：
    python scripts/build_db.py client            # 统一入口：重建客户库（带演示数据）
    python scripts/build_db.py client --empty-client  # 统一入口：客户库只建空表
    python client/build_db.py                    # 仅重建客户库（兼容旧流程）
    python client/build_db.py --check-only       # 只校验结构定义，不写库

重要：
    - 本库为 DWD 单层：dwd_transaction 为通用明细，budget_item / budget_usage /
      issue_log 为甲方三张业务表，不做 ODS / DWS / ADS；
    - 统一入口默认用 client/seed_demo.py 的虚构数据走正式接入流程灌入，
      让「查客户库 → 命中异常 → 辅助往期案例」这条主链路开箱可跑；
    - 接入甲方真实数据前，用 --empty-client 建空库再跑 ingest.py；
    - 本库与内部库（db/audit_internal.db）物理隔离，互不写入。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from db.config import db_path as _db_path  # noqa: E402

DB_PATH = _db_path("client")
SCHEMA_PATH = ROOT / "db" / "schemas" / "client.sql"

EXPECTED_TABLES = ("dwd_transaction", "budget_item", "budget_usage", "issue_log")


def check_schema(sql: str) -> None:
    """静态校验：只有 DWD 明细表与甲方业务表，没有 ODS / DWS / ADS 表。"""
    lowered = sql.lower()
    for table in EXPECTED_TABLES:
        if f"create table {table}" not in lowered:
            raise ValueError(f"结构定义缺少表: {table}")
    if "create table ods_" in lowered or "create table dws_" in lowered \
            or "create table ads_" in lowered:
        raise ValueError("本库只建 DWD 单层，不应出现 ODS / DWS / ADS 表")
    if "create table case_" in lowered:
        raise ValueError("业务库不应包含案例库表")


def load_demo(target: Path) -> int:
    """把演示数据走正式接入流程灌入 DWD，返回写入行数。

    刻意不直接 INSERT：与接甲方真实数据走完全相同的清洗路径，
    保证演示链路验证过的代码路径就是将来接真实数据要用的那条。
    """
    # 本模块可能被根 build_db.py 以动态加载方式载入，此时相对导入不可用，
    # 统一用绝对导入（ROOT 已在 sys.path 中）。
    from client.ingest import ingest
    from client.seed_demo import BATCHES

    total = 0
    for batch_id, source_system, source_name, rows in BATCHES:
        report = ingest(target, batch_id, source_system, source_name, rows,
                        note="演示数据（虚构主体，非真实公司）")
        total += report["total"]
    return total


def build(db_path: str | Path | None = None, create_schema: bool = True,
          with_demo: bool = True) -> None:
    """构建客户库。

    db_path: 目标库，默认本模块库；统一构建时传客户库路径。
    create_schema: 是否执行本模块 schema。统一构建时表已建好，传 False。
    with_demo: 是否灌入演示数据（默认 True，让主链路开箱可跑）。
    """
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    check_schema(sql)

    target = Path(db_path) if db_path is not None else DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    try:
        if create_schema:
            conn.executescript(sql)
        conn.commit()
        counts = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                  for t in EXPECTED_TABLES}
    finally:
        conn.close()

    if any(counts.values()) and not with_demo:
        raise ValueError(f"业务库应为空库，却写入了数据: {counts}")

    if with_demo:
        n = load_demo(target)
        print(f"客户库已生成并灌入演示数据：{target}（{n} 行）")
        print("表：" + "、".join(EXPECTED_TABLES) + "；演示主体为虚构公司，非真实数据")
        return

    print(f"客户库已生成（空库）：{target} ({target.stat().st_size:,} bytes)")
    print("表：" + "、".join(EXPECTED_TABLES) + "；尚未接入甲方数据")


def main() -> int:
    parser = argparse.ArgumentParser(description="构建审计业务库（DWD 单层）")
    parser.add_argument("--check-only", action="store_true", help="只校验结构定义，不写库")
    parser.add_argument("--empty-client", action="store_true",
                        help="只建空表不灌演示数据（接入甲方数据前用）")
    args = parser.parse_args()
    if args.check_only:
        check_schema(SCHEMA_PATH.read_text(encoding="utf-8"))
        print("结构校验通过（DWD 单层）")
        return 0
    build(with_demo=not args.empty_client)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
