"""听歌行为的后续（2026-11-18）：点了红心的在线歌自动入库；听过的歌回写到平台，那边的推荐才会跟着变准。

- 红心：在线的歌点了红心，除了在原平台点赞（server 里原有的），这里再送去入库；曲库里已经有同一首的，直接给曲库那首点红心。
  入库要一会儿：记一行「入完点红心」（和「入完加进歌单」同一张等待表，去处写 STAR_WAIT），之后对入库任务时补上红心。
- 少放这首：网易云来源的歌同时在网易云标「不喜欢」。
- 曲库里的歌听过大半或点/取消红心：在 YouTube Music 上找到同一首，分别记进收听记录或同步点赞/撤回点赞。找到的对应关系存在 music_platform_map，
  每首歌只找一次；歌名和歌手都对得上才算，对不上就不记（宁可少记，不往平台塞别的歌）。
都是顺手做的事：哪一步没成都不影响点红心和播放本身。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from . import music, music_match, music_online, music_title_clean

log = logging.getLogger(__name__)
STAR_WAIT = music_online.STAR_WAIT     # 等待表里的去处：不是哪张歌单，是「入完库点上红心」
MAP_RETRY_DAYS = 2              # 平台上没找到的歌，过两天再找一次，不再锁死一个月
_TASKS: set[asyncio.Task[Any]] = set()
_DUP_CODES = frozenset({"duplicate", "already_exists", "in_library", "song_exists"})
_DUP_HINTS = ("duplicate", "already", "同名同歌手", "曲库里已经有了", "已存在")


def spawn(coro: Any) -> None:
    """放到后台做，不让页面等。留着引用，免得任务半路被回收。"""
    task = asyncio.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _is_duplicate_error(exc: Exception) -> bool:
    """判断入库网关拒绝是否因为曲库里已有同一首：优先看结构化错误码/字段，再兜底兼容 409 文案。"""
    if getattr(exc, "duplicate", False) or getattr(exc, "already_in_library", False):
        return True
    code = str(getattr(exc, "code", "") or "").strip().lower()
    if code in _DUP_CODES:
        return True
    status = getattr(exc, "status", None)
    msg = str(exc).casefold()
    if status in (None, 409) and any(h in msg for h in _DUP_HINTS):
        return True
    return False


def clean_labels(title: str, artist: str, *, clean: dict[str, Any] | None = None) -> tuple[str, str, bool]:
    """视频标题拆成入库用的（歌名，歌手，拆过没有）。复用全链路统一的翻唱格式。"""
    parsed = clean if (isinstance(clean, dict) and clean.get("title")) else music_title_clean.rule_clean(title, artist)
    if not parsed:
        return str(title or "").strip(), str(artist or "").strip(), False
    name = music_title_clean.format_cover_title(
        parsed["title"],
        origin=str(parsed.get("origin") or ""),
        cover=bool(parsed.get("cover")),
    )
    performer = music_title_clean.clean_artist(parsed.get("performer") or str(artist or "").strip())
    return name, performer, True


async def like_ingest(conn: Any, oc: Any, client: Any, owner: str, song_id: str, on: bool, *, title: str = "", artist: str = "",
                      index: music_match.Index | None = None, duration: Any = None) -> dict[str, Any]:
    """在线的歌点了红心以后：送去入库，入完点红心。取消红心时不再等它。
    返回 {state: in_library / submitted / cancelled / failed, detail?, libraryId?}。oc 由调用方开着、用完关。"""
    ref = music.online_ref(song_id)
    if not on:
        await conn.execute("""UPDATE music_playlist_waits SET status='cancelled', updated_at=now()
                              WHERE owner=$1 AND playlist_id=$2 AND ref=$3 AND status='waiting'""", owner, STAR_WAIT, ref)
        lib_id = ""
        if hasattr(conn, "fetchval"):
            try:
                stored_lib = await conn.fetchval(
                    """SELECT library_id FROM music_playlist_waits
                        WHERE owner=$1 AND playlist_id=$2 AND ref=$3 AND library_id != ''
                        ORDER BY updated_at DESC LIMIT 1""",
                    owner, STAR_WAIT, ref,
                )
                lib_id = str(stored_lib or "").strip()
            except Exception:  # noqa: BLE001
                lib_id = ""
        if not lib_id and index is not None:
            q_title, q_artist = title, artist
            if not q_title and oc is not None:
                try:
                    meta = await oc.candidate_meta(ref)
                    q_title = str(meta.get("title") or meta.get("name") or "")
                    q_artist = str(meta.get("artist") or "")
                except Exception:  # noqa: BLE001
                    q_title, q_artist = "", ""
            if q_title:
                name, performer, _ = clean_labels(q_title, q_artist)
                hit = index.find(name, performer, duration) or index.find(q_title, q_artist, duration)
                if hit:
                    lib_id = str(hit["id"])
        if lib_id and client is not None:
            try:
                await client.star(lib_id, False, "id")
                music_match.forget()
                return {"state": "cancelled", "libraryId": lib_id}
            except music.MusicError as exc:
                return {"state": "failed", "libraryId": lib_id, "detail": str(exc)[:200] or "曲库取消红心失败"}
        return {"state": "cancelled"}
    if not title:
        try:
            meta = await oc.candidate_meta(ref)
            title, artist = str(meta.get("title") or meta.get("name") or ""), str(meta.get("artist") or "")
        except Exception:  # noqa: BLE001 取不到资料就不带标签，入库服务自己会取
            title, artist = "", ""
    stored_clean = None
    if title and music_title_clean.looks_dirty(title) and hasattr(conn, "fetchrow"):
        try:
            stored_clean = await music_title_clean.load(conn, title, artist)
        except Exception:  # noqa: BLE001
            stored_clean = None
    name, performer, cleaned = clean_labels(title, artist, clean=stored_clean)
    # 曲库里已经有这首（统一走 music_match）：红心点在曲库那首上，不再入库一份
    hit = index.find(name, performer, duration) if index and name else None
    lib_id = str(hit["id"]) if hit else ""
    if lib_id and client is not None:
        try:
            await client.star(lib_id, True, "id")
            music_match.forget()
            return {"state": "in_library", "libraryId": lib_id}
        except music.MusicError as exc:
            return {"state": "failed", "libraryId": lib_id, "detail": str(exc)[:200] or "曲库点红心失败"}
    payload: dict[str, Any] = {"ref": ref, "force": False}
    if cleaned and name and performer:
        payload["labels"] = {"name": name[:200], "artist": performer[:200]}
    try:
        await oc.workflow_submit(payload)
    except Exception as exc:  # noqa: BLE001
        if not _is_duplicate_error(exc):          # 入库服务说曲库里已经有了：照样记一行，等会儿按歌名找到它点红心
            return {"state": "failed", "detail": str(exc)[:200] or "入库服务这会儿没收下"}
    music_match.forget()
    await conn.execute(
        """INSERT INTO music_playlist_waits (owner, playlist_id, ref, title, artist) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (owner, playlist_id, ref) DO UPDATE
             SET status='waiting', message='', title=EXCLUDED.title, artist=EXCLUDED.artist, updated_at=now()""",
        owner, STAR_WAIT, ref, name[:200], performer[:200])
    return {"state": "submitted"}


async def avoid_on_platform(oc: Any, song_id: str, *, on: bool = True, pool: Any = None, song: dict[str, Any] | None = None) -> bool:
    """「以后少放这首」同步回平台：网易云来源的标不喜欢；YouTube Music 点踩（取消就撤回），曲库的歌先找到 YTM 上同一首。
    YTM 电台据此少放这类（用户 2026-12-06 选「电台完全用 YTM」）。oc 用完就关。"""
    parts = str(song_id or "").split(":", 2)
    try:
        async with oc:
            if len(parts) == 3 and parts[1] == "netease" and parts[2].isdigit():
                if on:
                    await oc._call("POST", "/cloud-trash", json={"id": parts[2]}, timeout=12.0)  # noqa: SLF001
                return on
            vid = parts[2] if len(parts) == 3 and parts[1] == "youtube" else ""
            if not vid and pool is not None and song and str(song.get("title") or "").strip():
                vid = await youtube_id_for(pool, oc, str(song_id), str(song.get("title") or ""), str(song.get("artist") or ""), song.get("duration"))
            if vid:
                out = await oc._call("POST", "/ytm-like", json={"id": vid, "liked": False, "disliked": bool(on)}, timeout=15.0)  # noqa: SLF001
                return bool(out.get("ok"))
    except Exception as exc:  # noqa: BLE001
        log.info("avoid not sent to platform: %s: %s", type(exc).__name__, exc)
    return False


def _same_song(track: dict[str, Any], title: str, artist: str, duration: Any = None) -> bool:
    """平台上搜到的这首和曲库里那首是不是同一首：统一走 music_match。"""
    if music_match.is_non_song(track.get("title") or "", track.get("artist") or "", track.get("album") or "", track.get("duration") or 0):
        return False
    return music_match.same(music_match.Item.of(track.get("title"), track.get("artist"), track.get("duration"), track.get("album") or "", video=True),
                            music_match.Item.of(title, artist, duration))


async def youtube_id_for(pool: Any, oc: Any, library_id: str, title: str, artist: str, duration: Any = None) -> str:
    """曲库里（或网易云、QQ 等别处）这首歌在 YouTube Music 上的编号，按 song_id 记。找过的直接用存着的；没找到的记一笔，过几天再找。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""SELECT ref, checked_at > now() - make_interval(days => $3) AS fresh FROM music_platform_map
                                     WHERE library_id=$1 AND provider=$2""", library_id, "youtube", MAP_RETRY_DAYS)
    if row and (row["ref"] or row["fresh"]):
        return row["ref"]
    name, performer, _ = clean_labels(title, artist)
    res = await oc.search(f"{music_match._TAIL_GROUP.sub('', name).strip() or name} {performer}", kind="song", sources="youtube")  # noqa: SLF001
    ref = ""
    for t in res.get("tracks") or []:
        sid = str(t.get("id") or "")
        if sid.startswith("online:youtube:") and _same_song(t, name, performer, duration):
            ref = sid.split(":", 2)[2]
            break
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO music_platform_map(library_id, provider, ref, title, artist) VALUES ($1, 'youtube', $2, $3, $4)
                              ON CONFLICT (library_id, provider) DO UPDATE SET ref=EXCLUDED.ref, checked_at=now()""",
                           library_id, ref, str(title or "")[:200], str(artist or "")[:200])
    return ref


async def listen_on_ytm(pool: Any, oc: Any, song_id: str, song: dict[str, Any]) -> bool:
    """听过大半的一首记进账号的 YouTube Music 收听记录，YTM 的推荐和电台才知道他在箱庭里听了什么（用户 2026-11-17 同意回写，
    2026-12-06 要求同步听歌记录）。YTM 来源直接记；曲库、网易云、QQ 等别处的歌先在 YTM 上找到同一首。oc 用完就关；没找到、没记成返回 False。"""
    parts = str(song_id or "").split(":", 2)
    try:
        async with oc:
            if len(parts) == 3 and parts[:2] == ["online", "youtube"]:
                vid = parts[2]
            elif str(song.get("title") or "").strip():
                vid = await youtube_id_for(pool, oc, str(song_id), str(song.get("title") or ""), str(song.get("artist") or ""), song.get("duration"))
            else:
                return False
            if not vid:
                return False
            out = await oc._call("POST", "/ytm-history", json={"id": vid}, timeout=12.0)  # noqa: SLF001
            return bool(out.get("ok"))
    except Exception as exc:  # noqa: BLE001 回写是顺手的事，不成就算了
        log.info("listen not reported to ytm: %s: %s", type(exc).__name__, exc)
        return False


async def library_star(pool: Any, oc: Any, song: dict[str, Any], liked: bool) -> bool:
    """曲库里的一首歌点红心或取消红心：在 YouTube Music 上找到同一首，同步点赞或撤回点赞。oc 用完就关。没找到、没登录、没同步成都返回 False。"""
    try:
        async with oc:
            vid = await youtube_id_for(pool, oc, str(song.get("id") or ""), str(song.get("title") or ""), str(song.get("artist") or ""), song.get("duration"))
            if not vid:
                return False
            out = await oc._call("POST", "/ytm-like", json={"id": vid, "liked": bool(liked)}, timeout=15.0)  # noqa: SLF001
            return bool(out.get("ok"))
    except Exception as exc:  # noqa: BLE001 同步是顺手的事，不成就算了
        log.info("library star not synced to ytm: %s: %s", type(exc).__name__, exc)
        return False
