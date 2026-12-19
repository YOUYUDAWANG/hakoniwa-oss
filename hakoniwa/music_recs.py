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
from datetime import datetime, timedelta, timezone
from typing import Any

from . import music, music_match, music_moment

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
    "lib_audio_vibe": ("氛围契合", 1.25),
    "lib_audio_sim": ("听感同频", 1.2),
    "lib_artist": ("常听歌手", 1.0),
    "lib_cluster": ("同风格曲库", 1.05),
    "lib_starred_old": ("收藏里很久没听的", 1.05),
    "lib_starred": ("收藏", 0.9),
    "lib_elsewhere": ("别的设备上常听、箱庭里没放过", 1.0),
    "lib_random": ("曲库随机", 0.4),
    "ytm_related": ("同频相关", 1.15),
    "ytm_artist_expand": ("同圈层新声", 1.05),
    "ytm_radio": ("YT Music 电台", 1.05),
    "ytm_native": ("YouTube Music 原生", 1.0),
    "ytm_mix": ("YT Music 为你混合", 0.95),
    "ytm_home": ("YT Music 首页推荐", 0.85),
    "ne_heart": ("网易云心动", 1.05),
    "ne_daily": ("网易云每日推荐", 0.95),
    "ne_fm": ("网易云私人漫游", 0.9),
    "artist_new": ("常听歌手在别的音源上的歌", 1.0),
    "ne_explore": ("网易云漫游·探索", 0.95),
    "prompt_search": ("按你描述找的", 1.2),
}
# 推荐风格（听歌页上的切换）：熟悉 = 待在常听的里面；平衡 = 多数熟悉、留几首新的；探索 = 以没听过的、尤其是没听过的歌手为主。
STYLE_KEY = "music.rec_style"
STYLES: dict[str, dict[str, Any]] = {
    "familiar": {"label": "熟悉", "hint": "待在常听的里面", "novel_share": 0.15, "aff": 1.4, "new_artist": -0.4, "per_artist": 12},
    "balanced": {"label": "平衡", "hint": "多数熟悉，留几首新的", "novel_share": 0.4, "aff": 1.2, "new_artist": 0.0, "per_artist": 12},
    "explore": {"label": "探索", "hint": "多带没听过的歌手", "novel_share": 0.75, "aff": 0.3, "new_artist": 0.8, "per_artist": 6},
}
DEFAULT_STYLE = "balanced"
EXPLORE_FM_CALLS = 2       # 探索时向网易云的探索漫游要多批（每批传 batches=4）
EXPLORE_RADIO_SEEDS = 2    # 探索时另拿几首他最近听完的歌各起一个电台，把相邻的歌手带进来
POOL = 48                  # 交给模型的候选数
NOVEL_SHARE = 0.4          # 默认没听过的占比参考
PER_ARTIST = 12            # 同一位歌手在单批里的软上限
ROUTE_TIMEOUT = 10.0       # 每一路最多等多久：超时用上一次取到的，没有就算这一路没料
ARTIST_SEARCHES = 2        # 每次去四音源找几位常听歌手的歌

_TTL = {
    "ytm_home": 1200.0,
    "ytm_mix": 1200.0,
    "ytm_radio": 600.0,
    "ytm_related": 1200.0,
    "ytm_artist_expand": 3600.0,
    "ne_daily": 3600.0,
    "ne_fm": 0.0,
    "ne_heart": 120.0,
    "ne_explore": 0.0,
    "artist_new": 6 * 3600.0,
    "prompt_search": 300.0,
}
_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_CACHE_MAX = 300


def reason_tag(song: dict[str, Any]) -> str:
    """给前端展示的极简人话标签（2~5 字），不再堆冗长来源列表或编造小作文。"""
    routes = set(song.get("routes") or [])
    if "lib_audio_vibe" in routes:
        return "氛围契合"
    if "lib_audio_sim" in routes:
        return "听感同频"
    if "prompt_search" in routes:
        return "按描述定调"
    if "lib_starred_old" in routes:
        return "久违红心"
    if "ytm_artist_expand" in routes or (song.get("new_artist") and song.get("novel")):
        return "同圈层新声"
    if "ytm_related" in routes:
        return "同频相关"
    if "ne_heart" in routes:
        return "网易云心动"
    if "ne_daily" in routes or "ne_fm" in routes or "ne_explore" in routes:
        return "网易云漫游"
    if "lib_elsewhere" in routes:
        return "他端常听"
    if "lib_cluster" in routes:
        return "同系曲库"
    if "lib_artist" in routes or "lib_starred" in routes:
        return "曲库常听"
    if "ytm_radio" in routes or "ytm_mix" in routes or "ytm_home" in routes:
        return "YTM 推荐"
    return "为你推荐"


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

async def log_picks(conn: Any, owner: str, batch: str, songs: list[dict[str, Any]], *, surface: str = "pick", station: str = "") -> str:
    """她这一批排了哪些歌、各来自哪几路。之后和播放记录对一下，就知道每一路推的歌他听完了多少。
    surface 是从哪个入口推给他的（SURFACES 里的一种），station 是哪个电台。每首歌在批次里排第几也记下：
    排在后面没放到的，不等于他不爱听。返回这一批的编号，调用方把它带给网页，网页报播放时再带回来。"""
    rows = [(owner, batch, str(s.get("id") or ""), str(s.get("title") or "")[:200], str(s.get("artist") or "")[:200],
             [r for r in (s.get("routes") or []) if r in ROUTES], float(s.get("score") or 0), bool(s.get("novel")), bool(s.get("online")),
             surface if surface in SURFACES else "pick", str(station or "")[:120], slot)
            for slot, s in enumerate(songs, 1) if s.get("id")]
    if rows:
        await conn.executemany(
            """INSERT INTO music_rec_picks(owner, batch, song_id, title, artist, routes, score, novel, online, surface, station, slot)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)""", rows)
    return batch


# 这一批歌是从哪儿推给他的。pick 是原来的默认值：对话里让她排的那一批。
SURFACES = ("pick", "nijika", "radio", "radio_feedback", "foryou_fresh", "foryou_daily")


def tag_batch(songs: list[dict[str, Any]], batch: str, surface: str) -> list[dict[str, Any]]:
    """把批次编号和来处写到每首歌上，交给网页。网页放完一首报上来时原样带回，这里就能认出它是哪一批推的。"""
    return [s | {"recBatch": batch, "recSurface": surface} if isinstance(s, dict) else s for s in songs]


PRESENTED_MAX_ITEMS = 50


async def mark_presented(conn: Any, owner: str, items: list[dict[str, Any]]) -> int:
    """幂等标记「某批里的某首歌已真正呈现给用户」（只在真实列表渲染或实际起播时上报，生成批次时绝不调）。"""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in (items or [])[:PRESENTED_MAX_ITEMS]:
        if not isinstance(raw, dict):
            continue
        batch = str(raw.get("batch") or raw.get("rec_batch") or "").strip()[:64]
        sid = str(raw.get("song_id") or raw.get("songId") or "").strip()[:160]
        if not batch or not sid or (batch, sid) in seen:
            continue
        seen.add((batch, sid))
        pairs.append((batch, sid))
    if not pairs:
        return 0
    batches = [b for b, _ in pairs]
    sids = [s for _, s in pairs]
    rows = await conn.fetch(
        """UPDATE music_rec_picks k
              SET presented_at = now()
             FROM unnest($2::text[], $3::text[]) AS v(batch, song_id)
            WHERE k.owner = $1 AND k.batch = v.batch AND k.song_id = v.song_id AND k.presented_at IS NULL
            RETURNING k.id""",
        owner, batches, sids,
    )
    return len(rows)


async def route_stats(conn: Any, owner: str, days: int = 30) -> dict[str, dict[str, int]]:
    """每一路最近推出去的歌里，放过的有几首、听完几首、切掉几首。一首歌几路同时推的，每一路都算。
    推出去以后他放没放：新记录按批次对（播放记录上带着同一批的编号）；没记批次的旧记录还按原来的办法，
    认这批推出去之后 12 小时内放的同一首歌。"""
    rows = await conn.fetch(
        """SELECT r.route, count(*) FILTER (WHERE p.outcome IS NOT NULL) AS played,
                  count(*) FILTER (WHERE p.outcome = 'finished') AS finished,
                  count(*) FILTER (WHERE p.outcome = 'skipped') AS skipped, count(*) AS picked
           FROM music_rec_picks k
           CROSS JOIN LATERAL unnest(k.routes) AS r(route)
           LEFT JOIN LATERAL (
                (SELECT p.outcome, 0 AS best FROM music_plays p
                  WHERE p.owner = k.owner AND p.rec_batch = k.batch AND p.song_id = k.song_id
                  ORDER BY p.started_at LIMIT 1)
                UNION ALL
                -- 老的播放记录上没带批次：还按原来的办法，认这批推出去之后 12 小时内她排的同一首歌
                (SELECT p.outcome, 1 AS best FROM music_plays p
                  WHERE p.owner = k.owner AND p.song_id = k.song_id AND p.queued_by = 'nijika' AND p.rec_batch = ''
                    AND p.started_at >= k.created_at AND p.started_at < k.created_at + interval '12 hours'
                  ORDER BY p.started_at LIMIT 1)
                ORDER BY best LIMIT 1) p ON true
           WHERE k.owner = $1 AND k.created_at >= now() - make_interval(days => $2)
           GROUP BY r.route""", owner, days)
    return {r["route"]: {"picked": r["picked"], "played": r["played"], "finished": r["finished"], "skipped": r["skipped"]} for r in rows}


async def surface_stats(conn: Any, owner: str, days: int = 30) -> dict[str, dict[str, int]]:
    """各个入口推荐 4 层归因统计（按批次对，只算记了批次的新记录）：
    generated(=picked) 生成数 / presented 真实呈现数 / chosen 用户主动点播数(started_by='user') / played & finished & skipped 播放结果。
    历史未上报呈现的批次 presented 诚实为 0，推了没看或没放的不当作不爱听。"""
    rows = await conn.fetch(
        """SELECT k.surface,
                  count(*) AS picked,
                  count(k.presented_at) AS presented,
                  count(DISTINCT k.batch) AS batches,
                  count(p.outcome) AS played,
                  count(*) FILTER (WHERE p.started_by = 'user') AS chosen,
                  count(*) FILTER (WHERE p.outcome = 'finished') AS finished,
                  count(*) FILTER (WHERE p.outcome = 'skipped') AS skipped
           FROM music_rec_picks k
           LEFT JOIN LATERAL (SELECT p.outcome, p.started_by FROM music_plays p
                               WHERE p.owner = k.owner AND p.rec_batch = k.batch AND p.song_id = k.song_id
                               ORDER BY p.started_at LIMIT 1) p ON true
           WHERE k.owner = $1 AND k.created_at >= now() - make_interval(days => $2)
           GROUP BY k.surface""", owner, days)
    return {
        r["surface"]: {
            "picked": r["picked"],
            "generated": r["picked"],
            "presented": r["presented"],
            "chosen": r["chosen"],
            "batches": r["batches"],
            "played": r["played"],
            "finished": r["finished"],
            "skipped": r["skipped"],
        }
        for r in rows
    }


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

async def _fetch_page(route: str, seed: str, call: Any, *, bypass_cache: bool = False) -> dict[str, Any]:
    hit = None if bypass_cache else _CACHE.get((route, seed))
    now = time.monotonic()
    if hit and now - hit[0] < _TTL.get(route, 600.0):
        return {"tracks": hit[1], "artists": []}
    try:
        page = await asyncio.wait_for(call(), ROUTE_TIMEOUT)
    except Exception:  # noqa: BLE001 哪一路取不到（没登录、超时、网关不通）都只是少一路
        fallback = _CACHE.get((route, seed))
        return {"tracks": fallback[1], "artists": []} if fallback else {"tracks": [], "artists": []}
    tracks = [t for t in (page.get("tracks") or []) if isinstance(t, dict)]
    for sec in page.get("sections") or []:
        tracks += [t for t in (sec.get("tracks") or []) if isinstance(t, dict)]
    artists = [a for a in (page.get("artists") or []) if isinstance(a, dict)]
    if tracks and _TTL.get(route, 600.0) > 0:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]))
        _CACHE[(route, seed)] = (now, tracks)
    return {"tracks": tracks, "artists": artists}


async def _fetch(route: str, seed: str, call: Any, *, bypass_cache: bool = False) -> list[dict[str, Any]]:
    return (await _fetch_page(route, seed, call, bypass_cache=bypass_cache))["tracks"]


def _seed_query(song: dict[str, Any] | None) -> tuple[str, str]:
    s = song or {}
    sid = str(s.get("id") or "")
    vid = sid.split(":", 2)[2] if sid.startswith("online:youtube:") else ""
    q = " ".join(f"{s.get('title') or ''} {s.get('artist') or ''}".split())[:150]
    return vid, q


async def online_candidates(online: Any, now_playing: dict[str, Any] | None, artists: list[str], rng: Any, *, style: str = DEFAULT_STYLE,
                            seeds: list[dict[str, Any]] | None = None, bypass_cache: bool = False,
                            ne_mode: str = "", ne_submode: str = "", extra_queries: list[str] | None = None,
                            include_home: bool = True, include_heart: bool = True) -> dict[str, list[dict[str, Any]]]:
    """向各家平台并发要候选：YTM 相关曲目/相似歌手扩圈/电台/为你混合/首页 + 网易云心动/日推/多批漫游 + 定调搜索。"""
    jobs: dict[str, Any] = {}
    if include_home:
        jobs["ytm_home"] = _fetch("ytm_home", "", lambda: online.browse("ytm-home", {}), bypass_cache=bypass_cache)
        jobs["ytm_mix"] = _fetch("ytm_mix", "", lambda: online.browse("ytm-mix", {}), bypass_cache=bypass_cache)
        jobs["ne_daily"] = _fetch("ne_daily", "", lambda: online.browse("daily", {}), bypass_cache=bypass_cache)
    fm_params: dict[str, str] = {"batches": "4"}
    if ne_mode:
        fm_params["mode"] = ne_mode
    if ne_submode:
        fm_params["submode"] = ne_submode
    jobs["ne_fm"] = _fetch("ne_fm", f"{ne_mode}:{ne_submode}:{time.monotonic():.0f}", lambda p=fm_params: online.browse("fm", p), bypass_cache=True)
    if include_heart:
        jobs["ne_heart"] = _fetch("ne_heart", f"heart-{rng.randint(0, 3)}" if bypass_cache else "heart", lambda: online.browse("heart", {}), bypass_cache=bypass_cache)

    vid, seed_q = _seed_query(now_playing)
    rel_jobs: dict[str, Any] = {}
    if vid:
        jobs["ytm_radio"] = _fetch("ytm_radio", vid, lambda v=vid: online.browse("ytm-radio", {"id": v}), bypass_cache=bypass_cache)
        rel_jobs["ytm_related#now"] = _fetch_page("ytm_related", vid, lambda v=vid: online.browse("ytm-related", {"id": v}), bypass_cache=bypass_cache)
    elif seed_q:
        jobs["ytm_radio"] = _fetch("ytm_radio", seed_q, lambda q=seed_q: online.browse("ytm-radio", {"q": q}), bypass_cache=bypass_cache)
        rel_jobs["ytm_related#now"] = _fetch_page("ytm_related", seed_q, lambda q=seed_q: online.browse("ytm-related", {"q": q}), bypass_cache=bypass_cache)

    # 会话/最近听完的种子起 YTM 相关推荐与电台（比单一首页精准得多）
    seed_pool = [x for x in (seeds or []) if x.get("title")]
    seed_take = min(EXPLORE_RADIO_SEEDS if style == "explore" else 2, len(seed_pool))
    chosen_seeds = rng.sample(seed_pool, seed_take) if seed_take else []
    for i, x in enumerate(chosen_seeds):
        svid, sq = _seed_query(x)
        if svid:
            jobs[f"ytm_radio#{i}"] = _fetch("ytm_radio", svid, lambda v=svid: online.browse("ytm-radio", {"id": v}), bypass_cache=bypass_cache)
            rel_jobs[f"ytm_related#{i}"] = _fetch_page("ytm_related", svid, lambda v=svid: online.browse("ytm-related", {"id": v}), bypass_cache=bypass_cache)
        elif sq:
            jobs[f"ytm_radio#{i}"] = _fetch("ytm_radio", sq, lambda q=sq: online.browse("ytm-radio", {"q": q}), bypass_cache=bypass_cache)
            rel_jobs[f"ytm_related#{i}"] = _fetch_page("ytm_related", sq, lambda q=sq: online.browse("ytm-related", {"q": q}), bypass_cache=bypass_cache)

    explore = style == "explore"
    if explore:
        for i in range(EXPLORE_FM_CALLS):
            jobs[f"ne_explore#{i}"] = _fetch("ne_explore", f"{time.monotonic():.0f}-{i}", lambda: online.browse("fm", {"mode": "EXPLORE", "batches": "3"}), bypass_cache=True)

    picked = rng.sample(artists, min(ARTIST_SEARCHES, len(artists))) if artists and not explore else []
    for i, name in enumerate(picked):
        jobs[f"artist_new#{i}"] = _fetch("artist_new", name, lambda name=name: online.search(name, kind="song", sources=ALL_SOURCES), bypass_cache=bypass_cache)

    for i, eq in enumerate((extra_queries or [])[:4]):
        q = str(eq or "").strip()[:120]
        if q:
            jobs[f"prompt_search#{i}"] = _fetch("prompt_search", q, lambda q=q: online.search(q, kind="song", sources=ALL_SOURCES), bypass_cache=bypass_cache)

    done_jobs, done_rel = await asyncio.gather(
        asyncio.gather(*jobs.values()) if jobs else asyncio.sleep(0, result=[]),
        asyncio.gather(*rel_jobs.values()) if rel_jobs else asyncio.sleep(0, result=[]),
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for name, tracks in zip(jobs, done_jobs):
        route = name.split("#", 1)[0]
        if route == "artist_new":          # 搜歌手名会带出同名的歌、别人的歌：只留歌手对得上的
            want = {k for a in picked for k in artist_keys(a)}
            tracks = [t for t in tracks if want & set(artist_keys(split_title(t.get("title") or "", t.get("artist") or "")[1]))
                      or any(len(w) >= 3 and w in key(t.get("title")) for w in want)]
        out.setdefault(route, []).extend(tracks)

    # 收集 YTM related 的相关曲目与相似歌手，顺藤摸瓜扩圈 1~2 位相似歌手的热门曲
    sim_artists: list[dict[str, Any]] = []
    seen_ar: set[str] = set()
    for page in done_rel:
        out.setdefault("ytm_related", []).extend(page.get("tracks") or [])
        for a in page.get("artists") or []:
            aid = str(a.get("id") or "")
            if aid and aid not in seen_ar:
                seen_ar.add(aid)
                sim_artists.append(a)
    if sim_artists:
        known_set = {k for a in (artists or []) for k in artist_keys(a)}
        fresh_ar = [a for a in sim_artists if not (set(artist_keys(a.get("name") or a.get("title") or "")) & known_set)]
        expand_pool = fresh_ar if (explore and fresh_ar) else sim_artists
        expand_pick = rng.sample(expand_pool, min(2, len(expand_pool)))
        expand_done = await asyncio.gather(
            *(_fetch("ytm_artist_expand", str(a["id"]), lambda aid=str(a["id"]): online.browse("ytm-artist-top", {"id": aid}), bypass_cache=bypass_cache) for a in expand_pick),
            return_exceptions=True,
        )
        for trs in expand_done:
            if isinstance(trs, list):
                out.setdefault("ytm_artist_expand", []).extend(trs)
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

_FSRS_DECAY = -0.1542
_FSRS_FACTOR = 0.9 ** (1.0 / _FSRS_DECAY) - 1.0


def _parse_played_at(raw: Any) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def fsrs_rediscovery_delta(
    song: dict[str, Any],
    fin: int,
    skip: int,
    *,
    now: datetime | None = None,
) -> float:
    """结合 FSRS 幂律遗忘提取率与 48h 短期听觉饱和冷却的打分修正（零新增依赖/表）。"""
    played_dt = _parse_played_at(song.get("played"))
    if played_dt is None:
        return 0.0
    ref_now = now if now is not None else datetime.now(timezone.utc)
    elapsed_days = (ref_now - played_dt).total_seconds() / 86400.0
    if elapsed_days < 0.0:
        return 0.0
    if elapsed_days < 2.0:
        return -0.38 * (1.0 - elapsed_days / 2.0)
    play_count = int(song.get("playCount") or 0)
    starred = bool(song.get("starred"))
    if (fin >= 2 or play_count >= 3 or starred) and skip <= fin:
        eng = max(fin, play_count // 2)
        stability = 4.0 + 2.5 * min(6, eng) + (6.0 if starred else 0.0)
        retrievability = (1.0 + _FSRS_FACTOR * elapsed_days / stability) ** _FSRS_DECAY
        strength = min(1.0, (eng + (2 if starred else 0)) / 6.0)
        return 0.38 * (1.0 - retrievability) * strength
    return 0.0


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


def loose_key(song: dict[str, Any]) -> tuple[str, str]:
    return song_key(song.get("title") or "", song.get("artist") or "")


def interleave_diverse(songs: list[dict[str, Any]], *, min_artist_gap: int = 4, min_title_gap: int = 8) -> list[dict[str, Any]]:
    """按得分顺滑排布，同时确保同一歌手至少间隔 min_artist_gap 首、同原曲翻唱不扎堆出现。"""
    rem = list(songs)
    out: list[dict[str, Any]] = []
    recent_artists: list[str] = []
    recent_titles: list[str] = []

    def _keys(s: dict[str, Any]) -> tuple[str, str]:
        t, perf = split_title(s.get("title") or "", s.get("artist") or "")
        return (artist_keys(perf) or [""])[0], key(loose_title(t))

    while rem:
        pick_idx = -1
        for idx, s in enumerate(rem):
            ak, tk = _keys(s)
            if ak and ak in recent_artists[-min_artist_gap:]:
                continue
            if tk and tk in recent_titles[-min_title_gap:]:
                continue
            pick_idx = idx
            break
        if pick_idx < 0:
            # 实在避不开时，退而选距离上次同歌手最远的那首
            best_idx, best_dist = 0, -1
            for idx, s in enumerate(rem):
                ak, _ = _keys(s)
                if not ak or ak not in recent_artists:
                    best_idx = idx
                    break
                dist = recent_artists[::-1].index(ak)
                if dist > best_dist:
                    best_dist, best_idx = dist, idx
            pick_idx = best_idx
        chosen = rem.pop(pick_idx)
        out.append(chosen)
        ak, tk = _keys(chosen)
        recent_artists.append(ak)
        recent_titles.append(tk)
    return out


SESSION_SKIP_HOURS = 2.0


def recent_session_skips(
    recent: list[dict[str, Any]] | None,
    now: datetime | None = None,
    *,
    extra: list[dict[str, Any]] | None = None,
    window_hours: float = SESSION_SKIP_HOURS,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """把客户端上报的 session_skipped 与最近 window_hours 小时内切掉的记录合为一份去重列表。"""
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref - timedelta(hours=window_hours)
    ceiling = ref + timedelta(minutes=5)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def push(sid: str, title: str, artist: str) -> None:
        if not sid and not title:
            return
        sig_key = (sid, key(title), key(artist))
        if sig_key in seen:
            return
        seen.add(sig_key)
        out.append({"id": sid, "title": title, "artist": artist})

    for item in extra or []:
        if isinstance(item, dict):
            push(str(item.get("id") or item.get("song_id") or ""), str(item.get("title") or ""), str(item.get("artist") or ""))
    for row in recent or []:
        if not isinstance(row, dict) or row.get("outcome") != "skipped":
            continue
        raw_ts = row.get("started_at")
        if raw_ts:
            try:
                ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                ts_utc = ts.astimezone(timezone.utc)
                if ts_utc < cutoff or ts_utc > ceiling:
                    continue
            except ValueError:
                continue
        push(str(row.get("song_id") or row.get("id") or ""), str(row.get("title") or ""), str(row.get("artist") or ""))
        if len(out) >= limit:
            break
    return out[:limit]


async def build(library_pool: list[dict[str, Any]], online_by_route: dict[str, list[dict[str, Any]]], *, sig: dict[str, Any],
                avoid: set[str], heard: set[str], long_ago: str, weights: dict[str, float] | None = None,
                lookup: music_match.Index | dict[str, list[tuple[str, str, str]]] | None = None, fetch_song: Any = None,
                avoided: list[dict[str, Any]] | None = None, limit: int = POOL, novel_share: float | None = None,
                style: str = DEFAULT_STYLE, db_path: str = "", db_user: str = "",
                session_liked: list[dict[str, Any]] | None = None,
                session_skipped: list[dict[str, Any]] | None = None,
                boost_artists: set[str] | None = None,
                audio_features: dict[str, dict[str, Any]] | None = None,
                vibe_mode: str = "",
                avoid_keys: set[tuple[str, str]] | None = None,
                diverse: bool = False,
                now: datetime | None = None,
                moments: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """把曲库候选和各家的在线候选合成一批，按历史口味 + 当前会话意图打分并排好。"""
    weights = weights or {}
    mode = STYLES[style_of(style)]
    lib_index = music_match.Index.from_lookup(lookup)
    banned_ids = {str(a.get("id") or "") for a in (avoided or []) if a.get("id")}
    banned_keys = {song_key(a.get("title") or "", a.get("artist") or "") for a in (avoided or []) if a.get("title")}
    banned_items = [music_match.Item.of(a.get("title"), a.get("artist"), a.get("duration"), a.get("album") or "") for a in (avoided or []) if a.get("title")]

    sess_like_artists: set[str] = set()
    for x in session_liked or []:
        _, perf = split_title(x.get("title") or "", x.get("artist") or "")
        sess_like_artists.update(artist_keys(perf))
    sess_skip_artists: Counter[str] = Counter()
    sess_skip_ids: set[str] = set()
    for x in session_skipped or []:
        if x.get("id"):
            sess_skip_ids.add(str(x["id"]))
        _, perf = split_title(x.get("title") or "", x.get("artist") or "")
        for ak in artist_keys(perf):
            sess_skip_artists[ak] += 1
    boost_keys = {k for a in (boost_artists or set()) for k in artist_keys(a)}

    extra_avoid_keys = avoid_keys or set()

    def is_banned(song: dict[str, Any], *, video: bool = False) -> bool:
        sid = str(song.get("id") or "")
        if sid and (sid in avoid or sid in banned_ids or sid in sess_skip_ids):
            return True
        if extra_avoid_keys and song.get("title"):
            lk = loose_key(song)
            if lk[0] and lk in extra_avoid_keys:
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
        if music_match.is_non_song(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0):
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
            if (
                isinstance(song, dict)
                and song.get("id")
                and not is_banned(song)
                and not music_match.is_non_song(song.get("title") or "", song.get("artist") or "", song.get("album") or "", song.get("duration") or 0)
            ):
                for route in matched[lib_id]:
                    put(song, route)
    for lib_id, routes in matched.items():       # 本来就在曲库候选里的：记上平台也在推
        if lib_id in by_id:
            for route in routes:
                if route not in by_id[lib_id]["routes"]:
                    by_id[lib_id]["routes"].append(route)

    now_dt = now if now is not None else datetime.now(timezone.utc)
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
        score += fsrs_rediscovery_delta(s, fin, skip, now=now_dt)
        ak_set = set(aks)
        if ak_set & sess_like_artists:
            score += 0.65
        if ak_set & boost_keys:
            score += 0.55
        if any(sess_skip_artists[ak] > 0 for ak in ak_set):
            score -= min(1.8, 0.9 * sum(sess_skip_artists[ak] for ak in ak_set))
        # 短期听感只加减这一次的分：不进 avoid，不改 affinity，不取消红心。
        score += music_moment.rank_delta(s, moments)
        if s.get("_audio_sim"):
            score += min(0.65, max(0.0, float(s["_audio_sim"]) * 0.65))
        af = (audio_features or {}).get(str(s.get("id") or ""))
        if af:
            calm_v, energy_v = af.get("calm"), af.get("energy")
            if vibe_mode == "calm":
                if calm_v is not None and calm_v >= 60.0:
                    score += 0.55
                if (energy_v is not None and energy_v >= 72.0) or (calm_v is not None and calm_v <= 35.0):
                    score -= 1.25
            elif vibe_mode == "upbeat":
                if energy_v is not None and energy_v >= 58.0:
                    score += 0.45
                if calm_v is not None and calm_v >= 75.0 and (energy_v is None or energy_v <= 38.0):
                    score -= 0.85
        status = _status(s, heard, sig, long_ago)
        if new_artist and status == "没听过":
            status = "没听过，歌手也没听过"
        s.update(score=round(score, 3), status=status, novel=status.startswith("没听过"), new_artist=new_artist, online=bool(s.get("online")),
                 reasonTag=reason_tag(s | {"novel": status.startswith("没听过"), "new_artist": new_artist}),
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
    res = picked[:limit]
    return interleave_diverse(res) if diverse else res
