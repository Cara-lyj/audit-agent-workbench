#!/usr/bin/env python3
"""启动审计工作台 HTTP 服务（统一入口）。

    python scripts/serve.py
    python scripts/serve.py --port 8765

服务的实现位于 web/app.py，本脚本只负责设置导入路径并调用 main()。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.app import main  # noqa: E402

if __name__ == "__main__":
    main()
