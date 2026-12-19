"""音栖音乐库、MV、库外带歌与顺手提议的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import asyncio
from bisect import bisect_right
import contextlib
import hashlib
import io
import logging
import os
import random
import re
import sys
import time
import uuid
from typing import Any, Awaitable, BinaryIO, Callable
from weakref import WeakValueDictionary

import anyio
import httpx

from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from . import (
    daytalk,
    music,
    music_audio,
    music_bring,
    music_control,
    music_duration,
    music_encoding,
    music_feedback,
    music_foryou,
    music_history,
    music_integrity,
    music_integrity_cache,
    music_lore,
    music_lyrics_check,
    music_lyrics_offset,
    music_match,
    music_media,
    music_moment,
    music_mv,
    music_online,
    music_picks,
    music_radio,
    music_recs,
    music_remux,
    music_revision,
    music_say,
    music_talk,
    offers,
    portrait,
    viewer,
)
from .auth import Principal
from .brain import llm as butler_llm
from .db import heartbeat
from .http_core import _body, _json, api, audit, now, register_error, state, today
from .seal import SealError

register_error(music.MusicError, 502, "music")

log = logging.getLogger("hakoniwa")
OWNER_KEY = "owner"


def music_owner(who: Principal) -> str:
    """单主人系统的个人听歌记录（足迹、少放、入库等待、带歌、MV、歌评）跨设备统一归在 'owner' 名下，不再因换浏览器或手机分裂。"""
    return OWNER_KEY if who.kind == "owner" else who.actor

# ---------- 音乐库「音栖」：Navidrome 经 navidrome-cloud-gateway（2026-11-08） ----------

@api("write", owner_only=True, audit_writes=False)   # 播放器每几秒报一次心跳，不改用户数据；记审计会把审计页刷满（2026-11-15 上线后 3 分钟 50 条）
async def api_music_session(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        commands = await music_control.heartbeat(conn, request.path_params['sid'], who.actor,
                                                 b.get('state') or {}, b.get('enabled') is True)
    return _json(200, {"commands": commands})


@api("write", owner_only=True)
async def api_music_receipt(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        ok = await music_control.acknowledge(conn, request.path_params['sid'], who.actor,
                                           request.path_params['cid'], b)
    return _json(200, {"ok": ok})


@api("read", owner_only=True)
async def api_music_handoff_get(request: Request, who: Principal) -> Response:
    del request, who
    async with state.pool.acquire() as conn:
        handoff = await music_control.get_handoff(conn)
    return _json(200, {"handoff": handoff})


@api("write", owner_only=True, audit_writes=False)   # 跨端播放接力快照：切歌、暂停、收起页面时上报，不改业务档案，不刷审计表
async def api_music_handoff_post(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        handoff = await music_control.save_handoff(
            conn, b, actor=who.actor, tz=state.settings.timezone,
        )
    return _json(200, {"ok": True, "handoff": handoff})


def _music_client(conf: music.Conf) -> music.Client:
    return music.Client(conf, transport=getattr(state, "music_transport", None))


@contextlib.asynccontextmanager
async def _maybe_music_client(conf: music.Conf):
    if conf.ready:
        async with _music_client(conf) as c:
            yield c
    else:
        yield None


_MUSIC_CONF_TTL = 15.0
_MUSIC_CONF_CACHE: dict[str, Any] = {"key": None, "exp": 0.0, "conf": None}


def invalidate_music_conf_cache() -> None:
    _MUSIC_CONF_CACHE.update(key=None, exp=0.0, conf=None)


async def _music_conf() -> music.Conf:
    ck = (id(state.pool), id(state.settings), id(state.sealer))
    now_m = time.monotonic()
    if _MUSIC_CONF_CACHE["key"] == ck and _MUSIC_CONF_CACHE["exp"] > now_m and _MUSIC_CONF_CACHE["conf"] is not None:
        return _MUSIC_CONF_CACHE["conf"]
    async with state.pool.acquire() as conn:
        conf = await music.load(conn, state.sealer, state.settings)
    _MUSIC_CONF_CACHE.update(key=ck, exp=now_m + _MUSIC_CONF_TTL, conf=conf)
    return conf


@api("read")
async def api_music(request: Request, who: Principal) -> Response:
    """音乐库首页：没连上就只说没连上（网页显示连接面板）；连上了给最近、常听、歌单、收藏。"""
    conf = await _music_conf()
    out = music.public(conf)
    if conf.ready:
        async with _music_client(conf) as c:
            view = request.query_params.get("view")
            if view == "liked":
                out["home"] = {"starred_songs": await c.starred_songs()}
            elif view == "library":
                out["home"] = await c.home(library=True)
            else:
                out["home"] = await c.home()
        if viewer.writes_allowed():
            settle_playlist_waits_soon(music_owner(who))    # 网上的歌入完库了就加进歌单（后台对，不让首页等）
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_music_config(request: Request, who: Principal) -> Response:
    """本人在音栖里填地址、用户名和密码：先连一次确认能用再存，密码加密，网页上看不到。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        old = await music.load(conn, state.sealer)
        if b.get("forget"):
            await music.forget(conn)
            invalidate_music_conf_cache()
            fresh = await music.load(conn, state.sealer, state.settings)
            await audit(who, "music_forget", {}, {"ok": True})
            return _json(200, music.public(fresh))
    conf = music.Conf(url=music.check_url(b.get("url") or old.url), user=str(b.get("user") or old.user).strip(),
                      password=str(b.get("password") or "") or old.password)
    if not conf.user or not conf.password:
        raise music.MusicError("要填用户名和密码")
    async with _music_client(conf) as c:
        info = await c.ping()
    async with state.pool.acquire() as conn:
        await music.save(conn, state.sealer, conf, who.actor)
    invalidate_music_conf_cache()
    await audit(who, "music_config", {"url": conf.url, "user": conf.user}, {"ok": True})
    return _json(200, music.public(conf) | {"server": info})


async def _music_call(request: Request, fn: Callable[[music.Client], Awaitable[Any]]) -> Response:
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    async with _music_client(conf) as c:
        return _json(200, await fn(c))


@api("read")
async def api_music_search(request: Request, who: Principal) -> Response:
    q = (request.query_params.get("q") or "").strip()[:150]
    if not q:
        return _json(200, {"artists": [], "albums": [], "songs": []})
    return await _music_call(request, lambda c: c.search(q))


@api("read")
async def api_music_album(request: Request, who: Principal) -> Response:
    return await _music_call(request, lambda c: c.album(request.path_params["item_id"]))


@api("read")
async def api_music_artist(request: Request, who: Principal) -> Response:
    return await _music_call(request, lambda c: c.artist(request.path_params["item_id"]))


@api("read")
async def api_music_playlist(request: Request, who: Principal) -> Response:
    """一张歌单。网上的歌点「加入歌单」后还在入库的，先对一遍入库任务（入完的这就加进来），剩下的放在 waiting 里给页面列出来。"""
    pid = music.check_id(request.path_params["item_id"])
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        has_wait = await conn.fetchval(
            "SELECT 1 FROM music_playlist_waits WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%')) AND playlist_id=$2 AND status='waiting' LIMIT 1",
            owner, pid,
        )
    if has_wait and viewer.writes_allowed():
        await _settle_playlist_waits(owner)
    async with state.pool.acquire() as conn:
        waiting = await music_online.playlist_waits(conn, owner, pid)
    async with _music_client(conf) as c:
        out = await c.playlist(pid)
    pl_name = str((out.get("playlist") or {}).get("name") or "")
    if pl_name.startswith("🟠") and isinstance(out.get("songs"), list):
        out["songs"] = [
            s for s in out["songs"]
            if not music_match.is_non_song(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0)
        ]
    return _json(200, out | {"waiting": waiting})


async def _has_waiting_playlist_rows(owner: str) -> bool:
    if state.pool is None:
        return False
    async with state.pool.acquire() as conn:
        return bool(await conn.fetchval(
            "SELECT 1 FROM music_playlist_waits WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%')) AND status='waiting' LIMIT 1",
            owner,
        ))


async def _settle_playlist_waits(owner: str) -> int:
    """网上的歌入完库了没有：入完的加进它要去的歌单。入库服务、曲库连不上就这次不对，不报错（页面照样列着在等的）。"""
    if not viewer.writes_allowed():
        return 0
    try:
        async with state.pool.acquire() as conn:
            if not await conn.fetchval(
                "SELECT 1 FROM music_playlist_waits WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%')) AND status='waiting' LIMIT 1",
                owner,
            ):
                return 0
            conf = await _music_conf()
            oc = await _online_client(conf) if conf.ready else None
            if oc is None:
                return 0
            async with _music_client(conf) as c:
                return await music_online.settle_playlist_waits(conn, oc, c, getattr(state.settings, "navidrome_db", "") or "", owner)
    except Exception as exc:  # noqa: BLE001  顺手对一遍，没对成下次再对；不能让打开歌单跟着报错
        log.info("playlist waits not settled: %s: %s", type(exc).__name__, exc)
        return 0


async def _follow_up_playlist_waits(owner: str) -> None:
    """刚送去入库的红心或歌单曲目：按退避节奏自动跟进几轮，入完库立刻补红心/进歌单并广播，不等用户手动刷新首页。"""
    for delay in (12.0, 20.0, 35.0, 60.0, 120.0):
        await asyncio.sleep(delay)
        try:
            if not await _has_waiting_playlist_rows(owner):
                return
            await _settle_playlist_waits(owner)
            if not await _has_waiting_playlist_rows(owner):
                return
        except Exception:
            return


def settle_playlist_waits_soon(owner: str, *, follow_up: bool = False) -> None:
    """不让页面等：在后台对一遍（同一时间只跑一个）。follow_up=True 时刚提交了新入库任务，继续退避跟进到落库为止。"""
    if not viewer.writes_allowed():
        return
    running = getattr(state, "playlist_wait_task", None)
    if running is None or running.done():
        state.playlist_wait_task = asyncio.create_task(_settle_playlist_waits(owner))
    if follow_up:
        follow = getattr(state, "playlist_wait_followup", None)
        if follow is None or follow.done():
            state.playlist_wait_followup = asyncio.create_task(_follow_up_playlist_waits(owner))


@api("write", owner_only=True)
async def api_music_playlist_wait_cancel(request: Request, who: Principal) -> Response:
    """歌单里那首还在入库（或没入成）的：不加进来了。歌照样入库，只是不进这张歌单。"""
    pid = music.check_id(request.path_params["item_id"])
    async with state.pool.acquire() as conn:
        done = await music_online.cancel_playlist_wait(conn, music_owner(who), pid, int(request.path_params["wait_id"]))
    return _json(200 if done else 404, {"ok": done} if done else {"error": "not_found", "detail": "这一首已经不在等了"})


def _page(request: Request, top: int, default: int) -> tuple[int, int]:
    def num(key: str, fallback: int, cap: int) -> int:
        try:
            return max(0, min(cap, int(request.query_params.get(key) or fallback)))
        except ValueError:
            return fallback
    return num("offset", 0, 100_000), max(1, num("size", default, top))


@api("read", owner_only=True)
async def api_music_history(request: Request, who: Principal) -> Response:
    """听歌足迹：箱庭里放的（有听完、切掉、谁排的）和曲库记下的别的设备上放的（只有哪首、什么时候），并成一条时间线。"""
    conf = await _music_conf()
    from datetime import timedelta
    since = now() - timedelta(days=music_history.FOOTPRINT_DAYS)
    async with state.pool.acquire() as conn:
        here = await music_history.plays_since(conn, music_owner(who), since)
    others = await asyncio.to_thread(music_history.other_device_plays, getattr(state.settings, "navidrome_db", "") or "", conf.user, since) if conf.user else None
    return _json(200, {"entries": music_history.merge_footprints(here, others), "other_devices": others is not None, "days": music_history.FOOTPRINT_DAYS})


@api("read", owner_only=True)
async def api_music_avoid(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, {"songs": await music_history.avoid_list(conn, music_owner(who))})


@api("write", owner_only=True)
async def api_music_avoid_set(request: Request, who: Principal) -> Response:
    """以后少放这首 / 取消。不动曲库，只影响虹夏接歌。"""
    b = await _body(request)
    sid = str(b.get("song_id") or "")
    if not music.SONG_ID_RE.match(sid) or ".." in sid:
        return _json(400, {"error": "bad_song", "detail": "歌曲编号不对"})
    on = bool(b.get("on", True))
    async with state.pool.acquire() as conn:
        await music_history.avoid_set(conn, music_owner(who), sid, str(b.get("title") or ""), str(b.get("artist") or ""), on)
    if (oc := await _online_client()) is not None:      # 网易云那边标不喜欢、YouTube Music 点踩（取消就撤回）
        music_feedback.spawn(music_feedback.avoid_on_platform(oc, sid, on=on, pool=state.pool,
                                                              song={"title": str(b.get("title") or ""), "artist": str(b.get("artist") or "")}))
    await audit(who, "music_avoid_set", {"on": on}, {"id": sid, "title": str(b.get("title") or "")[:200], "artist": str(b.get("artist") or "")[:200]})
    return _json(200, {"ok": True, "on": on})


@api("read", owner_only=True)
async def api_music_moment(request: Request, who: Principal) -> Response:
    """还没衰减完的短期听感。不是少放名单，也不是红心。"""
    async with state.pool.acquire() as conn:
        return _json(200, {"moments": await music_moment.active(conn, music_owner(who), now())})


@api("write", owner_only=True)
async def api_music_moment_set(request: Request, who: Principal) -> Response:
    """暂时听腻了 / 还想继续听 / 取消。不取消红心，不写少放，不向外站拉黑。"""
    b = await _body(request)
    sid = str(b.get("song_id") or "")
    if not music.SONG_ID_RE.match(sid) or ".." in sid:
        return _json(400, {"error": "bad_song", "detail": "歌曲编号不对"})
    kind = str(b.get("kind") or "")
    if kind not in ("cool", "more", "off"):
        return _json(400, {"error": "bad_kind", "detail": "只能是暂时听腻、还想继续听，或取消"})
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        await music_moment.set_moment(
            conn, owner, sid, kind,
            title=str(b.get("title") or ""), artist=str(b.get("artist") or ""), now=now(),
        )
        rows = await music_moment.active(conn, owner, now())
    await audit(who, "music_moment_set", {"kind": kind}, {"id": sid, "title": str(b.get("title") or "")[:200], "artist": str(b.get("artist") or "")[:200]})
    return _json(200, {"ok": True, "kind": kind, "moments": [m for m in rows if m["song_id"] == sid]})


@api("read")
async def api_music_albums(request: Request, who: Principal) -> Response:
    """全部专辑，一页一页给。sort：recent 最近在听 / newest 新入库 / frequent 常听 / name 按名字 / artist 按歌手 / year 按年份。"""
    offset, size = _page(request, 96, 48)
    sort = request.query_params.get("sort") or "recent"
    return await _music_call(request, lambda c: c.albums(sort if sort in music.Client.ALBUM_SORTS else "recent", offset, size))


@api("read")
async def api_music_artists(request: Request, who: Principal) -> Response:
    return await _music_call(request, lambda c: c.artists())


@api("read")
async def api_music_catalog(request: Request, who: Principal) -> Response:
    """一次下发全库歌曲、专辑、歌手与歌单精简快照（支持 ETag / 304），供原生客户端本地建索引与飞行模式秒搜。"""
    del who
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    db = getattr(state.settings, "navidrome_db", "") or ""
    snap = await asyncio.to_thread(music.catalog_snapshot, db, conf.user)
    if snap is None:
        return _json(503, {"error": "catalog_unavailable", "detail": "当前环境读不到本地曲库索引"})
    etag, payload = snap
    feat_stamp = ""
    feat_map: dict[str, dict[str, Any]] = {}
    pool = getattr(state, "pool", None)
    if pool is not None:
        try:
            async with pool.acquire() as conn:
                feat_stamp, feat_map = await music_audio.catalog_features(conn)
        except Exception:
            feat_stamp, feat_map = "", {}
    if feat_stamp:
        etag = f'{etag[:-1]}-af-{feat_stamp}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    if feat_map and isinstance(payload.get("songs"), list):
        for s in payload["songs"]:
            sid = s.get("id")
            if sid and sid in feat_map:
                s.update(feat_map[sid])
    resp = _json(200, payload)
    resp.headers["ETag"] = etag
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@api("read")
async def api_music_songs(request: Request, who: Principal) -> Response:
    """曲库里的歌，一页一页给。sort：random 洗牌 / newest 最近加入 / frequent 常听 / name 按名称。
    同一台机器上读得到 Navidrome 的库时按这四种排，能翻到每一首；读不到就走 Subsonic。"""
    offset, size = _page(request, 200, 100)
    sort = request.query_params.get("sort") or "name"
    if sort not in music.SONG_SORTS:
        sort = "name"
    try:
        seed = int(request.query_params.get("seed") or 0)
    except (TypeError, ValueError):
        seed = 0
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    db = getattr(state.settings, "navidrome_db", "") or ""
    exclude = (
        (lambda s: music_match.is_non_song(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0))
        if sort == "random" else None
    )
    if db:
        page = await asyncio.to_thread(music.library_songs, db, conf.user, offset, size, sort, seed, exclude=exclude)
        if page is not None:
            return _json(200, page)
    async with _music_client(conf) as c:
        return _json(200, await c.songs(offset, size, sort, seed, exclude=exclude))


@api("read")
async def api_music_song(request: Request, who: Principal) -> Response:
    """按歌曲编号取单曲完整资料（曲绘画册和那天页面点播时用）。"""
    sid = str(request.path_params.get("song_id") or "").strip()
    if not sid:
        return _json(400, {"error": "bad_id", "detail": "缺少歌曲编号"})
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    try:
        async with _music_client(conf) as c:
            item = await c.song(sid)
    except ValueError as exc:
        return _json(400, {"error": "bad_id", "detail": str(exc)})
    except music.MusicError as exc:
        return _json(404, {"error": "not_found", "detail": str(exc)})
    if not item or not item.get("id"):
        return _json(404, {"error": "not_found", "detail": "找不到这首歌"})
    return _json(200, {"ok": True, "song": item})


async def _resolve_song_meta_fast(
    conn: Any,
    owner: str,
    sid: str,
    title: str = "",
    artist: str = "",
    album: str = "",
) -> dict[str, str]:
    t, a, al = title.strip()[:300], artist.strip()[:300], album.strip()[:300]
    if not t:
        row = await conn.fetchrow(
            "SELECT title, artist, album FROM music_plays WHERE owner=$1 AND song_id=$2 AND title <> '' ORDER BY id DESC LIMIT 1",
            owner, sid,
        )
        if not row:
            row = await conn.fetchrow(
                "SELECT title, artist, album FROM music_song_art WHERE song_id=$1 AND title <> '' ORDER BY created_at DESC LIMIT 1",
                sid,
            )
        if row:
            t = t or str(row["title"] or "").strip()[:300]
            a = a or str(row["artist"] or "").strip()[:300]
            al = al or str(row["album"] or "").strip()[:300]
    return {"id": sid, "title": t, "artist": a, "album": al}


@api("read", owner_only=True)
async def api_music_song_memory(request: Request, who: Principal) -> Response:
    """单曲时光铭牌：收听记录、本人笔记、日页地点回声与缓存资料（零外网阻塞）。"""
    sid = str(request.path_params.get("song_id") or "").strip()
    if not music.SONG_ID_RE.match(sid) or ".." in sid:
        return _json(400, {"error": "bad_id", "detail": "歌曲编号不对"})
    q = request.query_params
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        song_meta = await _resolve_song_meta_fast(
            conn, owner, sid,
            title=str(q.get("title") or ""),
            artist=str(q.get("artist") or ""),
            album=str(q.get("album") or ""),
        )
        mem = await music_talk.song_memory(conn, state.sealer, owner, song_meta, now().tzinfo)
    return _json(200, {"ok": True, **mem})


@api("write", owner_only=True)
async def api_music_song_note_add(request: Request, who: Principal) -> Response:
    """为当前这首歌记下用户的一句加密感想。"""
    sid = str(request.path_params.get("song_id") or "").strip()
    if not music.SONG_ID_RE.match(sid) or ".." in sid:
        return _json(400, {"error": "bad_id", "detail": "歌曲编号不对"})
    b = await _body(request)
    quote = str((b or {}).get("quote") or "").strip()
    if not quote or len(quote) > music_talk.NOTE_MAX:
        return _json(400, {"error": "bad_note", "detail": f"短评内容需在 1～{music_talk.NOTE_MAX} 字内"})
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        song_meta = await _resolve_song_meta_fast(
            conn, owner, sid,
            title=str((b or {}).get("title") or ""),
            artist=str((b or {}).get("artist") or ""),
            album=str((b or {}).get("album") or ""),
        )
        try:
            res = await music_talk.remember_note(conn, state.sealer, owner, song_meta, quote)
        except SealError as exc:
            return _json(409, {"error": "seal_unready", "detail": str(exc)})
        except ValueError as exc:
            return _json(400, {"error": "bad_note", "detail": str(exc)})
    return _json(200, {"ok": True, **res})


@api("read")
async def api_music_source_duration(request: Request, who: Principal) -> Response:
    """Return only timings verified against the source audio bytes."""
    sid = request.path_params["song_id"]
    try:
        music.check_id(sid)
    except music.MusicError:
        return _json(400, {"error": "bad_id"})
    conf = await _music_conf()
    if not conf.ready:
        return _json(200, {"seconds": None, "source": None})
    async def probe():
        try:
            async with asyncio.timeout(5):
                async with _music_client(conf) as client:
                    info = await asyncio.to_thread(music.song_file_info, getattr(state.settings, "navidrome_db", ""), sid, fresh=True)
                    info = info or await client.song_file(sid)
                    if info is None:
                        return None
                    suffix, size = info.suffix, info.size
                    version = await client.source_revision(info)
                    return await music_duration.verify(client, sid, suffix, size, **({"source_version": version} if version is not None else {}))
        except (TimeoutError, music.MusicError):
            return None

    async def disconnected():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    # A cancelled fetch must release upstream capacity, not keep doing work
    # until its timeout while the listener has already selected another song.
    work = asyncio.create_task(probe())
    gone = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((work, gone), return_when=asyncio.FIRST_COMPLETED)
        if work in done:
            seconds = work.result()
        else:
            gone.result()
            seconds = None
    finally:
        for task in (work, gone):
            if not task.done(): task.cancel()
        await asyncio.gather(work, gone, return_exceptions=True)
    return _json(200, {"seconds": seconds, "source": "audio_stream" if seconds is not None else None})


PLAYLIST_NAME_MAX = 60
PLAYLIST_PROTECTED = ("虹夏带来的",)       # 她带歌要用的歌单：不让改名、不让删


def _is_protected_playlist(name: Any) -> str:
    s = str(name or "").strip()
    if s in PLAYLIST_PROTECTED:
        return "这张歌单是虹夏带歌用的，不能改动"
    return ""


def _playlist_name(raw: Any) -> str:
    name = " ".join(str(raw or "").split())[:PLAYLIST_NAME_MAX]
    if not name:
        raise ValueError("歌单要有个名字")
    return name


@api("write")
async def api_music_playlist_create(request: Request, who: Principal) -> Response:
    b = await _body(request)
    try:
        name = _playlist_name(b.get("name"))
    except ValueError as exc:
        return _json(400, {"error": "bad_name", "detail": str(exc)})
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    async with _music_client(conf) as c:
        made = await c.create_playlist(name)
        added = await c.playlist_add(made["id"], [str(x) for x in b["song_ids"]]) if isinstance(b.get("song_ids"), list) and b["song_ids"] and made.get("id") else 0
    await audit(who, "music_playlist_create", {"name": name}, {"id": made.get("id"), "added": added})
    return _json(200, {"ok": True, "playlist": made, "added": added})


@api("write")
async def api_music_playlist_edit(request: Request, who: Principal) -> Response:
    """改一张歌单：{name} 改名；{add: [歌曲编号]} 加歌；{remove: {index, song_id}} 把第 index 首移出；
    {move: {from, to, song_id, order_hash}} 用完整顺序版本做一次持久重排（单独提交）。"""
    b = await _body(request)
    pid = request.path_params["item_id"]
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    out: dict[str, Any] = {"ok": True}
    if isinstance(b.get("move"), dict) and (b.get("name") is not None or isinstance(b.get("add"), list) or isinstance(b.get("remove"), dict)):
        return _json(400, {"error": "mixed_write", "detail": "调整顺序要单独提交"})
    async with _music_client(conf) as c:
        detail = await c.playlist(pid)
        current = detail["playlist"]
        current_songs = detail.get("songs") or []
        if b.get("name") is not None:
            try:
                name = _playlist_name(b.get("name"))
            except ValueError as exc:
                return _json(400, {"error": "bad_name", "detail": str(exc)})
            why = _is_protected_playlist(current.get("name"))
            if why:
                return _json(409, {"error": "protected", "detail": why})
            await c.rename_playlist(pid, name)
            out["name"] = name
        if isinstance(b.get("add"), list) and b["add"]:
            out["added"] = await c.playlist_add(pid, [str(x) for x in b["add"]])
        rm = b.get("remove")
        if isinstance(rm, dict):
            try:
                out["removed"] = await c.playlist_remove(pid, int(rm.get("index")), str(rm.get("song_id") or ""))
            except (TypeError, ValueError):
                return _json(400, {"error": "bad_index", "detail": "要给出第几首"})
        mv = b.get("move")
        if isinstance(mv, dict):
            try:
                from_index = int(mv.get("from"))
                to_index = int(mv.get("to"))
                if isinstance(mv.get("from"), bool) or isinstance(mv.get("to"), bool):
                    raise ValueError
                song_id = str(mv.get("song_id") or "")
                order_hash = str(mv.get("order_hash") or "")
                if not song_id or len(order_hash) != 64:
                    raise ValueError
            except (TypeError, ValueError):
                return _json(400, {"error": "bad_move", "detail": "要给出歌曲、起止位置和顺序版本"})
            why = _is_protected_playlist(current.get("name"))
            if why:
                return _json(409, {"error": "protected", "detail": why})
            entries = current_songs
            if not (0 <= from_index < len(entries)) or not (0 <= to_index < len(entries)) or entries[from_index].get("id") != song_id:
                out.update(moved=False, conflict=True, detail="这张歌单已经在别处变过，请刷新后重选")
            elif music.playlist_order_hash(entries) != order_hash:
                out.update(moved=False, conflict=True, detail="这张歌单已经在别处变过，请刷新后重选")
            elif from_index == to_index:
                out.update(moved=True, unchanged=True, verified=True)
            else:
                ids = [str(e.get("id") or "") for e in entries]
                expected = ids[:]
                item = expected.pop(from_index)
                expected.insert(to_index, item)
                await c.playlist_move(pid, from_index, to_index)
                fresh_entries = (await c.playlist(pid)).get("songs") or []
                fresh_ids = [str(e.get("id") or "") for e in fresh_entries]
                verified = fresh_ids == expected
                out.update(moved=verified, verified=verified, conflict=not verified)
                if not verified:
                    out["detail"] = "顺序提交后读回不一致，请刷新后再看"
    await audit(who, "music_playlist_edit", {"id": pid, "name": current.get("name"), "what": [k for k in ("name", "add", "remove", "move") if b.get(k) is not None]},
                {k: v for k, v in out.items() if k != "ok"})
    return _json(200, out)


@api("write")
async def api_music_playlist_delete(request: Request, who: Principal) -> Response:
    pid = request.path_params["item_id"]
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    async with _music_client(conf) as c:
        current = (await c.playlist(pid))["playlist"]
        why = _is_protected_playlist(current.get("name"))
        if why:
            return _json(409, {"error": "protected", "detail": why})
        await c.delete_playlist(pid)
    async with state.pool.acquire() as conn:   # 歌单没了：还在等入库的那几首也不用再往里加
        owner = music_owner(who)
        await conn.execute(
            "UPDATE music_playlist_waits SET status='cancelled', updated_at=now() WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%')) AND playlist_id=$2 AND status IN ('waiting','failed')",
            owner, pid,
        )
    await audit(who, "music_playlist_delete", {"id": pid, "name": current.get("name"), "songs": current.get("songCount")}, {"deleted": True})
    return _json(200, {"ok": True})


async def _lyrics_checker() -> music_lyrics_check.Checker | None:
    """歌词核对用的模型（music_lyrics_check.py）。模型没开就是 None：照原来的规则择优。"""
    async with state.pool.acquire() as conn:
        cfg = await butler_llm.load_config(conn, state.sealer)
    return music_lyrics_check.Checker(cfg, transport=getattr(state, "llm_transport", None)) if cfg.ready else None


# 正在听且尚未做音频人声对齐的本地同步歌词曲目：顶到 Mac mini 下一批最前面。
_lyrics_align_boost: dict[str, float] = {}
_LYRICS_ALIGN_BOOST_TTL = 6 * 3600


def _lyrics_align_boost_touch(song_id: str) -> None:
    if not song_id or music.is_online_id(song_id):
        return
    now_t = time.time()
    stale = [k for k, t in _lyrics_align_boost.items() if now_t - t > _LYRICS_ALIGN_BOOST_TTL]
    for k in stale:
        _lyrics_align_boost.pop(k, None)
    _lyrics_align_boost[song_id] = now_t


async def _music_lyrics(conf: music.Conf, c: music.Client, song_id: str, force: bool = False, check: bool = False) -> dict[str, Any]:
    """check：这首还没让模型核对过时，在后台带模型再查一遍（不让他等模型）；返回里 checking=True，网页过一会儿再取一次。"""
    media_tr = getattr(state, "music_media_transport", None)
    ext_on = media_tr is not None or getattr(state, "music_transport", None) is None
    online = _music_online(conf) if ext_on else None
    checker = await _lyrics_checker() if (check and ext_on and viewer.writes_allowed()) else None
    try:
        out = await music_media.resolve_lyrics(
            state.pool, c, song_id, settings=state.settings, online=online, media_transport=media_tr, external_enabled=ext_on, force=force,
            want_check=checker is not None,
        )
    finally:
        if online:
            await online.aclose()
    if out.get("checking"):
        out = dict(out)
        out["checking"] = _start_lyrics_check(song_id, checker)
    # cid：这一份词的编号。「换一份歌词」里靠它标出网页正显示的是哪一份（不靠缓存那一行猜）。没有词（隐藏了、没找到）就不带
    cid = music_media.lyric_id(out)
    if not music.is_online_id(song_id) and viewer.writes_allowed():
        await music_lyrics_offset.record_playback_lyrics(state.pool, song_id, out, cid)
    if not cid:
        return out
    res = dict(out) | {"cid": cid}
    if out.get("synced") and not out.get("hidden"):
        off = await music_lyrics_offset.get_offset(state.pool, song_id, cid=cid)
        res.update(off)
        if not off["offset_source"] and not music.is_online_id(song_id):
            _lyrics_align_boost_touch(song_id)
    return res


async def _online_client(conf: music.Conf | None = None) -> music_online.OnlineClient | None:
    """在线音乐网关的客户端。网关按用户分开记「搜到过的歌」，放歌时只认同一个用户名下的，所以一律用音乐库的用户名
    （2026-12-06：有几处没带 conf，落到了「owner」名下，那边推来的歌放的时候查不到，报「请重新搜索」）。"""
    conf = conf or await _music_conf()
    return music_online.OnlineClient.from_settings(state.settings, conf.user, getattr(state, "online_transport", None))


def _start_lyrics_check(song_id: str, checker: music_lyrics_check.Checker | None) -> bool:
    """后台带模型把这首的歌词全部重查、核对一遍（一首同时只跑一个）。起了返回 True。"""
    if checker is None:
        return False
    sid = music.check_song_id(song_id)
    tasks: dict[str, asyncio.Task[Any]] | None = getattr(state, "lyrics_checks", None)
    if tasks is None:
        tasks = {}
        state.lyrics_checks = tasks          # 留着引用，别被回收；测试里也好等它跑完
    if sid in tasks and not tasks[sid].done():
        return True

    async def run() -> None:
        online = None
        try:
            conf = await _music_conf()
            if not conf.ready and not music.is_online_id(sid):
                return
            media_tr = getattr(state, "music_media_transport", None)
            online = _music_online(conf)
            async with _maybe_music_client(conf) as c:
                await music_media.resolve_lyrics(state.pool, c, sid, settings=state.settings, online=online, media_transport=media_tr,
                                                 recheck=True, checker=checker)
        except Exception:  # noqa: BLE001 — 后台核对失败不影响听歌，原来的歌词照常显示
            log.exception("歌词核对没跑完：%s", sid)
        finally:
            if online:
                await online.aclose()
            tasks.pop(sid, None)

    tasks[sid] = asyncio.create_task(run())
    return True


@api("read")
async def api_music_lyrics(request: Request, who: Principal) -> Response:
    sid = request.path_params["item_id"]
    conf = await _music_conf()
    if not conf.ready and not music.is_online_id(sid):
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    async with _maybe_music_client(conf) as c:
        # refresh=1：上次没找到的、以及退一档拿到的（带说明的）现在就重查。严格对上的不动。虹夏写上的词留着。
        out = await _music_lyrics(conf, c, sid, force=request.query_params.get("refresh") == "1", check=True)
        if out.get("synced") and not out.get("hidden") and isinstance(out.get("lines"), list):
            # Do not change the lyric order seen by companions, language detection, or storage.
            out = dict(out, lines=music_media.order_timed_rows(out["lines"]))
        return _json(200, out)


@api("read")
async def api_music_lyrics_candidates(request: Request, who: Principal) -> Response:
    """「换一份歌词」：现在就按这首歌去各来源全部查一遍，列出每一份能用的词让用户挑。title、artist 可以改搜索用的歌名歌手。"""
    sid = request.path_params["item_id"]
    conf = await _music_conf()
    if not conf.ready and not music.is_online_id(sid):
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    media_tr = getattr(state, "music_media_transport", None)
    online = _music_online(conf) if media_tr is not None or getattr(state, "music_transport", None) is None else None
    try:
        async with _maybe_music_client(conf) as c:
            out = await music_media.lyric_candidates(
                state.pool, c, sid, settings=state.settings, online=online, media_transport=media_tr,
                title=request.query_params.get("title", ""), artist=request.query_params.get("artist", ""),
                external_enabled=media_tr is not None or getattr(state, "music_transport", None) is None,
            )
    except music.MusicError as exc:
        return _json(502, {"error": "music", "detail": str(exc)})
    finally:
        if online:
            await online.aclose()
    return _json(200, out)


@api("read")
async def api_music_lyrics_candidates_check(request: Request, who: Principal) -> Response:
    """「换一份歌词」里刚列出的那几份，让模型逐份说是不是这首歌的词、推荐哪份。只给建议，挑哪份还是他点（ref）。"""
    sid = request.path_params["item_id"]
    conf = await _music_conf()
    if not conf.ready and not music.is_online_id(sid):
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    checker = await _lyrics_checker()
    if checker is None:
        return _json(200, {"song_id": sid, "checked": False, "reason": "文字模型没开", "verdicts": {}})
    checker.interactive = True
    online = _music_online(conf)
    try:
        async with _maybe_music_client(conf) as c:
            out = await music_media.check_candidates(
                state.pool, c, sid, checker, online=online,
                title=request.query_params.get("title", ""), artist=request.query_params.get("artist", ""),
            )
    except ValueError as exc:
        return _json(409, {"error": "candidate", "detail": str(exc)})
    except music.MusicError as exc:
        return _json(502, {"error": "music", "detail": str(exc)})
    finally:
        if online:
            await online.aclose()
    return _json(200, out)


@api("write")
async def api_music_lyrics_choose(request: Request, who: Principal) -> Response:
    b = await _body(request)
    try:
        out = await music_media.choose_lyrics(state.pool, request.path_params["item_id"], str(b.get("id") or ""))
    except (ValueError, music.MusicError) as exc:
        return _json(409, {"error": "candidate", "detail": str(exc)})
    await audit(who, "music_lyrics_choose", {"song": out["song_id"], "from": out.get("from")}, {"lines": len(out["lines"]), "synced": out["synced"]})
    return _json(200, out | {"cid": music_media.lyric_id(out)})


@api("write")
async def api_music_lyrics_visibility(request: Request, who: Principal) -> Response:
    b = await _body(request)
    if not isinstance(b.get("hidden"), bool):
        return _json(400, {"error": "invalid_hidden", "detail": "请选择隐藏或恢复歌词"})
    result = await music_media.set_lyrics_hidden(state.pool, request.path_params["item_id"], b["hidden"])
    return _json(200, result)


@api("write", audit_writes=False)
async def api_music_lyrics_offset(request: Request, who: Principal) -> Response:
    """用户手动校准单曲歌词偏移（毫秒，正数=提前），跨设备同步且永不被自动对齐覆盖。"""
    del who
    b = await _body(request)
    raw_ms = b.get("offset_ms")
    if isinstance(raw_ms, bool) or not isinstance(raw_ms, (int, float)):
        return _json(400, {"error": "invalid_offset", "detail": "请提供有效的偏移毫秒数"})
    try:
        out = await music_lyrics_offset.set_user_offset(
            state.pool, request.path_params["item_id"], int(round(raw_ms)), cid=str(b.get("cid") or ""),
        )
    except (ValueError, music.MusicError) as exc:
        return _json(400, {"error": "invalid_offset", "detail": str(exc)})
    return _json(200, out)


@api("write", audit_writes=False)
async def api_music_lyrics_align_pending(request: Request, who: Principal) -> Response:
    """Mac mini 音频人声对齐器拉取下一批待校准的本地曲库曲目（带 115 直链、绑定 UA 和前 28 句同步歌词）。"""
    del who
    try:
        limit = max(1, min(25, int(request.query_params.get("limit") or 10)))
    except ValueError:
        limit = 10
    with_urls = request.query_params.get("urls", "1") != "0"
    conf = await _music_conf()
    db = getattr(state.settings, "navidrome_db", "") or ""
    catalog = await asyncio.to_thread(music_audio.library_catalog, db, conf.user) if db else []
    res = await music_lyrics_offset.pending_align(state.pool, catalog, boost_map=_lyrics_align_boost, limit=limit)
    songs: list[dict[str, Any]] = []
    if with_urls and conf.ready and res["items"]:
        async with _music_client(conf) as c:
            for item in res["items"]:
                loc = ""
                direct_ok = False
                try:
                    r = await c.stream(item["id"], music_audio.FETCH_UA)
                    loc = r.headers.get("location", "")
                    direct_ok = r.status_code == 200
                    await r.aclose()
                except music.MusicError:
                    loc = ""
                if loc.startswith(("https://", "http://")):
                    songs.append(item | {"url": loc})
                    _lyrics_align_boost.pop(item["id"], None)
                elif direct_ok:
                    songs.append(item | {"url": f"/api/music/lyrics/align/{item['id']}/audio"})
                    _lyrics_align_boost.pop(item["id"], None)
                await asyncio.sleep(0.1)
    else:
        songs = res["items"]
    if viewer.writes_allowed():
        async with state.pool.acquire() as conn:
            await heartbeat(conn, "music_lyrics_align", f"已校 {res['done']}/{res['total']}，待处理 {res['left']} 首")
    return _json(200, {"ua": music_audio.FETCH_UA, "total": res["total"], "done": res["done"], "left": res["left"], "songs": songs})


@api("write", audit_writes=False)
async def api_music_lyrics_align_audio(request: Request, who: Principal) -> Response:
    """Mac mini 对齐器拉取本地曲库直出音频流（仅限非 online 曲目，与 pending/put 共用 write 作用域）。"""
    del who
    item_id = request.path_params["item_id"]
    if music.is_online_id(item_id):
        return _json(400, {"error": "invalid_song_id", "detail": "仅支持本地曲库曲目"})
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    return await _stream_local_song(conf, item_id, request.headers.get("user-agent", "") or music_audio.FETCH_UA, request.headers.get("range"))


@api("write", audit_writes=False)
async def api_music_lyrics_align_put(request: Request, who: Principal) -> Response:
    """Mac mini 写入单曲音频人声自动对齐结果（不覆盖用户手动校准）。"""
    del who
    b = await _body(request)
    try:
        out = await music_lyrics_offset.save_auto_offset(
            state.pool,
            request.path_params["item_id"],
            cid=str(b.get("cid") or ""),
            audio_size=int(b.get("audio_size") or 0),
            offset_ms=int(round(float(b.get("offset_ms") or 0))),
            confidence=float(b.get("confidence") or 0.0),
            matched_lines=int(b.get("matched_lines") or 0),
            model=str(b.get("model") or ""),
            status=str(b.get("status") or "ok"),
        )
    except (TypeError, ValueError, music.MusicError) as exc:
        return _json(400, {"error": "invalid_lyrics_align", "detail": str(exc)})
    return _json(200, out)


@api("write")
async def api_music_star(request: Request, who: Principal) -> Response:
    b = await _body(request)
    sid = request.path_params["item_id"]
    on, kind = bool(b.get("on", True)), b.get("kind") if b.get("kind") in ("album", "artist") else "id"
    if music.is_online_id(sid):
        # 在线的歌：原平台有账号的（网易云、YouTube Music）在那边点赞，推荐跟着变；再送去入库，入完曲库里那首也点上红心
        conf = await _music_conf()
        oc = await _online_client(conf)
        if oc is None:
            return _json(409, {"error": "online_off", "detail": "在线音乐服务未连接"})
        provider = sid.split(":", 2)[1]
        index = await music_online.library_index(sys.modules[__name__])
        async with oc:
            if provider == "netease":
                await oc._call("POST", "/cloud-like", json={"id": sid.split(":", 2)[-1], "liked": on})
            elif provider == "youtube":
                try:
                    await oc._call("POST", "/ytm-like", json={"id": sid.split(":", 2)[-1], "liked": on}, timeout=15.0)
                except music_online.OnlineMusicError as exc:
                    detail = "先在云端发现页连接 YouTube Music，再收藏这首歌" if exc.status == 401 else (str(exc) or "YouTube Music 这会儿没收下，稍后再试")
                    return _json(409, {"error": "ytm_like_failed", "detail": detail})
            owner = music_owner(who)
            async with state.pool.acquire() as conn, _maybe_music_client(conf) as c:
                ingest = await music_feedback.like_ingest(conn, oc, c if conf.ready else None, owner, sid, on, title=str(b.get("title") or "")[:300],
                                                          artist=str(b.get("artist") or "")[:300], index=index, duration=b.get("duration"))
        if provider not in ("netease", "youtube") and ingest["state"] == "failed":      # 这个音源没有账号可点赞，入库又没送成：等于什么都没做
            return _json(409, {"error": "ingest_failed", "detail": "没能送去入库：" + ingest.get("detail", "")})
        music_match.forget()
        if ingest.get("state") == "submitted":
            settle_playlist_waits_soon(owner, follow_up=True)
        await audit(who, "music_star_online", {"song_id": sid, "on": on}, ingest)
        return _json(200, {"ok": True, "starred": on, "ingest": ingest})
    async def go(c: music.Client) -> dict[str, Any]:
        await c.star(sid, on, kind)
        music_match.forget()
        if kind == "id" and who.kind == "owner" and (oc := await _online_client()) is not None:      # 曲库单曲点/取消红心同步到 YouTube Music 点赞
            try:
                music_feedback.spawn(music_feedback.library_star(state.pool, oc, await c.song(sid), on))
            except music.MusicError:
                await oc.aclose()
        return {"ok": True, "starred": on}
    return await _music_call(request, go)


@api("write")
async def api_music_scrobble(request: Request, who: Principal) -> Response:
    """一首听过大半。曲库的歌记进曲库；本人听的（任何音源）同步进 YouTube Music 收听记录（账号是本人的，只记本人在网页上听的）。"""
    sid = request.path_params["item_id"]
    oc = await _online_client() if who.kind == "owner" else None
    if music.is_online_id(sid):
        if oc is not None:
            b = await _body(request)
            music_feedback.spawn(music_feedback.listen_on_ytm(state.pool, oc, sid, {
                "title": str(b.get("title") or ""), "artist": str(b.get("artist") or ""), "duration": b.get("duration")}))
        return _json(200, {"ok": True})
    async def go(c: music.Client) -> dict[str, Any]:
        await c.scrobble(sid)
        if oc is not None:
            try:
                music_feedback.spawn(music_feedback.listen_on_ytm(state.pool, oc, sid, await c.song(sid)))
            except music.MusicError:
                await oc.aclose()
        return {"ok": True}
    return await _music_call(request, go)


@api("write", owner_only=True)
async def api_music_play(request: Request, who: Principal) -> Response:
    """浏览器在一次播放结束时报一条（放完、换歌、关页面），听完还是切掉由这里按秒数判。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        return _json(200, await music_history.record(conn, music_owner(who), b, sealer=state.sealer, actor=who.actor))


@api("read", owner_only=True)
async def api_music_plays(request: Request, who: Principal) -> Response:
    try:
        limit = int(request.query_params.get("limit") or 50)
    except ValueError:
        limit = 50
    async with state.pool.acquire() as conn:
        return _json(200, {"plays": await music_history.recent(conn, music_owner(who), limit)})


@api("read", owner_only=True)
async def api_music_taste(request: Request, who: Principal) -> Response:
    """口味摘要：箱庭里的听歌记录与各推荐入口 4 层归因由程序算；曲库播放次数单独一块。"""
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        out = await music_history.taste_with_reach(conn, owner, now().tzinfo)
    out["library"] = None
    conf = await _music_conf()
    async with state.pool.acquire() as conn:
        here30 = await music_history.plays_since(conn, owner, now() - _days(30))
    es = await _music_elsewhere(conf, here30)
    out["elsewhere"] = {k: v for k, v in es.items() if k != "songs"} if es else None      # 别的设备上听的：读不到曲库的记录就没有这块
    if conf.ready:
        try:
            async with _music_client(conf) as c:
                out["library"] = music_history.library_signal(*await c.play_counts())
        except music.MusicError:
            pass
    return _json(200, out)


def _days(n: int) -> Any:
    from datetime import timedelta
    return timedelta(days=n)


async def _music_elsewhere(conf: music.Conf, here: list[dict[str, Any]], days: int = 30) -> dict[str, Any] | None:
    """他在别的设备上最近听了什么：只读打开曲库的播放明细，扣掉箱庭自己的。读不到就是 None。"""
    db = getattr(state.settings, "navidrome_db", "") or ""
    if not db or not conf.user:
        return None
    others = await asyncio.to_thread(music_history.other_device_plays, db, conf.user, now() - _days(days))
    return music_history.elsewhere_summary(here, others, now().tzinfo, days)


async def _music_rec_inputs(owner: str, conf: music.Conf, st: Any = None) -> dict[str, Any]:
    """推荐管线（music_recs）除了曲库还要的料：在线音乐的客户端、曲库歌名索引、每一路的权重。online 用完由调用方关。
    st 是调用方手里的运行状态（虹夏的工具那条路自己带一份），不给就用本进程的。"""
    st = st or state
    db = getattr(st.settings, "navidrome_db", "") or ""
    lookup = await asyncio.to_thread(music_recs.lookup_cached, db, music_online.local_library_rows, user=conf.user) if db else None
    async with st.pool.acquire() as conn:
        weights = music_recs.route_weights(await music_recs.route_stats(conn, owner))
        style = await music_recs.get_style(conn)          # 他在听歌页上选的推荐风格：熟悉 / 平衡 / 探索
    user = conf.user or getattr(st.settings, "navidrome_user", "") or "owner"
    online = music_online.OnlineClient.from_settings(st.settings, user, getattr(st, "online_transport", None))
    return {"online": online, "lookup": lookup, "weights": weights, "style": style}


async def _log_batch(conn: Any, owner: str, songs: list[dict[str, Any]], *, surface: str, station: str = "") -> list[dict[str, Any]]:
    """记下这一批是从哪个入口推给他的，并把批次编号和来处写到每首歌上交给网页。
    网页放完一首报上来时原样带回，推荐命中率就能按批次对上，不再靠「推出去之后 12 小时内放过同一首」去猜。"""
    batch = str(uuid.uuid4())
    await music_recs.log_picks(conn, owner, batch, songs, surface=surface, station=station)
    views = [{k: v for k, v in s.items() if k not in ("routes", "score")} for s in songs]
    return music_recs.tag_batch(views, batch, surface)



CONTINUE_YTM_COUNT = 15      # 自动续播一次接多少首（YTM 一页给 50 首）

@api("write", owner_only=True)
async def api_music_continue(request: Request, who: Principal) -> Response:
    """队列快放完时网页来要（后面不到两首）：从队列最后一首起 YouTube Music 原生电台接一批（1–2 秒，一直接得下去；
    用户 2026-12-06 选「自动续播改用 YTM 电台」——原来让虹夏用模型挑 5 首要几十秒到一分多钟，切得快就断粮）。
    他自己点「让虹夏挑着放」、点了「换个方向」，或 YTM 没给歌时，才让虹夏（模型）挑。网页端只会把歌加到队列最后。总开关关着就什么都不给。"""
    b = await _body(request)
    ids = lambda key: {x for x in (b.get(key) if isinstance(b.get(key), list) else [])[:2000] if isinstance(x, str) and music.SONG_ID_RE.match(x)}
    words = lambda d: {k: str(d.get(k) or "")[:200] for k in ("title", "artist")} if isinstance(d, dict) else None
    rejected = [w for w in (words(x) for x in (b.get("rejected") if isinstance(b.get("rejected"), list) else [])[:10]) if w]
    playing = words(b.get("now"))
    if playing and music.SONG_ID_RE.match(str(b["now"].get("id") or "")):
        playing["id"] = str(b["now"]["id"])       # 正在放的这首的编号：按它向平台要电台
    direction = str(b.get("direction") or "").strip()[:offers.ARG_MAX]    # 用户点了她给的「换个方向」选项
    ahead = [w for w in (words(x) for x in (b.get("ahead") if isinstance(b.get("ahead"), list) else [])[:3]) if w and w["title"]]    # 后面还排着的
    start = bool(b.get("start"))          # 还没放歌，用户点了「让虹夏挑着放」：是他自己要的，不看「播完接着放」那个开关
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        if not start and not await music_picks.enabled(conn):
            return _json(200, {"on": False, "songs": [], "offer": None})
        avoided = await music_history.avoid_list(conn, owner)
        recent_ids = await music_history.song_ids(conn, owner, hours=12)
    fallback = "offline" if not start and not rejected and not direction else ""
    if fallback and (oc := await _online_client()) is not None:
        queue = [x for x in (b.get("queue") if isinstance(b.get("queue"), list) else [])[-2000:] if isinstance(x, str)]
        try:
            async with oc:
                songs = await music_radio.ytm_native_batch(
                    oc, station_id="auto", queue_ids=queue[-1:], seed_song=(ahead[-1] if ahead else playing),
                    avoid=ids("queue") | ids("exclude") | recent_ids | {a["id"] for a in avoided}, rejected=avoided,
                    exclude_songs=[x for x in (playing, *ahead) if x], count=CONTINUE_YTM_COUNT)      # 电台头一首常是起点那首本身（别的音源的同一首）
        except Exception as exc:  # noqa: BLE001 YTM 没接上：下面让虹夏挑
            fallback = type(exc).__name__
            songs = []
        else:
            fallback = "" if songs else "no_usable_tracks"
        if songs:
            async with state.pool.acquire() as conn:
                tagged = await _log_batch(conn, owner, songs, surface="pick")
            await audit(who, "music_continue", {"queue": len(queue)}, {"mode": "ytm", "songs": [f"{x['title']} / {x['artist']}" for x in songs]})
            return _json(200, {"on": True, "songs": tagged, "offer": None})
    if fallback:
        log.info("music surface=pick source=hakoniwa fallback=%s", fallback)
    async with state.pool.acquire() as conn:
        here30 = await music_history.plays_since(conn, owner, now() - _days(30))
        taste = await music_history.summary(conn, owner, now().tzinfo)
        heard = await music_history.song_ids(conn, owner)
        recent = await music_history.recent(conn, owner, 15)
        moments = await music_moment.active(conn, owner, now())
        about_user = await portrait.block(conn, state.sealer, daytalk.diary_date(now()))
        liked = await music_talk.notes_block(conn, state.sealer, owner, now().tzinfo)     # 他对哪些歌说过什么：挑歌时也看
        about_user = "\n\n".join(x for x in (about_user, liked) if x)
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    elsewhere = await _music_elsewhere(conf, here30)
    recs = await _music_rec_inputs(owner, conf)
    try:
        async with _music_client(conf) as c:
            library = music_history.library_signal(*await c.play_counts())
            result = await music_picks.propose(
                await state.brain.config(), c, taste=taste, library=library, recent=recent, now_playing=playing, about_user=about_user,
                avoid=ids("queue") | ids("exclude") | recent_ids | {a["id"] for a in avoided}, heard=heard, rejected=rejected, local_now=now(),
                direction=direction, ahead=ahead, start=start, avoided=avoided, elsewhere=elsewhere,
                transport=getattr(state, "llm_transport", None), plays=here30, interactive=True, moments=moments, **recs)
    except music_picks.PickError as exc:
        await audit(who, "music_continue", {"queue": len(ids("queue")), "repick": bool(rejected)}, {"error": str(exc)[:200]}, ok=False)
        return _json(200, {"on": True, "songs": [], "offer": None, "reason": str(exc)[:200]})
    finally:
        if recs["online"] is not None:
            await recs["online"].aclose()
    await audit(who, "music_continue", {"queue": len(ids("queue")), "repick": bool(rejected), "direction": direction},
                result["usage"] | {"mode": "hakoniwa", "fallback": fallback, "songs": [f"{x['title']} / {x['artist']}" for x in result["songs"]], "line": result["offer"]["line"],
                                   "routes": sorted({r for x in result["songs"] for r in x.get("routes") or []}), "style": recs["style"]})
    # 2026-12-01 用户决定：关闭听歌小提案；自动续播照常静默排歌，不再记入 nijika_offers 也不弹气泡
    async with state.pool.acquire() as conn:
        tagged = await _log_batch(conn, owner, result["songs"], surface="pick")
    return _json(200, {"on": True, "songs": tagged, "offer": None})


async def _music_listening(owner: str) -> dict[str, Any]:
    """推荐要看的听歌记录：口味摘要、听过的、最近放的、少放的、她对他的理解。给「为你」的两个接口用。"""
    async with state.pool.acquire() as conn:
        avoided = await music_history.avoid_list(conn, owner)
        liked = await music_talk.notes_block(conn, state.sealer, owner, now().tzinfo)
        about = await portrait.block(conn, state.sealer, daytalk.diary_date(now()))
        return {"avoided": avoided, "plays": await music_history.plays_since(conn, owner, now() - _days(30)),
                "taste": await music_history.summary(conn, owner, now().tzinfo), "heard": await music_history.song_ids(conn, owner),
                "recent_ids": await music_history.song_ids(conn, owner, hours=12), "recent": await music_history.recent(conn, owner, 15),
                "moments": await music_moment.active(conn, owner, now()),
                "about_user": "\n\n".join(x for x in (about, liked) if x)}


@api("read", owner_only=True)
async def api_music_foryou(request: Request, who: Principal) -> Response:
    """听歌页的「为你」：今日精选（按天一份）和新发现（多源未听过，支持 refresh=1 强制穿缓存换新）。"""
    owner = music_owner(who)
    settle_playlist_waits_soon(owner)
    refresh = request.query_params.get("refresh") in ("1", "true", "yes")
    day = today()
    async with state.pool.acquire() as conn:
        daily = await music_foryou.daily(conn, day)
        style = await music_recs.get_style(conn)
    fresh = None if refresh else music_foryou.fresh_cached(owner, style, day=day)
    if fresh is None:
        conf = await _music_conf()
        if conf.ready:
            fresh = await _fresh_batch(owner, style, conf, refresh)
    return _json(200, {"day": day.isoformat(), "daily": daily, "fresh": {"songs": fresh} if fresh is not None else None, "style": style,
                       "styles": [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in music_recs.STYLES.items()]})


async def _fresh_batch(owner: str, style: str, conf: music.Conf, refresh: bool) -> list[dict[str, Any]] | None:
    # 两个页面同时打开或连点换批，只生成一次。缓存命中不消耗下一批。
    if getattr(state, "music_fresh_lock", None) is None:
        state.music_fresh_lock = asyncio.Lock()
    day = today()
    previous = music_foryou.fresh_cached(owner, style, day=day)
    async with state.music_fresh_lock:
        current = music_foryou.fresh_cached(owner, style, day=day)
        if current is not None and (not refresh or current is not previous):
            return current
        async with state.pool.acquire() as conn:
            prev = await music_foryou.shown_recent(conn, owner, "foryou_fresh", now(), days=7)
        prev_ids = {s["id"] for s in prev}
        lis = await _music_listening(owner)
        recs = await _music_rec_inputs(owner, conf)
        try:
            # 先用 YouTube Music 的「ニューリリースミックス」（周五更新）；跨天排掉近 7 天已推并从末首续接
            ytm: list[dict[str, Any]] = []
            if recs["online"] is not None:
                after = music_foryou.last_video(prev)
                try:
                    ytm, _ = await music_foryou.ytm_mix(recs["online"], "new", avoid={a["id"] for a in lis["avoided"]} | prev_ids,
                                                        after=after, limit=music_foryou.FRESH_COUNT, refresh=refresh or bool(prev),
                                                        exclude_songs=prev + lis["avoided"])
                except Exception:  # noqa: BLE001  YTM 没连上：下面箱庭自己挑
                    ytm = []
            if len(ytm) >= 10:
                fresh = ytm
            else:
                ytm_ids = {s["id"] for s in ytm if s.get("id")}
                async with _music_client(conf) as c:
                    library = music_history.library_signal(*await c.play_counts())
                    avoid_set = lis["recent_ids"] | {a["id"] for a in lis["avoided"]} | prev_ids | ytm_ids
                    pool = await music_picks.pool_for(
                        c, lis["taste"], library, avoid_set, lis["heard"], random.Random(),
                        elsewhere=await _music_elsewhere(conf, lis["plays"]), plays=lis["plays"], avoided=lis["avoided"],
                        limit=music_foryou.FRESH_POOL, novel_share=1.0, recent=lis["recent"],
                        bypass_cache=refresh or bool(prev), diverse=True, local_now=now(), moments=lis["moments"], **recs,
                    )
                fallback = [music_foryou.song_view(s) for s in pool if s.get("novel")]
                fresh = (ytm + fallback)[:music_foryou.FRESH_COUNT]
            if not fresh:
                return music_foryou.fresh_cached(owner, style, day=day) or []
            async with state.pool.acquire() as conn:
                return music_foryou.keep_fresh(owner, await _log_batch(conn, owner, fresh, surface="foryou_fresh"), style, day=day)
        except music.MusicError:
            return music_foryou.fresh_cached(owner, style, day=day)
        finally:
            if recs["online"] is not None:
                await recs["online"].aclose()


@api("write", owner_only=True)
async def api_music_rec_style(request: Request, who: Principal) -> Response:
    """切推荐风格：熟悉 / 平衡 / 探索。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        style = await music_recs.set_style(conn, str(b.get("style") or ""), who.actor)
    await audit(who, "music_rec_style", {"style": style}, {"style": style})
    return _json(200, {"ok": True, "style": style})


@api("write", owner_only=True)
async def api_music_foryou_daily(request: Request, who: Principal) -> Response:
    """生成或刷新今日精选。fast=true 直接由多源推荐引擎秒出 20 首；不传 fast 时保留模型润色路径。"""
    b = await _body(request)
    again = bool(b.get("again"))
    fast = bool(b.get("fast"))
    async with state.pool.acquire() as conn:
        have = await music_foryou.daily(conn, today())
    if have and not again:
        return _json(200, {"daily": have})
    running = getattr(state, "music_foryou_busy", None)
    if running is not None and not running.done():        # 页面开了两处、连点了两下：等同一次，不调两遍模型
        try:
            return _json(200, {"daily": await asyncio.shield(running)})
        except music_picks.PickError as exc:
            return _json(200, {"daily": have, "reason": str(exc)[:200]})
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})

    async def make() -> dict[str, Any]:
        owner = music_owner(who)
        lis = await _music_listening(owner)
        have_songs = list(reversed((have or {}).get("songs", []))) if again else []
        have_is_ytm = bool(again and have and str(have.get("line") or "").startswith("YouTube Music"))
        async with state.pool.acquire() as conn:
            # 无论当天首刷还是换一批，都排除近 7 天已给过的今日精选（YTM Discover Mix 每周三才更新一次）
            recent_picks = await music_foryou.shown_recent(conn, owner, "foryou_daily", now(), days=7)
            past_all = await music_foryou.recent_daily_songs(conn, today(), days=7)
            past_ytm = await music_foryou.recent_daily_songs(conn, today(), days=7, ytm_only=True)
        prev_daily: list[dict[str, Any]] = have_songs + recent_picks + past_all
        prev_daily_ids = {str(x.get("id") or "") for x in prev_daily if x.get("id")}
        # after 游标只取来自 YTM mix 的批次，防止某天回退箱庭自选时把非 Discover Mix 视频当游标
        cursor_chain: list[dict[str, Any]] = (have_songs if have_is_ytm else []) + past_ytm + (recent_picks if not past_all else [])
        recs = await _music_rec_inputs(owner, conf)
        try:
            # 先用 YouTube Music 首页「毎日のおすすめ」那张 mix；跨天与换一批都从上一批末首往下接，避免一周 7 天重复同一批
            result: dict[str, Any] | None = None
            ytm: list[dict[str, Any]] = []
            title = ""
            if recs["online"] is not None:
                after = music_foryou.last_video(cursor_chain)
                try:
                    ytm, title = await music_foryou.ytm_mix(recs["online"], "daily", avoid={a["id"] for a in lis["avoided"]} | prev_daily_ids, after=after,
                                                            refresh=True, exclude_songs=prev_daily + lis["avoided"])
                except Exception:  # noqa: BLE001  YTM 没连上：下面箱庭自己挑
                    ytm, title = [], ""
                if len(ytm) >= 10:
                    result = {"songs": ytm, "offer": {"line": f"YouTube Music · {title or '毎日のおすすめ'}"}, "usage": {"mode": "ytm", "candidates": len(ytm)}}
            if result is None:
                result = await _daily_by_hakoniwa(lis, recs, prev_daily_ids)
                if ytm and fast:
                    seen_ytm = {s["id"] for s in ytm if s.get("id")}
                    merged = ytm + [s for s in result["songs"] if s.get("id") not in seen_ytm]
                    result["songs"] = merged[:music_foryou.DAILY_COUNT]
        finally:
            if recs["online"] is not None:
                await recs["online"].aclose()
        async with state.pool.acquire() as conn:
            # 这一份会存进库里、一整天每次打开都给同一批：记一批就够，批次号跟着歌一起存
            songs = await _log_batch(conn, owner, result["songs"], surface="foryou_daily")
            return await music_foryou.save_daily(conn, owner, today(), songs, result["offer"]["line"], result["usage"])

    async def _daily_by_hakoniwa(lis: dict[str, Any], recs: dict[str, Any], prev_daily_ids: set[str]) -> dict[str, Any]:
        """YTM 取不到时：箱庭自己从各家候选里挑（fast 直接排，不然让模型挑并写一句题记）。"""
        async with _music_client(conf) as c:
            library = music_history.library_signal(*await c.play_counts())
            elsewhere = await _music_elsewhere(conf, lis["plays"])
            if fast:
                pool = await music_picks.pool_for(
                    c, lis["taste"], library, {a["id"] for a in lis["avoided"]} | prev_daily_ids, lis["heard"], random.Random(),
                    elsewhere=elsewhere, plays=lis["plays"], avoided=lis["avoided"],
                    limit=music_foryou.DAILY_POOL, recent=lis["recent"], bypass_cache=again, diverse=True,
                    local_now=now(), moments=lis["moments"], **recs,
                )
                if not pool:
                    raise music_picks.PickError("这会儿曲库和在线推荐都没有可用曲目")
                songs, line = music_radio.fast_daily(pool, now(), recs["style"])
                result = {"songs": songs, "offer": {"line": line}, "usage": {"mode": "fast", "candidates": len(pool)}}
            else:
                result = await music_picks.propose(
                    await state.brain.config(), c, taste=lis["taste"], library=library, recent=lis["recent"], now_playing=None, about_user=lis["about_user"],
                    avoid={a["id"] for a in lis["avoided"]} | prev_daily_ids, heard=lis["heard"], local_now=now(), avoided=lis["avoided"],
                    rejected=[{"title": x.get("title", ""), "artist": x.get("artist", "")} for x in (have or {}).get("songs", [])[:10]] if again else [],
                    elsewhere=elsewhere, transport=getattr(state, "llm_transport", None), plays=lis["plays"],
                    count=music_foryou.DAILY_COUNT, limit=music_foryou.DAILY_POOL, daily=True, interactive=True,
                    moments=lis["moments"], **recs)
        return result

    state.music_foryou_busy = asyncio.create_task(make())
    try:
        out = await asyncio.shield(state.music_foryou_busy)
    except music_picks.PickError as exc:
        await audit(who, "music_foryou_daily", {"again": again, "fast": fast}, {"error": str(exc)[:200]}, ok=False)
        return _json(200, {"daily": have, "reason": str(exc)[:200]})
    await audit(who, "music_foryou_daily", {"again": again, "fast": fast}, {"songs": len(out["songs"]), "line": out["line"]})
    return _json(200, {"daily": out})


def _song_brief(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {k: str(raw.get(k) or "")[:200] for k in ("title", "artist", "album")}
    sid = str(raw.get("id") or "")
    if sid and music.SONG_ID_RE.match(sid) and ".." not in sid:
        out["id"] = sid
    return out if (out.get("id") or out.get("title")) else None


async def _load_radio_env(owner: str, conf: music.Conf) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    lis = await _music_listening(owner)
    elsewhere = await _music_elsewhere(conf, lis["plays"])
    recs = await _music_rec_inputs(owner, conf)
    async with _music_client(conf) as c:
        library = music_history.library_signal(*await c.play_counts())
        starred = await c.starred_songs()
    stations = music_radio.build_stations(lis["taste"], library, starred, lis["recent"], now(), elsewhere)
    return lis, elsewhere, recs, stations, library


@api("read", owner_only=True)
async def api_music_radio_stations(request: Request, who: Principal) -> Response:
    """获取私人电台 + 按真实曲库口味自动生成的主题混音电台。"""
    conf = await _music_conf()
    if not conf.ready:
        return _json(200, {"configured": False, "stations": [], "style": music_recs.DEFAULT_STYLE, "styles": []})
    owner = music_owner(who)
    lis, elsewhere, recs, stations, _ = await _load_radio_env(owner, conf)
    if recs["online"] is not None:
        await recs["online"].aclose()
    return _json(200, {
        "configured": True,
        "style": recs["style"],
        "styles": [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in music_recs.STYLES.items()],
        "stations": [{k: s[k] for k in ("id", "title", "kind", "tag", "style", "covers") if k in s} for s in stations],
    })


@api("write", owner_only=True, audit_writes=False)
async def api_music_radio_next(request: Request, who: Principal) -> Response:
    """统一无限流电台供歌：启动、后台续流、切熟悉↔探索重排、单曲起电台、换一批。"""
    b = await _body(request)
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    owner = music_owner(who)
    return await _radio_batch(b, owner, conf)


async def _radio_batch(b: dict[str, Any], owner: str, conf: music.Conf, *, rejected: dict[str, Any] | None = None) -> Response:
    """常规续流和反馈换批共用近期记录、排除清单与去重。"""
    surface = "radio_feedback" if rejected else "radio"
    station_id = str(b.get("station") or "personal").strip()[:120] or "personal"
    req_style = str(b.get("style") or "").strip() or None
    if req_style and req_style not in music_recs.STYLES:
        req_style = None
    count = music_radio.REFILL_BATCH if rejected else max(4, min(30, int(b.get("count") or music_radio.DEFAULT_BATCH)))
    refresh = bool(rejected or b.get("refresh"))
    bypass_cache = bool(b.get("bypass_cache")) or refresh
    queue_ids = [x for x in (b.get("exclude") if isinstance(b.get("exclude"), list) else [])[:2000] if isinstance(x, str) and music.SONG_ID_RE.match(x)]
    exclude = set(queue_ids)
    exclude_songs = [x for x in (_song_brief(i) for i in (b.get("exclude_songs") or [])[:200]) if x]
    now_playing = _song_brief(b.get("now"))
    seed_song = _song_brief(b.get("seed"))
    prompt_spec = b.get("prompt_spec") if isinstance(b.get("prompt_spec"), dict) else None
    sess_liked = [x for x in (_song_brief(i) for i in (b.get("session_liked") or [])[:12]) if x]
    sess_skipped = [x for x in (_song_brief(i) for i in (b.get("session_skipped") or [])[:20]) if x]

    lis, elsewhere, recs, stations, library = await _load_radio_env(owner, conf)
    try:
        if rejected:
            # 旧客户端会把被否掉的歌追加在 exclude 末尾。排除清单不能用于推断正向种子。
            exclude.add(rejected["id"])
            exclude_songs.append(rejected)
            if not any(s.get("id") == rejected["id"] for s in sess_skipped):
                sess_skipped.append(rejected)
            now_playing = _song_brief(b.get("anchor"))
        # 无论是否 refresh/续流，都始终排除近 12 小时听过的歌，避免同几首曲库歌反复回流
        avoid = exclude | {a["id"] for a in lis["avoided"]} | lis["recent_ids"]
        async with _music_client(conf) as c:
            res = await music_radio.next_batch(
                c,
                station_id=station_id,
                stations=stations,
                taste=lis["taste"],
                library=library,
                plays=lis["plays"],
                recent=lis["recent"],
                avoid=avoid,
                heard=lis["heard"],
                avoided=lis["avoided"],
                local_now=now(),
                style=req_style or recs["style"],
                elsewhere=elsewhere,
                online=recs["online"],
                lookup=recs["lookup"],
                weights=recs["weights"],
                now_playing=now_playing,
                seed_song=seed_song,
                prompt_spec=prompt_spec,
                session_liked=sess_liked,
                session_skipped=sess_skipped,
                exclude_songs=exclude_songs,
                count=count,
                bypass_cache=bypass_cache,
                pool=state.pool,
                db_path=getattr(state.settings, "navidrome_db", "") or "",
                db_user=conf.user,
                moments=lis["moments"],
                queue_ids=queue_ids,
                feedback=bool(rejected),
            )
    finally:
        if recs["online"] is not None:
            await recs["online"].aclose()
    async with state.pool.acquire() as conn:
        res["songs"] = await _log_batch(conn, owner, res["songs"], surface=surface, station=station_id)
    batch = res["songs"][0]["recBatch"] if res["songs"] else "-"
    log.info("music batch=%s surface=%s station=%s source=%s fallback=%s count=%d",
             batch, surface, station_id.split(":", 1)[0], res["source"], res.get("fallback") or "-", len(res["songs"]))
    return _json(200, {"ok": True, **res} if rejected else res)


@api("write", owner_only=True)
async def api_music_radio_feedback(request: Request, who: Principal) -> Response:
    """电台即时反馈（不喜欢/跳过此类）：写入少放列表 + 同步回平台 + 立刻返回重排后的后续曲目。"""
    b = await _body(request)
    song = _song_brief(b.get("song"))
    if not song or not song.get("id"):
        raise ValueError("缺少歌曲编号")
    owner = music_owner(who)
    action = str(b.get("action") or "dislike").strip()
    if action == "dislike":
        async with state.pool.acquire() as conn:
            await music_history.avoid_set(conn, owner, song["id"], song.get("title") or "", song.get("artist") or "", True)
        if (oc := await _online_client()) is not None:
            music_feedback.spawn(music_feedback.avoid_on_platform(oc, song["id"], pool=state.pool, song=song))
        await audit(who, "music_radio_dislike", {"song": song["title"], "artist": song["artist"]}, {"ok": True})

    if b.get("feedback_only"):
        return _json(200, {"ok": True, "songs": []})
    conf = await _music_conf()
    if not conf.ready:
        return _json(200, {"ok": True, "songs": []})
    return await _radio_batch(b, owner, conf, rejected=song)


@api("write", owner_only=True)
async def api_music_radio_tune(request: Request, who: Principal) -> Response:
    """自然语言一句定调电台：把一句话翻译成结构化电台配方，并立即用毫秒级电台引擎出首屏 15 首。"""
    b = await _body(request)
    prompt = " ".join(str(b.get("prompt") or "").split())[:120]
    if not prompt:
        raise ValueError("说说想听什么氛围或风格吧")
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    owner = music_owner(who)
    lis, elsewhere, recs, stations, library = await _load_radio_env(owner, conf)
    taste_artists = [a["artist"] for a in (lis["taste"].get("top_artists") or [])[:8] if a.get("artist")]
    try:
        spec = await music_radio.tune_prompt(
            await state.brain.config(), prompt, taste_artists=taste_artists,
            transport=getattr(state, "llm_transport", None),
        )
        sid = f"prompt:{prompt[:40]}"
        async with _music_client(conf) as c:
            res = await music_radio.next_batch(
                c,
                station_id=sid,
                stations=stations,
                taste=lis["taste"],
                library=library,
                plays=lis["plays"],
                recent=lis["recent"],
                avoid={a["id"] for a in lis["avoided"]},
                heard=lis["heard"],
                avoided=lis["avoided"],
                local_now=now(),
                style=spec["style"],
                elsewhere=elsewhere,
                online=recs["online"],
                lookup=recs["lookup"],
                weights=recs["weights"],
                prompt_spec=spec,
                count=music_radio.DEFAULT_BATCH,
                bypass_cache=True,
                pool=state.pool,
                db_path=getattr(state.settings, "navidrome_db", "") or "",
                db_user=conf.user,
                moments=lis["moments"],
            )
    finally:
        if recs["online"] is not None:
            await recs["online"].aclose()
    await audit(who, "music_radio_tune", {"prompt": prompt}, {"title": spec["title"], "songs": len(res["songs"])})
    return _json(200, res | {"prompt_spec": spec})


def _lore_online() -> bool:
    """查背景资料要联网。测试里音乐网关是假的（music_transport 有值）而没给 lore_transport 时不联网。"""
    return getattr(state, "lore_transport", None) is not None or getattr(state, "music_transport", None) is None


@api("write", owner_only=True)
async def api_music_say(request: Request, who: Principal) -> Response:
    """听歌时她开口：2026-12-01 用户决定关闭主动听歌小提案（skips / song 直接返回关闭）；仅保留用户主动点的「说说这首」（about）。"""
    b = await _body(request)
    trigger, sid = b.get("trigger"), str(b.get("song_id") or "")
    if trigger not in ("skips", "song", "about") or not music.SONG_ID_RE.match(sid) or ".." in sid:
        raise ValueError("时机或歌曲编号不对")
    if trigger != "about":
        return _json(200, {"offer": None, "reason": "听歌小提案已关闭"})
    conf = await _music_conf()
    is_online = music.is_online_id(sid)
    if not conf.ready and not is_online:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    try:
        async with _maybe_music_client(conf) as c:
            if is_online:
                oc = await _online_client(conf)
                if oc is None:
                    return _json(409, {"error": "online_off", "detail": "在线音乐服务未连接"})
                try:
                    song = await music_media._online_song_meta(sid, oc)  # noqa: SLF001
                finally:
                    await oc.aclose()
            else:
                song = await c.song(sid)
            owner = music_owner(who)
            async with state.pool.acquire() as conn:
                kind, why, facts = await music_say.choose(conn, owner, trigger, sid, song, now())
                if not kind:
                    return _json(200, {"offer": None, "reason": why})
                if trigger != "about" and who.actor != owner:
                    quiet_why = await offers.quiet(conn, who.actor, kind, now())
                    if quiet_why:
                        return _json(200, {"offer": None, "reason": quiet_why})
                taste = await music_history.summary(conn, owner, now().tzinfo)
                recent = await music_history.recent(conn, owner, 12)
                about_user = await portrait.block(conn, state.sealer, daytalk.diary_date(now()))
            library = music_history.library_signal(*await c.play_counts()) if conf.ready else None
            try:
                lyrics = [ln["text"] for ln in (await _music_lyrics(conf, c, sid))["lines"] if ln.get("text")]
            except music.MusicError:
                lyrics = []
        # 这首歌的全貌：背景资料先查（查不到不影响开口）、他以前说过的话、她以前说过的话、听歌记录
        lore = None
        if kind != "music.skips" and song.get("title") and _lore_online():
            try:
                lore = await asyncio.wait_for(music_lore.lookup(state.pool, song["title"], song.get("artist") or "", song.get("album") or "",
                                                                transport=getattr(state, "lore_transport", None)), 30)
            except Exception:  # noqa: BLE001 联网查资料失败就当没有，她照样能说
                lore = None
        async with state.pool.acquire() as conn:
            song_context = music_talk.render(await music_talk.context(conn, state.sealer, owner, song | {"playing": True}, now().tzinfo,
                                                                      library_song=song, lyrics=[], lore=lore), now().tzinfo) if song else ""
        result = await music_say.say(await state.brain.config(), kind, taste=taste, library=library, recent=recent, song=song, lyrics=lyrics, facts=facts,
                                     about_user=about_user, local_now=now(), transport=getattr(state, "llm_transport", None), song_context=song_context,
                                     interactive=(trigger == "about"))
    except music_picks.PickError as exc:
        await audit(who, "music_say", {"trigger": trigger}, {"error": str(exc)[:200]}, ok=False)
        return _json(200, {"offer": None, "reason": str(exc)[:200]})
    if result["offer"] is None:
        await audit(who, "music_say", {"trigger": trigger, "kind": kind}, result["usage"] | {"line": ""})
        return _json(200, {"offer": None, "reason": "她觉得这会儿不用说"})
    await audit(who, "music_say", {"trigger": trigger, "kind": kind}, result["usage"] | {"line": result["offer"]["line"]})
    async with state.pool.acquire() as conn:
        shown = await offers.log(conn, who.actor, result["offer"], song_id=sid, usage=result["usage"])
    return _json(200, {"offer": shown})


# ---------- 听歌页的 MV（2026-11-16）：按歌去 YouTube 找 MV，网页嵌入放；找到的存着，放不了的换下一个 ----------

@api("read", owner_only=True)
async def api_music_mv(request: Request, who: Principal) -> Response:
    """这首歌的 MV。没找过的去搜一次（几秒）；入库服务连不上时只回存着的，available=false。"""
    sid = music.check_song_id(request.path_params["item_id"])
    conf = await _music_conf()
    is_online = music.is_online_id(sid)
    if not conf.ready and not is_online:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    online = _music_online(conf)
    try:
        if is_online:
            if sid.startswith("online:youtube:"):
                yt_id = sid.split(":", 2)[-1]
                if music_mv.VIDEO_RE.match(yt_id):
                    title, dur = "当前音视频", 0
                    if online is not None:
                        try:
                            meta = await music_media._online_song_meta(sid, online)  # noqa: SLF001
                            title = str(meta.get("title") or title)
                            dur = round(float(meta.get("duration") or 0))
                        except Exception:  # noqa: BLE001 元数据拿不到不影响直接播当前 YouTube 视频
                            pass
                    entry = {"id": yt_id, "title": title, "duration": dur}
                    return _json(200, {"video": entry, "candidates": [entry], "picked_by": "youtube", "searched": False, "available": True})
            song = await music_media._online_song_meta(sid, online)  # noqa: SLF001
        else:
            async with _music_client(conf) as c:
                song = await c.song(sid)
        owner = music_owner(who)
        try:
            out = await music_mv.find_with_pool(state.pool, online, owner, song)
        except music_picks.PickError as exc:
            async with state.pool.acquire() as conn:
                out = music_mv.public(await music_mv.get(conn, owner, sid)) | {"searched": False, "error": str(exc)}
    finally:
        if online:
            await online.aclose()
    return _json(200, out | {"available": online is not None and "error" not in out})


@api("write", owner_only=True)
async def api_music_mv_set(request: Request, who: Principal) -> Response:
    """用户换了一个（video_id 是候选里的一个）、说这首没有 MV（video_id 为 null），或网页报这个放不了（broken）。"""
    sid = music.check_song_id(request.path_params["item_id"])
    b = await _body(request)
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        if b.get("broken"):
            return _json(200, await music_mv.broken(conn, owner, sid, str(b["broken"])))
    if b.get("research"):                     # 「重新找」：不管存着的，现在去搜一次
        conf = await _music_conf()
        online = _music_online(conf) if (conf.ready or music.is_online_id(sid)) else None
        if online is None:
            return _json(409, {"error": "online_off", "detail": "入库服务没连上，找不了"})
        try:
            if music.is_online_id(sid):
                song = await music_media._online_song_meta(sid, online)  # noqa: SLF001
            else:
                async with _music_client(conf) as c:
                    song = await c.song(sid)
            return _json(200, await music_mv.find_with_pool(state.pool, online, owner, song, force=True))
        finally:
            await online.aclose()
    async with state.pool.acquire() as conn:
        vid = b.get("video_id")
        return _json(200, await music_mv.choose(conn, owner, sid, str(vid) if vid else None))


@api("read", owner_only=True)
async def api_music_mv_subs(request: Request, who: Principal) -> Response:
    """这支 MV 上传者做的字幕，整理成歌词的样子（原文 + 中文译文）。没有就 lines 为空，网页照常用曲库的歌词。"""
    vid = request.path_params["video_id"]
    sid = request.query_params.get("song") or ""

    async def hint() -> str | None:
        """原文是哪种语言：看曲库这首的歌词，没有就看歌名和歌手。"""
        conf = await _music_conf()
        is_online = music.is_online_id(sid)
        if not music.SONG_ID_RE.match(sid) or ".." in sid or (not conf.ready and not is_online):
            return None
        try:
            async with _maybe_music_client(conf) as c:
                if is_online:
                    oc = await _online_client(conf)
                    if oc is None:
                        return None
                    try:
                        song = await music_media._online_song_meta(sid, oc)  # noqa: SLF001
                    finally:
                        await oc.aclose()
                else:
                    song = await c.song(sid)
                try:
                    text = " ".join(ln.get("text") or "" for ln in (await _music_lyrics(conf, c, sid))["lines"])
                except music.MusicError:
                    text = ""
        except music.MusicError:
            return None
        return music_mv.guess_lang(text) or music_mv.guess_lang(f"{song.get('title') or ''} {song.get('artist') or ''}")

    custom = getattr(state, "mv_subs_fetch", None)

    async def fetch(v: str) -> dict:
        h = await hint()
        return await (custom(v, h) if custom else music_mv.fetch_subs(v, state.settings.music_online_proxy, h))

    return _json(200, await music_mv.subtitles_with_pool(state.pool, vid, fetch))


# ---------- 虹夏从库外带歌（2026-11-10，方案第 4 步）：每天一轮、最多 5 首，带什么她定，程序把关 ----------

def _music_online(conf: music.Conf) -> music_bring.Online | None:
    user = conf.user or getattr(state.settings, "navidrome_user", "") or "owner"
    return music_bring.Online.from_settings(state.settings, user, getattr(state, "online_transport", None))


def _music_library() -> music_bring.Library:
    return getattr(state, "music_library", None) or music_bring.Library.load(state.settings.navidrome_db)


async def _bring_run(who: Principal, day) -> None:
    """后台跑一轮：她写搜索词 → 搜 → 把关 → 她挑 → 提交下载。失败了把「今天跑过了」撤掉，下次还能试。"""
    online = None
    owner = music_owner(who)
    try:
        conf = await _music_conf()
        online = _music_online(conf)
        async with state.pool.acquire() as conn:
            left = await music_bring.left_today(conn, owner, day)
            known = {r["ref"] for r in await conn.fetch("SELECT ref FROM music_brought WHERE owner=$1", owner)}
            avoided = await music_history.avoid_list(conn, owner)
            taste = await music_history.summary(conn, owner, now().tzinfo)
            recent = await music_history.recent(conn, owner, 15)
            about_user = await portrait.block(conn, state.sealer, daytalk.diary_date(now()))
        async with _music_client(conf) as c:
            signal = music_history.library_signal(*await c.play_counts())
        lib = await asyncio.to_thread(_music_library)
        result = await music_bring.choose(await state.brain.config(), online, lib, known_refs=known, left=left, taste=taste, signal=signal,
                                          recent=recent, about_user=about_user, local_now=now(), transport=getattr(state, "llm_transport", None),
                                          avoided=avoided)
        done = []
        async with state.pool.acquire() as conn:
            for row in result["bring"]:
                done.append(await music_bring.submit(conn, online, owner, row, day))
            for row in result["ask"]:
                await music_bring._insert(conn, owner, row, "asked", day)
            await music_bring.set_setting(conn, "music.bring.line", result["line"], who.actor)
        await audit(who, "music_bring", {"searches": result["searches"], "candidates": result["candidates"]},
                    result["usage"] | {"submitted": [d for d in done], "asked": [r["title"] for r in result["ask"]], "line": result["line"]})
    except Exception as exc:  # noqa: BLE001  后台任务：出什么错都记下来，不让它悄悄没了
        log.warning("music bring failed: %s", exc)
        async with state.pool.acquire() as conn:
            await conn.execute("DELETE FROM settings WHERE key=$1", music_bring.LAST_RUN)
        await audit(who, "music_bring", {}, {"error": str(exc)[:200]}, ok=False)
    finally:
        if online:
            await online.aclose()


@api("write", owner_only=True)
async def api_music_bring(request: Request, who: Principal) -> Response:
    """网页在用户当天第一次听歌时来叫：今天还没跑过、开关开着、还有名额，就在后台跑一轮。"""
    day = now().date()
    conf = await _music_conf()
    if not conf.ready or _music_online(conf) is None:
        return _json(200, {"started": False, "reason": "入库服务没连上"})
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        if not await music_bring.enabled(conn):
            return _json(200, {"started": False, "reason": "带歌关着"})
        held_reason = await offers.held(conn, who.actor, "music.brought", now())
        if held_reason:
            return _json(200, {"started": False, "reason": held_reason})
        if await conn.fetchval("SELECT value FROM settings WHERE key=$1", music_bring.LAST_RUN) == day.isoformat():
            return _json(200, {"started": False, "reason": "今天带过了"})
        if await music_bring.left_today(conn, owner, day) <= 0:
            return _json(200, {"started": False, "reason": "今天已经带满了"})
        await music_bring.set_setting(conn, music_bring.LAST_RUN, day.isoformat(), who.actor)
    task = asyncio.create_task(_bring_run(who, day))
    state.bring_task = task                      # 留个引用，别被回收；测试里也好等它跑完
    return _json(200, {"started": True})


@api("read", owner_only=True)
async def api_music_brought(request: Request, who: Principal) -> Response:
    """她带的歌现在怎么样了：顺便看一眼入库任务，进了曲库的加进歌单。"""
    conf = await _music_conf()
    online = _music_online(conf) if conf.ready else None
    owner = music_owner(who)
    async with state.pool.acquire() as conn:
        if online and viewer.writes_allowed() and await conn.fetchval("SELECT 1 FROM music_brought WHERE owner=$1 AND status='submitted' LIMIT 1", owner):
            try:
                async with _music_client(conf) as c:
                    synced = await music_bring.sync(conn, online, c, owner)
                if synced:
                    music_match.forget()
            except (music_picks.PickError, music.MusicError):
                pass
        if online:
            await online.aclose()
        rows = await conn.fetch("""SELECT id, ref, title, artist, cover_of, why, basis, status, message, library_id, day FROM music_brought
                                   WHERE owner=$1 ORDER BY id DESC""", owner)
        # 2026-12-01 用户决定关闭听歌小提案：曲库页照常展示带歌列表，但不再主动发新歌提案提醒（news 恒为 False）
        return _json(200, {"on": await music_bring.enabled(conn), "available": online is not None, "left": await music_bring.left_today(conn, owner, now().date()),
                           "news": False, "ids": [r["library_id"] for r in rows if r["status"] == "in_library"],
                           "songs": [dict(r) | {"day": r["day"].isoformat()} for r in rows]})


@api("write", owner_only=True)
async def api_music_brought_announce(request: Request, who: Principal) -> Response:
    """2026-12-01 用户决定关闭听歌小提案，不再主动弹出带歌提案气泡。"""
    return _json(200, {"offer": None, "reason": "听歌小提案已关闭"})


@api("write", owner_only=True)
async def api_music_brought_act(request: Request, who: Principal) -> Response:
    """用户对她带的歌做的三件事：withdraw（不要这首，按曲库里的歌曲编号）、approve / skip（她问「要我下这首吗」的回答，按记录编号）。"""
    b = await _body(request)
    act = request.path_params["act"]
    if act not in ("withdraw", "approve", "skip"):
        raise ValueError("没有这个操作")
    conf = await _music_conf()
    online = _music_online(conf) if conf.ready else None
    if online is None:
        return _json(409, {"error": "music_off", "detail": "入库服务没连上"})
    owner = music_owner(who)
    try:
        async with state.pool.acquire() as conn:
            if act == "withdraw":
                async with _music_client(conf) as c:
                    out = await music_bring.withdraw(conn, online, c, owner, str(b.get("song_id") or ""))
                music_match.forget()
                await audit(who, "music_brought_withdraw", {"song_id": b.get("song_id")}, out)
                return _json(200, out)
            row = await conn.fetchrow("SELECT ref, title, artist, album, cover_of, duration, why FROM music_brought WHERE id=$1 AND owner=$2 AND status='asked'",
                                      int(b.get("id") or 0), owner)
            if not row:
                raise ValueError("没有这条要问的歌")
            if act == "skip":
                await conn.execute("UPDATE music_brought SET status='refused', updated_at=now() WHERE owner=$1 AND ref=$2", owner, row["ref"])
                return _json(200, {"ok": True, "status": "refused"})
            out = await music_bring.submit(conn, online, owner, dict(row), now().date(), user_requested=True)
            await audit(who, "music_brought_approve", {"ref": row["ref"]}, out)
            return _json(200, {"ok": out["status"] == "submitted"} | out)
    except music_picks.PickError as exc:
        return _json(502, {"error": "music", "detail": str(exc)[:200]})
    finally:
        await online.aclose()


@api("write", owner_only=True)
async def api_music_bring_switch(request: Request, who: Principal) -> Response:
    on = (await _body(request)).get("on") is True
    async with state.pool.acquire() as conn:
        await music_bring.set_setting(conn, music_bring.SWITCH, "on" if on else "off", who.actor)
    await audit(who, "music_bring_switch", {"on": on}, {"ok": True})
    return _json(200, {"on": on})


@api("read", owner_only=True)
async def api_music_autocontinue(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, {"on": await music_picks.enabled(conn)})


@api("write", owner_only=True)
async def api_music_autocontinue_set(request: Request, who: Principal) -> Response:
    on = (await _body(request)).get("on") is True
    async with state.pool.acquire() as conn:
        await music_picks.set_enabled(conn, on, who.actor)
    await audit(who, "music_autocontinue", {"on": on}, {"ok": True})
    return _json(200, {"on": on})


@api("read")
async def api_music_cover(request: Request, who: Principal) -> Response:
    item_id = request.path_params["item_id"]
    try:
        size = int(request.query_params.get("size") or 300)
    except ValueError:
        size = 300
    inm = request.headers.get("if-none-match") or ""
    # 热封面零 PG 零新建客户端直出 + ETag / 304
    try:
        hot = await music_media.read_hot_cover(item_id, size, settings=state.settings, if_none_match=inm)
    except music.MusicError:
        return RedirectResponse("/static/nijika/os_card_vinyl_deck.webp", status_code=302, headers={"Cache-Control": "private, max-age=60"})
    if hot is not None:
        data_hot, ctype_hot, etag_hot = hot
        hdrs = {"Cache-Control": "private, max-age=86400", "ETag": etag_hot}
        if data_hot is None:
            return Response(status_code=304, headers=hdrs)
        return Response(data_hot, media_type=ctype_hot, headers=hdrs)

    is_online = item_id.startswith("online:")
    conf = await _music_conf()
    if not conf.ready and not is_online:
        return Response(status_code=404)
    media_tr = getattr(state, "music_media_transport", None)
    ext_on = media_tr is not None or getattr(state, "music_transport", None) is None
    online = await _online_client(conf) if is_online else None
    async with _maybe_music_client(conf) as c:
        try:
            data, ctype = await music_media.resolve_cover(
                state.pool, c, item_id, size,
                settings=state.settings, online=online, media_transport=media_tr, external_enabled=ext_on,
            )
        except music.MusicError:   # 新入库还没封面：给默认唱片图，短缓存 60 秒以便网关备好后能及时刷新
            return RedirectResponse("/static/nijika/os_card_vinyl_deck.webp", status_code=302, headers={"Cache-Control": "private, max-age=60"})
        finally:
            if online:
                await online.aclose()
    etag = music_media.cover_etag(data)
    hdrs = {"Cache-Control": "private, max-age=86400", "ETag": etag}
    if inm and music_media.etag_matches(inm, etag):
        return Response(status_code=304, headers=hdrs)
    return Response(data, media_type=ctype, headers=hdrs)


class _MusicStreamingResponse(StreamingResponse):
    """Own the upstream lease even if sending headers fails before iteration."""

    def __init__(self, content, *, cleanup: Callable[[], Awaitable[None]], **kwargs):
        super().__init__(content, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope, receive, send):
        try:
            if scope["method"] == "HEAD":
                # A metadata probe owns the same lease but must never consume
                # the upstream song, even when the server discards body bytes.
                await send({"type": "http.response.start", "status": self.status_code,
                            "headers": self.raw_headers})
                await send({"type": "http.response.body", "body": b""})
                if self.background is not None:
                    await self.background()
            else:
                await super().__call__(scope, receive, send)
        finally:
            await self._cleanup()


_REDIRECT_AUDIO_MIME: dict[str, str] = {
    "flac": "audio/flac",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "aac": "audio/mp4",
    "alac": "audio/mp4",
    "mp4": "audio/mp4",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "aiff": "audio/aiff",
    "aif": "audio/aiff",
    "webm": "audio/webm",
}


async def _redirect_audio_headers(item_id: str, upstream_headers: httpx.Headers) -> dict[str, str]:
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    nd_db = getattr(state.settings, "navidrome_db", "") or ""
    info = await asyncio.to_thread(music.song_file_info, nd_db, item_id) if nd_db else None
    suffix = info.suffix.lower().lstrip(".") if info and info.suffix else ""
    if suffix:
        headers["X-Music-Suffix"] = suffix
        if mime := _REDIRECT_AUDIO_MIME.get(suffix):
            headers["Content-Type"] = mime
        return headers
    upstream_ct = upstream_headers.get("content-type", "").split(";")[0].strip().lower()
    if upstream_ct.startswith("audio/"):
        headers["Content-Type"] = upstream_ct
    return headers


async def _stream_local_song(conf: music.Conf, item_id: str, user_agent: str, range_header: str | None, *, head_only: bool = False) -> Response:
    c = _music_client(conf)
    r = None
    transferred = False

    async def cleanup() -> None:
        # The response may be cancelled while reading or before it is handed
        # to Starlette. Always return its upstream connection on either path.
        with anyio.CancelScope(shield=True):
            try:
                if r is not None:
                    await r.aclose()
            finally:
                await c.aclose()

    async def body():
        async for chunk in r.aiter_raw():
            yield chunk

    try:
        r = await c.stream(item_id, user_agent, range_header)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location", "").startswith(("https://", "http://127.0.0.1", "http://localhost")):
            redirect_headers = await _redirect_audio_headers(item_id, r.headers)
            return RedirectResponse(r.headers["location"], status_code=302, headers=redirect_headers)
        encoding = r.headers.get("content-encoding", "identity").strip().lower()
        if range_header and r.status_code == 416:
            # A past-end seek is not an outage. Only relay a valid length
            # for identity bytes; an encoded representation can differ.
            headers = {"Cache-Control": "no-store"}
            content_range = r.headers.get("content-range", "").strip()
            if encoding in ("", "identity") and re.fullmatch(r"bytes \*/[0-9]{1,20}", content_range, flags=re.IGNORECASE | re.ASCII):
                headers["Content-Range"] = content_range
            return Response(status_code=416, headers=headers)
        if r.status_code not in (200, 206) or not r.headers.get("content-type", "").startswith(("audio/", "application/octet-stream")):
            detail = ""
            # Error text is diagnostic only: never download a large/infinite
            # error page or decompress it before allowing the listener to retry.
            if encoding in ("", "identity"):
                try:
                    async with asyncio.timeout(1):
                        async for chunk in r.aiter_raw():
                            detail = chunk[:300].decode("utf-8", "replace")
                            break
                except (TimeoutError, httpx.HTTPError, httpx.StreamError):
                    pass
            return _json(502, {"error": "music", "detail": f"这首放不了（HTTP {r.status_code}）：{detail}"})
        if not head_only and encoding not in ("", "identity"):
            if encoding not in ("gzip", "x-gzip"):
                return _json(502, {"error": "music", "detail": "音源使用了不支持的传输压缩"})
            try:
                source = await music_encoding.identity_audio(r, lambda: c.stream(item_id, user_agent))
            except music_encoding.EncodingError as exc:
                return _json(exc.status, {"error": "music", "detail": str(exc)})
            return _PinnedMusicResponse(source, media_type=r.headers["content-type"],
                headers={"Cache-Control": "no-store", "ETag": source.etag})
        keep = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "content-encoding", "content-length", "content-range", "accept-ranges", "last-modified", "etag")}
        response = _MusicStreamingResponse(body(), status_code=r.status_code,
            headers=keep | {"Cache-Control": "no-store"}, cleanup=cleanup)
        transferred = True
        return response
    finally:
        if not transferred:
            await cleanup()


@api("read")
async def api_music_stream(request: Request, who: Principal) -> Response:
    """WebKit 按格式选用带索引的音源；音栖按 profile 选 MP4，缺版本先放原文件。"""
    item_id = request.path_params["item_id"]
    profile = request.query_params.get("profile")
    if profile is not None and profile not in ("ios", "ios-saver"):
        return _json(400, {"error": "profile", "detail": "profile 必须是 ios 或 ios-saver"})
    conf = await _music_conf()
    byte_range = request.headers.get("range")
    if music.is_online_id(item_id):
        oc = await _online_client(conf)
        if oc is None:
            return _json(409, {"error": "online_off", "detail": "在线音乐服务未连接"})
        try:
            response = await oc.stream_response(item_id, byte_range)
        finally:
            await oc.aclose()
    else:
        if not conf.ready:
            return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
        ua = request.headers.get("user-agent", "")
        if profile or music_remux.is_webkit(ua):
            cached = await _music_cached_stream(conf, item_id, profile)
            if cached is not None:
                return cached
        response = await _stream_local_song(conf, item_id, ua, byte_range, head_only=request.method == "HEAD")
    if profile and 200 <= response.status_code < 400:
        response.headers["X-Music-Variant"] = "original"
    return response


def _variant_cache(variant: str) -> music_remux.VariantCache:
    root = state.settings.music_webm_cache_dir
    if variant != "webm":
        root = f"{root}/{variant}"
    max_mb = getattr(state.settings, f"music_{variant}_cache_max_mb")
    caches = getattr(state, "music_variant_caches", None)
    if caches is None:
        caches = state.music_variant_caches = {}
    cache = caches.get(variant)
    if cache is None or cache.spec != (root, max_mb):
        cache = caches[variant] = music_remux.VariantCache(root, max_mb, variant)
    return cache


def _variant_applies(variant: str, suffix: str, bit_rate: int) -> bool:
    return bit_rate > music_remux.SAVER_THRESHOLD_KBPS if variant == "saver" else music_remux.is_ogg(suffix)


class _PinnedMusicResponse(FileResponse):
    """Use Starlette's Range handling against the exact validated open file."""

    def __init__(self, source: BinaryIO, *, media_type: str, headers: dict[str, str]):
        try:
            stat_result = os.fstat(source.fileno())
            generation = repr(music_remux.VariantCache._signature(stat_result)).encode()
            headers = dict(headers)
            headers.setdefault("ETag", '"' + hashlib.sha256(generation).hexdigest() + '"')
            super().__init__(source.name, media_type=media_type, headers=headers, stat_result=stat_result)
        except BaseException:
            source.close()
            raise
        self._source = anyio.wrap_file(source)

    @contextlib.asynccontextmanager
    async def _open_file(self):
        yield self._source

    async def __call__(self, scope, receive, send):
        # pathsend would reopen the mutable cache pathname outside this lease.
        scope = {**scope, "extensions": {key: value for key, value in scope.get("extensions", {}).items()
                                        if key != "http.response.pathsend"}}
        try:
            await super().__call__(scope, receive, send)
        finally:
            # HEAD, invalid Range and cancelled transfers must also release it.
            with anyio.CancelScope(shield=True):
                await self._source.aclose()


_flac_locks: WeakValueDictionary = WeakValueDictionary()


async def _indexed_flac(conf: music.Conf, song_id: str, size: int, *, source_version: str = "") -> Response | None:
    cache = _variant_cache("indexed")
    # 同曲并发 Range 共用一次转换，其他歌曲无需等待。
    async with _flac_locks.setdefault(cache.path(song_id, size, **({"source_version": source_version} if source_version else {})), asyncio.Lock()):
        hit = await asyncio.to_thread(cache.open, song_id, size, **({"source_version": source_version} if source_version else {}))
        path = cache.path(song_id, size, source_version=source_version)
        if hit and not await asyncio.to_thread(music_integrity_cache.ready, path, hit):
            hit.close()
            hit = None
            integrity = await asyncio.to_thread(music_integrity_cache.state, path)
            if integrity != "invalid":
                if integrity != "unrecoverable":
                    music_integrity_cache.schedule(path)
                return None
        if not hit:
            if await asyncio.to_thread(music_integrity_cache.state, path) == "unrecoverable":
                return None
            async with _music_client(conf) as client:
                r = await client.stream(song_id, music_audio.FETCH_UA)
                try:
                    if r.is_redirect:
                        return None  # 外部直链绑定浏览器 UA，仍由原代理转交
                    if r.status_code != 200:
                        raise music.MusicError("无法读取完整的无损音频")
                    encoding = r.headers.get("content-encoding", "identity").strip().lower()
                    if encoding not in ("", "identity"):
                        if encoding not in ("gzip", "x-gzip"):
                            return _json(502, {"error": "music", "detail": "音源使用了不支持的传输压缩"})
                        try:
                            decoded = await music_encoding.identity_audio(r, lambda: client.stream(song_id, music_audio.FETCH_UA))
                        except music_encoding.EncodingError as exc:
                            return _json(exc.status, {"error": "music", "detail": str(exc)})
                        try:
                            raw = io.BytesIO(await asyncio.to_thread(decoded.read, min(size + 1, music_encoding.MAX_BYTES + 1)))
                        finally:
                            decoded.close()
                    else:
                        raw = io.BytesIO()
                        async for chunk in r.aiter_bytes(chunk_size=music_encoding.CHUNK_BYTES):
                            if raw.tell() + len(chunk) > size:
                                raise music.MusicError("无损音频大小与曲库不一致")
                            raw.write(chunk)
                finally:
                    await r.aclose()
            if raw.getbuffer().nbytes != size:
                raise music.MusicError("无损音频下载不完整")
            if source_version and (await asyncio.to_thread(hashlib.sha1, raw.getbuffer())).hexdigest() != source_version:
                return None
            try:
                await asyncio.to_thread(cache.index_flac, song_id, size, raw, **({"source_version": source_version} if source_version else {}))
            except music_remux.RemuxError:
                return None
            signature = await asyncio.to_thread(music_integrity_cache._signature, path)
            try:
                validated = await music_integrity.validate(path)
                if not await music_integrity_cache.admit(path, validated):
                    return None
            except music_integrity.IntegrityBusy:
                return None
            except music_remux.RemuxError:
                if signature is not None:
                    await music_integrity_cache.reject(path, signature, repairable=False)
                return None
            hit = await asyncio.to_thread(cache.open, song_id, size, **({"source_version": source_version} if source_version else {}))
    if hit is None:
        return None
    if not await asyncio.to_thread(music_integrity_cache.ready, path, hit):
        hit.close()
        return None
    return _PinnedMusicResponse(hit, media_type="audio/mp4", headers={"Cache-Control": "no-store", "X-Music-Indexed": "1"})


async def _music_cached_stream(conf: music.Conf, song_id: str, profile: str | None) -> Response | None:
    # 本地曲库命中时无须额外调用 Subsonic。远端 getSong 仍能判断 Ogg，省流码率只取自本地曲库。
    music.check_id(song_id)
    nd_db = getattr(state.settings, "navidrome_db", "") or ""
    info = await asyncio.to_thread(music.song_file_info, nd_db, song_id, fresh=True)
    if info is None:
        try:
            async with _music_client(conf) as c:
                info = await c.song_file(song_id)
        except music.MusicError:
            return None
    if info is None:
        return None
    suffix, size, bit_rate = info.suffix, info.size, info.bit_rate
    async with _music_client(conf) as client:
        version = await client.source_revision(info)
    if version == "":
        return None
    source_version = version or ""
    if profile in (None, "ios") and suffix.lower().lstrip(".") == "flac" and 0 < size <= music_remux.MAX_VARIANT_BYTES:
        return await _indexed_flac(conf, song_id, size, **({"source_version": source_version} if source_version else {}))
    variants = {"ios": ("apple",), "ios-saver": ("saver", "apple"), None: ("webm",)}[profile]
    for variant in variants:
        if not _variant_applies(variant, suffix, bit_rate):
            continue
        cache = _variant_cache(variant)
        path = cache.path(song_id, size, source_version=source_version)
        hit = await asyncio.to_thread(cache.open, song_id, size, **({"source_version": source_version} if source_version else {}))
        if hit and variant != "webm" and not await asyncio.to_thread(music_integrity_cache.ready, path, hit):
            hit.close()
            music_integrity_cache.schedule(path)
            _boost_touch(song_id, variant)
            continue
        if hit:
            headers = {"Cache-Control": "no-store"}
            if profile:
                headers["X-Music-Variant"] = variant
            return _PinnedMusicResponse(hit, media_type=music_remux.VARIANT_MEDIA_TYPES[variant], headers=headers)
        if profile:
            _boost_touch(song_id, variant)
    return None


# 进程内的请求优先级，重启自然消失。所有版本保留优先级直到验收交回成功。
_variant_boost: dict[tuple[str, str], float] = {}
_BOOST_TTL = 6 * 3600


def _prune_boost(at: float) -> None:
    for key in [k for k, t in _variant_boost.items() if at - t > _BOOST_TTL]:
        del _variant_boost[key]


def _boost_touch(song_id: str, variant: str) -> None:
    at = time.monotonic()
    _prune_boost(at)
    _variant_boost[song_id, variant] = at


@api("write")
async def api_music_webm_need(request: Request, who: Principal) -> Response:
    """网页发现 Safari 估错了这首 Ogg 的时长，下批优先换 WebM。"""
    sid = str(request.path_params.get("item_id") or "").strip()
    if not sid or len(sid) > 96:
        return _json(400, {"error": "id"})
    _boost_touch(sid, "webm")
    return _json(200, {"ok": True, "id": sid})


def _missing_variants(f: music.SongFile, caches: dict[str, music_remux.VariantCache],
                      saver_all: bool, priority_saver_ids: set[str],
                      boosts: dict[tuple[str, str], float], revision_required: bool = False) -> list[str]:
    return [
        variant for variant, cache in caches.items()
        if _variant_applies(variant, f.suffix, f.bit_rate)
        and (variant != "saver" or saver_all or f.id in priority_saver_ids or (f.id, variant) in boosts)
        and (revision_required or not cache.has(f.id, f.size)
             or (variant != "webm" and not music_integrity_cache.ready(cache.path(f.id, f.size))))
    ]


def _pending_variants(files: list[music.SongFile], caches: dict[str, music_remux.VariantCache],
                      saver_all: bool, priority_saver_ids: set[str],
                      boosts: dict[tuple[str, str], float], revision_required: bool = False) -> list[tuple]:
    """One background scan avoids a thread handoff for every variant of every song."""
    todo = []
    for f in files:
        missing = _missing_variants(f, caches, saver_all, priority_saver_ids, boosts, revision_required)
        if missing:
            priority = max(boosts.get((f.id, variant), 0) for variant in missing)
            todo.append((priority, f, missing))
    return todo


def _pending_page(files: list[music.SongFile], caches: dict[str, music_remux.VariantCache],
                  saver_all: bool, priority_saver_ids: set[str], boosts: dict[tuple[str, str], float],
                  excluded: set[str], cursor: str, scan_limit: int, limit: int, revision_required: bool = False) -> tuple[list[tuple], dict]:
    """Bound expensive validation; use a stable key so play counts cannot restart a scan.

    Priority requests can jump behind the cursor. Reserve normal scan capacity so
    stale priority entries cannot starve the rest of the library. New/deleted IDs
    are safe: entries inserted before the cursor are visited on the next pass.
    """
    ordered = sorted(files, key=lambda f: f.id)
    offset = bisect_right([f.id for f in ordered], cursor)
    todo, checked = [], set()
    deadline = time.monotonic() + 2.0

    def check(f):
        if f.id in excluded or f.id in checked:
            return
        checked.add(f.id)
        missing = _missing_variants(f, caches, saver_all, priority_saver_ids, boosts, revision_required)
        if missing:
            todo.append((max(boosts.get((f.id, variant), 0) for variant in missing), f, missing))

    boosted = [(max(boosts.get((f.id, variant), 0) for variant in caches), f) for f in ordered]
    boosted = sorted((entry for entry in boosted if entry[0] and entry[1].id not in excluded),
                     key=lambda entry: -entry[0])
    for _, f in boosted[:min(scan_limit - 1, max(1, scan_limit // 4))]:
        check(f)
        if len(todo) >= limit or time.monotonic() >= deadline:
            break
    # Priority validation shares the page budget. Still allow one normal entry
    # after it expires so hot boosts cannot stall cursor progress indefinitely.
    normal_checked = False
    while offset < len(ordered) and len(checked) < scan_limit and len(todo) < limit:
        f = ordered[offset]
        check(f)
        offset += 1
        normal_checked = True
        if time.monotonic() >= deadline:
            break
    complete = offset == len(ordered)
    # When priority work fills the batch, retain the caller's original position.
    next_cursor = ordered[offset - 1].id if normal_checked else cursor
    return todo, {"cursor": "" if complete else next_cursor, "complete": complete,
                  "checked": len(checked), "position": offset, "total": len(ordered)}


@api("write")
async def api_music_webm_pending(request: Request, who: Principal) -> Response:
    """默认原样交给旧 WebM 脚本。新版显式请求 variants，每首歌只取一条下载链接。"""
    query = request.query_params
    # A worker may skip songs it already attempted in this pass. Keep this
    # ephemeral: unavailable sources must be retried on the next scan.
    excluded = set()
    if request.method == "POST":
        attempted = (await _body(request)).get("exclude", [])
        if not isinstance(attempted, list) or len(attempted) > music_remux.MAX_CONVERSION_EXCLUDES:
            return _json(400, {"error": "exclude"})
        for sid in attempted:
            if not isinstance(sid, str):
                return _json(400, {"error": "exclude"})
            try:
                music.check_id(sid)
            except music.MusicError:
                return _json(400, {"error": "exclude"})
        excluded = set(attempted)
    requested = query.get("variants")
    variants = tuple(dict.fromkeys(requested.split(","))) if requested is not None else ("webm",)
    if any(variant not in music_remux.VARIANT_MEDIA_TYPES for variant in variants):
        return _json(400, {"error": "variants", "detail": "variants 支持 webm、apple、saver"})
    try:
        limit = max(1, min(50, int(query.get("limit") or 20)))
    except ValueError:
        limit = 20
    scan_limit = None
    cursor = query.get("cursor", "")
    if "scan_limit" in query:
        try:
            scan_limit = int(query["scan_limit"])
            if not 1 <= scan_limit <= 128:
                raise ValueError
            if cursor:
                music.check_id(cursor)
        except (ValueError, music.MusicError):
            return _json(400, {"error": "scan", "detail": "扫描批量须为 1–128，游标须为曲库编号"})
    saver_all = query.get("saver_all") == "1"
    try:
        saver_priority = max(0, min(5000, int(query.get("saver_priority") or 0)))
    except ValueError:
        saver_priority = 0
    _prune_boost(time.monotonic())
    caches = {variant: _variant_cache(variant) for variant in variants}
    nd_db = getattr(state.settings, "navidrome_db", "") or ""
    files = await asyncio.to_thread(music.conversion_files, nd_db, include_saver="saver" in caches)
    conf = await _music_conf()
    if not files and conf.ready:
        # Migrated installs need not give Hakoniwa access to Navidrome's private
        # SQLite file. Use the same scoped library API as the music browser.
        try:
            async with asyncio.timeout(20):
                async with _music_client(conf) as client:
                    files = await client.conversion_files(include_saver="saver" in caches)
        except (TimeoutError, music.MusicError):
            return _json(503, {"error": "catalog_unavailable", "detail": "暂时读不到曲库转换清单"})
    priority_saver_ids: set[str] = set()
    if saver_priority > 0 and "saver" in caches:
        saver_candidates = [f for f in files if _variant_applies("saver", f.suffix, f.bit_rate)]
        starred_ids = {f.id for f in saver_candidates if f.starred}
        top_played = [f.id for f in saver_candidates if f.id not in starred_ids][:saver_priority]
        priority_saver_ids = starred_ids | set(top_played)
    scan = None
    # Version-aware installs always scan in bounded pages, including old callers.
    if scan_limit is None and music_revision.supported(conf.url):
        scan_limit = 128
    if scan_limit is not None:
        todo, scan = await asyncio.to_thread(
            _pending_page, files, caches, saver_all, priority_saver_ids, dict(_variant_boost),
            excluded, cursor, scan_limit, limit, music_revision.supported(conf.url))
    else:
        todo = await asyncio.to_thread(
            _pending_variants, files, caches, saver_all, priority_saver_ids, dict(_variant_boost), music_revision.supported(conf.url))
    # 同优先级保持曲库的播放次数顺序。
    todo.sort(key=lambda entry: -entry[0])
    songs = []
    if conf.ready and todo:
        async with _music_client(conf) as c:
            selected = [entry for entry in todo if entry[1].id not in excluded][:limit]
            revisions = await asyncio.gather(*(c.source_revision(f) for _, f, _ in selected))
            for (_, f, missing), version in zip(selected, revisions):
                if version == "":
                    continue
                if version is not None:
                    missing = [variant for variant in missing if not await asyncio.to_thread(
                        caches[variant].has, f.id, f.size, source_version=version)
                        or (variant != "webm" and not await asyncio.to_thread(music_integrity_cache.ready,
                            caches[variant].path(f.id, f.size, source_version=version)))]
                for variant in tuple(missing):
                    path = caches[variant].path(f.id, f.size, source_version=version or "")
                    if variant != "webm" and await asyncio.to_thread(
                            caches[variant].has, f.id, f.size, source_version=version or ""):
                        integrity = await asyncio.to_thread(music_integrity_cache.state, path)
                        if integrity in ("missing", "stale"):
                            music_integrity_cache.schedule(path)
                            missing.remove(variant)  # First inspect an older file; repair only proven failures.
                if not missing:
                    continue
                try:
                    r = await c.stream(f.id, music_remux.FETCH_UA)
                    loc = r.headers.get("location", "")
                    raw_audio = requested is not None and r.status_code in (200, 206) and r.headers.get(
                        "content-type", "").startswith(("audio/", "application/octet-stream"))
                    await r.aclose()
                except music.MusicError:
                    continue
                url = loc if loc.startswith("https://") else ""
                if raw_audio:
                    # 家里缓存命中时沿用歌词校准器的原音频接口。
                    url = f"/api/music/lyrics/align/{f.id}/audio"
                if url:
                    song = {"id": f.id, "size": f.size, "title": f.title, "url": url}
                    if version:
                        song["source_version"] = version
                    if requested is not None:
                        song["variants"] = missing
                    songs.append(song)
                await asyncio.sleep(0.1)                 # 别一下子要太多直链
    if viewer.writes_allowed():
        async with state.pool.acquire() as conn:
            progress = f"清单扫描 {scan['position']}/{scan['total']} 首" if scan else f"还剩 {len(todo)} 首"
            await heartbeat(conn, "music_webm", progress)
    result = {"ua": music_remux.FETCH_UA, "songs": songs, "left": None if scan else len(todo)}
    if scan is not None:
        result["scan"] = scan
    return _json(200, result)


@api("write")
async def api_music_webm_put(request: Request, who: Principal) -> Response:
    """按原始曲库元数据验收后，原子地放入对应版本的缓存。"""
    sid = request.path_params["item_id"]
    variant = request.query_params.get("variant", "webm")
    if variant not in music_remux.VARIANT_MEDIA_TYPES:
        return _json(400, {"error": "variant", "detail": "variant 支持 webm、apple、saver"})
    try:
        size = int(request.query_params.get("size") or 0)
    except ValueError:
        size = 0
    nd_db = getattr(state.settings, "navidrome_db", "") or ""
    f = await asyncio.to_thread(music.song_file_info, nd_db, sid, fresh=True)
    conf = None
    if f is None:
        conf = await _music_conf()
        if conf.ready:
            try:
                async with asyncio.timeout(5):
                    async with _music_client(conf) as client:
                        f = await client.song_file(sid)
            except (TimeoutError, music.MusicError):
                return _json(503, {"error": "catalog_unavailable", "detail": "暂时无法核实原始音频"})
    if f is None or not _variant_applies(variant, f.suffix, f.bit_rate):
        if variant == "webm":
            return _json(404, {"error": "not_ogg", "detail": "曲库里没有这首 Ogg 歌"})
        return _json(404, {"error": "not_applicable", "detail": "曲库里没有适用这个版本的歌曲"})
    if size <= 0 or size != f.size:
        return _json(409, {"error": "size", "detail": f"原文件大小对不上（交来的 {size}，曲库记的是 {f.size}）：曲库里的文件可能换过了"})
    conf = conf or await _music_conf()
    async with _music_client(conf) as client:
        version = await client.source_revision(f)
    if version == "":
        return _json(503, {"error": "source_unverified", "detail": "暂时无法核实音源版本"})
    if version and request.query_params.get("source_version") != version:
        return _json(409, {"error": "source_changed", "detail": "音源已更新，请重新领取转换任务"})
    cache = _variant_cache(variant)
    limit = min(music_remux.MAX_VARIANT_BYTES, cache.limit) if variant != "webm" else music_remux.MAX_VARIANT_BYTES
    too_big = {"error": "too_big", "detail": "文件太大"}
    if int(request.headers.get("content-length") or 0) > limit:
        return _json(413, too_big)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            return _json(413, too_big)
        body.extend(chunk)
    if variant == "webm":
        parse, allowed, error = music_remux.webm_info, ("A_OPUS", "A_VORBIS"), "bad_webm"
    elif variant == "saver":
        parse, allowed, error = music_remux.mp4_info, ("aac",), "bad_mp4"
    else:
        parse, allowed, error = music_remux.mp4_info, ("opus",) if f.suffix == "opus" else ("opus", "aac"), "bad_mp4"
    try:
        codec, dur_ms = await asyncio.to_thread(parse, body)
    except music_remux.RemuxError as exc:
        return _json(400, {"error": error, "detail": str(exc)})
    if codec not in allowed:
        return _json(400, {"error": error, "detail": f"音轨编码不对：{codec}"})
    validated = None
    if variant != "webm":
        try:
            await asyncio.to_thread(music_remux.mp4_check_start, body)
            validated = await music_integrity.validate(body)
        except (music_remux.RemuxProbeTimeout, music_integrity.IntegrityBusy):
            return _json(503, {"error": "validation_busy", "detail": "音频校验暂时繁忙，请稍后重试"})
        except music_remux.RemuxError as exc:
            return _json(400, {"error": error, "detail": str(exc)})
    duration = dur_ms / 1000
    expected_duration = f.duration
    if f.suffix in music_duration.SUPPORTED:
        conf = conf or await _music_conf()
        if conf.ready:
            async with _music_client(conf) as client:
                proven = await music_duration.verify(client, sid, f.suffix, f.size, **({"source_version": version} if version is not None else {}))
            if proven is not None:
                expected_duration = proven
    tol = max(2.0, expected_duration * 0.02)
    if expected_duration and abs(duration - expected_duration) > tol:
        return _json(400, {"error": "duration", "detail": f"时长对不上（文件里 {duration:.2f} 秒，音源时长 {expected_duration:.2f} 秒）"})
    if version:
        async with _music_client(conf) as client:
            if await client.source_revision(f) != version:
                return _json(409, {"error": "source_changed", "detail": "转换期间音源已更新，请重试"})
    path = await asyncio.to_thread(cache.put, sid, size, body, source_version=version or "")
    if validated is not None:
        try:
            if not await music_integrity_cache.admit(path, validated):
                return _json(503, {"error": "validation_busy", "detail": "缓存正在更新，请稍后重试"})
        except (music_integrity.IntegrityBusy, music_remux.RemuxError):
            return _json(503, {"error": "validation_busy", "detail": "音频验收暂时繁忙，请稍后重试"})
    _variant_boost.pop((sid, variant), None)
    return _json(200, {"ok": True, "id": sid, "duration": round(duration, 2)})


@api("read")
async def api_music_audio_stats(request: Request, who: Principal) -> Response:
    """独立跨端曲库音频听感底座的覆盖统计。"""
    del request, who
    conf = await _music_conf()
    db = getattr(state.settings, "navidrome_db", "") or ""
    catalog = await asyncio.to_thread(music_audio.library_catalog, db, conf.user) if db else []
    async with state.pool.acquire() as conn:
        out = await music_audio.stats(conn, total_library=len(catalog))
    return _json(200, out)


@api("read")
async def api_music_audio_similar(request: Request, who: Principal) -> Response:
    """按 512 维真实听感向量查询曲库相似曲目（箱庭前端与同机音乐网关 getSimilarSongs 共用）。"""
    del who
    sid = music.check_id(request.path_params["item_id"])
    try:
        limit = max(1, min(100, int(request.query_params.get("limit") or 25)))
    except ValueError:
        limit = 25
    hydrate = request.query_params.get("hydrate", "1") != "0"
    async with state.pool.acquire() as conn:
        rows = await music_audio.similar_songs(conn, sid, limit=limit)
    if not hydrate or not rows:
        return _json(200, {"song_id": sid, "songs": rows})
    conf = await _music_conf()
    db = getattr(state.settings, "navidrome_db", "") or ""
    ids = [r["id"] for r in rows]
    resolved = await asyncio.to_thread(music_recs.batch_library_songs, db, ids, conf.user) if db else {}
    missing = [i for i in ids if i not in resolved]
    if missing and conf.ready:
        async with _music_client(conf) as c:
            got = await asyncio.gather(*(c.song(i) for i in missing), return_exceptions=True)
        for mid, song in zip(missing, got):
            if isinstance(song, dict) and song.get("id"):
                resolved[mid] = song
    songs = []
    for r in rows:
        base = resolved.get(r["id"])
        songs.append((base | {"similarity": r.get("similarity"), "calm": r.get("calm"), "energy": r.get("energy"), "bpm": r.get("bpm")}) if base else r)
    return _json(200, {"song_id": sid, "songs": songs})


@api("write", audit_writes=False)
async def api_music_audio_pending(request: Request, who: Principal) -> Response:
    """外部音频分析器拉取下一批待建特征的曲库曲目（按红心与播放次数优先），附带 115 直链与绑定 UA。"""
    del who
    try:
        limit = max(1, min(30, int(request.query_params.get("limit") or 15)))
    except ValueError:
        limit = 15
    with_urls = request.query_params.get("urls", "1") != "0"
    conf = await _music_conf()
    db = getattr(state.settings, "navidrome_db", "") or ""
    catalog = await asyncio.to_thread(music_audio.library_catalog, db, conf.user) if db else []
    async with state.pool.acquire() as conn:
        res = await music_audio.pending_items(conn, catalog, limit=limit)
    songs: list[dict[str, Any]] = []
    if with_urls and conf.ready and res["items"]:
        async with _music_client(conf) as c:
            for item in res["items"]:
                loc = ""
                try:
                    r = await c.stream(item["id"], music_audio.FETCH_UA)
                    loc = r.headers.get("location", "")
                    await r.aclose()
                except music.MusicError:
                    loc = ""
                if loc.startswith(("https://", "http://")):
                    songs.append(item | {"url": loc})
                await asyncio.sleep(0.12)
    else:
        songs = list(res["items"])
    return _json(200, {"ua": music_audio.FETCH_UA, "total": res["total"], "done": res["done"], "left": res["left"], "songs": songs})


@api("write", audit_writes=False)
async def api_music_audio_put(request: Request, who: Principal) -> Response:
    """写入或更新单首曲库歌曲的 512 维听感向量、归一化声学特征与百科标签。"""
    del who
    sid = request.path_params["item_id"]
    b = await _body(request)
    try:
        async with state.pool.acquire() as conn:
            out = await music_audio.upsert(conn, sid, b)
    except (ValueError, music.MusicError) as exc:
        return _json(400, {"error": "invalid_audio_feature", "detail": str(exc)})
    return _json(200, out)




@api("write", owner_only=True, audit_writes=False)
async def api_music_recs_presented(request: Request, who: Principal) -> Response:
    """前端真实呈现推荐曲目行或起播推荐曲目时幂等回写 presented_at（绝不在推荐生成阶段调用）。"""
    b = await _body(request)
    items = b.get("items") if isinstance(b.get("items"), list) else []
    if not items and b.get("batch") and b.get("song_id"):
        items = [{"batch": b.get("batch"), "song_id": b.get("song_id")}]
    async with state.pool.acquire() as conn:
        marked = await music_recs.mark_presented(conn, music_owner(who), items)
    return _json(200, {"ok": True, "marked": marked})


def routes() -> list[Route]:
    return [
        Route("/api/music/sessions/{sid}", api_music_session, methods=["POST"]),
        Route("/api/music/sessions/{sid}/commands/{cid:int}", api_music_receipt, methods=["POST"]),
        Route("/api/music/handoff", api_music_handoff_get, methods=["GET"]),
        Route("/api/music/handoff", api_music_handoff_post, methods=["POST"]),
        Route("/api/music", api_music),
        Route("/api/music/config", api_music_config, methods=["POST"]),
        Route("/api/music/search", api_music_search),
        Route("/api/music/album/{item_id}", api_music_album),
        Route("/api/music/artist/{item_id}", api_music_artist),
        Route("/api/music/playlist/{item_id}", api_music_playlist),
        Route("/api/music/playlist/{item_id}", api_music_playlist_edit, methods=["POST"]),
        Route("/api/music/playlist/{item_id}", api_music_playlist_delete, methods=["DELETE"]),
        Route("/api/music/playlist/{item_id}/waits/{wait_id:int}/cancel", api_music_playlist_wait_cancel, methods=["POST"]),
        Route("/api/music/playlists", api_music_playlist_create, methods=["POST"]),
        Route("/api/music/albums", api_music_albums),
        Route("/api/music/history", api_music_history),
        Route("/api/music/foryou", api_music_foryou),
        Route("/api/music/foryou/daily", api_music_foryou_daily, methods=["POST"]),
        Route("/api/music/rec-style", api_music_rec_style, methods=["POST"]),
        Route("/api/music/radio/stations", api_music_radio_stations),
        Route("/api/music/radio/next", api_music_radio_next, methods=["POST"]),
        Route("/api/music/radio/feedback", api_music_radio_feedback, methods=["POST"]),
        Route("/api/music/radio/tune", api_music_radio_tune, methods=["POST"]),
        Route("/api/music/avoid", api_music_avoid),
        Route("/api/music/avoid", api_music_avoid_set, methods=["POST"]),
        Route("/api/music/moment", api_music_moment),
        Route("/api/music/moment", api_music_moment_set, methods=["POST"]),
        Route("/api/music/artists", api_music_artists),
        Route("/api/music/catalog", api_music_catalog),
        Route("/api/music/songs", api_music_songs),
        Route("/api/music/song/{song_id}", api_music_song),
        Route("/api/music/song/{song_id}/memory", api_music_song_memory),
        Route("/api/music/song/{song_id}/notes", api_music_song_note_add, methods=["POST"]),
        Route("/api/music/song/{song_id}/source-duration", api_music_source_duration),
        Route("/api/music/lyrics/align/pending", api_music_lyrics_align_pending),
        Route("/api/music/lyrics/align/{item_id}/audio", api_music_lyrics_align_audio),
        Route("/api/music/lyrics/align/{item_id}", api_music_lyrics_align_put, methods=["PUT"]),
        Route("/api/music/lyrics/{item_id}", api_music_lyrics),
        Route("/api/music/lyrics/{item_id}/offset", api_music_lyrics_offset, methods=["POST"]),
        Route("/api/music/lyrics/{item_id}/visibility", api_music_lyrics_visibility, methods=["POST"]),
        Route("/api/music/lyrics/{item_id}/candidates", api_music_lyrics_candidates),
        Route("/api/music/lyrics/{item_id}/candidates/check", api_music_lyrics_candidates_check, methods=["POST"]),
        Route("/api/music/lyrics/{item_id}/choose", api_music_lyrics_choose, methods=["POST"]),
        Route("/api/music/cover/{item_id}", api_music_cover),
        Route("/api/music/stream/{item_id}", api_music_stream),
        Route("/api/music/webm/pending", api_music_webm_pending, methods=["GET", "POST"]),
        Route("/api/music/webm/need/{item_id}", api_music_webm_need, methods=["POST"]),
        Route("/api/music/webm/{item_id}", api_music_webm_put, methods=["PUT"]),
        Route("/api/music/audio/stats", api_music_audio_stats),
        Route("/api/music/audio/pending", api_music_audio_pending),
        Route("/api/music/audio/similar/{item_id}", api_music_audio_similar),
        Route("/api/music/audio/{item_id}", api_music_audio_put, methods=["PUT"]),
        Route("/api/music/star/{item_id}", api_music_star, methods=["POST"]),
        Route("/api/music/scrobble/{item_id}", api_music_scrobble, methods=["POST"]),
        Route("/api/music/plays", api_music_play, methods=["POST"]),
        Route("/api/music/plays", api_music_plays),
        Route("/api/music/recs/presented", api_music_recs_presented, methods=["POST"]),
        Route("/api/music/taste", api_music_taste),
        Route("/api/music/continue", api_music_continue, methods=["POST"]),
        Route("/api/music/say", api_music_say, methods=["POST"]),
        Route("/api/music/mv/{item_id}", api_music_mv),
        Route("/api/music/mv-subs/{video_id}", api_music_mv_subs),
        Route("/api/music/mv/{item_id}", api_music_mv_set, methods=["POST"]),
        Route("/api/music/bring", api_music_bring, methods=["POST"]),
        Route("/api/music/bring/switch", api_music_bring_switch, methods=["POST"]),
        Route("/api/music/brought", api_music_brought),
        Route("/api/music/brought/announce", api_music_brought_announce, methods=["POST"]),
        Route("/api/music/brought/{act:str}", api_music_brought_act, methods=["POST"]),
        Route("/api/music/autocontinue", api_music_autocontinue),
        Route("/api/music/autocontinue", api_music_autocontinue_set, methods=["POST"]),
    ]
