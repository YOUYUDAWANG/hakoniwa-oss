"""Gallery 独立 ASGI 服务启动入口（Step 5.4 PR 2：物理拆仓前的独立运行时边界）。

对外提供：
- `GET /health`：独立服务健康探活；
- `/api/gallery/*` 与 `/api/connect/gphotos*`：复用 `gphotos.build_routes()` 与 `gallery_sources.routes()` 全部看图与图源接口；
- 受 `X-Hakoniwa-Internal-Token` 常量时间比对保护的内部端点：
  - `GET /internal/gallery/media/{media_id:int}/bytes`：按 `gallery_media.id` 回源原图字节与 MIME；
  - `POST /internal/gallery/media/refresh-urls`：批量刷新直连 `baseUrl`；
  - `POST /internal/gallery/mirror`：镜像曲绘（`song_art`）或虹夏画作（`drawing`）至 Google Photos；
  - `POST /internal/gallery/purge`：清理 `gallery_media` 记录、相册条目与磁盘缓存；
  - `POST /internal/gallery/trash/clear`：按 `(kind, local_key)` 清理 `gallery_trash`。
"""

from __future__ import annotations

import base64
import binascii
import contextlib
from dataclasses import dataclass, field
from datetime import date, datetime
import hmac
import logging
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import cluster_epoch, gallery_sources, gphotos, http_core, oidc as oidc_mod
from .auth import Authenticator
from .config import Settings, get_settings
from .db import create_pool, migrate
from .http_core import _body, _json
from .passkeys import Passkeys
from .seal import Sealer

log = logging.getLogger("hakoniwa.gallery_app")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
SHUTDOWN_GRACE_SECONDS = 10


@dataclass
class GalleryRuntimeState:
    settings: Settings
    pool: Any = None
    sealer: Sealer = field(default_factory=lambda: Sealer(""))
    passkeys: Passkeys | None = None
    oidc: Any = None
    auth: Authenticator | None = None
    google_transport: Any = None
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
    return _read_secret(getattr(settings, "gallery_internal_token", ""))


def _verify_internal_token(request: Request, expected_token: str) -> Response | None:
    """常量时间比对内部服务令牌；未配置时强制拒绝，绝不裸奔。"""
    if not expected_token:
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_token_not_configured",
                "detail": "Gallery 内部鉴权令牌未配置，拒绝访问内部端点",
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


def _bind_http_core_state(gst: GalleryRuntimeState) -> None:
    http_core.state.settings = gst.settings
    http_core.state.pool = gst.pool
    http_core.state.sealer = gst.sealer
    if gst.passkeys is not None:
        http_core.state.passkeys = gst.passkeys
    http_core.state.oidc = gst.oidc
    if gst.auth is not None:
        http_core.state.auth = gst.auth
    if gst.google_transport is not None:
        http_core.state.google_transport = gst.google_transport
    http_core.state.pinned_epoch = gst.pinned_epoch


def create_gallery_app(
    settings: Settings | None = None,
    *,
    internal_token: str | None = None,
    pool: Any = None,
    sealer: Sealer | None = None,
    google_transport: Any = None,
    run_migrations: bool = False,
) -> Starlette:
    """构建独立 Gallery ASGI 应用，包含 `/health`、全部 `/api/gallery/*` + `/api/connect/gphotos*` 与受令牌保护的 `/internal/gallery/*`。"""
    s = settings or get_settings()
    expected_token = _read_expected_token(s, internal_token)
    eff_sealer = sealer if sealer is not None else Sealer(_read_secret(getattr(s, "seal_key", "")))
    gst = GalleryRuntimeState(
        settings=s,
        pool=pool,
        sealer=eff_sealer,
        google_transport=google_transport,
    )

    if pool is not None:
        gst.passkeys = Passkeys(pool, s)
        gst.oidc = oidc_mod.OIDCAuth(s)
        gst.auth = Authenticator(pool, s, gst.passkeys, gst.oidc)
        if getattr(http_core.state, "pool", None) is None:
            _bind_http_core_state(gst)

    def _google_http() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=gst.google_transport,
            headers={"User-Agent": "alife-gallery"},
        )

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        owns_pool = False
        ro_mode = cluster_epoch.is_read_only_config(s)
        if gst.pool is None:
            if run_migrations and not ro_mode:
                applied = await migrate(s.dsn)
                if applied:
                    log.info("gallery_app migrations applied: %s", applied)
            gst.pool = await create_pool(s.dsn, s.db_pool_min, s.db_pool_max, s.timezone)
            owns_pool = True
        gst.passkeys = Passkeys(gst.pool, s)
        gst.oidc = oidc_mod.OIDCAuth(s)
        gst.auth = Authenticator(gst.pool, s, gst.passkeys, gst.oidc)
        gphotos.register_oauth_callback()
        gst.pinned_epoch = await http_core.claim_app_epoch(gst.pool, s)
        _bind_http_core_state(gst)
        app.state.gallery_state = gst
        try:
            yield
        finally:
            gst.pinned_epoch = None
            if owns_pool:
                http_core.state.pinned_epoch = None
            if owns_pool and gst.pool is not None:
                await gst.pool.close()
                gst.pool = None

    async def gallery_health(request: Request) -> JSONResponse:
        cur: GalleryRuntimeState = request.app.state.gallery_state
        ro = cluster_epoch.is_read_only_config(cur.settings)
        if cur.pool is None:
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-gallery", "error": "pool_not_ready", "read_only": ro},
                status_code=503,
            )
        try:
            async with cur.pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            return JSONResponse({"ok": True, "service": "hakoniwa-gallery", "read_only": ro})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-gallery", "error": type(exc).__name__, "read_only": ro},
                status_code=503,
            )

    async def internal_media_bytes(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        cur: GalleryRuntimeState = request.app.state.gallery_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "gallery_unavailable", "detail": "Gallery 数据库连接池未就绪"})
        try:
            mid = int(request.path_params["media_id"])
        except (KeyError, ValueError):
            return _json(404, {"ok": False, "error": "not_found"})
        try:
            width = int(request.query_params.get("w") or 0)
        except ValueError:
            width = 0
        try:
            async with gphotos.shared_http(cur.google_transport) as http:
                raw, mime = await gphotos.fetch_image_bytes_via_pool(
                    cur.pool,
                    cur.sealer,
                    http,
                    mid,
                    width=width,
                    cache_dir=getattr(cur.settings, "gallery_cache_dir", ""),
                    cache_max_mb=getattr(cur.settings, "gallery_cache_max_mb", 10240),
                )
        except gphotos.PhotosError as exc:
            return _json(404, {"ok": False, "error": "not_found", "detail": str(exc)})
        return Response(raw, media_type=mime)

    internal_media_bytes._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_refresh_urls(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: GalleryRuntimeState = request.app.state.gallery_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "gallery_unavailable", "detail": "Gallery 数据库连接池未就绪"})
        raw_ids = body.get("media_ids")
        if not isinstance(raw_ids, list):
            return _json(400, {"ok": False, "error": "invalid", "detail": "media_ids 必须是列表"})
        clean_ids: list[int] = []
        for x in raw_ids:
            if isinstance(x, bool):
                continue
            try:
                v = int(x)
            except (TypeError, ValueError):
                continue
            if v > 0:
                clean_ids.append(v)
        async with cur.pool.acquire() as conn, gphotos.shared_http(cur.google_transport) as http:
            urls = await gphotos.batch_refresh_base_urls_by_ids(conn, cur.sealer, http, clean_ids)
        return _json(200, {"ok": True, "urls": {str(k): v for k, v in urls.items()}})

    internal_refresh_urls._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_mirror(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: GalleryRuntimeState = request.app.state.gallery_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "gallery_unavailable", "detail": "Gallery 数据库连接池未就绪"})
        kind = str(body.get("kind") or "").strip().lower()
        raw_b64 = str(body.get("raw_b64") or "").strip()
        if kind not in ("song_art", "drawing") or not raw_b64:
            return _json(400, {"ok": False, "error": "invalid", "detail": "kind 需为 song_art 或 drawing 且带 raw_b64"})
        try:
            raw = base64.b64decode(raw_b64.encode("ascii"), validate=True)
        except (binascii.Error, ValueError) as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": f"raw_b64 非法：{exc}"})
        mime = str(body.get("mime") or "image/png").strip() or "image/png"
        title = str(body.get("title") or "").strip()
        who = str(body.get("who") or "gallery").strip() or "gallery"
        cache_dir = getattr(cur.settings, "gallery_cache_dir", "")
        cache_max_mb = getattr(cur.settings, "gallery_cache_max_mb", 10240)
        async with gphotos.shared_http(cur.google_transport) as http:
            if kind == "song_art":
                image_id = int(body.get("image_id") or 0)
                if image_id <= 0:
                    return _json(400, {"ok": False, "error": "invalid", "detail": "song_art 缺少 image_id"})
                mirrored = await gphotos.mirror_song_art_pooled(
                    cur.pool,
                    cur.sealer,
                    http,
                    image_id=image_id,
                    raw=raw,
                    mime=mime,
                    title=title,
                    who=who,
                    cache_dir=cache_dir,
                    cache_max_mb=cache_max_mb,
                )
            else:
                drawing_id = int(body.get("drawing_id") or 0)
                if drawing_id <= 0:
                    return _json(400, {"ok": False, "error": "invalid", "detail": "drawing 缺少 drawing_id"})
                async with cur.pool.acquire() as conn:
                    mirrored = await gphotos.mirror_drawing(
                        conn,
                        cur.sealer,
                        http,
                        drawing_id=drawing_id,
                        raw=raw,
                        mime=mime,
                        title=title,
                        who=who,
                        cache_dir=cache_dir,
                        cache_max_mb=cache_max_mb,
                    )
        return _json(200, {"ok": True, "media": _json_safe(mirrored)})

    async def internal_purge(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: GalleryRuntimeState = request.app.state.gallery_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "gallery_unavailable", "detail": "Gallery 数据库连接池未就绪"})
        raw_ids = body.get("gallery_media_ids")
        mids = [int(x) for x in raw_ids if isinstance(x, int) and not isinstance(x, bool) and x > 0] if isinstance(raw_ids, list) else []
        raw_kk = body.get("kind_keys")
        kks: list[tuple[str, str]] = []
        if isinstance(raw_kk, list):
            for pair in raw_kk:
                if isinstance(pair, list) and len(pair) == 2:
                    kks.append((str(pair[0]), str(pair[1])))
        async with cur.pool.acquire() as conn, gphotos.shared_http(cur.google_transport) as http:
            res = await gphotos.remove_from_album_and_purge(
                conn,
                cur.sealer,
                http,
                gallery_media_ids=mids,
                kind_keys=kks,
                cache_dir=getattr(cur.settings, "gallery_cache_dir", ""),
            )
        return _json(200, {"ok": True, **_json_safe(res)})

    async def internal_trash_clear(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: GalleryRuntimeState = request.app.state.gallery_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "gallery_unavailable", "detail": "Gallery 数据库连接池未就绪"})
        kind = str(body.get("kind") or "").strip()
        local_key = str(body.get("local_key") or "").strip()
        if not kind or not local_key:
            return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 kind 或 local_key"})
        async with cur.pool.acquire() as conn:
            cleared = await gphotos.clear_trash_entry(conn, kind=kind, local_key=local_key)
        return _json(200, {"ok": True, "cleared": bool(cleared)})

    routes = [
        Route("/health", gallery_health, methods=["GET"]),
        Route("/internal/gallery/media/{media_id:int}/bytes", internal_media_bytes, methods=["GET"]),
        Route("/internal/gallery/media/refresh-urls", internal_refresh_urls, methods=["POST"]),
        Route("/internal/gallery/mirror", internal_mirror, methods=["POST"]),
        Route("/internal/gallery/purge", internal_purge, methods=["POST"]),
        Route("/internal/gallery/trash/clear", internal_trash_clear, methods=["POST"]),
        *gphotos.build_routes(api_wrap=http_core.api, state=gst, json_fn=_json, google_http=_google_http),
        *gallery_sources.routes(gst),
    ]
    mw = http_core.standard_middlewares(s)
    app = Starlette(routes=routes, lifespan=lifespan, middleware=mw)
    app.state.gallery_state = gst
    return app


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = uvicorn.Config(
        create_gallery_app(s),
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
