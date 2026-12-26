"""查询 DeepSeek 账户余额（只读接口，不计费、不产生任何模型调用）。

用法：
    python scripts/check_balance.py
输出：余额与是否可用；key 只在进程内使用，不打印。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    sys.path.insert(0, str(ROOT))
    from agent.llm import load_dotenv, provider_config  # noqa: E402

    load_dotenv(ROOT / ".env")
    provider = "deepseek"
    base, _model = provider_config(provider)
    key = __import__("os").environ.get("AUDIT_LLM_API_KEY", "")
    if not key:
        print("未找到 AUDIT_LLM_API_KEY")
        return 1

    url = base.rstrip("/") + "/user/balance"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        print(f"HTTP {exc.code}: {body}")
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"请求失败: {exc}")
        return 3

    balances = data.get("balance_infos") or data.get("balances") or []
    usable = False
    for b in balances:
        currency = b.get("currency")
        total = b.get("total_balance")
        granted = b.get("granted_balance")
        topped = b.get("topped_up_balance")
        print(f"币种 {currency}: 总额 {total} | 充值 {topped} | 赠送 {granted}")
        try:
            usable = usable or float(total) > 0
        except (TypeError, ValueError):
            pass
    print("账户可用" if usable else "账户余额不足/无法判断")
    return 0 if usable else 4


if __name__ == "__main__":
    raise SystemExit(main())
