"""Music 域 MCP 编排、听歌上下文组装、会话校验与影音例行带歌域侧实现（Step 5.3 PR 3）。

职责：
1. 承接从 `nijika_mcp.py` 抽离的全部 13 个 `nijika_music_op` 编排
   （recent/taste/moment/avoid/bring/search/ingest/sync/pick/control/set_lyrics/lore/song_art）；
2. 承接 `context_builder.py` 的单曲上下文构建与渲染（`build_music_context_local`）；
3. 承接 `plain_chat.py` 与 `butler_http.py` 的播放器会话校验（`verify_music_session_local`）；
4. 承接 `media_routines.py` 的 `music_ingest` 例行执行（`run_music_routine_ingest_local`）；
5. 保持 Music 域边界纯净：零导入 `nijika_mcp`、`nijika_bridge`、`plain_chat`、`butler_http`、
   `portrait`、`daytalk`、`offers`、`routines`、`media_routines`、`http_core` 或 `server`。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import (
    clock,
    music,
    music_bring,
    music_control,
    music_history,
    music_http,
    music_lore,
    music_media,
    music_online,
    music_picks,
    music_song_art,
    music_talk,
)
from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika
from .brain import llm as butler_llm
from .music_picks import PickError
from .seal import Sealer

log = logging.getLogger("hakoniwa.music_mcp")

PICK_DIRECTION_MAX = 30  # 对齐 offers.ARG_MAX，避免 Music 域反向导入 offers


def check_nijika_scope(who: Principal) -> None:
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")


def _pick_named_song(*, song_id: str = "", title: str = "", ref: str = "", q: str = "") -> bool:
    return any(" ".join(str(raw or "").split()) for raw in (song_id, title, ref, q))


def _resolve_now(st: Any, now_dt: datetime | None) -> datetime:
    if now_dt is not None:
        return now_dt
    brain = getattr(st, "brain", None)
    if brain is not None and hasattr(brain, "now_fn"):
        return brain.now_fn()
    if hasattr(st, "now_fn"):
        return st.now_fn()
    settings = getattr(st, "settings", None)
    tz_name = getattr(settings, "timezone", None) if settings is not None else None
    return clock.now(tz_name)


def _resolve_tz(st: Any) -> ZoneInfo:
    settings = getattr(st, "settings", None)
    tz_name = getattr(settings, "timezone", None) if settings is not None else None
    return ZoneInfo(tz_name or "Asia/Tokyo")


async def _resolve_llm_config(st: Any) -> butler_llm.Config:
    brain = getattr(st, "brain", None)
    if brain is not None and hasattr(brain, "config"):
        return await brain.config()
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is not None and sealer is not None:
        async with pool.acquire() as conn:
            return await butler_llm.load_config(conn, sealer)
    return butler_llm.Config()


def _media_transport_of(st: Any) -> Any:
    tr = getattr(st, "music_media_transport", None)
    if tr is not None:
        return tr
    return getattr(music_http.state, "music_media_transport", None)


def _music_transport_of(st: Any) -> Any:
    tr = getattr(st, "music_transport", None)
    if tr is not None:
        return tr
    return getattr(music_http.state, "music_transport", None)


async def _resolve_music_owner(conn: asyncpg.Connection, who: Principal) -> str:
    if who.kind == "owner":
        return music_http.music_owner(who)
    latest = await conn.fetchval("SELECT owner FROM music_plays ORDER BY started_at DESC, id DESC LIMIT 1")
    if latest:
        return "owner" if str(latest).startswith("owner:") else str(latest)
    brought_owner = await conn.fetchval("SELECT owner FROM music_brought ORDER BY id DESC LIMIT 1")
    if brought_owner:
        return "owner" if str(brought_owner).startswith("owner:") else str(brought_owner)
    return "owner"


async def verify_music_session_local(
    conn: asyncpg.Connection,
    raw_sid: Any,
    actor: str,
    *,
    max_age_seconds: int = 15,
) -> dict[str, Any] | None:
    """校验播放器会话是否在线且开启「虹夏配合」；非法会话 ID 沿用原行为抛出 ValueError。"""
    sid = music_control.session_id(raw_sid)
    age = max(1, min(int(max_age_seconds or 15), 300))
    row = await conn.fetchrow(
        """SELECT revision FROM music_sessions
            WHERE id=$1 AND owner=$2 AND enabled
              AND updated_at > now() - make_interval(secs => $3)""",
        sid,
        actor,
        age,
    )
    if not row:
        return None
    return {"session": sid, "revision": row["revision"]}


async def build_music_context_local(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str,
    song: dict[str, Any],
    tz: Any = None,
    exact_version: bool = True,
) -> dict[str, Any]:
    """构建并渲染单曲听歌上下文（返回渲染文案 + 本版听歌笔记列表 + 原始上下文）。"""
    eff_tz = tz if tz is not None else clock.zone()
    info = await music_talk.context(conn, sealer, owner, song, eff_tz, exact_version=exact_version)
    rendered = music_talk.render({**info, "notes": []}, eff_tz)
    return {
        "rendered": rendered,
        "notes": list(info.get("notes") or []),
        "context": info,
    }


async def run_music_routine_ingest_local(
    conn: asyncpg.Connection,
    st: Any,
    action: dict[str, Any],
    *,
    owner: str,
    day: date,
) -> dict[str, Any]:
    """执行影音例行中的 `music_ingest` 动作（复用 music_bring 与曲库/避听检查）。"""
    del st
    op = "music_ingest"
    q = str(action.get("q") or "").strip()
    if not q:
        return {"ok": False, "op": op, "error": "music_ingest 需要 q"}
    conf = await music_http._music_conf()  # noqa: SLF001
    online = music_http._music_online(conf) if conf.ready else None  # noqa: SLF001
    if online is None:
        return {"ok": False, "op": op, "error": "入库服务没连上"}
    src = str(action.get("source") or "netease").strip().lower()
    try:
        try:
            library = music_http._music_library()  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "op": op, "error": f"曲库读不到：{type(exc).__name__}"}
        known = {r["ref"] for r in await conn.fetch("SELECT ref FROM music_brought WHERE owner=$1", owner)}
        avoided = await music_history.avoid_list(conn, owner)
        try:
            candidates = await music_bring.search_candidates(
                online,
                library,
                source=src,
                q=q,
                known_refs=known,
                limit=8,
                avoided=avoided,
            )
        except PickError as exc:
            return {"ok": False, "op": op, "error": str(exc), "q": q}
        pick = next((c for c in candidates if c.get("verdict") == "ok"), None)
        if not pick:
            return {
                "ok": False,
                "op": op,
                "error": "没有可直接入库的候选（ask/no 不自动下）",
                "q": q,
                "candidates": candidates[:5],
            }
        out = await music_bring.request_ingest(
            conn,
            online,
            library,
            owner,
            day,
            ref=str(pick.get("ref") or pick.get("id") or ""),
            title=str(pick.get("title") or ""),
            artist=str(pick.get("artist") or ""),
            album=str(pick.get("album") or ""),
            why="影音例行",
            confirmed=True,
            avoided=avoided,
        )
        return {
            "ok": bool(out.get("ok", True)),
            "op": op,
            "q": q,
            "title": out.get("title") or pick.get("title"),
            "status": out.get("status"),
            "ref": out.get("ref") or pick.get("ref"),
        }
    finally:
        await online.aclose()


async def nijika_music_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    limit: int = 20,
    days: int = 30,
    direction: str = "",
    song_id: str = "",
    lyrics: Any = "",
    note: str = "",
    position: str = "next",
    source: str = "",
    q: str = "",
    ref: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    cover_of: str = "",
    why: str = "",
    duration: float | None = None,
    confirmed: bool = False,
    action: str = "",
    seconds: float = 0,
    volume: float = 0.5,
    kind: str = "",
    variant: str = "",
    subject: str = "",
    style: str = "",
    cast: dict[str, list[str] | None] | list[str] | None = None,
    count: str | None = None,
    favorites: list[str] | None = None,
    style_pool: list[str] | None = None,
    moment: bool | None = None,
    auto_favorites: bool | None = None,
    album_reuse: bool | None = None,
    segments: dict[str, Any] | None = None,
    refs: Any = None,
    auto_all: bool | None = None,
    image_id: int | None = None,
    about_user: str | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    check_nijika_scope(who)
    act = (op or "").strip().lower()
    eff_now = _resolve_now(st, now_dt)
    tz = _resolve_tz(st)

    async with st.pool.acquire() as conn:
        music_owner = await _resolve_music_owner(conn, who)

    if act == "recent":
        async with st.pool.acquire() as conn:
            plays = await music_history.recent(conn, music_owner, limit=max(1, min(int(limit or 20), 100)))
        return {"ok": True, "owner": music_owner, "plays": plays}

    if act == "taste":
        async with st.pool.acquire() as conn:
            out = await music_history.taste_with_reach(
                conn, music_owner, tz, days=max(1, min(int(days or 30), 365)), now=eff_now,
            )
        out["library"] = None
        conf = await music_http._music_conf()  # noqa: SLF001
        if conf.ready:
            try:
                async with music_http._music_client(conf) as c:  # noqa: SLF001
                    out["library"] = music_history.library_signal(*await c.play_counts())
            except music.MusicError:
                pass
        return {"ok": True, **out}

    if act == "moment":
        async with st.pool.acquire() as conn:
            return await music_history.nijika_moment_op(
                conn, music_owner, action=action, kind=kind, song_id=song_id, title=title, artist=artist, now=eff_now,
            )
    if act == "avoid":
        async with st.pool.acquire() as conn:
            return await music_history.nijika_avoid_op(
                conn, music_owner, action=action, song_id=song_id, title=title, artist=artist,
            )

    if act == "bring":
        day = eff_now.date()
        async with st.pool.acquire() as conn:
            on = await music_bring.enabled(conn)
            left = await music_bring.left_today(conn, music_owner, day)
            rows = await conn.fetch(
                "SELECT id, ref, title, artist, cover_of, why, basis, status, message, library_id, day FROM music_brought WHERE owner = $1 ORDER BY id DESC LIMIT 20",
                music_owner,
            )
        return {
            "ok": True,
            "enabled": on,
            "left_today": left,
            "daily_limit": music_bring.DAILY,
            "songs": [dict(r) | {"day": r["day"].isoformat()} for r in rows],
            "hint": "点名搜库外用 search；提交下载用 ingest；追进度用 sync。本 op 只读状态。",
        }

    if act == "search":
        conf = await music_http._music_conf()  # noqa: SLF001
        online = music_http._music_online(conf) if conf.ready else None  # noqa: SLF001
        if online is None:
            return {"ok": False, "error": "入库服务没连上"}
        try:
            async with st.pool.acquire() as conn:
                known = {r["ref"] for r in await conn.fetch("SELECT ref FROM music_brought WHERE owner=$1", music_owner)}
                avoided = await music_history.avoid_list(conn, music_owner)
                left = await music_bring.left_today(conn, music_owner, eff_now.date())
            try:
                library = music_http._music_library()  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001  读不到曲库就不能判依据
                return {"ok": False, "error": f"曲库读不到：{type(exc).__name__}"}
            try:
                candidates = await music_bring.search_candidates(
                    online, library, source=source, q=q or direction, known_refs=known, limit=limit or 8, avoided=avoided,
                )
            except PickError as exc:
                return {"ok": False, "error": str(exc)}
        finally:
            await online.aclose()
        return {
            "ok": True,
            "source": (source or "").strip().lower(),
            "q": " ".join(str(q or direction or "").split())[:100],
            "left_today": left,
            "daily_limit": music_bring.DAILY,
            "candidates": candidates,
            "detail": "verdict=ok 可直接 ingest；ask 要用户确认后 ingest(confirmed=true)；用户点名下载不受后台自动带歌开关和每日上限约束。",
        }

    if act == "ingest":
        conf = await music_http._music_conf()  # noqa: SLF001
        online = music_http._music_online(conf) if conf.ready else None  # noqa: SLF001
        if online is None:
            return {"ok": False, "error": "入库服务没连上"}
        try:
            async with st.pool.acquire() as conn:
                if not confirmed and not await music_bring.enabled(conn):
                    return {"ok": False, "error": "后台自动带歌关着；若是用户点名要下请传 confirmed=true"}
                avoided = None if confirmed else await music_history.avoid_list(conn, music_owner)
                try:
                    library = music_http._music_library()  # noqa: SLF001
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": f"曲库读不到：{type(exc).__name__}"}
                try:
                    out = await music_bring.request_ingest(
                        conn, online, library, music_owner, eff_now.date(),
                        ref=ref or song_id, title=title, artist=artist, album=album, cover_of=cover_of,
                        duration=duration, why=why or note, confirmed=bool(confirmed), avoided=avoided,
                    )
                except PickError as exc:
                    return {"ok": False, "error": str(exc)}
        finally:
            await online.aclose()
        return out

    if act == "sync":
        conf = await music_http._music_conf()  # noqa: SLF001
        online = music_http._music_online(conf) if conf.ready else None  # noqa: SLF001
        if online is None:
            return {"ok": False, "error": "入库服务没连上"}
        if not conf.ready:
            await online.aclose()
            return {"ok": False, "error": "还没连上音乐库"}
        arrived = 0
        try:
            async with music_http._music_client(conf) as c:  # noqa: SLF001
                async with st.pool.acquire() as conn:
                    arrived = await music_bring.sync(conn, online, c, music_owner)
                    rows = await conn.fetch(
                        """SELECT id, ref, title, artist, status, message, library_id, day FROM music_brought
                           WHERE owner=$1 AND status IN ('submitted','in_library','failed','asked')
                           ORDER BY id DESC LIMIT $2""",
                        music_owner, max(1, min(int(limit or 20), 50)),
                    )
        finally:
            await online.aclose()
        return {
            "ok": True,
            "arrived": arrived,
            "songs": [dict(r) | {"day": r["day"].isoformat()} for r in rows],
            "detail": f"本轮新进曲库 {arrived} 首；submitted 的会在入库服务完成后变成 in_library。",
        }

    if act == "pick":
        place = (position or "next").strip().lower() or "next"
        if place not in music_control.PICK_POSITIONS:
            return {"ok": False, "error": "position 只能是 next 或 tail"}
        # 若显式传了 song_id，直接顺手走控制播放排队，不再发百字训话逼模型多跑一轮
        if (song_id or "").strip():
            act = "control"
            action = "play_next" if place == "next" else "enqueue"
        elif _pick_named_song(title=title, ref=ref, q=q):
            # 传了歌名/关键词：直接查本地曲库拿到 song_id 并顺手排队，一步搞定不踢皮球
            named_q = (title or q or ref or "").strip()
            conf_lib = await music_http._music_conf()  # noqa: SLF001
            if not conf_lib.ready:
                return {"ok": False, "error": "还没连上音乐库"}
            async with music_http._music_client(conf_lib) as c_lib:  # noqa: SLF001
                found = await c_lib.search(named_q)
            songs = found.get("songs") if isinstance(found, dict) else []
            if not songs:
                return {
                    "ok": False,
                    "error": f"本地曲库里没找到「{named_q}」；若想从库外找歌下载，改用 op='search' + op='bring'。",
                }
            # 优先歌名精确匹配，否则取首位命中
            nl = named_q.lower()
            picked_song = next((s for s in songs if str(s.get("title") or "").strip().lower() == nl), songs[0])
            song_id = str(picked_song.get("id") or "").strip()
            if not song_id:
                return {"ok": False, "error": f"本地曲库命中了「{named_q}」但缺少 song_id"}
            act = "control"
            action = "play_next" if place == "next" else "enqueue"
    if act == "pick":
        conf = await music_http._music_conf()  # noqa: SLF001
        if not conf.ready:
            return {"ok": False, "error": "还没连上音乐库"}
        async with st.pool.acquire() as conn:
            if not await music_picks.enabled(conn):
                return {"ok": False, "error": "音乐挑歌开关当前关闭"}
            taste = await music_history.summary(conn, music_owner, tz, now=eff_now)
            heard = await music_history.song_ids(conn, music_owner)
            recent_ids = await music_history.song_ids(conn, music_owner, hours=12)
            recent = await music_history.recent(conn, music_owner, 15)
            liked = await music_talk.notes_block(conn, st.sealer, music_owner, tz)
            about_full = "\n\n".join(x for x in ((about_user or "").strip(), liked) if x)
            plays30 = await music_history.plays_since(conn, music_owner, eff_now - timedelta(days=30))
        recs = await music_http._music_rec_inputs(music_owner, conf, st)  # noqa: SLF001
        try:
            async with music_http._music_client(conf) as c:  # noqa: SLF001
                library = music_history.library_signal(*await c.play_counts())
                res = await music_picks.propose(
                    await _resolve_llm_config(st),
                    c,
                    taste=taste,
                    library=library,
                    recent=recent,
                    now_playing=None,
                    about_user=about_full,
                    avoid=recent_ids,
                    heard=heard,
                    rejected=[],
                    local_now=eff_now,
                    direction=(direction or "").strip()[:PICK_DIRECTION_MAX],
                    transport=getattr(st, "llm_transport", None),
                    plays=plays30,
                    **recs,
                )
        except (music_picks.PickError, music.MusicError) as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if recs["online"] is not None:
                await recs["online"].aclose()
        async with st.pool.acquire() as conn:
            res["songs"] = await music_http._log_batch(conn, music_owner, res["songs"], surface="nijika")  # noqa: SLF001
        # 本人的会话只打到本人的播放器。虹夏的钥匙没有 owner: 前缀，打到主人最近一个还开着的播放器。
        session_owner = who.actor if who.kind == "owner" else None
        async with st.pool.acquire() as conn:
            pushed = await music_control.push_picks(conn, res["songs"], position=place, owner=session_owner)
        return {"ok": True, "songs": res["songs"], "offer": res["offer"], **pushed}

    if act == "control":
        # WSL 主路径：立刻控正在开着的播放器（pause/next/…），复用 music_commands 心跳与接管开关
        want = (action or "").strip().lower()
        if want not in music_control.ACTIONS:
            return {"ok": False, "error": f"action 只能是 {' / '.join(sorted(music_control.ACTIONS))}"}
        args: dict[str, Any] = {}
        if want == "seek":
            args["seconds"] = max(0.0, min(float(seconds or 0), 86400.0))
        elif want == "volume":
            args["value"] = max(0.0, min(float(volume if volume is not None else 0.5), 1.0))
        elif want in ("play", "enqueue", "play_next"):
            sid = (song_id or "").strip()
            if not sid:
                return {"ok": False, "error": f"{want} 需要 song_id"}
            conf = await music_http._music_conf()  # noqa: SLF001
            if music.is_online_id(sid):
                oc = await music_http._online_client(conf)  # noqa: SLF001
                if oc is None:
                    return {"ok": False, "error": "在线音乐服务未连上"}
                try:
                    async with oc:
                        meta = await oc.candidate_meta(music.online_ref(sid))
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": str(exc)}
                song = music_online.normalize_track({"id": sid, **meta})
                if not song:
                    return {"ok": False, "error": "这首在线歌曲资料不对"}
            else:
                if not conf.ready:
                    return {"ok": False, "error": "还没连上音乐库"}
                try:
                    async with music_http._music_client(conf) as c:  # noqa: SLF001
                        raw = (await c.call("getSong", id=music.check_id(sid))).get("song")
                        if not raw:
                            return {"ok": False, "error": "没有这首歌"}
                        song = music._song(raw)  # noqa: SLF001
                except (music.MusicError, ValueError) as exc:
                    return {"ok": False, "error": str(exc)}
            args = {"songs": [song]} if want == "play" else {"song": song}
        elif want == "open":
            sid = (song_id or "").strip()
            if not sid:
                return {"ok": False, "error": "open 需要 song_id"}
            args["song_id"] = sid[:150]
        session_owner = who.actor if who.kind == "owner" else None
        try:
            async with st.pool.acquire() as conn:
                pushed = await music_control.push_control(conn, want, args, owner=session_owner)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, **pushed}

    if act in ("set_lyrics", "refresh_lyrics"):
        # 直接把正确歌词写入缓存（未传 song_id 自动对齐当前在放或最近一首歌）。
        # 翻唱/异名曲直接传原曲 title/artist（或 cover_of）即可按原曲从各歌词源拉取同步词写入；传纯文本时也会附带该覆盖尝试自动升级同步词。
        sid = (song_id or "").strip()
        if not sid:
            async with st.pool.acquire() as conn:
                now_song = await music_talk.now_playing(conn)
                if now_song and now_song.get("id"):
                    sid = str(now_song["id"]).strip()
                elif music_owner:
                    rec = await music_history.recent(conn, music_owner, limit=1)
                    if rec and rec[0].get("song_id"):
                        sid = str(rec[0]["song_id"]).strip()
            if not sid:
                return {"ok": False, "error": "当前没有在放的歌，请传 song_id"}
        ov_title = (title or "").strip()[:200]
        ov_artist = (artist or cover_of or "").strip()[:200]
        song_override = {k: v for k, v in (("title", ov_title), ("artist", ov_artist)) if v} or None
        has_lyrics = bool(lyrics.strip()) if isinstance(lyrics, str) else bool(lyrics)
        if not has_lyrics and song_override:
            try:
                checked_sid = music.check_song_id(sid)
            except (music.MusicError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            conf = await music_http._music_conf()  # noqa: SLF001
            if not conf.ready and not music.is_online_id(checked_sid):
                return {"ok": False, "error": "还没连上音乐库"}
            media_tr = _media_transport_of(st)
            online = music_http._music_online(conf) if media_tr is not None or _music_transport_of(st) is None else None  # noqa: SLF001
            try:
                async with music_http._maybe_music_client(conf) as c:  # noqa: SLF001
                    found = await music_media.search_and_set_lyrics(
                        st.pool, c, checked_sid, title=ov_title, artist=ov_artist, note=note,
                        settings=st.settings, online=online, media_transport=media_tr,
                    )
            except (music.MusicError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            finally:
                if online:
                    await online.aclose()
            if found:
                return {"ok": True, **found, "from_search": True}
            return {"ok": False, "error": "各歌词源按这个歌名/歌手没找到可用歌词，可换原曲歌名/歌手再试，或把查到的歌词正文传到 lyrics 直接写入"}
        try:
            saved = await music_media.set_cached_lyrics(st.pool, sid, lyrics, note)
        except (music.MusicError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if not saved["synced"]:
            # 纯文本没有时间轴，网页歌词不会滚动。外面有带时间轴、又和她这份对得上的，就换成那份。
            upgraded = None
            try:
                conf = await music_http._music_conf()  # noqa: SLF001
                if conf.ready or music.is_online_id(saved["song_id"]):
                    media_tr = _media_transport_of(st)
                    online = music_http._music_online(conf) if media_tr is not None or _music_transport_of(st) is None else None  # noqa: SLF001
                    try:
                        async with music_http._maybe_music_client(conf) as c:  # noqa: SLF001
                            upgraded = await music_media.upgrade_manual_to_synced(
                                st.pool, c, saved["song_id"], saved["lines"],
                                settings=st.settings, online=online, media_transport=media_tr,
                                song_override=song_override,
                            )
                    finally:
                        if online:
                            await online.aclose()
            except Exception as exc:  # noqa: BLE001 — 查不到就留着她写的纯文本，不让这次写入失败
                log.warning("set_lyrics 找带时间轴的版本失败 %s: %s", saved["song_id"], exc)
            if upgraded:
                return {
                    "ok": True,
                    "song_id": saved["song_id"],
                    "note": "",
                    **upgraded,
                    "replaced_by_synced": True,
                    "detail": f"你写的是纯文本；{upgraded['from']} 有一份带时间轴、句子和你这份对得上的，已换成那份，网页歌词会跟着滚动。",
                }
        return {"ok": True, **saved}

    if act in ("lore", "web_lore"):
        k = (kind or "song").strip().lower()
        lore_tr = getattr(st, "lore_transport", None)
        if k == "web":
            return await music_lore.search_public_web(q or title or direction, limit=limit or 8, transport=lore_tr)
        if k == "page":
            return await music_lore.read_public_page(ref or q, transport=lore_tr)
        if k not in ("song", "work", "character", "artist"):
            return {"ok": False, "error": "kind 只能是 song、work、character、artist、web 或 page"}
        out = await music_lore.search_media_and_refs(
            q or direction, kind=k, title=title, artist=artist, album=album, db=st.pool, transport=lore_tr,
        )
        return {"ok": True, "kind": k, **out}

    if act in ("song_art", "art"):
        return await music_song_art.nijika_song_art(
            st,
            who,
            action=action or "status",
            song_id=song_id,
            title=title,
            artist=artist,
            album=album,
            note=note or why,
            variant=variant,
            subject=subject or None,
            cast=cast,
            count=count,
            favorites=favorites,
            style=style or None,
            style_pool=style_pool,
            moment=moment,
            auto_favorites=auto_favorites,
            auto_all=auto_all,
            album_reuse=album_reuse,
            segments=segments,
            prompt=direction or q,
            refs=refs,
            image_id=image_id,
            music_owner=music_owner,
        )

    return {"ok": False, "error": "op 只能是 recent、taste、bring、search、ingest、sync、pick、control、set_lyrics、lore 或 song_art"}
