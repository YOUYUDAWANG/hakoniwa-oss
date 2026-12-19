"""Mail 独立 ASGI 服务启动入口（Step 5.5 PR 4：全部 5 个消费 App 物理拆仓前的独立运行时边界）。

对外提供：
- `GET /health`：独立服务健康探活；
- `/api/mail*`、`/api/mailbox*` 与 `/api/connect/gmail/start`：复用 `mail_http.routes()` 全部纯邮箱路由
  （真实发信仍严格锁定在面向主人的 `@api("mail", owner_only=True)` 外部路由，10 秒撤回队列与 `sending -> unknown` 零降级）；
- 受 `X-Hakoniwa-Internal-Token` 常量时间比对保护的 `/internal/mail/*` 内部端点（**零发信端点**）：
  - `POST /internal/mail/mcp-op`：只读查信/草稿(`pending`)/待办结办/分流规则/发件箱查看（严禁任何 send / queue_send / flush）；
  - `POST /internal/mail/card-action`：拍板卡 `mail_done` 校验、结办与 `mail_reopen` 撤销；
  - `POST /internal/mail/projection`：`today` / `info_today` / `mailbox_today` / `health` 只读聚合；
  - `POST /internal/mail/threads/sync`：刷新 `mail_threads` 投影；
  - `POST /internal/mail/cache/invalidate`：清空线索同步水位缓存；
- 独立 `lifespan` 承接 `mail_realtime.run_mail_realtime`（及开启 `background_loops` 时的 `mail.run_mail`）。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
import hmac
import logging
from typing import Any

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import (
    auth,
    clock,
    cluster_epoch,
    domain_hooks,
    fx as _fx,
    http_core,
    mail,
    mail_http,
    mail_mcp,
    mail_realtime,
    mail_threads,
    oidc as oidc_mod,
    ops_health,
)
from .auth import Authenticator, Principal
from .brain import llm as butler_llm
from .config import Settings, get_settings
from .db import create_pool, migrate
from .http_core import _body, _json
from .mail import MailError
from .passkeys import Passkeys
from .seal import Sealer

log = logging.getLogger("hakoniwa.mail_app")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
SHUTDOWN_GRACE_SECONDS = 10


class _MailBrainShim:
    """独立 Mail 服务内供 `mail_http` 与 `mail.sync_and_extract` 复用的最小运行时垫片。"""

    def __init__(
        self,
        settings: Settings,
        pool: Any = None,
        sealer: Sealer | None = None,
        spawn: Any = None,
        transport: Any = None,
    ) -> None:
        self.settings = settings
        self.pool = pool
        self.sealer = sealer if sealer is not None else Sealer("")
        self.spawn = spawn
        self.transport = transport

    def now_fn(self) -> datetime:
        return clock.now(self.settings.timezone)

    async def config(self) -> butler_llm.Config:
        if self.pool is None:
            return butler_llm.Config()
        async with self.pool.acquire() as conn:
            return await butler_llm.load_config(conn, self.sealer)


@dataclass
class MailRuntimeState:
    settings: Settings
    pool: Any = None
    sealer: Sealer = field(default_factory=lambda: Sealer(""))
    passkeys: Passkeys | None = None
    oidc: Any = None
    auth: Authenticator | None = None
    brain: Any = None
    google_transport: Any = None
    llm_transport: Any = None
    img_proxy_transport: Any = None
    unsubscribe_transport: Any = None
    pinned_epoch: int | None = None


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in value]
    return value


def _read_secret(raw: Any) -> str:
    if hasattr(raw, "get_secret_value"):
        return str(raw.get_secret_value() or "").strip()
    return str(raw or "").strip()


def _read_expected_token(settings: Settings, explicit_token: str | None) -> str:
    if explicit_token is not None:
        return str(explicit_token).strip()
    return _read_secret(getattr(settings, "mail_internal_token", ""))


def _verify_internal_token(request: Request, expected_token: str) -> Response | None:
    """常量时间比对内部服务令牌；未配置时强制拒绝，绝不裸奔。"""
    if not expected_token:
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_token_not_configured",
                "detail": "Mail 内部鉴权令牌未配置，拒绝访问内部端点",
            },
        )
    provided = (request.headers.get(INTERNAL_TOKEN_HEADER) or "").strip()
    if not provided:
        return _json(
            401,
            {
                "ok": False,
                "error": "internal_unauthorized",
                "detail": f"缺少 {INTERNAL_TOKEN_HEADER} 请求头",
            },
        )
    if not hmac.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8")):
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_forbidden",
                "detail": "内部鉴权令牌无效",
            },
        )
    return None


def _principal_from_payload(raw: Any) -> Principal:
    if not isinstance(raw, dict):
        raise ValueError("principal 必须是 JSON 对象")
    kind = str(raw.get("kind") or "").strip()
    name = str(raw.get("name") or "").strip()
    if kind not in ("owner", "key", "viewer") or not name:
        raise ValueError("principal 缺少合法的 kind 或 name")
    raw_scopes = raw.get("scopes")
    if raw_scopes is None:
        scopes: frozenset[str] = frozenset()
    elif isinstance(raw_scopes, list):
        scopes = frozenset(str(s).strip() for s in raw_scopes if str(s or "").strip())
    else:
        raise ValueError("principal.scopes 必须是字符串列表")
    via = str(raw.get("via") or "key").strip() or "key"
    raw_kid = raw.get("key_id")
    key_id = int(raw_kid) if isinstance(raw_kid, int) and not isinstance(raw_kid, bool) else None
    return Principal(kind=kind, name=name, scopes=scopes, via=via, key_id=key_id)


def _bind_http_core_state(mst: MailRuntimeState) -> None:
    http_core.state.settings = mst.settings
    http_core.state.pool = mst.pool
    http_core.state.sealer = mst.sealer
    if mst.passkeys is not None:
        http_core.state.passkeys = mst.passkeys
    http_core.state.oidc = mst.oidc
    if mst.auth is not None:
        http_core.state.auth = mst.auth
    if mst.brain is not None:
        http_core.state.brain = mst.brain
    if mst.google_transport is not None:
        http_core.state.google_transport = mst.google_transport
    if mst.llm_transport is not None:
        http_core.state.llm_transport = mst.llm_transport
    if mst.img_proxy_transport is not None:
        http_core.state.img_proxy_transport = mst.img_proxy_transport
    if mst.unsubscribe_transport is not None:
        http_core.state.unsubscribe_transport = mst.unsubscribe_transport
    http_core.state.pinned_epoch = mst.pinned_epoch


def create_mail_app(
    settings: Settings | None = None,
    *,
    internal_token: str | None = None,
    pool: Any = None,
    sealer: Sealer | None = None,
    google_transport: Any = None,
    llm_transport: Any = None,
    run_migrations: bool = False,
    start_realtime: bool = True,
) -> Starlette:
    """构建独立 Mail ASGI 应用，包含 `/health`、全部纯邮箱路由与受令牌保护的 `/internal/mail/*`（零发信端点）。"""
    s = settings or get_settings()
    expected_token = _read_expected_token(s, internal_token)
    eff_sealer = sealer if sealer is not None else Sealer(_read_secret(getattr(s, "seal_key", "")))
    mst = MailRuntimeState(
        settings=s,
        pool=pool,
        sealer=eff_sealer,
        brain=_MailBrainShim(s, pool=pool, sealer=eff_sealer, transport=llm_transport),
        google_transport=google_transport,
        llm_transport=llm_transport,
    )

    if pool is not None:
        mst.passkeys = Passkeys(pool, s)
        mst.oidc = oidc_mod.OIDCAuth(s)
        mst.auth = Authenticator(pool, s, mst.passkeys, mst.oidc)
        if getattr(http_core.state, "pool", None) is None:
            _bind_http_core_state(mst)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        owns_pool = False
        ro_mode = cluster_epoch.is_read_only_config(s)
        if mst.pool is None:
            if run_migrations and not ro_mode:
                applied = await migrate(s.dsn)
                if applied:
                    log.info("mail_app migrations applied: %s", applied)
            mst.pool = await create_pool(s.dsn, s.db_pool_min, s.db_pool_max, s.timezone)
            owns_pool = True
        mst.passkeys = Passkeys(mst.pool, s)
        mst.oidc = oidc_mod.OIDCAuth(s)
        mst.auth = Authenticator(mst.pool, s, mst.passkeys, mst.oidc)
        domain_hooks.install_mail_domain_hooks()
        mail.set_post_sync_hook(mail_threads.sync_threads)
        mail_http.register_oauth_callback()
        bound_ops_pool = False
        if owns_pool or ops_health.get_pool() is None:
            ops_health.bind_pool(mst.pool)
            bound_ops_pool = True
        if owns_pool:
            _fx.bind_pool(mst.pool)
        mst.pinned_epoch = await http_core.claim_app_epoch(mst.pool, s)
        try:
            async with anyio.create_task_group() as tg:
                mst.brain = _MailBrainShim(
                    s,
                    pool=mst.pool,
                    sealer=mst.sealer,
                    spawn=None if ro_mode else tg.start_soon,
                    transport=mst.llm_transport,
                )
                _bind_http_core_state(mst)
                if not ro_mode:
                    if start_realtime:
                        tg.start_soon(mail_realtime.run_mail_realtime, mst.pool, mst.sealer)
                    if s.background_loops:
                        tg.start_soon(mail.run_mail, mst.pool, mst.sealer, mst.brain)
                app.state.mail_state = mst
                try:
                    yield
                finally:
                    tg.cancel_scope.cancel()
        finally:
            mst.pinned_epoch = None
            if bound_ops_pool:
                ops_health.bind_pool(None)
            if owns_pool:
                _fx.bind_pool(None)
                http_core.state.pinned_epoch = None
            if owns_pool and mst.pool is not None:
                await mst.pool.close()
                mst.pool = None

    async def mail_health(request: Request) -> JSONResponse:
        cur: MailRuntimeState = request.app.state.mail_state
        ro = cluster_epoch.is_read_only_config(cur.settings)
        if cur.pool is None:
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-mail", "error": "pool_not_ready", "read_only": ro},
                status_code=503,
            )
        try:
            async with cur.pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            return JSONResponse({"ok": True, "service": "hakoniwa-mail", "read_only": ro})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-mail", "error": type(exc).__name__, "read_only": ro},
                status_code=503,
            )

    async def internal_mcp_op(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        op = str(body.get("op") or "").strip()
        if not op:
            return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 op 参数"})
        try:
            who = _principal_from_payload(body.get("principal"))
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MailRuntimeState = request.app.state.mail_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "mail_unavailable", "detail": "Mail 数据库连接池未就绪"})
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        try:
            out = await mail_mcp.mail_mcp_op_local(cur, who, op=op, params=params)
        except (auth.ScopeError, PermissionError) as exc:
            return _json(403, {"ok": False, "error": "forbidden", "detail": str(exc)})
        except MailError as exc:
            return _json(400, {"ok": False, "error": "mail", "detail": str(exc)})
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        return _json(200, _json_safe(out))

    async def internal_card_action(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MailRuntimeState = request.app.state.mail_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "mail_unavailable", "detail": "Mail 数据库连接池未就绪"})
        kind = str(body.get("kind") or "").strip().lower()
        raw_ids = body.get("ids")
        if not isinstance(raw_ids, list):
            return _json(400, {"ok": False, "error": "invalid", "detail": "ids 必须是字符串列表"})
        ids = [str(x).strip() for x in raw_ids if str(x or "").strip()]
        async with cur.pool.acquire() as conn:
            if kind == "check_done":
                open_ids = sorted(await mail_mcp.check_mail_done_ids_local(conn, ids))
                return _json(200, {"ok": True, "open_ids": open_ids})
            if kind == "done":
                marked = await mail_mcp.execute_mail_done_local(conn, ids)
                return _json(200, {"ok": True, "marked": marked})
            if kind == "reopen":
                reopened = await mail_mcp.reopen_mail_done_local(conn, ids)
                return _json(200, {"ok": True, "reopened": reopened})
        return _json(400, {"ok": False, "error": "invalid", "detail": "kind 只能是 check_done、done 或 reopen"})

    async def internal_projection(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MailRuntimeState = request.app.state.mail_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "mail_unavailable", "detail": "Mail 数据库连接池未就绪"})
        kind = str(body.get("kind") or "today").strip().lower()
        raw_today = str(body.get("today") or "").strip()
        try:
            today_d = date.fromisoformat(raw_today) if raw_today else clock.today(cur.settings.timezone)
        except ValueError:
            return _json(400, {"ok": False, "error": "invalid", "detail": "today 必须是 YYYY-MM-DD"})
        async with cur.pool.acquire() as conn:
            if kind == "today":
                data = await mail_mcp.today_projection_local(conn, cur.sealer, today_d)
                return _json(200, {"ok": True, "data": _json_safe(data)})
            if kind == "info_today":
                data = await mail_mcp.info_today_local(conn, cur.sealer, today_d)
                return _json(200, {"ok": True, "data": _json_safe(data)})
            if kind == "mailbox_today":
                data = await mail_mcp.mailbox_today_local(conn, cur.sealer)
                return _json(200, {"ok": True, "data": _json_safe(data)})
            if kind == "health":
                try:
                    stale_after = float(body.get("stale_after") if body.get("stale_after") is not None else 960.0)
                except (TypeError, ValueError):
                    return _json(400, {"ok": False, "error": "invalid", "detail": "stale_after 必须是数字"})
                data = await mail_mcp.health_probe_local(conn, stale_after)
                return _json(200, {"ok": True, "data": _json_safe(data)})
        return _json(400, {"ok": False, "error": "invalid", "detail": "kind 只能是 today、info_today、mailbox_today 或 health"})

    internal_projection._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_threads_sync(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MailRuntimeState = request.app.state.mail_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "mail_unavailable", "detail": "Mail 数据库连接池未就绪"})
        account = str(body.get("account") or "").strip() or None
        thread_key = str(body.get("thread_key") or "").strip() or None
        allow_skip = bool(body.get("allow_watermark_skip", False))
        async with cur.pool.acquire() as conn:
            await mail_mcp.sync_threads_local(
                conn,
                account=account,
                thread_key=thread_key,
                sealer=cur.sealer,
                allow_watermark_skip=allow_skip,
            )
        mail_mcp.invalidate_sync_cache_local()
        return _json(200, {"ok": True, "synced": True})

    async def internal_cache_invalidate(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        mail_mcp.invalidate_sync_cache_local()
        return _json(200, {"ok": True, "invalidated": True})

    internal_cache_invalidate._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    routes = [
        Route("/health", mail_health, methods=["GET"]),
        Route("/internal/mail/mcp-op", internal_mcp_op, methods=["POST"]),
        Route("/internal/mail/card-action", internal_card_action, methods=["POST"]),
        Route("/internal/mail/projection", internal_projection, methods=["POST"]),
        Route("/internal/mail/threads/sync", internal_threads_sync, methods=["POST"]),
        Route("/internal/mail/cache/invalidate", internal_cache_invalidate, methods=["POST"]),
        *mail_http.routes(),
    ]
    mw = http_core.standard_middlewares(s)
    app = Starlette(routes=routes, lifespan=lifespan, middleware=mw)
    app.state.mail_state = mst
    return app


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = uvicorn.Config(
        create_mail_app(s),
        host=s.host,
        port=s.port,
        log_config=None,
        access_log=False,
        proxy_headers=True,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
    )
    uvicorn.Server(cfg).run()


if __name__ == "__main__":
    main()
