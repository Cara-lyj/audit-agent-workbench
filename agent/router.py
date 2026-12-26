"""路由层：问题 → 意图 → 工具调用计划。

当前是规则版（RuleRouter），不依赖大模型。后续接 DeepAnalyze-8B 时，
只要实现同样的 route(question) -> Plan 接口换成 LLM 函数调用即可，
ontology / tools / agent 三层都不用改。
"""

from __future__ import annotations

import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Protocol

from .ontology import DEFAULT_MAPPING, Mapping, Ontology

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from db.config import db_path as _db_path, connect_path as _connect  # noqa: E402

CASE_DB = _db_path("internal")


@dataclass
class Step:
    tool: str
    args: dict
    reason: str


@dataclass
class Plan:
    intent: str
    terms: List[str] = field(default_factory=list)
    cases: List[str] = field(default_factory=list)
    laws: List[str] = field(default_factory=list)
    steps: List[Step] = field(default_factory=list)
    note: str = ""


class Router(Protocol):
    def route(self, question: str) -> Plan: ...


class LLMRouter:
    """LLM 路由适配器：模型按 function-calling 选工具并填参数。

    模型只能输出白名单工具名——非白名单步骤直接丢弃，保证有界自主；
    模型没给出可用步骤时回退 RuleRouter，保证可用性。

    用法：
        from agent.tools import ToolRegistry
        reg = ToolRegistry()
        agent = AuditAgent(router=LLMRouter(OpenAICompatibleRouterLLM(), registry=reg))
    """

    def __init__(self, client: Any, ontology: Ontology | None = None,
                 registry: Any | None = None,
                 allowed_tools: set[str] | None = None) -> None:
        self.client = client            # 实现 LLMClient.plan()
        self.ontology = ontology or Ontology()
        self.registry = registry        # ToolRegistry：提供 function_schemas 与白名单
        self.allowed_tools = allowed_tools or set()

    def _schemas(self) -> List[dict]:
        if self.registry is not None:
            try:
                return self.registry.function_schemas()
            except Exception:  # noqa: BLE001 - 取不到 schema 就退回空列表
                return []
        return []

    def _allowed(self) -> set[str]:
        if self.allowed_tools:
            return self.allowed_tools
        if self.registry is not None:
            try:
                return set(self.registry.names())
            except Exception:  # noqa: BLE001
                return set()
        return set()

    def route(self, question: str) -> Plan:
        raw = self.client.plan(question, self._schemas())
        intent = str(raw.get("intent", "general"))
        plan = Plan(intent=intent, terms=[t.id for t in self.ontology.resolve_terms(question)])
        allowed = self._allowed()
        for step in raw.get("steps", []):
            tool = step.get("tool", "")
            if allowed and tool not in allowed:
                continue  # 白名单外的工具一律不执行
            plan.steps.append(Step(tool=tool, args=step.get("args", {}),
                                   reason=step.get("reason", "模型规划")))
        # 模型选了 budget_detect 却又把意图标成 general：工具选择才是事实。
        # 意图必须与工具一致，否则预算异常会落进普通检索的答案模板，被渲染成空行。
        if intent == "general" and any(s.tool == "budget_detect" for s in plan.steps):
            plan.intent = "budget"
        # 预算问题的答案模板要三块：客户库异常 + 往期案例 + 当年法条。
        # 模型漏掉 case_search 时按规则补上（只读工具，仍在白名单内）。
        if plan.intent == "budget" and not any(s.tool == "case_search" for s in plan.steps):
            plan.steps.append(Step("case_search",
                                   {"q": RuleRouter._budget_case_query(question)},
                                   "预算异常需往期案例辅助定性"))
        if not plan.steps:
            # 模型没给出可用步骤 → 回退规则路由，保证可用性
            return RuleRouter(self.ontology).route(question)
        return plan


class RuleRouter:
    """基于本体术语 + 实体识别的确定性路由。"""

    def __init__(self, ontology: Ontology | None = None) -> None:
        self.ontology = ontology or Ontology()
        conn = _connect(CASE_DB, readonly=True)
        # 案例短名：title 全角冒号前的部分；同时收 party 全名
        self.case_names = {}
        for r in conn.execute("SELECT id,title,party FROM case_record"):
            short = r["title"].split("：")[0]
            self.case_names[r["id"]] = [short, r["party"], short + "案"]
        # 法规名 → law_id
        self.law_names = {}
        for r in conn.execute("SELECT id,name,short_name FROM law_registry"):
            self.law_names[r["id"]] = [x for x in (r["name"], r["short_name"]) if x]
        conn.close()

        # 客户库主体 → 名称别名（用于从问题里识别"哪家公司"）。
        # 客户库可能为空库或尚未构建，此时留空即可，不影响其他意图。
        self.client_names: Dict[str, List[str]] = {}
        client_db = _db_path("client")
        if client_db.exists():
            cconn = _connect(client_db, readonly=True)
            try:
                present = {r[0] for r in cconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                parts = [f"SELECT DISTINCT entity_name FROM {t} WHERE entity_name<>''"
                         for t in ("dwd_transaction", "budget_usage", "issue_log")
                         if t in present]
                for r in cconn.execute(" UNION ".join(parts) + " ORDER BY entity_name"):
                    full = r["entity_name"]
                    # 简称：去掉"（演示）"与公司后缀，便于"某科技"这种简称匹配
                    short = re.sub(r"（.*?）", "", full)
                    short = re.sub(r"(有限责任公司|股份有限公司|有限公司)$", "", short)
                    aliases = [full] + ([short] if short and short != full else [])
                    self.client_names[full] = aliases
            except Exception:  # noqa: BLE001 - 客户库结构异常时降级为空
                self.client_names = {}
            finally:
                cconn.close()

    def _match_cases(self, question: str) -> List[str]:
        out = []
        for cid, names in self.case_names.items():
            if any(n and n in question for n in names):
                out.append(cid)
        return out

    def match_cases(self, question: str) -> List[str]:
        """公开实体识别：从问题文本里认出案例 ID。

        供 B 臂"人编辑 SQL"模拟复用——人能看到问题里的案例名，
        这与金标准答案无关，不是作弊。
        """
        return self._match_cases(question)

    def _match_laws(self, question: str) -> List[str]:
        out = []
        for lid, names in self.law_names.items():
            if any(n and n in question for n in names):
                out.append(lid)
        return out

    def _match_client_entity(self, question: str) -> str:
        """从问题里认出客户库的主体名（公司全称或简称）。"""
        for full, aliases in self.client_names.items():
            for a in aliases:
                if a and a in question:
                    return a
        return ""

    @staticmethod
    def _match_period(question: str) -> str:
        """从问题里解析期间（YYYY-MM）。支持 2026-01 / 2026年1月 两种写法。"""
        m = re.search(r"(20\d{2})[-/年.](\d{1,2})", question)
        if not m:
            return ""
        month = int(m.group(2))
        return f"{m.group(1)}-{month:02d}" if 1 <= month <= 12 else ""

    @staticmethod
    def _budget_case_query(question: str) -> str:
        """把预算问题转成案例库能检索到的审计属性词。

        案例库的 FTS 是 AND 语义，多词会互相收窄，所以只取一个最贴切的词。
        "费用"命中的是虚增利润/虚增收入类案例——正是费用超支的定性参照。
        """
        if any(w in question for w in ("占用", "挪用", "截留")):
            return "资金占用"
        if any(w in question for w in ("招待", "咨询", "费用", "成本")):
            return "费用"
        return "成本"

    def route(self, question: str) -> Plan:
        q = (question or "").strip()
        mapping = self.ontology.resolve_mapping(q)
        terms = [t.id for t in self.ontology.resolve_terms(q)]
        cases = self._match_cases(q)
        laws = self._match_laws(q)
        # 客户库主体识别：问题里点名了客户库的公司，就说明问的是"客户账上有没有这个问题"，
        # 即使没出现"超预算"这类词（如"某科技公司办公费有问题吗"）也要查客户库。
        client_entity = self._match_client_entity(q)
        if client_entity and mapping.intent in ("general", "case_set"):
            mapping = Mapping("budget", ("T_BUDGET",), ("budget_detect", "case_search"),
                              "问题点名了客户库主体，转为客户库检测")
        # 点名了具体案例或法规时，一律不走客户库预算检测。
        # 「康美药业案的当年适用法规」这类问题含「问题流水」等词会被本体
        # 判成 budget 意图，但问的是**案例库**；若不拦截就会生成查
        # issue_log 的 SQL，把案例问题查成流水问题。
        if (cases or laws) and mapping.intent == "budget" and not client_entity:
            mapping = Mapping("case_facts", ("T_FIRM",), ("case_search", "case_detail"),
                              "问题点名了案例或法规，按案例库检索而非客户账检测")
        # 往期/废止版本语义优先：问"当年适用""现在还能用吗"要的是版本视角，
        # 不能被 T_LAW_VERSION 的普通法规查询盖掉。
        if mapping.intent == "law_timeline" and any(
                w in q for w in ("废止", "往期", "旧版", "还能用", "当时适用", "历史版本")):
            tags = self.ontology.resolve_tags(q)
            if tags:
                mapping = Mapping("case_attr", ("T_ATTR",), ("law_tag_filter",),
                                  "往期/废止版本语义：按标签反查含已废止的法规版本")
        plan = Plan(intent=mapping.intent, terms=terms, cases=cases, laws=laws,
                    note=mapping.note)

        seen = set()

        def add(tool: str, args: dict, reason: str) -> None:
            key = (tool, tuple(sorted(args.items())))
            if key not in seen:
                seen.add(key)
                plan.steps.append(Step(tool, args, reason))

        # 具体案例被点名 → 直接取详情，最省步骤也最准
        for cid in cases[:2]:
            add("case_detail", {"case_id": cid}, f"问题点名了案例 {cid}，直接取结构化事实")

        if mapping.intent == "law_timeline":
            for lid in laws:
                add("law_timeline", {"law_id": lid}, f"查 {lid} 的版本沿革")
            if not cases and not laws:
                add("case_search", {"q": q}, "未点名案例/法规，先全文检索定位")
            add("law_library", {"keyword": next((n for names in self.law_names.values()
                                                  for n in names if n in q), "")},
                "从法规库取完整原文（仅作补充）")

        elif mapping.intent in ("sanction", "evidence", "case_facts", "compare", "ipo_fraud"):
            if not cases:
                add("case_search", {"q": q}, "未点名案例，先全文检索定位")
            for cid in cases[:2]:
                add("case_detail", {"case_id": cid}, "取证据/违规/处罚明细")
            # 统计类问法（"有几个""多少个"）需要全集，用 case_list 补
            if any(w in q for w in ("几个", "多少个", "几家", "多少次", "总共")):
                add("case_list", {"level": "高" if "高" in q else ""},
                    "统计口径：按风险等级列出案例全集")
            # "处罚怎么定的"这类追问要取到案例详情里的处罚明细
            if cases and any(w in q for w in ("怎么定", "怎么罚", "如何处罚", "处罚依据")):
                for cid in cases[:2]:
                    add("case_detail", {"case_id": cid}, "追问处罚依据：取处罚与法律依据明细")

        elif mapping.intent == "case_attr":
            tags = self.ontology.resolve_tags(q)
            asks_law = any(w in q for w in ("法规", "法律", "法条", "当时", "版本", "往期", "废止", "有效"))
            past_only = any(w in q for w in ("往期", "废止", "当时", "旧版", "历史版本"))
            for value_id in tags:
                add("case_tag_filter", {"value_id": value_id, "with_versions": True},
                    f"属性口语「{q}」归一到受控标签 {value_id}，按标签筛案例并附版本对照")
                if asks_law:
                    add("law_tag_filter", {"value_id": value_id, "past_only": past_only},
                        f"同一标签 {value_id} 反查法规版本" + ("（仅往期）" if past_only else ""))
            if not tags:
                add("case_search", {"q": q}, "未识别到受控属性标签，退回全文检索")
            # 类案检索默认展开 top-1 案例详情：让「当年适用 / 现行版本」对照走算子树，
            # 版本字段与金额才有出处，不在 compose 层绕过算子直接查库。
            if tags and cases:
                for cid in cases[:1]:
                    add("case_detail", {"case_id": cid}, "展开最相关案例以对照当年适用 / 现行版本")
            # 标签筛出的是案例集合；问"处罚怎么定的"要取集合里代表案例的处罚明细
            if tags and any(w in q for w in ("怎么定", "怎么罚", "如何处罚", "处罚依据")):
                add("case_list", {}, "列出该标签下的案例全集")
                for cid in cases[:2]:
                    add("case_detail", {"case_id": cid}, "取处罚与法律依据明细")

        elif mapping.intent == "case_set":
            add("case_search", {"q": q}, "按问题检索案例集合")
            topic = next((t for t in ("T_CASH", "T_REVENUE", "T_AUDIT", "T_EVIDENCE")
                          if t in terms), "")
            if topic:
                add("case_list", {"topic": topic.replace("T_", "")}, "按主题列出同类案例全集")

        elif mapping.intent == "budget":
            # 客户库预算检测：优先查异常，再拉往期案例辅助定性
            period = self._match_period(q)
            entity = client_entity or self._match_client_entity(q)
            add("budget_detect", {"entity_name": entity, "period": period},
                "客户库按主体+科目+期间检测预算超支/跨预算")
            # 往期案例检索用审计属性词，不用原问题——原问题带公司名与口语，
            # 在案例库里检索不到；"费用报销/超预算"这类词才对得上往期定性。
            add("case_search", {"q": self._budget_case_query(q)},
                "按费用报销/超支属性检索往期同类案例辅助定性")

        else:  # general
            add("case_search", {"q": q}, "往期案例全文检索")

        if not plan.steps:
            add("case_search", {"q": q}, "兜底检索")
        return plan
