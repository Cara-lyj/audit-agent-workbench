#!/usr/bin/env python3
"""完整校验：构建源码校验 + 全量单元测试 + DOM 交互冒烟测试。

只跑单元测试请用 scripts/run_tests.py（更快）。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(command: list[str]) -> int:
    print(f"\n$ {' '.join(command)}")
    return subprocess.run(command, cwd=ROOT, check=False).returncode


def check_agent_deps() -> int:
    """全量测试覆盖 LangGraph 编排层；依赖缺失时给出可执行的安装指引，而非一堆 traceback。"""
    try:
        import langgraph  # noqa: F401
    except ImportError:
        print(
            "[FAIL] 缺少智能体路径依赖 langgraph（web/app.py 及对应 17 项测试需要）。\n"
            "       请在项目根目录（Python 3.10）执行：python -m pip install -e \".[agent]\"\n"
            "       详见 README §4 与实验报告 §8.1。",
            file=sys.stderr,
        )
        return 1
    return 0


def ensure_dbs() -> int:
    """从 GitHub 克隆的仓库不含本地 .db；首次校验前自动建库，保证一键跑通。"""
    if (ROOT / "db" / "audit_internal.db").exists() and (ROOT / "db" / "audit_client.db").exists():
        return 0
    print("$ 首次运行：构建双库（build_db.py）")
    return run([sys.executable, "scripts/build_db.py"])


def main() -> int:
    code = check_agent_deps()
    if code != 0:
        return code
    code = ensure_dbs()
    if code != 0:
        print("[FAIL] 双库构建失败", file=sys.stderr)
        return code
    steps = [
        [sys.executable, "scripts/build_assets.py", "--check-only"],
        [sys.executable, "scripts/build_db.py", "--check-only"],
        [sys.executable, "scripts/run_tests.py"],
        ["node", "tests/dom_smoke.js"],
    ]
    for command in steps:
        code = run(command)
        if code != 0:
            print(f"[FAIL] 步骤失败：{' '.join(command)}", file=sys.stderr)
            return code
    print("\n[OK] 全部测试通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
