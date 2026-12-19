"""Music 独立 ASGI 服务启动入口（Step 5.3 PR 3：物理拆仓前的独立运行时边界）。

对外提供：
- `GET /health`：独立服务健康探活；
- `/api/music/*`：复用 `music_http` + `music_online` + `music_artist` + `music_song_art_v2` 全部纯音乐路由；
- `POST /internal/music/now-playing`：受 `X-Hakoniwa-Internal-Token` 保护的实时播放心跳查询端点；
- `POST /internal/music/context`：受 `X-Hakoniwa-Internal-Token` 保护的单曲上下文与歌评渲染端点；
- `POST /internal/music/song-focus`：受 `X-Hakoniwa-Internal-Token` 保护的聚焦歌曲与歌词状态摘要端点；
- `POST /internal/music/session-check`：受 `X-Hakoniwa-Internal-Token` 保护的播放器会话校验端点；
- `POST /internal/music/mcp-op`：受 `X-Hakoniwa-Internal-Token` 保护的虹夏音乐 MCP 全部 13 个能力端点；
- `POST /internal/music/routine-ingest`：受 `X-Hakoniwa-Internal-Token` 保护的影音例行自动带歌执行端点。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date, datetime
import hmac
import logging
from typing import Any
from zoneinfo import ZoneInfo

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
    control_park,
    day_page,
    gallery_runtime_adapter,
    http_core,
    live,
    music,
    music_artist,
    music_http,
    music_mcp,
    music_online,
    music_providers,
    music_song_art,
    music_song_art_v2,
    music_talk,
    oidc as oidc_mod,
    ops_health,
    wish_radar,
)
from .auth import Authenticator, Principal
from .brain import llm as butler_llm
from .config import Settings, get_settings
from .db import create_pool, migrate
from .http_core import _body, _json
from .passkeys import Passkeys
from .seal import Sealer

log = logging.getLogger("hakoniwa.music_app")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
SHUTDOWN_GRACE_SECONDS = 10


class _MusicBrainShim:
    """独立 Music 服务内供 `music_mcp` / `music_picks` / `music_song_art` 复用的最小运行时垫片。"""

    def __init__(
        self,
        settings: Settings,
        pool: Any = None,
        sealer: Sealer | None = None,
        spawn: Any = None,
    ) -> None:
        self.settings = settings
        self.pool = pool
        self.sealer = sealer if sealer is not None else Sealer("")
        self.spawn = spawn

    def now_fn(self) -> datetime:
        return clock.now(self.settings.timezone)

    async def config(self) -> butler_llm.Config:
        if self.pool is None:
            return butler_llm.Config()
        async with self.pool.acquire() as conn:
            return await butler_llm.load_config(conn, self.sealer)


@dataclass
class MusicRuntimeState:
    settings: Settings
    pool: Any = None
    sealer: Sealer = field(default_factory=lambda: Sealer(""))
    passkeys: Passkeys | None = None
    oidc: Any = None
    auth: Authenticator | None = None
    brain: Any = None
    live: Any = None
    music_transport: Any = None
    music_media_transport: Any = None
    online_transport: Any = None
    lore_transport: Any = None
    llm_transport: Any = None
    gallery_internal_transport: Any = None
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
    return _read_secret(getattr(settings, "music_internal_token", ""))


def _verify_internal_token(request: Request, expected_token: str) -> Response | None:
    """常量时间比对内部服务令牌；未配置时强制拒绝，绝不裸奔。"""
    if not expected_token:
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_token_not_configured",
                "detail": "Music 内部鉴权令牌未配置，拒绝访问内部端点",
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


def _parse_zone(raw_tz: Any, fallback_tz: str) -> ZoneInfo:
    name = str(raw_tz or "").strip() or fallback_tz or "Asia/Tokyo"
    try:
        return ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"非法时区：{name}") from exc


def _bind_http_core_state(mst: MusicRuntimeState) -> None:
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
    if mst.live is not None:
        http_core.state.live = mst.live
    if mst.music_transport is not None:
        http_core.state.music_transport = mst.music_transport
    if mst.music_media_transport is not None:
        http_core.state.music_media_transport = mst.music_media_transport
    if mst.online_transport is not None:
        http_core.state.online_transport = mst.online_transport
    if mst.lore_transport is not None:
        http_core.state.lore_transport = mst.lore_transport
    if mst.llm_transport is not None:
        http_core.state.llm_transport = mst.llm_transport
    http_core.state.pinned_epoch = mst.pinned_epoch


def create_music_app(
    settings: Settings | None = None,
    *,
    internal_token: str | None = None,
    pool: Any = None,
    sealer: Sealer | None = None,
    music_transport: Any = None,
    music_media_transport: Any = None,
    online_transport: Any = None,
    lore_transport: Any = None,
    llm_transport: Any = None,
    run_migrations: bool = False,
) -> Starlette:
    """构建独立 Music ASGI 应用，包含 `/health`、全部 `/api/music/*` 与受令牌保护的 `/internal/music/*`。"""
    s = settings or get_settings()
    expected_token = _read_expected_token(s, internal_token)
    eff_sealer = sealer if sealer is not None else Sealer(_read_secret(getattr(s, "seal_key", "")))
    mst = MusicRuntimeState(
        settings=s,
        pool=pool,
        sealer=eff_sealer,
        brain=_MusicBrainShim(s, pool=pool, sealer=eff_sealer),
        live=live.Live(s),
        music_transport=music_transport,
        music_media_transport=music_media_transport,
        online_transport=online_transport,
        lore_transport=lore_transport,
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
                    log.info("music_app migrations applied: %s", applied)
            mst.pool = await create_pool(s.dsn, s.db_pool_min, s.db_pool_max, s.timezone)
            owns_pool = True
        mst.passkeys = Passkeys(mst.pool, s)
        mst.oidc = oidc_mod.OIDCAuth(s)
        mst.auth = Authenticator(mst.pool, s, mst.passkeys, mst.oidc)
        mst.live = live.Live(s)
        music_providers.register_music_providers()
        # 确保独立进程内控制泊车、日页读桥与 SSRF 防护注册就绪（导入即注册，显式引用保活）
        assert control_park is not None and day_page is not None and wish_radar is not None
        bound_ops_pool = False
        if owns_pool or ops_health.get_pool() is None:
            ops_health.bind_pool(mst.pool)
            bound_ops_pool = True
        if owns_pool or gallery_runtime_adapter._RUNTIME_STATE is None:  # noqa: SLF001
            gallery_runtime_adapter.set_runtime_state(mst)
        mst.pinned_epoch = await http_core.claim_app_epoch(mst.pool, s)
        try:
            async with anyio.create_task_group() as tg:
                mst.brain = _MusicBrainShim(
                    s,
                    pool=mst.pool,
                    sealer=mst.sealer,
                    spawn=None if ro_mode else tg.start_soon,
                )
                _bind_http_core_state(mst)
                if not ro_mode:
                    try:
                        async with mst.pool.acquire() as conn:
                            await music_song_art.backfill_atelier(conn, mst.sealer)
                    except Exception:  # noqa: BLE001
                        log.exception("music_app: song_art 回填画桌出错")
                    try:
                        await music_song_art.resume_pending(mst)
                    except Exception:  # noqa: BLE001
                        log.exception("music_app: song_art 重启后接着画出错")
                app.state.music_state = mst
                try:
                    yield
                finally:
                    tg.cancel_scope.cancel()
        finally:
            mst.pinned_epoch = None
            if bound_ops_pool:
                ops_health.bind_pool(None)
            if owns_pool:
                http_core.state.pinned_epoch = None
            if owns_pool and mst.pool is not None:
                await mst.pool.close()
                mst.pool = None

    async def music_health(request: Request) -> JSONResponse:
        cur: MusicRuntimeState = request.app.state.music_state
        ro = cluster_epoch.is_read_only_config(cur.settings)
        if cur.pool is None:
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-music", "error": "pool_not_ready", "read_only": ro},
                status_code=503,
            )
        try:
            async with cur.pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            return JSONResponse({"ok": True, "service": "hakoniwa-music", "read_only": ro})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-music", "error": type(exc).__name__, "read_only": ro},
                status_code=503,
            )

    async def internal_now_playing(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MusicRuntimeState = request.app.state.music_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "music_unavailable", "detail": "Music 数据库连接池未就绪"})
        raw_owner = body.get("owner")
        owner = str(raw_owner).strip() if raw_owner not in (None, "") else None
        async with cur.pool.acquire() as conn:
            playing = await music_talk.now_playing(conn, owner)
        return _json(200, {"ok": True, "now_playing": _json_safe(playing)})

    internal_now_playing._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_context(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MusicRuntimeState = request.app.state.music_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "music_unavailable", "detail": "Music 数据库连接池未就绪"})
        song = body.get("song")
        if not isinstance(song, dict) or not str(song.get("title") or "").strip():
            return _json(400, {"ok": False, "error": "invalid", "detail": "缺少合法的 song 对象"})
        owner = str(body.get("owner") or "owner").strip() or "owner"
        exact_version = bool(body.get("exact_version", True))
        try:
            tz = _parse_zone(body.get("timezone"), cur.settings.timezone)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        async with cur.pool.acquire() as conn:
            out = await music_mcp.build_music_context_local(
                conn, cur.sealer, owner=owner, song=song, tz=tz, exact_version=exact_version,
            )
        return _json(200, _json_safe({"ok": True, "rendered": out["rendered"], "notes": out["notes"]}))

    internal_context._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_song_focus(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MusicRuntimeState = request.app.state.music_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "music_unavailable", "detail": "Music 数据库连接池未就绪"})
        focus_ctx = body.get("focus_context") if isinstance(body.get("focus_context"), dict) else None
        async with cur.pool.acquire() as conn:
            line = await music_talk.song_focus_line(conn, focus_ctx)
        return _json(200, {"ok": True, "line": line})

    internal_song_focus._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_session_check(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MusicRuntimeState = request.app.state.music_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "music_unavailable", "detail": "Music 数据库连接池未就绪"})
        raw_sid = body.get("session_id")
        actor = str(body.get("actor") or "").strip()
        if not actor:
            return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 actor 参数"})
        try:
            max_age = max(1, min(int(body.get("max_age_seconds") or 15), 300))
            async with cur.pool.acquire() as conn:
                music_ctx = await music_mcp.verify_music_session_local(
                    conn, raw_sid, actor, max_age_seconds=max_age,
                )
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        return _json(200, {"ok": True, "music": music_ctx})

    internal_session_check._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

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
        cur: MusicRuntimeState = request.app.state.music_state
        try:
            who = _principal_from_payload(body.get("principal"))
            now_dt = _parse_iso_datetime(body.get("now"), cur.settings.timezone)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "music_unavailable", "detail": "Music 数据库连接池未就绪"})
        raw_dur = body.get("duration")
        dur_val = float(raw_dur) if raw_dur is not None and not isinstance(raw_dur, bool) else None
        raw_img = body.get("image_id")
        img_val = int(raw_img) if isinstance(raw_img, int) and not isinstance(raw_img, bool) else None
        try:
            out = await music_mcp.nijika_music_op(
                cur,
                who,
                op=op,
                limit=int(body.get("limit") or 20),
                days=int(body.get("days") or 30),
                direction=str(body.get("direction") or ""),
                song_id=str(body.get("song_id") or ""),
                lyrics=body.get("lyrics") if body.get("lyrics") is not None else "",
                note=str(body.get("note") or ""),
                position=str(body.get("position") or "next"),
                source=str(body.get("source") or ""),
                q=str(body.get("q") or ""),
                ref=str(body.get("ref") or ""),
                title=str(body.get("title") or ""),
                artist=str(body.get("artist") or ""),
                album=str(body.get("album") or ""),
                cover_of=str(body.get("cover_of") or ""),
                why=str(body.get("why") or ""),
                duration=dur_val,
                confirmed=bool(body.get("confirmed", False)),
                action=str(body.get("action") or ""),
                seconds=float(body.get("seconds") or 0),
                volume=float(body.get("volume") if body.get("volume") is not None else 0.5),
                kind=str(body.get("kind") or ""),
                variant=str(body.get("variant") or ""),
                subject=str(body.get("subject") or ""),
                style=str(body.get("style") or ""),
                cast=body.get("cast"),
                count=body.get("count"),
                favorites=body.get("favorites"),
                style_pool=body.get("style_pool"),
                moment=body.get("moment"),
                auto_favorites=body.get("auto_favorites"),
                album_reuse=body.get("album_reuse"),
                segments=body.get("segments"),
                refs=body.get("refs"),
                auto_all=body.get("auto_all"),
                image_id=img_val,
                about_user=str(body.get("about_user") or ""),
                now_dt=now_dt,
            )
        except (auth.ScopeError, PermissionError) as exc:
            return _json(403, {"ok": False, "error": "forbidden", "detail": str(exc)})
        except music.MusicError as exc:
            return _json(502, {"ok": False, "error": "music", "detail": str(exc)})
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        return _json(200, _json_safe(out))

    async def internal_routine_ingest(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: MusicRuntimeState = request.app.state.music_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "music_unavailable", "detail": "Music 数据库连接池未就绪"})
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
            out = await music_mcp.run_music_routine_ingest_local(conn, cur, action, owner=owner, day=day_d)
        return _json(200, _json_safe(out))

    routes = [
        Route("/health", music_health, methods=["GET"]),
        Route("/internal/music/now-playing", internal_now_playing, methods=["POST"]),
        Route("/internal/music/context", internal_context, methods=["POST"]),
        Route("/internal/music/song-focus", internal_song_focus, methods=["POST"]),
        Route("/internal/music/session-check", internal_session_check, methods=["POST"]),
        Route("/internal/music/mcp-op", internal_mcp_op, methods=["POST"]),
        Route("/internal/music/routine-ingest", internal_routine_ingest, methods=["POST"]),
        *music_http.routes(),
        *music_online.routes(music_http),
        *music_artist.routes(music_http),
        *music_song_art_v2.build_routes(api_wrap=http_core.api, state=mst, json_fn=_json, body_fn=_body),
    ]
    mw = http_core.standard_middlewares(s)
    app = Starlette(routes=routes, lifespan=lifespan, middleware=mw)
    app.state.music_state = mst
    return app


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = uvicorn.Config(
        create_music_app(s),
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
