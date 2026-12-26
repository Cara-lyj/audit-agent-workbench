#!/usr/bin/env python3
"""审计案例库本地查询服务（Python 标准库实现，无第三方依赖）。

启动：
    python scripts/serve.py
    python scripts/serve.py --port 8765

浏览器打开：http://127.0.0.1:8765/
API：
    GET /api/health
    GET /api/stats
    GET /api/schema
    GET /api/laws
    GET /api/law/<law_id>/timeline
    GET /api/law/<law_ref>/cases       # 法规反查案例（library_law_id 或 law_id）
    GET /api/cases?topic=<主题ID>&category=<大类>&year_from=<日期>&year_to=<日期>&amount_keyword=<词>
    GET /api/cases?tag_dimension=<维度ID>&tag_value=<标签值ID>  # 按属性标签筛选
    GET /api/tags                     # 标签受控词表（维度 + 取值）
    GET /api/tags/summary             # 各标签值在案例/法规版本上的分布
    GET /api/case/<case_id>/tags      # 单案例标签（含依据/置信度）
    GET /api/law_versions/by_tag?value_id=<标签>&past_only=1   # 按标签反查法规版本
    GET /api/law_version/<version_id>/tags  # 单法规版本标签（含往期）
    GET /api/aggregate/violations     # 跨案例违规分布
    GET /api/aggregate/sanctions      # 跨案例处罚分布
    GET /api/case/categories
    GET /api/case/topics                # 业务大类 → 主题 → 案例 导航树
    GET /api/case/<case_id>
    GET /api/case/<case_id>/view        # 按页面分块组织的案例详情
    GET /api/case/<case_id>/transactions # 凭证级流水明细
    GET /api/search?q=<问题>
    GET /api/examples
    GET /api/client/budget?entity=&period=&account=   # 客户库预算异常检测
    GET /api/client/transactions?entity=&period=&account=  # 客户库流水明细
    GET /api/agent/ask?q=<问题>       # 本地 Agent 问答（只读 + 证据挂接，一步式）
    GET /api/agent/draft?q=<问题>     # SQL 优先流程第一步：生成可编辑 SQL 草稿 + 预览
    POST /api/agent/execute           # SQL 优先流程第二步：按确认 SQL 执行并重新匹配案例
    GET /api/graph/draft?q=<问题>     # LangGraph 状态机：运行至 human_confirm 中断
    POST /api/graph/confirm           # LangGraph 状态机：恢复中断，执行并回填证据
    GET /api/agent/tools              # 已注册工具清单
    GET /api/data/catalog             # 业务分组目录（页面默认视角）
    GET /api/data/layers              # ODS/DWD/DIM/ADS 分层（数据架构折叠区）
    GET /api/sql/document             # 白名单表 + 安全约束（供 SQL 查询台展示）
    POST /api/sql/run                 # 执行用户修改后的只读 SQL（走受限执行器）
    POST /api/report/word             # 把一次问答导出为 Word 文档
    GET /agent                        # 对话式问答工作台
"""

from __future__ import annotations

import argparse
import http.cookies
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cases.query import CaseQuery  # noqa: E402
from db.config import db_path as _db_path, describe as _describe_db, connect_path as _connect_db  # noqa: E402
from client.query import MartQuery  # noqa: E402

INTERNAL_DB = _db_path("internal")
CLIENT_DB = _db_path("client")

STATIC_DIR = ROOT / "web" / "static"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from langgraph.checkpoint.memory import InMemorySaver as _InMemorySaver  # noqa: E402
from agent import AuditAgent  # noqa: E402
from agent.graph import LangGraphAuditAgent as _LangGraphAuditAgent  # noqa: E402
from agent.llm import from_env as _llm_from_env, make_llm_sql as _make_llm_sql  # noqa: E402
from agent.sql_catalog import layers as _data_layers, sql_document as _sql_document  # noqa: E402
from agent.sql_catalog import business_catalog as _business_catalog  # noqa: E402
from agent.docx_report import build_docx as _build_docx, safe_filename as _safe_filename  # noqa: E402
from agent.sql_tool import ALLOWED_TABLES as _ALLOWED_TABLES, execute_sql as _execute_sql  # noqa: E402
from agent.sql_flow import BOUNDARY as _BOUNDARY, SqlFlow as _SqlFlow  # noqa: E402
from agent.review import company_review as _company_review  # noqa: E402
from agent.external import external_review as _external_review, live_probe as _live_probe  # noqa: E402
from agent.history import history_cases as _history_cases  # noqa: E402
from agent.semantic import resolve_semantics as _resolve_semantics  # noqa: E402
from agent.tools import ToolRegistry as _ToolRegistry  # noqa: E402
from db.audit_log import (  # noqa: E402
    AuditEvent, append as _audit_append, new_event_id as _new_event_id,
    read_all as _audit_read, summary as _audit_summary, utc_now as _utc_now,
    trace as _audit_trace,
)

# ---- 服务治理参数（可用环境变量覆盖）------------------------------------ #
SESSION_TIMEOUT = int(os.getenv("AUDIT_SESSION_TIMEOUT", "1800"))  # 空闲 30 分钟
MAX_CONCURRENCY = int(os.getenv("AUDIT_MAX_CONCURRENCY", "16"))
MAX_BODY_BYTES = int(os.getenv("AUDIT_MAX_BODY_BYTES", str(2 * 1024 * 1024)))  # 2MB
_SESSION_LOCK = threading.Lock()
# session_id -> {"last": 单调时钟, "entity": 绑定的被审计主体名}
# entity 存服务端会话，不随每次请求参数传——防止改参数越权看别家公司。
_SESSIONS: Dict[str, Dict[str, Any]] = {}


def _session_new() -> str:
    sid = uuid.uuid4().hex
    with _SESSION_LOCK:
        _SESSIONS[sid] = {"last": time.monotonic(), "entity": ""}
        # 顺手清掉过期会话，避免无限增长
        cutoff = time.monotonic() - SESSION_TIMEOUT
        for k in [k for k, v in _SESSIONS.items() if v["last"] < cutoff]:
            _SESSIONS.pop(k, None)
    return sid


def _session_touch(sid: str) -> bool:
    """返回 False 表示会话不存在或已超时。"""
    with _SESSION_LOCK:
        sess = _SESSIONS.get(sid)
        if sess is None or time.monotonic() - sess["last"] > SESSION_TIMEOUT:
            _SESSIONS.pop(sid, None)
            return False
        sess["last"] = time.monotonic()
        return True


def _session_entity(sid: str) -> str:
    """取会话绑定的被审计主体；会话不存在返回空串。调用前需先 _session_touch。"""
    with _SESSION_LOCK:
        return str(_SESSIONS.get(sid, {}).get("entity", ""))


def _session_set_entity(sid: str, entity: str) -> bool:
    """绑定会话主体；sid 无效返回 False。主体名做基本清洗并限长。"""
    entity = re.sub(r"[\r\n\t]", " ", str(entity or "")).strip()[:120]
    with _SESSION_LOCK:
        sess = _SESSIONS.get(sid)
        if sess is None:
            return False
        sess["entity"] = entity
        sess["last"] = time.monotonic()
        return True


def _scope_client_sql(sql: str, entity: str) -> str:
    """客户账 SQL 强制主体过滤；实现在 agent.sql_tool.scope_sql，单一来源。"""
    from agent.sql_tool import scope_sql as _scope_sql
    return _scope_sql(sql, "client", entity)


def _scope_internal_sql(sql: str, owner: str) -> str:
    """内部库 case_record 归属过滤；实现在 agent.sql_tool.scope_sql。"""
    from agent.sql_tool import scope_sql as _scope_sql
    return _scope_sql(sql, "internal", owner)


def _flow_llm_sql():
    """SQL 草稿的模型注入点：配了 AUDIT_LLM_API_KEY 就由模型生成，否则回退规则草稿。"""
    try:
        client = _llm_from_env()
        return _make_llm_sql(client) if client is not None else None
    except Exception:  # noqa: BLE001 - 模型不可用时退回规则，不影响工作台
        return None


# LangGraph 状态机共享 checkpointer：draft 与 confirm 跨 HTTP 请求保留 State。
_GRAPH_CHECKPOINTER = _InMemorySaver()
# 外部审计署检索短期缓存：同一问题类型 5 分钟内不重复打官网，避免触发 WAF
_EXTERNAL_CACHE: Dict[str, tuple] = {}
_EXTERNAL_PROBE_CACHE: Dict[str, tuple] = {}


def _graph_agent(owner: str = ""):
    """构造 LangGraph 编排实例；底层执行与主体隔离复用 ToolRegistry / SqlFlow。"""
    return _LangGraphAuditAgent(registry=_ToolRegistry(owner_entity=owner),
                                llm_sql=_flow_llm_sql(),
                                checkpointer=_GRAPH_CHECKPOINTER)


def _shared_probe() -> Dict[str, Any]:
    """审计署官网实时探测（5 分钟缓存，四类问题共享一次请求）。"""
    cached = _EXTERNAL_PROBE_CACHE.get("audit_gov")
    if cached and time.time() - cached[0] < 300:
        return cached[1]
    res = _live_probe(["超预算", "无预算", "超范围列支", "报销", "重复支付"])
    _EXTERNAL_PROBE_CACHE["audit_gov"] = (time.time(), res)
    return res


def _external_block(issue_type: str, probe: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """取某问题类型的审计署外部检索结果（5 分钟缓存）。"""
    if not issue_type:
        return {}
    cached = _EXTERNAL_CACHE.get(issue_type)
    if cached and time.time() - cached[0] < 300:
        return cached[1]
    res = _external_review(issue_type, live=True, probe=probe)
    _EXTERNAL_CACHE[issue_type] = (time.time(), res)
    return res


def _review_full(entity: str, focus_types: Optional[List[str]] = None,
                 case_ids: Optional[List[str]] = None,
                 focus_years: Optional[List[str]] = None) -> Dict[str, Any]:
    """一次返回三块复盘内容：我司目前的问题 / 往年的问题 / 外部网络案例。

    focus_types 非空时，优先按这些问题类型组织；为空则按该主体实际登记的问题类型。
    focus_years 来自已确认 SQL 的结果行（期间里的年份），用于把「本次提问命中」
    精确到年度，避免同类型的历年卡片全部铺开。
    case_ids 来自已确认 SQL 的结果行，用于精确命中往期案例（比语义匹配更可靠）。

    ② 往年的问题按问题类型分别取最匹配的一条（不再一次铺一堆）：
    每个类型只主推「同类问题」——即本主体往年同类问题的历史审计定性，
    其余降级为参考类折叠展示。
    """
    data = _company_review(entity)
    groups = data.get("groups") or []
    types = [t for t in (focus_types or []) if t]
    if not types:
        types = [g.get("issue_type") for g in groups if g.get("issue_type")]
    # 只保留本公司实际出现过的问题类型，避免凭空引入
    known = {g.get("issue_type") for g in groups if g.get("issue_type")}
    if known:
        types = [t for t in types if t in known] or list(known)
    years = [y for y in (focus_years or []) if y]
    shared = _shared_probe() if types else None
    external: Dict[str, Any] = {}
    for itype in types:
        external[itype] = _external_block(itype, shared)
    history: Dict[str, Any] = {}
    if case_ids:
        history = _history_cases(case_ids=list(case_ids), limit=4,
                                 owner_entity=entity)
    else:
        # 按问题类型分别取最匹配的一条，汇总为 history.by_type
        by_type: Dict[str, Any] = {}
        for itype in types:
            res = _history_cases(issue_type=itype, limit=2, owner_entity=entity)
            by_type[itype] = res
        # 主推类型取第一个有同类问题的类型
        primary = ""
        for itype, res in by_type.items():
            if res.get("best_rank") == "same":
                primary = itype
                break
        primary = primary or (types[0] if types else "")
        main = by_type.get(primary, {})
        history = {
            "issue_type": primary,
            "mode": main.get("mode", ""),
            "count": sum(len((r or {}).get("cases") or []) for r in by_type.values()),
            "owner_entity": entity,
            "best_id": main.get("best_id", ""),
            "best_rank": main.get("best_rank", ""),
            "cases": main.get("cases", []),
            "note": main.get("note", ""),
            "by_type": by_type,
        }
    return {
        "company": data,
        "history": history,
        "external": external,
        "focus_types": types,
        "focus_years": years,
        "boundary": _BOUNDARY,
    }


def _sql_edit_note(draft: str, executed: str) -> str:
    """草稿 SQL → 实际执行 SQL 的变更摘要；没改则空串。只比对文本，不判语义。"""
    a = re.sub(r"\s+", " ", (draft or "").strip())
    b = re.sub(r"\s+", " ", (executed or "").strip())
    if not a or a == b:
        return ""
    if b.lower().startswith("select") and a.lower().startswith("select"):
        # 抽取 WHERE / LIMIT 的差值做简述，避免把整条 SQL 塞进 detail
        aw = re.search(r"\bwhere\b(.+?)(?:\border\b|\blimit\b|$)", a, re.I)
        bw = re.search(r"\bwhere\b(.+?)(?:\border\b|\blimit\b|$)", b, re.I)
        if aw and bw and aw.group(1).strip() != bw.group(1).strip():
            return f"WHERE 条件已改：草稿[{aw.group(1).strip()[:80]}] → 执行[{bw.group(1).strip()[:80]}]"
        if a.count(" ") != b.count(" ") or a != b:
            return f"SQL 已被人工编辑（草稿 {len(a)} 字符 → 执行 {len(b)} 字符）"
    return "SQL 已被人工编辑"


class _ConcurrencyLimiter:
    """并发上限：超出的请求快速失败，而不是无限开线程拖垮服务。"""

    def __init__(self, limit: int) -> None:
        self._sem = threading.BoundedSemaphore(limit)

    def __enter__(self) -> None:
        if not self._sem.acquire(blocking=False):
            raise RuntimeError("服务繁忙：并发请求已达上限，请稍后重试")

    def __exit__(self, *exc: Any) -> None:
        self._sem.release()


_LIMITER = _ConcurrencyLimiter(MAX_CONCURRENCY)


class CaseHandler(BaseHTTPRequestHandler):
    server_version = "AuditCaseStore/1.1"
    protocol_version = "HTTP/1.1"  # 复用连接，减少握手；配合 Content-Length

    @property
    def store(self) -> CaseQuery:
        """SQLite 连接不能跨线程复用，每个 HTTP 请求创建独立连接。"""
        return CaseQuery(INTERNAL_DB)

    @property
    def client_store(self) -> MartQuery:
        """客户库查询对象（无状态，按请求创建）。"""
        return MartQuery(CLIENT_DB)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {fmt % args}")

    # ---- 会话与审计 ------------------------------------------------------ #
    def _client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "")
        return forwarded.split(",")[0].strip() if forwarded else self.client_address[0]

    def _resolve_session(self) -> str:
        """从 cookie 取会话；无/过期则新建。会话只用于审计关联，不是认证。"""
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            pass
        sid = cookie.get("audit_sid")
        if sid and _session_touch(sid.value):
            self._session_id = sid.value
            self._session_newly_issued = False
            self._session_renewed = False
        else:
            self._session_id = _session_new()
            self._session_newly_issued = True
            self._session_renewed = bool(sid)  # 有旧 cookie 但过期 → 标记续期
        return self._session_id

    def _owner(self) -> str:
        """当前会话绑定的被审计主体；案例检索据此做归属隔离。"""
        return _session_entity(getattr(self, "_session_id", ""))

    def _registry(self):
        """工具注册表注入会话主体，Agent/Flow 内部所有案例检索自动隔离。"""
        from agent.tools import ToolRegistry as _ToolRegistry
        return _ToolRegistry(owner_entity=self._owner())

    def _audit(self, action: str, endpoint: str, status: int, started: float,
               *, ok: bool = True, question: str = "", sql: str = "",
               account: str = "", cases: Optional[List[str]] = None,
               laws: Optional[List[str]] = None, exported_file: str = "",
               evidence_count: int = 0, detail: str = "",
               trace_id: str = "", draft_sql: str = "",
               edit_note: str = "") -> None:
        """写一条审计事件；写失败只打印，不影响业务响应。"""
        try:
            ev = AuditEvent(
                ts=_utc_now(), event_id=_new_event_id(),
                session_id=getattr(self, "_session_id", ""),
                client_ip=self._client_ip(), action=action, endpoint=endpoint,
                status=status, duration_ms=int((time.monotonic() - started) * 1000),
                question=question, sql=sql, account=account,
                cases=list(cases or []), laws=list(laws or []),
                exported_file=exported_file, evidence_count=evidence_count,
                ok=ok, detail=detail[:300],
                trace_id=trace_id, draft_sql=draft_sql[:3000],
                edit_note=edit_note[:300],
            )
            _audit_append(ev)
        except Exception as exc:  # noqa: BLE001 - 审计失败不能让查询失败
            print(f"[audit] 写入失败：{exc}", file=sys.stderr)

    def _send(self, status: int, payload, content_type: str = "application/json; charset=utf-8") -> None:
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        sid = getattr(self, "_session_id", "")
        if sid and getattr(self, "_session_newly_issued", False):
            self.send_header("Set-Cookie",
                             f"audit_sid={sid}; Path=/; HttpOnly; SameSite=Lax; "
                             f"Max-Age={SESSION_TIMEOUT}")
        if getattr(self, "_session_renewed", False):
            self.send_header("X-Session-Renewed", "1")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._send(status, {"error": message})

    def do_POST(self) -> None:  # noqa: N802
        """读取类 POST：执行只读 SQL、按确认 SQL 重匹配、导出 Word；都不写业务库。"""
        started = time.monotonic()
        self._resolve_session()
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            with _LIMITER:
                return self._post_inner(path, started)
        except RuntimeError as exc:
            self._audit("busy", path, 429, started, ok=False, detail=str(exc))
            return self._error(429, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._audit("error", path, 500, started, ok=False, detail=str(exc))
            return self._error(500, str(exc))

    def _post_inner(self, path: str, started: float) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._error(400, "Content-Length 不是合法数字")
        if length > MAX_BODY_BYTES:
            self._audit("rejected", path, 413, started, ok=False,
                        detail=f"请求体 {length} 字节超过上限 {MAX_BODY_BYTES}")
            return self._error(413, f"请求体超过 {MAX_BODY_BYTES} 字节上限")
        try:
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:  # noqa: BLE001
            return self._error(400, f"请求体不是合法 JSON：{exc}")

        try:
            if path == "/api/session/entity":
                # 绑定当前会话的被审计主体；后续所有客户账查询强制按此过滤。
                entity = str(body.get("entity", ""))
                if not entity.strip():
                    return self._error(400, "entity 不能为空；要清除绑定请传 {\"clear\":true}")
                if body.get("clear"):
                    _session_set_entity(getattr(self, "_session_id", ""), "")
                    self._audit("entity_clear", path, 200, started)
                    return self._send(200, {"entity": ""})
                ok = _session_set_entity(getattr(self, "_session_id", ""), entity)
                if not ok:
                    return self._error(409, "会话已失效，请刷新页面")
                self._audit("entity_bind", path, 200, started,
                            detail=f"绑定主体={entity.strip()[:120]}")
                return self._send(200, {"entity": _session_entity(
                    getattr(self, "_session_id", ""))})
            if path == "/api/sql/run":
                sql = str(body.get("sql", ""))
                account = body.get("account", "internal")
                if account not in ("internal", "client"):
                    return self._error(400, "account 只能是 internal 或 client")
                db_file = INTERNAL_DB if account == "internal" else CLIENT_DB
                if not db_file.exists():
                    return self._error(404, f"{account} 库不存在")
                # 客户账：服务端强制按会话绑定主体过滤，用户 SQL 覆盖不了。
                if account == "client":
                    entity = _session_entity(getattr(self, "_session_id", ""))
                    try:
                        sql = _scope_client_sql(sql, entity)
                    except ValueError as exc:
                        self._audit("entity_required", path, 403, started,
                                    ok=False, account="client", detail=str(exc))
                        return self._error(403, str(exc))
                # 内部库：涉及 case_record 时强制注入主体归属过滤，SQL 覆盖不了。
                if account == "internal":
                    sql = _scope_internal_sql(sql, self._owner())
                conn = _connect_db(db_file, readonly=True)
                try:
                    res = _execute_sql(conn, sql, _ALLOWED_TABLES)
                finally:
                    conn.close()
                self._audit("sql_run", path, 200, started, ok=res.ok,
                            sql=res.sql, account=account,
                            detail=res.error or f"返回 {len(res.rows)} 行")
                return self._send(200, {
                    "ok": res.ok, "sql": res.sql, "error": res.error,
                    "columns": res.columns, "rows": res.rows,
                    "count": len(res.rows), "truncated": res.truncated,
                })
            if path == "/api/agent/execute":
                # SQL 优先流程第二步：按用户确认/修改后的 SQL 执行，
                # 并用结果行里的 case_id / law_id 重新匹配案例与法规。
                question = str(body.get("question", ""))
                sql = str(body.get("sql", ""))
                draft_sql = str(body.get("draft_sql", ""))
                trace_id = str(body.get("trace_id", "")) or uuid.uuid4().hex
                account = body.get("account", "internal")
                match_key = body.get("match_key", "case_id")
                intent = str(body.get("intent", ""))
                if account == "client" and not _session_entity(getattr(self, "_session_id", "")):
                    return self._error(403, "未绑定被审计主体，禁止执行客户账查询")
                # 隔离在 SqlFlow._execute 唯一执行口强制注入（草稿预览与改后执行同一处），
                # 这里不再重复 scope，避免双重包裹 SQL 并污染"改前→改后"留痕。
                flow = _SqlFlow(registry=self._registry(), llm_sql=_flow_llm_sql())
                try:
                    result = flow.run(question, sql, account, match_key, intent)
                finally:
                    flow.close()
                edit_note = _sql_edit_note(draft_sql or result.sql, result.sql)
                self._audit("agent_execute", path, 200, started,
                            ok=not bool(result.error), question=question,
                            sql=result.sql, account=result.account,
                            cases=result.matched_cases, laws=result.matched_laws,
                            evidence_count=len(result.evidence),
                            detail=result.error, trace_id=trace_id,
                            draft_sql=draft_sql, edit_note=edit_note)
                out = result.to_dict()
                out["trace_id"] = trace_id
                out["draft_sql"] = draft_sql
                out["edit_note"] = edit_note
                self._send(200, out)
                return
            if path == "/api/graph/confirm":
                # 恢复 human_confirm 中断，按用户确认/编辑后的 SQL 执行并回填证据
                thread_id = str(body.get("thread_id", ""))
                sql = body.get("sql")
                if not thread_id:
                    return self._error(400, "缺少 thread_id，无法恢复 LangGraph 中断")
                agent = _graph_agent(self._owner())
                try:
                    out = agent.confirm(thread_id, sql if sql is None else str(sql))
                finally:
                    agent.close()
                res = out.get("result") or {}
                self._audit("graph_confirm", path, 200, started,
                            ok=out.get("status") == "done",
                            sql=res.get("sql", ""), account=res.get("account", ""),
                            cases=res.get("matched_cases") or [],
                            laws=res.get("matched_laws") or [],
                            evidence_count=len(res.get("evidence") or []),
                            detail=res.get("error", ""))
                res["thread_id"] = thread_id
                res["status"] = out.get("status")
                res["trace"] = out.get("trace", [])
                res["boundary"] = _BOUNDARY
                self._send(200, res)
                return
            if path == "/api/report/word":
                answer = body.get("answer")
                if not isinstance(answer, dict) or not answer.get("question"):
                    return self._error(400, "缺少 answer.question，无法生成报告")
                trace_id = str(body.get("trace_id", "")) or str(answer.get("trace_id", ""))
                # 把整条链路的留痕注入报告：问 → 草稿 → 改 → 执行 → 导出
                answer["audit_trace"] = _audit_trace(trace_id) if trace_id else []
                answer["trace_id"] = trace_id
                if answer.get("draft_sql") and not answer.get("edit_note"):
                    answer["edit_note"] = _sql_edit_note(
                        answer["draft_sql"], str(answer.get("sql", "")))
                # 数据范围声明由服务端按会话绑定主体注入，前端无法伪造。
                data = _build_docx(answer, scope_owner=self._owner())
                filename = _safe_filename(answer.get("question", ""))
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''" + quote(filename))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                sid = getattr(self, "_session_id", "")
                if sid and getattr(self, "_session_newly_issued", False):
                    self.send_header("Set-Cookie",
                                     f"audit_sid={sid}; Path=/; HttpOnly; SameSite=Lax; "
                                     f"Max-Age={SESSION_TIMEOUT}")
                if getattr(self, "_session_renewed", False):
                    self.send_header("X-Session-Renewed", "1")
                self.end_headers()
                self.wfile.write(data)
                self._audit("export_word", path, 200, started,
                            question=str(answer.get("question", "")),
                            exported_file=filename,
                            evidence_count=len(answer.get("evidence") or []),
                            trace_id=trace_id)
                return
            self._audit("unknown", path, 404, started, ok=False, detail="未知接口")
            return self._error(404, "未知接口")
        except Exception as exc:  # noqa: BLE001
            return self._error(500, str(exc))

    def do_GET(self) -> None:  # noqa: N802
        started = time.monotonic()
        self._resolve_session()
        try:
            with _LIMITER:
                return self._get_inner(started)
        except RuntimeError as exc:
            path = unquote(urlparse(self.path).path)
            self._audit("busy", path, 429, started, ok=False, detail=str(exc))
            return self._error(429, str(exc))
        except Exception as exc:  # noqa: BLE001
            path = unquote(urlparse(self.path).path)
            self._audit("error", path, 500, started, ok=False, detail=str(exc))
            return self._error(500, str(exc))

    def _get_inner(self, started: float) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        params = parse_qs(parsed.query)

        # 复现链接：?entity=主体 仅绑定当前会话主体（与下拉框等效，隔离边界不变）
        ent = params.get("entity", [""])[0].strip()
        if ent and path in ("/", "/index.html", "/agent", "/qa.html", "/agent/qa.html"):
            if any(e.get("entity_name") == ent for e in self.client_store.entities()):
                _session_set_entity(getattr(self, "_session_id", ""), ent)

        try:
            if path == "/api/health":
                return self._send(200, {"ok": True, "databases": _describe_db(),
                                        "governance": {
                                            "session_timeout_sec": SESSION_TIMEOUT,
                                            "max_concurrency": MAX_CONCURRENCY,
                                            "max_body_bytes": MAX_BODY_BYTES,
                                            "audit": _audit_summary(),
                                        }})
            if path == "/api/session":
                # 读当前会话绑定的被审计主体（前端展示，不含越权信息）
                return self._send(200, {"entity": _session_entity(getattr(self, "_session_id", ""))})
            if path == "/api/client/entities":
                # 客户库可选主体清单，供工作台选择绑定
                return self._send(200, {"entities": self.client_store.entities()})
            if path == "/api/audit":
                # 操作审计日志只读查询（limit=0 返回全部；可按 action/session 过滤）
                return self._send(200, {
                    "summary": _audit_summary(),
                    "events": _audit_read(
                        limit=int(params.get("limit", ["100"])[0] or 100),
                        action=params.get("action", [""])[0],
                        session_id=params.get("session", [""])[0],
                        trace_id=params.get("trace", [""])[0]),
                    "trace": (_audit_trace(params.get("trace", [""])[0])
                              if params.get("trace", [""])[0] else []),
                })
            if path == "/api/stats":
                return self._send(200, self.store.stats())
            if path == "/api/schema":
                return self._send(200, {"tables": self.store.schema()})
            if path == "/api/laws":
                return self._send(200, {"laws": self.store.laws(), "sources": self.store.sources()})
            if path == "/api/examples":
                return self._send(200, {"questions": self.store.example_questions()})
            if path == "/api/cases":
                return self._send(200, {
                    "cases": self.store.list_cases(
                        area=params.get("area", [""])[0],
                        level=params.get("level", [""])[0],
                        law=params.get("law", [""])[0],
                        topic=params.get("topic", [""])[0],
                        category=params.get("category", [""])[0],
                        year_from=params.get("year_from", [""])[0],
                        year_to=params.get("year_to", [""])[0],
                        amount_keyword=params.get("amount_keyword", [""])[0],
                        tag_dimension=params.get("tag_dimension", [""])[0],
                        tag_value=params.get("tag_value", [""])[0],
                        owner_entity=self._owner(),
                    )
                })
            if path == "/api/tags":
                return self._send(200, {"dimensions": self.store.tag_dimensions()})
            if path == "/api/tags/summary":
                return self._send(200, {"values": self.store.tag_summary()})
            if path in ("/api/client/budget", "/api/client/transactions"):
                # 主体只认服务端会话绑定，URL 里的 entity 参数一律忽略——防越权。
                entity = _session_entity(getattr(self, "_session_id", ""))
                if not entity:
                    self._audit("entity_required", path, 403, started,
                                ok=False, account="client", detail="未绑定主体")
                    return self._error(403, "未绑定被审计主体，请先在工作台选择主体")
                period = params.get("period", [""])[0]
                account = params.get("account", [""])[0]
                if path == "/api/client/budget":
                    hits = self.client_store.budget_detect(
                        entity_name=entity, period=period, account=account,
                        owner_entity=entity)
                    self._audit("client_budget", path, 200, started, account="client",
                                detail=f"主体={entity} 期间={period} 命中={len(hits)}")
                    return self._send(200, {"entity": entity, "hits": hits})
                rows = self.client_store.transactions(
                    entity_name=entity, period=period, quality="")
                return self._send(200, {"entity": entity, "count": len(rows),
                                        "transactions": rows})
            if path == "/api/law_versions/by_tag":
                return self._send(200, {"versions": self.store.law_versions_by_tag(
                    dimension=params.get("dimension", [""])[0],
                    value_id=params.get("value_id", [""])[0],
                    include_current=params.get("past_only", ["0"])[0] not in ("1", "true"))})
            if path.startswith("/api/law_version/") and path.endswith("/tags"):
                version_id = path[len("/api/law_version/"):-len("/tags")]
                return self._send(200, {
                    "version_id": version_id,
                    "tags": self.store.tags_for_law_version(version_id),
                })
            if path.startswith("/api/case/") and path.endswith("/tags"):
                case_id = path[len("/api/case/"):-len("/tags")]
                return self._send(200, {
                    "case_id": case_id,
                    "tags": self.store.tags_for_case(case_id),
                })
            if path == "/api/aggregate/violations":
                return self._send(200, self.store.aggregate_violations())
            if path == "/api/aggregate/sanctions":
                return self._send(200, self.store.aggregate_sanctions())
            if path == "/api/case/categories":
                return self._send(200, self.store.categories())
            if path == "/api/case/topics":
                return self._send(200, self.store.topic_tree())
            if path == "/api/search":
                q = params.get("q", [""])[0]
                return self._send(200, self.store.search(q, owner_entity=self._owner()))
            if path.startswith("/api/law/") and path.endswith("/timeline"):
                law_id = path[len("/api/law/"):-len("/timeline")]
                law = next((x for x in self.store.laws() if x["id"] == law_id), {})
                return self._send(200, {
                    "law_id": law_id,
                    "law": law,
                    "timeline": self.store.law_timeline(law_id),
                })
            if path.startswith("/api/law/") and path.endswith("/cases"):
                law_ref = path[len("/api/law/"):-len("/cases")]
                return self._send(200, self.store.law_cases(law_ref))
            if path == "/api/agent/tools":
                agent = AuditAgent(registry=self._registry())
                try:
                    return self._send(200, {"tools": agent.registry.describe(),
                                            "constraints": [c.rule for c in agent.ontology.constraints()]})
                finally:
                    agent.close()
            if path == "/api/data/layers":
                return self._send(200, {"layers": _data_layers()})
            if path == "/api/data/catalog":
                # 业务分组视角（页面默认展示）：按用途归组，每张表只出现一次
                return self._send(200, {"groups": _business_catalog()})
            if path == "/api/sql/document":
                return self._send(200, _sql_document())
            if path == "/api/agent/semantics":
                # Observer：按当前问题按需检索相关表/字段，不返回整份数据字典。
                q = params.get("q", [""])[0]
                return self._send(200, _resolve_semantics(q))
            if path == "/api/agent/ask":
                q = params.get("q", [""])[0]
                trace_id = params.get("trace", [""])[0] or uuid.uuid4().hex
                agent = AuditAgent(registry=self._registry())
                try:
                    answer = agent.ask(q)
                finally:
                    agent.close()
                self._audit("agent_ask", path, 200, started,
                            question=q, cases=answer.detected_cases,
                            laws=answer.detected_laws,
                            evidence_count=len(answer.evidence),
                            sql=" ".join(str(c.get("sql") or "")
                                         for c in answer.tool_calls)[:2000],
                            trace_id=trace_id)
                out = answer.to_dict()
                out["trace_id"] = trace_id
                return self._send(200, out)
            if path == "/api/agent/draft":
                # SQL 优先流程第一步：先出 SQL 草稿（含预览），供对话框内审阅/编辑。
                q = params.get("q", [""])[0]
                trace_id = params.get("trace", [""])[0] or uuid.uuid4().hex
                flow = _SqlFlow(registry=self._registry(), llm_sql=_flow_llm_sql())
                try:
                    draft = flow.draft(q)
                finally:
                    flow.close()
                self._audit("agent_draft", path, 200, started,
                            question=q, sql=draft.sql, account=draft.account,
                            ok=not bool(draft.preview_error),
                            detail=draft.preview_error, trace_id=trace_id)
                out = draft.to_dict()
                out["trace_id"] = trace_id
                return self._send(200, out)
            if path == "/api/graph/draft":
                # LangGraph 状态机：observe → plan_draft → preview → human_confirm 中断
                q = params.get("q", [""])[0]
                trace_id = params.get("trace", [""])[0] or uuid.uuid4().hex
                thread_id = f"{getattr(self, '_session_id', '')}-{uuid.uuid4().hex[:8]}"
                owner = self._owner()
                agent = _graph_agent(owner)
                try:
                    draft = agent.draft(q, thread_id, owner)
                finally:
                    agent.close()
                self._audit("graph_draft", path, 200, started,
                            question=q, sql=draft["sql"], account=draft["account"],
                            ok=not bool(draft["preview_error"]),
                            detail=draft["preview_error"], trace_id=trace_id)
                out = dict(draft)
                out["trace_id"] = trace_id
                out["boundary"] = _BOUNDARY
                out["graph"] = {"framework": "LangGraph",
                                "nodes": ["observe", "plan_draft", "preview",
                                          "human_confirm", "execute", "finalize"]}
                return self._send(200, out)
            if path == "/api/review/full":
                # 统一复盘三块：我司目前的问题 / 往年的问题 / 外部网络案例
                owner = self._owner()
                raw_types = params.get("types", [""])[0]
                types = [t for t in re.split(r"[,，;；\s]+", raw_types) if t]
                raw_years = params.get("years", [""])[0]
                years = [y for y in re.split(r"[,，;；\s]+", raw_years) if y]
                raw_cases = params.get("cases", [""])[0]
                case_ids = [c for c in re.split(r"[,，;；\s]+", raw_cases) if c]
                data = _review_full(owner, focus_types=types, case_ids=case_ids,
                                    focus_years=years)
                self._audit("review_full", path, 200, started,
                            ok=bool(data.get("company", {}).get("bound")),
                            detail=owner)
                return self._send(200, data)
            if path == "/api/review/company":
                # 审计后复盘对照：主体问题 + 当年/现行法规 + 审计署外部同类案例
                owner = self._owner()
                data = _company_review(owner)
                external: Dict[str, Any] = {}
                shared = _shared_probe() if data.get("groups") else None
                for g in data.get("groups", []):
                    itype = g.get("issue_type") or ""
                    if not itype:
                        continue
                    cached = _EXTERNAL_CACHE.get(itype)
                    if cached and time.time() - cached[0] < 300:
                        external[itype] = cached[1]
                    else:
                        res = _external_review(itype, live=True, probe=shared)
                        _EXTERNAL_CACHE[itype] = (time.time(), res)
                        external[itype] = res
                self._audit("review_company", path, 200, started,
                            ok=data.get("bound", False), detail=owner)
                return self._send(200, {"company": data, "external": external,
                                        "boundary": _BOUNDARY})
            if path == "/api/review/external":
                itype = params.get("issue_type", ["超预算使用"])[0]
                cached = _EXTERNAL_CACHE.get(itype)
                if cached and time.time() - cached[0] < 300:
                    return self._send(200, cached[1])
                res = _external_review(itype, live=True)
                _EXTERNAL_CACHE[itype] = (time.time(), res)
                return self._send(200, res)
            if path.startswith("/api/case/") and path.endswith("/transactions"):
                case_id = path[len("/api/case/"):-len("/transactions")]
                if not self.store.case_detail(case_id, owner_entity=self._owner()):
                    return self._error(404, f"案例不存在: {case_id}")
                rows = self.store.case_transactions(case_id)
                return self._send(200, {"case_id": case_id, "count": len(rows),
                                        "transactions": rows})
            if path.endswith("/view") and path.startswith("/api/case/"):
                case_id = path[len("/api/case/"):-len("/view")]
                detail = self.store.case_detail_view(case_id, owner_entity=self._owner())
                if not detail:
                    return self._error(404, f"案例不存在: {case_id}")
                return self._send(200, detail)
            if path.startswith("/api/case/"):
                case_id = path[len("/api/case/"):]
                detail = self.store.case_detail(case_id, owner_entity=self._owner())
                if not detail:
                    return self._error(404, f"案例不存在: {case_id}")
                return self._send(200, detail)
            if path in ("/agent", "/qa.html", "/agent/qa.html"):
                html = STATIC_DIR / "qa.html"
                if not html.exists():
                    return self._error(404, "问答页面不存在")
                return self._send(200, html.read_bytes(), "text/html; charset=utf-8")
            if path in ("/", "/index.html"):
                html = STATIC_DIR / "workbench.html"
                if not html.exists():
                    return self._error(404, "工作台页面不存在，请先运行 python scripts/build_assets.py")
                return self._send(200, html.read_bytes(), "text/html; charset=utf-8")
            return self._error(404, "未知接口")
        except Exception as exc:  # noqa: BLE001 - 服务层需要兜底返回 JSON
            return self._error(500, str(exc))


def main() -> None:
    parser = argparse.ArgumentParser(description="启动审计案例库本地查询服务")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    if not INTERNAL_DB.exists():
        print(f"内部库不存在：{INTERNAL_DB}\n请先运行：python scripts/build_db.py", file=sys.stderr)
        raise SystemExit(1)

    # 幂等迁移：给已存在的库补新增列（如 case_record.owner_entity），不删数据。
    from db.migrate import migrate_all as _migrate_all
    migrated = _migrate_all()
    for acct, applied in migrated.items():
        if applied:
            print(f"[{acct}] 已补列：{', '.join(applied)}")

    class _Server(ThreadingHTTPServer):
        daemon_threads = True          # 关闭时不等待挂起连接
        allow_reuse_address = True     # 重启不遇 TIME_WAIT 占用端口

    server = _Server((args.host, args.port), CaseHandler)
    print(f"审计工作台服务已启动：http://{args.host}:{args.port}/")
    print(f"内部库：{INTERNAL_DB}")
    print(f"客户库：{CLIENT_DB}")
    print(f"审计日志：{_audit_summary()['path']}")
    print(f"治理参数：会话空闲 {SESSION_TIMEOUT}s / 并发上限 {MAX_CONCURRENCY} / "
          f"请求体 {MAX_BODY_BYTES} 字节")
    print("按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
