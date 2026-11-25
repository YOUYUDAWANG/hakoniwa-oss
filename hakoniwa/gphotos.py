"""谷歌相册（Photos）：看图库与助手画作的外置存储。

用户 2026-11-16：「把图片都存到谷歌图片里面就很省事了」「现有壁纸库也要迁过去」。

Google 2025-03 起第三方只能读写「本 App 上传」的图：
- 上传 / 建专辑：photoslibrary.appendonly
- 列出 / 取回：photoslibrary.readonly.appcreateddata
迁壁纸 = 箱庭把站内图重新上传进相册，再从那边读。

授权复用设置页 Google OAuth 客户端；回调与 Gmail / 网盘共用 /api/connect/gmail/callback，按 state.provider 分流。
"""

from __future__ import annotations

import asyncio

import html
import json
import hashlib
import logging
import mimetypes
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import asyncpg
import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import mail, viewer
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
    client = await mail.load_client(conn, sealer)
    if client is None:
        raise PhotosError("先在设置页填 Google OAuth 客户端的 ID 和密钥")
    state = secrets.token_urlsafe(24)
    await conn.execute("DELETE FROM oauth_states WHERE created_at < now() - interval '15 minutes'")
    await conn.execute("INSERT INTO oauth_states(state, provider, created_by) VALUES ($1, $2, $3)", state, PROVIDER, who)
    return mail.AUTH_URL + "?" + urlencode({
        "client_id": client.client_id,
        "redirect_uri": mail.redirect_uri(settings),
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
    client = await mail.load_client(conn, sealer)
    if client is None:
        raise PhotosError("客户端设置不见了")
    try:
        tok = await mail._post_token(http, {  # noqa: SLF001
            "code": code, "client_id": client.client_id, "client_secret": client.client_secret,
            "redirect_uri": mail.redirect_uri(settings), "grant_type": "authorization_code",
        })
    except mail.MailError as exc:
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
        await http.post(mail.REVOKE_URL, data={"token": sealer.open(stored)})
    except httpx.HTTPError:
        pass
    await conn.execute("DELETE FROM settings WHERE key = ANY($1::text[])", [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_ALBUM])
    return True


async def access_token(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient) -> str:
    stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
    client = await mail.load_client(conn, sealer)
    if not stored or client is None:
        raise PhotosError("还没连谷歌相册")
    try:
        return await mail.access_token(http, client, sealer.open(stored))
    except mail.ReauthError as exc:
        raise PhotosError("谷歌相册的授权失效了，要重新连接一次") from exc
    except mail.MailError as exc:
        raise PhotosError(str(exc)) from exc


async def ensure_album(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, who: str) -> str:
    existing = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_ALBUM)
    if existing:
        return str(existing)
    token = await access_token(conn, sealer, http)
    r = await http.post(
        f"{API}/albums",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        content=json.dumps({"album": {"title": ALBUM_TITLE}}),
    )
    if r.status_code >= 400:
        raise _api_error(r)
    album_id = str((r.json() or {}).get("id") or "")
    if not album_id:
        raise PhotosError("建专辑失败")
    await _set(conn, KEY_ALBUM, album_id, who)
    return album_id


def _guess_mime(path: Path, fallback: str = "image/jpeg") -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return mime
    return fallback


def resolve_static(src: str) -> Path | None:
    """把 /static/... 解析成本地文件；拒绝跳出 static。

    线上 hakoniwa/static/nijika 是指向 /var/lib/hakoniwa/assets 的软链（apply.sh 提醒过）。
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
    album_id = await ensure_album(conn, sealer, http, who)
    token = await access_token(conn, sealer, http)
    up = await http.post(
        UPLOAD_URL,
        content=raw,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
            "X-Goog-Upload-Protocol": "raw",
            "X-Goog-Upload-Content-Type": mime or "image/jpeg",
        },
    )
    if up.status_code >= 400:
        raise _api_error(up)
    upload_token = (up.text or "").strip()
    if not upload_token:
        raise PhotosError("上传没拿到凭证")
    body = {
        "albumId": album_id,
        "newMediaItems": [{
            "description": (description or "")[:1000],
            "simpleMediaItem": {"uploadToken": upload_token},
        }],
    }
    created = await http.post(
        f"{API}/mediaItems:batchCreate",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        content=json.dumps(body),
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


async def upsert_wall_row(
    conn: asyncpg.Connection,
    *,
    local_key: str,
    local_src: str,
    cat: str,
    title: str,
    hung: dict[str, Any],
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
    out = await upsert_wall_row(conn, local_key=local_key, local_src=src.split("?", 1)[0], cat=cat, title=title, hung=hung)
    out.update({"ok": True, "skipped": False})
    return out


async def upsert_drawing_row(
    conn: asyncpg.Connection,
    *,
    drawing_id: int,
    title: str,
    hung: dict[str, Any],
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
) -> dict[str, Any] | None:
    """画完一张后尽量镜像到相册；没连或失败返回 None，不挡画画。"""
    if not await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN):
        return None
    try:
        hung = await upload_bytes(conn, sealer, http, raw=raw, mime=mime or "image/png", description=title or f"drawing-{drawing_id}", who=who)
        return await upsert_drawing_row(conn, drawing_id=drawing_id, title=title, hung=hung)
    except PhotosError as exc:
        log.warning("gphotos mirror_drawing failed drawing_id=%s: %s", drawing_id, exc)
        return None


async def upsert_song_art_row(
    conn: asyncpg.Connection,
    *,
    image_id: int,
    title: str,
    hung: dict[str, Any],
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
    return _row_out(row)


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
) -> dict[str, Any] | None:
    """曲绘上传到 Google Photos；没连或失败返回 None，由调用方兜底存本地。"""
    if not await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN):
        return None
    try:
        hung = await upload_bytes(
            conn, sealer, http,
            raw=raw, mime=mime or "image/png",
            description=(title or f"song-art-{image_id}")[:300],
            who=who,
        )
        return await upsert_song_art_row(conn, image_id=image_id, title=title, hung=hung)
    except PhotosError as exc:
        log.warning("gphotos mirror_song_art failed image_id=%s: %s", image_id, exc)
        return None


async def list_media(conn: asyncpg.Connection, *, kind: str = "", cat: str = "", limit: int = 200) -> list[dict[str, Any]]:
    n = max(1, min(int(limit or 200), 500))
    if kind and cat:
        rows = await conn.fetch(
            """SELECT id, kind, local_key, local_src, cat, title, photos_media_id, width, height, nbytes, migrated_at
                 FROM gallery_media WHERE kind=$1 AND cat=$2 ORDER BY id DESC LIMIT $3""",
            kind, cat, n,
        )
    elif kind:
        rows = await conn.fetch(
            """SELECT id, kind, local_key, local_src, cat, title, photos_media_id, width, height, nbytes, migrated_at
                 FROM gallery_media WHERE kind=$1 ORDER BY id DESC LIMIT $2""",
            kind, n,
        )
    else:
        rows = await conn.fetch(
            """SELECT id, kind, local_key, local_src, cat, title, photos_media_id, width, height, nbytes, migrated_at
                 FROM gallery_media ORDER BY id DESC LIMIT $1""",
            n,
        )
    return [_row_out(r) for r in rows]


async def refresh_base_url(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, row: asyncpg.Record) -> str:
    mid = row["photos_media_id"]
    if not mid:
        raise PhotosError("这张还没迁到相册")
    cached = row["photos_base_url"] or ""
    at = row["base_url_at"]
    if cached and at and (datetime.now(timezone.utc) - at).total_seconds() < BASE_URL_TTL_S:
        return cached
    token = await access_token(conn, sealer, http)
    r = await http.get(f"{API}/mediaItems/{mid}", headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise _api_error(r)
    base = str((r.json() or {}).get("baseUrl") or "")
    if not base:
        raise PhotosError("相册没给看图地址")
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
                            *, width: int = 0, cache_dir: str = "", cache_max_mb: int = 2048) -> tuple[bytes, str]:
    """width 是网格要的小图（THUMB_WIDTHS 里的），0 是原图。取过的存在 cache_dir：同一张第二次起不用再去谷歌。"""
    w = width if width in THUMB_WIDTHS else 0
    row = await conn.fetchrow("SELECT * FROM gallery_media WHERE id=$1", int(media_id))
    if row is None:
        raise PhotosError("没有这张图")
    if row["photos_media_id"]:
        # 缓存按相册里的那张图认（重新迁过就是另一张），不只按本地编号
        root = _cache_root(cache_dir)
        stem = hashlib.sha256(str(row["photos_media_id"]).encode()).hexdigest()[:24] + ("-w" + str(w) if w else "-d")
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


# —— 看图里删掉的图（迁移 101）：只从看图里拿掉，能恢复 ——
TRASH_KINDS = ("wall", "draw")


async def list_trash(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT kind, local_key, deleted_at FROM gallery_trash ORDER BY deleted_at DESC")
    return [{"kind": r["kind"], "key": r["local_key"], "deleted_at": r["deleted_at"].isoformat()} for r in rows]


async def trash_item(conn: asyncpg.Connection, *, kind: str, key: str, who: str) -> None:
    await conn.execute(
        """INSERT INTO gallery_trash (kind, local_key, deleted_by) VALUES ($1, $2, $3)
           ON CONFLICT (kind, local_key) DO UPDATE SET deleted_at = now(), deleted_by = EXCLUDED.deleted_by""",
        kind, key, who,
    )


async def restore_item(conn: asyncpg.Connection, *, kind: str, key: str) -> bool:
    gone = await conn.execute("DELETE FROM gallery_trash WHERE kind=$1 AND local_key=$2", kind, key)
    return gone.endswith(" 1")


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


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, google_http: Any) -> list[Route]:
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
        try:
            limit = int(request.query_params.get("limit") or 200)
        except ValueError:
            limit = 200
        async with state.pool.acquire() as conn:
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
            async with google_http() as http, state.pool.acquire() as conn:
                raw, mime = await fetch_image_bytes(conn, state.sealer, http, mid, width=width,
                                                    cache_dir=getattr(st, "gallery_cache_dir", ""),
                                                    cache_max_mb=getattr(st, "gallery_cache_max_mb", 2048))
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

    return [
        Route("/api/connect/gphotos", api_status, methods=["GET", "DELETE"]),
        Route("/api/gallery/trash", api_trash_list, methods=["GET"]),
        Route("/api/gallery/trash", api_trash_write, methods=["POST", "DELETE"]),
        Route("/api/gallery/media", api_list, methods=["GET"]),
        Route("/api/gallery/media/{media_id:int}/image", api_image, methods=["GET"]),
        Route("/api/gallery/migrate", api_migrate_batch, methods=["POST"]),
    ]
