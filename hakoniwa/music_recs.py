"""听歌推荐管线（2026-11-18，2026-11-23 重构）：各家出候选 → 统一查重/过滤 → 按听歌记录打分 → 交给模型挑。

1. 出候选（每一路叫一个 route）：曲库的几类、YT Music 首页/为你混合/电台、网易云每日推荐/私人漫游/探索、
   常听歌手在四音源（netease/qq/kuwo/youtube）上的歌。哪一路取不到不影响别的。
2. 合并与查重：复用 music_match.Index 统一查重（曲库已有则换成曲库那一份，不再设硬截断上限）。
3. 过滤：复用 music_match.is_non_song（只挡纯伴奏、一小时直播/超长合集、MC/谈话；放行 TV Size、正规长曲和无时长在线歌）。
   music_avoid 同时过滤在线候选与曲库里的同曲其他版本。
4. 打分与配批：按推荐风格（熟悉 / 平衡 / 探索）和听歌记录打分，减少多余硬裁切，把真实信号交给模型挑。
"""

from __future__ import annotations

import asyncio
import math
import sqlite3
import time
from collections import Counter
from typing import Any

from . import music, music_match

# 统一复用 music_match 单一真源（保留导出名兼容旧调用方）
SOURCES = music_match.SOURCES
ALL_SOURCES = ",".join(SOURCES)
_TAIL_GROUP = music_match._TAIL_GROUP  # noqa: SLF001
key = music_match.key
is_junk = music_match.is_non_song
split_title = music_match.split_title
loose_title = music_match.loose_title
artist_keys = music_match.artist_keys
song_key = music_match.song_key

# 每一路：给模型看的叫法、起始权重。权重之后按命中率调（route_weights）。
ROUTES: dict[str, tuple[str, float]] = {
    "lib_artist": ("常听歌手", 1.0),
    "lib_starred_old": ("收藏里很久没听的", 1.0),
    "lib_starred": ("收藏", 0.9),
    "lib_elsewhere": ("别的设备上常听、箱庭里没放过", 1.0),
    "lib_random": ("曲库随机", 0.4),
    "ytm_radio": ("YT Music 按正在放的这首起的电台", 1.1),
    "ytm_mix": ("YT Music 为你混合", 1.0),
    "ytm_home": ("YT Music 首页推荐", 0.9),
    "ne_daily": ("网易云每日推荐", 0.8),
    "ne_fm": ("网易云私人漫游", 0.7),
    "artist_new": ("常听歌手在别的音源上的歌", 1.0),
    "ne_explore": ("网易云漫游·探索", 0.9),
}
# 推荐风格（听歌页上的切换）：熟悉 = 待在常听的里面；平衡 = 多数熟悉、留几首新的；探索 = 以没听过的、尤其是没听过的歌手为主。
STYLE_KEY = "music.rec_style"
STYLES: dict[str, dict[str, Any]] = {
    "familiar": {"label": "熟悉", "hint": "待在常听的里面", "novel_share": 0.15, "aff": 1.4, "new_artist": -0.4, "per_artist": 12},
    "balanced": {"label": "平衡", "hint": "多数熟悉，留几首新的", "novel_share": 0.4, "aff": 1.2, "new_artist": 0.0, "per_artist": 12},
    "explore": {"label": "探索", "hint": "多带没听过的歌手", "novel_share": 0.75, "aff": 0.3, "new_artist": 0.8, "per_artist": 6},
}
DEFAULT_STYLE = "balanced"
EXPLORE_FM_CALLS = 3       # 探索时向网易云的探索漫游多要几次（一次只给两三首）
EXPLORE_RADIO_SEEDS = 2    # 探索时另拿几首他最近听完的歌各起一个电台，把相邻的歌手带进来
POOL = 48                  # 交给模型的候选数
NOVEL_SHARE = 0.4          # 默认没听过的占比参考
PER_ARTIST = 12            # 同一位歌手在单批里的软上限
ROUTE_TIMEOUT = 10.0       # 每一路最多等多久：超时用上一次取到的，没有就算这一路没料
ARTIST_SEARCHES = 2        # 每次去四音源找几位常听歌手的歌

_TTL = {"ytm_home": 1200.0, "ytm_mix": 1200.0, "ytm_radio": 600.0, "ne_daily": 3600.0, "ne_fm": 120.0, "ne_explore": 0.0, "artist_new": 6 * 3600.0}
_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_CACHE_MAX = 200


# ---------- 听歌记录里的信号 ----------

def signals(plays: list[dict[str, Any]], library: dict[str, Any] | None = None, elsewhere: dict[str, Any] | None = None) -> dict[str, Any]:
    """从播放明细（music_history.plays_since 的行）算每位歌手、每首歌听完和切掉了几次。
    曲库的播放次数和别的设备上的记录只知道「听了」，折半算进歌手的听完数。"""
    artists: dict[str, Counter[str]] = {}
    songs: dict[tuple[str, str], Counter[str]] = {}
    for p in plays:
        title, performer = split_title(p.get("title") or "", p.get("artist") or "")
        outcome = str(p.get("outcome") or "")
        aks = artist_keys(performer)
        for ak in aks:
            artists.setdefault(ak, Counter())[outcome] += 1
        if aks:
            songs.setdefault((key(title), aks[0]), Counter())[outcome] += 1
    for src in ((library or {}).get("frequent_artists") or [], (elsewhere or {}).get("top_artists") or []):
        for a in src:
            for ak in artist_keys(a.get("artist") or ""):
                artists.setdefault(ak, Counter())["elsewhere"] += int(a.get("plays") or 0)
    top = max((c["finished"] + 0.5 * c["elsewhere"] for c in artists.values()), default=0.0)
    return {"artists": artists, "songs": songs, "top": top}


def style_of(value: Any) -> str:
    return value if value in STYLES else DEFAULT_STYLE


async def get_style(conn: Any) -> str:
    return style_of(await conn.fetchval("SELECT value FROM settings WHERE key=$1", STYLE_KEY))


async def set_style(conn: Any, style: str, who: str) -> str:
    if style not in STYLES:
        raise ValueError("推荐风格只能是 " + " / ".join(STYLES))
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""", STYLE_KEY, style, who)
    return style


def knows_artist(sig: dict[str, Any], artist: str, title: str = "") -> bool:
    """他的听歌记录里出现过这位歌手没有（合唱里有一位出现过就算）。"""
    cand = artist_keys(artist)
    hay = key(artist) + "|" + key(title)
    return any(ak in cand or (len(ak) >= 3 and ak in hay) for ak in sig["artists"])


def affinity(sig: dict[str, Any], artist: str, title: str = "") -> float:
    """这位歌手和他有多亲：0 到 1 是听完得多，负数是放了几次大多被切掉。合唱取最亲的那位；
    歌手栏对不上时（视频标题里才写着是谁唱的）看歌名里有没有他常听的歌手。"""
    best, top = 0.0, float(sig.get("top") or 0)
    cand = artist_keys(artist)
    hay = key(artist) + "|" + key(title)
    for ak, c in sig["artists"].items():
        if ak not in cand and not (len(ak) >= 3 and ak in hay):
            continue
        plays = c["finished"] + c["skipped"] + c["partial"]
        if plays >= 3 and c["skipped"] / plays >= 0.6:
            return -0.5
        good = max(0.0, c["finished"] + 0.5 * c["elsewhere"] - 1.5 * c["skipped"])
        if top > 0 and good > 0:
            best = max(best, math.log1p(good) / math.log1p(top))
    return round(best, 3)


# ---------- 每一路推得准不准（按结果调权重） ----------

async def log_picks(conn: Any, owner: str, batch: str, songs: list[dict[str, Any]]) -> None:
    """她这一批排了哪些歌、各来自哪几路。之后和播放记录对一下，就知道每一路推的歌他听完了多少。"""
    rows = [(owner, batch, str(s.get("id") or ""), str(s.get("title") or "")[:200], str(s.get("artist") or "")[:200],
             [r for r in (s.get("routes") or []) if r in ROUTES], float(s.get("score") or 0), bool(s.get("novel")), bool(s.get("online")))
            for s in songs if s.get("id")]
    if rows:
        await conn.executemany(
            """INSERT INTO music_rec_picks(owner, batch, song_id, title, artist, routes, score, novel, online)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""", rows)


async def route_stats(conn: Any, owner: str, days: int = 30) -> dict[str, dict[str, int]]:
    """每一路最近推出去的歌里，放过的有几首、听完几首、切掉几首。一首歌几路同时推的，每一路都算。"""
    rows = await conn.fetch(
        """SELECT r.route, count(*) FILTER (WHERE p.outcome IS NOT NULL) AS played,
                  count(*) FILTER (WHERE p.outcome = 'finished') AS finished,
                  count(*) FILTER (WHERE p.outcome = 'skipped') AS skipped, count(*) AS picked
           FROM music_rec_picks k
           CROSS JOIN LATERAL unnest(k.routes) AS r(route)
           LEFT JOIN LATERAL (SELECT outcome FROM music_plays p WHERE p.owner = k.owner AND p.song_id = k.song_id AND p.queued_by = 'nijika'
                              AND p.started_at >= k.created_at AND p.started_at < k.created_at + interval '12 hours'
                              ORDER BY p.started_at LIMIT 1) p ON true
           WHERE k.owner = $1 AND k.created_at >= now() - make_interval(days => $2)
           GROUP BY r.route""", owner, days)
    return {r["route"]: {"picked": r["picked"], "played": r["played"], "finished": r["finished"], "skipped": r["skipped"]} for r in rows}


def route_weights(stats: dict[str, dict[str, int]]) -> dict[str, float]:
    """每一路的权重倍数（0.6 到 1.4）：听完的比例比平均高就多给一点，低就少给一点。放过的不到几首时基本不动。"""
    played = sum(s["played"] for s in stats.values())
    finished = sum(s["finished"] for s in stats.values())
    if played < 10:
        return {}
    base = max(0.05, finished / played)
    out = {}
    for route, s in stats.items():
        rate = (s["finished"] + 8 * base) / (s["played"] + 8)        # 样本少的往平均靠
        out[route] = round(min(1.4, max(0.6, rate / base)), 3)
    return out


# ---------- 各家平台的候选 ----------

async def _fetch(route: str, seed: str, call: Any) -> list[dict[str, Any]]:
    hit = _CACHE.get((route, seed))
    now = time.monotonic()
    if hit and now - hit[0] < _TTL.get(route, 600.0):
        return hit[1]
    try:
        page = await asyncio.wait_for(call(), ROUTE_TIMEOUT)
    except Exception:  # noqa: BLE001 哪一路取不到（没登录、超时、网关不通）都只是少一路
        return hit[1] if hit else []
    tracks = [t for t in (page.get("tracks") or []) if isinstance(t, dict)]
    for sec in page.get("sections") or []:
        tracks += [t for t in (sec.get("tracks") or []) if isinstance(t, dict)]
    if tracks and _TTL.get(route, 600.0) > 0:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]))
        _CACHE[(route, seed)] = (now, tracks)
    return tracks


async def online_candidates(online: Any, now_playing: dict[str, Any] | None, artists: list[str], rng: Any, *, style: str = DEFAULT_STYLE,
                            seeds: list[dict[str, Any]] | None = None) -> dict[str, list[dict[str, Any]]]:
    """向各家平台各要一批。返回 {route: 在线曲目}。online 是 music_online.OnlineClient；artists 是常听的歌手名。"""
    jobs: dict[str, Any] = {
        "ytm_home": _fetch("ytm_home", "", lambda: online.browse("ytm-home", {})),
        "ytm_mix": _fetch("ytm_mix", "", lambda: online.browse("ytm-mix", {})),
        "ne_daily": _fetch("ne_daily", "", lambda: online.browse("daily", {})),
        "ne_fm": _fetch("ne_fm", "", lambda: online.browse("fm", {})),
    }
    now = now_playing or {}
    seed_id = str(now.get("id") or "")
    seed_q = " ".join(f"{now.get('title') or ''} {now.get('artist') or ''}".split())[:150]
    if seed_id.startswith("online:youtube:"):
        vid = seed_id.split(":", 2)[2]
        jobs["ytm_radio"] = _fetch("ytm_radio", vid, lambda: online.browse("ytm-radio", {"id": vid}))
    elif seed_q:
        jobs["ytm_radio"] = _fetch("ytm_radio", seed_q, lambda: online.browse("ytm-radio", {"q": seed_q}))
    explore = style == "explore"
    if explore:
        # 探索：网易云的探索漫游多要几次；再拿几首他最近听完的歌各起一个电台，相邻的歌手从这里来。不去搜常听歌手的歌。
        for i in range(EXPLORE_FM_CALLS):
            jobs[f"ne_explore#{i}"] = _fetch("ne_explore", f"{time.monotonic():.0f}-{i}", lambda: online.browse("fm", {"mode": "EXPLORE"}))
        pool = [x for x in seeds or [] if x.get("title")]
        for i, x in enumerate(rng.sample(pool, min(EXPLORE_RADIO_SEEDS, len(pool)))):
            q = " ".join(f"{x.get('title') or ''} {x.get('artist') or ''}".split())[:150]
            jobs[f"ytm_radio#{i}"] = _fetch("ytm_radio", q, lambda q=q: online.browse("ytm-radio", {"q": q}))
    picked = rng.sample(artists, min(ARTIST_SEARCHES, len(artists))) if artists and not explore else []
    for i, name in enumerate(picked):
        jobs[f"artist_new#{i}"] = _fetch("artist_new", name, lambda name=name: online.search(name, kind="song", sources=ALL_SOURCES))
    done = await asyncio.gather(*jobs.values())
    out: dict[str, list[dict[str, Any]]] = {}
    for name, tracks in zip(jobs, done):
        route = name.split("#", 1)[0]
        if route == "artist_new":          # 搜歌手名会带出同名的歌、别人的歌：只留歌手对得上的
            want = {k for a in picked for k in artist_keys(a)}
            tracks = [t for t in tracks if want & set(artist_keys(split_title(t.get("title") or "", t.get("artist") or "")[1]))
                      or any(len(w) >= 3 and w in key(t.get("title")) for w in want)]
        out.setdefault(route, []).extend(tracks)
    return out


def library_lookup(rows: list[Any]) -> music_match.Index:
    """把曲库行构建成统一的 music_match.Index（查重单一真源）。"""
    return music_match.Index(rows)


_LOOKUPS: dict[str, tuple[float, music_match.Index]] = {}


def batch_library_songs(db_path: str, song_ids: list[str], user: str = "") -> dict[str, dict[str, Any]]:
    """一次性从本地 navidrome.db 批量查出多首曲库歌曲完整字段，彻底消灭 N+1 次 Subsonic getSong 请求。"""
    ids = list(dict.fromkeys(str(i) for i in song_ids if i))
    if not db_path or not ids:
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        with music.open_navidrome_ro(db_path, timeout=2) as db:
            mf = music._table_cols(db, "media_file")  # noqa: SLF001
            if "id" not in mf or "title" not in mf:
                return {}
            ann = music._table_cols(db, "annotation")  # noqa: SLF001
            uid = music._nd_user_id(db, user) if user else None  # noqa: SLF001
            fields = ["m.id AS id"]
            for col in (*music._MF_FIELDS, "genre"):  # noqa: SLF001
                if col in mf:
                    fields.append(f"m.{col} AS {col}")
            join = ""
            base_params: list[Any] = []
            if uid and {"item_id", "item_type", "user_id", "play_count"} <= ann:
                fields.append("COALESCE(a.play_count, 0) AS play_count")
                fields.append("COALESCE(a.starred, 0) AS starred" if "starred" in ann else "0 AS starred")
                fields.append("COALESCE(a.play_date, '') AS play_date" if "play_date" in ann else "'' AS play_date")
                join = "LEFT JOIN annotation a ON a.item_id = m.id AND a.item_type = 'media_file' AND a.user_id = ?"
                base_params.append(uid)
            else:
                fields.append("COALESCE(m.play_count, 0) AS play_count" if "play_count" in mf else "0 AS play_count")
                fields.append("COALESCE(m.starred, 0) AS starred" if "starred" in mf else "0 AS starred")
                fields.append("COALESCE(m.play_date, '') AS play_date" if "play_date" in mf else "'' AS play_date")
            missing_clause = " AND COALESCE(m.missing, 0) = 0" if "missing" in mf else ""
            db.row_factory = sqlite3.Row
            for start in range(0, len(ids), 400):
                chunk = ids[start:start + 400]
                ph = ",".join("?" for _ in chunk)
                rows = db.execute(
                    f"SELECT {', '.join(fields)} FROM media_file m {join} WHERE m.id IN ({ph}){missing_clause}",
                    [*base_params, *chunk],
                ).fetchall()
                for raw in rows:
                    row = dict(raw)
                    sid = str(row.get("id") or "")
                    if not sid:
                        continue
                    out[sid] = music._public_library_song(row) | {  # noqa: SLF001
                        "playCount": int(row.get("play_count") or 0),
                        "played": str(row.get("play_date") or ""),
                        "genre": str(row.get("genre") or ""),
                    }
    except sqlite3.Error:
        return {}
    return out


def lookup_cached(db_path: str, load_rows: Any = None, ttl: float = 600.0, *, user: str = "") -> music_match.Index | None:
    """曲库查重索引，优先复用 music_match.load（带时长与专辑）；自定义 load_rows 时走传入函数。"""
    if not db_path:
        return None
    if load_rows is None or getattr(load_rows, "__name__", "") == "local_library_rows":
        idx = music_match.load(db_path, user or "", ttl=ttl)
        if idx is not None:
            setattr(idx, "_recs_db", (db_path, user or ""))
            return idx
    hit = _LOOKUPS.get(db_path)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    rows = load_rows(db_path) if load_rows else []
    if not rows:
        return None
    idx = library_lookup(rows)
    setattr(idx, "_recs_db", (db_path, user or ""))
    _LOOKUPS[db_path] = (time.monotonic(), idx)
    return idx


# ---------- 合并、打分、配一批 ----------

def _status(song: dict[str, Any], heard: set[str], sig: dict[str, Any], long_ago: str) -> str:
    plays, played = int(song.get("playCount") or 0), str(song.get("played") or "")
    if song.get("online"):
        t, performer = split_title(song.get("title") or "", song.get("artist") or "")
        aks = artist_keys(performer)
        known = song["id"] in heard or bool(aks and sig["songs"].get((key(t), aks[0])))
        return "" if known else "没听过"
    if not plays and song["id"] not in heard:
        return "没听过"
    return "很久没听" if played and played < long_ago else ""


async def build(library_pool: list[dict[str, Any]], online_by_route: dict[str, list[dict[str, Any]]], *, sig: dict[str, Any],
                avoid: set[str], heard: set[str], long_ago: str, weights: dict[str, float] | None = None,
                lookup: music_match.Index | dict[str, list[tuple[str, str, str]]] | None = None, fetch_song: Any = None,
                avoided: list[dict[str, Any]] | None = None, limit: int = POOL, novel_share: float | None = None,
                style: str = DEFAULT_STYLE, db_path: str = "", db_user: str = "") -> list[dict[str, Any]]:
    """把曲库候选和各家的在线候选合成一批，按分数排好。每条带 routes、source（给模型看的来源）、status、score、novel。
    fetch_song(song_id) 取曲库里一首歌的资料：在线候选里曲库已有的，用它换成曲库那一份。"""
    weights = weights or {}
    mode = STYLES[style_of(style)]
    lib_index = music_match.Index.from_lookup(lookup)
    banned_ids = {str(a.get("id") or "") for a in (avoided or []) if a.get("id")}
    banned_keys = {song_key(a.get("title") or "", a.get("artist") or "") for a in (avoided or []) if a.get("title")}
    banned_items = [music_match.Item.of(a.get("title"), a.get("artist"), a.get("duration"), a.get("album") or "") for a in (avoided or []) if a.get("title")]

    def is_banned(song: dict[str, Any], *, video: bool = False) -> bool:
        sid = str(song.get("id") or "")
        if sid and (sid in avoid or sid in banned_ids):
            return True
        if not banned_items:
            return False
        if song_key(song.get("title") or "", song.get("artist") or "") in banned_keys:
            return True
        cand = music_match.Item.of(song.get("title"), song.get("artist"), song.get("duration"), song.get("album") or "", video=video)
        return any(music_match.same(cand, b) for b in banned_items)

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}

    def put(song: dict[str, Any], route: str) -> None:
        k = song_key(song.get("title") or "", song.get("artist") or "")
        if not k[0]:
            return
        cur = by_id.get(song["id"]) or merged.get(k)
        if cur is None:
            cur = merged[k] = by_id[song["id"]] = song | {"routes": []}
        elif cur.get("online") and not song.get("online"):       # 曲库里有的，用曲库那一份（音质和播放记录都在那边）
            routes = cur["routes"]
            cur.clear()
            cur.update(song | {"routes": routes})
            by_id[song["id"]] = cur
        if route not in cur["routes"]:
            cur["routes"].append(route)

    for s in library_pool:
        if not s.get("id") or is_banned(s):
            continue
        if music_match.is_non_song(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0) and int(s.get("playCount") or 0) < 3:
            continue
        put(s, s.get("route") or "lib_random")

    matched: dict[str, list[str]] = {}          # 曲库里已有的在线候选：曲库编号 → 推它的几路
    for route, tracks in online_by_route.items():
        for t in tracks:
            sid = str(t.get("id") or "")
            dur = float(t.get("duration") or 0)
            title = str(t.get("title") or "")
            if not sid or str(t.get("availability") or "") in ("unavailable", "blocked", "none"):
                continue
            if music_match.is_non_song(title, t.get("artist") or "", t.get("album") or "", dur):
                continue
            is_yt = str(t.get("provider") or "") == "youtube"
            if is_banned(t, video=is_yt):
                continue
            hit = lib_index.find_track(t) if lib_index else None
            if hit:
                lib_id = str(hit["id"])
                if not is_banned(hit):
                    matched.setdefault(lib_id, []).append(route)
                continue
            put(t | {"online": True}, route)

    if matched:
        want = [i for i in matched if i not in by_id]
        resolved: dict[str, dict[str, Any]] = {}
        recs_db = getattr(lib_index, "_recs_db", ("", "")) if lib_index is not None else ("", "")
        eff_db = db_path or recs_db[0]
        eff_user = db_user or recs_db[1]
        if want and eff_db:
            resolved = await asyncio.to_thread(batch_library_songs, eff_db, want, eff_user)
        missing = [i for i in want if i not in resolved]
        if missing and fetch_song:
            got = await asyncio.gather(*(fetch_song(i) for i in missing), return_exceptions=True)
            for lib_id, song in zip(missing, got):
                if isinstance(song, dict) and song.get("id"):
                    resolved[lib_id] = song
        for lib_id in want:
            song = resolved.get(lib_id)
            if isinstance(song, dict) and song.get("id") and not is_banned(song):
                for route in matched[lib_id]:
                    put(song, route)
    for lib_id, routes in matched.items():       # 本来就在曲库候选里的：记上平台也在推
        if lib_id in by_id:
            for route in routes:
                if route not in by_id[lib_id]["routes"]:
                    by_id[lib_id]["routes"].append(route)

    out = []
    for s in {id(v): v for v in merged.values()}.values():
        routes = s["routes"]
        title, performer = split_title(s.get("title") or "", s.get("artist") or "")
        aff = affinity(sig, performer, s.get("title") or "")
        aks = artist_keys(performer)
        hist = sig["songs"].get((key(title), aks[0])) if aks else None
        fin, skip = (hist["finished"], hist["skipped"]) if hist else (0, 0)
        score = max(ROUTES[r][1] * weights.get(r, 1.0) for r in routes)
        score += 0.4 * min(2, len({r.split("_", 1)[0] for r in routes}) - 1)       # 几家同时推荐
        new_artist = not knows_artist(sig, performer, s.get("title") or "")
        score += mode["aff"] * aff + (mode["new_artist"] if new_artist else 0.0) + min(0.4, 0.1 * fin) - (1.0 if skip >= 2 and not fin else 0.3 * skip)
        status = _status(s, heard, sig, long_ago)
        if new_artist and status == "没听过":
            status = "没听过，歌手也没听过"
        s.update(score=round(score, 3), status=status, novel=status.startswith("没听过"), new_artist=new_artist, online=bool(s.get("online")),
                 source="、".join(ROUTES[r][0] for r in routes) + ("；在线，不在曲库" if s.get("online") else ""))
        out.append(s)
    out.sort(key=lambda s: -s["score"])

    # 轻量配批：按推荐风格保留新旧空间与单歌手多样性，不过度硬切，把真实高分信号交给模型挑
    share = mode["novel_share"] if novel_share is None else novel_share
    novel_cap = round(limit * share)
    caps = {True: novel_cap, False: limit - novel_cap}
    picked: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    per_artist: Counter[str] = Counter()
    counts = {True: 0, False: 0}
    for s in out:
        ak = (artist_keys(split_title(s.get("title") or "", s.get("artist") or "")[1]) or [""])[0]
        if per_artist[ak] < mode["per_artist"] and counts[s["novel"]] < caps[s["novel"]]:
            per_artist[ak] += 1
            counts[s["novel"]] += 1
            picked.append(s)
        else:
            overflow.append(s)
    if len(picked) < limit:
        for s in overflow:
            if len(picked) >= limit:
                break
            ak = (artist_keys(split_title(s.get("title") or "", s.get("artist") or "")[1]) or [""])[0]
            if per_artist[ak] < mode["per_artist"]:
                per_artist[ak] += 1
                picked.append(s)
        if len(picked) < limit:
            picked_ids = {id(s) for s in picked}
            picked.extend([s for s in overflow if id(s) not in picked_ids][: limit - len(picked)])
    picked.sort(key=lambda s: -s["score"])
    return picked[:limit]
