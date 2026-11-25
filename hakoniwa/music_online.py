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
import os
import sqlite3
import stat
import time
import unicodedata
import urllib.parse as U
from collections import OrderedDict
from pathlib import Path
from typing import Any

import httpx
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from . import music, music_match, music_title_clean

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
_COVER_URLS: OrderedDict[str, str] = OrderedDict()
_COVER_URL_CAP = 8000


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
    if src == "youtube":
        artist = "、".join(dict.fromkeys(music_title_clean.clean_artist(a) for a in artist.split("、") if a.strip())) or artist
        # 视频标题（「【歌ってみた】歌名 / covered by 谁」）显示成干净的歌名；翻唱的留一个 (Cover)。找歌词时另按原始标题再洗一遍（带原唱）
        cleaned = music_title_clean.rule_clean(title, artist)
        if cleaned:
            shown = cleaned["title"] + (" (Cover)" if cleaned.get("cover") else "")
            if not album or album == title:
                album = shown          # 视频没有专辑，网关拿标题顶的：跟着换成干净的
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
        "online": True,
    }
    if raw.get("sourceAlbumId"):
        out["onlineAlbumId"] = str(raw["sourceAlbumId"])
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
        kw["limits"] = httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0)
        if proxy:
            kw["proxy"] = proxy
    return kw


def _shared_online_http(url: str, proxy: str, key: str, user_hash: str, *, stream: bool = False) -> httpx.AsyncClient:
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    ck = (_loop_key(), url.rstrip("/"), proxy, key_hash, user_hash, stream)
    hit = _SHARED_CLIENTS.get(ck)
    if hit is not None and not hit.is_closed:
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


COVER_SLOTS = 12                 # 对齐 workstation_3 网关 COVERS=12 并发
COVER_RETRY = (0.4, 0.9, 1.6)    # 被限流后等多久再试
_COVER_SEMS: dict[int, asyncio.Semaphore] = {}


def _cover_slots() -> asyncio.Semaphore:
    loop = id(asyncio.get_running_loop())          # 每个事件循环一份（测试里会换循环）
    if loop not in _COVER_SEMS:
        _COVER_SEMS[loop] = asyncio.Semaphore(COVER_SLOTS)
    return _COVER_SEMS[loop]


async def library_index(server: Any) -> music_match.Index | None:
    """同机曲库的索引（music_match）：判网上的歌曲库里有没有。读不到返回 None，调用方照原样走。"""
    db_path = getattr(server.state.settings, "navidrome_db", "") or ""
    if not db_path:
        return None
    user = getattr(server.state.settings, "navidrome_user", "") or ""
    if not user:
        try:
            user = (await server._music_conf()).user or ""  # noqa: SLF001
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
        kw.setdefault("timeout", 35.0)
        try:
            r = await self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise OnlineMusicError(f"在线音乐网关连不上：{type(exc).__name__}") from exc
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
        data = await self._call("POST", "/resolve", json={"ref": ref, "refresh": bool(force)}, timeout=42.0)
        ticket = str(data.get("ticket") or "")
        if not ticket:
            raise OnlineMusicError("在线音乐网关没有返回播放票据")
        exp = float(data.get("expires") or (now + TICKET_TTL))
        _TICKETS.pop(cache_key, None)
        _TICKETS[cache_key] = (min(exp, now + TICKET_TTL), data)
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
            hdrs = {"Range": range_header} if range_header else {}
            try:
                req = stream_http.build_request("GET", "/stream", params={"ticket": ticket}, headers=hdrs)
                r = await stream_http.send(req, stream=True, follow_redirects=False)
            except httpx.HTTPError as exc:
                if owns_stream:
                    await stream_http.aclose()
                raise OnlineMusicError(f"在线音频流连接失败：{type(exc).__name__}") from exc
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if r.status_code in (200, 206) and (ctype.startswith("audio/") or ctype == "application/octet-stream"):
                keep = {
                    k: v for k, v in r.headers.items()
                    if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges")
                }

                async def body(resp: httpx.Response = r, client: httpx.AsyncClient = stream_http, close_client: bool = owns_stream):
                    try:
                        async for chunk in resp.aiter_bytes():
                            yield chunk
                    finally:
                        await resp.aclose()
                        if close_client:
                            await client.aclose()

                return StreamingResponse(body(), status_code=r.status_code, headers=keep | {"Cache-Control": "no-store"})
            detail = (await r.aread())[:300].decode("utf-8", "replace")
            code = r.status_code
            await r.aclose()
            if owns_stream:
                await stream_http.aclose()
            if attempt == 0 and code in (403, 404, 409, 410):
                _TICKETS.pop((self.user_hash, ref), None)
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

    async def home(self) -> dict[str, Any]:
        async def soft(path: str, params: dict[str, Any]) -> dict[str, Any]:
            try:
                return self._norm_cloud_page(await self._call("GET", path, params=params, timeout=22.0))
            except OnlineMusicError as exc:
                return {"tracks": [], "items": [], "requiresLogin": "netease" if exc.status == 401 else None, "error": str(exc)}

        st, pl, alb, sng, daily, mine = await asyncio.gather(
            self.status(),
            soft("/cloud", {"kind": "playlists", "category": "推荐"}),
            soft("/cloud", {"kind": "new-albums", "area": "JP"}),
            soft("/cloud", {"kind": "new-songs", "area": "JP"}),
            soft("/cloud", {"kind": "daily"}),
            soft("/cloud", {"kind": "my-playlists"}),
        )
        ne_on = bool(st["accounts"].get("netease", {}).get("loggedIn"))
        if not ne_on:
            if not daily.get("tracks") and not daily.get("items"):
                daily = {"tracks": [], "items": [], "requiresLogin": "netease"}
            if not mine.get("tracks") and not mine.get("items"):
                mine = {"tracks": [], "items": [], "requiresLogin": "netease"}
        return {
            "available": True,
            "accounts": st["accounts"],
            "providers": st["providers"],
            "daily": daily,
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
            for opt in ("area", "category", "mode", "submode", "id"):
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


async def report_ytm_listen(oc: "OnlineClient | None", song_id: str) -> bool:
    """听过一首 YouTube Music 来源的歌（过半或满四分钟）：记进账号的 YouTube Music 收听记录，
    那边的推荐才会跟着在箱庭里听的歌变（用户 2026-11-17 同意回写）。别的音源和曲库的歌不记；记不成不影响播放。"""
    parts = str(song_id or "").split(":", 2)
    if len(parts) != 3 or parts[:2] != ["online", "youtube"] or not parts[2]:
        if oc is not None:
            await oc.aclose()
        return False
    if oc is None:
        return False
    try:
        async with oc:
            out = await oc._call("POST", "/ytm-history", json={"id": parts[2]}, timeout=12.0)
        return bool(out.get("ok"))
    except Exception:
        return False


# ---- 网上搜到的歌直接加进歌单：曲库里还没有的先入库，入完再加（迁移 120） ----
# 和「助手带来的」（music_bring.sync）同一种做法：打开歌单、听歌页时顺手对一遍入库任务，不另起定时任务。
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
           WHERE owner=$1 AND playlist_id=$2 AND status IN ('waiting','failed') ORDER BY id""", owner, playlist_id)
    return [{"id": r["id"], "title": r["title"], "artist": r["artist"], "status": r["status"], "message": r["message"],
             "since": r["created_at"].isoformat()} for r in rows]


async def cancel_playlist_wait(conn: Any, owner: str, playlist_id: str, wait_id: int) -> bool:
    """不加进这张歌单了（歌照样入库）。"""
    done = await conn.fetchval(
        """UPDATE music_playlist_waits SET status='cancelled', updated_at=now()
           WHERE id=$1 AND owner=$2 AND playlist_id=$3 AND status IN ('waiting','failed') RETURNING id""", wait_id, owner, playlist_id)
    return done is not None


async def settle_playlist_waits(conn: Any, oc: OnlineClient, client: Any, db_path: str, owner: str, *, jobs_timeout: float = 8.0) -> int:
    """对一遍入库任务：进了曲库的加进它要去的歌单，失败、撤回的记下原因，卡住的写清卡在哪。返回这次加进去的首数。
    oc 用完就关。曲库还没索引好、歌单这会儿加不进去的，留着下次再对。"""
    rows = await conn.fetch(
        """SELECT id, playlist_id, ref, title, artist, created_at, message FROM music_playlist_waits
           WHERE owner=$1 AND status='waiting' ORDER BY id""", owner)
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

    async def note(row_id: int, status: str, message: str, library_id: str = "") -> None:
        await conn.execute(
            "UPDATE music_playlist_waits SET status=$2, message=$3, library_id=$4, updated_at=now() WHERE id=$1",
            row_id, status, message[:200], library_id)

    added = 0
    for r in rows:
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
            try:
                if r["playlist_id"] == STAR_WAIT:
                    await client.star(sid, True, "id")
                else:
                    await client.playlist_add(r["playlist_id"], [sid])
            except music.MusicError as exc:
                await note(r["id"], "waiting", f"入好了，但这会儿没加进歌单：{exc}")
                continue
            await note(r["id"], "added", "", sid)
            added += 1
        elif status in ("failed", "excluded"):
            why = str((j or {}).get("error") or (j or {}).get("controlReason") or "").strip()
            await note(r["id"], "failed", why or ("入库撤回了" if status == "excluded" else "入库没成"))
        elif status in WAIT_STUCK:
            if r["message"] != WAIT_STUCK[status]:
                await note(r["id"], "waiting", WAIT_STUCK[status])
        elif j is None and (time.time() - r["created_at"].timestamp()) > WAIT_GIVE_UP_DAYS * 86400:
            await note(r["id"], "failed", f"等了 {WAIT_GIVE_UP_DAYS} 天，入库任务里找不到这首了")
        elif r["message"]:
            await note(r["id"], "waiting", "")                 # 之前卡住、现在又走起来了
    if added > 0:
        music_match.forget()
    return added


async def _online_for_server(server: Any) -> OnlineClient | None:
    user = ""
    try:
        conf = await server._music_conf()
        user = conf.user
    except Exception:
        user = ""
    return OnlineClient.from_settings(server.state.settings, user, getattr(server.state, "online_transport", None))


def routes() -> list[Route]:
    from . import server

    server.register_error(OnlineMusicError, 502, "music_online")
    api = server.api

    async def online_status(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(200, {"available": False, "providers": [], "accounts": {}})
        async with oc:
            return server._json(200, await oc.status())

    async def online_login(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(409, {"error": "online_off", "detail": "在线音乐服务未配置"})
        b = await server._body(request)
        provider = str(b.get("provider") or "netease").strip().lower()
        op = str(b.get("op") or b.get("action") or "").strip().lower()
        action = {"start": "create"}.get(op, op)
        challenge = str(b.get("challenge") or "").strip()
        async with oc:
            res = await oc.login_op(provider, action, challenge)
        if action in ("logout", "sync") or (action == "check" and res.get("status") == "connected"):
            await server.audit(who, "music_online_login", {"provider": provider, "action": action}, {"status": res.get("status") or "logged_out"})
        return server._json(200, res)

    async def online_home(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(200, {"available": False, "providers": [], "accounts": {}, "playlists": {"items": []}, "newAlbums": {"items": []}, "newSongs": {"tracks": []}})
        async with oc:
            home = await oc.home()
        lib = await library_index(server)
        for part in ("newSongs", "daily"):
            if lib and isinstance(home.get(part), dict) and home[part].get("tracks"):
                home[part]["tracks"] = music_match.prefer_library(home[part]["tracks"], lib)
        return server._json(200, home)

    async def online_browse(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(409, {"error": "online_off", "detail": "在线音乐服务未配置"})
        kind = str(request.query_params.get("kind") or "playlists")
        params = {k: v for k, v in request.query_params.items() if k != "kind"}
        async with oc:
            page = await oc.browse(kind, params)
        # 歌单、日推、专辑、歌手热门里曲库已经有的歌换成曲库那一首：放曲库那份，红心点在曲库那首上，不再入库一份重复的
        lib = await library_index(server)
        if lib and isinstance(page, dict):
            for holder in [page, *(page.get("sections") or [])]:
                if isinstance(holder, dict) and holder.get("tracks"):
                    holder["tracks"] = music_match.prefer_library(holder["tracks"], lib)
        return server._json(200, page)

    async def online_search(request: Request, who: Any) -> Response:
        q = " ".join(str(request.query_params.get("q") or "").split())[:150]
        kind = str(request.query_params.get("type") or "all").strip().lower()
        sources = str(request.query_params.get("sources") or "all").strip().lower()
        try:
            offset = max(0, min(9990, int(request.query_params.get("offset") or 0)))
        except ValueError:
            offset = 0
        if not q:
            return server._json(200, {"q": "", "local": {"songs": [], "albums": [], "artists": []}, "online": {"tracks": [], "albums": [], "artists": [], "playlists": [], "warnings": []}})

        # local=0：页面已经单独取过曲库结果（先画出来），这次只要全网的
        want_local = sources in ("all", "local") and offset == 0 and kind in ("all", "local") and request.query_params.get("local") != "0"
        want_online = sources != "local"
        local_data: dict[str, Any] = {"songs": [], "albums": [], "artists": []}
        online_data: dict[str, Any] = {"tracks": [], "albums": [], "artists": [], "playlists": [], "warnings": []}

        async def fetch_local() -> None:
            try:
                conf = await server._music_conf()
                if conf.ready:
                    async with server._music_client(conf) as c:
                        local_data.update(await c.search(q))
            except Exception as exc:  # noqa: BLE001
                local_data["error"] = str(exc)[:200] or type(exc).__name__

        async def fetch_online() -> None:
            oc = await _online_for_server(server)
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
        music_match.mark(online_data.get("tracks") or [], await library_index(server))

        return server._json(200, {"q": q, "local": local_data, "online": online_data})

    async def online_resolved(request: Request, who: Any) -> Response:
        sid = music.check_song_id(request.path_params["item_id"])
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(200, {"resolved": None})
        info = oc.resolved_info(sid)
        await oc.aclose()
        return server._json(200, {"resolved": info})

    async def online_prewarm(request: Request, who: Any) -> Response:
        """预先取好一首在线歌的播放票据（放进 _TICKETS），之后切到这首时流接口直接用，不用现场等网关解析。"""
        sid = music.check_song_id(request.path_params["item_id"])
        if not music.is_online_id(sid):
            return server._json(200, {"ok": False, "reason": "not_online"})
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(200, {"ok": False, "reason": "online_off"})
        async with oc:
            try:
                await oc.resolve_stream(music.online_ref(sid))
            except OnlineMusicError as exc:
                return server._json(200, {"ok": False, "reason": "unresolved", "detail": str(exc)[:160]})
        return server._json(200, {"ok": True})

    async def ingest_jobs(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(200, {"available": False, "summary": {}, "jobs": []})
        try:
            limit = max(20, min(1000, int(request.query_params.get("limit") or 300)))
        except ValueError:
            limit = 300
        async with oc:
            data = await oc.workflow_jobs(limit)
        server.settle_playlist_waits_soon(who.actor)        # 看入库进度时顺手把入完的加进歌单
        lib = await library_index(server)
        for j in data.get("jobs") or []:
            if j.get("status") == "complete" and not j.get("libraryId") and lib:
                hit = lib.find(j.get("title"), j.get("artist"))
                if hit:
                    j["libraryId"] = str(hit["id"])
        return server._json(200, {"available": True, "summary": data.get("summary") or {}, "jobs": data.get("jobs") or []})

    async def ingest_youtube_plan(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        url = str(request.query_params.get("url") or "").strip()
        if not url:
            raise ValueError("请粘贴 YouTube 链接")
        async with oc:
            plan = await oc.youtube_plan(url)
        lib = await library_index(server)
        hit = lib.find(plan.get("name"), plan.get("artist"), plan.get("duration")) if lib else None
        dup = str(hit["id"]) if hit else ""
        return server._json(200, {"ok": True, "plan": plan, "alreadyInLibrary": bool(dup), "libraryId": dup or ""})

    async def ingest_submit(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        b = await server._body(request)
        kind = str(b.get("kind") or ("album" if b.get("album_id") else "youtube" if (b.get("youtube_url") or b.get("url")) else "track")).strip().lower()
        force = bool(b.get("force", False))
        labels = b.get("labels") if isinstance(b.get("labels"), dict) else {}
        db_path = getattr(server.state.settings, "navidrome_db", "") or ""
        if not force and kind in ("track", "youtube"):
            check_title = str(labels.get("name") or labels.get("title") or b.get("title") or "").strip()
            check_artist = str(labels.get("artist") or b.get("artist") or "").strip()
            lib = await library_index(server) if check_title and check_artist and db_path else None
            hit = lib.find(check_title, check_artist, b.get("duration")) if lib else None
            if hit:
                return server._json(200, {"ok": False, "duplicate": True, "libraryId": str(hit["id"]),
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
                return server._json(200, {"ok": False, "duplicate": True, "detail": str(exc)})
            raise
        wait_id = None
        if playlist_id and payload.get("ref"):
            async with server.state.pool.acquire() as conn:
                wait_id = await wait_for_playlist(conn, who.actor, playlist_id, payload["ref"],
                                                  str(labels.get("name") or labels.get("title") or b.get("title") or ""),
                                                  str(labels.get("artist") or b.get("artist") or ""))
        await server.audit(who, "music_ingest_submit", {"kind": kind, "force": force, "playlist": playlist_id or None},
                           {"queued": res.get("queued"), "batch": res.get("batch"), "wait": wait_id})
        return server._json(200, {"ok": True, **res, **({"wait": wait_id} if wait_id else {})})

    async def ingest_control(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        b = await server._body(request)
        batch, key = _parse_job_target(b)
        action = str(b.get("action") or "").strip().lower()
        reason = str(b.get("reason") or "").strip()[:120]
        if action not in ("pause", "resume", "exclude"):
            raise ValueError("操作只能是 pause / resume / exclude")
        async with oc:
            res = await oc.workflow_control(batch, key, action, reason)
        await server.audit(who, "music_ingest_control", {"batch": batch, "key": key, "action": action}, {"ok": True})
        return server._json(200, {"ok": True, **res})

    async def ingest_retry(request: Request, who: Any) -> Response:
        oc = await _online_for_server(server)
        if oc is None:
            return server._json(409, {"error": "online_off", "detail": "入库服务未连接"})
        b = await server._body(request)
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
        await server.audit(who, "music_ingest_retry", {"batch": batch, "key": key, "reset_source": reset_source}, {"ok": True})
        return server._json(200, {"ok": True, **res})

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
