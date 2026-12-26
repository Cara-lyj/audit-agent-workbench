"""LLM 适配层：规则路由与模型路由可插拔。

设计目标：把 Agent 的"问题 → 工具调用计划"这一步做成可插拔——
未配置 API key 时用 RuleRouter；配置 AUDIT_LLM_API_KEY 后自动改用
OpenAICompatibleRouterLLM（function calling）。PlaceholderLLM 仅用于接口测试。

与 cases/tagger.py 的 LLMClient 区别：
    tagger 的 complete() 是"prompt → 文本"，用于打标；
    这里的 plan() 是"问题 + schema → 工具调用计划"，用于路由。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, List, Protocol, runtime_checkable

ROOT = Path(__file__).resolve().parents[1]

# 常见 provider 的 OpenAI 兼容端点预设。只改环境变量即可切换，不改代码。
# qianwen/dashscope 走阿里云百炼兼容模式；deepseek 走其官方兼容端点。
PROVIDER_PRESETS: dict[str, tuple[str, str]] = {
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "dashscope": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "qianwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "deepseek": ("https://api.deepseek.com", "deepseek-flash"),
}


def load_dotenv(path: str | Path | None = None) -> None:
    """从项目根 .env 载入 AUDIT_LLM_* 配置；已设置的环境变量优先，不读其它键。"""
    target = Path(path) if path is not None else ROOT / ".env"
    if not target.exists():
        return
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key.startswith("AUDIT_LLM_") and not os.environ.get(key):
            os.environ[key] = val


def provider_config(provider: str | None = None) -> tuple[str, str]:
    """返回 (base_url, model)；显式环境变量优先于预设。"""
    load_dotenv()
    name = (provider or os.environ.get("AUDIT_LLM_PROVIDER") or "openai").lower()
    base, model = PROVIDER_PRESETS.get(name, PROVIDER_PRESETS["openai"])
    return (os.environ.get("AUDIT_LLM_BASE_URL") or base,
            os.environ.get("AUDIT_LLM_MODEL") or model)


# --------------------------------------------------------------------------- #
# 工具 schema：把 ToolRegistry.describe() 的结构升级为 function-calling 可用的形状
# --------------------------------------------------------------------------- #
# 每个工具的标准描述：name / description / parameters(JSON Schema)。
# 现在 tools.py 的 describe() 只返回 name+description；这里给出 schema 构造规范，
# 接模型时可直接作为 tools 参数传给 /chat/completions。


def function_schema(name: str, description: str,
                    properties: dict[str, dict[str, Any]],
                    required: List[str] | None = None) -> dict[str, Any]:
    """构造一个 OpenAI function-calling 风格的工具定义。"""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


# --------------------------------------------------------------------------- #
# LLMClient 协议：路由层依赖的抽象，不绑定任何厂商
# --------------------------------------------------------------------------- #
@runtime_checkable
class LLMClient(Protocol):
    """把自然语言问题翻译成工具调用计划的模型客户端。

    实现方只需满足 plan() 的签名；AuditAgent 不关心底层是规则、本地 8B 还是云 API。
    """

    name: str

    def plan(self, question: str,
             tool_schemas: List[dict[str, Any]]) -> dict[str, Any]:
        """返回 {"intent": str, "steps": [{"tool":..., "args":...}]}。

        参数 tool_schemas 来自 function_schema() 的列表。
        实现时必须：只输出白名单工具名、参数符合 schema、不执行工具。
        """
        ...


class PlaceholderLLM:
    """占位实现：明确告知未接模型，不做任何推理。

    用来验证接口形状与依赖注入链路；不会在真实问答中被默认使用。
    """

    name = "placeholder"

    def plan(self, question: str,
             tool_schemas: List[dict[str, Any]]) -> dict[str, Any]:
        raise NotImplementedError(
            "LLM 路由尚未接入。当前请使用 RuleRouter；"
            "接入时实现 agent/llm.py 的 LLMClient.plan() 并注入 AuditAgent。"
        )


def from_env(provider: str | None = None) -> LLMClient | None:
    """工厂：按环境变量决定是否启用 LLM 路由。

    配置了 AUDIT_LLM_API_KEY 就返回真实客户端，否则返回 None（走规则路由）。
    provider 可显式指定 openai/dashscope/qianwen/deepseek；未指定时读
    AUDIT_LLM_PROVIDER，再缺省 openai。base_url/model 仍可被环境变量覆盖。
    """
    load_dotenv()
    if not os.environ.get("AUDIT_LLM_API_KEY"):
        return None
    return OpenAICompatibleRouterLLM(provider=provider)


# --------------------------------------------------------------------------- #
# OpenAI 兼容的 function-calling 客户端（真实接入）
# --------------------------------------------------------------------------- #
class NoCredentials(RuntimeError):
    """未配置 API key：调用方据此自动回退到规则路由。"""


SYSTEM_PROMPT = (
    "你是审计问答的路由层，只负责挑工具并填参数，不做定性、不下结论。"
    "可选工具已在 tools 中给出，每个工具都有参数 schema。"
    "请根据用户问题选择最合适的工具（可多选），并严格按 schema 填参数。"
    "如果问题涉及客户账的预算执行情况，优先选 budget_detect；"
    "涉及往期案例或法规定性，选 case_search 或 law_tag_filter。"
    "只调用 tools 里列出的工具。"
)

# SQL 生成专用：工作台与对照实验的 llm_sql(question, schema_hint) 用它把问题翻成可编辑 SQL。
SQL_SYSTEM_PROMPT = (
    "你是受限只读 SQL 生成器。只输出一条 SELECT 语句，不要解释、不要 Markdown 代码块。"
    "只能查询下面「客户库可用表」清单里的表与字段；禁止 INSERT/UPDATE/DELETE/DDL、"
    "禁止跨库、禁止注释里写额外指令。默认加 LIMIT 20。"
    "用户消息里的 schema 片段只是按需语义提示，不是白名单边界——"
    "片段未列出某字段时，不得以「字段不在白名单片段内」为由拒绝生成 SQL，"
    "白名单与主体隔离由执行层统一校验。"
    "客户库可用表：dwd_transaction（通用明细，含 period/biz_date/voucher_no/account/"
    "amount_yuan/entity_name/quality_flag，没有 budget_no 字段）、"
    "budget_item（预算条目，主键 id 即预算编号，amount_yuan 为核定额度，"
    "owner_dept 为归口部门，budget_account 为预算科目，budget_year 为预算年度，"
    "entity_name 为预算下达主体），"
    "budget_usage（凭证级使用明细，主键 id 即凭证号，voucher_no 为凭证号，"
    "budget_no 关联 budget_item.id，use_dept 为使用部门，amount_yuan 为使用金额，"
    "entity_name 为使用单位）、"
    "issue_log（问题流水，voucher_no 关联 budget_usage.id，budget_no 关联 budget_item.id，"
    "applied_rule/current_rule/rule_evolution 分别是当年适用口径、现行口径、口径演变，"
    "用于审计后复盘）。"
    "内部库可用表：case_record（往期案例，主键列名是 id 而非 case_id，含 title/party/"
    "decision_no/decision_date/case_summary；SELECT 请写 id AS case_id 以触发案例详情与证据匹配）、"
    "law_version（法规版本沿革，含 law_id/version_label/event_date/status，SELECT 必须带 law_id）、"
    "law_registry（法规目录 id/name）、"
    "entity_tag（案例属性标签，target_type='case'、target_id、value_id）、"
    "case_violation（违规与口径 applied_version/current_version）。"
    "选库规则：问往期案例、处罚、定性、法规版本沿革 → 查内部库；"
    "问预算、凭证、使用明细、问题流水、当年/现行口径对照 → 查客户库。"
    "预算编号关联只在 budget_usage.budget_no 与 issue_log.budget_no 上，"
    "不要给 dwd_transaction 写 budget_no。"
    "问『数据里有什么问题/异常/问题汇总』时，必须查 issue_log 并让结果可读："
    "至少选出 issue_type、amount_yuan（问题金额）、entity_name、period、status、"
    "applied_rule、current_rule、rule_evolution；若要汇总统计，按 issue_type 分组输出"
    "count(*) 与 SUM(amount_yuan)，不要把问题类型或问题金额漏掉。"
    "主体隔离由执行层按会话绑定主体强制注入，SQL 中不要写死具体单位名称。"
    "只允许 SQLite 内置函数：取年份/前缀用 substr(col, 1, 4) 而非 LEFT(col, 4)，"
    "字符串拼接用 ||，不要用 YEAR()/DATE_FORMAT()/CONCAT() 等非 SQLite 函数。"
)


def make_llm_sql(client: Any, max_tokens: int = 0,
                 thinking: str | None = None) -> Callable[[str, str], str]:
    """把 LLM 客户端适配成 SqlFlow 的 llm_sql(question, schema_hint) 回调。

    client 需实现 complete(prompt, system=...);无该能力时返回空串，由
    SqlFlow 回退到规则草稿，不中断问答。

    max_tokens / thinking 透传给 complete()：评测场景必须设上限并关闭
    思考模式 —— 思考链按输出 token 计费，且不关思考可能让正文为空
    （实测 deepseek-v4-flash 600 token 上限下 3/6 次空回答）。
    """
    from .sql_edit import strip_fences

    def llm_sql(question: str, schema_hint: str) -> str:
        if not hasattr(client, "complete"):
            return ""
        prompt = (
            f"问题：{question}\n\n"
            f"按需语义提示（仅作线索，白名单以系统约束为准）：\n{schema_hint or '（无）'}\n\n"
            "只输出一条 SELECT 语句，不要解释，不要 Markdown 围栏。"
        )
        try:
            return strip_fences(client.complete(prompt, system=SQL_SYSTEM_PROMPT,
                                               max_tokens=max_tokens,
                                               thinking=thinking))
        except Exception:  # noqa: BLE001 - 模型波动不应打断工作台草稿
            return ""
    return llm_sql


class OpenAICompatibleRouterLLM:
    """OpenAI 兼容 /chat/completions + function calling。

    只依赖标准库；未配 API key 时抛 NoCredentials，由调用方回退规则路由。
    支持两种调用：plan() 走 function calling 挑工具；complete() 走普通文本生成 SQL。
    接入步骤：
        export AUDIT_LLM_PROVIDER=dashscope        # 或 deepseek / openai
        export AUDIT_LLM_API_KEY=xxx
        export AUDIT_LLM_MODEL=qwen-plus           # 可选，覆盖预设
        export AUDIT_LLM_BASE_URL=https://.../v1   # 可选，覆盖预设
    然后 AuditAgent(router=LLMRouter(OpenAICompatibleRouterLLM()))。
    """

    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 model: str | None = None, timeout: int = 60,
                 provider: str | None = None) -> None:
        preset_base, preset_model = provider_config(provider)
        self.base_url = (base_url or os.environ.get("AUDIT_LLM_BASE_URL")
                         or preset_base).rstrip("/")
        self.api_key = api_key or os.environ.get("AUDIT_LLM_API_KEY", "")
        self.model = model or os.environ.get("AUDIT_LLM_MODEL") or preset_model
        self.timeout = timeout
        if not self.api_key:
            raise NoCredentials("未设置 AUDIT_LLM_API_KEY，改用规则路由")
        self.name = self.model
        self.last_usage: dict[str, Any] = {}
        self.total_usage: dict[str, int] = {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def _chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        """带一次重试的 /chat/completions 调用，并累计真实 token 用量。"""
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"})
        last: Exception | None = None
        for _ in range(2):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    self.last_usage = body.get("usage") or {}
                    for k in self.total_usage:
                        self.total_usage[k] += int(self.last_usage.get(k) or 0)
                    return body
            except (urllib.error.URLError, KeyError, ValueError, IndexError) as exc:
                last = exc
        raise RuntimeError(f"LLM 调用失败：{last}")

    def plan(self, question: str,
             tool_schemas: List[dict[str, Any]],
             max_tokens: int = 0,
             thinking: str | None = None) -> dict[str, Any]:
        """问模型「该调哪些工具、参数是什么」，返回 {"intent","steps"}。

        max_tokens / thinking 与 complete() 同理：思考链按输出 token 计费，
        不关思考会显著抬高成本；且 deepseek-v4-flash 在思考模式下可能
        不产出 tool_calls，导致路由退化。评测场景应设 max_tokens 并关思考。
        """
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": question},
            ],
            "tools": tool_schemas,
            "tool_choice": "auto",
            "temperature": 0,
        }
        if max_tokens > 0:
            payload["max_tokens"] = int(max_tokens)
        if thinking:
            payload["thinking"] = {"type": thinking}
        return self._parse(self._chat(payload))

    def complete(self, prompt: str, system: str = SQL_SYSTEM_PROMPT,
                 max_tokens: int = 0,
                 thinking: str | None = None) -> str:
        """普通文本生成：用于 llm_sql(question, schema_hint) 生成可编辑 SQL。

        max_tokens > 0 时限制单次回复的输出长度。**必须设上限**：
        不设上限时模型可以生成任意长的回答，一次调用就可能烧掉大量额度。

        thinking 可传 "disabled" 关闭推理模型的思考链。**评测场景必须关**：
        deepseek-v4-flash 默认开启思考，600 token 上限会被 reasoning_tokens 全部吃掉，
        finish_reason=length 且正文为空（实测 3/6 次空回答）。
        部分厂商不支持该参数，调用方需自行降级处理。
        """
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0,
        }
        if max_tokens > 0:
            payload["max_tokens"] = int(max_tokens)
        if thinking:
            payload["thinking"] = {"type": thinking}
        body = self._chat(payload)
        message = (body.get("choices") or [{}])[0].get("message", {})
        content = message.get("content") or ""
        if not content.strip():
            # 思考链模式下正文可能落在 reasoning_content；仅作兜底，不改变判定口径
            content = message.get("reasoning_content") or ""
        return content

    @staticmethod
    def _parse(body: dict[str, Any]) -> dict[str, Any]:
        """把 OpenAI 返回的 tool_calls 解析成 {"intent","steps"}。"""
        message = body["choices"][0]["message"]
        steps = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function", {})
            name = fn.get("name", "")
            if not name:
                continue
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            steps.append({"tool": name, "args": args,
                          "reason": "模型选择", "intent": ""})
        # 模型可能在 content 里给出意图（形如 intent=xxx），取不到就用 general
        intent = ""
        content = message.get("content") or ""
        m = re.search(r"intent\s*[=:：]\s*([a-z_]+)", content)
        if m:
            intent = m.group(1)
        for s in steps:
            if s.get("intent"):
                intent = s["intent"]
        return {"intent": intent or "general", "steps": steps}
