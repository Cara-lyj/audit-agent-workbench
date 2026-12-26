#!/usr/bin/env python3
"""统一建库入口：一次生成两个库（账户 internal + client）。

用法：
    python scripts/build_db.py                 # 重建两个库（客户库带虚构演示数据）
    python scripts/build_db.py internal        # 只重建内部库
    python scripts/build_db.py client          # 只重建客户库（带演示数据）
    python scripts/build_db.py client --empty-client  # 客户库只建空表（接甲方数据前用）
    python scripts/build_db.py --check-only    # 只校验各模块种子数据，不写库

两个库：
    internal -> db/audit_internal.db   往期案例 + 法规全库 + 条文原文 + 标签
    client   -> db/audit_client.db     甲方业务数据 DWD 单层（默认带虚构演示数据）

库地址来自 db/config.py，业务代码不写死路径。以后切 MySQL/Oracle：
    1) 改 db/config.py 的 DATABASES 配置与 connect() 实现；
    2) 按目标方言改写 db/schemas/internal.sql 与 db/schemas/client.sql；
    3) 本脚本及各模块 build 脚本的灌数据逻辑可复用。
"""

from __future__ import annotations

import argparse
import importlib.util
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.config import db_path  # noqa: E402

INTERNAL_SCHEMA = ROOT / "db" / "schemas" / "internal.sql"
CLIENT_SCHEMA = ROOT / "db" / "schemas" / "client.sql"


def _load(alias: str, path: Path):
    """按文件加载模块。

    三个模块都 import 名为 seed 的包，各自目录下都有一份。
    先清掉 sys.modules 里的 seed，再把模块目录放到 sys.path 首位，
    避免加载到别的模块的种子数据。
    """
    for key in [k for k in sys.modules if k == "seed" or k.startswith("seed.")]:
        del sys.modules[key]
    module_dir = str(path.parent)
    if module_dir in sys.path:
        sys.path.remove(module_dir)
    sys.path.insert(0, module_dir)

    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载模块：{path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


LEGACY_OBJECTS = [
    "finding_fts", "review_log", "finding_topic", "topic", "concealment_method",
    "fraud_signal", "audit_procedure", "remediation", "responsibility",
    "criterion_article", "criterion", "evidence_item", "workpaper", "finding_impact",
    "finding_fact", "finding", "engagement", "client", "source_document", "firm",
    "case_violation_article", "case_sanction", "case_violation", "case_evidence",
    "case_metric", "case_transaction", "case_topic", "law_library_map", "policy_fts",
    "policy_clause", "policy_version", "policy_record", "case_fts", "entity_tag",
    "tag_value", "case_detail", "case_record", "topic_registry", "law_article",
    "law_chapter", "law_version", "law_registry", "source_doc", "app_meta",
]


def _exec_schema(schema_path: Path, db_file: Path) -> None:
    sql = schema_path.read_text(encoding="utf-8")
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        for name in LEGACY_OBJECTS:
            row = conn.execute(
                "SELECT type FROM sqlite_master WHERE name=?", (name,)).fetchone()
            if row:
                kind = "TABLE" if row[0] == "table" else "VIEW"
                conn.execute(f'DROP {kind} IF EXISTS "{name}"')
        conn.executescript(sql)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()
    finally:
        conn.close()


def build_internal(check_only: bool = False) -> None:
    """重建内部库：建 3NF 表 + 灌入往期案例数据（不写任何演示流程表/视图）。"""
    target = db_path("internal")

    # 校验阶段：种子数据自身必须全部通过
    cases_build = _load("ub_cases_build", ROOT / "cases" / "build_db.py")
    cases_build.build(check_only=True)

    if check_only:
        print("内部库种子数据校验通过（未写库）")
        return

    # 1) 建全部物理表（_exec_schema 先真删旧表/旧视图，不保留兼容视图）
    _exec_schema(INTERNAL_SCHEMA, target)

    # 2) 灌入案例库事实数据
    cases_build.build(db_path=target, create_schema=False)

    # 3) 完整性校验
    conn = sqlite3.connect(target)
    try:
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"内部库外键校验失败：{bad[:5]}")
        tables = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0]
        views = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='view'"
        ).fetchone()[0]
        if views:
            raise RuntimeError(f"内部库不应保留兼容视图，实际有 {views} 个")
        counts = {
            t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("case_record", "case_transaction", "case_metric",
                      "case_evidence", "case_violation", "case_violation_article",
                      "case_sanction", "entity_tag", "law_registry", "law_version",
                      "law_chapter", "law_article")
        }
    finally:
        conn.close()
    print(f"内部库已生成：{target} ({target.stat().st_size:,} bytes)")
    print(f"  物理对象 {tables} 张，视图 0 个；案例 {counts['case_record']}，"
          f"流水 {counts['case_transaction']}，指标 {counts['case_metric']}，"
          f"证据 {counts['case_evidence']}，定性 {counts['case_violation']}，"
          f"定性引用条文 {counts['case_violation_article']}，"
          f"处罚 {counts['case_sanction']}，标签 {counts['entity_tag']}")
    print(f"  法规 {counts['law_registry']} 部，版本 {counts['law_version']} 个，"
          f"章节 {counts['law_chapter']} 个，法条原文 {counts['law_article']} 条")


def build_client(check_only: bool = False, with_demo: bool = True) -> None:
    """重建客户库：DWD 单层；默认灌入虚构演示数据。

    默认带演示数据是为了让「输入问题 → 客户库检测 → 往期案例辅助」这条主链路
    开箱即可跑通；接入甲方真实数据前用 --empty-client 建空库。
    """
    mart_build = _load("ub_mart_build", ROOT / "client" / "build_db.py")
    if check_only:
        mart_build.check_schema(CLIENT_SCHEMA.read_text(encoding="utf-8"))
        print("客户库结构校验通过（未写库）")
        return

    target = db_path("client")
    # 清掉旧表再建，保证是空库
    if target.exists():
        target.unlink()
    _exec_schema(CLIENT_SCHEMA, target)
    conn = sqlite3.connect(target)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        expected = {"dwd_transaction", "budget_item", "budget_usage", "issue_log"}
        actual = set(tables) - {t for t in tables if t.startswith("sqlite_")}
        if actual != expected:
            raise RuntimeError(f"客户库表不符合预期：{sorted(actual)}")
        for t in expected:
            n = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            if n:
                raise RuntimeError(f"客户库应为 空库，{t} 有 {n} 行")
    finally:
        conn.close()

    if with_demo:
        n = mart_build.load_demo(target)
        # 预算三表由固定种子生成的三张 Excel 走正式接入流程灌入，
        # 保证从 GitHub 克隆后无需外部测试数据目录即可开箱复现。
        import tempfile

        from client.ingest_excel import ingest_excel_dir
        from client.sample_data import build_dataset, export_xlsx

        with tempfile.TemporaryDirectory(prefix="audit_budget_seed_") as td:
            export_xlsx(build_dataset(seed=20260724), Path(td))
            excel_report = ingest_excel_dir(target, td)
        print(f"客户库已生成并灌入演示数据：{target}（DWD {n} 行 + Excel 预算三表 {excel_report['total']} 行）")
        print("  表：" + "、".join(sorted(expected)) + "（DWD 单层）；演示主体为虚构公司")
        return

    print(f"客户库已生成（空库）：{target} ({target.stat().st_size:,} bytes)")
    print("  表：" + "、".join(sorted(expected)) + "（DWD 单层）；尚未接入甲方数据")


def main() -> int:
    parser = argparse.ArgumentParser(description="统一建库：internal 内部库 + client 客户库")
    parser.add_argument("target", nargs="?", choices=("internal", "client"),
                        help="只构建指定库；不传则两个都建")
    parser.add_argument("--check-only", action="store_true", help="只校验种子数据，不写库")
    parser.add_argument("--empty-client", action="store_true",
                        help="客户库只建空表，不灌演示数据（接入甲方数据前用）")
    args = parser.parse_args()

    if args.target in (None, "internal"):
        build_internal(check_only=args.check_only)
    if args.target in (None, "client"):
        build_client(check_only=args.check_only, with_demo=not args.empty_client)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
