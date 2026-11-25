"""音栖音乐库、MV、库外带歌与顺手提议的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import sys
import time
import uuid
from typing import Any, Awaitable, Callable

from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from . import (
    daytalk,
    goal_sync,
    music,
    music_control,
    music_feedback,
    music_foryou,
    music_history,
    music_lore,
    music_lyrics_check,
    music_match,
    music_media,
    music_mv,
    music_online,
    music_picks,
    music_recs,
    music_remux,
    music_say,
    music_talk,
    offers,
    portrait,
    say,
    space_control,
    viewer,
)
from .auth import Principal
from .brain import llm as butler_llm
from .db import heartbeat
from .http_core import _body, _json, api, audit, now, state, today

log = logging.getLogger("hakoniwa")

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


@api("write", owner_only=True, audit_writes=False)
async def api_space_session(request: Request, who: Principal) -> Response:
    """看图 / 放映厅心跳：上报 snapshot，取下一条待执行指令。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        commands = await space_control.heartbeat(
            conn, request.path_params['sid'], who.actor,
            b.get('surface') or '', b.get('state') or {}, b.get('enabled') is True,
        )
    return _json(200, {"commands": commands})


@api("write", owner_only=True)
async def api_space_receipt(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        ok = await space_control.acknowledge(
            conn, request.path_params['sid'], who.actor, request.path_params['cid'], b,
        )
    return _json(200, {"ok": ok})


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
            out["home"] = await c.home()
        settle_playlist_waits_soon(who.actor)    # 网上的歌入完库了就加进歌单（后台对，不让首页等）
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
    async with state.pool.acquire() as conn:
        has_wait = await conn.fetchval("SELECT 1 FROM music_playlist_waits WHERE owner=$1 AND playlist_id=$2 AND status='waiting' LIMIT 1", who.actor, pid)
    if has_wait:
        await _settle_playlist_waits(who.actor)
    async with state.pool.acquire() as conn:
        waiting = await music_online.playlist_waits(conn, who.actor, pid)
    async with _music_client(conf) as c:
        out = await c.playlist(pid)
    return _json(200, out | {"waiting": waiting})


async def _settle_playlist_waits(owner: str) -> int:
    """网上的歌入完库了没有：入完的加进它要去的歌单。入库服务、曲库连不上就这次不对，不报错（页面照样列着在等的）。"""
    try:
        async with state.pool.acquire() as conn:
            if not await conn.fetchval("SELECT 1 FROM music_playlist_waits WHERE owner=$1 AND status='waiting' LIMIT 1", owner):
                return 0
            conf = await _music_conf()
            oc = _online_client(conf) if conf.ready else None
            if oc is None:
                return 0
            async with _music_client(conf) as c:
                return await music_online.settle_playlist_waits(conn, oc, c, getattr(state.settings, "navidrome_db", "") or "", owner)
    except Exception as exc:  # noqa: BLE001  顺手对一遍，没对成下次再对；不能让打开歌单跟着报错
        log.info("playlist waits not settled: %s: %s", type(exc).__name__, exc)
        return 0


def settle_playlist_waits_soon(owner: str) -> None:
    """不让页面等：在后台对一遍（同一时间只跑一个）。听歌页首页、入库进度都会调。"""
    running = getattr(state, "playlist_wait_task", None)
    if running is not None and not running.done():
        return
    state.playlist_wait_task = asyncio.create_task(_settle_playlist_waits(owner))


@api("write", owner_only=True)
async def api_music_playlist_wait_cancel(request: Request, who: Principal) -> Response:
    """歌单里那首还在入库（或没入成）的：不加进来了。歌照样入库，只是不进这张歌单。"""
    pid = music.check_id(request.path_params["item_id"])
    async with state.pool.acquire() as conn:
        done = await music_online.cancel_playlist_wait(conn, who.actor, pid, int(request.path_params["wait_id"]))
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
        here = await music_history.plays_since(conn, who.actor, since)
    others = await asyncio.to_thread(music_history.other_device_plays, getattr(state.settings, "navidrome_db", "") or "", conf.user, since) if conf.user else None
    return _json(200, {"entries": music_history.merge_footprints(here, others), "other_devices": others is not None, "days": music_history.FOOTPRINT_DAYS})


@api("read", owner_only=True)
async def api_music_avoid(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, {"songs": await music_history.avoid_list(conn, who.actor)})


@api("write", owner_only=True)
async def api_music_avoid_set(request: Request, who: Principal) -> Response:
    """以后少放这首 / 取消。不动曲库，只影响助手接歌。"""
    b = await _body(request)
    sid = str(b.get("song_id") or "")
    if not music.SONG_ID_RE.match(sid) or ".." in sid:
        return _json(400, {"error": "bad_song", "detail": "歌曲编号不对"})
    on = bool(b.get("on", True))
    async with state.pool.acquire() as conn:
        await music_history.avoid_set(conn, who.actor, sid, str(b.get("title") or ""), str(b.get("artist") or ""), on)
    if on and sid.startswith("online:netease:") and (oc := _online_client()) is not None:
        music_feedback.spawn(music_feedback.avoid_on_platform(oc, sid))        # 网易云来源的歌：那边也标不喜欢
    return _json(200, {"ok": True, "on": on})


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
    if db:
        page = await asyncio.to_thread(music.library_songs, db, conf.user, offset, size, sort, seed)
        if page is not None:
            return _json(200, page)
    async with _music_client(conf) as c:
        return _json(200, await c.songs(offset, size, sort, seed))


PLAYLIST_NAME_MAX = 60
PLAYLIST_PROTECTED = ("助手带来的",)       # 她带歌要用的歌单：不让改名、不让删


def _is_protected_playlist(name: Any) -> str:
    s = str(name or "").strip()
    if s in PLAYLIST_PROTECTED:
        return "这张歌单是助手带歌用的，不能改动"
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
    """改一张歌单：{name} 改名；{add: [歌曲编号]} 加歌；{remove: {index, song_id}} 把第 index 首移出。"""
    b = await _body(request)
    pid = request.path_params["item_id"]
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    out: dict[str, Any] = {"ok": True}
    async with _music_client(conf) as c:
        current = (await c.playlist(pid))["playlist"]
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
    await audit(who, "music_playlist_edit", {"id": pid, "name": current.get("name"), "what": [k for k in ("name", "add", "remove") if b.get(k) is not None]},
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
        await conn.execute("UPDATE music_playlist_waits SET status='cancelled', updated_at=now() WHERE owner=$1 AND playlist_id=$2 AND status IN ('waiting','failed')",
                           who.actor, pid)
    await audit(who, "music_playlist_delete", {"id": pid, "name": current.get("name"), "songs": current.get("songCount")}, {"deleted": True})
    return _json(200, {"ok": True})


async def _lyrics_checker() -> music_lyrics_check.Checker | None:
    """歌词核对用的模型（music_lyrics_check.py）。模型没开就是 None：照原来的规则择优。"""
    async with state.pool.acquire() as conn:
        cfg = await butler_llm.load_config(conn, state.sealer)
    return music_lyrics_check.Checker(cfg, transport=getattr(state, "llm_transport", None)) if cfg.ready else None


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
    return dict(out) | {"cid": cid} if cid else out


def _online_client(conf: music.Conf | None = None) -> music_online.OnlineClient | None:
    user = (conf.user if conf else "") or getattr(state.settings, "navidrome_user", "") or "owner"
    return music_online.OnlineClient.from_settings(state.settings, user, getattr(state, "online_transport", None))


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
        # refresh=1：上次没找到的、以及退一档拿到的（带说明的）现在就重查。严格对上的不动。助手写上的词留着。
        return _json(200, await _music_lyrics(conf, c, sid, force=request.query_params.get("refresh") == "1", check=True))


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
    """「换一份歌词」里刚列出的那几份，让模型逐份说是不是这首歌的词、推荐哪份。只给建议，挑哪份还是他点（）。"""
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


@api("write")
async def api_music_star(request: Request, who: Principal) -> Response:
    b = await _body(request)
    sid = request.path_params["item_id"]
    on, kind = bool(b.get("on", True)), b.get("kind") if b.get("kind") in ("album", "artist") else "id"
    if music.is_online_id(sid):
        # 在线的歌：原平台有账号的（网易云、YouTube Music）在那边点赞，推荐跟着变；再送去入库，入完曲库里那首也点上红心
        conf = await _music_conf()
        oc = _online_client(conf)
        if oc is None:
            return _json(409, {"error": "online_off", "detail": "在线音乐服务未连接"})
        provider = sid.split(":", 2)[1]
        index = await music_online.library_index(sys.modules[__name__]) if on else None
        async with oc:
            if provider == "netease":
                await oc._call("POST", "/cloud-like", json={"id": sid.split(":", 2)[-1], "liked": on})
            elif provider == "youtube":
                try:
                    await oc._call("POST", "/ytm-like", json={"id": sid.split(":", 2)[-1], "liked": on}, timeout=15.0)
                except music_online.OnlineMusicError as exc:
                    detail = "先在云端发现页连接 YouTube Music，再收藏这首歌" if exc.status == 401 else (str(exc) or "YouTube Music 这会儿没收下，稍后再试")
                    return _json(409, {"error": "ytm_like_failed", "detail": detail})
            async with state.pool.acquire() as conn, _maybe_music_client(conf) as c:
                ingest = await music_feedback.like_ingest(conn, oc, c if conf.ready else None, who.actor, sid, on, title=str(b.get("title") or "")[:300],
                                                          artist=str(b.get("artist") or "")[:300], index=index, duration=b.get("duration"))
        if provider not in ("netease", "youtube") and ingest["state"] == "failed":      # 这个音源没有账号可点赞，入库又没送成：等于什么都没做
            return _json(409, {"error": "ingest_failed", "detail": "没能送去入库：" + ingest.get("detail", "")})
        music_match.forget()
        await audit(who, "music_star_online", {"song_id": sid, "on": on}, ingest)
        return _json(200, {"ok": True, "starred": on, "ingest": ingest})
    async def go(c: music.Client) -> dict[str, Any]:
        await c.star(sid, on, kind)
        music_match.forget()
        return {"ok": True, "starred": on}
    return await _music_call(request, go)


@api("write")
async def api_music_scrobble(request: Request, who: Principal) -> Response:
    sid = request.path_params["item_id"]
    if music.is_online_id(sid):
        if who.kind == "owner":      # 账号是本人的：只有本人在网页上听的才记过去
            await music_online.report_ytm_listen(_online_client() if sid.startswith("online:youtube:") else None, sid)
        return _json(200, {"ok": True})
    async def go(c: music.Client) -> dict[str, Any]:
        await c.scrobble(sid)
        if who.kind == "owner" and (oc := _online_client()) is not None:      # 曲库里的歌也让 YouTube Music 知道他听了（找得到同一首才记）
            try:
                music_feedback.spawn(music_feedback.library_listen(state.pool, oc, await c.song(sid)))
            except music.MusicError:
                await oc.aclose()
        return {"ok": True}
    return await _music_call(request, go)


@api("write", owner_only=True)
async def api_music_play(request: Request, who: Principal) -> Response:
    """浏览器在一次播放结束时报一条（放完、换歌、关页面），听完还是切掉由这里按秒数判。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        return _json(200, await music_history.record(conn, who.actor, b))


@api("read", owner_only=True)
async def api_music_plays(request: Request, who: Principal) -> Response:
    try:
        limit = int(request.query_params.get("limit") or 50)
    except ValueError:
        limit = 50
    async with state.pool.acquire() as conn:
        return _json(200, {"plays": await music_history.recent(conn, who.actor, limit)})


@api("read", owner_only=True)
async def api_music_taste(request: Request, who: Principal) -> Response:
    """口味摘要：箱庭里的听歌记录由程序算；曲库的播放次数（各端合计）单独一块，取不到就没有这块。"""
    async with state.pool.acquire() as conn:
        out = await music_history.summary(conn, who.actor, now().tzinfo)
    out["library"] = None
    conf = await _music_conf()
    async with state.pool.acquire() as conn:
        here30 = await music_history.plays_since(conn, who.actor, now() - _days(30))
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
    st 是调用方手里的运行状态（助手的工具那条路自己带一份），不给就用本进程的。"""
    st = st or state
    db = getattr(st.settings, "navidrome_db", "") or ""
    lookup = await asyncio.to_thread(music_recs.lookup_cached, db, music_online.local_library_rows, user=conf.user) if db else None
    async with st.pool.acquire() as conn:
        weights = music_recs.route_weights(await music_recs.route_stats(conn, owner))
        style = await music_recs.get_style(conn)          # 他在听歌页上选的推荐风格：熟悉 / 平衡 / 探索
    user = conf.user or getattr(st.settings, "navidrome_user", "") or "owner"
    online = music_online.OnlineClient.from_settings(st.settings, user, getattr(st, "online_transport", None))
    return {"online": online, "lookup": lookup, "weights": weights, "style": style}


@api("write", owner_only=True)
async def api_music_continue(request: Request, who: Principal) -> Response:
    """队列快放完时网页来要（后面不到两首）：备好材料让助手（模型）挑 5 首、说一句话，这里把关后只交回歌和那句话；
    网页端只会把歌加到队列最后。总开关关着就什么都不给；模型没接上或没挑成，这一次就不接。"""
    b = await _body(request)
    ids = lambda key: {x for x in (b.get(key) if isinstance(b.get(key), list) else [])[:2000] if isinstance(x, str) and music.SONG_ID_RE.match(x)}
    words = lambda d: {k: str(d.get(k) or "")[:200] for k in ("title", "artist")} if isinstance(d, dict) else None
    rejected = [w for w in (words(x) for x in (b.get("rejected") if isinstance(b.get("rejected"), list) else [])[:10]) if w]
    playing = words(b.get("now"))
    if playing and music.SONG_ID_RE.match(str(b["now"].get("id") or "")):
        playing["id"] = str(b["now"]["id"])       # 正在放的这首的编号：按它向平台要电台
    direction = str(b.get("direction") or "").strip()[:offers.ARG_MAX]    # 用户点了她给的「换个方向」选项
    ahead = [w for w in (words(x) for x in (b.get("ahead") if isinstance(b.get("ahead"), list) else [])[:3]) if w and w["title"]]    # 后面还排着的
    start = bool(b.get("start"))          # 还没放歌，用户点了「让助手挑着放」：是他自己要的，不看「播完接着放」那个开关
    async with state.pool.acquire() as conn:
        if not start and not await music_picks.enabled(conn):
            return _json(200, {"on": False, "songs": [], "offer": None})
        avoided = await music_history.avoid_list(conn, who.actor)
        here30 = await music_history.plays_since(conn, who.actor, now() - _days(30))
        taste = await music_history.summary(conn, who.actor, now().tzinfo)
        heard = await music_history.song_ids(conn, who.actor)
        recent_ids = await music_history.song_ids(conn, who.actor, hours=12)
        recent = await music_history.recent(conn, who.actor, 15)
        about_user = await portrait.block(conn, state.sealer, daytalk.diary_date(now()))
        liked = await music_talk.notes_block(conn, state.sealer, who.actor, now().tzinfo)     # 他对哪些歌说过什么：挑歌时也看
        about_user = "\n\n".join(x for x in (about_user, liked) if x)
    conf = await _music_conf()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    elsewhere = await _music_elsewhere(conf, here30)
    recs = await _music_rec_inputs(who.actor, conf)
    try:
        async with _music_client(conf) as c:
            library = music_history.library_signal(*await c.play_counts())
            result = await music_picks.propose(
                await state.brain.config(), c, taste=taste, library=library, recent=recent, now_playing=playing, about_user=about_user,
                avoid=ids("queue") | ids("exclude") | recent_ids | {a["id"] for a in avoided}, heard=heard, rejected=rejected, local_now=now(),
                direction=direction, ahead=ahead, start=start, avoided=avoided, elsewhere=elsewhere,
                transport=getattr(state, "llm_transport", None), plays=here30, interactive=True, **recs)
    except music_picks.PickError as exc:
        await audit(who, "music_continue", {"queue": len(ids("queue")), "repick": bool(rejected)}, {"error": str(exc)[:200]}, ok=False)
        return _json(200, {"on": True, "songs": [], "offer": None, "reason": str(exc)[:200]})
    finally:
        if recs["online"] is not None:
            await recs["online"].aclose()
    await audit(who, "music_continue", {"queue": len(ids("queue")), "repick": bool(rejected), "direction": direction},
                result["usage"] | {"songs": [f"{x['title']} / {x['artist']}" for x in result["songs"]], "line": result["offer"]["line"],
                                   "routes": sorted({r for x in result["songs"] for r in x.get("routes") or []}), "style": recs["style"]})
    async with state.pool.acquire() as conn:
        shown = await offers.log(conn, who.actor, result["offer"], usage=result["usage"])
        await music_recs.log_picks(conn, who.actor, str(uuid.uuid4()), result["songs"])
    return _json(200, {"on": True, "songs": result["songs"], "offer": shown})


async def _music_listening(owner: str) -> dict[str, Any]:
    """推荐要看的听歌记录：口味摘要、听过的、最近放的、少放的、她对他的理解。给「为你」的两个接口用。"""
    async with state.pool.acquire() as conn:
        avoided = await music_history.avoid_list(conn, owner)
        liked = await music_talk.notes_block(conn, state.sealer, owner, now().tzinfo)
        about = await portrait.block(conn, state.sealer, daytalk.diary_date(now()))
        return {"avoided": avoided, "plays": await music_history.plays_since(conn, owner, now() - _days(30)),
                "taste": await music_history.summary(conn, owner, now().tzinfo), "heard": await music_history.song_ids(conn, owner),
                "recent_ids": await music_history.song_ids(conn, owner, hours=12), "recent": await music_history.recent(conn, owner, 15),
                "about_user": "\n\n".join(x for x in (about, liked) if x)}


@api("read", owner_only=True)
async def api_music_foryou(request: Request, who: Principal) -> Response:
    """听歌页的「为你」：今日一批（她挑的，按天一份，当天还没挑就是 null，页面再来要）和新发现（各家推荐里他没听过的，程序合的）。"""
    async with state.pool.acquire() as conn:
        daily = await music_foryou.daily(conn, today())
        style = await music_recs.get_style(conn)
    fresh = music_foryou.fresh_cached(who.actor, style)
    conf = await _music_conf()
    if fresh is None and conf.ready:
        lis = await _music_listening(who.actor)
        recs = await _music_rec_inputs(who.actor, conf)
        try:
            async with _music_client(conf) as c:
                library = music_history.library_signal(*await c.play_counts())
                pool = await music_picks.pool_for(c, lis["taste"], library, lis["recent_ids"] | {a["id"] for a in lis["avoided"]}, lis["heard"], random.Random(),
                                                  elsewhere=await _music_elsewhere(conf, lis["plays"]), plays=lis["plays"], avoided=lis["avoided"],
                                                  limit=music_foryou.FRESH_POOL, novel_share=1.0, recent=lis["recent"], **recs)
            fresh = music_foryou.fresh_from(who.actor, pool, style)
        except music.MusicError:
            fresh = None
        finally:
            if recs["online"] is not None:
                await recs["online"].aclose()
    return _json(200, {"day": today().isoformat(), "daily": daily, "fresh": {"songs": fresh} if fresh is not None else None, "style": style,
                       "styles": [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in music_recs.STYLES.items()]})


@api("write", owner_only=True)
async def api_music_rec_style(request: Request, who: Principal) -> Response:
    """切推荐风格：熟悉 / 平衡 / 探索。之后她接的歌、让她挑着放、新发现都按这个来；今天已经挑好的那一批不动，点「换一批」才重挑。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        style = await music_recs.set_style(conn, str(b.get("style") or ""), who.actor)
    await audit(who, "music_rec_style", {"style": style}, {"style": style})
    return _json(200, {"ok": True, "style": style})


@api("write", owner_only=True)
async def api_music_foryou_daily(request: Request, who: Principal) -> Response:
    """让她挑今天这一批。当天已经有了（不论记在哪台设备名下）就直接给；again=true 是他点了「换一批」，重挑并盖掉。"""
    b = await _body(request)
    again = bool(b.get("again"))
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
        lis = await _music_listening(who.actor)
        recs = await _music_rec_inputs(who.actor, conf)
        try:
            async with _music_client(conf) as c:
                library = music_history.library_signal(*await c.play_counts())
                result = await music_picks.propose(
                    await state.brain.config(), c, taste=lis["taste"], library=library, recent=lis["recent"], now_playing=None, about_user=lis["about_user"],
                    avoid={a["id"] for a in lis["avoided"]}, heard=lis["heard"], local_now=now(), avoided=lis["avoided"],
                    rejected=[{"title": x.get("title", ""), "artist": x.get("artist", "")} for x in (have or {}).get("songs", [])[:10]] if again else [],
                    elsewhere=await _music_elsewhere(conf, lis["plays"]), transport=getattr(state, "llm_transport", None), plays=lis["plays"],
                    count=music_foryou.DAILY_COUNT, limit=music_foryou.DAILY_POOL, daily=True, interactive=True, **recs)
        finally:
            if recs["online"] is not None:
                await recs["online"].aclose()
        async with state.pool.acquire() as conn:
            return await music_foryou.save_daily(conn, who.actor, today(), result["songs"], result["offer"]["line"], result["usage"])

    state.music_foryou_busy = asyncio.create_task(make())
    try:
        out = await asyncio.shield(state.music_foryou_busy)
    except music_picks.PickError as exc:
        await audit(who, "music_foryou_daily", {"again": again}, {"error": str(exc)[:200]}, ok=False)
        return _json(200, {"daily": have, "reason": str(exc)[:200]})
    await audit(who, "music_foryou_daily", {"again": again}, {"songs": len(out["songs"]), "line": out["line"]})
    return _json(200, {"daily": out})


def _lore_online() -> bool:
    """查背景资料要联网。测试里音乐网关是假的（music_transport 有值）而没给 lore_transport 时不联网。"""
    return getattr(state, "lore_transport", None) is not None or getattr(state, "music_transport", None) is None


@api("write", owner_only=True)
async def api_music_say(request: Request, who: Principal) -> Response:
    """听歌时她开口：连切三首（skips）、一首歌放了一会儿（song：这周听了很多次，或第一次放）、用户点了「说说这首」（about）。
    时机不成立、这一类该闭嘴时不调模型；说什么、给什么选项由模型定，这里把关后记一条提议。"""
    b = await _body(request)
    trigger, sid = b.get("trigger"), str(b.get("song_id") or "")
    if trigger not in ("skips", "song", "about") or not music.SONG_ID_RE.match(sid) or ".." in sid:
        raise ValueError("时机或歌曲编号不对")
    conf = await _music_conf()
    is_online = music.is_online_id(sid)
    if not conf.ready and not is_online:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    try:
        async with _maybe_music_client(conf) as c:
            if is_online:
                oc = _online_client(conf)
                if oc is None:
                    return _json(409, {"error": "online_off", "detail": "在线音乐服务未连接"})
                try:
                    song = await music_media._online_song_meta(sid, oc)  # noqa: SLF001
                finally:
                    await oc.aclose()
            else:
                song = await c.song(sid)
            async with state.pool.acquire() as conn:
                kind, why, facts = await music_say.choose(conn, who.actor, trigger, sid, song, now())
                if not kind:
                    return _json(200, {"offer": None, "reason": why})
                taste = await music_history.summary(conn, who.actor, now().tzinfo)
                recent = await music_history.recent(conn, who.actor, 12)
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
            song_context = music_talk.render(await music_talk.context(conn, state.sealer, who.actor, song | {"playing": True}, now().tzinfo,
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
        try:
            out = await music_mv.find_with_pool(state.pool, online, who.actor, song)
        except music_picks.PickError as exc:
            async with state.pool.acquire() as conn:
                out = music_mv.public(await music_mv.get(conn, who.actor, sid)) | {"searched": False, "error": str(exc)}
    finally:
        if online:
            await online.aclose()
    return _json(200, out | {"available": online is not None and "error" not in out})


@api("write", owner_only=True)
async def api_music_mv_set(request: Request, who: Principal) -> Response:
    """用户换了一个（video_id 是候选里的一个）、说这首没有 MV（video_id 为 null），或网页报这个放不了（broken）。"""
    sid = music.check_song_id(request.path_params["item_id"])
    b = await _body(request)
    async with state.pool.acquire() as conn:
        if b.get("broken"):
            return _json(200, await music_mv.broken(conn, who.actor, sid, str(b["broken"])))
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
            return _json(200, await music_mv.find_with_pool(state.pool, online, who.actor, song, force=True))
        finally:
            await online.aclose()
    async with state.pool.acquire() as conn:
        vid = b.get("video_id")
        return _json(200, await music_mv.choose(conn, who.actor, sid, str(vid) if vid else None))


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
                    oc = _online_client(conf)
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


def _music_online(conf: music.Conf) -> Any:
    del conf
    return None


def _music_library() -> Any:
    return getattr(state, "music_library", None)


@api("write", owner_only=True)
async def api_music_bring(request: Request, who: Principal) -> Response:
    del request, who
    return _json(200, {"started": False, "reason": "未启用外部入库插件"})


@api("read", owner_only=True)
async def api_music_brought(request: Request, who: Principal) -> Response:
    del request, who
    return _json(200, {"on": False, "available": False, "left": 0, "news": False, "ids": [], "songs": []})


@api("write", owner_only=True)
async def api_music_brought_announce(request: Request, who: Principal) -> Response:
    del request, who
    return _json(200, {"offer": None})


@api("write", owner_only=True)
async def api_music_brought_act(request: Request, who: Principal) -> Response:
    del request, who
    return _json(409, {"error": "music_off", "detail": "未启用外部入库插件"})


@api("write", owner_only=True)
async def api_music_bring_switch(request: Request, who: Principal) -> Response:
    del request, who
    return _json(200, {"on": False})


@api("write", owner_only=True)
async def api_offer_outcome(request: Request, who: Principal) -> Response:
    """网页报这条提议后来怎么样了：点了哪个选项（采纳）、撤掉或「别再提这个」（拒绝）、没理它（忽略）。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        ok = await offers.decide(conn, who.actor, request.path_params["offer_id"], b.get("outcome"), str(b.get("action") or ""))
        if b.get("mute") is True:
            kind = await conn.fetchval("SELECT kind FROM nijika_offers WHERE id=$1 AND owner=$2", request.path_params["offer_id"], who.actor)
            if kind:
                await offers.mute(conn, kind, True, who.actor)
    return _json(200, {"ok": ok})


@api("sealed", owner_only=True)
async def api_say_whisper(request: Request, who: Principal) -> Response:
    """用户不在助手窗口里时，网页来问有没有一句要挂在角落（有 N 件事等你定）。程序拼的，不调模型；节制见 hakoniwa/say.py。"""
    async with state.pool.acquire() as conn:
        return _json(200, await say.whisper(conn, state.sealer, who.actor, today(), now()))


@api("sealed", owner_only=True, audit_writes=False)   # 台面每次轮到它都会问一声，不改用户数据；出现记在 nijika_offers 里
async def api_say_her(request: Request, who: Principal) -> Response:
    """新空间台面来问：她先开口、他还没看的话，现在要不要在左下角挂一句（计划阶段 2.3）。节制见 hakoniwa/say.py 的 her_line。"""
    async with state.pool.acquire() as conn:
        return _json(200, await say.her_line(conn, state.sealer, who.actor, now()))


@api("read", owner_only=True)
async def api_offer_stats(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, await offers.stats(conn, who.actor))


@api("write", owner_only=True)
async def api_offer_mute(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        await offers.mute(conn, str(b.get("kind") or ""), b.get("on") is True, who.actor)
        return _json(200, await offers.stats(conn, who.actor))


@api("sealed", owner_only=True)
async def api_offer_context(request: Request, who: Principal) -> Response:
    """为桌面专注抽屉里的具体对象（goal / event / person / finance）取一条结构化顺手提议。"""
    b = await _body(request)
    domain = str(b.get("domain") or "").strip().lower()
    raw_id = b.get("target_id")
    if not isinstance(raw_id, int) or isinstance(raw_id, bool):
        try:
            target_id = int(str(raw_id or "").strip())
        except ValueError:
            return _json(400, {"error": "invalid", "detail": "target_id 必须是正整数"})
    else:
        target_id = raw_id
    try:
        cfg = await state.brain.config()
        async with state.pool.acquire() as conn:
            out = await offers.build_context_offer(
                conn, state.sealer, owner=who.actor, domain=domain, target_id=target_id, today_=today(), now_=now(),
                llm_cfg=cfg, transport=getattr(state, "llm_transport", None),
            )
    except offers.OfferActionError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_offer_act(request: Request, who: Principal) -> Response:
    """执行一条领域顺手动作（关键字段未确认时先返回 needs_confirm，普通改动原地生效并给撤销凭证）。"""
    b = await _body(request)
    raw_oid = b.get("offer_id")
    try:
        offer_id = int(raw_oid) if not isinstance(raw_oid, bool) else 0
    except (TypeError, ValueError):
        offer_id = 0
    if offer_id <= 0:
        return _json(400, {"error": "invalid", "detail": "offer_id 必须是正整数"})
    action = str(b.get("action") or "").strip()
    arg = str(b.get("arg") or "").strip()
    confirmed = b.get("confirmed") is True
    try:
        async with state.pool.acquire() as conn:
            out = await offers.execute_offer_action(
                conn, state.sealer,
                owner=who.actor, offer_id=offer_id, action=action, arg=arg,
                confirmed=confirmed, actor=who.actor, today_=today(),
            )
            if out.get("ok") and action == "goal.defer_target" and (out.get("updated") or {}).get("item"):
                await goal_sync.sync(conn, state.nenrin, out["updated"]["item"], who, today().isoformat(), {"target_date"})
    except LookupError as exc:
        return _json(404, {"error": "not_found", "detail": str(exc)})
    except offers.OfferActionError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    await audit(who, "offer_act", {"offer_id": offer_id, "action": action, "confirmed": confirmed}, {"ok": out.get("ok", False)})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_offer_undo(request: Request, who: Principal) -> Response:
    """撤销刚才采纳的一条领域顺手改动。"""
    b = await _body(request)
    raw_oid = b.get("offer_id")
    try:
        offer_id = int(raw_oid) if not isinstance(raw_oid, bool) else 0
    except (TypeError, ValueError):
        offer_id = 0
    if offer_id <= 0:
        return _json(400, {"error": "invalid", "detail": "offer_id 必须是正整数"})
    try:
        async with state.pool.acquire() as conn:
            out = await offers.undo_offer_action(conn, state.sealer, owner=who.actor, offer_id=offer_id, actor=who.actor)
    except LookupError as exc:
        return _json(404, {"error": "not_found", "detail": str(exc)})
    except offers.OfferActionError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    await audit(who, "offer_undo", {"offer_id": offer_id}, {"ok": True})
    return _json(200, out)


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
        return RedirectResponse("/static/assets/os-icons/vinyl.webp", status_code=302, headers={"Cache-Control": "private, max-age=60"})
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
    online = _online_client(conf) if is_online else None
    async with _maybe_music_client(conf) as c:
        try:
            data, ctype = await music_media.resolve_cover(
                state.pool, c, item_id, size,
                settings=state.settings, online=online, media_transport=media_tr, external_enabled=ext_on,
            )
        except music.MusicError:   # 新入库还没封面：给默认唱片图，短缓存 60 秒以便网关备好后能及时刷新
            return RedirectResponse("/static/assets/os-icons/vinyl.webp", status_code=302, headers={"Cache-Control": "private, max-age=60"})
        finally:
            if online:
                await online.aclose()
    etag = music_media.cover_etag(data)
    hdrs = {"Cache-Control": "private, max-age=86400", "ETag": etag}
    if inm and music_media.etag_matches(inm, etag):
        return Response(status_code=304, headers=hdrs)
    return Response(data, media_type=ctype, headers=hdrs)


@api("read")
async def api_music_stream(request: Request, who: Principal) -> Response:
    """网关给的是 115 直链跳转（和 User-Agent 绑定）：带上浏览器自己的 UA 去要，原样交给浏览器；直连 Navidrome 时转发音频。
    Safari 内核要 Ogg 的歌时例外：换成 WebM 从这里给（见 music_remux，它放 Ogg 会把时长估错、提前收尾或放完不停）。"""
    item_id = request.path_params["item_id"]
    conf = await _music_conf()
    if music.is_online_id(item_id):
        oc = _online_client(conf)
        if oc is None:
            return _json(409, {"error": "online_off", "detail": "在线音乐服务未连接"})
        try:
            return await oc.stream_response(item_id, request.headers.get("range"))
        finally:
            await oc.aclose()
    if not conf.ready:
        return _json(409, {"error": "music_off", "detail": "还没连上音乐库"})
    webm = await _music_webm(conf, request.path_params["item_id"], request.headers.get("user-agent", ""))
    if webm is not None:
        return webm
    c = _music_client(conf)
    r = await c.stream(request.path_params["item_id"], request.headers.get("user-agent", ""), request.headers.get("range"))
    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location", "").startswith(("https://", "http://127.0.0.1", "http://localhost")):
        loc = r.headers["location"]
        await r.aclose()
        await c.aclose()
        return RedirectResponse(loc, status_code=302, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if r.status_code not in (200, 206) or not r.headers.get("content-type", "").startswith(("audio/", "application/octet-stream")):
        detail = (await r.aread())[:300].decode("utf-8", "replace")
        await r.aclose()
        await c.aclose()
        return _json(502, {"error": "music", "detail": f"这首放不了（HTTP {r.status_code}）：{detail}"})
    keep = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges", "last-modified", "etag")}

    async def body():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()
            await c.aclose()
    return StreamingResponse(body(), status_code=r.status_code, headers=keep | {"Cache-Control": "no-store"})


def _webm_cache() -> music_remux.WebmCache:
    cache = getattr(state, "music_webm", None)
    root, max_mb = state.settings.music_webm_cache_dir, state.settings.music_webm_cache_max_mb
    if cache is None or (cache.spec != (root, max_mb)):      # 换了配置（测试里每次 build_app 一份）就换一个
        cache = state.music_webm = music_remux.WebmCache(root, max_mb)
    return cache


async def _music_webm(conf: music.Conf, song_id: str, user_agent: str) -> Response | None:
    """Safari 内核要 Ogg 的歌：缓存里有换好的 WebM 就给它（能按字节范围取、随便拖）。不是 Safari 内核、不是 Ogg、还没换好都回 None，照旧给 115 直链。
    优先读本地 navidrome.db 判后缀与大小，普通 FLAC/MP3 零额外 getSong 请求直接放行 302。"""
    if not music_remux.needs_webm(user_agent):
        return None
    nd_db = getattr(state.settings, "navidrome_db", "") or ""
    info = await asyncio.to_thread(music.song_file_info, nd_db, song_id) if nd_db else None
    if info is not None:
        suffix, size = info
    else:
        try:
            async with _music_client(conf) as c:
                suffix, size = await c.file_info(song_id)
        except music.MusicError:
            return None
    if not music_remux.is_ogg(suffix):
        return None
    hit = _webm_cache().get(song_id, size)
    return FileResponse(hit, media_type="audio/webm", headers={"Cache-Control": "no-store"}) if hit else None


def _ogg_files() -> list[dict[str, Any]]:
    return music.ogg_files(getattr(state.settings, "navidrome_db", "") or "")


# Safari 正在放、时长估错的 Ogg：先催 workstation_3 换（）。进程内记忆，重启就没了；够用。
_webm_boost: dict[str, float] = {}
_WEBM_BOOST_TTL = 6 * 3600


def _webm_boost_touch(song_id: str) -> None:
    now = time.time()
    stale = [k for k, t in _webm_boost.items() if now - t > _WEBM_BOOST_TTL]
    for k in stale:
        _webm_boost.pop(k, None)
    _webm_boost[song_id] = now


@api("write")
async def api_music_webm_need(request: Request, who: Principal) -> Response:
    """网页发现 Safari 估错了这首 Ogg 的时长：记一下，下次 pending 把这首排到前面。"""
    sid = str(request.path_params.get("item_id") or "").strip()
    if not sid or len(sid) > 96:
        return _json(400, {"error": "id"})
    _webm_boost_touch(sid)
    return _json(200, {"ok": True, "id": sid})


@api("write")
async def api_music_webm_pending(request: Request, who: Principal) -> Response:
    """workstation_3 每 5 分钟来问一次（deploy/mac/music-webm-sync.py）：曲库里还没换成 WebM 的 Ogg 歌，按播放次数从多到少给一批，
    每首带 115 直链（和 ua 绑定，下载要用同一个 UA）。来问一次就记一次心跳（登记表里的 music_webm）。
    网页催过的（/webm/need）排在同批前面，减轻「新歌第一次放时长错一次」。"""
    try:
        limit = max(1, min(50, int(request.query_params.get("limit") or 20)))
    except ValueError:
        limit = 20
    cache = _webm_cache()
    todo = [f for f in await asyncio.to_thread(_ogg_files) if not cache.has(f["id"], f["size"])]
    # 催过的按催的时间倒序；没催过的保持 ogg_files 的播放次数顺序
    todo.sort(key=lambda f: (-_webm_boost.get(f["id"], 0),))
    songs = []
    conf = await _music_conf()
    if conf.ready and todo:
        async with _music_client(conf) as c:
            for f in todo[:limit]:
                try:
                    r = await c.stream(f["id"], music_remux.FETCH_UA)
                    loc = r.headers.get("location", "")
                    await r.aclose()
                except music.MusicError:
                    continue
                if loc.startswith("https://"):
                    songs.append({"id": f["id"], "size": f["size"], "title": f["title"], "url": loc})
                    _webm_boost.pop(f["id"], None)       # 已进本批：下次不必再顶
                await asyncio.sleep(0.1)                 # 别一下子要太多直链
    if viewer.writes_allowed():
        async with state.pool.acquire() as conn:
            await heartbeat(conn, "music_webm", f"还剩 {len(todo)} 首")
    return _json(200, {"ua": music_remux.FETCH_UA, "songs": songs, "left": len(todo)})


@api("write")
async def api_music_webm_put(request: Request, who: Principal) -> Response:
    """workstation_3 交回换好的 WebM。先核对：是曲库里的 Ogg 歌、大小对得上（?size= 是原文件大小）、
    文件头里的时长和曲库记的差不到 1 秒，才放进缓存。"""
    sid = request.path_params["item_id"]
    try:
        size = int(request.query_params.get("size") or 0)
    except ValueError:
        size = 0
    f = next((x for x in await asyncio.to_thread(_ogg_files) if x["id"] == sid), None)
    if f is None:
        return _json(404, {"error": "not_ogg", "detail": "曲库里没有这首 Ogg 歌"})
    if size != f["size"]:
        return _json(409, {"error": "size", "detail": f"原文件大小对不上（交来的 {size}，曲库记的是 {f['size']}）：曲库里的文件可能换过了"})
    if int(request.headers.get("content-length") or 0) > music_remux.MAX_WEBM_BYTES:
        return _json(413, {"error": "too_big", "detail": "文件太大"})
    body = await request.body()
    try:
        codec, dur_ms = music_remux.webm_info(body)
    except music_remux.RemuxError as exc:
        return _json(400, {"error": "bad_webm", "detail": str(exc)})
    if codec not in ("A_OPUS", "A_VORBIS"):
        return _json(400, {"error": "bad_webm", "detail": f"音轨编码不对：{codec}"})
    tol = max(2.0, f["duration"] * 0.02) if f["duration"] else 2.0
    if f["duration"] and abs(dur_ms / 1000 - f["duration"]) > tol:
        return _json(400, {"error": "duration", "detail": f"时长对不上（文件里 {dur_ms / 1000:.2f} 秒，曲库记的是 {f['duration']:.2f} 秒）"})
    await asyncio.to_thread(_webm_cache().put, sid, size, body)
    return _json(200, {"ok": True, "id": sid, "duration": round(dur_ms / 1000, 2)})




def routes() -> list[Route]:
    return [
        Route("/api/music/sessions/{sid}", api_music_session, methods=["POST"]),
        Route("/api/music/sessions/{sid}/commands/{cid:int}", api_music_receipt, methods=["POST"]),
        Route("/api/music/handoff", api_music_handoff_get, methods=["GET"]),
        Route("/api/music/handoff", api_music_handoff_post, methods=["POST"]),
        Route("/api/space/sessions/{sid}", api_space_session, methods=["POST"]),
        Route("/api/space/sessions/{sid}/commands/{cid:int}", api_space_receipt, methods=["POST"]),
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
        Route("/api/music/avoid", api_music_avoid),
        Route("/api/music/avoid", api_music_avoid_set, methods=["POST"]),
        Route("/api/music/artists", api_music_artists),
        Route("/api/music/songs", api_music_songs),
        Route("/api/music/lyrics/{item_id}", api_music_lyrics),
        Route("/api/music/lyrics/{item_id}/visibility", api_music_lyrics_visibility, methods=["POST"]),
        Route("/api/music/lyrics/{item_id}/candidates", api_music_lyrics_candidates),
        Route("/api/music/lyrics/{item_id}/candidates/check", api_music_lyrics_candidates_check, methods=["POST"]),
        Route("/api/music/lyrics/{item_id}/choose", api_music_lyrics_choose, methods=["POST"]),
        Route("/api/music/cover/{item_id}", api_music_cover),
        Route("/api/music/stream/{item_id}", api_music_stream),
        Route("/api/music/webm/pending", api_music_webm_pending),
        Route("/api/music/webm/need/{item_id}", api_music_webm_need, methods=["POST"]),
        Route("/api/music/webm/{item_id}", api_music_webm_put, methods=["PUT"]),
        Route("/api/music/star/{item_id}", api_music_star, methods=["POST"]),
        Route("/api/music/scrobble/{item_id}", api_music_scrobble, methods=["POST"]),
        Route("/api/music/plays", api_music_play, methods=["POST"]),
        Route("/api/music/plays", api_music_plays),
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
        Route("/api/say/whisper", api_say_whisper, methods=["POST"]),
        Route("/api/say/her", api_say_her, methods=["POST"]),
        Route("/api/offers/context", api_offer_context, methods=["POST"]),
        Route("/api/offers/act", api_offer_act, methods=["POST"]),
        Route("/api/offers/undo", api_offer_undo, methods=["POST"]),
        Route("/api/offers/stats", api_offer_stats),
        Route("/api/offers/mute", api_offer_mute, methods=["POST"]),
        Route("/api/offers/{offer_id:int}", api_offer_outcome, methods=["POST"]),
        Route("/api/music/autocontinue", api_music_autocontinue),
        Route("/api/music/autocontinue", api_music_autocontinue_set, methods=["POST"]),
    ]
