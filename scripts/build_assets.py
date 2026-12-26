#!/usr/bin/env python3
"""工程入口：一键校验法规源码并生成可部署的工作台页面。

用法：
    python scripts/build_assets.py
    python scripts/build_assets.py --check-only

不再手工维护单一巨型 JSON/MD；所有法规原文与版本元数据均来自模块化源码。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from laws.builder import build_laws, build_report, write_outputs  # noqa: E402
from laws.validator import ValidationError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="构建内审工作台法规库")
    parser.add_argument("--check-only", action="store_true", help="只校验源码，不写出文件")
    args = parser.parse_args()

    try:
        laws = build_laws(ROOT)
        report = build_report(laws)
    except ValidationError as exc:
        print(f"[FAIL] 法规源码校验失败: {exc}", file=sys.stderr)
        return 1

    print(f"[OK] 校验通过：{report['laws']} 部法规 / {report['events']} 个生命周期节点 / "
          f"{report['versions']} 个完整版本 / {report['articles']} 条原文")
    for item in report["detail"]:
        print(f"  - {item['id']} {item['name']} [{item['category']}] "
              f"完整版本 {item['full_versions']} / {item['articles']} 条")

    if args.check_only:
        return 0

    result = write_outputs(ROOT, laws)
    # write_outputs 直接写出 web/static/workbench.html，服务从该路径提供页面，
    # 不再有 dist 与部署页两份副本需要同步。
    page = ROOT / "web" / "static" / "workbench.html"
    print(f"[OK] 生成 data/generated/laws.json 与 {page.relative_to(ROOT)}"
          f"（{result['laws']} 部法规）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
