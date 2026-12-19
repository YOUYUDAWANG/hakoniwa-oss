"""Cinema 独立 ASGI 服务启动入口（Step 5.2 PR 3：物理拆仓前的独立运行时边界）。

对外提供：
- `GET /health`：独立服务健康探活；
- `/api/cinema/*`：复用 `cinema.routes()` 全部面向客户端/网页的放映厅与库外点播接口；
- `POST /internal/cinema/watching-now`：受 `X-Hakoniwa-Internal-Token` 保护的实时观影脉搏端点；
- `POST /internal/cinema/mcp-op`：受 `X-Hakoniwa-Internal-Token` 保护的虹夏影音 MCP 能力端点；
  涉及洗版/清理/热榜开启的拍板卡提案仅返回结构化 `card_proposal` 载荷，不直接写入核心 `butler_items`；
- `POST /internal/cinema/maintain`：受 `X-Hakoniwa-Internal-Token` 保护的已拍板片库整理执行与撤销端点；
- `POST /internal/cinema/routine`：受 `X-Hakoniwa-Internal-Token` 保护的 Cinema 域影音例行执行端点；
- `POST /internal/cinema/discovery-tick`：受 `X-Hakoniwa-Internal-Token` 保护的探索入库后台队列巡检端点。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date, datetime
import hmac
import logging
from typing import Any

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import auth, cinema, cinema_discovery, cinema_mcp, cinema_media, cinema_providers, clock, cluster_epoch, http_core, live, maintain_card_bridge, oidc as oidc_mod, space_control
from .auth import Authenticator, Principal
from .config import Settings, get_settings
from .db import create_pool, migrate
from .http_core import _body, _json
from .passkeys import Passkeys
from .seal import Sealer

log = logging.getLogger("hakoniwa.cinema_app")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
SHUTDOWN_GRACE_SECONDS = 10


class _CinemaBrainShim:
    """独立 Cinema 服务内供 `cinema.routes()` 与 `cinema_discovery.dispatch()` 复用的最小运行时垫片。"""

    def __init__(self, settings: Settings, pool: Any = None, spawn: Any = None) -> None:
        self.settings = settings
        self.pool = pool
        self.spawn = spawn

    def now_fn(self) -> datetime:
        return clock.now(self.settings.timezone)


@dataclass
class CinemaRuntimeState:
    settings: Settings
    pool: Any = None
    sealer: Sealer = field(default_factory=lambda: Sealer(""))
    passkeys: Passkeys | None = None
    oidc: Any = None
    auth: Authenticator | None = None
    brain: Any = None
    live: Any = None
    cinema_transport: Any = None
    cinema_media_transport: Any = None
    cinema_extras_transport: Any = None
    pinned_epoch: int | None = None


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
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
    return _read_secret(getattr(settings, "cinema_internal_token", ""))


def _verify_internal_token(request: Request, expected_token: str) -> Response | None:
    """常量时间比对内部服务令牌；未配置时强制拒绝，绝不裸奔。"""
    if not expected_token:
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_token_not_configured",
                "detail": "Cinema 内部鉴权令牌未配置，拒绝访问内部端点",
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


def _parse_live_item_ids(raw: Any) -> set[str] | dict[str, set[str]] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        out: dict[str, set[str]] = {}
        for k, v in raw.items():
            if isinstance(v, list):
                out[str(k)] = {str(x) for x in v if str(x or "").strip()}
        return out
    if isinstance(raw, list):
        return {str(x) for x in raw if str(x or "").strip()}
    raise ValueError("live_item_ids 必须是列表、对象或 null")


def _parse_iso_datetime(raw: Any, tz_name: str) -> datetime:
    if raw in (None, ""):
        return clock.now(tz_name)
    try:
        dt = datetime.fromisoformat(str(raw).strip())
    except ValueError as exc:
        raise ValueError("now 必须是合法的 ISO-8601 时间戳") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=clock.now(tz_name).tzinfo)
    return dt


async def _defer_maintain_card(
    _conn: Any,
    _sealer: Any,
    _today_d: date,
    proposal: dict[str, Any],
) -> dict[str, Any]:
    """独立 Cinema 服务不直写核心 `butler_items`，返回结构化提案载荷交由核心侧加密落盘。"""
    return {
        "ok": True,
        "requires_confirm": True,
        "executed": False,
        "persisted": False,
        "confirm_item_id": None,
        "batch_id": proposal["batch_id"],
        "item_count": len((proposal.get("raw_action") or {}).get("items") or []),
        "card_proposal": proposal,
    }


def _bind_http_core_state(cst: CinemaRuntimeState) -> None:
    http_core.state.settings = cst.settings
    http_core.state.pool = cst.pool
    http_core.state.sealer = cst.sealer
    if cst.passkeys is not None:
        http_core.state.passkeys = cst.passkeys
    http_core.state.oidc = cst.oidc
    if cst.auth is not None:
        http_core.state.auth = cst.auth
    if cst.brain is not None:
        http_core.state.brain = cst.brain
    if cst.live is not None:
        http_core.state.live = cst.live
    if cst.cinema_transport is not None:
        http_core.state.cinema_transport = cst.cinema_transport
    if cst.cinema_media_transport is not None:
        http_core.state.cinema_media_transport = cst.cinema_media_transport
    if cst.cinema_extras_transport is not None:
        http_core.state.cinema_extras_transport = cst.cinema_extras_transport
    http_core.state.pinned_epoch = cst.pinned_epoch


def create_cinema_app(
    settings: Settings | None = None,
    *,
    internal_token: str | None = None,
    pool: Any = None,
    sealer: Sealer | None = None,
    cinema_transport: Any = None,
    cinema_media_transport: Any = None,
    cinema_extras_transport: Any = None,
    run_migrations: bool = False,
) -> Starlette:
    """构建独立 Cinema ASGI 应用，包含 `/health`、`/api/cinema/*` 与受令牌保护的 `/internal/cinema/*`。"""
    s = settings or get_settings()
    expected_token = _read_expected_token(s, internal_token)
    eff_sealer = sealer if sealer is not None else Sealer(_read_secret(getattr(s, "seal_key", "")))
    cst = CinemaRuntimeState(
        settings=s,
        pool=pool,
        sealer=eff_sealer,
        brain=_CinemaBrainShim(s, pool=pool),
        live=live.Live(s),
        cinema_transport=cinema_transport,
        cinema_media_transport=cinema_media_transport,
        cinema_extras_transport=cinema_extras_transport,
    )

    if pool is not None:
        cst.passkeys = Passkeys(pool, s)
        cst.oidc = oidc_mod.OIDCAuth(s)
        cst.auth = Authenticator(pool, s, cst.passkeys, cst.oidc)
        if getattr(http_core.state, "pool", None) is None:
            _bind_http_core_state(cst)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        owns_pool = False
        ro_mode = cluster_epoch.is_read_only_config(s)
        if cst.pool is None:
            if run_migrations and not ro_mode:
                applied = await migrate(s.dsn)
                if applied:
                    log.info("cinema_app migrations applied: %s", applied)
            cst.pool = await create_pool(s.dsn, s.db_pool_min, s.db_pool_max, s.timezone)
            owns_pool = True
        cst.passkeys = Passkeys(cst.pool, s)
        cst.oidc = oidc_mod.OIDCAuth(s)
        cst.auth = Authenticator(cst.pool, s, cst.passkeys, cst.oidc)
        cst.live = live.Live(s)
        cinema_providers.register_cinema_providers()
        maintain_card_bridge.register_maintain_card_bridge()
        space_control.register_live_session_probes()
        cst.pinned_epoch = await http_core.claim_app_epoch(cst.pool, s)
        try:
            async with anyio.create_task_group() as tg:
                cst.brain = _CinemaBrainShim(s, pool=cst.pool, spawn=None if ro_mode else tg.start_soon)
                _bind_http_core_state(cst)
                app.state.cinema_state = cst
                try:
                    yield
                finally:
                    tg.cancel_scope.cancel()
        finally:
            cst.pinned_epoch = None
            if owns_pool:
                http_core.state.pinned_epoch = None
            if owns_pool and cst.pool is not None:
                await cst.pool.close()
                cst.pool = None

    async def cinema_health(request: Request) -> JSONResponse:
        cur: CinemaRuntimeState = request.app.state.cinema_state
        ro = cluster_epoch.is_read_only_config(cur.settings)
        if cur.pool is None:
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-cinema", "error": "pool_not_ready", "read_only": ro},
                status_code=503,
            )
        try:
            async with cur.pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            return JSONResponse({"ok": True, "service": "hakoniwa-cinema", "read_only": ro})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-cinema", "error": type(exc).__name__, "read_only": ro},
                status_code=503,
            )

    async def internal_watching_now(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: CinemaRuntimeState = request.app.state.cinema_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "cinema_unavailable", "detail": "Cinema 数据库连接池未就绪"})
        try:
            now_dt = _parse_iso_datetime(body.get("now"), cur.settings.timezone)
            hours = float(body.get("hours") if body.get("hours") is not None else 2.0)
            live_ids = _parse_live_item_ids(body.get("live_item_ids"))
        except (ValueError, TypeError) as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        async with cur.pool.acquire() as conn:
            text = await cinema.watching_now(conn, now_dt, hours=hours, live_item_ids=live_ids)
        return _json(200, {"ok": True, "text": text})

    internal_watching_now._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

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
            now_dt = _parse_iso_datetime(body.get("now"), request.app.state.cinema_state.settings.timezone)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: CinemaRuntimeState = request.app.state.cinema_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "cinema_unavailable", "detail": "Cinema 数据库连接池未就绪"})
        raw_ep = body.get("episode")
        ep_val = int(raw_ep) if raw_ep is not None and not isinstance(raw_ep, bool) else None
        raw_rid = body.get("run_id")
        run_id_val = int(raw_rid) if isinstance(raw_rid, int) and not isinstance(raw_rid, bool) else None
        try:
            out = await cinema_mcp.nijika_cinema_op(
                cur,
                who,
                op=op,
                title=str(body.get("title") or ""),
                pick=int(body.get("pick") or 1),
                limit=int(body.get("limit") or 0),
                q=str(body.get("q") or ""),
                season=body.get("season"),
                tmdb_id=body.get("tmdb_id"),
                enabled=body.get("enabled"),
                movie=body.get("movie"),
                tv=body.get("tv"),
                anime=body.get("anime"),
                times=str(body.get("times") or ""),
                weekdays=str(body.get("weekdays") or ""),
                routine_id=body.get("routine_id"),
                action_json=str(body.get("action_json") or ""),
                view=str(body.get("view") or ""),
                item_id=str(body.get("item_id") or ""),
                action=str(body.get("action") or ""),
                sort=str(body.get("sort") or ""),
                watched=str(body.get("watched") or ""),
                genre=str(body.get("genre") or ""),
                year=str(body.get("year") or ""),
                kind=str(body.get("kind") or ""),
                offset=int(body.get("offset") or 0),
                mood=str(body.get("mood") or ""),
                max_minutes=int(body.get("max_minutes") or 0),
                staging_root=str(body.get("staging_root") or ""),
                library_folder=str(body.get("library_folder") or ""),
                episode=ep_val,
                run_id=run_id_val,
                now_dt=now_dt,
                create_card_fn=_defer_maintain_card,
            )
        except (auth.ScopeError, PermissionError) as exc:
            return _json(403, {"ok": False, "error": "forbidden", "detail": str(exc)})
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        return _json(200, _json_safe(out))

    async def internal_maintain(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: CinemaRuntimeState = request.app.state.cinema_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "cinema_unavailable", "detail": "Cinema 数据库连接池未就绪"})
        kind = str(body.get("kind") or "").strip().lower()
        try:
            async with cur.pool.acquire() as conn:
                if kind == "execute":
                    action = body.get("action")
                    if not isinstance(action, dict):
                        return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 action 对象"})
                    actor = str(body.get("actor") or "owner").strip() or "owner"
                    msg, undo_payload, meta = await cinema_mcp.execute_cinema_maintain_local(
                        conn, cur, action, actor=actor,
                    )
                    return _json(200, _json_safe({"ok": True, "message": msg, "undo": undo_payload, "meta": meta}))
                if kind == "undo":
                    undo_payload = body.get("undo")
                    if not isinstance(undo_payload, dict):
                        return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 undo 对象"})
                    msg = await cinema_mcp.undo_cinema_maintain_local(conn, cur, undo_payload)
                    return _json(200, {"ok": True, "message": msg})
        except cinema_media.CinemaMediaOff as exc:
            return _json(503, {"ok": False, "error": "cinema_media_off", "detail": str(exc)})
        except (cinema_media.CinemaMediaError, ValueError) as exc:
            return _json(400, {"ok": False, "error": "cinema_maintain", "detail": str(exc)})
        return _json(400, {"ok": False, "error": "invalid", "detail": "kind 只能是 execute 或 undo"})

    async def internal_routine(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: CinemaRuntimeState = request.app.state.cinema_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "cinema_unavailable", "detail": "Cinema 数据库连接池未就绪"})
        action = body.get("action")
        if not isinstance(action, dict):
            return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 action 对象"})
        owner = str(body.get("owner") or "owner").strip()[:80] or "owner"
        raw_day = str(body.get("day") or "").strip()
        try:
            day_d = date.fromisoformat(raw_day) if raw_day else clock.today(cur.settings.timezone)
        except ValueError:
            return _json(400, {"ok": False, "error": "invalid", "detail": "day 必须是 YYYY-MM-DD"})
        async with cur.pool.acquire() as conn:
            out = await cinema_mcp.run_cinema_media_routine_local(conn, cur, action, owner=owner, day=day_d)
        return _json(200, _json_safe(out))

    async def internal_discovery_tick(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        cur: CinemaRuntimeState = request.app.state.cinema_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "cinema_unavailable", "detail": "Cinema 数据库连接池未就绪"})
        has_media = bool(getattr(cur.settings, "cinema_media_ssh", "")) or cur.cinema_media_transport is not None
        if not has_media:
            return _json(200, {"ok": True, "dispatched": False, "processed": 0})
        if cur.brain is not None and getattr(cur.brain, "spawn", None) is not None and cur.cinema_media_transport is None:
            cinema_discovery.dispatch(cur.brain)
            return _json(200, {"ok": True, "dispatched": True})
        media_client = cinema_media.Client(cur.settings, transport=cur.cinema_media_transport)
        processed = 0
        while await cinema_discovery.process_one(cur.pool, media_client):
            processed += 1
        return _json(200, {"ok": True, "dispatched": True, "processed": processed})

    routes = [
        Route("/health", cinema_health, methods=["GET"]),
        Route("/internal/cinema/watching-now", internal_watching_now, methods=["POST"]),
        Route("/internal/cinema/mcp-op", internal_mcp_op, methods=["POST"]),
        Route("/internal/cinema/maintain", internal_maintain, methods=["POST"]),
        Route("/internal/cinema/routine", internal_routine, methods=["POST"]),
        Route("/internal/cinema/discovery-tick", internal_discovery_tick, methods=["POST"]),
        *cinema.routes(),
    ]
    mw = http_core.standard_middlewares(s)
    app = Starlette(routes=routes, lifespan=lifespan, middleware=mw)
    app.state.cinema_state = cst
    return app


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = uvicorn.Config(
        create_cinema_app(s),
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
