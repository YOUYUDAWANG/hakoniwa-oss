"""Gallery 实时媒体存储边界适配器（Step 5.4 PR 2：核心/画桌/曲绘与 Gallery 域的最后一道解耦接缝）。

职责：
1. 统一封装全部核心 / Atelier / Music / Nijika Drawings → Gallery（`gphotos`）实时能力：
   - `fetch_media_bytes` / `fetch_media_bytes_via_pool`（原图字节回源）；
   - `batch_refresh_media_urls`（按 `gallery_media.id` 列表批量刷新直链，彻底消除 `atelier.py` 的 `LEFT JOIN gallery_media`）；
   - `mirror_song_art_pooled` / `mirror_drawing`（曲绘与虹夏画作异步镜像到相册）；
   - `purge_media`（从相册移除并清理缓存与记录）；
   - `clear_trash_entry`（清理 `gallery_trash` 条目）；
   - `is_gphotos_connected`（检查是否已连接 Google Photos）。
2. 双模无缝切换：
   - 默认模式（`settings.gallery_internal_url` 为空）：直接进程内调用 `gphotos`，零网络开销、100% 保持现网行为；
   - 独立服务模式（`settings.gallery_internal_url` 非空）：通过带 `X-Hakoniwa-Internal-Token` 的内部 HTTP 请求调用
     `${gallery_internal_url}/internal/gallery/*`，超时可控且远端不可达时平滑降级，绝不拖死画桌/曲绘/画画主链。
"""

from __future__ import annotations

import base64
import logging
from typing import Any

import asyncpg
import httpx

from . import gphotos
from .config import Settings, get_settings

log = logging.getLogger("hakoniwa.gallery_runtime_adapter")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
DEFAULT_MEDIA_BYTES_TIMEOUT = 30.0
DEFAULT_REFRESH_URLS_TIMEOUT = 15.0
DEFAULT_MIRROR_TIMEOUT = 60.0
DEFAULT_PURGE_TIMEOUT = 20.0
DEFAULT_TRASH_TIMEOUT = 5.0

_RUNTIME_STATE: Any = None


class GalleryAdapterError(Exception):
    """Gallery 实时能力边界统一异常。"""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "gallery") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def set_runtime_state(st: Any) -> None:
    """由启动层/测试层绑定共享运行时状态，避免反向导入 http_core。"""
    global _RUNTIME_STATE
    _RUNTIME_STATE = st


def _resolve_settings(settings: Settings | None = None, st: Any = None) -> Settings:
    if settings is not None:
        return settings
    if st is not None and getattr(st, "settings", None) is not None:
        return st.settings
    if _RUNTIME_STATE is not None and getattr(_RUNTIME_STATE, "settings", None) is not None:
        return _RUNTIME_STATE.settings
    return get_settings()


def _internal_url(settings: Settings) -> str:
    return str(getattr(settings, "gallery_internal_url", "") or "").strip().rstrip("/")


def _internal_token(settings: Settings) -> str:
    raw = getattr(settings, "gallery_internal_token", "")
    if hasattr(raw, "get_secret_value"):
        return str(raw.get_secret_value() or "").strip()
    return str(raw or "").strip()


def _resolve_transport(
    transport: httpx.AsyncBaseTransport | None,
    st: Any = None,
) -> httpx.AsyncBaseTransport | None:
    if transport is not None:
        return transport
    if st is not None:
        t = getattr(st, "gallery_internal_transport", None)
        if t is not None:
            return t
    if _RUNTIME_STATE is not None:
        return getattr(_RUNTIME_STATE, "gallery_internal_transport", None)
    return None


def _headers(settings: Settings) -> dict[str, str]:
    tok = _internal_token(settings)
    return {INTERNAL_TOKEN_HEADER: tok} if tok else {}


async def is_gphotos_connected(
    conn: asyncpg.Connection,
    *,
    st: Any = None,
    settings: Settings | None = None,
) -> bool:
    """检查是否已配置 Google Photos（独立服务模式下交给远端判断，避免核心直查 gphotos 专属键）。"""
    eff_settings = _resolve_settings(settings, st=st)
    if _internal_url(eff_settings):
        return True
    return bool(await conn.fetchval("SELECT 1 FROM settings WHERE key = $1", gphotos.KEY_TOKEN))


async def fetch_media_bytes(
    conn: asyncpg.Connection | None,
    media_id: int,
    *,
    st: Any = None,
    width: int = 0,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MEDIA_BYTES_TIMEOUT,
) -> tuple[bytes, str] | None:
    """按 gallery_media.id 取回原图字节与 MIME（进程内 / HTTP 双模；不可达平滑返回 None）。"""
    eff_st = st if st is not None else _RUNTIME_STATE
    if not media_id:
        return None
    eff_settings = _resolve_settings(settings, st=eff_st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        if eff_st is None:
            return None
        cache_dir = getattr(eff_settings, "gallery_cache_dir", "")
        cache_max_mb = getattr(eff_settings, "gallery_cache_max_mb", 10240)
        google_tr = getattr(eff_st, "google_transport", None)
        try:
            async with gphotos.shared_http(google_tr) as http:
                if conn is None:
                    pool = getattr(eff_st, "pool", None)
                    if pool is None:
                        return None
                    return await gphotos.fetch_image_bytes_via_pool(
                        pool,
                        eff_st.sealer,
                        http,
                        int(media_id),
                        width=width,
                        cache_dir=cache_dir,
                        cache_max_mb=cache_max_mb,
                    )
                return await gphotos.fetch_image_bytes(
                    conn,
                    eff_st.sealer,
                    http,
                    int(media_id),
                    width=width,
                    cache_dir=cache_dir,
                    cache_max_mb=cache_max_mb,
                )
        except gphotos.PhotosError:
            return None

    eff_transport = _resolve_transport(transport, st=eff_st)
    params = {"w": int(width)} if width else None
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.get(
                f"/internal/gallery/media/{int(media_id)}/bytes",
                params=params,
                headers=_headers(eff_settings),
            )
        if resp.status_code != 200 or not resp.content:
            if resp.status_code >= 500 or resp.status_code in (401, 403):
                log.warning(
                    "gallery_runtime_adapter: media bytes 远端降级 media_id=%s status=%s",
                    media_id,
                    resp.status_code,
                )
            return None
        mime = (resp.headers.get("content-type") or "image/png").split(";", 1)[0].strip() or "image/png"
        return resp.content, mime
    except (httpx.HTTPError, OSError) as exc:
        log.warning("gallery_runtime_adapter: media bytes 不可达平滑降级 (%s)", type(exc).__name__)
        return None


async def fetch_media_bytes_via_pool(
    media_id: int,
    *,
    st: Any = None,
    width: int = 0,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MEDIA_BYTES_TIMEOUT,
) -> tuple[bytes, str] | None:
    """不占用外层连接的版本（`conn=None` 透传给 `fetch_media_bytes`）。"""
    return await fetch_media_bytes(
        None,
        media_id,
        st=st,
        width=width,
        settings=settings,
        transport=transport,
        timeout=timeout,
    )


async def batch_refresh_media_urls(
    conn: asyncpg.Connection,
    media_ids: list[int],
    *,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_REFRESH_URLS_TIMEOUT,
) -> dict[int, str]:
    """按 gallery_media.id 列表批量刷新直连 URL（进程内 / HTTP 双模；不可达平滑返回空 dict）。"""
    clean_ids = sorted({int(mid) for mid in media_ids if mid and int(mid) > 0})
    if not clean_ids:
        return {}
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        if eff_st is None or getattr(eff_st, "sealer", None) is None:
            return {}
        try:
            async with gphotos.shared_http(getattr(eff_st, "google_transport", None)) as http:
                return await gphotos.batch_refresh_base_urls_by_ids(conn, eff_st.sealer, http, clean_ids)
        except Exception as exc:  # noqa: BLE001
            log.warning("gallery_runtime_adapter: batch_refresh_media_urls 本地降级 (%s)", type(exc).__name__)
            return {}

    eff_transport = _resolve_transport(transport, st=eff_st)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post(
                "/internal/gallery/media/refresh-urls",
                json={"media_ids": clean_ids},
                headers=_headers(eff_settings),
            )
        if resp.status_code != 200:
            log.warning("gallery_runtime_adapter: refresh-urls 远端降级 status=%s", resp.status_code)
            return {}
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("gallery_runtime_adapter: refresh-urls 不可达平滑降级 (%s)", type(exc).__name__)
        return {}
    raw_urls = data.get("urls") if isinstance(data, dict) else None
    if not isinstance(raw_urls, dict):
        return {}
    out: dict[int, str] = {}
    for k, v in raw_urls.items():
        if str(k).isdigit() and isinstance(v, str) and v:
            out[int(k)] = v
    return out


async def mirror_song_art_pooled(
    st: Any,
    *,
    image_id: int,
    raw: bytes,
    mime: str,
    title: str,
    who: str,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MIRROR_TIMEOUT,
) -> dict[str, Any] | None:
    """镜像曲绘到 Google Photos（进程内 / HTTP 双模；不可达平滑返回 None，不阻断本地落库）。"""
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        if eff_st is None or getattr(eff_st, "pool", None) is None or getattr(eff_st, "sealer", None) is None:
            return None
        cache_dir = getattr(eff_settings, "gallery_cache_dir", "")
        cache_max_mb = getattr(eff_settings, "gallery_cache_max_mb", 10240)
        try:
            async with gphotos.shared_http(getattr(eff_st, "google_transport", None)) as http:
                return await gphotos.mirror_song_art_pooled(
                    eff_st.pool,
                    eff_st.sealer,
                    http,
                    image_id=int(image_id),
                    raw=raw,
                    mime=mime,
                    title=title,
                    who=who,
                    cache_dir=cache_dir,
                    cache_max_mb=cache_max_mb,
                )
        except Exception:  # noqa: BLE001
            log.warning("gallery_runtime_adapter: mirror_song_art 本地失败 image_id=%s", image_id, exc_info=True)
            return None

    eff_transport = _resolve_transport(transport, st=eff_st)
    req_body = {
        "kind": "song_art",
        "image_id": int(image_id),
        "raw_b64": base64.b64encode(raw).decode("ascii"),
        "mime": mime or "image/png",
        "title": title,
        "who": who,
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/gallery/mirror", json=req_body, headers=_headers(eff_settings))
        if resp.status_code != 200:
            log.warning("gallery_runtime_adapter: mirror song_art 远端降级 status=%s", resp.status_code)
            return None
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("gallery_runtime_adapter: mirror song_art 不可达平滑降级 (%s)", type(exc).__name__)
        return None
    media = data.get("media") if isinstance(data, dict) else None
    return media if isinstance(media, dict) else None


async def mirror_drawing(
    conn: asyncpg.Connection | None,
    st: Any,
    *,
    drawing_id: int,
    raw: bytes,
    mime: str,
    title: str,
    who: str,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MIRROR_TIMEOUT,
) -> dict[str, Any] | None:
    """镜像虹夏画作到 Google Photos（进程内 / HTTP 双模；不可达平滑返回 None）。"""
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        if eff_st is None or getattr(eff_st, "sealer", None) is None:
            return None
        cache_dir = getattr(eff_settings, "gallery_cache_dir", "")
        cache_max_mb = getattr(eff_settings, "gallery_cache_max_mb", 10240)
        try:
            async with gphotos.shared_http(getattr(eff_st, "google_transport", None)) as http:
                if conn is not None:
                    return await gphotos.mirror_drawing(
                        conn,
                        eff_st.sealer,
                        http,
                        drawing_id=int(drawing_id),
                        raw=raw,
                        mime=mime,
                        title=title,
                        who=who,
                        cache_dir=cache_dir,
                        cache_max_mb=cache_max_mb,
                    )
                pool = getattr(eff_st, "pool", None)
                if pool is None:
                    return None
                async with pool.acquire() as c:
                    return await gphotos.mirror_drawing(
                        c,
                        eff_st.sealer,
                        http,
                        drawing_id=int(drawing_id),
                        raw=raw,
                        mime=mime,
                        title=title,
                        who=who,
                        cache_dir=cache_dir,
                        cache_max_mb=cache_max_mb,
                    )
        except Exception:  # noqa: BLE001
            log.debug("gallery_runtime_adapter: mirror_drawing 本地失败 drawing_id=%s", drawing_id, exc_info=True)
            return None

    eff_transport = _resolve_transport(transport, st=eff_st)
    req_body = {
        "kind": "drawing",
        "drawing_id": int(drawing_id),
        "raw_b64": base64.b64encode(raw).decode("ascii"),
        "mime": mime or "image/png",
        "title": title,
        "who": who,
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/gallery/mirror", json=req_body, headers=_headers(eff_settings))
        if resp.status_code != 200:
            log.warning("gallery_runtime_adapter: mirror drawing 远端降级 status=%s", resp.status_code)
            return None
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("gallery_runtime_adapter: mirror drawing 不可达平滑降级 (%s)", type(exc).__name__)
        return None
    media = data.get("media") if isinstance(data, dict) else None
    return media if isinstance(media, dict) else None


async def purge_media(
    conn: asyncpg.Connection,
    st: Any,
    *,
    gallery_media_ids: list[int] | None = None,
    kind_keys: list[tuple[str, str]] | None = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_PURGE_TIMEOUT,
) -> dict[str, Any]:
    """清理 gallery_media 记录、相册条目与本地缓存（进程内 / HTTP 双模；不可达平滑降级）。"""
    empty: dict[str, Any] = {"purged": 0, "gphotos_removed": False, "gphotos_note": ""}
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        if eff_st is None or getattr(eff_st, "sealer", None) is None:
            return empty
        cache_dir = getattr(eff_settings, "gallery_cache_dir", "")
        try:
            async with gphotos.shared_http(getattr(eff_st, "google_transport", None)) as http:
                return await gphotos.remove_from_album_and_purge(
                    conn,
                    eff_st.sealer,
                    http,
                    gallery_media_ids=gallery_media_ids,
                    kind_keys=kind_keys,
                    cache_dir=cache_dir,
                )
        except Exception:  # noqa: BLE001
            log.debug("gallery_runtime_adapter: purge_media 本地降级", exc_info=True)
            return empty

    eff_transport = _resolve_transport(transport, st=eff_st)
    req_body = {
        "gallery_media_ids": [int(x) for x in (gallery_media_ids or []) if x],
        "kind_keys": [[str(k), str(lk)] for k, lk in (kind_keys or [])],
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/gallery/purge", json=req_body, headers=_headers(eff_settings))
        if resp.status_code != 200:
            log.warning("gallery_runtime_adapter: purge 远端降级 status=%s", resp.status_code)
            return {**empty, "gphotos_note": f"Gallery 服务返回 HTTP {resp.status_code}"}
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("gallery_runtime_adapter: purge 不可达平滑降级 (%s)", type(exc).__name__)
        return {**empty, "gphotos_note": f"Gallery 独立服务不可达（{type(exc).__name__}）"}
    if not isinstance(data, dict):
        return empty
    return {
        "purged": int(data.get("purged") or 0),
        "gphotos_removed": bool(data.get("gphotos_removed")),
        "gphotos_note": str(data.get("gphotos_note") or ""),
    }


async def clear_trash_entry(
    conn: asyncpg.Connection,
    *,
    kind: str,
    local_key: str,
    st: Any = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_TRASH_TIMEOUT,
) -> bool:
    """按 (kind, local_key) 清理 gallery_trash（进程内 / HTTP 双模；不可达平滑返回 False）。"""
    eff_st = st if st is not None else _RUNTIME_STATE
    eff_settings = _resolve_settings(settings, st=eff_st)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await gphotos.clear_trash_entry(conn, kind=kind, local_key=local_key)

    eff_transport = _resolve_transport(transport, st=eff_st)
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post(
                "/internal/gallery/trash/clear",
                json={"kind": kind, "local_key": local_key},
                headers=_headers(eff_settings),
            )
        if resp.status_code != 200:
            log.warning("gallery_runtime_adapter: trash/clear 远端降级 status=%s", resp.status_code)
            return False
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("gallery_runtime_adapter: trash/clear 不可达平滑降级 (%s)", type(exc).__name__)
        return False
    return bool(data.get("cleared")) if isinstance(data, dict) else False
