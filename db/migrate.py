"""幂等 schema 迁移：给已存在的库补齐新增列，不删数据。

新库由 scripts/build_db.py 按 db/schemas/*.sql 重建，天然带全部列；
本模块只服务"库已存在、不能直接重建"的场景（里面有甲方数据）。

调用方在启动时跑一次 migrate_all()；每条迁移先查列是否存在，存在就跳过。
非 SQLite 方言不在这里处理——Oracle/达梦用各自的 ALTER 迁移脚本。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable, Dict, List

from db import config as _config

# 每条迁移：(表名, 列名, ALTER 定义)。按依赖顺序排列。
_MIGRATIONS: List[tuple[str, str, str]] = [
    ("case_record", "owner_entity",
     "TEXT NOT NULL DEFAULT ''"),
]


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def migrate_sqlite(path: Path, migrations: List[tuple[str, str, str]] | None = None
                   ) -> List[str]:
    """对单个 SQLite 库补齐缺失列，返回已执行的迁移描述（用于日志）。"""
    items = migrations if migrations is not None else _MIGRATIONS
    applied: List[str] = []
    if not path.exists():
        return applied
    conn = sqlite3.connect(path)
    try:
        for table, column, definition in items:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone()
            if not exists:
                continue
            if column in _columns(conn, table):
                continue
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            applied.append(f"{table}.{column}")
        conn.commit()
        return applied
    finally:
        conn.close()


def migrate_all() -> Dict[str, List[str]]:
    """启动时调用：对所有 SQLite 账户执行幂等迁移。

    返回 {账户: [已执行迁移]}；非 SQLite 驱动跳过（键存在但值为空列表）。
    """
    out: Dict[str, List[str]] = {}
    for name, cfg in _config.DATABASES.items():
        out[name] = []
        if cfg.get("driver", "sqlite") != "sqlite":
            continue
        path = Path(cfg["path"])
        out[name] = migrate_sqlite(path)
    return out
