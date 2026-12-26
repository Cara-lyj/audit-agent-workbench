"""评测预算护栏与可插拔后端（唯一实现，默认离线、零默认网络请求）。

四道闸：
  1. `max_calls`    调用次数硬上限；
  2. `max_tokens`   单次输出长度上限；
  3. `dry_run`      零花费预演（DryRunBackend）；
  4. `fail_fast`    硬失败（402/401/404）立即熔断。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Protocol

from evaluation.version_rules import RESULTS

SAVED_ANSWERS = RESULTS / "diagnostic_report.json"

# 输入/输出单价（元 / 千 token），仅用于事前估算，实际账单以厂商为准。
# DeepSeek 自 2026-08 起峰谷定价，按高峰价估保守上限；空闲时段约为高峰价一半。
# deepseek-chat 已于 2026-07-24 弃用，兼容映射到 deepseek-v4-flash 非思考模式。
PRICE_PER_1K = {
    "deepseek": (0.002, 0.008),            # deepseek-v4-flash 高峰价
    "deepseek-flash": (0.002, 0.008),
    "deepseek-v4-flash": (0.002, 0.008),
    "deepseek-v4-pro": (0.009, 0.027),     # V4-Pro 高峰价
    "dashscope": (0.003, 0.012),
    "qianwen": (0.003, 0.012),
    "openai": (0.017, 0.054),
    "moonshot": (0.012, 0.012),
    "zhipu": (0.005, 0.015),
}


def estimate_cost(n_calls: int, max_tokens: int,
                  provider: str = "", model: str = "") -> str:
    """估算一次评测的最大花费（保守上限）。

    输入按 900 token/题、输出按 min(max_tokens, 400) 估；
    同厂商不同档次模型价差大，优先按 model 查价再回退 provider。
    """
    in_per_call, out_per_call = 900, min(max_tokens, 400)
    price_key = model or provider or "通用"
    price_in, price_out = (PRICE_PER_1K.get(model)
                           or PRICE_PER_1K.get(provider)
                           or (0.005, 0.015))
    cost = (n_calls * in_per_call / 1000.0 * price_in
            + n_calls * out_per_call / 1000.0 * price_out)
    return ("约 %.4f 元（%d 次调用 × 估 %d/%d token，%s 单价 %.3f/%.3f 元/千 token）"
            % (cost, n_calls, in_per_call, out_per_call,
               price_key, price_in, price_out))


_estimate_cost = estimate_cost  # 兼容别名


class EvalBackend(Protocol):
    name: str
    def answer(self, prompt: str) -> str: ...


class OfflineBackend:
    """回放已落盘的真实回答，零网络请求。"""

    def __init__(self, path: Path = SAVED_ANSWERS):
        self.name = "offline-replay"
        d = json.loads(path.read_text(encoding="utf-8"))
        self.rows = [r for r in d["results"][0]["rows"] if not r.get("call_failed")]

    def answers_by_id(self) -> Dict[str, str]:
        return {r["id"]: str(r.get("preview") or "") for r in self.rows}

    def answer(self, prompt: str) -> str:
        raise RuntimeError("OfflineBackend 不支持在线提问；请用 answers_by_id() 回放")


class DryRunBackend:
    """零花费预演：只记录计划，不调用任何模型。"""

    def __init__(self, max_calls: int = 40):
        self.name = "dry-run"
        self.max_calls = max_calls
        self.plan: List[Dict[str, Any]] = []

    def answer(self, prompt: str) -> str:
        self.plan.append({"prompt_chars": len(prompt), "prompt_head": prompt[:80]})
        return ""


class LiveBackend:
    """可选真实模型后端：必须显式启用，内置四道闸与熔断。默认不会被构造。"""

    # 评测专用系统提示。**绝不能**沿用 agent.llm.SQL_SYSTEM_PROMPT：
    # 那个提示强制"只输出一条 SELECT 语句"，会让模型去生成 SQL 而不是回答法律问题，
    # 实测 6 次调用全部返回 SQL 片段或空串，判定无从做起。
    EVAL_SYSTEM_PROMPT = (
        "你是中国审计与法律实务专家。请依据用户提供的案情与检索到的法条原文作答。"
        "回答必须包含：1）该案当年（案发时点）应适用的法律版本"
        "（写明法律名称与版本年份，例如「2005年第一次修订版」）；"
        "2）该版本中的具体条款；3）一句话说明理由。"
        "注意：若检索到的是现行版本条文，而案发时间更早，应以案发时点有效的版本为准，"
        "并说明版本差异。不要输出 SQL，不要输出代码块，只用中文文字作答。"
    )

    def __init__(self, provider: str, model: str, max_calls: int = 40,
                 max_tokens: int = 600, fail_fast: int = 1,
                 thinking: str = "disabled"):
        # 延迟导入，避免离线默认路径加载网络栈
        from agent.llm import (  # noqa: E402
            NoCredentials, OpenAICompatibleRouterLLM, load_dotenv,
        )
        load_dotenv()
        self.name = f"live:{provider}:{model}"
        self.max_calls, self.max_tokens, self.fail_fast = max_calls, max_tokens, fail_fast
        self.thinking = thinking
        self.calls, self.consecutive_fail = 0, 0
        try:
            # complete(prompt, system=..., max_tokens=...) 由 client 提供，
            # max_tokens 是硬闸：思考链也按输出 token 计费，必须限长。
            self._client = OpenAICompatibleRouterLLM(provider=provider, model=model)
        except NoCredentials as exc:
            raise RuntimeError(f"未配置凭据，无法启用 live 后端：{exc}") from exc
        self.base_url = self._client.base_url
        self.model = self._client.model
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def answer(self, prompt: str) -> str:
        if self.calls >= self.max_calls:
            raise RuntimeError(f"调用次数上限 {self.max_calls} 已触发，拒绝继续发请求")
        if self.consecutive_fail >= self.fail_fast:
            raise RuntimeError(f"连续 {self.fail_fast} 次硬失败，熔断")
        self.calls += 1
        try:
            before = dict(self._client.total_usage)
            out = self._client.complete(prompt, system=self.EVAL_SYSTEM_PROMPT,
                                        max_tokens=self.max_tokens,
                                        thinking=self.thinking or None)
            # total_usage 是累计值，必须取差量，否则每次都重复累加
            for k in self.usage:
                self.usage[k] += int(self._client.total_usage.get(k) or 0) - int(before.get(k) or 0)
            self.consecutive_fail = 0
            return str(out)
        except Exception:
            self.consecutive_fail += 1
            raise
