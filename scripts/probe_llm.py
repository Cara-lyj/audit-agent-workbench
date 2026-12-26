"""单次调用探针：查看 DeepSeek 原始响应体，定位空回答成因。

用法：
    python scripts/probe_llm.py "提示词"
只发 1 次请求，不重试。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.llm import OpenAICompatibleRouterLLM, load_dotenv  # noqa: E402


def main() -> int:
    load_dotenv(ROOT / ".env")
    prompt = sys.argv[1] if len(sys.argv) > 1 else "用一句话说明2019年《证券法》第七十八条的内容。"
    client = OpenAICompatibleRouterLLM(provider="deepseek", model="deepseek-v4-flash")

    payload = {
        "model": client.model,
        "messages": [
            {"role": "system", "content": "你是中国审计与法律实务专家，只用中文文字作答。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": 600,
    }
    body = client._chat(payload)
    print("=== usage ===")
    print(json.dumps(body.get("usage") or {}, ensure_ascii=False))
    msg = (body.get("choices") or [{}])[0].get("message", {})
    print("=== message 字段 ===")
    for k, v in msg.items():
        s = str(v)
        print(f"  {k}: len={len(s)} | {s[:300]!r}")
    print("=== finish_reason ===")
    print((body.get("choices") or [{}])[0].get("finish_reason"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
