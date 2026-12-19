"""极轻量「单契约多入口」业务动作原语（无注册中心、无插件运行时、零新依赖）。

同一业务动作只写一份校验、权限边界、PostgreSQL 事务与提交后状态广播契约，
由 HTTP 路由（ui）、MCP 工具（mcp）、交互卡片（card）与顺手提议（offer）共用。
"""

from __future__ import annotations

import contextvars
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import Any, AsyncIterator, Awaitable, Callable

import asyncpg

from .auth import Principal, ScopeError
from .streams import publish_space_event

_INT64_MAX = 9_223_372_036_854_775_807


@dataclass
class _EventFrame:
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    conns: list[asyncpg.Connection] = field(default_factory=list)


_DEFERRED_EVENTS: contextvars.ContextVar[_EventFrame | None] = contextvars.ContextVar(
    "hakoniwa_deferred_space_events", default=None,
)


def pos_int(raw: Any, label: str, *, err_cls: type[Exception] = ValueError) -> int:
    """严格解析正整数 ID（拒绝 bool、Unicode 上标数字如 ²、负数、0 与 int64 溢出）。"""
    if isinstance(raw, bool):
        raise err_cls(f"{label} 必须是正整数")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s or not s.isascii() or not s.isdigit():
            raise err_cls(f"{label} 必须是正整数")
        val = int(s)
    else:
        raise err_cls(f"{label} 必须是正整数")
    if val <= 0 or val > _INT64_MAX:
        raise err_cls(f"{label} 必须是有效正整数")
    return val


def escape_like(text: str) -> str:
    """转义 PostgreSQL LIKE/ILIKE 通配符（\\、%、_），配合 ESCAPE '\\' 防通配符误撞。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ActionNotFound(LookupError):
    """目标业务对象不存在或不属于声明的父级边界（HTTP → 404，MCP → ToolError，卡片 → ActionError）。"""


@dataclass(frozen=True)
class ActionContext:
    """宿主入口签发的不可伪造调用上下文（绝不采信业务入参里的 caller / actor / source）。"""

    caller: str                 # "ui" | "mcp" | "card" | "offer"
    principal: Principal        # 已认证主体（owner / key / butler）
    today: date                 # 按用户时区算出的今天（clock.today）
    actor_override: str = ""    # 兼容仅传 actor 字符串的历史调用方（如 offers）
    sealer: Any = None          # 封存集合加解密句柄（由宿主注入，绝不从业务入参读取）

    @property
    def actor(self) -> str:
        if self.actor_override:
            return self.actor_override
        return "butler" if self.principal.kind == "butler" else self.principal.actor

    @property
    def source(self) -> str:
        if self.caller == "mcp":
            return "mcp"
        if self.caller == "card":
            return "butler"
        if self.caller == "offer":
            return "offer"
        return "web" if self.principal.kind == "owner" else "api"


@dataclass(frozen=True)
class ActionResult:
    data: dict[str, Any]
    echo: dict[str, Any] | None = None
    should_echo: bool = True
    audit_params: dict[str, Any] = field(default_factory=dict)
    audit_result: dict[str, Any] = field(default_factory=dict)


def emit_space_event(event_type: str, payload: dict[str, Any], *, conn: asyncpg.Connection | None = None) -> None:
    """若当前处于 flush_events_after_commit() 缓冲帧内则暂存待提交后广播，否则立即广播。"""
    frame = _DEFERRED_EVENTS.get()
    if frame is not None:
        if conn is not None and conn not in frame.conns:
            frame.conns.append(conn)
        frame.events.append((event_type, payload))
    else:
        publish_space_event(event_type, payload)


@asynccontextmanager
async def flush_events_after_commit(
    conn: asyncpg.Connection | None = None,
) -> AsyncIterator[list[tuple[str, dict[str, Any]]]]:
    """包裹外层 DB 事务或嵌套 savepoint（async with flush_events_after_commit(conn), conn.transaction():）：
    - 嵌套调用使用独立子缓冲，仅内层正常退出才并入父缓冲；内层 savepoint 回滚时整批丢弃，绝不污染外层；
    - 最外层退出时校验绑定连接已退出事务，若误写为 `conn.transaction(), flush_events_after_commit()` 顺序则清空缓冲并报错。"""
    parent = _DEFERRED_EVENTS.get()
    if parent is None and conn is not None and conn.is_in_transaction():
        raise RuntimeError("flush_events_after_commit(conn) 必须包在最外层 conn.transaction() 之外，防止回滚或未提交时泄漏假 SSE")
    frame = _EventFrame(conns=[conn] if conn is not None else [])
    tok = _DEFERRED_EVENTS.set(frame)
    try:
        yield frame.events
    except BaseException:
        frame.events.clear()
        raise
    else:
        if parent is not None:
            parent.events.extend(frame.events)
            for c in frame.conns:
                if c not in parent.conns:
                    parent.conns.append(c)
        else:
            if any(c.is_in_transaction() for c in frame.conns):
                frame.events.clear()
                raise RuntimeError("flush_events_after_commit() 必须包在最外层 conn.transaction() 之外（退出时事务仍未提交，已丢弃缓冲 SSE）")
            for event_type, payload in frame.events:
                publish_space_event(event_type, payload)
    finally:
        _DEFERRED_EVENTS.reset(tok)


@asynccontextmanager
async def savepoint(conn: asyncpg.Connection) -> AsyncIterator[list[tuple[str, dict[str, Any]]]]:
    """嵌套 SAVEPOINT 组合原语：内部先入子事件帧，SAVEPOINT 失败回滚时整批丢弃不污染外层。"""
    async with flush_events_after_commit(conn) as events, conn.transaction():
        yield events


@dataclass(frozen=True)
class DomainAction:
    """单个业务动作的唯一契约：可见入口 + 作用域边界 + 参数校验 + 事务执行 + 提交后广播。"""

    name: str
    visibility: frozenset[str]
    scope: str                                                                # "read" | "write"
    validate: Callable[[dict[str, Any]], dict[str, Any]]
    execute: Callable[[asyncpg.Connection, ActionContext, dict[str, Any]], Awaitable[ActionResult]]
    echo_collection: str | None = None
    sealed: bool = False

    def authorize(self, ctx: ActionContext) -> None:
        if ctx.caller not in self.visibility:
            raise ScopeError(f"入口 {ctx.caller} 不允许执行动作 {self.name}")
        who = ctx.principal
        if self.sealed and who.kind not in ("owner", "butler") and not who.can("sealed"):
            raise ScopeError("需要 sealed 作用域")
        if self.scope == "read":
            if who.kind not in ("owner", "butler") and not who.can("read"):
                raise ScopeError("需要 read 作用域")
            return
        if self.scope == "write":
            # 2026-11-23 ref：MCP 常规可逆写放行经桥接收窄后的 nijika 主脑，HTTP/ui 仍严格要求 write。
            allowed = (
                who.kind in ("owner", "butler")
                or who.can("write")
                or (ctx.caller == "mcp" and who.can("nijika"))
            )
            if not allowed:
                raise ScopeError("需要 write 作用域")
            return
        raise ValueError(f"未知动作作用域：{self.scope}")

    async def run(self, conn: asyncpg.Connection, ctx: ActionContext, raw: dict[str, Any]) -> ActionResult:
        self.authorize(ctx)
        cleaned = self.validate(raw)
        if self.scope != "write":
            return await self.execute(conn, ctx, cleaned)
        in_outer_tx = conn.is_in_transaction()
        outer_frame = _DEFERRED_EVENTS.get()
        if in_outer_tx and outer_frame is None:
            raise RuntimeError(f"动作 {self.name} 在外层事务中执行时必须由 flush_events_after_commit() 包裹，防止回滚泄漏假 SSE")
        # 仅当已在外部事务中执行时向帧登记 conn（确保 outer_flush() -> pool.acquire() 场景不会在退出后误触已归还连接）
        async with flush_events_after_commit(conn if in_outer_tx else None) as deferred:
            async with conn.transaction():
                res = await self.execute(conn, ctx, cleaned)
            if self.echo_collection is not None and res.should_echo:
                # 内部若通过 domains.create/update 产生了同名裸事件，用带 action 与实体 ID 的精确事件替换，避免重复广播
                deferred[:] = [
                    ev for ev in deferred
                    if not (ev[0] == "resource_changed" and ev[1] == {"collection": self.echo_collection})
                ]
                payload = {"collection": self.echo_collection, "action": self.name, **(res.echo or {})}
                deferred.append(("resource_changed", payload))
        return res
