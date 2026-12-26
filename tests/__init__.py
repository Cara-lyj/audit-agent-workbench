"""测试套件：按被测层命名（test_agent_* / test_db_* / test_service_* ...）。

统一入口：python scripts/run_tests.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

# 测试进程不读取项目根 .env：用户填入真实 API key 后，单元测试仍须保持
# 无凭据 / 规则路由假设，避免误调真实模型或污染环境变量断言。
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agent import llm as _llm  # noqa: E402

_llm.ROOT = Path(tempfile.gettempdir()) / "__audit_tests_no_dotenv__"
