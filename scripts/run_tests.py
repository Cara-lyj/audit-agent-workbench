#!/usr/bin/env python3
"""统一测试入口：python scripts/run_tests.py。

不依赖 pytest；用标准库 unittest 递归发现 tests/ 下全部用例。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

suite = unittest.defaultTestLoader.discover(
    str(ROOT / "tests"), top_level_dir=str(ROOT))
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
