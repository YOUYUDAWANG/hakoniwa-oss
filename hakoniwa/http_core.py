"""「箱庭」共享 HTTP 核心原语（State / api / audit / register_error / 停服信号）。

独立于 server.py 以便所有业务子模块单向依赖 http_core，彻底消除子模块反向
`from . import server` 造成的循环导入补丁。server.py 会原样 re-export 本模块符号，
确保所有既有调用与测试 monkeypatch（如 server.state / server._SERVER）100% 兼容。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import gzip
import hashlib
import json
import logging
import re
import sys
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs

import anyio
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Match
from starlette.staticfiles import StaticFiles

from . import cluster_epoch, confirm_cards as butler_items, domains, google_oauth, live, loop, nexts, viewer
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
    oidc: Any = None
    sealer: Sealer
    nenrin: NenrinClient
    loop: loop.LoopClient | None = None
    brain: Any = None
    live: live.Live
    events_env: Any = None
    heart_scope: anyio.CancelScope | None = None
    pinned_epoch: int | None = None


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


_FOCUS_COLLECTION_MAP = {
    "person": "people", "people": "people", "goal": "goals", "goals": "goals",
    "mail": "mail", "making": "briefs", "brief": "briefs", "briefs": "briefs",
    "transaction": "transactions", "life_event": "life_events", "journal": "journal",
    "conclusion": "conclusions", "promise": "promises",
}


def _normalize_focus_context(raw: Any, *, scope: dict | None = None) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("focus_context 必须是 JSON 对象")
    out: dict[str, Any] = {}
    for key, lim in (
        ("app_id", 40),
        ("app_label", 40),
        ("kind", 40),
        ("domain", 40),
        ("collection", 40),
        ("env_id", 80),
        ("environment_id", 80),
        ("title", 160),
        ("subtitle", 200),
        ("summary", 400),
    ):
        val = str(raw.get(key) or "").strip()
        if val:
            out[key] = val[:lim]
    if out.get("domain") == "workshop_delegate" and scope == {"area": "workshop", "object": ""}:
        project = raw.get("project")
        if isinstance(project, str) and 0 < len(project.strip()) <= 128:
            out["project"] = project.strip()
    raw_id = raw.get("id")
    target_id = raw.get("target_id")
    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
        out["id"] = str(raw_id)
    elif isinstance(raw_id, str) and raw_id.strip():
        out["id"] = raw_id.strip()[:80]
    elif isinstance(target_id, int) and not isinstance(target_id, bool):
        out["id"] = str(target_id)
    elif isinstance(target_id, str) and target_id.strip():
        out["id"] = target_id.strip()[:80]
    if not out.get("collection"):
        kind_key = str(out.get("kind") or raw.get("kind") or "").strip().lower()
        domain_key = str(out.get("domain") or raw.get("domain") or "").strip().lower()
        mapped = _FOCUS_COLLECTION_MAP.get(kind_key) or _FOCUS_COLLECTION_MAP.get(domain_key)
        if mapped:
            out["collection"] = mapped
    if not out.get("title") and not out.get("app_id"):
        return None
    return out


def now():
    from . import clock
    return clock.now(state.settings.timezone)


def today():
    from . import clock
    return clock.today(state.settings.timezone)


def jobs_on() -> dict[str, bool]:
    """/health/deep 与 /api/butler/ops 共用的周期任务开关口径（规范 3）。"""
    return {
        "loop": state.loop is not None,
        "watch": state.loop is not None and bool(state.settings.loop_source_key.get_secret_value()),
        "nenrin": bool(state.settings.nenrin_key.get_secret_value()),
    }


def same_origin(request: Request) -> bool:
    """cookie 登录的改数据请求要从「箱庭」自己的页面发出来。"""
    return request.headers.get("origin") == state.settings.origin


async def _body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        b = json.loads(raw)
    except ValueError as exc:
        raise ValueError("请求体不是合法的 JSON") from exc
    if not isinstance(b, dict):
        raise ValueError("请求体必须是 JSON 对象")
    return b


async def _origin_body(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
    """未套 api() 的登录/换票接口共用：先验同源，再按 _body() 统一口径解析 JSON。"""
    if not same_origin(request):
        return None, _json(403, {"error": "forbidden", "detail": "跨站提交，不处理"})
    try:
        return await _body(request), None
    except ValueError as exc:
        return None, _json(400, {"error": "invalid", "detail": str(exc)})


_REQUEST_AUDIT: contextvars.ContextVar[dict[str, bool] | None] = contextvars.ContextVar("hakoniwa_request_audit", default=None)
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
READ_ONLY_ERROR: dict[str, str] = {"error": "read_only_mode", "detail": "当前节点处于只读备库/演练模式，禁止写入"}
READ_ONLY_ALLOWED_WRITE_PATHS: frozenset[str] = frozenset({viewer.EXCHANGE_PATH})


def is_read_only_mode() -> bool:
    return cluster_epoch.is_read_only_config(getattr(state, "settings", None))


async def claim_app_epoch(pool: Any, settings: Settings) -> int | None:
    """独立 ASGI 进程启动时认领持久化主节点代际号（若未建表则跳过，只读/standby 返回 None）。"""
    if pool is None or cluster_epoch.is_read_only_config(settings):
        return None
    async with pool.acquire() as conn:
        if await cluster_epoch.current_epoch_or_none(conn) is None:
            return None
        return await cluster_epoch.claim_startup_epoch(
            conn,
            node_role=settings.node_role,
            expected_epoch=settings.expected_epoch,
            read_only_mode=settings.read_only_mode,
            node_id=settings.node_id,
        )


class LegacyHost:
    """改名前的域名（legacy_hosts）：网页一律 301 跳到新域名（hash 里的页面浏览器会带过去）；
    /api、/mcp、/health、/internal 不跳，用 key 的 agent、中台、采集器、内部适配器与老配置照常能用。"""

    KEEP = ("/api/", "/mcp", "/health", "/internal/")

    def __init__(self, app: Any, origin: str, hosts: str):
        self.app, self.origin = app, origin.rstrip("/")
        self.hosts = {h.strip().lower() for h in hosts.split(",") if h.strip()}

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and self.hosts:
            host = next((v.decode() for k, v in scope.get("headers", []) if k == b"host"), "").split(":")[0].lower()
            path = scope.get("path", "/")
            if host in self.hosts and not path.startswith(self.KEEP):
                qs = scope.get("query_string", b"").decode()
                await RedirectResponse(self.origin + path + (f"?{qs}" if qs else ""), status_code=301)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def standard_middlewares(settings: Settings) -> list[Middleware]:
    """Core 与 5 个独立消费服务共享的统一 ASGI 中间件栈，确保鉴权、只读护栏、压缩与旧域跳转行为 100% 一致。"""
    return [
        Middleware(SafeGZipMiddleware, minimum_size=512),
        Middleware(ReadOnlyGuard),
        Middleware(viewer.ViewerGuard),
        Middleware(LegacyHost, origin=settings.origin, hosts=settings.legacy_hosts),
    ]


def _find_app_routes(app: Any) -> list[Any]:
    cur = app
    for _ in range(16):
        routes = getattr(cur, "routes", None)
        if isinstance(routes, list):
            return routes
        nxt = getattr(cur, "app", None)
        if nxt is None or nxt is cur:
            break
        cur = nxt
    return []


def _matched_endpoint(routes: list[Any], scope: dict[str, Any]) -> Any:
    for route in routes:
        match, child_scope = route.matches(scope)
        if match == Match.FULL:
            sub = getattr(route, "routes", None)
            if isinstance(sub, list):
                ep = _matched_endpoint(sub, {**scope, **child_scope})
                if ep is not None:
                    return ep
            return getattr(route, "endpoint", None)
    return None


class ReadOnlyGuard:
    """ASGI 中间件：read_only_mode=True 时拦截所有非安全写入口（含未套 api() 的登录/Webhook/OAuth/MCP），
    放行只读登录（/api/auth/view）、健康检查与显式标记 read_only_safe=True 的纯只读查询，
    并对全部放行请求绑定只读数据库事务上下文（viewer.READ_ONLY）。"""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._routes_cache: list[Any] | None = None

    def _routes(self) -> list[Any]:
        if self._routes_cache is None:
            self._routes_cache = _find_app_routes(self.app)
        return self._routes_cache

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if not is_read_only_mode():
            await self.app(scope, receive, send)
            return
        stype = scope.get("type")
        if stype == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        if stype != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "")
        allowed = (
            method in viewer.SAFE_METHODS
            or path in READ_ONLY_ALLOWED_WRITE_PATHS
            or path == "/mcp"
            or path.startswith("/mcp/")
        )
        if not allowed:
            ep = _matched_endpoint(self._routes(), scope)
            allowed = bool(getattr(ep, "_hakoniwa_read_only_safe", False))
        if not allowed:
            resp = _json(503, READ_ONLY_ERROR)
            await resp(scope, receive, send)
            return
        ro_tok = viewer.READ_ONLY.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            viewer.READ_ONLY.reset(ro_tok)


async def audit(who: Principal | None, action: str, params: dict[str, Any], result: dict[str, Any], ok: bool = True) -> None:
    if (mark := _REQUEST_AUDIT.get()) is not None:
        mark["done"] = True
    if is_read_only_mode():
        return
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
    (cluster_epoch.StaleEpochError, 503, "stale_epoch"),
    (ButlerOff, 409, "butler_off"),
    ((butler_items.ItemError, ActionError, butler_llm.LLMError, nexts.NextError, google_oauth.GoogleOAuthError), 409, "butler"),
]
_MODULE_ERRORS: list[tuple[type[BaseException], int, str]] = []


def register_error(exc_type: type[BaseException], status: int, code: str) -> None:
    """模块自己的异常映射（比如「找不到」→ 404 not_found）。在模块的 routes() 里调，不另写一个鉴权包装。"""
    _MODULE_ERRORS[:] = [e for e in _MODULE_ERRORS if e[0] is not exc_type]
    _MODULE_ERRORS.append((exc_type, status, code))


def _error_response(exc: BaseException, rejected_fields: dict[str, Any]) -> Response | None:
    for types, status, code in (*_MODULE_ERRORS, *_BUILTIN_ERRORS):
        if isinstance(exc, types):
            return _json(status, {"error": code, "detail": str(exc), **(rejected_fields if status in (400, 401, 403, 404) else {})})
    http_status = getattr(exc, "http_status", None)
    http_code = getattr(exc, "http_error_code", None)
    if isinstance(http_status, int) and isinstance(http_code, str) and http_code:
        return _json(http_status, {"error": http_code, "detail": str(exc), **(rejected_fields if http_status in (400, 401, 403, 404) else {})})
    return None


def api(
    scope: str | tuple[str, ...],
    owner_only: bool = False,
    *,
    audit_writes: bool = True,
    allow: Callable[[Principal], bool] | None = None,
    allow_hint: str = "",
    rejected_fields: dict[str, Any] | None = None,
    read_only_safe: bool = False,
) -> Callable[[Handler], Callable[[Request], Awaitable[Response]]]:
    """全仓库唯一的接口包装（规范 7）：认证、查作用域、跨站检查、只读/代际号护栏、异常翻译、改数据的请求自动留审计。"""
    req_scopes = (scope,) if isinstance(scope, str) else scope
    scope_label = " / ".join(req_scopes)
    rejected_fields = rejected_fields or {}

    def wrap(fn: Handler):
        async def endpoint(request: Request) -> Response:
            ro_mode = is_read_only_mode()
            is_write = request.method in WRITE_METHODS and not read_only_safe
            if ro_mode and is_write:
                return _json(503, READ_ONLY_ERROR)
            try:
                who = await state.auth.principal(request.headers, request.client.host if request.client else None, request.cookies)
            except AuthError as exc:
                return _json(401, {"error": "unauthorized", "detail": str(exc), **rejected_fields})
            writes = audit_writes and request.method in WRITE_METHODS and not ro_mode
            mark = {"done": False}
            token = _REQUEST_AUDIT.set(mark)
            status = 500
            try:
                if who.is_viewer and request.method not in viewer.SAFE_METHODS:
                    resp = _json(403, {"error": "read_only", "accepted": False, "detail": "这是只读旁观登录，不能改东西", **rejected_fields})
                elif request.method not in ("GET", "HEAD") and who.via in ("cookie", "access") and not same_origin(request):
                    resp = _json(403, {"error": "forbidden", "detail": "跨站提交，不处理", **rejected_fields})
                elif not who.can_any(*req_scopes) or (owner_only and who.kind != "owner"):
                    resp = _json(403, {"error": "forbidden", "detail": f"需要 {'本人登录' if owner_only else scope_label + ' 作用域'}", **rejected_fields})
                elif allow is not None and not (who.kind == "owner" or allow(who)):
                    resp = _json(403, {"error": "forbidden", "detail": allow_hint or "没有权限", **rejected_fields})
                else:
                    if is_write:
                        pinned = cluster_epoch.resolve_pinned_epoch(state)
                        nid = cluster_epoch.resolve_node_id(state)
                        if (pinned is not None or nid) and getattr(state, "pool", None) is not None:
                            try:
                                async with state.pool.acquire() as epoch_conn:
                                    await cluster_epoch.assert_writer_epoch(epoch_conn, pinned, node_id=nid)
                            except cluster_epoch.StaleEpochError as exc:
                                writes = False
                                resp = _json(503, {"error": "stale_epoch", "detail": str(exc)})
                                status = resp.status_code
                                return resp
                    ro_tok = viewer.READ_ONLY.set(True) if (who.is_viewer or ro_mode) else None
                    try:
                        resp = await fn(request, who)
                    except Exception as exc:  # noqa: BLE001
                        mapped = _error_response(exc, rejected_fields)
                        if mapped is None:
                            raise
                        resp = mapped
                    finally:
                        if ro_tok is not None:
                            viewer.READ_ONLY.reset(ro_tok)
                status = resp.status_code
                return resp
            finally:
                _REQUEST_AUDIT.reset(token)
                if writes and not mark["done"]:
                    await audit(who, f"{request.method} {request.url.path}"[:200], {}, {"status": status}, ok=status < 400)
        endpoint._hakoniwa_api = True  # type: ignore[attr-defined]
        endpoint._hakoniwa_read_only_safe = bool(read_only_safe)  # type: ignore[attr-defined]
        return endpoint
    return wrap


BUILD = str(int(time.time()))  # 每次启动换一个，页面引用的样式和脚本跟着换地址，旧缓存自然失效
_JS_IMPORT_RE = re.compile(r"(from\s+['\"])(\.\.?/[^'\"]+\.js)(['\"])")
NO_CACHE = {"Cache-Control": "no-cache", "CDN-Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_PATCHED_JS_CACHE: OrderedDict[tuple[str, int, int, str], tuple[bytes, str]] = OrderedDict()
_PATCHED_JS_CAP = 256


async def private_media(request: Request, raw: bytes, media_type: str, *, headers: dict[str, str] | None = None) -> Response:
    """仅在完成本次鉴权和内容读取后复用字节。作品不变不代表会话一直有效。"""
    digest = await asyncio.to_thread(hashlib.sha256, raw)
    etag = f'"{digest.hexdigest()}"'
    hdrs = {**NO_CACHE, **(headers or {}), "Cache-Control": "private, no-cache, must-revalidate", "ETag": etag}
    matches = request.headers.get("if-none-match", "")
    if matches.strip() == "*" or etag in {part.strip().removeprefix("W/") for part in matches.split(",")}:
        return Response(status_code=304, headers=hdrs)
    return Response(raw, media_type=media_type, headers=hdrs)


def _scope_header(scope: Any, name_lower: bytes) -> str:
    for k, v in (scope.get("headers") or ()):
        if k.lower() == name_lower:
            return v.decode("latin-1", "ignore")
    return ""


def _has_current_build_query(scope: Any) -> bool:
    raw_qs = (scope.get("query_string") or b"").decode("latin-1", "ignore")
    if not raw_qs or "v=" not in raw_qs:
        return False
    vals = parse_qs(raw_qs).get("v") or []
    return BUILD in vals


_DIST_MANIFEST_CACHE: tuple[str, int, dict[str, Any] | None] | None = None
_DIST_STALE_WARNED: set[str] = set()


def _verify_dist_inputs(static_dir: Path, mf: dict[str, Any]) -> bool:
    """校验 dist/manifest.json 记录的源码指纹是否与当前磁盘一致；任何源码变更未重建时自动回退源码，绝不静默遮蔽改动。"""
    inputs = mf.get("inputs")
    if not isinstance(inputs, dict) or not inputs:
        return True
    for rel, expected in inputs.items():
        if not isinstance(rel, str) or not isinstance(expected, str):
            return False
        fp = static_dir.joinpath(rel)
        if not fp.is_file():
            return False
        actual = hashlib.sha256(fp.read_bytes()).hexdigest()[:16]
        if actual != expected:
            return False
    return True


def _is_nonempty_dist_file(dist_dir: Path, fp: Path) -> bool:
    try:
        resolved = fp.resolve()
        return resolved.is_relative_to(dist_dir) and resolved.is_file() and resolved.stat().st_size > 0
    except OSError:
        return False


def _verify_dist_files(static_dir: Path, mf: dict[str, Any]) -> bool:
    """校验 manifest.json 声明的全量构建闭包（含所有 code-split JS 分块与懒加载 CSS）均真实存在且非空。"""
    files = mf.get("files")
    if not isinstance(files, list) or not files:
        return False
    dist_dir = static_dir.joinpath("dist").resolve()
    for rel in files:
        if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in Path(rel).parts:
            return False
        if not _is_nonempty_dist_file(dist_dir, dist_dir.joinpath(rel)):
            return False
    return True


def _dist_entries_ok(static_dir: Path, mf: dict[str, Any]) -> bool:
    dist_dir = static_dir.joinpath("dist").resolve()
    boot_css = str(mf.get("bootCss") or "")
    boot_clear_css = str(mf.get("bootClearCss") or "")
    app_js = str(mf.get("appJs") or "")
    boot_ok = boot_css.startswith("/static/dist/") and _is_nonempty_dist_file(
        dist_dir, static_dir.joinpath(boot_css.removeprefix("/static/"))
    )
    clear_ok = (not boot_clear_css) or (
        boot_clear_css.startswith("/static/dist/")
        and _is_nonempty_dist_file(dist_dir, static_dir.joinpath(boot_clear_css.removeprefix("/static/")))
    )
    app_ok = app_js.startswith("/static/dist/") and _is_nonempty_dist_file(
        dist_dir, static_dir.joinpath(app_js.removeprefix("/static/"))
    )
    return boot_ok and clear_ok and app_ok


def _load_dist_manifest(static_dir: Path) -> dict[str, Any] | None:
    global _DIST_MANIFEST_CACHE
    manifest_path = static_dir.joinpath("dist", "manifest.json")
    if not manifest_path.is_file():
        return None
    try:
        mtime_ns = manifest_path.stat().st_mtime_ns
    except OSError:
        return None
    key_dir = str(static_dir)
    if _DIST_MANIFEST_CACHE is not None and _DIST_MANIFEST_CACHE[0] == key_dir and _DIST_MANIFEST_CACHE[1] == mtime_ns:
        cached = _DIST_MANIFEST_CACHE[2]
        if cached is None:
            return None
        if _dist_entries_ok(static_dir, cached) and _verify_dist_files(static_dir, cached):
            return cached
        _DIST_MANIFEST_CACHE = None
        if key_dir not in _DIST_STALE_WARNED:
            _DIST_STALE_WARNED.add(key_dir)
            log.warning("static/dist/manifest.json 声明的分块闭包不完整，自动回退至未打包源码模式；请运行 npm run build:space 重建")
        return None
    resolved: dict[str, Any] | None = None
    try:
        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        if _dist_entries_ok(static_dir, mf):
            if not _verify_dist_files(static_dir, mf):
                if key_dir not in _DIST_STALE_WARNED:
                    _DIST_STALE_WARNED.add(key_dir)
                    log.warning("static/dist/manifest.json 声明的分块闭包不完整，自动回退至未打包源码模式；请运行 npm run build:space 重建")
            elif _verify_dist_inputs(static_dir, mf):
                resolved = mf
            elif key_dir not in _DIST_STALE_WARNED:
                _DIST_STALE_WARNED.add(key_dir)
                log.warning("static/dist/manifest.json 源码指纹已过期，自动回退至未打包源码模式；请运行 npm run build:space 重建")
    except Exception:  # noqa: BLE001
        resolved = None
    _DIST_MANIFEST_CACHE = (key_dir, mtime_ns, resolved)
    return resolved


def render_index_html(static_dir: Path) -> str:
    """读取 index.html；若 dist/manifest.json 存在且源码指纹新鲜则直出内容哈希包，否则回退源码加 ?v=BUILD。"""
    page = static_dir.joinpath("index.html").read_text(encoding="utf-8")
    mf = _load_dist_manifest(static_dir)
    if mf is not None:
        boot_css = str(mf["bootCss"])
        boot_clear_css = str(mf.get("bootClearCss") or "")
        app_js = str(mf["appJs"])
        public_mf = {k: mf[k] for k in ("appJs", "bootCss", "bootClearCss", "css") if k in mf}
        manifest_json = json.dumps(public_mf, separators=(",", ":")).replace("</", "<\\/")
        boot_links = f'<link rel="stylesheet" href="{boot_css}">'
        if boot_clear_css:
            boot_links += f'\n  <link rel="stylesheet" href="{boot_clear_css}" data-hk-space-clear-css="1">'
        page = (
            page.replace('<link rel="stylesheet" href="/static/ui/tokens.css">', boot_links)
            .replace('<link rel="stylesheet" href="/static/ui/components.css">', "")
            .replace('<link rel="stylesheet" href="/static/app.css">', "")
            .replace(
                '<script type="module" src="/static/app.js"></script>',
                f'<script type="application/json" id="hk-dist-manifest">{manifest_json}</script>\n'
                f'<script type="module" src="{app_js}"></script>',
            )
        )
        return page
    page = page.replace('/static/app.css"', f'/static/app.css?v={BUILD}"').replace('/static/app.js"', f'/static/app.js?v={BUILD}"')
    for css in ("ui/tokens.css", "ui/components.css"):
        page = page.replace(f'/static/{css}"', f'/static/{css}?v={BUILD}"')
    return page


class SafeGZipMiddleware:
    """仅对白名单缓冲型响应启用 GZip 压缩；对 SSE、音视频、Range、MCP 及任意无 Content-Length 分块流零缓冲直通。"""

    ALLOW_CT = (
        "application/json",
        "text/html",
        "text/css",
        "text/javascript",
        "application/javascript",
        "application/manifest+json",
        "image/svg+xml",
    )
    SKIP_PREFIXES = ("/api/space/stream", "/mcp")

    def __init__(self, app: Any, minimum_size: int = 512, compresslevel: int = 5):
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") == "HEAD":
            await self.app(scope, receive, send)
            return
        if "gzip" not in _scope_header(scope, b"accept-encoding").lower():
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if any(path.startswith(p) for p in self.SKIP_PREFIXES) or path.endswith("/stream") or path.endswith("/events"):
            await self.app(scope, receive, send)
            return

        start_msg: dict[str, Any] | None = None
        passthrough = False
        has_content_length = False
        chunks: list[bytes] = []

        async def wrapped_send(msg: dict[str, Any]) -> None:
            nonlocal start_msg, passthrough, has_content_length
            mtype = msg["type"]
            if mtype == "http.response.start":
                status = int(msg.get("status", 200))
                hdrs = {k.lower(): v.decode("latin-1", "ignore") for k, v in (msg.get("headers") or ())}
                ct = hdrs.get(b"content-type", "").split(";", 1)[0].strip().lower()
                has_content_length = b"content-length" in hdrs
                if (
                    status < 200
                    or status in (204, 206, 304)
                    or b"content-encoding" in hdrs
                    or b"content-range" in hdrs
                    or ct not in self.ALLOW_CT
                ):
                    passthrough = True
                    await send(msg)
                    return
                start_msg = msg
                return

            if mtype != "http.response.body" or passthrough or start_msg is None:
                await send(msg)
                return

            body = msg.get("body", b"")
            more = bool(msg.get("more_body", False))
            if more and not has_content_length and not chunks:
                passthrough = True
                await send(start_msg)
                start_msg = None
                await send(msg)
                return

            if body:
                chunks.append(body)
            if more:
                return

            raw = b"".join(chunks)
            chunks.clear()
            orig_hdrs = list(start_msg.get("headers") or ())
            if len(raw) < self.minimum_size:
                await send(start_msg)
                await send({"type": "http.response.body", "body": raw, "more_body": False})
                return
            comp = gzip.compress(raw, compresslevel=self.compresslevel)
            if len(comp) >= len(raw):
                await send(start_msg)
                await send({"type": "http.response.body", "body": raw, "more_body": False})
                return
            new_hdrs: list[tuple[bytes, bytes]] = []
            vary_seen = False
            for k, v in orig_hdrs:
                kl = k.lower()
                if kl in (b"content-length", b"content-encoding"):
                    continue
                if kl == b"vary":
                    vary_seen = True
                    vs = v.decode("latin-1", "ignore")
                    if "accept-encoding" not in vs.lower():
                        v = f"{vs}, Accept-Encoding".encode("latin-1")
                new_hdrs.append((k, v))
            if not vary_seen:
                new_hdrs.append((b"vary", b"Accept-Encoding"))
            new_hdrs.append((b"content-encoding", b"gzip"))
            new_hdrs.append((b"content-length", str(len(comp)).encode("ascii")))
            await send({**start_msg, "headers": new_hdrs})
            await send({"type": "http.response.body", "body": comp, "more_body": False})

        await self.app(scope, receive, wrapped_send)


class Static(StaticFiles):
    """对 /static/dist/ 内容哈希包启用不可变长缓存，对源码 .js 模块追加 ?v=BUILD，并对 FUSE 偶发 I/O 错误返回 503。"""

    async def get_response(self, path: str, scope: Any) -> Response:
        try:
            clean = (path or "").lstrip("/")
            if clean.startswith("lab/") and ".." not in clean.split("/"):
                base_dir = Path(self.directory or "").resolve()
                cand = (base_dir / clean.rstrip("/")).resolve()
                if cand.is_relative_to(base_dir) and cand.is_dir() and (cand / "index.html").is_file():
                    rel = cand.relative_to(base_dir).as_posix()
                    raw_path = str(scope.get("path") or "")
                    if not raw_path.endswith("/"):
                        qs = (scope.get("query_string") or b"").decode("latin-1")
                        safe_target = f"/static/{rel}/" + (f"?{qs}" if qs else "")
                        return RedirectResponse(safe_target, status_code=307)
                    path = f"{rel}/index.html"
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
        req_path = str(scope.get("path") or "")
        is_dist_asset = ("/dist/" in req_path or "dist" in p.parts) and p.name != "manifest.json"
        if is_dist_asset and p.suffix.lower() in (".js", ".css", ".woff2", ".woff", ".ttf"):
            resp = super().file_response(full_path, stat_result, scope, status_code=status_code)
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp
        versioned = _has_current_build_query(scope)
        if p.suffix == ".js":
            ck = (str(p), int(stat_result.st_mtime_ns), int(stat_result.st_size), BUILD)
            hit = _PATCHED_JS_CACHE.get(ck)
            if hit is not None:
                _PATCHED_JS_CACHE.move_to_end(ck)
                patched_bytes, etag = hit
            else:
                text = p.read_text(encoding="utf-8")
                patched_bytes = _JS_IMPORT_RE.sub(rf"\1\2?v={BUILD}\3", text).encode("utf-8")
                etag = f'"{hashlib.sha1(patched_bytes).hexdigest()[:20]}"'
                _PATCHED_JS_CACHE[ck] = (patched_bytes, etag)
                while len(_PATCHED_JS_CACHE) > _PATCHED_JS_CAP:
                    _PATCHED_JS_CACHE.popitem(last=False)
            hdrs = {
                "Cache-Control": "private, max-age=31536000, immutable" if versioned else "no-cache",
                "CDN-Cache-Control": "no-store",
                "ETag": etag,
                "X-Content-Type-Options": "nosniff",
            }
            inm = _scope_header(scope, b"if-none-match")
            if inm and (inm.strip() == "*" or etag in {x.strip().removeprefix("W/") for x in inm.split(",")}):
                return Response(status_code=304, headers=hdrs)
            return Response(patched_bytes, status_code=status_code, media_type="text/javascript; charset=utf-8", headers=hdrs)
        resp = super().file_response(full_path, stat_result, scope, status_code=status_code)
        if p.suffix.lower() in (".webp", ".png", ".svg", ".jpg", ".jpeg"):
            resp.headers["Cache-Control"] = "public, max-age=86400"
        elif versioned and p.suffix.lower() in (".css", ".woff2", ".woff", ".ttf"):
            resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
            resp.headers["CDN-Cache-Control"] = "no-store"
        else:
            resp.headers["Cache-Control"] = "no-cache"
            resp.headers["CDN-Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp
