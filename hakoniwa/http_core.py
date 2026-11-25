"""「箱庭」共享 HTTP 核心原语（State / api / audit / register_error / 停服信号）。

独立于 server.py 以便所有业务子模块单向依赖 http_core，彻底消除子模块反向
`from . import server` 造成的循环导入补丁。server.py 会原样 re-export 本模块符号，
确保所有既有调用与测试 monkeypatch（如 server.state / server._SERVER）100% 兼容。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.staticfiles import StaticFiles

from . import confirm_cards as butler_items, domains, live, loop, mail, music, nexts, viewer
from .auth import AuthError, Authenticator, Principal, ScopeError
from .brain import llm as butler_llm
from .card_actions import ActionError
from .confirm_cards import ButlerOff
from .config import Settings
from .nenrin import NenrinClient, NenrinError
from .passkeys import Passkeys
from .seal import SealError, Sealer

log = logging.getLogger("hakoniwa")


class State:
    settings: Settings
    pool: Any
    auth: Authenticator
    passkeys: Passkeys
    sealer: Sealer
    nenrin: NenrinClient
    loop: loop.LoopClient | None = None
    brain: Any = None
    live: live.Live
    events_env: Any = None
    heart_scope: anyio.CancelScope | None = None


state = State()

STOP_POLL = 0.5
_SERVER: Any = None


def server_stopping() -> bool:
    """uvicorn 收到停止信号后为真。同时兼容测试对 server._SERVER 的 monkeypatch，不触发反向 import。"""
    srv = _SERVER
    if srv is None:
        srv_mod = sys.modules.get("hakoniwa.server")
        if srv_mod is not None:
            srv = getattr(srv_mod, "_SERVER", None)
    return bool(srv is not None and getattr(srv, "should_exit", False))


def stop_aware_receive(receive, poll: float | None = None):
    """包一层 ASGI receive：服务进入停止状态时返回 http.disconnect，让挂着不动的长连接自己收尾。"""
    async def wrapped():
        task = asyncio.ensure_future(receive())
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=poll if poll is not None else STOP_POLL)
                if done:
                    return task.result()
                if server_stopping():
                    task.cancel()
                    return {"type": "http.disconnect"}
        except BaseException:
            task.cancel()
            raise
    return wrapped


async def run_until_stopping(app, scope, receive, send, poll: float | None = None) -> None:
    """跑一个 ASGI 请求；服务进入停止状态就主动结束它：已开始的响应补一个结尾，还没开始的回 503。"""
    started = completed = False

    async def tracked(message):
        nonlocal started, completed
        if message["type"] == "http.response.start":
            started = True
        elif message["type"] == "http.response.body" and not message.get("more_body", False):
            completed = True
        await send(message)

    async with anyio.create_task_group() as tg:
        async def watch():
            interval = poll if poll is not None else STOP_POLL
            while not server_stopping():
                await anyio.sleep(interval)
            tg.cancel_scope.cancel()

        tg.start_soon(watch)
        await app(scope, stop_aware_receive(receive, poll), tracked)
        tg.cancel_scope.cancel()
    if completed:
        return
    with contextlib.suppress(Exception):
        if started:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        else:
            await JSONResponse({"error": "restarting", "detail": "服务正在重启，稍后重连"}, status_code=503)(scope, receive, send)


def _json(status: int, payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def now():
    from . import clock
    return clock.now(state.settings.timezone)


def today():
    from . import clock
    return clock.today(state.settings.timezone)


def same_origin(request: Request) -> bool:
    """cookie 登录的改数据请求要从「箱庭」自己的页面发出来。"""
    return request.headers.get("origin") == state.settings.origin


async def _body(request: Request) -> dict[str, Any]:
    try:
        b = await request.json()
    except ValueError:
        return {}
    return b if isinstance(b, dict) else {}


_REQUEST_AUDIT: contextvars.ContextVar[dict[str, bool] | None] = contextvars.ContextVar("hakoniwa_request_audit", default=None)
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


async def audit(who: Principal | None, action: str, params: dict[str, Any], result: dict[str, Any], ok: bool = True) -> None:
    if (mark := _REQUEST_AUDIT.get()) is not None:
        mark["done"] = True
    ro = viewer.READ_ONLY.set(False)
    try:
        async with state.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO audit_log(actor, action, params, result, ok) VALUES ($1, $2, $3, $4, $5)",
                who.actor if who else "anonymous",
                action,
                params,
                result,
                ok,
            )
    except Exception:  # noqa: BLE001 — 审计写不进不该挡住请求
        log.exception("audit failed")
    finally:
        viewer.READ_ONLY.reset(ro)


Handler = Callable[[Request, Principal], Awaitable[Response]]

_BUILTIN_ERRORS: list[tuple[type[BaseException] | tuple[type[BaseException], ...], int, str]] = [
    (ScopeError, 403, "forbidden"),
    (NenrinError, 502, "nenrin"),
    (domains.Conflict, 409, "conflict"),
    ((domains.Invalid, ValueError), 400, "invalid"),
    (SealError, 503, "seal"),
    (ButlerOff, 409, "butler_off"),
    ((butler_items.ItemError, ActionError, butler_llm.LLMError, nexts.NextError, mail.MailError), 409, "butler"),
    (music.MusicError, 502, "music"),
]
_MODULE_ERRORS: list[tuple[type[BaseException], int, str]] = []


def register_error(exc_type: type[BaseException], status: int, code: str) -> None:
    """模块自己的异常映射（比如「找不到」→ 404 not_found）。在模块的 routes() 里调，不另写一个鉴权包装。"""
    _MODULE_ERRORS[:] = [e for e in _MODULE_ERRORS if e[0] is not exc_type]
    _MODULE_ERRORS.append((exc_type, status, code))


def _error_response(exc: BaseException) -> Response | None:
    for types, status, code in (*_MODULE_ERRORS, *_BUILTIN_ERRORS):
        if isinstance(exc, types):
            return _json(status, {"error": code, "detail": str(exc)})
    return None


def api(
    scope: str | tuple[str, ...],
    owner_only: bool = False,
    *,
    audit_writes: bool = True,
    allow: Callable[[Principal], bool] | None = None,
    allow_hint: str = "",
) -> Callable[[Handler], Callable[[Request], Awaitable[Response]]]:
    """全仓库唯一的接口包装（规范 7）：认证、查作用域、跨站检查、异常翻译、改数据的请求自动留审计。"""
    req_scopes = (scope,) if isinstance(scope, str) else scope
    scope_label = " / ".join(req_scopes)

    def wrap(fn: Handler):
        async def endpoint(request: Request) -> Response:
            try:
                who = await state.auth.principal(request.headers, request.client.host if request.client else None, request.cookies)
            except AuthError as exc:
                return _json(401, {"error": "unauthorized", "detail": str(exc)})
            writes = audit_writes and request.method in WRITE_METHODS
            mark = {"done": False}
            token = _REQUEST_AUDIT.set(mark)
            status = 500
            try:
                if request.method not in ("GET", "HEAD") and who.via == "cookie" and not same_origin(request):
                    resp = _json(403, {"error": "forbidden", "detail": "跨站提交，不处理"})
                elif not who.can_any(*req_scopes) or (owner_only and who.kind != "owner"):
                    resp = _json(403, {"error": "forbidden", "detail": f"需要 {'本人登录' if owner_only else scope_label + ' 作用域'}"})
                elif allow is not None and not (who.kind == "owner" or allow(who)):
                    resp = _json(403, {"error": "forbidden", "detail": allow_hint or "没有权限"})
                else:
                    try:
                        resp = await fn(request, who)
                    except Exception as exc:  # noqa: BLE001
                        mapped = _error_response(exc)
                        if mapped is None:
                            raise
                        resp = mapped
                status = resp.status_code
                return resp
            finally:
                _REQUEST_AUDIT.reset(token)
                if writes and not mark["done"]:
                    await audit(who, f"{request.method} {request.url.path}"[:200], {}, {"status": status}, ok=status < 400)
        return endpoint
    return wrap


BUILD = str(int(time.time()))  # 每次启动换一个，页面引用的样式和脚本跟着换地址，旧缓存自然失效
_JS_IMPORT_RE = re.compile(r"(from\s+['\"])(\.\.?/[^'\"]+\.js)(['\"])")
NO_CACHE = {"Cache-Control": "no-cache", "CDN-Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class Static(StaticFiles):
    """对 .js 模块里的相对 import 自动追加 ?v=BUILD，并对 FUSE 挂载偶发 I/O 错误返回 503 而非 500 堆栈。"""

    async def get_response(self, path: str, scope: Any) -> Response:
        try:
            return await super().get_response(path, scope)
        except OSError as exc:
            log.warning("static file io error for %s: %s", path, exc)
            return JSONResponse(
                {"error": "storage_unavailable", "detail": "静态资源存储暂时不可用，请稍后重试"},
                status_code=503,
                headers=NO_CACHE,
            )

    def file_response(self, full_path: Any, stat_result: Any, scope: Any, status_code: int = 200) -> Response:
        p = Path(full_path)
        if p.suffix == ".js":
            text = p.read_text(encoding="utf-8")
            patched = _JS_IMPORT_RE.sub(rf"\1\2?v={BUILD}\3", text)
            return Response(patched, status_code=status_code, media_type="text/javascript; charset=utf-8", headers=NO_CACHE)
        resp = super().file_response(full_path, stat_result, scope, status_code=status_code)
        if p.suffix.lower() in (".webp", ".png", ".svg", ".jpg", ".jpeg"):
            resp.headers["Cache-Control"] = "public, max-age=86400"
        else:
            resp.headers["Cache-Control"] = "no-cache"
            resp.headers["CDN-Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp
