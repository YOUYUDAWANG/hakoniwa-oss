"""箱庭多源云音乐与完整入库工作台客户端及路由（2026-11-17）。

经私有代理（settings.music_online_proxy + music_online_key_file）接入远端在线音乐网关（18383），
向 `#/space` 听歌页统一提供：
1. 4 个在线音源的多源聚合搜索（网易云、QQ、酷我、YouTube Music）；
2. 云端发现（每日推荐、私人漫游、精选歌单、新碟、新歌、我喜欢的音乐、心动模式）与网易云/QQ/YouTube Music 登录；
3. 流媒体票据缓存与 HTTP Range 转发，支持拖动进度条与失效自动重试；
4. 完整入库工作台：单曲/整张专辑/YouTube 链接解析与提交、曲库重复检查、阶段耗时看板、暂停/继续/撤回与元数据修订重试。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import sqlite3
import stat
import time
import unicodedata
import urllib.parse as U
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from . import clock, http_core, music, music_bring, music_match, music_remux, music_title_clean, streams

PROVIDERS: tuple[tuple[str, str], ...] = (
    ("netease", "网易云音乐"),
    ("qq", "QQ音乐"),
    ("kuwo", "酷我音乐"),
    ("youtube", "YouTube Music"),
)
PROVIDER_LABELS: dict[str, str] = dict(PROVIDERS)
LOGIN_PROVIDERS = ("netease", "qq", "ytmusic")
SEARCH_SOURCES: tuple[str, ...] = ("netease", "qq", "kuwo", "youtube")


def search_sources(raw: str | None) -> str:
    """页面传来的音源（all 或逗号隔开的几家）收成网关要的写法：只留四家，什么都不剩就是四家全部。"""
    want = [s.strip().lower() for s in str(raw or "").split(",")]
    picked = [s for s in dict.fromkeys(want) if s in SEARCH_SOURCES]
    return ",".join(picked or SEARCH_SOURCES)


def _pending(raw: dict[str, Any]) -> list[str]:
    """网关这次没等到的音源（它在后台接着搜）。页面过一会儿用同一个词再取一次就能补上。"""
    known = set(SEARCH_SOURCES)
    got = raw.get("pending")
    return [str(x) for x in got if str(x) in known] if isinstance(got, list) else []
TICKET_TTL = 720.0
_TICKETS_CAP = 500
_RESOLVED_CAP = 500
_TICKETS: OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]] = OrderedDict()
_RESOLVED: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
_RESOLVE_FLIGHTS: dict[tuple[int, str, str], asyncio.Task[dict[str, Any]]] = {}
_COVER_URLS: OrderedDict[str, str] = OrderedDict()
_COVER_URL_CAP = 8000
_FMP4_PATCHES_CAP = 512
_FMP4_PATCHES: OrderedDict[str, tuple[tuple[int, int], ...]] = OrderedDict()
_BYTE_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d*)$", re.IGNORECASE | re.ASCII)
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE | re.ASCII)


def _parse_byte_range(header: str | None) -> tuple[int, int | None] | None:
    if not header:
        return None
    m = _BYTE_RANGE_RE.fullmatch(header.strip())
    if not m:
        return None
    lo = int(m.group(1))
    hi = int(m.group(2)) if m.group(2) else None
    if hi is not None and hi < lo:
        return None
    return lo, hi


def _parse_content_range(header: str | None) -> tuple[int, int, str] | None:
    if not header:
        return None
    m = _CONTENT_RANGE_RE.fullmatch(header.strip())
    if not m:
        return None
    lo, hi = int(m.group(1)), int(m.group(2))
    if hi < lo:
        return None
    return lo, hi, m.group(3)


def _put_fmp4_patch(ticket: str, patches: tuple[tuple[int, int], ...]) -> None:
    if not ticket:
        return
    _FMP4_PATCHES[ticket] = patches
    _FMP4_PATCHES.move_to_end(ticket)
    while len(_FMP4_PATCHES) > _FMP4_PATCHES_CAP:
        _FMP4_PATCHES.popitem(last=False)


async def _fmp4_stream_body(
    resp: httpx.Response,
    ticket: str,
    resp_start: int,
    skip_until: int,
    cleanup: Callable[[], Awaitable[None]],
):
    try:
        cached = _FMP4_PATCHES.get(ticket)
        if cached is not None:
            _FMP4_PATCHES.move_to_end(ticket)
            offset = resp_start
            need_patch = bool(cached) and resp_start < cached[-1][0] + cached[-1][1]
            async for chunk in resp.aiter_bytes():
                if not chunk:
                    continue
                chunk_end = offset + len(chunk)
                if chunk_end <= skip_until:
                    offset = chunk_end
                    continue
                if need_patch:
                    chunk = music_remux.apply_zero_ranges(chunk, offset, cached)
                if offset < skip_until:
                    chunk = chunk[skip_until - offset :]
                yield chunk
                offset = chunk_end
            return

        if resp_start != 0:
            async for chunk in resp.aiter_bytes():
                if chunk:
                    yield chunk
            return

        buf = bytearray()
        header_done = False
        patches: tuple[tuple[int, int], ...] = ()
        offset = 0
        async for chunk in resp.aiter_bytes():
            if not chunk:
                continue
            if not header_done:
                buf += chunk
                status = music_remux.fmp4_header_status(buf, limit=music_remux.FMP4_HEADER_MAX_BYTES)
                if status is None:
                    continue
                header_done = True
                patches = music_remux.fmp4_zero_duration_ranges(bytes(buf[:status])) if status > 0 else ()
                _put_fmp4_patch(ticket, patches)
                patched = music_remux.apply_zero_ranges(bytes(buf), 0, patches)
                buf.clear()
                if len(patched) > skip_until:
                    yield patched[skip_until:]
                offset = len(patched)
                continue
            patched = music_remux.apply_zero_ranges(chunk, offset, patches)
            if offset + len(patched) > skip_until:
                yield patched[max(0, skip_until - offset):]
            offset += len(patched)

        if not header_done and buf and len(buf) > skip_until:
            # Truncated probes (e.g. Range: bytes=0-1) must not poison _FMP4_PATCHES.
            yield bytes(buf[skip_until:])
    finally:
        await cleanup()


class OnlineMusicError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def _norm(value: Any) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or "")).casefold()
        if ch.isalnum()
    )


def register_cover_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw.startswith(("https://", "http://")):
        return ""
    key = "online:cover:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    _COVER_URLS[key] = raw
    _COVER_URLS.move_to_end(key)
    while len(_COVER_URLS) > _COVER_URL_CAP:
        _COVER_URLS.popitem(last=False)
    return key


def lookup_cover_url(cover_id: str) -> str | None:
    key = str(cover_id or "")
    url = _COVER_URLS.get(key)
    if url is not None:
        _COVER_URLS.move_to_end(key)
    return url


def _owner_hash(user: str) -> str:
    clean = str(user or "").strip() or "owner"
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def _video_type(raw: dict[str, Any]) -> str:
    """YouTube Music 网关在 extra 里带的视频类型（ATV 正式音频、OMV 上传的音乐视频、UGC 用户视频）。"""
    if raw.get("videoType"):
        return str(raw["videoType"])
    extra = raw.get("extra")
    if isinstance(extra, str) and extra.startswith("{"):
        try:
            extra = json.loads(extra)
        except ValueError:
            return ""
    return str(extra.get("video_type") or "") if isinstance(extra, dict) else ""


def normalize_track(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_id = str(raw.get("id") or "").strip()
    src = str(raw.get("provider") or raw.get("source") or "").strip().lower()
    src_id = str(raw.get("sourceId") or "").strip()
    if raw_id.startswith("online:"):
        sid = raw_id
        parts = raw_id.split(":", 2)
        if not src and len(parts) >= 2:
            src = parts[1]
        if not src_id and len(parts) == 3:
            src_id = parts[2]
    elif src and src_id:
        sid = f"online:{src}:{src_id}"
    else:
        return None
    if not music.is_online_id(sid):
        return None
    dur_ms = raw.get("durationMs")
    try:
        dur = round(float(dur_ms) / 1000.0, 1) if dur_ms not in (None, "", 0) else round(float(raw.get("duration") or 0), 1)
    except (TypeError, ValueError):
        dur = 0.0
    cover = str(raw.get("imageId") or "").strip()
    if not cover and raw.get("cover"):
        cover = register_cover_url(str(raw["cover"]))
    label = str(raw.get("sourceLabel") or PROVIDER_LABELS.get(src, src))
    title = str(raw.get("title") or raw.get("name") or "").strip()
    artist = str(raw.get("artist") or "").strip()
    album = str(raw.get("album") or "").strip()
    form = music_title_clean.work_form(title, _video_type(raw))
    if src == "youtube":
        artist = "、".join(dict.fromkeys(music_title_clean.clean_artist(a) for a in artist.split("、") if a.strip())) or artist
        # 视频标题（「【歌ってみた】歌名 / covered by 谁」）显示成干净的歌名；翻唱的留一个 (Cover)。找歌词时另按原始标题再洗一遍（带原唱）
        cleaned = music_title_clean.rule_clean(title, artist)
        if cleaned:
            shown = cleaned["title"] + (" (Cover)" if cleaned.get("cover") else "")
            if album == title:
                album = shown          # 专辑和视频同名（单曲）：跟着换成干净的。没进专辑的视频网关给空，就留空，不拿歌名冒充专辑
            if not artist or artist == "YouTube Music":
                artist = cleaned.get("performer") or artist
            title = shown
    out: dict[str, Any] = {
        "id": sid,
        "title": title or "未知曲目",
        "artist": artist,
        "artistId": None,
        "album": album,
        "albumId": None,
        "duration": max(0.0, dur),
        "coverArt": cover or sid,
        "provider": src,
        "sourceLabel": label,
        "availability": str(raw.get("availability") or "unknown"),
        "releaseDate": str(raw.get("releaseDate") or ""),
        "form": form,
        "online": True,
    }
    raw_aid = raw.get("sourceAlbumId") or raw.get("album-id") or raw.get("albumId")
    if raw_aid is not None and str(raw_aid).strip() not in ("", "0"):
        out["onlineAlbumId"] = str(raw_aid).strip()
    if raw.get("liked") is True or raw.get("starred") is True:
        out["starred"] = True      # 网关说账号里点过赞（YouTube Music）：红心要亮着，刷新后也一样
    return out


def normalize_card(raw: dict[str, Any], default_provider: str = "netease") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    ident = str(raw.get("id") or "").strip()
    if not ident:
        return None
    kind = str(raw.get("type") or "album").strip()
    prov = str(raw.get("provider") or default_provider).strip()
    if ident.startswith("qq:"):
        prov = "qq"
    img = str(raw.get("imageId") or "").strip()
    if not img and raw.get("cover"):
        img = register_cover_url(str(raw["cover"]))
    if not img and kind in ("album", "playlist", "artist") and prov == "netease" and ident.isdigit():
        img = f"online:netease-{kind}:{ident}"
    title = str(raw.get("title") or raw.get("name") or "").strip()
    sub = str(raw.get("subtitle") or raw.get("artist") or "").strip()
    return {
        "id": ident,
        "title": title or "未命名",
        "name": title or "未命名",
        "subtitle": sub,
        "artist": sub,
        "type": kind,
        "provider": prov,
        "sourceLabel": PROVIDER_LABELS.get(prov, prov),
        "imageId": img,
        "coverArt": img,
        "count": raw.get("count", raw.get("songCount", raw.get("albumCount"))),
        "songCount": raw.get("songCount", raw.get("count")),
        "releaseDate": str(raw.get("releaseDate") or ""),
        "kind": str(raw.get("kind") or ""),          # 专辑类型：专辑 / EP / Single（网易云给的原样）
        "online": True,
    }


_SHARED_CLIENTS: OrderedDict[tuple[int, str, str, str, str, bool], httpx.AsyncClient] = OrderedDict()
_SHARED_CLIENTS_CAP = 24
_KEY_FILE_CACHE: dict[str, tuple[int, int, str]] = {}


def _loop_key() -> int:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return 0


def read_key_file(key_path: str) -> str:
    """按 (path, mtime_ns, size) 缓存网关密钥文件，避免每次请求同步读盘。"""
    if not key_path:
        return ""
    try:
        st = os.stat(key_path)
    except OSError:
        _KEY_FILE_CACHE.pop(key_path, None)
        return ""
    if not stat.S_ISREG(st.st_mode):
        return ""
    hit = _KEY_FILE_CACHE.get(key_path)
    if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        key = Path(key_path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    _KEY_FILE_CACHE[key_path] = (st.st_mtime_ns, st.st_size, key)
    return key


def _is_loopback_url(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").strip().lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


_TRANSIENT_ONLINE_ERRORS = (httpx.PoolTimeout, httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError)


def _client_kw(url: str, proxy: str, key: str, user_hash: str, transport: httpx.AsyncBaseTransport | None, *, stream: bool = False) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {key}",
        "X-Yinqi-User": user_hash,
    }
    timeout = httpx.Timeout(None, connect=8.0, read=60.0, write=30.0, pool=15.0) if stream else httpx.Timeout(45.0, connect=8.0)
    kw: dict[str, Any] = {
        "base_url": url.rstrip("/"),
        "headers": headers,
        "timeout": timeout,
        "trust_env": False,
    }
    if transport is not None:
        kw["transport"] = transport
    else:
        kw["limits"] = httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=20.0)
        if proxy and not _is_loopback_url(url):
            kw["proxy"] = proxy
    return kw


def _shared_online_http(url: str, proxy: str, key: str, user_hash: str, *, stream: bool = False, reset: bool = False) -> httpx.AsyncClient:
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    ck = (_loop_key(), url.rstrip("/"), proxy, key_hash, user_hash, stream)
    if reset:
        _SHARED_CLIENTS.pop(ck, None)
    hit = _SHARED_CLIENTS.get(ck)
    if hit is not None and not hit.is_closed:
        music.scrub_http_pool(hit)
        _SHARED_CLIENTS.move_to_end(ck)
        return hit
    client = httpx.AsyncClient(**_client_kw(url, proxy, key, user_hash, None, stream=stream))
    _SHARED_CLIENTS[ck] = client
    while len(_SHARED_CLIENTS) > _SHARED_CLIENTS_CAP:
        _SHARED_CLIENTS.popitem(last=False)
    return client


def local_library_rows(db_path: str) -> list[tuple[str, str, str]]:
    """只读查同机 Navidrome 里每首歌的（编号，歌名，歌手）。读不到返回空。"""
    if not db_path or not Path(db_path).is_file():
        return []
    try:
        with music.open_navidrome_ro(db_path, timeout=2) as db:
            rows = db.execute("SELECT id, title, artist FROM media_file WHERE COALESCE(missing, 0)=0").fetchall()
    except sqlite3.Error:
        return []
    return [(str(sid), str(title or ""), str(artist or "")) for sid, title, artist in rows]


COVER_SLOTS = 12                 # 对齐 Mac mini 网关 COVERS=12 并发
COVER_RETRY = (0.4, 0.9, 1.6)    # 被限流后等多久再试
_COVER_SEMS: dict[int, asyncio.Semaphore] = {}


def _cover_slots() -> asyncio.Semaphore:
    loop = id(asyncio.get_running_loop())          # 每个事件循环一份（测试里会换循环）
    if loop not in _COVER_SEMS:
        _COVER_SEMS[loop] = asyncio.Semaphore(COVER_SLOTS)
    return _COVER_SEMS[loop]


async def library_index(music_ctx: Any) -> music_match.Index | None:
    """同机曲库的索引（music_match）：判网上的歌曲库里有没有。读不到返回 None，调用方照原样走。"""
    st = getattr(music_ctx, "state", http_core.state)
    db_path = getattr(st.settings, "navidrome_db", "") or ""
    if not db_path:
        return None
    user = getattr(st.settings, "navidrome_user", "") or ""
    if not user:
        try:
            user = (await music_ctx._music_conf()).user or ""  # noqa: SLF001
        except Exception:  # noqa: BLE001 拿不到用户名只是少了红心和播放次数，判同曲不受影响
            user = ""
    return await asyncio.to_thread(music_match.load, db_path, user)


class OnlineClient:
    def __init__(self, url: str, proxy: str, key: str, user: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        self.proxy = proxy
        self.key = key
        self.user = str(user or "").strip() or "owner"
        self.user_hash = _owner_hash(self.user)
        self.transport = transport
        self._owns_http = transport is not None
        self.http = (
            httpx.AsyncClient(**_client_kw(self.url, self.proxy, self.key, self.user_hash, self.transport))
            if transport is not None
            else _shared_online_http(self.url, self.proxy, self.key, self.user_hash, stream=False)
        )

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        user: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> "OnlineClient | None":
        url = str(getattr(settings, "music_online_url", "") or "").strip()
        key_path = str(getattr(settings, "music_online_key_file", "") or "").strip()
        if not url and transport is None:
            return None
        if not url:
            url = "http://127.0.0.1:18383"
        key = read_key_file(key_path)
        if transport is None and not key:
            return None
        eff_user = str(user or getattr(settings, "navidrome_user", "") or "").strip() or "owner"
        proxy = str(getattr(settings, "music_online_proxy", "") or "").strip()
        return cls(url, proxy, key or "test", eff_user, transport=transport)

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()

    async def __aenter__(self) -> "OnlineClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()

    async def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        kw.setdefault("timeout", httpx.Timeout(35.0, connect=8.0))
        can_retry = (not self._owns_http) and (method.upper() == "GET" or path == "/resolve")
        try:
            r = await self.http.request(method, path, **kw)
        except _TRANSIENT_ONLINE_ERRORS as exc:
            if can_retry:
                self.http = _shared_online_http(self.url, self.proxy, self.key, self.user_hash, stream=False, reset=True)
                try:
                    r = await self.http.request(method, path, **kw)
                except httpx.HTTPError as retry_exc:
                    raise OnlineMusicError(f"在线音乐网关连不上：{type(retry_exc).__name__}") from retry_exc
            else:
                raise OnlineMusicError(f"在线音乐网关连不上：{type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise OnlineMusicError(f"在线音乐网关连不上：{type(exc).__name__}") from exc
        finally:
            if not self._owns_http:
                music.scrub_http_pool(self.http)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200:
            msg = str(body.get("error") or body.get("detail") or f"在线音乐网关返回 HTTP {r.status_code}")
            raise OnlineMusicError(msg[:200], status=r.status_code)
        return body

    async def candidate_meta(self, ref: str) -> dict[str, Any]:
        return await self._call("GET", "/candidate-meta", params={"ref": ref})

    async def cover_bytes(self, ref: str, size: int = 300) -> tuple[bytes, str] | None:
        """网关同时只放 4 个封面，多了等 1 秒就回 429（2026-11-18 线上：音乐人页一屏几十张专辑，八成被拒，全成了占位图）。
        这里同时最多发 3 个，被拒就稍等再试。"""
        for wait in (*COVER_RETRY, None):
            async with _cover_slots():
                try:
                    r = await self.http.get("/cover", params={"ref": ref, "size": size}, timeout=15.0)
                except httpx.HTTPError:
                    return None
            if r.status_code == 429 and wait is not None:
                await asyncio.sleep(wait)
                continue
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if r.status_code == 200 and ctype.startswith("image/") and 0 < len(r.content) <= 6 * 1024 * 1024:
                return r.content, ctype
            return None
        return None

    async def resolve_stream(self, ref: str, *, force: bool = False) -> dict[str, Any]:
        cache_key = (self.user_hash, ref)
        now = time.time()
        hit = None if force else _TICKETS.get(cache_key)
        if hit and hit[0] > now + 15.0:
            _TICKETS.pop(cache_key, None)
            _TICKETS[cache_key] = hit
            return hit[1]
        flight_key = (_loop_key(), self.user_hash, ref)
        if not force:
            existing_task = _RESOLVE_FLIGHTS.get(flight_key)
            if existing_task is not None and not existing_task.done():
                return await asyncio.shield(existing_task)

        async def _do_resolve() -> dict[str, Any]:
            data = await self._call("POST", "/resolve", json={"ref": ref, "refresh": bool(force)}, timeout=42.0)
            ticket = str(data.get("ticket") or "")
            if not ticket:
                raise OnlineMusicError("在线音乐网关没有返回播放票据")
            now_done = time.time()
            exp = float(data.get("expires") or (now_done + TICKET_TTL))
            _TICKETS.pop(cache_key, None)
            _TICKETS[cache_key] = (min(exp, now_done + TICKET_TTL), data)
            _FMP4_PATCHES.pop(ticket, None)
            while len(_TICKETS) > _TICKETS_CAP:
                _TICKETS.pop(next(iter(_TICKETS)), None)
            _RESOLVED.pop(cache_key, None)
            _RESOLVED[cache_key] = {
                "id": f"online:{ref}",
                "resolver": data.get("resolver") or "",
                "resolvedSource": data.get("resolvedSource"),
                "attribution": data.get("attribution") or {},
                "codec": data.get("codec") or "",
                "bitrate": data.get("bitrate") or 0,
            }
            while len(_RESOLVED) > _RESOLVED_CAP:
                _RESOLVED.pop(next(iter(_RESOLVED)), None)
            return data

        if force:
            return await _do_resolve()
        def _cleanup_flight(t: asyncio.Task[dict[str, Any]], fk: tuple[int, str, str] = flight_key) -> None:
            if _RESOLVE_FLIGHTS.get(fk) is t:
                _RESOLVE_FLIGHTS.pop(fk, None)
            if not t.cancelled():
                t.exception()

        task = asyncio.create_task(_do_resolve())
        _RESOLVE_FLIGHTS[flight_key] = task
        task.add_done_callback(_cleanup_flight)
        return await asyncio.shield(task)

    def resolved_info(self, song_id: str) -> dict[str, Any] | None:
        if not music.is_online_id(song_id):
            return None
        key = (self.user_hash, music.online_ref(song_id))
        hit = _RESOLVED.get(key)
        if hit is not None:
            _RESOLVED.pop(key, None)
            _RESOLVED[key] = hit
        return hit

    async def stream_response(self, song_id: str, range_header: str | None = None) -> Response:
        ref = music.online_ref(song_id)
        data = await self.resolve_stream(ref, force=False)
        for attempt in range(2):
            ticket = str(data.get("ticket") or "")
            owns_stream = self.transport is not None
            stream_http = (
                httpx.AsyncClient(**_client_kw(self.url, self.proxy, self.key, self.user_hash, self.transport, stream=True))
                if owns_stream
                else _shared_online_http(self.url, self.proxy, self.key, self.user_hash, stream=True)
            )
            hdrs = {"Accept-Encoding": "identity"}
            if range_header:
                hdrs["Range"] = range_header
            try:
                req = stream_http.build_request("GET", "/stream", params={"ticket": ticket}, headers=hdrs)
                r = await stream_http.send(req, stream=True, follow_redirects=False)
            except _TRANSIENT_ONLINE_ERRORS as exc:
                if not owns_stream:
                    stream_http = _shared_online_http(self.url, self.proxy, self.key, self.user_hash, stream=True, reset=True)
                    try:
                        req = stream_http.build_request("GET", "/stream", params={"ticket": ticket}, headers=hdrs)
                        r = await stream_http.send(req, stream=True, follow_redirects=False)
                    except httpx.HTTPError as retry_exc:
                        raise OnlineMusicError(f"在线音频流连接失败：{type(retry_exc).__name__}") from retry_exc
                else:
                    await stream_http.aclose()
                    raise OnlineMusicError(f"在线音频流连接失败：{type(exc).__name__}") from exc
            except httpx.HTTPError as exc:
                if owns_stream:
                    await stream_http.aclose()
                raise OnlineMusicError(f"在线音频流连接失败：{type(exc).__name__}") from exc
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if r.status_code in (200, 206) and (ctype.startswith("audio/") or ctype == "application/octet-stream"):
                enc = (r.headers.get("content-encoding") or "").strip().lower()
                has_encoding = bool(enc and enc != "identity")
                if has_encoding and r.status_code == 206:
                    await r.aclose()
                    try:
                        req_full = stream_http.build_request(
                            "GET", "/stream", params={"ticket": ticket}, headers={"Accept-Encoding": "identity"}
                        )
                        r = await stream_http.send(req_full, stream=True, follow_redirects=False)
                    except httpx.HTTPError as exc:
                        if owns_stream:
                            await stream_http.aclose()
                        raise OnlineMusicError(f"在线音频流连接失败：{type(exc).__name__}") from exc
                    ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                    enc = (r.headers.get("content-encoding") or "").strip().lower()
                    has_encoding = bool(enc and enc != "identity")
                    if not (r.status_code == 200 and (ctype.startswith("audio/") or ctype == "application/octet-stream")):
                        code = r.status_code
                        await r.aclose()
                        if owns_stream:
                            await stream_http.aclose()
                        raise OnlineMusicError(f"在线曲目暂时放不了（HTTP {code}）")
                allowed_hdrs = (
                    ("content-type",)
                    if has_encoding
                    else ("content-type", "content-length", "content-range", "accept-ranges")
                )
                keep = {
                    k: v for k, v in r.headers.items()
                    if k.lower() in allowed_hdrs
                }
                can_inspect_fmp4 = (not has_encoding) and (ctype in ("audio/mp4", "application/octet-stream"))
                parsed_req = _parse_byte_range(range_header) if can_inspect_fmp4 else None
                skip_until = 0
                if (
                    can_inspect_fmp4
                    and ticket not in _FMP4_PATCHES
                    and r.status_code == 206
                    and parsed_req is not None
                    and 0 < parsed_req[0] < music_remux.FMP4_HEADER_MAX_BYTES
                ):
                    req_lo, req_hi = parsed_req
                    await r.aclose()
                    zero_range = f"bytes=0-{req_hi}" if req_hi is not None else "bytes=0-"
                    try:
                        req0 = stream_http.build_request(
                            "GET", "/stream", params={"ticket": ticket},
                            headers={"Accept-Encoding": "identity", "Range": zero_range},
                        )
                        r2 = await stream_http.send(req0, stream=True, follow_redirects=False)
                    except httpx.HTTPError as exc:
                        if owns_stream:
                            await stream_http.aclose()
                        raise OnlineMusicError(f"在线音频流连接失败：{type(exc).__name__}") from exc
                    ctype2 = (r2.headers.get("content-type") or "").split(";")[0].strip().lower()
                    enc2 = (r2.headers.get("content-encoding") or "").strip().lower()
                    has_enc2 = bool(enc2 and enc2 != "identity")
                    cr2 = _parse_content_range(r2.headers.get("content-range")) if r2.status_code == 206 else None
                    if (
                        r2.status_code == 206
                        and not has_enc2
                        and (ctype2.startswith("audio/") or ctype2 == "application/octet-stream")
                        and cr2 is not None
                        and cr2[0] == 0
                        and req_lo <= cr2[1]
                    ):
                        r = r2
                        ctype = ctype2
                        skip_until = req_lo
                        keep = {
                            "content-type": r2.headers.get("content-type", ctype2),
                            "content-range": f"bytes {req_lo}-{cr2[1]}/{cr2[2]}",
                            "content-length": str(cr2[1] - req_lo + 1),
                        }
                        if ar := r2.headers.get("accept-ranges"):
                            keep["accept-ranges"] = ar
                    elif r2.status_code == 200 and (ctype2.startswith("audio/") or ctype2 == "application/octet-stream"):
                        r = r2
                        ctype = ctype2
                        has_encoding = has_enc2
                        can_inspect_fmp4 = (not has_encoding) and (ctype in ("audio/mp4", "application/octet-stream"))
                        keep = {
                            k: v for k, v in r2.headers.items()
                            if k.lower() in (("content-type",) if has_encoding else allowed_hdrs)
                        }
                    else:
                        code = r2.status_code
                        if code == 416 or (cr2 is not None and req_lo > cr2[1]):
                            await r2.aclose()
                            if owns_stream:
                                await stream_http.aclose()
                            hdrs_416 = {"Cache-Control": "no-store"}
                            if cr2 is not None:
                                hdrs_416["Content-Range"] = f"bytes */{cr2[2]}"
                            return Response(status_code=416, headers=hdrs_416)
                        detail = ""
                        async for chunk in r2.aiter_bytes():
                            detail = chunk[:300].decode("utf-8", "replace")
                            break
                        await r2.aclose()
                        if owns_stream:
                            await stream_http.aclose()
                        if attempt == 0 and code in (403, 404, 409, 410):
                            _TICKETS.pop((self.user_hash, ref), None)
                            _FMP4_PATCHES.pop(ticket, None)
                            data = await self.resolve_stream(ref, force=True)
                            continue
                        raise OnlineMusicError(f"在线曲目暂时放不了（HTTP {code}）：{detail[:120]}")

                async def _cleanup_online_stream(resp: httpx.Response = r, client: httpx.AsyncClient = stream_http, close_client: bool = owns_stream) -> None:
                    await resp.aclose()
                    if close_client:
                        await client.aclose()
                    else:
                        music.scrub_http_pool(client)

                single_or_full = (range_header is None) or (parsed_req is not None)
                resp_start: int | None = None
                if can_inspect_fmp4 and single_or_full:
                    if r.status_code == 200:
                        resp_start = 0
                    elif r.status_code == 206:
                        cr_now = _parse_content_range(r.headers.get("content-range"))
                        resp_start = cr_now[0] if cr_now is not None else None

                if resp_start is not None:
                    stream_gen = _fmp4_stream_body(r, ticket, resp_start, skip_until, _cleanup_online_stream)
                else:
                    async def body():
                        try:
                            async for chunk in r.aiter_bytes():
                                yield chunk
                        finally:
                            await _cleanup_online_stream()
                    stream_gen = body()

                return StreamingResponse(
                    stream_gen,
                    status_code=r.status_code,
                    headers=keep | {"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
                    background=BackgroundTask(_cleanup_online_stream),
                )
            detail = (await r.aread())[:300].decode("utf-8", "replace")
            code = r.status_code
            await r.aclose()
            if owns_stream:
                await stream_http.aclose()
            if attempt == 0 and code in (403, 404, 409, 410):
                _TICKETS.pop((self.user_hash, ref), None)
                _FMP4_PATCHES.pop(ticket, None)
                data = await self.resolve_stream(ref, force=True)
                continue
            raise OnlineMusicError(f"在线曲目暂时放不了（HTTP {code}）：{detail[:120]}")
        raise OnlineMusicError("在线曲目暂时放不了")

    async def providers(self) -> list[dict[str, str]]:
        try:
            res = await self._call("GET", "/providers", timeout=8.0)
            rows = {str(r["id"]): str(r.get("label") or r["id"]) for r in (res.get("providers") or []) if r.get("id") in PROVIDER_LABELS}
            if rows:
                return [{"id": k, "label": rows.get(k, v)} for k, v in PROVIDERS if k in rows]
        except OnlineMusicError:
            pass
        return [{"id": k, "label": v} for k, v in PROVIDERS]

    async def status(self) -> dict[str, Any]:
        async def safe(path: str) -> dict[str, Any]:
            try:
                return await self._call("GET", path, timeout=12.0)
            except OnlineMusicError as exc:
                return {"loggedIn": False, "error": str(exc)}

        provs, ne, qq, ytm = await asyncio.gather(
            self.providers(),
            safe("/cloud-account"),
            safe("/qq-account"),
            safe("/ytm-account"),
        )
        return {
            "available": True,
            "providers": provs,
            "accounts": {"netease": ne, "qq": qq, "ytmusic": ytm},
        }

    async def login_op(self, provider: str, action: str, challenge: str = "") -> dict[str, Any]:
        if provider not in LOGIN_PROVIDERS:
            raise ValueError("不支持的登录平台")
        if provider == "ytmusic":
            # YouTube Music 没有扫码：用户在网关那台机器的专用登录浏览器里自己登录，这里只做「同步登录信息」和「断开」
            if action not in ("sync", "logout"):
                raise ValueError("不支持的登录操作")
            return await self._call("POST", "/ytm-login", json={"action": action}, timeout=22.0)
        if action not in ("create", "check", "logout", "cancel"):
            raise ValueError("不支持的登录操作")
        path = "/cloud-login" if provider == "netease" else "/qq-login"
        body: dict[str, Any] = {"action": action}
        if challenge:
            body["challenge"] = challenge
        return await self._call("POST", path, json=body, timeout=22.0)

    def _norm_cloud_page(self, raw: dict[str, Any], default_provider: str = "netease") -> dict[str, Any]:
        tracks = [x for t in (raw.get("tracks") or []) if (x := normalize_track(t))]
        items = [x for it in (raw.get("items") or []) if (x := normalize_card(it, default_provider))]
        out = {
            "tracks": tracks,
            "items": items,
            "albums": [x for it in (raw.get("albums") or []) if (x := normalize_card({**it, "type": "album"}, default_provider))],
            "artists": [x for it in (raw.get("artists") or []) if (x := normalize_card({**it, "type": "artist"}, default_provider))],
            "nextOffset": raw.get("nextOffset"),
            "total": raw.get("total", -1),
        }
        for k in ("title", "description", "artist", "album", "requiresLogin"):
            if raw.get(k) not in (None, ""):
                out[k] = raw[k]
        return out

    async def home(self, *, refresh: bool = False) -> dict[str, Any]:
        async def soft(path: str, params: dict[str, Any]) -> dict[str, Any]:
            try:
                req_params = {**params, "refresh": "1"} if refresh and params.get("kind") != "fm" else params
                return self._norm_cloud_page(await self._call("GET", path, params=req_params, timeout=22.0))
            except OnlineMusicError as exc:
                return {"tracks": [], "items": [], "requiresLogin": "netease" if exc.status == 401 else None, "error": str(exc)}

        st, pl, alb, sng, daily, mine, fm = await asyncio.gather(
            self.status(),
            soft("/cloud", {"kind": "playlists", "category": "推荐"}),
            soft("/cloud", {"kind": "new-albums", "area": "JP"}),
            soft("/cloud", {"kind": "new-songs", "area": "JP"}),
            soft("/cloud", {"kind": "daily"}),
            soft("/cloud", {"kind": "my-playlists"}),
            soft("/cloud", {"kind": "fm", "batches": "2"}),
        )
        ne_on = bool(st["accounts"].get("netease", {}).get("loggedIn"))
        if not ne_on:
            if not daily.get("tracks") and not daily.get("items"):
                daily = {"tracks": [], "items": [], "requiresLogin": "netease"}
            if not mine.get("tracks") and not mine.get("items"):
                mine = {"tracks": [], "items": [], "requiresLogin": "netease"}
            if not fm.get("tracks") and not fm.get("items"):
                fm = {"tracks": [], "items": [], "requiresLogin": "netease"}
        return {
            "available": True,
            "accounts": st["accounts"],
            "providers": st["providers"],
            "daily": daily,
            "fm": fm,
            "myPlaylists": mine,
            "playlists": pl,
            "newAlbums": alb,
            "newSongs": sng,
        }

    async def browse(self, kind: str, params: dict[str, str]) -> dict[str, Any]:
        k = (kind or "playlists").strip().lower()
        offset = max(0, min(9990, int(params.get("offset") or 0)))
        prov = str(params.get("provider") or "netease").strip().lower()
        ident = str(params.get("id") or "").strip()
        if ident.startswith("ytm:") and k in ("playlist", "album"):
            k = "ytm-" + k          # 首页推荐栏里的歌单、专辑卡片点进来
        if k.startswith("ytm-"):
            # YouTube Music 登录后的内容：首页推荐栏、为你混合、按歌起电台、点赞的歌、歌单、专辑
            gw_params = {"kind": k[4:], "id": ident}
            if params.get("q"):
                gw_params["q"] = " ".join(str(params["q"]).split())[:150]   # 不是 YouTube 来源的歌起电台：按「歌名 歌手」找
            if params.get("mix"):
                gw_params["mix"] = "1"          # 私人电台往下接：在账号的「マイ ミックス 1」里接着放
            if params.get("after"):
                gw_params["after"] = str(params["after"])[:20]   # 今日精选 / 新发现「换一批」：在那张 mix 里从这首往下接
            if str(params.get("refresh") or "").strip().lower() in ("1", "true", "yes"):
                gw_params["refresh"] = "1"
            try:
                raw = await self._call("GET", "/ytm", params=gw_params)
            except OnlineMusicError as exc:
                if exc.status == 401:
                    return {"tracks": [], "items": [], "requiresLogin": "ytmusic", "error": str(exc)}
                if exc.status == 409:
                    return {"tracks": [], "items": [], "error": str(exc)}
                raise
            page = self._norm_cloud_page(raw, "youtube")
            if isinstance(raw.get("sections"), list):
                page["sections"] = []
                for sec in raw["sections"]:
                    if not isinstance(sec, dict):
                        continue
                    part = self._norm_cloud_page(sec, "youtube")
                    if part["tracks"] or part["items"]:
                        page["sections"].append({"title": str(sec.get("title") or ""), "tracks": part["tracks"], "items": part["items"]})
            return page
        try:
            if k == "album" and prov == "qq":
                raw = await self._call("GET", "/album-tracks", params={"id": ident.removeprefix("qq:"), "offset": offset, "source": "qq"})
                return self._norm_cloud_page(raw, "qq")
            if k in ("artists", "artist-songs", "artist-albums"):
                q_params: dict[str, Any] = {"offset": offset, "source": "qq" if (prov == "qq" or ident.startswith("qq:")) else "netease"}
                if params.get("q"):
                    q_params["q"] = params["q"][:150]
                if ident:
                    q_params["id"] = ident.removeprefix("qq:") if q_params["source"] == "qq" else ident
                if params.get("order") in ("time", "hot"):
                    q_params["order"] = params["order"]
                raw = await self._call("GET", f"/{k}", params=q_params)
                return self._norm_cloud_page(raw, q_params["source"])
            if k == "song":
                raw = await self._call("GET", "/cloud-song", params={"id": ident})
                return self._norm_cloud_page(raw, "netease")
            if k == "wiki":
                return await self._call("GET", "/cloud-wiki", params={"id": ident})
            cloud_params: dict[str, Any] = {"kind": k, "offset": offset}
            for opt in ("area", "category", "mode", "submode", "id", "batches", "refresh"):
                if params.get(opt):
                    cloud_params[opt] = params[opt]
            raw = await self._call("GET", "/cloud", params=cloud_params)
            return self._norm_cloud_page(raw, "netease")
        except OnlineMusicError as exc:
            if exc.status == 401:
                return {"tracks": [], "items": [], "requiresLogin": "netease", "error": str(exc)}
            raise

    async def search(self, q: str, *, kind: str = "all", sources: str = "all", offset: int = 0) -> dict[str, Any]:
        query = " ".join(str(q or "").split())[:150]
        if not query:
            return {"tracks": [], "albums": [], "artists": [], "playlists": [], "hasMore": False, "warnings": []}

        async def soft(fn: Any) -> dict[str, Any]:
            try:
                return await fn
            except OnlineMusicError as exc:
                return {"_err": str(exc)}

        if kind in ("album", "playlist"):
            raw = await self._call("GET", "/cloud", params={"kind": "search", "type": kind, "q": query, "offset": offset})
            pg = self._norm_cloud_page(raw)
            key = "albums" if kind == "album" else "playlists"
            return {key: pg["items"], "nextOffset": pg["nextOffset"], "total": pg["total"]}
        if kind == "artist":
            ne_r, qq_r = await asyncio.gather(
                soft(self._call("GET", "/artists", params={"q": query, "offset": offset, "source": "netease"})),
                soft(self._call("GET", "/artists", params={"q": query, "offset": offset, "source": "qq"})),
            )
            ne_cards = [c for a in (ne_r.get("artists") or []) if (c := normalize_card({**a, "type": "artist"}, "netease"))]
            qq_cards = [c for a in (qq_r.get("artists") or []) if (c := normalize_card({**a, "type": "artist"}, "qq"))]
            return {"artists": ne_cards + qq_cards}
        if kind == "song":
            raw = await self._call("GET", "/search", params={"q": query, "offset": offset, "sources": search_sources(sources)}, timeout=35.0)
            tracks = [x for t in (raw.get("tracks") or []) if (x := normalize_track(t))]
            return {"tracks": tracks, "nextOffset": raw.get("nextOffset"), "total": raw.get("total", len(tracks)), "warnings": raw.get("warnings") or [], "providers": raw.get("providers") or [], "pending": _pending(raw)}

        # kind == "all"：多源歌曲 + 网易云专辑/歌单 + 网易/QQ 歌手并发拉取
        songs_r, alb_r, pl_r, ne_ar, qq_ar = await asyncio.gather(
            soft(self._call("GET", "/search", params={"q": query, "offset": offset, "sources": search_sources(sources)}, timeout=35.0)),
            soft(self._call("GET", "/cloud", params={"kind": "search", "type": "album", "q": query, "offset": 0})),
            soft(self._call("GET", "/cloud", params={"kind": "search", "type": "playlist", "q": query, "offset": 0})),
            soft(self._call("GET", "/artists", params={"q": query, "offset": 0, "source": "netease"})),
            soft(self._call("GET", "/artists", params={"q": query, "offset": 0, "source": "qq"})),
        )
        songs = [x for t in (songs_r.get("tracks") or []) if (x := normalize_track(t))]
        albums = [x for a in (alb_r.get("items") or []) if (x := normalize_card(a, "netease"))]
        playlists = [x for p in (pl_r.get("items") or []) if (x := normalize_card(p, "netease"))]
        artists = [
            x for a, p in [*((x, "netease") for x in (ne_ar.get("artists") or [])), *((x, "qq") for x in (qq_ar.get("artists") or []))]
            if (x := normalize_card({**a, "type": "artist"}, p))
        ]
        warnings = list(songs_r.get("warnings") or [])
        if songs_r.get("_err"):
            warnings.append(str(songs_r["_err"]))
        return {
            "tracks": songs,
            "albums": albums[:60],
            "playlists": playlists[:60],
            "artists": artists[:60],
            "nextOffset": songs_r.get("nextOffset"),
            "total": songs_r.get("total", len(songs)),
            "warnings": warnings,
            "providers": songs_r.get("providers") or [],
            "pending": _pending(songs_r),
        }

    async def youtube_plan(self, url: str) -> dict[str, Any]:
        return await self._call("GET", "/youtube-plan", params={"url": url.strip()}, timeout=40.0)

    async def workflow_jobs(self, limit: int = 120, timeout: float = 20.0) -> dict[str, Any]:
        return await self._call("GET", "/workflow-jobs", params={"limit": limit}, timeout=timeout)

    async def workflow_submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", "/workflow-submit", json=payload, timeout=45.0)

    async def workflow_control(self, batch: str, key: str, action: str, reason: str = "") -> dict[str, Any]:
        return await self._call("POST", "/workflow-control", json={"batch": batch, "key": key, "action": action, "reason": reason}, timeout=20.0)

    async def workflow_retry(self, batch: str, key: str, metadata: dict[str, Any] | None = None, reset_source: bool = True) -> dict[str, Any]:
        body: dict[str, Any] = {"batch": batch, "key": key, "reset_source": bool(reset_source)}
        if metadata:
            body["metadata"] = metadata
        return await self._call("POST", "/workflow-retry", json=body, timeout=25.0)


def _parse_job_target(b: dict[str, Any]) -> tuple[str, str]:
    job_id = str(b.get("job_id") or "").strip()
    batch = str(b.get("batch") or "").strip()
    key = str(b.get("key") or "").strip()
    if job_id and ":" in job_id and not (batch and key):
        batch, key = job_id.split(":", 1)
    if not batch or not key:
        raise ValueError("缺少任务编号")
    return batch, key


# ---- 网上搜到的歌直接加进歌单：曲库里还没有的先入库，入完再加（迁移 120） ----
# 和「虹夏带来的」（music_bring.sync）同一种做法：打开歌单、听歌页时顺手对一遍入库任务，不另起定时任务。
STAR_WAIT = "@starred"      # 去处不是歌单：点了红心的在线歌，入完库给曲库那首点红心（music_feedback.like_ingest 记的）
WAIT_GIVE_UP_DAYS = 7
WAIT_STUCK = {"needs_metadata": "要先在「入库任务」里核对标签", "paused": "入库暂停了，在「入库任务」里继续"}


async def wait_for_playlist(conn: Any, owner: str, playlist_id: str, ref: str, title: str, artist: str) -> int:
    """记下「这首入完要进这张歌单」。同一首对同一张歌单再点一次，重新等（之前没成、点过不加了的也一样）。"""
    return await conn.fetchval(
        """INSERT INTO music_playlist_waits (owner, playlist_id, ref, title, artist) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (owner, playlist_id, ref) DO UPDATE
             SET status='waiting', message='', title=EXCLUDED.title, artist=EXCLUDED.artist, updated_at=now()
           RETURNING id""",
        owner, playlist_id, ref, str(title or "")[:200], str(artist or "")[:200])


async def playlist_waits(conn: Any, owner: str, playlist_id: str) -> list[dict[str, Any]]:
    """这张歌单还在等入库的、和没入成的（他点「不加了」之前一直列着）。"""
    rows = await conn.fetch(
        """SELECT id, title, artist, status, message, created_at FROM music_playlist_waits
           WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%'))
             AND playlist_id=$2 AND status IN ('waiting','failed') ORDER BY id""", owner, playlist_id)
    return [{"id": r["id"], "title": r["title"], "artist": r["artist"], "status": r["status"], "message": r["message"],
             "since": r["created_at"].isoformat()} for r in rows]


async def cancel_playlist_wait(conn: Any, owner: str, playlist_id: str, wait_id: int) -> bool:
    """不加进这张歌单了（歌照样入库）。"""
    done = await conn.fetchval(
        """UPDATE music_playlist_waits SET status='cancelled', updated_at=now()
           WHERE id=$1 AND (owner=$2 OR ($2='owner' AND owner LIKE 'owner:%'))
             AND playlist_id=$3 AND status IN ('waiting','failed') RETURNING id""", wait_id, owner, playlist_id)
    return done is not None


_SETTLING_WAIT_IDS: set[int] = set()


async def settle_playlist_waits(conn: Any, oc: OnlineClient, client: Any, db_path: str, owner: str, *, jobs_timeout: float = 8.0) -> int:
    """对一遍入库任务：进了曲库的加进它要去的歌单，失败、撤回的记下原因，卡住的写清卡在哪。返回这次加进去的首数。
    oc 用完就关。曲库还没索引好、歌单这会儿加不进去的，留着下次再对。"""
    rows = await conn.fetch(
        """SELECT id, playlist_id, ref, title, artist, created_at, message FROM music_playlist_waits
           WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%')) AND status='waiting' ORDER BY id""", owner)
    if not rows:
        await oc.aclose()
        return 0
    async with oc:
        data = await oc.workflow_jobs(300, timeout=jobs_timeout)
    jobs: dict[str, dict[str, Any]] = {}
    for j in data.get("jobs") or []:
        jobs.setdefault(str(j.get("ref") or ""), j)          # 同一首入过几次：列表里先出现的是最新的那次
    lib = await asyncio.to_thread(music_match.load, db_path) if db_path else None

    def in_library(title: Any, artist: Any) -> str:
        row = lib.find(title, artist) if lib else None
        return str(row["id"]) if row else ""

    async def note(row_id: int, status: str, message: str, library_id: str = "") -> bool:
        updated = await conn.fetchval(
            """UPDATE music_playlist_waits
                  SET status=$2, message=$3, library_id=$4, updated_at=now()
                WHERE id=$1 AND status='waiting'
            RETURNING id""",
            row_id, status, message[:200], library_id)
        return updated is not None

    added = 0
    settled_events: list[dict[str, Any]] = []
    for r in rows:
        rid = int(r["id"])
        if rid in _SETTLING_WAIT_IDS:
            continue
        _SETTLING_WAIT_IDS.add(rid)
        try:
            j = jobs.get(r["ref"])
            status = str((j or {}).get("status") or "")
            sid = ""
            if status == "complete" or j is None:
                # 入完了；或者任务早就不在最近的列表里（入过很久了、别处入的）：按歌名和歌手在曲库里找
                sid = str((j or {}).get("libraryId") or "") \
                    or (in_library(j.get("title"), j.get("artist")) if j else "") \
                    or in_library(r["title"], r["artist"])
            if sid:
                try:
                    await client.song(sid)                          # 曲库真的认得这首了才算
                except music.MusicError:
                    continue
                # 远端写入前先核对用户是否刚取消，避免已取消项复活并重复写入歌单
                still_waiting = await conn.fetchval(
                    "SELECT 1 FROM music_playlist_waits WHERE id=$1 AND status='waiting'", rid)
                if not still_waiting:
                    continue
                try:
                    if r["playlist_id"] == STAR_WAIT:
                        await client.star(sid, True, "id")
                    else:
                        await client.playlist_add(r["playlist_id"], [sid])
                except music.MusicError as exc:
                    await note(rid, "waiting", f"入好了，但这会儿没加进歌单：{exc}")
                    continue
                if not await note(rid, "added", "", sid):
                    continue
                added += 1
                settled_events.append({
                    "collection": "music_star" if r["playlist_id"] == STAR_WAIT else "music_playlist",
                    "song_id": sid,
                    "online_id": f"online:{r['ref']}",
                    "playlist_id": r["playlist_id"],
                    "starred": r["playlist_id"] == STAR_WAIT,
                })
            elif status in ("failed", "excluded"):
                why = str((j or {}).get("error") or (j or {}).get("controlReason") or "").strip()
                await note(rid, "failed", why or ("入库撤回了" if status == "excluded" else "入库没成"))
            elif status in WAIT_STUCK:
                if r["message"] != WAIT_STUCK[status]:
                    await note(rid, "waiting", WAIT_STUCK[status])
            elif j is None and (time.time() - r["created_at"].timestamp()) > WAIT_GIVE_UP_DAYS * 86400:
                await note(rid, "failed", f"等了 {WAIT_GIVE_UP_DAYS} 天，入库任务里找不到这首了")
            elif r["message"]:
                await note(rid, "waiting", "")                 # 之前卡住、现在又走起来了
        finally:
            _SETTLING_WAIT_IDS.discard(rid)
    if added > 0:
        music_match.forget()
        try:
            for ev in settled_events:
                streams.publish_space_event("resource_changed", ev)
        except Exception:
            pass
    return added


# ytm-home 每日轮换与「换一批」会话态：owner -> (day_iso, bump, active_excluded_ids, current_head_ids)
_YTM_HOME_STATE: dict[str, tuple[str, int, set[str], set[str]]] = {}


def _advance_ytm_home_state(
    prev: tuple[str, int, set[str], set[str]] | None,
    *,
    day_key: str,
    is_refresh: bool,
) -> tuple[int, set[str]]:
    """计算本次 ytm-home 轮换使用的 (bump, excluded_head_ids)。
    - 跨天时重置；
    - 非 refresh 读请求保持当前 (bump, excluded_ids) 稳定，不抹掉已换批排除记录；
    - refresh=1 时把上一批展示的头部曲目并入 excluded_ids 并递增 bump。"""
    if not prev or prev[0] != day_key:
        return 0, set()
    _, bump, excluded, current_heads = prev
    if not is_refresh:
        return bump, set(excluded)
    next_excluded = excluded | current_heads
    if len(next_excluded) > 80:
        next_excluded = set(current_heads)
    return bump + 1, next_excluded


def _rotate_ytm_home_sections(
    page: dict[str, Any],
    *,
    day_key: str,
    bump: int = 0,
    recent_ids: set[str] | None = None,
    avoided_ids: set[str] | None = None,
    seen_head_ids: set[str] | None = None,
) -> set[str]:
    """让 YouTube Music 首页推荐栏每天自然轮换、点「换一批」立竿见影换新：
    - 剔除用户标记不喜欢的歌（仅当剔除后仍有曲目时）；
    - 优先把未在近期听过、未在上一批头部露面的歌排在前面，按 (day_key, section, bump) 稳定打散；
    - 同一天未点刷新时顺序稳定，跨天自动换一批，点 refresh=1 时 bump 递增并跳过刚展示过的头部曲目。"""
    sections = page.get("sections")
    if not isinstance(sections, list):
        return set()
    recent = recent_ids or set()
    avoided = avoided_ids or set()
    seen = seen_head_ids or set()
    new_heads: set[str] = set()
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        tracks = sec.get("tracks")
        if not isinstance(tracks, list) or len(tracks) <= 1:
            continue
        kept = [t for t in tracks if isinstance(t, dict) and str(t.get("id") or "") not in avoided]
        if not kept:
            kept = [t for t in tracks if isinstance(t, dict)]
        fresh_unseen: list[dict[str, Any]] = []
        fresh_seen: list[dict[str, Any]] = []
        recently_played: list[dict[str, Any]] = []
        for t in kept:
            sid = str(t.get("id") or "")
            if sid in recent:
                recently_played.append(t)
            elif sid in seen:
                fresh_seen.append(t)
            else:
                fresh_unseen.append(t)
        sec_title = str(sec.get("title") or "")
        for idx, bucket in enumerate((fresh_unseen, fresh_seen, recently_played)):
            if len(bucket) > 1:
                seed_src = f"{day_key}|{sec_title}|{bump}|{idx}".encode("utf-8")
                rng = random.Random(int(hashlib.sha256(seed_src).hexdigest()[:16], 16))
                rng.shuffle(bucket)
        reordered = fresh_unseen + fresh_seen + recently_played
        sec["tracks"] = reordered
        for t in reordered[:6]:
            sid = str(t.get("id") or "")
            if sid:
                new_heads.add(sid)
    return new_heads


async def _online_for_server(music_ctx: Any) -> OnlineClient | None:
    st = getattr(music_ctx, "state", http_core.state)
    user = ""
    try:
        conf = await music_ctx._music_conf()
        user = conf.user
    except Exception:
        user = ""
    return OnlineClient.from_settings(st.settings, user, getattr(st, "online_transport", None))


def routes(music_ctx: Any) -> list[Route]:
    http_core.register_error(OnlineMusicError, 502, "music_online")
    api = http_core.api

    async def online_status(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(200, {"available": False, "providers": [], "accounts": {}})
        async with oc:
            return http_core._json(200, await oc.status())

    async def online_login(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(409, {"error": "online_off", "detail": "在线音乐服务未配置"})
        b = await http_core._body(request)
        provider = str(b.get("provider") or "netease").strip().lower()
        op = str(b.get("op") or b.get("action") or "").strip().lower()
        action = {"start": "create"}.get(op, op)
        challenge = str(b.get("challenge") or "").strip()
        async with oc:
            res = await oc.login_op(provider, action, challenge)
        if action in ("logout", "sync") or (action == "check" and res.get("status") == "connected"):
            await http_core.audit(who, "music_online_login", {"provider": provider, "action": action}, {"status": res.get("status") or "logged_out"})
        return http_core._json(200, res)

    async def online_home(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(200, {"available": False, "providers": [], "accounts": {}, "playlists": {"items": []}, "newAlbums": {"items": []}, "newSongs": {"tracks": []}, "fm": {"tracks": []}})
        refresh = str(request.query_params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
        async with oc:
            home = await oc.home(refresh=refresh)
        if hasattr(music_ctx, "settle_playlist_waits_soon"):
            owner = music_ctx.music_owner(who) if hasattr(music_ctx, "music_owner") else who.actor
            music_ctx.settle_playlist_waits_soon(owner)
        lib = await library_index(music_ctx)
        for part in ("newSongs", "daily", "fm"):
            if lib and isinstance(home.get(part), dict) and home[part].get("tracks"):
                home[part]["tracks"] = music_match.prefer_library(home[part]["tracks"], lib)
        return http_core._json(200, home)

    async def online_browse(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(409, {"error": "online_off", "detail": "在线音乐服务未配置"})
        kind = str(request.query_params.get("kind") or "playlists")
        params = {k: v for k, v in request.query_params.items() if k != "kind"}
        async with oc:
            page = await oc.browse(kind, params)
        # 歌单、日推、专辑、歌手热门里曲库已经有的歌换成曲库那一首：放曲库那份，红心点在曲库那首上，不再入库一份重复的
        lib = await library_index(music_ctx)
        if lib and isinstance(page, dict):
            for holder in [page, *(page.get("sections") or [])]:
                if isinstance(holder, dict) and holder.get("tracks"):
                    holder["tracks"] = music_match.prefer_library(holder["tracks"], lib)
        if kind.strip().lower() == "ytm-home" and isinstance(page, dict) and page.get("sections"):
            owner = music_ctx.music_owner(who) if hasattr(music_ctx, "music_owner") else who.actor
            day_key = clock.today().isoformat()
            is_refresh = str(params.get("refresh") or "").strip().lower() in ("1", "true", "yes")
            bump, excluded_heads = _advance_ytm_home_state(_YTM_HOME_STATE.get(owner), day_key=day_key, is_refresh=is_refresh)
            recent_ids: set[str] = set()
            avoided_ids: set[str] = set()
            pool = getattr(http_core.state, "pool", None)
            if pool is not None:
                try:
                    since = clock.now() - timedelta(days=3)
                    async with pool.acquire() as conn:
                        recent_rows = await conn.fetch(
                            "SELECT DISTINCT song_id FROM music_plays WHERE owner=$1 AND started_at >= $2",
                            owner, since)
                        avoid_rows = await conn.fetch(
                            "SELECT song_id FROM music_avoid WHERE owner=$1 AND (until_at IS NULL OR until_at > now())",
                            owner)
                    recent_ids = {str(r["song_id"]) for r in recent_rows if r["song_id"]}
                    avoided_ids = {str(r["song_id"]) for r in avoid_rows if r["song_id"]}
                except Exception:  # noqa: BLE001  查不到历史不拦首页返回
                    pass
            shown_now = _rotate_ytm_home_sections(
                page,
                day_key=day_key,
                bump=bump,
                recent_ids=recent_ids,
                avoided_ids=avoided_ids,
                seen_head_ids=excluded_heads,
            )
            _YTM_HOME_STATE[owner] = (day_key, bump, excluded_heads, shown_now)
        return http_core._json(200, page)

    async def online_search(request: Request, who: Any) -> Response:
        q = " ".join(str(request.query_params.get("q") or "").split())[:150]
        kind = str(request.query_params.get("type") or "all").strip().lower()
        sources = str(request.query_params.get("sources") or "all").strip().lower()
        try:
            offset = max(0, min(9990, int(request.query_params.get("offset") or 0)))
        except ValueError:
            offset = 0
        if not q:
            return http_core._json(200, {"q": "", "local": {"songs": [], "albums": [], "artists": []}, "online": {"tracks": [], "albums": [], "artists": [], "playlists": [], "warnings": []}})

        # local=0：页面已经单独取过曲库结果（先画出来），这次只要全网的
        want_local = sources in ("all", "local") and offset == 0 and kind in ("all", "local") and request.query_params.get("local") != "0"
        want_online = sources != "local"
        local_data: dict[str, Any] = {"songs": [], "albums": [], "artists": []}
        online_data: dict[str, Any] = {"tracks": [], "albums": [], "artists": [], "playlists": [], "warnings": []}

        async def fetch_local() -> None:
            try:
                conf = await music_ctx._music_conf()
                if conf.ready:
                    async with music_ctx._music_client(conf) as c:
                        local_data.update(await c.search(q))
            except Exception as exc:  # noqa: BLE001
                local_data["error"] = str(exc)[:200] or type(exc).__name__

        async def fetch_online() -> None:
            oc = await _online_for_server(music_ctx)
            if oc is None:
                online_data["warnings"] = ["在线音乐服务未连接"]
                online_data["available"] = False
                return
            async with oc:
                res = await oc.search(q, kind="song" if kind == "song" else kind, sources=sources, offset=offset)
                online_data.update(res)
                online_data["available"] = True

        tasks = []
        if want_local:
            tasks.append(fetch_local())
        if want_online:
            tasks.append(fetch_online())
        if tasks:
            await asyncio.gather(*tasks)

        # 网上的歌曲库里已经有的标出来（music_match 同一套判法）：页面把它和曲库那首并成一条，红心点在曲库那首上
        if online_data.get("tracks"):
            music_match.mark(online_data["tracks"], await library_index(music_ctx))

        return http_core._json(200, {"q": q, "local": local_data, "online": online_data})

    async def online_resolved(request: Request, who: Any) -> Response:
        sid = music.check_song_id(request.path_params["item_id"])
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(200, {"resolved": None})
        info = oc.resolved_info(sid)
        await oc.aclose()
        return http_core._json(200, {"resolved": info})

    async def online_prewarm(request: Request, who: Any) -> Response:
        """预先取好一首在线歌的播放票据（放进 _TICKETS），之后切到这首时流接口直接用，不用现场等网关解析。"""
        sid = music.check_song_id(request.path_params["item_id"])
        if not music.is_online_id(sid):
            return http_core._json(200, {"ok": False, "reason": "not_online"})
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(200, {"ok": False, "reason": "online_off"})
        async with oc:
            try:
                await oc.resolve_stream(music.online_ref(sid))
            except OnlineMusicError as exc:
                return http_core._json(200, {"ok": False, "reason": "unresolved", "detail": str(exc)[:160]})
        return http_core._json(200, {"ok": True})

    async def ingest_jobs(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(200, {"available": False, "summary": {}, "jobs": []})
        try:
            limit = max(20, min(1000, int(request.query_params.get("limit") or 300)))
        except ValueError:
            limit = 300
        async with oc:
            data = await oc.workflow_jobs(limit)
        owner = music_ctx.music_owner(who) if hasattr(music_ctx, "music_owner") else who.actor
        music_ctx.settle_playlist_waits_soon(owner)            # 看入库进度时顺手把入完的加进歌单
        lib = await library_index(music_ctx)
        for j in data.get("jobs") or []:
            if j.get("status") == "complete" and not j.get("libraryId") and lib:
                hit = lib.find(j.get("title"), j.get("artist"))
                if hit:
                    j["libraryId"] = str(hit["id"])
        return http_core._json(200, {"available": True, "summary": data.get("summary") or {}, "jobs": data.get("jobs") or []})

    async def ingest_youtube_plan(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        url = str(request.query_params.get("url") or "").strip()
        if not url:
            raise ValueError("请粘贴 YouTube 链接")
        async with oc:
            plan = await oc.youtube_plan(url)
        lib = await library_index(music_ctx)
        hit = lib.find(plan.get("name"), plan.get("artist"), plan.get("duration")) if lib else None
        dup = str(hit["id"]) if hit else ""
        return http_core._json(200, {"ok": True, "plan": plan, "alreadyInLibrary": bool(dup), "libraryId": dup or ""})

    async def ingest_submit(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        b = await http_core._body(request)
        kind = str(b.get("kind") or ("album" if b.get("album_id") else "youtube" if (b.get("youtube_url") or b.get("url")) else "track")).strip().lower()
        force = bool(b.get("force", False))
        labels = b.get("labels") if isinstance(b.get("labels"), dict) else {}
        db_path = getattr(http_core.state.settings, "navidrome_db", "") or ""
        if not force and kind in ("track", "youtube"):
            check_title = str(labels.get("name") or labels.get("title") or b.get("title") or "").strip()
            check_artist = str(labels.get("artist") or b.get("artist") or "").strip()
            lib = await library_index(music_ctx) if check_title and check_artist and db_path else None
            hit = lib.find(check_title, check_artist, b.get("duration")) if lib else None
            if hit:
                return http_core._json(200, {"ok": False, "duplicate": True, "libraryId": str(hit["id"]),
                                          "detail": f"曲库里已有《{check_title}》- {check_artist}，确定还要入库可点「仍然入库」"})

        payload: dict[str, Any] = {"force": force}
        if labels:
            clean_labels = {
                ("name" if k == "title" else k): str(v).strip()[:200]
                for k, v in labels.items()
                if k in ("title", "name", "artist", "album", "album_artist", "version") and str(v or "").strip()
            }
            if clean_labels:
                payload["labels"] = clean_labels
        if kind == "album":
            payload["album_id"] = str(b.get("album_id") or "").strip()
            payload["source"] = str(b.get("provider") or b.get("source") or "netease").strip().lower()
        elif kind == "youtube":
            payload["youtube_url"] = str(b.get("youtube_url") or b.get("url") or "").strip()
        else:
            ref = str(b.get("ref") or b.get("id") or "").strip()
            payload["ref"] = music.online_ref(ref) if ref.startswith("online:") else ref

        # 从「加入歌单…」来的：入完要加进这张歌单。只认单曲
        playlist_id = str(b.get("playlist_id") or "").strip() if kind == "track" else ""
        if playlist_id:
            playlist_id = music.check_id(playlist_id)
        try:
            async with oc:
                res = await oc.workflow_submit(payload)
        except OnlineMusicError as exc:
            if exc.status == 409 and "同名同歌手" in str(exc):
                return http_core._json(200, {"ok": False, "duplicate": True, "detail": str(exc)})
            raise
        wait_id = None
        if playlist_id and payload.get("ref"):
            owner = music_ctx.music_owner(who) if hasattr(music_ctx, "music_owner") else who.actor
            async with http_core.state.pool.acquire() as conn:
                wait_id = await wait_for_playlist(conn, owner, playlist_id, payload["ref"],
                                                  str(labels.get("name") or labels.get("title") or b.get("title") or ""),
                                                  str(labels.get("artist") or b.get("artist") or ""))
            if hasattr(music_ctx, "settle_playlist_waits_soon"):
                music_ctx.settle_playlist_waits_soon(owner, follow_up=True)
        await http_core.audit(who, "music_ingest_submit", {"kind": kind, "force": force, "playlist": playlist_id or None},
                           {"queued": res.get("queued"), "batch": res.get("batch"), "wait": wait_id})
        return http_core._json(200, {"ok": True, **res, **({"wait": wait_id} if wait_id else {})})

    async def ingest_control(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        b = await http_core._body(request)
        batch, key = _parse_job_target(b)
        action = str(b.get("action") or "").strip().lower()
        reason = str(b.get("reason") or "").strip()[:120]
        if action not in ("pause", "resume", "exclude"):
            raise ValueError("操作只能是 pause / resume / exclude")
        async with oc:
            res = await oc.workflow_control(batch, key, action, reason)
        await http_core.audit(who, "music_ingest_control", {"batch": batch, "key": key, "action": action}, {"ok": True})
        return http_core._json(200, {"ok": True, **res})

    async def ingest_retry(request: Request, who: Any) -> Response:
        oc = await _online_for_server(music_ctx)
        if oc is None:
            return http_core._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        b = await http_core._body(request)
        batch, key = _parse_job_target(b)
        raw_meta = b.get("metadata") if isinstance(b.get("metadata"), dict) else {}
        clean_meta = {
            ("name" if k == "title" else k): str(v).strip()[:200]
            for k, v in raw_meta.items()
            if k in ("title", "name", "artist", "album", "album_artist", "release_date", "year") and str(v or "").strip()
        }
        reset_source = bool(b.get("reset_source", False))
        async with oc:
            res = await oc.workflow_retry(batch, key, clean_meta or None, reset_source)
        await http_core.audit(who, "music_ingest_retry", {"batch": batch, "key": key, "reset_source": reset_source}, {"ok": True})
        return http_core._json(200, {"ok": True, **res})

    return [
        Route("/api/music/online/status", api("read")(online_status)),
        Route("/api/music/online/login", api("write", owner_only=True, audit_writes=False)(online_login), methods=["POST"]),
        Route("/api/music/online/home", api("read")(online_home)),
        Route("/api/music/online/browse", api("read")(online_browse)),
        Route("/api/music/online/search", api("read")(online_search)),
        Route("/api/music/online/resolved/{item_id}", api("read")(online_resolved)),
        Route("/api/music/online/prewarm/{item_id}", api("read")(online_prewarm)),
        Route("/api/music/ingest/jobs", api("read", owner_only=True)(ingest_jobs)),
        Route("/api/music/ingest/youtube-plan", api("read", owner_only=True)(ingest_youtube_plan)),
        Route("/api/music/ingest/submit", api("write", owner_only=True)(ingest_submit), methods=["POST"]),
        Route("/api/music/ingest/control", api("write", owner_only=True)(ingest_control), methods=["POST"]),
        Route("/api/music/ingest/retry", api("write", owner_only=True)(ingest_retry), methods=["POST"]),
    ]
