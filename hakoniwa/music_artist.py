"""音乐人页（2026-11-18）：一位歌手在曲库里的歌和专辑，加上网易云、QQ 音乐、酷我、YouTube Music 四家上他的作品，去重后合成一份全集。

- 曲库这位歌手的歌：Navidrome 参与者表里 role=artist 的，加上主歌手是他的；同一首的几份（单曲、专辑、合集里各一份）归成一条。
- 网易云、QQ 有歌手作品接口：按名字（含别名）自动找同名的那位，取热门、按时间翻的全部歌和专辑。找错了可以换一位，记在 music_artist_links。
- 酷我没有歌手作品接口：按歌手名搜，留下歌手对得上的（music_match 的判法）。
- YouTube Music：按名字找到同名歌手的频道，取频道里的全部歌曲和上传的视频（翻唱 MV 这类只以视频发的也算）；没登录或没找到同名频道时退回按名字搜。
- 合成：同一首只出一条（music_match），曲库有的用曲库那首（他的播放次数、红心）；网上那首在曲库里挂在别的歌手名下
  （罗马字、别名）的也认作曲库已有。每条带 sources：哪几家有这首，_variants：各家的那一份，可以切着放。
- 专辑：各家和曲库的按专辑名对上，对上的用曲库那张（带上网上的发行日期和类型），网上之间也并。
做法是 agent 定的；「四家聚合后的全集」和「去重」是用户 2026-11-18 提的要求（出处见提交说明）。
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
import unicodedata
from collections import OrderedDict
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import http_core, music, music_match, music_online, music_recs, music_title_clean, viewer

SOURCES = ("netease", "qq", "kuwo", "youtube")
CATALOG = ("netease", "qq")          # 有歌手作品接口的两家
ONLINE_TTL = 1800.0                  # 网上这位歌手的作品留半小时
PARTIAL_TTL = 60.0                   # 有页没取到（被限流）：只留一分钟，过一会儿再来能补齐
SONG_PAGES = {"netease": 4, "qq": 3}  # 首屏快返核心全集（约 200-300 首），保持 hasMore=True 让用户点「继续加载更多」续翻
ALBUM_PAGES = 4
SEARCH_PAGES = {"kuwo": 2, "youtube": 1}   # 按名字搜的首屏页数
MORE_STEP_PAGES = 8                  # 每次「继续加载更多」续翻页数
RELINK_DAYS = 7                      # 自动没找到的，过几天再找一次
_ONLINE_CAP = 128
_ONLINE: OrderedDict[tuple[str, ...], tuple[float, float, dict[str, Any]]] = OrderedDict()

# 轻护栏（Mac mini 网关已放宽并发）：防瞬间突刺，不再人为把首屏拖死。每个事件循环一份（测试里会换循环）。
CATALOG_GATE = (8, 0.08)
SEARCH_GATE = (4, 0.15)
_GATES: dict[tuple[int, str], "_Gate"] = {}


class _Gate:
    def __init__(self, concurrent: int, interval: float):
        self.sem, self.lock, self.interval, self.last = asyncio.Semaphore(concurrent), asyncio.Lock(), interval, 0.0

    async def __aenter__(self) -> None:
        await self.sem.acquire()
        async with self.lock:
            wait = self.last + self.interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self.last = time.monotonic()

    async def __aexit__(self, *exc: Any) -> None:
        self.sem.release()


def _gate(kind: str) -> _Gate:
    key = (id(asyncio.get_running_loop()), kind)
    if key not in _GATES:
        _GATES[key] = _Gate(*(CATALOG_GATE if kind == "catalog" else SEARCH_GATE))
    return _GATES[key]


async def _paced(kind: str, call: Any) -> Any:
    """排队调网关；被限流（429）等一下再试一次。还不行就把错误交出去。"""
    for attempt in range(2):
        async with _gate(kind):
            try:
                return await call()
            except music_online.OnlineMusicError as exc:
                if exc.status != 429 or attempt:
                    raise
        await asyncio.sleep(1.2)
    raise music_online.OnlineMusicError("网关限流", 429)


def _cached(key: tuple[str, ...]) -> dict[str, Any] | None:
    hit = _ONLINE.get(key)
    if not hit:
        return None
    if time.monotonic() - hit[0] < hit[1]:
        _ONLINE.pop(key, None)
        _ONLINE[key] = hit
        return hit[2]
    _ONLINE.pop(key, None)
    return None


def _keep(key: tuple[str, ...], works: dict[str, Any]) -> None:
    if works["songs"] or works["albums"]:
        _ONLINE.pop(key, None)
        _ONLINE[key] = (time.monotonic(), PARTIAL_TTL if works.get("partial") else ONLINE_TTL, works)
        while len(_ONLINE) > _ONLINE_CAP:
            _ONLINE.pop(next(iter(_ONLINE)), None)


def invalidate_online_cache(provider: str = "", ref: str = "") -> None:
    """歌手关联改绑/解绑后主动清缓存，避免继续返回旧歌手作品。"""
    for k in list(_ONLINE.keys()):
        if provider and k[0] != provider:
            continue
        if ref and (len(k) < 2 or k[1] != ref):
            continue
        _ONLINE.pop(k, None)


def name_key(name: Any) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", str(name or "")).casefold() if ch.isalnum())


def pick_online_artist(name: str, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """名字或别名归一后一字不差的第一位。没有就 None：宁可不关联，也不挂错人。"""
    want = name_key(name)
    if not want:
        return None
    for c in candidates:
        aliases = c.get("aliases") or []
        names = [c.get("name"), *(aliases if isinstance(aliases, list) else str(aliases).split(" · "))]
        if any(n and name_key(n) == want for n in names):
            return c
    return None


def by_artist(tracks: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """按名字搜来的歌里，留下这位歌手唱的（合唱里有他的也算）。"""
    want = music_match.Item.of("", name)
    out = []
    for t in tracks:
        it = music_match.Item.of(t.get("title"), t.get("artist"), video=str(t.get("provider") or "") == "youtube")
        if set(want.artists) & set(it.artists) or any(len(k) >= 2 and k in it.hay.split("|")[0] for k in want.artists):
            out.append(t)
    return out


def album_kind(kind: Any, count: Any = None, name: str = "") -> str:
    """专辑类型收成三种：专辑、EP、单曲。网易云的 EP/Single 按首数分；曲库自动编的「单曲归档」算单曲。"""
    k = str(kind or "").strip().lower()
    try:
        n = int(count or 0)
    except (TypeError, ValueError):
        n = 0
    if "单曲归档" in name or k in ("single", "单曲"):
        return "单曲"
    if k == "ep":
        return "EP"
    if "ep" in k or "single" in k:
        return "单曲" if 0 < n <= 2 else "EP"
    if k:
        return "专辑"
    return "单曲" if 0 < n <= 2 else "专辑"


# ---------- 曲库这一侧 ----------

def library_side(db_path: str, artist_id: str, index: music_match.Index | None) -> dict[str, Any] | None:
    """同机曲库里这位歌手唱的歌（曲库行）、简介、有没有自己的照片。读不到返回 None（调用方改走 Subsonic）。"""
    if not db_path or index is None:
        return None
    try:
        with music.open_navidrome_ro(db_path, timeout=2) as db:
            ids = {str(r[0]) for r in db.execute("SELECT id FROM media_file WHERE artist_id=?", (artist_id,))}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_file_artists'").fetchone():
                ids |= {str(r[0]) for r in db.execute(
                    "SELECT media_file_id FROM media_file_artists WHERE artist_id=? AND role='artist'", (artist_id,))}
            cols = {str(r[1]) for r in db.execute("PRAGMA table_info(artist)")}
            want = [c for c in ("biography", "large_image_url", "uploaded_image") if c in cols]
            info = db.execute(f"SELECT {', '.join(want)} FROM artist WHERE id=?", (artist_id,)).fetchone() if want else None
    except sqlite3.Error:
        return None
    meta = dict(zip(want, info)) if info else {}
    return {
        "rows": [index.by_id[i] for i in ids if i in index.by_id],
        "bio": str(meta.get("biography") or "").strip(),
        "photo": bool(meta.get("large_image_url") or meta.get("uploaded_image")),
    }


async def subsonic_songs(c: music.Client, artist: dict[str, Any], albums: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """没有同机曲库文件时：一张张专辑取歌，留下这位歌手唱的。"""
    sem = asyncio.Semaphore(6)

    async def one(aid: str) -> list[dict[str, Any]]:
        async with sem:
            try:
                return (await c.album(aid)).get("songs") or []
            except music.MusicError:
                return []

    name, aid = str(artist.get("name") or ""), artist.get("id")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for songs in await asyncio.gather(*(one(str(a["id"])) for a in albums[:60] if a.get("id"))):
        for s in songs:
            if s.get("id") in seen:
                continue
            if s.get("artistId") == aid or (name and name_key(name) in name_key(s.get("artist"))):
                seen.add(s["id"])
                out.append(s | {"playCount": int(s.get("playCount") or 0)})
    return out


async def library_songs(c: music.Client, base: dict[str, Any], db_path: str, index: music_match.Index | None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    side = await asyncio.to_thread(library_side, db_path, str(base["artist"].get("id") or ""), index)
    if side is not None:
        return [music_match.public(r) for r in side["rows"]], side
    return await subsonic_songs(c, base["artist"], base["albums"]), None


# ---------- 合成一份 ----------

def _is_online(s: dict[str, Any]) -> bool:
    return str(s.get("id") or "").startswith("online:")


def _source(s: dict[str, Any]) -> str:
    return str(s.get("provider") or "netease") if _is_online(s) else "local"


def _item(s: dict[str, Any]) -> music_match.Item:
    return music_match.Item.of(s.get("title"), s.get("artist"), s.get("duration"), s.get("album"),
                               video=str(s.get("provider") or "") == "youtube", row=s)


def _neg_date(d: str) -> str:
    """新的排前面：日期里的 ASCII 数字换成 9-x，字符串升序就是日期降序；没日期的排最后。"""
    return "".join(str(9 - int(ch)) if "0" <= ch <= "9" else ch for ch in d) if d else "~"


def _form(s: dict[str, Any]) -> str:
    """这一份是哪种演绎（翻唱、现场、MV、普通发行）：网上的在取回时就判好了，曲库的看歌名。"""
    return str(s.get("form") or music_title_clean.work_form(s.get("title")))


def _entry(group: list[music_match.Item]) -> dict[str, Any]:
    rows = [it.row for it in group]
    # 哪几家有、热门名次、发行日期看这一组里的每一份：网上那首换成曲库那首以后，和曲库原有那条编号一样，下面去重时会丢掉它
    hot_ranks: dict[str, tuple[int, float]] = {}
    for s in rows:
        if s.get("_hot") is not None:
            src = str(s.get("_hot_src") or s.get("onlineProvider") or _source(s))
            rank = int(s["_hot"])
            score = float(s.get("_hot_score", (rank + 1) / 50.0))
            prev = hot_ranks.get(src)
            if prev is None or rank < prev[0]:
                hot_ranks[src] = (rank, score)
    dates = sorted(str(s.get("releaseDate")) for s in rows if s.get("releaseDate"))
    provs = [p for s in rows for p in ([s.get("onlineProvider")] if not _is_online(s) else [_source(s)]) if p]
    songs, seen = [], set()
    for s in rows:
        sid = str(s.get("id") or "")
        if sid not in seen:
            seen.add(sid)
            songs.append(s)
    lib = sorted((s for s in songs if not _is_online(s)),
                 key=lambda s: (not music_match.is_karaoke_or_inst(s.get("title"), s.get("artist"), s.get("album")),
                                bool(s.get("starred")), int(s.get("playCount") or 0), -len(str(s.get("title") or ""))), reverse=True)
    onl = sorted((s for s in songs if _is_online(s)),
                 key=lambda s: not music_match.is_karaoke_or_inst(s.get("title"), s.get("artist"), s.get("album")), reverse=True)
    head = dict((lib or onl)[0])
    if lib:
        onl_cov = next((s.get("onlineCover") or s.get("coverArt") for s in [*lib, *onl] if str(s.get("onlineCover") or s.get("coverArt") or "").startswith("online:")), "")
        if onl_cov:
            head["onlineCover"] = str(onl_cov)
        if not head.get("albumId"):
            onl_alb = next((s.get("onlineAlbumId") for s in [*lib, *onl] if s.get("onlineAlbumId")), "")
            if onl_alb:
                head["onlineAlbumId"] = str(onl_alb)
    year = next((s.get("year") for s in lib if s.get("year")), None)
    # 看这一组里的每一份（去重前）：曲库那首和顶替它的网上那份编号一样，去重会丢掉带演绎类型的那份
    forms = list(dict.fromkeys(_form(s) for s in rows))
    sources = list(dict.fromkeys([*(["local"] if lib else []), *provs]))
    for k in ("_hot", "_hot_src", "_hot_score"):
        head.pop(k, None)
    if hot_ranks:
        best_rank = min(r for r, _ in hot_ranks.values())
        best_score = min(sc for _, sc in hot_ranks.values()) - (0.05 if len(hot_ranks) > 1 else 0.0)
    else:
        best_rank = None
        best_score = 10_000.0
    head.update({
        "plays": sum(int(s.get("playCount") or 0) for s in lib),
        "hot": best_rank,
        "_hot_sort": best_score,
        "releaseDate": dates[0] if dates else (str(year) if year else ""),
        "inLibrary": bool(lib),
        "sources": sources,
        "forms": forms,
        "form": _form(head),
        "_variants": [{k: v for k, v in s.items() if k not in ("_hot", "_hot_src", "_hot_score")} | {"form": _form(s)} for s in [*lib, *onl]] if len(songs) > 1 else None,
    })
    return head


def merge_songs(library: list[dict[str, Any]], online: dict[str, list[dict[str, Any]]], index: music_match.Index | None) -> list[dict[str, Any]]:
    """曲库的歌 + 各家的歌 → 一首一条。各家的先看整个曲库里有没有同一首（可能挂在别的歌手名下），有就换成曲库那首。
    online：{"netease": [...], "qq": [...], ...}，每家的歌里带 _hot 的是那家热门的名次（各源按自身榜单长度归一化后再比较，避免不同量级榜单直接混比）。
    排序：听得多的在前，再按归一化热门、发行日期。"""
    items = [_item(s) for s in library]
    for src in SOURCES:
        src_tracks = online.get(src) or []
        hot_total = sum(1 for t in src_tracks if t.get("_hot") is not None)
        hot_denom = max(hot_total, 1)
        for t in src_tracks:
            row = index.find_track(t) if index else None
            hot_extra: dict[str, Any] = {}
            if t.get("_hot") is not None:
                rank = int(t["_hot"])
                hot_extra = {"_hot": rank, "_hot_src": src, "_hot_score": (rank + 1) / hot_denom}
            if row:
                extra_cov = {"onlineCover": str(t["coverArt"])} if t.get("coverArt") else {}
                extra_alb = {"onlineAlbumId": str(t["onlineAlbumId"])} if t.get("onlineAlbumId") else {}
                extra_form = {"form": str(t["form"])} if t.get("form") not in (None, "", "song") else {}   # 曲库那份顶替翻唱/MV 视频时，演绎类型跟着过来
                s = music_match.public(row) | {"onlineId": t["id"], "onlineProvider": src, "releaseDate": str(t.get("releaseDate") or "")} | extra_cov | extra_alb | hot_extra | extra_form
                items.append(_item(s))
            else:
                items.append(_item(t | hot_extra if hot_extra else t))
    out = [_entry(g) for g in music_match.group(items)]
    out.sort(key=lambda e: (-e["plays"], e["_hot_sort"], _neg_date(e["releaseDate"])))
    for e in out:
        e.pop("_hot_sort", None)
    return out


def merge_albums(library_albums: list[dict[str, Any]], online_albums: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """曲库的专辑和各家的按专辑名对上：对上的用曲库那张，带上网上的发行日期、类型；各家之间同名的也并成一张。新的在前。"""
    out: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for a in library_albums:
        card = dict(a) | {"inLibrary": True, "kind": album_kind("", a.get("songCount"), str(a.get("name") or "")),
                          "releaseDate": str(a.get("year") or "") if a.get("year") else "", "sources": ["local"]}
        out.append(card)
        by_key.setdefault(music_recs.loose_title(str(a.get("name") or "")), card)
    for o in online_albums:
        kind = album_kind(o.get("kind"), o.get("songCount"), str(o.get("title") or ""))
        k = music_recs.loose_title(str(o.get("title") or ""))
        hit = by_key.get(k)
        prov = str(o.get("provider") or "netease")
        if hit is not None:
            if o.get("releaseDate") and (not hit["releaseDate"] or len(hit["releaseDate"]) <= 4):
                hit["releaseDate"] = str(o["releaseDate"])
            if hit.get("inLibrary") or not hit.get("kind"):
                hit["kind"] = kind
            if prov not in hit["sources"]:
                hit["sources"].append(prov)
            continue
        card = dict(o) | {"inLibrary": False, "kind": kind, "sources": [prov]}
        out.append(card)
        by_key[k] = card
    out.sort(key=lambda a: _neg_date(str(a.get("releaseDate") or "")))
    return out


# ---------- 网上这一侧 ----------

async def catalog_works(oc: music_online.OnlineClient, provider: str, ref: str, deep: bool = True, *, more_pages: int = 0) -> dict[str, Any]:
    """网易云 / QQ 上这位歌手：热门一页、按时间翻的歌、专辑、照片和简介。deep=False 只要每样第一页（页面先画这一步）。
    more_pages > 0 时从上次停下的 nextOffset 继续往后翻页，前端可不断「继续加载更多」翻完整位歌手的全部作品。"""
    key = (provider, ref, "deep" if deep else "first")
    hit = _cached(key) or (_cached((provider, ref, "deep")) if not deep else None)
    if hit and (more_pages <= 0 or not hit.get("more")):
        return hit
    failed = False

    async def page(kind: str, offset: int = 0, order: str = "") -> dict[str, Any]:
        nonlocal failed
        params = {"provider": provider, "id": ref, "offset": str(offset)}
        if order:
            params["order"] = order
        try:
            return await _paced("catalog", lambda: oc.browse(kind, params))
        except music_online.OnlineMusicError:
            failed = True
            return {}

    async def rest(kind: str, start: Any, pages: int, order: str = "") -> tuple[list[dict[str, Any]], Any]:
        out: list[dict[str, Any]] = []
        offset = start
        for _ in range(max(0, pages)):
            if not offset:
                return out, None
            g = await page(kind, int(offset), order)
            part = g.get("tracks" if kind == "artist-songs" else "albums") or []
            if not part:
                return out, None
            out.extend(part)
            nxt = g.get("nextOffset")
            if nxt == offset:
                return out, None
            offset = nxt
        return out, offset

    if hit and more_pages > 0:
        cur_next = hit.get("next") or {}
        (more_songs, next_song_off), (more_albums, next_alb_off) = await asyncio.gather(
            rest("artist-songs", cur_next.get("songs"), more_pages, "time"),
            rest("artist-albums", cur_next.get("albums"), max(2, more_pages // 2)),
        )
        works = hit | {
            "songs": hit["songs"] + more_songs,
            "albums": hit["albums"] + [a | {"provider": provider} for a in more_albums],
            "next": {"songs": next_song_off, "albums": next_alb_off},
            "more": bool(next_song_off or next_alb_off),
            "partial": bool(hit.get("partial")) or failed,
        }
        _keep(key, works)
        return works

    first = _cached((provider, ref, "first"))
    if first is None:
        hot, new0, alb0 = await asyncio.gather(
            page("artist-songs", 0, "hot"),
            page("artist-songs", 0, "time"),
            page("artist-albums"),
        )
        who = alb0.get("artist") if isinstance(alb0.get("artist"), dict) else {}
        first = {
            "songs": [t | {"_hot": i} for i, t in enumerate(hot.get("tracks") or [])] + (new0.get("tracks") or []),
            "albums": [a | {"provider": provider} for a in alb0.get("albums") or []],
            "photo": str(who.get("imageId") or (f"online:netease-artist:{ref}" if provider == "netease" else "")),
            "bio": str(who.get("description") or "").strip(),
            "next": {"songs": new0.get("nextOffset"), "albums": alb0.get("nextOffset")},
            "more": bool(new0.get("nextOffset") or alb0.get("nextOffset")),
            "partial": failed,
        }
        _keep((provider, ref, "first"), first)
    if not deep:
        return first

    nxt = first.get("next") or {}
    (songs, next_song_off), (albums, next_alb_off) = await asyncio.gather(
        rest("artist-songs", nxt.get("songs"), SONG_PAGES.get(provider, 8) - 1, "time"),
        rest("artist-albums", nxt.get("albums"), ALBUM_PAGES - 1),
    )
    works = first | {
        "songs": first["songs"] + songs,
        "albums": first["albums"] + [a | {"provider": provider} for a in albums],
        "next": {"songs": next_song_off, "albums": next_alb_off},
        "more": bool(next_song_off or next_alb_off),
        "partial": bool(first.get("partial")) or failed,
    }
    _keep(key, works)
    return works


async def search_works(oc: music_online.OnlineClient, provider: str, name: str, *, more_pages: int = 0) -> dict[str, Any]:
    """酷我、YouTube Music：按歌手名搜，留下他唱的。支持从上次停下的 nextOffset 继续往后翻页。"""
    key = (provider, "q:" + name_key(name))
    hit = _cached(key)
    if hit and (more_pages <= 0 or not hit.get("more")):
        return hit
    found: list[dict[str, Any]] = []
    offset: Any = (hit.get("next_offset") if hit else 0)
    pages = more_pages if (hit and more_pages > 0) else SEARCH_PAGES.get(provider, 2)
    failed = False
    for _ in range(max(1, pages)):
        if hit and not offset:
            break
        try:
            r = await _paced("search", lambda o=int(offset or 0): oc.search(name, kind="song", sources=provider, offset=o))
        except music_online.OnlineMusicError:
            failed = True
            break
        part = [t for t in r.get("tracks") or [] if t.get("provider") == provider]
        found.extend(part)
        nxt = r.get("nextOffset")
        if not part or not nxt or nxt == offset:
            offset = None
            break
        offset = nxt
    added = by_artist(found, name)
    works = {
        "songs": (hit["songs"] if hit else []) + added,
        "albums": [],
        "photo": "",
        "bio": "",
        "next_offset": offset,
        "more": bool(offset),
        "partial": (bool(hit.get("partial")) if hit else False) or failed,
    }
    _keep(key, works)
    return works


async def ytm_works(oc: music_online.OnlineClient, name: str, *, more_pages: int = 0) -> dict[str, Any]:
    """YouTube Music 上同名歌手的频道：全部歌曲加上传的视频（翻唱 MV 只以视频发，搜歌搜不到）。
    没登录、没有同名频道、网关出错时退回按名字搜。"""
    key = ("youtube", "ch:" + name_key(name))
    hit = _cached(key)
    if hit:
        return hit
    page: dict[str, Any] = {}
    try:
        found = await _paced("catalog", lambda: oc.browse("ytm-artist-find", {"q": name}))
        pick = pick_online_artist(name, [a for a in (found.get("artists") or []) if isinstance(a, dict)])
        if pick:
            page = await _paced("catalog", lambda: oc.browse("ytm-artist-works", {"id": str(pick["id"])}))
    except music_online.OnlineMusicError:
        page = {}
    # YouTube Music 会把同名的别人（Kano、かの、Kanro）并进这位的「歌曲」里：只留歌手栏里有他的
    tracks = [t for t in page.get("tracks") or []
              if music_title_clean.is_music_video(t.get("title"), t.get("duration")) and music_match.same_singer(t.get("artist"), name)]
    if not tracks:
        return await search_works(oc, "youtube", name, more_pages=more_pages)
    works = {"songs": tracks, "albums": [], "photo": "", "bio": "", "next_offset": None, "more": False, "partial": False}
    _keep(key, works)
    return works


async def name_works(oc: music_online.OnlineClient, provider: str, name: str, *, more_pages: int = 0) -> dict[str, Any]:
    """没有歌手作品接口、只认名字的两家：YouTube Music 走频道，酷我按名字搜。"""
    if provider == "youtube":
        return await ytm_works(oc, name, more_pages=more_pages)
    return await search_works(oc, provider, name, more_pages=more_pages)


class LookupFailed(Exception):
    """网关这会儿没答上来（限流、连不上）：不能当成「没有同名的」记下来。"""


async def find_online_artist(oc: music_online.OnlineClient, provider: str, name: str) -> dict[str, Any] | None:
    """网易云或 QQ 上同名（或别名）的歌手。返回 {provider, ref, name}；没有同名的返回 None；网关出错抛 LookupFailed。"""
    try:
        raw = await _paced("catalog", lambda: oc._call("GET", "/artists", params={"q": name[:150], "offset": 0, "source": provider}))  # noqa: SLF001
    except music_online.OnlineMusicError as exc:
        raise LookupFailed(str(exc)) from exc
    pick = pick_online_artist(name, [a for a in (raw.get("artists") or []) if isinstance(a, dict)])
    if pick and pick.get("id"):
        return {"provider": provider, "ref": str(pick["id"]).removeprefix("qq:"), "name": str(pick.get("name") or name)}
    return None


async def lookup_online_artist_concurrent(oc: music_online.OnlineClient, name: str) -> dict[str, Any] | None:
    """并发查四家歌手，按 SOURCES 优先级（netease > qq > kuwo > youtube）选最先确定的最高优匹配并取消剩余慢任务。"""
    async def _one(prov: str) -> dict[str, Any] | None:
        if prov in CATALOG:
            try:
                return await find_online_artist(oc, prov, name)
            except LookupFailed:
                return None
        works = await name_works(oc, prov, name)
        return {"provider": prov, "ref": "", "name": name} if works.get("songs") else None

    tasks: dict[str, asyncio.Task[dict[str, Any] | None]] = {p: asyncio.create_task(_one(p)) for p in SOURCES}
    by_task = {t: p for p, t in tasks.items()}
    results: dict[str, dict[str, Any] | None] = {}
    pending: set[asyncio.Task[Any]] = set(tasks.values())
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                prov = by_task[t]
                try:
                    results[prov] = t.result()
                except Exception:  # noqa: BLE001
                    results[prov] = None
            for prov in SOURCES:
                if prov not in results:
                    break
                if results[prov] is not None:
                    return results[prov]
        return next((results[p] for p in SOURCES if results.get(p) is not None), None)
    finally:
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def get_links(conn: Any, library_id: str) -> dict[str, dict[str, Any]]:
    rows = await conn.fetch("""SELECT provider, ref, online_name, chosen_by, checked_at > now() - make_interval(days => $2) AS fresh
                               FROM music_artist_links WHERE library_id=$1""", library_id, RELINK_DAYS)
    return {r["provider"]: dict(r) for r in rows}


async def save_link(conn: Any, library_id: str, name: str, provider: str, ref: str, online_name: str, by: str) -> None:
    await conn.execute(
        """INSERT INTO music_artist_links (library_id, provider, name, ref, online_name, chosen_by, checked_at)
           VALUES ($1, $2, $3, $4, $5, $6, now())
           ON CONFLICT (library_id, provider) DO UPDATE SET name=EXCLUDED.name, ref=EXCLUDED.ref,
             online_name=EXCLUDED.online_name, chosen_by=EXCLUDED.chosen_by, checked_at=now()""",
        library_id, provider, name[:200], ref[:64], online_name[:200], by)


def link_view(provider: str, ref: str, name: str, by: str) -> dict[str, Any]:
    return {"provider": provider, "id": ref, "name": name, "by": by,
            "sourceLabel": music_online.PROVIDER_LABELS.get(provider, provider)}


# ---------- 接口 ----------

def routes(music_ctx: Any) -> list[Route]:
    api = http_core.api

    async def artist_page(request: Request, who: Any) -> Response:
        """曲库里的一位歌手：专辑、他唱的歌（同一首几份并成一条）、听了多少次、简介、有没有照片、记下的关联。不打网关，先画出来。"""
        aid = music.check_id(request.path_params["item_id"])
        conf = await music_ctx._music_conf()  # noqa: SLF001
        if not conf.ready:
            return http_core._json(409, {"error": "music_off", "detail": "还没连上音乐库"})
        idx = await music_online.library_index(music_ctx)
        async with music_ctx._music_client(conf) as c:  # noqa: SLF001
            base = await c.artist(aid)
            songs, side = await library_songs(c, base, getattr(http_core.state.settings, "navidrome_db", "") or "", idx)
        async with http_core.state.pool.acquire() as conn:
            links = await get_links(conn, aid)
        if hasattr(music_ctx, "settle_playlist_waits_soon"):
            owner = music_ctx.music_owner(who) if hasattr(music_ctx, "music_owner") else who.actor
            music_ctx.settle_playlist_waits_soon(owner)
        entries = merge_songs(songs, {}, None)
        albums = merge_albums(base["albums"], [])
        return http_core._json(200, base | {
            "songs": entries,
            "albums": albums,
            "stats": {"songs": len(entries), "inLibrary": len(entries), "plays": sum(e["plays"] for e in entries), "albums": len(albums)},
            "bio": (side or {}).get("bio", ""),
            "photo": f"ar-{aid}" if side and side.get("photo") else "",
            "links": {p: link_view(p, r["ref"], r["online_name"], r["chosen_by"]) if r["ref"] else None for p, r in links.items()},
        })

    async def artist_online(request: Request, who: Any) -> Response:
        """四家上的这位歌手，和曲库合成一份全集。
        library=曲库歌手编号（网易云、QQ 按记下的关联或自动找）；或者 provider + id + name（从网上点进来的歌手）。
        sources=要哪几家（默认四家都要）：页面先要网易云和 QQ 画出来，再要全部补上酷我和 YouTube Music。"""
        q = request.query_params
        lib_id = str(q.get("library") or "").strip()
        given_p, given_ref = str(q.get("provider") or "").strip().lower(), str(q.get("id") or "").strip().removeprefix("qq:")
        name = " ".join(str(q.get("name") or "").split())[:150]
        want = [s for s in str(q.get("sources") or ",".join(SOURCES)).split(",") if s in SOURCES] or list(SOURCES)
        deep = q.get("deep") != "0"
        more_pages = MORE_STEP_PAGES if q.get("more") == "1" else 0
        oc = await music_online._online_for_server(music_ctx)  # noqa: SLF001
        if oc is None:
            return http_core._json(200, {"available": False, "links": {}, "songs": [], "albums": []})
        idx = await music_online.library_index(music_ctx)
        lib_songs: list[dict[str, Any]] = []
        lib_albums: list[dict[str, Any]] = []
        refs: dict[str, tuple[str, str, str]] = {}           # provider → (ref, 网上的名字, 谁定的)
        if given_p in CATALOG and given_ref:
            refs[given_p] = (given_ref, name, "page")
        if lib_id:
            lib_id = music.check_id(lib_id)
            conf = await music_ctx._music_conf()  # noqa: SLF001
            if not conf.ready:
                return http_core._json(409, {"error": "music_off", "detail": "还没连上音乐库"})
            async with music_ctx._music_client(conf) as c:  # noqa: SLF001
                base = await c.artist(lib_id)
                lib_songs, _ = await library_songs(c, base, getattr(http_core.state.settings, "navidrome_db", "") or "", idx)
            lib_albums = base["albums"]
            name = str(base["artist"].get("name") or "") or name
        async with oc:
            async def _probe_catalog(prov: str) -> tuple[str, dict[str, Any] | None, bool]:
                try:
                    return prov, await find_online_artist(oc, prov, name), True
                except LookupFailed:
                    return prov, None, False

            if lib_id:
                async with http_core.state.pool.acquire() as conn:
                    saved = await get_links(conn, lib_id)
                to_find: list[str] = []
                for prov in CATALOG:
                    if prov not in want or prov in refs:
                        continue
                    row = saved.get(prov)
                    if row and (row["ref"] or row["chosen_by"] == "user" or row["fresh"]):
                        if row["ref"]:
                            refs[prov] = (row["ref"], row["online_name"], row["chosen_by"])
                        continue
                    to_find.append(prov)
                if to_find:
                    # 先释放 PG 连接再并发发外网查关联，拿到结果后再短借连接落库
                    probed = await asyncio.gather(*(_probe_catalog(p) for p in to_find))
                    to_save = [(p, found) for p, found, ok in probed if ok]
                    if to_save and viewer.writes_allowed():
                        async with http_core.state.pool.acquire() as conn:
                            for prov, found in to_save:
                                await save_link(conn, lib_id, name, prov, found["ref"] if found else "", found["name"] if found else "", "auto")
                    for prov, found in to_save:
                        if found:
                            refs[prov] = (found["ref"], found["name"], "auto")
            elif name:
                to_find = [prov for prov in CATALOG if prov in want and prov not in refs]
                if to_find:
                    for prov, found, _ok in await asyncio.gather(*(_probe_catalog(p) for p in to_find)):
                        if found:
                            refs[prov] = (found["ref"], found["name"], "auto")
            jobs = {prov: catalog_works(oc, prov, refs[prov][0], deep, more_pages=more_pages) for prov in CATALOG if prov in want and prov in refs}
            jobs |= {prov: name_works(oc, prov, name, more_pages=more_pages) for prov in SOURCES if prov not in CATALOG and prov in want and name}
            got = dict(zip(jobs, await asyncio.gather(*jobs.values())))
        songs = merge_songs(lib_songs, {p: w["songs"] for p, w in got.items()}, idx)
        albums = merge_albums(lib_albums, [a for p in CATALOG for a in (got.get(p) or {}).get("albums", [])])
        dated = [a for a in albums if len(str(a.get("releaseDate") or "")) > 4]
        latest = max(dated, key=lambda a: str(a["releaseDate"]), default=None)
        photo = next((got[p]["photo"] for p in CATALOG if p in got and got[p]["photo"]), "")
        bio = next((got[p]["bio"] for p in CATALOG if p in got and got[p]["bio"]), "")
        return http_core._json(200, {
            "available": True,
            "name": name,
            "links": {p: link_view(p, *refs[p]) for p in refs},
            "sources": {p: {"songs": len(w["songs"]), "more": bool(w["more"]), "partial": bool(w.get("partial"))} for p, w in got.items()},
            "hasMore": any(bool(w.get("more")) for w in got.values()),
            "partial": any(w.get("partial") for w in got.values()),
            "songs": songs,
            "albums": albums,
            "latest": latest,
            "photo": photo,
            "bio": bio,
            "stats": {"songs": len(songs), "inLibrary": sum(1 for s in songs if s["inLibrary"]),
                      "plays": sum(s["plays"] for s in songs), "albums": len(albums)},
        })

    async def artist_link(request: Request, who: Any) -> Response:
        """换网易云或 QQ 上对应的那位歌手：{library, provider, id, online_name} 指定一位；{library, provider, off: true} 这一家不关联；
        {library, provider, auto: true} 重新自动找。"""
        b = await http_core._body(request)  # noqa: SLF001
        lib_id = music.check_id(str(b.get("library") or ""))
        provider = str(b.get("provider") or "").lower()
        if provider not in CATALOG:
            raise ValueError("只能关联网易云或 QQ 音乐上的歌手")
        name = str(b.get("name") or "")[:200]
        async with http_core.state.pool.acquire() as conn:
            prev = await conn.fetchrow("SELECT ref FROM music_artist_links WHERE library_id=$1 AND provider=$2", lib_id, provider)
            old_ref = str(prev["ref"]) if prev and prev["ref"] else ""
            if b.get("auto"):
                await conn.execute("DELETE FROM music_artist_links WHERE library_id=$1 AND provider=$2", lib_id, provider)
                invalidate_online_cache(provider, old_ref)
                return http_core._json(200, {"ok": True, "link": None})
            if b.get("off"):
                await save_link(conn, lib_id, name, provider, "", "", "user")
                invalidate_online_cache(provider, old_ref)
                return http_core._json(200, {"ok": True, "link": None})
            ref = str(b.get("id") or "").strip().removeprefix("qq:")
            if not ref or len(ref) > 64:
                raise ValueError("要选一位歌手")
            online_name = str(b.get("online_name") or "")[:200]
            await save_link(conn, lib_id, name, provider, ref, online_name, "user")
            invalidate_online_cache(provider, old_ref)
            invalidate_online_cache(provider, ref)
            return http_core._json(200, {"ok": True, "link": link_view(provider, ref, online_name, "user")})

    async def artist_lookup(request: Request, who: Any) -> Response:
        """按名字找一位歌手：曲库里有就给曲库的编号，没有再找网易云、QQ 上同名的，还找不到就查酷我与 YouTube Music，不让纯 YT/酷我歌手成死胡同。"""
        name = " ".join(str(request.query_params.get("name") or "").split())[:150]
        if not name:
            raise ValueError("要给歌手名字")
        want = name_key(name)
        conf = await music_ctx._music_conf()  # noqa: SLF001
        if conf.ready:
            async with music_ctx._music_client(conf) as c:  # noqa: SLF001
                try:
                    found = (await c.search(name)).get("artists") or []
                except music.MusicError:
                    found = []
            hit = next((a for a in found if name_key(a.get("name")) == want), None)
            if hit:
                return http_core._json(200, {"library": {"id": hit["id"], "name": hit.get("name") or name}, "online": None})
        oc = await music_online._online_for_server(music_ctx)  # noqa: SLF001
        online = None
        if oc is not None:
            async with oc:
                online = await lookup_online_artist_concurrent(oc, name)
        return http_core._json(200, {"library": None,
                                  "online": {"provider": online["provider"], "id": online["ref"], "name": online["name"]} if online else None})

    return [
        Route("/api/music/artist-page/{item_id}", api("read")(artist_page)),
        Route("/api/music/artist-online", api("read")(artist_online)),
        Route("/api/music/artist-link", api("write")(artist_link), methods=["POST"]),
        Route("/api/music/artist-lookup", api("read")(artist_lookup)),
    ]
