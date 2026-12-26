"""本地审计 Agent 问答模块。

借鉴人大 ruc-datalab 的 Agent + Ontology + Environment 三层思想：
    ontology.py  本体层：术语 / 映射 / 约束 / 证据 四类节点
    tools.py     工具层：把已建好的只读查询层包装为统一工具（可平滑替换为 MCP Tool）
    router.py    路由层：问题 → 意图 → 工具调用计划（当前规则版，预留 LLM 接口）
    agent.py     编排层：执行计划、汇总答案、强制挂接 Evidence

设计原则：
    1. 只读：只调用查询层，不写任何数据库
    2. 算子算数：数字一律从库里取，不由模型口算
    3. 证据必挂：每个结论都带 source / 版本 / 条号
    4. 有界自主：不定性、不给处罚意见、不签发文书
"""

from .agent import AuditAgent, AgentAnswer
from .router import RuleRouter, LLMRouter
from .llm import LLMClient, PlaceholderLLM, function_schema, from_env as llm_from_env

__all__ = [
    "AuditAgent", "AgentAnswer",
    "RuleRouter", "LLMRouter",
    "LLMClient", "PlaceholderLLM", "function_schema", "llm_from_env",
]
