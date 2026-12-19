"""谷歌相册（Photos）：看图库与虹夏画作的外置存储。

用户 2026-11-16：「把图片都存到谷歌图片里面就很省事了」「现有壁纸库也要迁过去」。

Google 2025-03 起第三方只能读写「本 App 上传」的图：
- 上传 / 建专辑：photoslibrary.appendonly
- 列出 / 取回：photoslibrary.readonly.appcreateddata
迁壁纸 = 箱庭把站内图重新上传进相册，再从那边读。

授权复用设置页 Google OAuth 客户端；回调与 Gmail / 网盘共用 /api/connect/gmail/callback，按 state.provider 分流。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import html
import json
import hashlib
import logging
import mimetypes
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlencode

import asyncpg
import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from . import google_oauth, media_shadow_events, viewer
from .auth import Principal
from .config import Settings
from .seal import Sealer

log = logging.getLogger(__name__)

SCOPES = (
    "https://www.googleapis.com/auth/photoslibrary.appendonly",
    "https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata",
)
SCOPE = " ".join(SCOPES)
API = "https://photoslibrary.googleapis.com/v1"
UPLOAD_URL = "https://photoslibrary.googleapis.com/v1/uploads"
PROVIDER = "gphotos"
KEY_TOKEN, KEY_EMAIL, KEY_AT = "gphotos.refresh_token", "gphotos.email", "gphotos.connected_at"
KEY_ALBUM = "gphotos.album_id"
ALBUM_TITLE = "箱庭"
STATIC_ROOT = Path(__file__).resolve().parent / "static"
MAX_UPLOAD = 20 * 1024 * 1024
BASE_URL_TTL_S = 50 * 60  # Google baseUrl 约一小时过期；提前刷新
TOKEN_TTL_S = 50 * 60     # Google OAuth access_token 有效一小时；内存缓存 50 分钟避免每张图重换令牌

# OAuth access_token 内存缓存、写操作串行锁与共享 HTTP 连接池（按事件循环隔离，兼容测试多 loop）
_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_TOKEN_LOCKS: dict[int, asyncio.Lock] = {}
_WRITE_LOCKS: dict[int, asyncio.Lock] = {}
_SHARED_HTTP: dict[int, httpx.AsyncClient] = {}
WRITE_RETRY_DELAYS: tuple[float, ...] = (0.6, 1.5, 3.0)


def _token_key(client_id: str, refresh_token: str) -> tuple[str, str]:
    return (client_id, hashlib.sha256(refresh_token.encode()).hexdigest()[:16])


def _loop_lock(locks: dict[int, asyncio.Lock]) -> asyncio.Lock:
    lid = id(asyncio.get_running_loop())
    lock = locks.get(lid)
    if lock is None:
        lock = asyncio.Lock()
        locks[lid] = lock
    return lock


def _token_lock() -> asyncio.Lock:
    return _loop_lock(_TOKEN_LOCKS)


def _write_lock() -> asyncio.Lock:
    """Google Photos 禁止同账号并发写（albums / mediaItems:batchCreate），同一事件循环内串行执行。"""
    return _loop_lock(_WRITE_LOCKS)


def _is_concurrent_write_429(r: httpx.Response) -> bool:
    return r.status_code == 429 and "concurrent write" in (r.text or "").lower()


def clear_token_cache() -> None:
    _TOKEN_CACHE.clear()


@asynccontextmanager
async def shared_http(transport: Any = None, *, timeout: float = 60.0) -> AsyncIterator[httpx.AsyncClient]:
    """线上默认复用同一个长连接客户端（省掉每次重新握手）；测试传自定义 transport 时用独立短连接。"""
    if transport is not None:
        async with httpx.AsyncClient(timeout=timeout, transport=transport, headers={"User-Agent": "alife-gphotos"}) as cli:
            yield cli
        return
    loop = asyncio.get_running_loop()
    lid = id(loop)
    cli = _SHARED_HTTP.get(lid)
    if cli is None or cli.is_closed:
        cli = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
            headers={"User-Agent": "alife-gphotos"},
        )
        _SHARED_HTTP[lid] = cli
    yield cli


def cache_stem(photos_media_id: str, width: int = 0) -> str:
    w = width if width in THUMB_WIDTHS else 0
    return hashlib.sha256(str(photos_media_id).encode()).hexdigest()[:24] + ("-w" + str(w) if w else "-d")


class PhotosError(Exception):
    pass


class ApiDisabled(PhotosError):
    """项目没启用 Photos Library API。"""


def enable_url(client_id: str) -> str:
    project = (client_id or "").split("-")[0]
    return "https://console.developers.google.com/apis/api/photoslibrary.googleapis.com/overview" + (
        f"?project={project}" if project.isdigit() else ""
    )


def result_page(ok: bool, message: str, *, link: str = "", link_text: str = "") -> str:
    extra = (
        f'<p><a class="go" href="{html.escape(link, quote=True)}" target="_blank" rel="noopener">{html.escape(link_text)}</a></p>'
        if link else ""
    )
    retry = "" if ok else '<p><a href="/api/connect/gphotos/start">启用好了，再连一次</a></p>'
    return f"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>谷歌相册 · 箱庭</title><style>
:root{{--bg:#fff;--ink:#1c1b19;--sub:#6f6a62;--accent:#315f91}}
@media (prefers-color-scheme:dark){{:root{{--bg:#121110;--ink:#f1eee8;--sub:#a39d93;--accent:#8fb4dc}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 -apple-system,"PingFang SC",system-ui,sans-serif}}
main{{max-width:560px;margin:18vh auto 0;padding:0 20px}}h1{{font-size:22px;font-weight:650;letter-spacing:-.3px;margin:0 0 8px}}
p{{margin:0 0 14px}}a{{color:var(--accent)}}a.go{{display:inline-block;background:var(--accent);color:#fff;text-decoration:none;border-radius:999px;padding:7px 16px}}
.sub{{color:var(--sub)}}</style><main>
<h1>{"谷歌相册连上了" if ok else "谷歌相册没连上"}</h1>
<p>{html.escape(message)}</p>{extra}{retry}
<p class="sub"><a href="/">回箱庭</a></p></main></html>"""


async def _set(conn: asyncpg.Connection, key: str, value: str, who: str) -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        key, value, who,
    )


def _api_error(r: httpx.Response) -> PhotosError:
    try:
        err = r.json().get("error") or {}
    except ValueError:
        err = {}
    msg = str(err.get("message") or r.status_code)
    status = str(err.get("status") or "")
    if "SERVICE_DISABLED" in status or "has not been used in project" in msg or "accessNotConfigured" in msg:
        return ApiDisabled("这个 Google Cloud 项目还没启用 Google Photos Library API")
    return PhotosError(f"谷歌相册拒绝了：{msg}")


async def start(conn: asyncpg.Connection, sealer: Sealer, settings: Settings, who: str) -> str:
    client = await google_oauth.load_client(conn, sealer)
    if client is None:
        raise PhotosError("先在设置页填 Google OAuth 客户端的 ID 和密钥")
    state = secrets.token_urlsafe(24)
    await conn.execute("DELETE FROM oauth_states WHERE created_at < now() - interval '15 minutes'")
    await conn.execute("INSERT INTO oauth_states(state, provider, created_by) VALUES ($1, $2, $3)", state, PROVIDER, who)
    return google_oauth.AUTH_URL + "?" + urlencode({
        "client_id": client.client_id,
        "redirect_uri": google_oauth.redirect_uri(settings),
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent select_account",
        "include_granted_scopes": "false",
        "state": state,
    })


async def is_ours(conn: asyncpg.Connection, state: str) -> bool:
    return bool(state) and await conn.fetchval("SELECT provider FROM oauth_states WHERE state = $1", state) == PROVIDER


async def finish(conn: asyncpg.Connection, sealer: Sealer, settings: Settings, http: httpx.AsyncClient, code: str, state: str, who: str) -> str:
    row = await conn.fetchrow(
        "DELETE FROM oauth_states WHERE state=$1 AND provider=$2 AND created_at > now() - interval '15 minutes' RETURNING created_by",
        state, PROVIDER,
    )
    if row is None:
        raise PhotosError("授权过期了或不是从箱庭发起的，再点一次连接")
    client = await google_oauth.load_client(conn, sealer)
    if client is None:
        raise PhotosError("客户端设置不见了")
    try:
        tok = await google_oauth.post_token(http, {
            "code": code, "client_id": client.client_id, "client_secret": client.client_secret,
            "redirect_uri": google_oauth.redirect_uri(settings), "grant_type": "authorization_code",
        })
    except google_oauth.GoogleOAuthError as exc:
        raise PhotosError(str(exc)) from exc
    granted = set((tok.get("scope") or "").split())
    missing = set(SCOPES) - granted
    if missing:
        raise PhotosError("Google 没给相册上传/读取本应用图片的权限，同意页里相关项要勾上")
    if not tok.get("refresh_token"):
        raise PhotosError("Google 没给长期授权；到 Google 账号的「第三方应用」里移除箱庭后再连一次")
    # 相册权限不含 openid/email，不强取邮箱；连上就行。
    await _set(conn, KEY_TOKEN, sealer.seal(tok["refresh_token"]), who)
    await _set(conn, KEY_EMAIL, "", who)
    await _set(conn, KEY_AT, datetime.now(timezone.utc).isoformat(), who)
    return "已连接"


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = {r["key"]: r["value"] for r in await conn.fetch(
        "SELECT key, value FROM settings WHERE key = ANY($1::text[])",
        [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_ALBUM],
    )}
    migrated = int(await conn.fetchval(
        "SELECT count(*) FROM gallery_media WHERE photos_media_id <> '' AND kind = 'wall'"
    ) or 0)
    walls = int(await conn.fetchval("SELECT count(*) FROM gallery_media WHERE kind = 'wall'") or 0)
    return {
        "connected": bool(rows.get(KEY_TOKEN)),
        "email": rows.get(KEY_EMAIL) or "",
        "connected_at": rows.get(KEY_AT) or "",
        "album": bool(rows.get(KEY_ALBUM)),
        "scope": "上传与读取本应用图片",
        "walls_migrated": migrated,
        "walls_tracked": walls,
    }


async def disconnect(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient) -> bool:
    stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
    if not stored:
        return False
    try:
        await http.post(google_oauth.REVOKE_URL, data={"token": sealer.open(stored)})
    except httpx.HTTPError:
        pass
    await conn.execute("DELETE FROM settings WHERE key = ANY($1::text[])", [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_ALBUM])
    clear_token_cache()
    return True


async def _load_auth(conn: asyncpg.Connection, sealer: Sealer) -> tuple[google_oauth.Client, str]:
    stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
    client = await google_oauth.load_client(conn, sealer)
    if not stored or client is None:
        raise PhotosError("还没连谷歌相册")
    return client, sealer.open(stored)


async def _access_token_for(http: httpx.AsyncClient, client: google_oauth.Client, refresh: str, *, force_refresh: bool = False) -> str:
    key = _token_key(client.client_id, refresh)
    now = time.monotonic()
    if not force_refresh:
        hit = _TOKEN_CACHE.get(key)
        if hit and hit[1] > now:
            return hit[0]
    async with _token_lock():
        now = time.monotonic()
        if not force_refresh:
            hit = _TOKEN_CACHE.get(key)
            if hit and hit[1] > now:
                return hit[0]
        try:
            tok = await google_oauth.access_token(http, client, refresh)
        except google_oauth.GoogleReauthError as exc:
            _TOKEN_CACHE.pop(key, None)
            raise PhotosError("谷歌相册的授权失效了，要重新连接一次") from exc
        except google_oauth.GoogleOAuthError as exc:
            raise PhotosError(str(exc)) from exc
        _TOKEN_CACHE[key] = (tok, time.monotonic() + TOKEN_TTL_S)
        return tok


async def access_token(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, *, force_refresh: bool = False) -> str:
    client, refresh = await _load_auth(conn, sealer)
    return await _access_token_for(http, client, refresh, force_refresh=force_refresh)


async def _post_authed(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    url: str,
    *,
    content: bytes | str,
    headers: dict[str, str],
    retry_429: bool = False,
) -> httpx.Response:
    """带 OAuth 令牌缓存、401 刷新一次及 429 并发写限流退避重试的 POST。"""
    token = await access_token(conn, sealer, http)
    refreshed = False
    delays = WRITE_RETRY_DELAYS if retry_429 else ()
    for attempt in range(len(delays) + 1):
        r = await http.post(url, content=content, headers={"Authorization": f"Bearer {token}", **headers})
        if r.status_code == 401 and not refreshed:
            refreshed = True
            token = await access_token(conn, sealer, http, force_refresh=True)
            r = await http.post(url, content=content, headers={"Authorization": f"Bearer {token}", **headers})
        if retry_429 and _is_concurrent_write_429(r) and attempt < len(delays):
            delay = delays[attempt]
            log.info("gphotos concurrent write 429 on %s, retrying in %.1fs (%d/%d)", url, delay, attempt + 1, len(delays))
            await asyncio.sleep(delay)
            continue
        return r
    return r  # pragma: no cover — 循环内必返回


async def _ensure_album_locked(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, who: str) -> str:
    existing = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_ALBUM)
    if existing:
        return str(existing)
    r = await _post_authed(
        conn, sealer, http,
        f"{API}/albums",
        content=json.dumps({"album": {"title": ALBUM_TITLE}}),
        headers={"Content-Type": "application/json"},
        retry_429=True,
    )
    if r.status_code >= 400:
        raise _api_error(r)
    album_id = str((r.json() or {}).get("id") or "")
    if not album_id:
        raise PhotosError("建专辑失败")
    await _set(conn, KEY_ALBUM, album_id, who)
    return album_id


async def ensure_album(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, who: str) -> str:
    existing = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_ALBUM)
    if existing:
        return str(existing)
    async with _write_lock():
        return await _ensure_album_locked(conn, sealer, http, who)


def _guess_mime(path: Path, fallback: str = "image/jpeg") -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return mime
    return fallback


def resolve_static(src: str) -> Path | None:
    """把 /static/... 解析成本地文件；拒绝跳出 static。

    线上 hakoniwa/static/nijika 是指向 /mnt/s10/hakoniwa-nijika 的软链（apply.sh 提醒过）。
    用 Path.resolve() 跟软链后再 relative_to(static) 会把合法壁纸判成越界——迁库一个都没有（2026-11-16）。
    所以只在未展开的路径上防 ..，读文件时再让系统跟软链。
    """
    raw = str(src or "").split("?", 1)[0]
    if not raw.startswith("/static/"):
        return None
    parts = Path(raw[len("/static/"):]).parts
    if not parts or any(p in ("", "..") for p in parts):
        return None
    path = STATIC_ROOT.joinpath(*parts)
    try:
        path.relative_to(STATIC_ROOT)
    except ValueError:
        return None
    return path if path.is_file() else None


async def upload_bytes(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    *,
    raw: bytes,
    mime: str,
    description: str,
    who: str,
) -> dict[str, Any]:
    if not raw:
        raise PhotosError("没有图片内容")
    if len(raw) > MAX_UPLOAD:
        raise PhotosError("单张要在 20MB 以内")
    up = await _post_authed(
        conn, sealer, http,
        UPLOAD_URL,
        content=raw,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Goog-Upload-Protocol": "raw",
            "X-Goog-Upload-Content-Type": mime or "image/jpeg",
        },
        retry_429=True,
    )
    if up.status_code >= 400:
        raise _api_error(up)
    upload_token = (up.text or "").strip()
    if not upload_token:
        raise PhotosError("上传没拿到凭证")
    async with _write_lock():
        album_id = await _ensure_album_locked(conn, sealer, http, who)
        body = {
            "albumId": album_id,
            "newMediaItems": [{
                "description": (description or "")[:1000],
                "simpleMediaItem": {"uploadToken": upload_token},
            }],
        }
        created = await _post_authed(
            conn, sealer, http,
            f"{API}/mediaItems:batchCreate",
            content=json.dumps(body),
            headers={"Content-Type": "application/json"},
            retry_429=True,
        )
    if created.status_code >= 400:
        raise _api_error(created)
    results = (created.json() or {}).get("newMediaItemResults") or []
    if not results:
        raise PhotosError("相册没收下这张图")
    first = results[0]
    if first.get("status", {}).get("code") not in (None, 0):
        raise PhotosError(str(first.get("status", {}).get("message") or "相册没收下"))
    media = first.get("mediaItem") or {}
    mid = str(media.get("id") or "")
    if not mid:
        raise PhotosError("相册没返回编号")
    meta = media.get("mediaMetadata") or {}
    return {
        "photos_media_id": mid,
        "photos_base_url": str(media.get("baseUrl") or ""),
        "width": int(meta.get("width") or 0) or None,
        "height": int(meta.get("height") or 0) or None,
        "nbytes": len(raw),
        "product_url": str(media.get("productUrl") or ""),
    }


async def _emit_gallery_curated_row(
    conn: asyncpg.Connection,
    row: Any,
    *,
    sealer: Sealer | None,
    actor: str,
) -> None:
    if row is None:
        return
    await media_shadow_events.emit_gallery_curated(
        conn,
        media_id=int(row["id"]),
        kind=str(row["kind"] or ""),
        local_key=str(row["local_key"] or ""),
        local_src=str(row["local_src"] or ""),
        cat=str(row["cat"] or ""),
        title=str(row["title"] or ""),
        photos_media_id=str(row["photos_media_id"] or ""),
        width=row["width"],
        height=row["height"],
        nbytes=row["nbytes"],
        migrated_at=row["migrated_at"],
        sealer=sealer,
        actor=actor or "gallery",
    )


async def upsert_wall_row(
    conn: asyncpg.Connection,
    *,
    local_key: str,
    local_src: str,
    cat: str,
    title: str,
    hung: dict[str, Any],
    sealer: Sealer | None = None,
    actor: str = "gallery",
) -> dict[str, Any]:
    row = await conn.fetchrow(
        """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at, width, height, nbytes, migrated_at)
           VALUES ('wall', $1, $2, $3, $4, $5, $6, now(), $7, $8, $9, now())
           ON CONFLICT (kind, local_key) DO UPDATE SET
             local_src = EXCLUDED.local_src,
             cat = EXCLUDED.cat,
             title = EXCLUDED.title,
             photos_media_id = EXCLUDED.photos_media_id,
             photos_base_url = EXCLUDED.photos_base_url,
             base_url_at = now(),
             width = EXCLUDED.width,
             height = EXCLUDED.height,
             nbytes = EXCLUDED.nbytes,
             migrated_at = now()
           RETURNING id, kind, local_key, local_src, cat, title, photos_media_id, width, height, nbytes, migrated_at""",
        local_key[:200], local_src[:500], cat[:120], title[:300],
        hung["photos_media_id"], hung.get("photos_base_url") or "",
        hung.get("width"), hung.get("height"), hung.get("nbytes"),
    )
    await _emit_gallery_curated_row(conn, row, sealer=sealer, actor=actor)
    return _row_out(row)


def _row_out(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "kind": row["kind"],
        "local_key": row["local_key"],
        "local_src": row["local_src"],
        "cat": row["cat"],
        "title": row["title"],
        "photos_media_id": row["photos_media_id"],
        "url": f"/api/gallery/media/{int(row['id'])}/image" if row["photos_media_id"] else row["local_src"],
        "width": row["width"],
        "height": row["height"],
        "bytes": row["nbytes"],
        "migrated_at": row["migrated_at"].isoformat() if row["migrated_at"] else None,
    }


async def migrate_one(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    *,
    local_key: str,
    src: str,
    cat: str,
    title: str,
    who: str,
) -> dict[str, Any]:
    existing = await conn.fetchrow(
        "SELECT id, photos_media_id FROM gallery_media WHERE kind='wall' AND local_key=$1",
        local_key,
    )
    if existing and existing["photos_media_id"]:
        return {"ok": True, "skipped": True, "id": int(existing["id"]), "local_key": local_key}
    path = resolve_static(src)
    if path is None:
        raise PhotosError(f"找不到本地文件：{src}")
    raw = path.read_bytes()
    hung = await upload_bytes(conn, sealer, http, raw=raw, mime=_guess_mime(path), description=title or local_key, who=who)
    out = await upsert_wall_row(
        conn, local_key=local_key, local_src=src.split("?", 1)[0], cat=cat, title=title, hung=hung, sealer=sealer, actor=who,
    )
    out.update({"ok": True, "skipped": False})
    return out


async def upsert_drawing_row(
    conn: asyncpg.Connection,
    *,
    drawing_id: int,
    title: str,
    hung: dict[str, Any],
    sealer: Sealer | None = None,
    actor: str = "gallery",
) -> dict[str, Any]:
    key = str(int(drawing_id))
    local_src = f"/api/nijika/drawings/{key}/image"
    row = await conn.fetchrow(
        """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at, width, height, nbytes, migrated_at)
           VALUES ('drawing', $1, $2, 'drawing', $3, $4, $5, now(), $6, $7, $8, now())
           ON CONFLICT (kind, local_key) DO UPDATE SET
             title = EXCLUDED.title,
             photos_media_id = EXCLUDED.photos_media_id,
             photos_base_url = EXCLUDED.photos_base_url,
             base_url_at = now(),
             width = EXCLUDED.width,
             height = EXCLUDED.height,
             nbytes = EXCLUDED.nbytes,
             migrated_at = now()
           RETURNING id, kind, local_key, local_src, cat, title, photos_media_id, width, height, nbytes, migrated_at""",
        key, local_src, (title or key)[:300],
        hung["photos_media_id"], hung.get("photos_base_url") or "",
        hung.get("width"), hung.get("height"), hung.get("nbytes"),
    )
    await _emit_gallery_curated_row(conn, row, sealer=sealer, actor=actor)
    return _row_out(row)


async def mirror_drawing(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    *,
    drawing_id: int,
    raw: bytes,
    mime: str,
    title: str,
    who: str,
    cache_dir: str = "",
    cache_max_mb: int = 10240,
) -> dict[str, Any] | None:
    """画完一张后尽量镜像到相册，并顺手写入本地磁盘缓存；没连或失败返回 None，不挡画画。"""
    if not await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN):
        return None
    try:
        eff_mime = mime or "image/png"
        hung = await upload_bytes(conn, sealer, http, raw=raw, mime=eff_mime, description=title or f"drawing-{drawing_id}", who=who)
        if cache_dir and hung.get("photos_media_id"):
            await asyncio.to_thread(_cache_put, _cache_root(cache_dir), cache_stem(hung["photos_media_id"], 0), raw, eff_mime, cache_max_mb)
        return await upsert_drawing_row(conn, drawing_id=drawing_id, title=title, hung=hung, sealer=sealer, actor=who)
    except PhotosError as exc:
        log.warning("gphotos mirror_drawing failed drawing_id=%s: %s", drawing_id, exc)
        return None


async def upsert_song_art_row(
    conn: asyncpg.Connection,
    *,
    image_id: int,
    title: str,
    hung: dict[str, Any],
    sealer: Sealer | None = None,
    actor: str = "gallery",
) -> dict[str, Any]:
    """把曲绘的 Google Photos 指针记入 gallery_media（kind='song_art'）。"""
    key = str(int(image_id))
    local_src = f"/api/atelier/images/{key}/image"
    row = await conn.fetchrow(
        """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at, width, height, nbytes, migrated_at)
           VALUES ('song_art', $1, $2, 'song_art', $3, $4, $5, now(), $6, $7, $8, now())
           ON CONFLICT (kind, local_key) DO UPDATE SET
             title = EXCLUDED.title,
             photos_media_id = EXCLUDED.photos_media_id,
             photos_base_url = EXCLUDED.photos_base_url,
             base_url_at = now(),
             width = EXCLUDED.width,
             height = EXCLUDED.height,
             nbytes = EXCLUDED.nbytes,
             migrated_at = now()
           RETURNING id, kind, local_key, local_src, cat, title, photos_media_id, width, height, nbytes, migrated_at""",
        key, local_src, (title or f"song-art-{key}")[:300],
        hung["photos_media_id"], hung.get("photos_base_url") or "",
        hung.get("width"), hung.get("height"), hung.get("nbytes"),
    )
    await _emit_gallery_curated_row(conn, row, sealer=sealer, actor=actor)
    return _row_out(row)


async def _post_authed_with_creds(
    client: google_oauth.Client,
    refresh: str,
    http: httpx.AsyncClient,
    url: str,
    *,
    content: bytes | str,
    headers: dict[str, str],
    retry_429: bool = False,
) -> httpx.Response:
    """不占用数据库连接的版本：直接用已读出的 OAuth 凭据发请求。"""
    token = await _access_token_for(http, client, refresh)
    refreshed = False
    delays = WRITE_RETRY_DELAYS if retry_429 else ()
    for attempt in range(len(delays) + 1):
        r = await http.post(url, content=content, headers={"Authorization": f"Bearer {token}", **headers})
        if r.status_code == 401 and not refreshed:
            refreshed = True
            token = await _access_token_for(http, client, refresh, force_refresh=True)
            r = await http.post(url, content=content, headers={"Authorization": f"Bearer {token}", **headers})
        if retry_429 and _is_concurrent_write_429(r) and attempt < len(delays):
            delay = delays[attempt]
            log.info("gphotos concurrent write 429 on %s, retrying in %.1fs (%d/%d)", url, delay, attempt + 1, len(delays))
            await asyncio.sleep(delay)
            continue
        return r
    return r  # pragma: no cover


def _parse_created_media(created: httpx.Response, raw_len: int) -> dict[str, Any]:
    if created.status_code >= 400:
        raise _api_error(created)
    results = (created.json() or {}).get("newMediaItemResults") or []
    if not results:
        raise PhotosError("相册没收下这张图")
    first = results[0]
    if first.get("status", {}).get("code") not in (None, 0):
        raise PhotosError(str(first.get("status", {}).get("message") or "相册没收下"))
    media = first.get("mediaItem") or {}
    mid = str(media.get("id") or "")
    if not mid:
        raise PhotosError("相册没返回编号")
    meta = media.get("mediaMetadata") or {}
    return {
        "photos_media_id": mid,
        "photos_base_url": str(media.get("baseUrl") or ""),
        "width": int(meta.get("width") or 0) or None,
        "height": int(meta.get("height") or 0) or None,
        "nbytes": raw_len,
        "product_url": str(media.get("productUrl") or ""),
    }


async def mirror_song_art_pooled(
    pool: asyncpg.Pool,
    sealer: Sealer,
    http: httpx.AsyncClient,
    *,
    image_id: int,
    raw: bytes,
    mime: str,
    title: str,
    who: str,
    cache_dir: str = "",
    cache_max_mb: int = 10240,
) -> dict[str, Any] | None:
    """与 mirror_song_art 等价，但网络上传与本地写盘期间不占数据库连接，避免长时间霸占连接池。"""
    if not raw or len(raw) > MAX_UPLOAD:
        return None
    async with pool.acquire() as conn:
        stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
        if not stored:
            return None
        client = await google_oauth.load_client(conn, sealer)
        if client is None:
            return None
        refresh = sealer.open(stored)
        existing_album = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_ALBUM) or "")
    try:
        eff_mime = mime or "image/png"
        up = await _post_authed_with_creds(
            client, refresh, http,
            UPLOAD_URL,
            content=raw,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Goog-Upload-Protocol": "raw",
                "X-Goog-Upload-Content-Type": eff_mime,
            },
            retry_429=True,
        )
        if up.status_code >= 400:
            raise _api_error(up)
        upload_token = (up.text or "").strip()
        if not upload_token:
            raise PhotosError("上传没拿到凭证")
        new_album_id = ""
        async with _write_lock():
            album_id = existing_album
            if not album_id:
                async with pool.acquire() as conn:
                    album_id = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_ALBUM) or "")
            if not album_id:
                r = await _post_authed_with_creds(
                    client, refresh, http,
                    f"{API}/albums",
                    content=json.dumps({"album": {"title": ALBUM_TITLE}}),
                    headers={"Content-Type": "application/json"},
                    retry_429=True,
                )
                if r.status_code >= 400:
                    raise _api_error(r)
                album_id = str((r.json() or {}).get("id") or "")
                if not album_id:
                    raise PhotosError("建专辑失败")
                new_album_id = album_id
            body = {
                "albumId": album_id,
                "newMediaItems": [{
                    "description": (title or f"song-art-{image_id}")[:300],
                    "simpleMediaItem": {"uploadToken": upload_token},
                }],
            }
            created = await _post_authed_with_creds(
                client, refresh, http,
                f"{API}/mediaItems:batchCreate",
                content=json.dumps(body),
                headers={"Content-Type": "application/json"},
                retry_429=True,
            )
        hung = _parse_created_media(created, len(raw))
        if cache_dir and hung.get("photos_media_id"):
            await asyncio.to_thread(_cache_put, _cache_root(cache_dir), cache_stem(hung["photos_media_id"], 0), raw, eff_mime, cache_max_mb)
        async with pool.acquire() as conn:
            if new_album_id:
                await _set(conn, KEY_ALBUM, new_album_id, who)
            return await upsert_song_art_row(conn, image_id=image_id, title=title, hung=hung, sealer=sealer, actor=who)
    except PhotosError as exc:
        log.warning("gphotos mirror_song_art_pooled failed image_id=%s: %s", image_id, exc)
        return None


async def mirror_song_art(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    *,
    image_id: int,
    raw: bytes,
    mime: str,
    title: str,
    who: str,
    cache_dir: str = "",
    cache_max_mb: int = 10240,
) -> dict[str, Any] | None:
    """曲绘上传到 Google Photos 并顺手写入本地磁盘缓存（免得刚画完 1 秒又去谷歌下回来）；失败返回 None。"""
    if not await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN):
        return None
    try:
        eff_mime = mime or "image/png"
        hung = await upload_bytes(
            conn, sealer, http,
            raw=raw, mime=eff_mime,
            description=(title or f"song-art-{image_id}")[:300],
            who=who,
        )
        if cache_dir and hung.get("photos_media_id"):
            await asyncio.to_thread(_cache_put, _cache_root(cache_dir), cache_stem(hung["photos_media_id"], 0), raw, eff_mime, cache_max_mb)
        return await upsert_song_art_row(conn, image_id=image_id, title=title, hung=hung, sealer=sealer, actor=who)
    except PhotosError as exc:
        log.warning("gphotos mirror_song_art failed image_id=%s: %s", image_id, exc)
        return None


BATCH_GET_MAX = 50


async def batch_refresh_base_urls(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    rows: list[Any],
) -> dict[int, str]:
    """用官方 mediaItems:batchGet（单次最多 50 张）批量换取最新 lh3 临时直链，避免逐张串行回源。
    未过期（<50 分钟）的直接复用数据库缓存，0 次调谷歌；未连相册或单批失败时静默降级，由客户端自动回退 OCI。"""
    now = datetime.now(timezone.utc)
    result: dict[int, str] = {}
    stale_by_mid: dict[str, list[int]] = {}
    for r in rows:
        rid = int(r["id"])
        mid = str(r.get("photos_media_id") or "") if isinstance(r, dict) else str(r["photos_media_id"] or "")
        if not mid:
            continue
        cached = str(r.get("photos_base_url") or "") if isinstance(r, dict) else str(r["photos_base_url"] or "")
        at = r.get("base_url_at") if isinstance(r, dict) else r["base_url_at"]
        if cached and at and (now - at).total_seconds() < BASE_URL_TTL_S:
            result[rid] = cached
        else:
            stale_by_mid.setdefault(mid, []).append(rid)

    if not stale_by_mid:
        return result

    try:
        client, refresh = await _load_auth(conn, sealer)
        token = await _access_token_for(http, client, refresh)
    except PhotosError:
        return result

    mids = list(stale_by_mid.keys())
    chunks = [mids[i : i + BATCH_GET_MAX] for i in range(0, len(mids), BATCH_GET_MAX)]

    async def fetch_chunk(chunk: list[str]) -> list[tuple[str, str]]:
        nonlocal token
        params = [("mediaItemIds", m) for m in chunk]
        r = await http.get(f"{API}/mediaItems:batchGet", params=params, headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 401:
            token = await _access_token_for(http, client, refresh, force_refresh=True)
            r = await http.get(f"{API}/mediaItems:batchGet", params=params, headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            log.warning("gphotos mediaItems:batchGet failed status=%s", r.status_code)
            return []
        pairs: list[tuple[str, str]] = []
        for entry in (r.json() or {}).get("mediaItemResults") or []:
            media = entry.get("mediaItem") or {}
            m = str(media.get("id") or "")
            base = str(media.get("baseUrl") or "")
            if m and base:
                pairs.append((m, base))
        return pairs

    # batchGet 是只读接口，各 50 张分片可并行（限 4 并发避免突发峰值）
    sem = asyncio.Semaphore(4)

    async def guarded(chunk: list[str]) -> list[tuple[str, str]]:
        async with sem:
            try:
                return await fetch_chunk(chunk)
            except (httpx.HTTPError, PhotosError) as exc:
                log.warning("gphotos batch_refresh_base_urls chunk failed: %s", exc)
                return []

    batches = await asyncio.gather(*(guarded(c) for c in chunks))
    updates: list[tuple[str, int]] = []
    for pairs in batches:
        for mid, base in pairs:
            for rid in stale_by_mid.get(mid, ()):
                result[rid] = base
                updates.append((base, rid))

    if updates and viewer.writes_allowed():
        await conn.executemany(
            "UPDATE gallery_media SET photos_base_url=$1, base_url_at=now() WHERE id=$2",
            updates,
        )
    return result


async def batch_refresh_base_urls_by_ids(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient,
    media_ids: list[int],
) -> dict[int, str]:
    """按 gallery_media.id 列表批量查表并刷新直连 baseUrl（供画桌等外部域经适配器调用，消除跨表 JOIN）。"""
    clean_ids = sorted({int(mid) for mid in media_ids if mid and int(mid) > 0})
    if not clean_ids:
        return {}
    rows = await conn.fetch(
        """SELECT id, photos_media_id, photos_base_url, base_url_at
             FROM gallery_media
            WHERE id = ANY($1::bigint[]) AND photos_media_id <> ''""",
        clean_ids,
    )
    if not rows:
        return {}
    return await batch_refresh_base_urls(conn, sealer, http, rows)


async def list_media(
    conn: asyncpg.Connection,
    *,
    kind: str = "",
    cat: str = "",
    limit: int = 200,
    include_direct: bool = False,
    sealer: Sealer | None = None,
    http: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    n = max(1, min(int(limit or 200), 500))
    cols = "id, kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at, width, height, nbytes, migrated_at"
    if kind and cat:
        rows = await conn.fetch(
            f"SELECT {cols} FROM gallery_media WHERE kind=$1 AND cat=$2 ORDER BY id DESC LIMIT $3",
            kind, cat, n,
        )
    elif kind:
        rows = await conn.fetch(
            f"SELECT {cols} FROM gallery_media WHERE kind=$1 ORDER BY id DESC LIMIT $2",
            kind, n,
        )
    else:
        rows = await conn.fetch(
            f"SELECT {cols} FROM gallery_media ORDER BY id DESC LIMIT $1",
            n,
        )
    direct_map: dict[int, str] = {}
    if include_direct and sealer is not None and http is not None and rows:
        direct_map = await batch_refresh_base_urls(conn, sealer, http, rows)
    out = []
    for r in rows:
        item = _row_out(r)
        if include_direct:
            dbase = direct_map.get(int(r["id"]), "")
            if dbase:
                item["direct_base_url"] = dbase
        out.append(item)
    return out


async def _fetch_media_base_url(http: httpx.AsyncClient, client: google_oauth.Client, refresh: str, mid: str) -> str:
    token = await _access_token_for(http, client, refresh)
    r = await http.get(f"{API}/mediaItems/{mid}", headers={"Authorization": f"Bearer {token}"})
    if r.status_code == 401:
        token = await _access_token_for(http, client, refresh, force_refresh=True)
        r = await http.get(f"{API}/mediaItems/{mid}", headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise _api_error(r)
    base = str((r.json() or {}).get("baseUrl") or "")
    if not base:
        raise PhotosError("相册没给看图地址")
    return base


async def refresh_base_url(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, row: asyncpg.Record) -> str:
    mid = row["photos_media_id"]
    if not mid:
        raise PhotosError("这张还没迁到相册")
    cached = row["photos_base_url"] or ""
    at = row["base_url_at"]
    if cached and at and (datetime.now(timezone.utc) - at).total_seconds() < BASE_URL_TTL_S:
        return cached
    client, refresh = await _load_auth(conn, sealer)
    base = await _fetch_media_base_url(http, client, refresh, str(mid))
    if viewer.writes_allowed():
        await conn.execute(
            "UPDATE gallery_media SET photos_base_url=$1, base_url_at=now() WHERE id=$2",
            base, int(row["id"]),
        )
    return base


THUMB_WIDTHS = (400, 600, 900, 1200)   # 网格要的小图宽度；别的值一律当原图，免得缓存被随便的宽度刷满
_MIME_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "application/zip": ".zip"}


def _cache_root(cache_dir: str) -> Path | None:
    if not cache_dir:
        return None
    root = Path(cache_dir).expanduser()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return root


def _cache_get(root: Path | None, stem: str) -> tuple[bytes, str] | None:
    if root is None:
        return None
    for ext, mime in ((v, k) for k, v in _MIME_EXT.items()):
        f = root / f"{stem}{ext}"
        if f.is_file():
            try:
                f.touch()   # 记最近用过，清理时最后删
                return f.read_bytes(), mime
            except OSError:
                return None
    return None


# 各缓存目录的大概总大小：第一次扫一遍，之后每写一张加上去，超了才再扫一遍清理。
# 原来每写一张都把整个目录扫一遍算大小，三千张时每次约 28ms，期间整个服务都在等（2026-11-16 实测）。
_cache_sizes: dict[str, int] = {}


def _cache_put(root: Path | None, stem: str, raw: bytes, mime: str, max_mb: int) -> None:
    ext = _MIME_EXT.get(mime)
    if root is None or ext is None or not raw:
        return
    try:
        target = root / f"{stem}{ext}"
        old = target.stat().st_size if target.is_file() else 0
        tmp = root / f".{stem}{ext}.tmp"
        tmp.write_bytes(raw)
        tmp.replace(target)
        limit = max(64, int(max_mb)) * 1024 * 1024
        key = str(root)
        if key in _cache_sizes:
            _cache_sizes[key] += len(raw) - old
            if _cache_sizes[key] <= limit:
                return
        files = [f for f in root.iterdir() if f.is_file() and not f.name.startswith(".")]
        total = sum(f.stat().st_size for f in files)
        if total > limit:
            for f in sorted(files, key=lambda x: x.stat().st_mtime):
                total -= f.stat().st_size
                f.unlink(missing_ok=True)
                if total <= limit * 0.8:
                    break
        _cache_sizes[key] = total
    except OSError:
        pass   # 缓存写不进去不影响看图


async def fetch_image_bytes(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, media_id: int,
                            *, width: int = 0, cache_dir: str = "", cache_max_mb: int = 10240) -> tuple[bytes, str]:
    """width 是网格要的小图（THUMB_WIDTHS 里的），0 是原图。取过的存在 cache_dir：同一张第二次起不用再去谷歌。"""
    w = width if width in THUMB_WIDTHS else 0
    row = await conn.fetchrow("SELECT * FROM gallery_media WHERE id=$1", int(media_id))
    if row is None:
        raise PhotosError("没有这张图")
    if row["photos_media_id"]:
        # 缓存按相册里的那张图认（重新迁过就是另一张），不只按本地编号
        root = _cache_root(cache_dir)
        stem = cache_stem(str(row["photos_media_id"]), w)
        hit = await asyncio.to_thread(_cache_get, root, stem)
        if hit is not None:
            return hit
        base = await refresh_base_url(conn, sealer, http, row)
        # =d 原图；=wN 宽 N 的小图（相册那边缩好再给，几十 KB）
        url = base + (f"=w{w}" if w else "=d")
        r = await http.get(url)
        if r.status_code >= 400:
            raise PhotosError("相册图取不下来")
        mime = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        await asyncio.to_thread(_cache_put, root, stem, r.content, mime, cache_max_mb)
        return r.content, mime
    path = resolve_static(row["local_src"])
    if path is None:
        raise PhotosError("本地也没有这张图")
    return path.read_bytes(), _guess_mime(path)


async def fetch_image_bytes_via_pool(
    pool: asyncpg.Pool,
    sealer: Sealer,
    http: httpx.AsyncClient,
    media_id: int,
    *,
    width: int = 0,
    cache_dir: str = "",
    cache_max_mb: int = 10240,
) -> tuple[bytes, str]:
    """通过连接池按需短借连接读取相册图：优先命中本地磁盘缓存，外网回源期间不占用数据库连接。"""
    w = width if width in THUMB_WIDTHS else 0
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM gallery_media WHERE id=$1", int(media_id))
    if row is None:
        raise PhotosError("没有这张图")
    photos_mid = str(row["photos_media_id"] or "")
    cached_base = str(row["photos_base_url"] or "")
    base_at = row["base_url_at"]
    local_src = str(row["local_src"] or "")

    if photos_mid:
        root = _cache_root(cache_dir)
        stem = cache_stem(photos_mid, w)
        hit = await asyncio.to_thread(_cache_get, root, stem)
        if hit is not None:
            return hit
        need_refresh = not (cached_base and base_at and (datetime.now(timezone.utc) - base_at).total_seconds() < BASE_URL_TTL_S)
        refreshed = False
        base = cached_base
        if need_refresh:
            async with pool.acquire() as conn:
                client, refresh = await _load_auth(conn, sealer)
            base = await _fetch_media_base_url(http, client, refresh, photos_mid)
            refreshed = True
        url = base + (f"=w{w}" if w else "=d")
        r = await http.get(url)
        if r.status_code >= 400 and not refreshed:
            # 缓存的 baseUrl 提前失效时现场重拉一次
            async with pool.acquire() as conn:
                client, refresh = await _load_auth(conn, sealer)
            base = await _fetch_media_base_url(http, client, refresh, photos_mid)
            refreshed = True
            r = await http.get(base + (f"=w{w}" if w else "=d"))
        if r.status_code >= 400:
            raise PhotosError("相册图取不下来")
        if refreshed and viewer.writes_allowed():
            async with pool.acquire() as conn:
                await conn.execute("UPDATE gallery_media SET photos_base_url=$1, base_url_at=now() WHERE id=$2", base, int(media_id))
        mime = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        await asyncio.to_thread(_cache_put, root, stem, r.content, mime, cache_max_mb)
        return r.content, mime

    path = resolve_static(local_src)
    if path is None:
        raise PhotosError("本地也没有这张图")
    return path.read_bytes(), _guess_mime(path)


# —— 看图里删掉的图（迁移 101）：只从看图里拿掉，能恢复 ——
TRASH_KINDS = ("wall", "draw")


def _make_static_thumb(path: Path, width: int, cache_file: Path | None) -> tuple[bytes, str]:
    from PIL import Image
    import io

    if cache_file is not None and cache_file.is_file():
        return cache_file.read_bytes(), "image/webp"
    with Image.open(path) as im:
        im.load()
        w, h = im.size
        if w > width:
            nh = max(1, round(h * width / w))
            im = im.resize((width, nh), Image.Resampling.LANCZOS)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="WEBP", quality=82, method=4)
        data = buf.getvalue()
    if cache_file is not None:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(cache_file)
        except OSError:
            pass
    return data, "image/webp"


async def static_thumb_bytes(src: str, *, width: int = 600, cache_dir: str = "") -> tuple[bytes, str]:
    """把站内 /static/nijika/ 下的 2K 壁纸压成 600px WebP 缩略图并落盘缓存，网格滑动不再解码 2.3MB 原图。"""
    path = resolve_static(src)
    if path is None:
        raise PhotosError("找不到静态图")
    w = width if width in THUMB_WIDTHS else 600
    cache_file: Path | None = None
    if cache_dir:
        try:
            root = _cache_root(cache_dir)
            if root is not None:
                st = path.stat()
                sig = hashlib.sha256(f"{src.split('?', 1)[0]}:{st.st_mtime_ns}:{st.st_size}:{w}".encode()).hexdigest()[:24]
                cache_file = root / f"static-{sig}-w{w}.webp"
        except OSError:
            cache_file = None
    return await asyncio.to_thread(_make_static_thumb, path, w, cache_file)


async def remove_from_album_and_purge(
    conn: asyncpg.Connection,
    sealer: Sealer,
    http: httpx.AsyncClient | None,
    *,
    gallery_media_ids: tuple[int, ...] | list[int] = (),
    kind_keys: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    cache_dir: str = "",
) -> dict[str, Any]:
    """删图联动：清理 gallery_media 索引、本地磁盘缓存，并调用 Google Photos API 把箱庭上传的图移出「箱庭」相册。
    说明：Google Photos Library API 不提供永久删除图库本体的接口，最高权限是 albums:batchRemoveMediaItems。"""
    mids = [int(x) for x in gallery_media_ids if x]
    rows: list[Any] = []
    if mids:
        rows.extend(await conn.fetch("SELECT id, kind, local_key, photos_media_id FROM gallery_media WHERE id = ANY($1::bigint[])", mids))
    for k, lk in kind_keys:
        if not k or not lk:
            continue
        rows.extend(await conn.fetch("SELECT id, kind, local_key, photos_media_id FROM gallery_media WHERE kind = $1 AND local_key = $2", str(k), str(lk)))

    by_id: dict[int, Any] = {}
    for r in rows:
        by_id[int(r["id"])] = r
    if not by_id:
        return {"purged": 0, "gphotos_removed": False, "gphotos_note": ""}

    pids = [str(r["photos_media_id"]) for r in by_id.values() if r["photos_media_id"]]
    gphotos_removed = False
    gphotos_note = ""
    if pids and http is not None:
        album_id = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_ALBUM)
        has_token = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
        if album_id and has_token:
            try:
                async with _write_lock():
                    for i in range(0, len(pids), 50):
                        chunk = pids[i : i + 50]
                        resp = await _post_authed(
                            conn, sealer, http,
                            f"{API}/albums/{album_id}:batchRemoveMediaItems",
                            content=json.dumps({"mediaItemIds": chunk}),
                            headers={"Content-Type": "application/json"},
                            retry_429=True,
                        )
                        if resp.status_code >= 400:
                            raise _api_error(resp)
                gphotos_removed = True
            except PhotosError as exc:
                gphotos_note = str(exc)
                log.warning("gphotos batchRemoveMediaItems failed: %s", exc)

    if cache_dir and pids:
        root = _cache_root(cache_dir)
        if root is not None:
            for pid in pids:
                for w in (0, *THUMB_WIDTHS):
                    stem = cache_stem(pid, w)
                    for p in root.glob(f"{stem}.*"):
                        try:
                            p.unlink(missing_ok=True)
                        except OSError:
                            pass

    del_ids = list(by_id.keys())
    await conn.execute("DELETE FROM gallery_media WHERE id = ANY($1::bigint[])", del_ids)
    return {"purged": len(del_ids), "gphotos_removed": gphotos_removed, "gphotos_note": gphotos_note}


async def list_trash(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT kind, local_key, deleted_at FROM gallery_trash ORDER BY deleted_at DESC")
    return [{"kind": r["kind"], "key": r["local_key"], "deleted_at": r["deleted_at"].isoformat()} for r in rows]


async def trash_item(conn: asyncpg.Connection, *, kind: str, key: str, who: str) -> None:
    await conn.execute(
        """INSERT INTO gallery_trash (kind, local_key, deleted_by) VALUES ($1, $2, $3)
           ON CONFLICT (kind, local_key) DO UPDATE SET deleted_at = now(), deleted_by = EXCLUDED.deleted_by""",
        kind, key, who,
    )


async def clear_trash_entry(conn: asyncpg.Connection, *, kind: str, local_key: str) -> bool:
    """按 (kind, local_key) 清理 gallery_trash 记录（供画作删除等域外调用，避免裸 SQL 耦合）。"""
    gone = await conn.execute("DELETE FROM gallery_trash WHERE kind=$1 AND local_key=$2", kind, local_key)
    return gone.endswith(" 1")


async def restore_item(conn: asyncpg.Connection, *, kind: str, key: str) -> bool:
    return await clear_trash_entry(conn, kind=kind, local_key=key)


def _trash_target(bag: Any) -> tuple[str, str] | None:
    if not isinstance(bag, dict):
        return None
    kind = str(bag.get("kind") or "").strip()
    key = str(bag.get("key") or "").strip()[:200]
    if kind not in TRASH_KINDS or not key:
        return None
    return kind, key


_IMAGE_HEADERS = {
    # 一个编号对应的图不会变：浏览器存一周，翻回来不再请求（原来 10 分钟）
    "Cache-Control": "private, max-age=604800, immutable",
    "CDN-Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


async def handle_oauth_callback(
    q: Any,
    who: Principal,
    *,
    state: Any,
    google_http: Any,
    audit_fn: Any,
) -> Response:
    """处理 Google Photos OAuth 回调（经 google_oauth 回调注册表由公共回调动态派发）。"""
    def page(ok: bool, msg: str, **kw: str) -> Response:
        return HTMLResponse(
            result_page(ok, msg, **kw),
            headers={"cache-control": "no-store", "referrer-policy": "no-referrer"},
        )

    if q.get("error"):
        async with state.pool.acquire() as conn:
            await conn.execute("DELETE FROM oauth_states WHERE state = $1", q.get("state", ""))
        return page(
            False,
            "在 Google 的同意页上取消了，什么都没存。" if q.get("error") == "access_denied" else f"Google 返回了：{q.get('error')}",
        )
    try:
        async with google_http() as http, state.pool.acquire() as conn:
            label = await finish(conn, state.sealer, state.settings, http, q.get("code", ""), q.get("state", ""), who.actor)
            await ensure_album(conn, state.sealer, http, who.actor)
    except ApiDisabled as exc:
        async with state.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM settings WHERE key IN ($1, $2, $3, $4)",
                KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_ALBUM,
            )
            client = await google_oauth.load_client(conn, state.sealer)
        await audit_fn(who, "gphotos_connect", {}, {"error": str(exc)}, ok=False)
        return page(
            False,
            "你在 Google 那边同意了，但这个 Google Cloud 项目还没启用 Google Photos Library API，箱庭存不了图，所以没存授权。点下面启用，等一两分钟再连一次。",
            link=enable_url(client.client_id if client else ""),
            link_text="去启用 Google Photos Library API",
        )
    except PhotosError as exc:
        await audit_fn(who, "gphotos_connect", {}, {"error": str(exc)}, ok=False)
        return page(False, str(exc))
    await audit_fn(who, "gphotos_connect", {"account": label}, {"ok": True})
    return page(True, "可以往「箱庭」专辑里存壁纸和虹夏画的图了。回箱庭打开看图，点「迁到谷歌相册」。")


def register_oauth_callback() -> None:
    google_oauth.register_callback_handler(
        PROVIDER,
        is_ours_fn=is_ours,
        handle_callback_fn=handle_oauth_callback,
    )


def unregister_oauth_callback() -> None:
    google_oauth.unregister_callback_handler(PROVIDER)


register_oauth_callback()


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, google_http: Any) -> list[Route]:
    @api_wrap("sealed", owner_only=True)
    async def api_start(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                url = await start(conn, state.sealer, state.settings, who.actor)
        except PhotosError as exc:
            return json_fn(400, {"error": "gphotos", "detail": str(exc)})
        return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})
    @api_wrap("sealed", owner_only=True)
    async def api_status(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            if request.method == "DELETE":
                if who.via == "viewer" or not viewer.writes_allowed():
                    return json_fn(403, {"ok": False, "error": "read_only"})
                async with google_http() as http:
                    gone = await disconnect(conn, state.sealer, http)
                return json_fn(200, {"connected": False, "ok": gone})
            return json_fn(200, await status(conn))

    @api_wrap(("read", "nijika"))
    async def api_list(request: Request, who: Principal) -> Response:
        kind = str(request.query_params.get("kind") or "")
        cat = str(request.query_params.get("cat") or "")
        direct = str(request.query_params.get("direct") or "").strip().lower() in ("1", "true", "yes")
        try:
            limit = int(request.query_params.get("limit") or 200)
        except ValueError:
            limit = 200
        async with state.pool.acquire() as conn:
            if direct:
                async with shared_http(getattr(state, "google_transport", None)) as http:
                    items = await list_media(
                        conn, kind=kind, cat=cat, limit=limit,
                        include_direct=True, sealer=state.sealer, http=http,
                    )
            else:
                items = await list_media(conn, kind=kind, cat=cat, limit=limit)
        return json_fn(200, {"ok": True, "items": items})

    @api_wrap(("read", "nijika"))
    async def api_image(request: Request, who: Principal) -> Response:
        try:
            mid = int(request.path_params["media_id"])
        except (KeyError, ValueError):
            return json_fn(404, {"error": "not_found"})
        try:
            try:
                width = int(request.query_params.get("w") or 0)
            except ValueError:
                width = 0
            st = state.settings
            async with shared_http(getattr(state, "google_transport", None)) as http:
                raw, mime = await fetch_image_bytes_via_pool(
                    state.pool, state.sealer, http, mid, width=width,
                    cache_dir=getattr(st, "gallery_cache_dir", ""),
                    cache_max_mb=getattr(st, "gallery_cache_max_mb", 10240),
                )
        except PhotosError as exc:
            return json_fn(404, {"error": "not_found", "detail": str(exc)})
        return Response(raw, media_type=mime, headers=_IMAGE_HEADERS)

    @api_wrap("write", owner_only=True)
    async def api_migrate_batch(request: Request, who: Principal) -> Response:
        """一次迁一批壁纸。body: { items: [{ id, src, cat, name }] }"""
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观不能迁图"})
        try:
            bag = await request.json()
        except Exception:
            bag = {}
        items = bag.get("items") if isinstance(bag, dict) else None
        if not isinstance(items, list) or not items:
            return json_fn(400, {"ok": False, "error": "需要 items"})
        if len(items) > 20:
            return json_fn(400, {"ok": False, "error": "一次最多 20 张"})
        out: list[dict[str, Any]] = []
        try:
            async with google_http() as http, state.pool.acquire() as conn:
                await ensure_album(conn, state.sealer, http, who.actor)
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    key = str(it.get("id") or "").strip()
                    src = str(it.get("src") or "").strip()
                    if not key or not src:
                        continue
                    try:
                        out.append(await migrate_one(
                            conn, state.sealer, http,
                            local_key=key, src=src,
                            cat=str(it.get("cat") or ""),
                            title=str(it.get("name") or key)[:300],
                            who=who.actor,
                        ))
                    except PhotosError as exc:
                        out.append({"ok": False, "local_key": key, "error": str(exc)})
                st = await status(conn)
        except PhotosError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "results": out, "status": st})

    @api_wrap(("read", "nijika"))
    async def api_trash_list(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            items = await list_trash(conn)
        return json_fn(200, {"ok": True, "items": items})

    @api_wrap("write", owner_only=True)
    async def api_trash_write(request: Request, who: Principal) -> Response:
        """POST 删掉一张（放进「已删除」），DELETE 恢复。body: { kind: wall|draw, key }"""
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观不能删图"})
        try:
            bag = await request.json()
        except Exception:
            bag = {}
        target = _trash_target(bag)
        if target is None:
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": "要 kind（wall 或 draw）和 key"})
        kind, key = target
        async with state.pool.acquire() as conn:
            if request.method == "DELETE":
                restored = await restore_item(conn, kind=kind, key=key)
                return json_fn(200, {"ok": True, "restored": restored})
            await trash_item(conn, kind=kind, key=key, who=who.actor)
        return json_fn(200, {"ok": True})

    @api_wrap(("read", "nijika"))
    async def api_static_thumb(request: Request, who: Principal) -> Response:
        src = str(request.query_params.get("src") or "").strip()
        if not src.startswith("/static/nijika/"):
            return json_fn(404, {"error": "not_found"})
        try:
            width = int(request.query_params.get("w") or 600)
        except ValueError:
            width = 600
        try:
            raw, mime = await static_thumb_bytes(
                src, width=width, cache_dir=getattr(state.settings, "gallery_cache_dir", ""),
            )
        except PhotosError as exc:
            return json_fn(404, {"error": "not_found", "detail": str(exc)})
        return Response(raw, media_type=mime, headers={
            "Cache-Control": "private, max-age=604800, immutable",
            "X-Content-Type-Options": "nosniff",
        })

    return [
        Route("/api/connect/gphotos/start", api_start),
        Route("/api/connect/gphotos", api_status, methods=["GET", "DELETE"]),
        Route("/api/gallery/trash", api_trash_list, methods=["GET"]),
        Route("/api/gallery/trash", api_trash_write, methods=["POST", "DELETE"]),
        Route("/api/gallery/media", api_list, methods=["GET"]),
        Route("/api/gallery/media/{media_id:int}/image", api_image, methods=["GET"]),
        Route("/api/gallery/static-thumb", api_static_thumb, methods=["GET"]),
        Route("/api/gallery/migrate", api_migrate_batch, methods=["POST"]),
    ]
