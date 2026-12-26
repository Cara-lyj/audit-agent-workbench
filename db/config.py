"""双库配置与连接工厂（数据库接入的统一收口）。

两个逻辑账户：
    internal — 内部库（往期案例、法规版本、法条、标签、底稿信息）
    client   — 客户库（甲方业务数据 DWD）

当前用 SQLite 文件实现。接 MySQL / Oracle / 国产数据库时，
业务代码（query 层 / agent）不用改，只需在本文件做两件事：
    1. 改 DATABASES 里对应账户的 driver / 连接参数；
    2. 在 _DRIVERS 里注册该驱动的 connect 实现与方言（占位符 / 只读语句）。

用法：
    from db.config import db_path, connect, connect_path

    connect("internal")              # 按账户名取连接（推荐）
    connect_path(some_path)          # 按路径取连接（测试用临时库 / 兼容旧调用）
    db_path("internal")              # SQLite 库文件路径（仅 SQLite 驱动）
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from db import dialect as _dialect_mod

ROOT = Path(__file__).resolve().parents[1]

# 两个账户的配置。driver 决定 connect() 走哪条分支。
# SQLite 只需 path；MySQL / Oracle / 国产库填 host/port/user/password/database。
DATABASES: dict[str, dict[str, Any]] = {
    "internal": {
        "driver": os.getenv("AUDIT_INTERNAL_DRIVER", "sqlite"),
        "path": ROOT / "db" / "audit_internal.db",
        "host": os.getenv("AUDIT_INTERNAL_HOST", ""),
        "port": os.getenv("AUDIT_INTERNAL_PORT", ""),
        "user": os.getenv("AUDIT_INTERNAL_USER", ""),
        "password": os.getenv("AUDIT_INTERNAL_PASSWORD", ""),
        "database": os.getenv("AUDIT_INTERNAL_NAME", "audit_internal"),
        "service_name": os.getenv("AUDIT_INTERNAL_SERVICE", ""),
        "description": "内部库：往期案例、法规版本、法条、标签、底稿信息",
    },
    "client": {
        "driver": os.getenv("AUDIT_CLIENT_DRIVER", "sqlite"),
        "path": ROOT / "db" / "audit_client.db",
        "host": os.getenv("AUDIT_CLIENT_HOST", ""),
        "port": os.getenv("AUDIT_CLIENT_PORT", ""),
        "user": os.getenv("AUDIT_CLIENT_USER", ""),
        "password": os.getenv("AUDIT_CLIENT_PASSWORD", ""),
        "database": os.getenv("AUDIT_CLIENT_NAME", "audit_client"),
        "service_name": os.getenv("AUDIT_CLIENT_SERVICE", ""),
        "description": "客户库：甲方业务数据 DWD",
    },
}

ACCOUNT_NAMES = tuple(DATABASES)


@dataclass(frozen=True)
class Dialect:
    """SQL 方言差异：接新驱动时在这里声明，业务 SQL 用 qmark 占位符即可。

    实际实现集中在 db/dialect.py，这里做一层薄封装方便外部引用。
    """

    name: str
    placeholder: str = "?"          # 业务 SQL 统一写 ?，由适配层按需转换
    readonly_prefix: str = "PRAGMA query_only = ON"  # 只读连接的初始化语句


_SQLITE_DIALECT = Dialect("sqlite")

def _sqlite_connect(cfg: dict[str, Any], readonly: bool) -> Any:
    # 统一转绝对路径：sqlite 的 file:// URI 不接受相对路径
    path = Path(cfg["path"]).expanduser().resolve()
    if readonly:
        if not path.exists():
            raise FileNotFoundError(f"数据库不存在：{path}")
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    if readonly:
        conn.execute(_SQLITE_DIALECT.readonly_prefix)
    conn.row_factory = sqlite3.Row
    return conn


def _dsn(cfg: dict[str, Any]) -> str:
    """Oracle host:port/service；达梦走 dmPython 的关键字参数，不用 DSN。"""
    host = str(cfg.get("host") or "127.0.0.1")
    port = str(cfg.get("port") or ("1521" if cfg["driver"] == "oracle" else "5236"))
    service = str(cfg.get("service_name") or cfg.get("database") or "")
    return f"{host}:{port}/{service}"


def _oracle_connect(cfg: dict[str, Any], readonly: bool) -> Any:
    try:
        import oracledb  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Oracle 驱动未安装。请执行 pip install python-oracledb "
            "（Thin 模式无需 Oracle 客户端）后重试。") from exc
    conn = oracledb.connect(
        user=cfg.get("user") or "", password=cfg.get("password") or "",
        dsn=_dsn(cfg))
    if readonly:
        # 只读事务：即使静态检查被绕过，数据库层也不允许写入提交
        conn.execute("SET TRANSACTION READ ONLY")
    return conn


def _dameng_connect(cfg: dict[str, Any], readonly: bool) -> Any:
    try:
        import dmPython  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "达梦驱动未安装。请先安装达梦官方 Python 驱动 dmPython "
            "（随 DM8 客户端提供，或 pip install dmPython）后重试。") from exc
    conn = dmPython.connect(
        host=cfg.get("host") or "127.0.0.1",
        port=int(cfg.get("port") or 5236),
        user=cfg.get("user") or "",
        password=cfg.get("password") or "",
        database=cfg.get("database") or "")
    if readonly:
        conn.execute("SET TRANSACTION READ ONLY")
    return conn


# 驱动注册处：新增数据库时在此登记 (连接函数, 方言)。
_DRIVERS: dict[str, tuple[Callable[[dict[str, Any], bool], Any], Dialect]] = {
    "sqlite": (_sqlite_connect, _SQLITE_DIALECT),
    "oracle": (_oracle_connect, Dialect("oracle", ":1", "SET TRANSACTION READ ONLY")),
    "dameng": (_dameng_connect, Dialect("dameng", ":1", "SET TRANSACTION READ ONLY")),
}


def _config(name: str) -> dict[str, Any]:
    if name not in DATABASES:
        raise ValueError(f"未知数据库账户 {name!r}，可选：{', '.join(ACCOUNT_NAMES)}")
    return DATABASES[name]


def db_path(name: str) -> Path:
    """返回 SQLite 库文件路径。非 SQLite 驱动调用会报错。"""
    cfg = _config(name)
    if cfg["driver"] != "sqlite":
        raise ValueError(f"账户 {name!r} 的驱动是 {cfg['driver']!r}，没有本地文件路径")
    return Path(cfg["path"])


def account_for(name: str) -> str:
    """暴露账户名给需要在连接上标注方言的调用方。"""
    _config(name)
    return name


def dialect(name: str = "internal") -> Any:
    """取账户所用驱动的方言实现（详见 db/dialect.py）。"""
    cfg = _config(name)
    driver = cfg["driver"]
    if driver not in _DRIVERS:
        raise NotImplementedError(f"驱动 {driver!r} 尚未在 db/config.py 的 _DRIVERS 注册")
    return _dialect_mod.get(driver)


def connect(name: str = "internal", *, readonly: bool = False) -> Any:
    """按账户名取一个数据库连接。

    name: internal 或 client
    readonly: 只读模式，适合查询层使用。
    """
    cfg = _config(name)
    driver = cfg["driver"]
    if driver not in _DRIVERS:
        raise NotImplementedError(
            f"账户 {name!r} 配置了 {driver!r} 驱动，但尚未在 _DRIVERS 注册连接实现。"
            f"接入位置：db/config.py 的 _DRIVERS。"
        )
    return _DRIVERS[driver][0](cfg, readonly)


def connect_path(path: str | Path, *, readonly: bool = True, account: str | None = None) -> Any:
    """按路径取连接——给现有查询层与测试临时库用的兼容入口。

    逻辑：若 path 指向某个已知账户的库文件，且该账户配置了非 SQLite 驱动，
    则转交 connect(account)；否则按 SQLite 直连（测试的临时库都走这条）。

    这样业务层统一经过本工厂，接真实数据库时只需改 DATABASES[_account] 的驱动，
    不必逐处改 sqlite3.connect。
    """
    p = Path(path).expanduser().resolve()
    resolved = account
    if resolved is None:
        for name, cfg in DATABASES.items():
            if cfg["driver"] == "sqlite" and \
                    Path(cfg["path"]).expanduser().resolve() == p:
                resolved = name
                break
    if resolved is not None and DATABASES[resolved]["driver"] != "sqlite":
        return connect(resolved, readonly=readonly)
    # 本地 / 临时库：SQLite 直连，沿用 _sqlite_connect 的只读与方言设置
    return _sqlite_connect({"path": p}, readonly)


def describe() -> dict[str, dict[str, Any]]:
    """给前端 / 健康检查用的脱敏配置摘要（不返回密码）。"""
    return {
        name: {
            "driver": cfg["driver"],
            "database": cfg["database"],
            "description": cfg["description"],
            "path": str(cfg["path"]) if cfg["driver"] == "sqlite" else "",
        }
        for name, cfg in DATABASES.items()
    }
