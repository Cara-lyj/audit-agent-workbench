"""操作审计日志（append-only JSONL）。

记录"谁在什么时候、用什么 SQL、查了什么、导出了什么"，补齐证据链的最后一环：
过去的证据链只覆盖答案，不覆盖查询行为本身。

设计约束：
    1. 只追加、不修改、不删除——一行一条 JSON，人工可直接 tail 查看；
    2. 不写业务库——独立文件 data/audit_trail.jsonl，与案例/法规/客户库隔离；
    3. 并发安全——写入用 fcntl/msvcrt 文件锁，Windows/Linux 都可用；
    4. 损坏容错——单行 JSON 坏了只跳过该行，不影响其余记录；
    5. 无敏感值——只记问题文本、SQL、案例 ID 与文件名，不记密码/token。

    （问题文本本身可能含客户名，访问该文件应受文件系统权限控制。）
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "data" / "audit_trail.jsonl"
_ENV_PATH = "AUDIT_TRAIL_PATH"

# 跨平台文件锁
if os.name == "nt":  # pragma: no cover - Windows 分支在 CI 上不一定覆盖
    import msvcrt

    @contextmanager
    def _file_lock(fh: Any) -> Iterator[None]:
        # msvcrt 按"当前文件偏移处的 1 字节"加锁；写入会推进偏移，
        # 解锁必须回到同一位置，否则 PermissionError。
        fh.seek(0, os.SEEK_END)
        lock_pos = fh.tell()
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            fh.seek(lock_pos)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
else:  # pragma: no cover - POSIX 分支
    import fcntl

    @contextmanager
    def _file_lock(fh: Any) -> Iterator[None]:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# 进程内锁：跨线程串行化，跨平台文件锁之外再加一层，避免同进程内竞争
_mem_lock = threading.Lock()


def log_path() -> Path:
    """日志路径，可用环境变量覆盖（测试用临时文件）。"""
    override = os.getenv(_ENV_PATH)
    return Path(override).expanduser().resolve() if override else DEFAULT_PATH


@dataclass
class AuditEvent:
    ts: str
    event_id: str
    session_id: str
    client_ip: str
    action: str
    endpoint: str
    status: int
    duration_ms: int
    question: str = ""
    sql: str = ""
    account: str = ""
    cases: List[str] = field(default_factory=list)
    laws: List[str] = field(default_factory=list)
    exported_file: str = ""
    evidence_count: int = 0
    ok: bool = True
    detail: str = ""
    # 一次完整问答链路的贯穿 ID：ask/draft → execute(改 SQL) → export。
    # 同一 trace_id 的事件按时间排列，就是这条链路每一步的留痕。
    trace_id: str = ""
    draft_sql: str = ""      # 用户在对话框里看到的原始草稿 SQL
    edit_note: str = ""      # 草稿 → 实际执行 SQL 的差异摘要（没改则为空）

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def new_event_id() -> str:
    """短唯一 ID：时间戳纳秒 + 线程 ID，足够日志内去重。"""
    return f"{time.time_ns()}-{threading.get_ident()}"


def append(event: AuditEvent, path: Optional[Path] = None) -> None:
    """追加一条审计记录。文件不存在则创建；写失败抛异常由调用方决定降级策略。"""
    p = path or log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event.to_dict(), ensure_ascii=False) + "\n"
    with _mem_lock:
        with p.open("a", encoding="utf-8") as fh:
            with _file_lock(fh):
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())


def read_all(path: Optional[Path] = None, *, limit: int = 0,
             action: str = "", session_id: str = "",
             trace_id: str = "") -> List[Dict[str, Any]]:
    """读取审计记录（最新在后）；坏行跳过。limit>0 时只返回最后 N 条。
    trace_id 非空时只返回该链路的事件，用于回溯一次问答的全过程。"""
    p = path or log_path()
    if not p.exists():
        return []
    out: List[Dict[str, Any]] = []
    with p.open("r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                row = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(row, dict):
                continue
            if action and row.get("action") != action:
                continue
            if session_id and row.get("session_id") != session_id:
                continue
            if trace_id and row.get("trace_id") != trace_id:
                continue
            out.append(row)
    return out[-limit:] if limit > 0 else out


def trace(trace_id: str, path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """按时间顺序返回一次问答链路（ask/draft → execute → export）的全部留痕。"""
    rows = read_all(path, trace_id=trace_id)
    return sorted(rows, key=lambda r: (r.get("ts", ""), r.get("event_id", "")))


def summary(path: Optional[Path] = None) -> Dict[str, Any]:
    """审计日志统计摘要（供健康检查/文档展示）。"""
    rows = read_all(path)
    actions: Dict[str, int] = {}
    for r in rows:
        a = str(r.get("action", "unknown"))
        actions[a] = actions.get(a, 0) + 1
    return {
        "path": str(path or log_path()),
        "total": len(rows),
        "by_action": actions,
        "last_ts": rows[-1].get("ts") if rows else "",
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
