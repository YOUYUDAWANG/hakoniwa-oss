"""统一音乐推荐与无限流电台引擎（2026-11-27）。

不把大模型卡在实时选曲主链路里：
1. 根据真实曲库与播放历史自动聚出主题混音电台（私人电台 / 常听顺耳 / 新歌雷达 / 核心圈层巡航 / 乐队与轻快 / 深夜静听）；
2. 任意频道、任意单曲、任意一句话定调都走同一套五路并行召回 + 会话级实时排序 + 同歌手间隔重排，毫秒/秒级出歌、无限续流；
3. 支持即时反馈闭环：点「不喜欢/跳过此类」当场降权同路数并重排后续队列，点「红心」当场向同风格靠拢。
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import music, music_audio, music_foryou, music_match, music_picks, music_recs, music_title_clean
from .brain.llm import Config, LLM, LLMError

DEFAULT_BATCH = 15
REFILL_BATCH = 10

# 风格特征簇提示（用于从用户真实高频歌手中自动匹配主题电台种子，不限制召回新歌手）
_KAMITSUBAKI_HINTS = (
    "ヰ世界情緒", "花譜", "理芽", "春猿火", "幸祜", "ciel", "明透", "存流",
    "鹿乃", "ダズビー", "dazbee", "音乃瀬奏", "東雪蓮", "vesperbell", "azki",
)
_UPBEAT_HINTS = (
    "結束バンド", "结束乐队", "ナナヲアカリ", "yoasobi", "ヨルシカ", "ado",
    "newjeans", "trysail", "aqours", "mygo", "ave mujica", "ずっと真夜中でいいのに", "eve", "kanaria",
)
_NIGHT_HINTS = (
    "椎名真昼", "石見舞菜香", "やなぎなぎ", "高木さん", "高橋李依", "鹿乃",
    "花譜", "理芽", "aimer", "milet", "annabel", "lamp", "佐々木恵梨", "goose house", "许巍",
)


def _norm(s: str) -> str:
    return music_match.key(s or "")


def _match_hints(artist: str, hints: tuple[str, ...]) -> bool:
    ak = _norm(artist)
    if not ak:
        return False
    return any(_norm(h) in ak or ak in _norm(h) for h in hints if _norm(h))


def _ranked_artists(taste: dict[str, Any], library: dict[str, Any] | None, elsewhere: dict[str, Any] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for src in (
        taste.get("top_artists") or [],
        (elsewhere or {}).get("top_artists") or [],
        (library or {}).get("frequent_artists") or [],
    ):
        for item in src:
            name = str(item.get("artist") or "").strip()
            k = _norm(name)
            if name and k and k not in seen:
                seen.add(k)
                out.append(name)
    return out


def _cover_samples(songs: list[dict[str, Any]], artist_filter: Any = None, limit: int = 4) -> list[str]:
    covers: list[str] = []
    seen_art: set[str] = set()
    seen_cov: set[str] = set()
    for s in songs:
        if artist_filter and not artist_filter(str(s.get("artist") or "")):
            continue
        cov = str(s.get("coverArt") or "")
        if not cov:
            aid = s.get("albumId")
            sid = str(s.get("id") or "")
            cov = sid if sid.startswith("online:") else (f"al-{aid}" if aid else (f"mf-{sid}" if sid else ""))
        ar = _norm(str(s.get("artist") or ""))
        if cov and cov not in seen_cov and (not ar or ar not in seen_art or len(covers) < 2):
            seen_cov.add(cov)
            if ar:
                seen_art.add(ar)
            covers.append(cov)
            if len(covers) >= limit:
                break
    return covers


def build_stations(
    taste: dict[str, Any],
    library: dict[str, Any] | None,
    starred_songs: list[dict[str, Any]],
    recent_plays: list[dict[str, Any]],
    local_now: datetime,
    elsewhere: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """按用户真实曲库与播放历史自动生成双形态电台列表（主私人电台 + 5 个主题混音电台）。"""
    all_artists = _ranked_artists(taste, library, elsewhere)
    kami = [a for a in all_artists if _match_hints(a, _KAMITSUBAKI_HINTS)]
    upbeat = [a for a in all_artists if _match_hints(a, _UPBEAT_HINTS)]
    night = [a for a in all_artists if _match_hints(a, _NIGHT_HINTS)]

    core_artists = kami[:8] if len(kami) >= 2 else all_artists[:6]
    core_title = "神椿与翻唱巡航" if len(kami) >= 2 else "核心偏好巡航"
    upbeat_artists = upbeat[:6] if upbeat else all_artists[:5]
    night_artists = night[:6] if night else all_artists[:5]

    cover_pool = list(starred_songs) + [
        {"id": r.get("song_id"), "artist": r.get("artist"), "albumId": r.get("album_id")}
        for r in recent_plays if r.get("song_id")
    ]
    any_covers = _cover_samples(cover_pool, None, 4)

    def covers_for(artists: list[str], offset: int = 0) -> list[str]:
        keys = {_norm(a) for a in artists}
        c = _cover_samples(cover_pool, lambda a: any(k in _norm(a) or _norm(a) in k for k in keys if k), 4)
        if len(c) < 4:
            rotated = any_covers[offset:] + any_covers[:offset]
            for x in rotated:
                if x not in c:
                    c.append(x)
                if len(c) >= 4:
                    break
        return c[:4]

    is_night = local_now.hour >= 22 or local_now.hour < 5
    stations = [
        {
            # 私人电台就是 YouTube Music 自己的电台（用户 2026-12-06 选「电台完全用 YTM」）：选歌全交给 YTM，见 ytm_native_batch
            "id": "personal",
            "title": "私人电台",
            "kind": "primary",
            "tag": "YouTube Music",
            "style": None,
            "covers": any_covers,
            "artists": all_artists[:6],
        },
        {
            "id": "mix",
            "title": "箱庭混合",
            "kind": "theme",
            "tag": "曲库 · 网易云 · YTM 一起挑",
            "style": None,
            "covers": covers_for(all_artists[:6], 0),
            "artists": all_artists[:6],
        },
        {
            "id": "comfort",
            "title": "常听顺耳",
            "kind": "theme",
            "tag": "高完播 · 久违红心",
            "style": "familiar",
            "novel_share": 0.15,
            "covers": covers_for(all_artists[:5], 1),
            "artists": all_artists[:8],
        },
        {
            "id": "radar",
            "title": "新歌雷达",
            "kind": "theme",
            "tag": "同圈层新声",
            "style": "explore",
            "novel_share": 0.80,
            "covers": covers_for(core_artists, 2),
            "artists": core_artists[:6],
        },
        {
            "id": "core",
            "title": core_title,
            "kind": "theme",
            "tag": " · ".join(core_artists[:3]) if core_artists else "核心圈层",
            "style": "balanced",
            "novel_share": 0.45,
            "ne_mode": "SCENE_RCMD",
            "ne_submode": "JAPANESE",
            "covers": covers_for(core_artists, 0),
            "artists": core_artists,
        },
        {
            "id": "upbeat",
            "title": "乐队与轻快",
            "kind": "theme",
            "tag": " · ".join(upbeat_artists[:3]) if upbeat_artists else "轻快节奏",
            "style": "balanced",
            "novel_share": 0.40,
            "ne_mode": "SCENE_RCMD",
            "ne_submode": "ACG",
            "covers": covers_for(upbeat_artists, 3),
            "artists": upbeat_artists,
        },
        {
            "id": "night",
            "title": "深夜静听",
            "kind": "theme",
            "tag": "舒缓 · 低喧闹",
            "style": "balanced",
            "novel_share": 0.35,
            "ne_mode": "SCENE_RCMD",
            "ne_submode": "NIGHT_EMO",
            "covers": covers_for(night_artists, 2),
            "artists": night_artists,
        },
    ]
    if is_night:
        # 深夜时段把「深夜静听」提到主题电台第一位
        primary = stations[:1]
        themes = [s for s in stations[1:] if s["id"] == "night"] + [s for s in stations[1:] if s["id"] != "night"]
        stations = primary + themes
    return stations


def _station_by_id(stations: list[dict[str, Any]], sid: str) -> dict[str, Any]:
    for s in stations:
        if s["id"] == sid:
            return s
    return next((s for s in stations if s["id"] == "mix"), stations[0])


async def _cluster_library_songs(
    client: Any,
    artists: list[str],
    starred: list[dict[str, Any]],
    avoid: set[str],
    rng: random.Random,
    limit: int = 36,
) -> list[dict[str, Any]]:
    """按主题电台所属的歌手簇快速从曲库抽歌（并入收藏里匹配的曲目）。"""
    picked_ar = rng.sample(artists, min(5, len(artists))) if artists else []
    pools = await asyncio.gather(*(client.artist_songs(a) for a in picked_ar), return_exceptions=True) if picked_ar else []
    out: list[dict[str, Any]] = []
    seen = set(avoid)
    ar_keys = {_norm(a) for a in artists}
    for s in starred:
        sid = str(s.get("id") or "")
        if not sid or sid in seen:
            continue
        if music_match.is_non_song(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0):
            continue
        if any(k in _norm(str(s.get("artist") or "")) for k in ar_keys if k):
            seen.add(sid)
            out.append(s | {"route": "lib_cluster"})
    for pool in pools:
        if not isinstance(pool, list):
            continue
        avail = [
            s for s in pool
            if s.get("id") and s["id"] not in seen
            and not music_match.is_non_song(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0)
        ]
        for s in rng.sample(avail, min(6, len(avail))):
            seen.add(s["id"])
            out.append(s | {"route": "lib_cluster"})
    rng.shuffle(out)
    return out[:limit]


def _distinct_artists(songs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for s in songs:
        _, artist = music_recs.loose_key(s)
        if not artist or artist not in seen:
            out.append(s)
            seen.add(artist)
    return out


def _spread_mix(ranked: list[dict[str, Any]], history: list[dict[str, Any]], share: float) -> list[dict[str, Any]]:
    """只在混合候选内调序，近期同一歌手或翻唱越密，越倾向于听感相近的其他作品。不屏蔽任何人。"""
    def features(s: dict[str, Any]) -> tuple[str, str, bool]:
        title, artist = music_recs.loose_key(s)
        return title, artist, music_title_clean.work_form(s.get("title")) == "cover"

    # 队列和历史可能指向同一次播放，去重后连着看最近一批和正在选的这一批。
    window = []
    seen = set()
    for s in reversed(history):
        sid = s.get("id") or s.get("song_id")
        if sid and sid not in seen:
            window.append(features(s))
            seen.add(sid)
            if len(window) == REFILL_BATCH:
                break
    remaining = [(s, features(s)) for s in ranked]
    out = []
    while remaining:
        artists = [a for _, a, _ in window]
        titles = [t for t, _, _ in window]
        # 队列刚开始时按已有的样本算密度，没放过的位置不能算作非翻唱。
        covers = sum(cover for _, _, cover in window) / max(1, len(window))

        def priority(item):
            song, (title, artist, cover) = item
            repeats = artists.count(artist) if artist else 0
            pressure = min(2, repeats) + int(bool(title and title in titles)) + (0.5 * covers if cover else 0)
            return song["score"] - share * pressure

        best = max(range(len(remaining)), key=lambda i: priority(remaining[i]))
        picked, meta = remaining.pop(best)
        out.append(picked)
        window = [meta, *window[:REFILL_BATCH - 1]]
    return out


def _mix_novel_and_familiar(ranked: list[dict[str, Any]], count: int, novel_share: float) -> list[dict[str, Any]]:
    """按目标探索比例把熟歌与未听过新歌均衡选入前 count 首，避免高分熟歌把所有新歌挤到队列末尾。"""
    if len(ranked) <= count:
        return music_recs.interleave_diverse(ranked, min_artist_gap=4, min_title_gap=8)
    novels = [s for s in ranked if s.get("novel")]
    fams = [s for s in ranked if not s.get("novel")]
    want_novel = min(len(novels), round(count * max(0.0, min(1.0, novel_share))))
    want_fam = min(len(fams), count - want_novel)
    # 某一边不够时由另一边补齐
    if want_novel + want_fam < count:
        extra = count - (want_novel + want_fam)
        if len(novels) > want_novel:
            want_novel += min(extra, len(novels) - want_novel)
        if want_novel + want_fam < count and len(fams) > want_fam:
            want_fam += min(count - (want_novel + want_fam), len(fams) - want_fam)
    chosen_f = fams[:want_fam]
    chosen_n = novels[:want_novel]
    # 按节奏交错排布（避免前半截全熟、后半截全生）
    blended: list[dict[str, Any]] = []
    fi = ni = 0
    total = len(chosen_f) + len(chosen_n)
    for step in range(total):
        prefer_novel = novel_share >= 0.7
        need_n = (ni < len(chosen_n)) and (
            fi >= len(chosen_f)
            or (prefer_novel and (step == 0 or (ni + 1) / max(1, step + 1) <= novel_share))
            or (not prefer_novel and step > 0 and (ni + 1) / max(1, step + 1) <= novel_share)
        )
        if need_n:
            blended.append(chosen_n[ni])
            ni += 1
        elif fi < len(chosen_f):
            blended.append(chosen_f[fi])
            fi += 1
        elif ni < len(chosen_n):
            blended.append(chosen_n[ni])
            ni += 1
    return music_recs.interleave_diverse(blended, min_artist_gap=4, min_title_gap=8)


def _vibe_mode_for(station_id: str, prompt_spec: dict[str, Any] | None) -> str:
    if station_id == "night":
        return "calm"
    if station_id == "upbeat":
        return "upbeat"
    if not prompt_spec:
        return ""
    sub = str(prompt_spec.get("ne_submode") or "").upper()
    text = str(prompt_spec.get("prompt") or "").casefold()
    if sub in ("NIGHT_EMO", "RELAX", "SLEEP_HELP", "LIGHT", "CURE") or any(k in text for k in ("安静", "深夜", "舒缓", "助眠", "治愈", "轻柔", "抒情", "calm", "quiet")):
        return "calm"
    if any(k in text for k in ("燃", "摇滚", "活力", "电吉他", "轻快", "节奏", "舞曲", "乐队", "upbeat", "rock", "energetic")):
        return "upbeat"
    return ""


async def _hydrate_audio_rows(
    client: Any,
    rows: list[dict[str, Any]],
    route: str,
    *,
    db_path: str,
    db_user: str,
) -> list[dict[str, Any]]:
    if not rows:
        return []
    ids = [str(r["id"]) for r in rows if r.get("id")]
    resolved: dict[str, dict[str, Any]] = {}
    if db_path and ids:
        resolved = await asyncio.to_thread(music_recs.batch_library_songs, db_path, ids, db_user)
    missing = [i for i in ids if i not in resolved]
    if missing and getattr(client, "song", None):
        got = await asyncio.gather(*(client.song(i) for i in missing), return_exceptions=True)
        for sid, song in zip(missing, got):
            if isinstance(song, dict) and song.get("id"):
                resolved[sid] = song
    out: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r.get("id") or "")
        song = resolved.get(sid)
        if not song or music_match.is_non_song(song.get("title") or "", song.get("artist") or "", song.get("album") or "", song.get("duration") or 0):
            continue
        item = dict(song) | {"route": route}
        if r.get("similarity") is not None:
            item["_audio_sim"] = float(r["similarity"])
        out.append(item)
    return out


async def _audio_recall(
    pool: Any,
    client: Any,
    *,
    seed_ids: list[str],
    avoid: set[str],
    vibe_mode: str,
    prompt_spec: dict[str, Any] | None,
    is_song_station: bool,
    db_path: str,
    db_user: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """从独立的 pgvector 音频听感底座召回真实同频/氛围契合曲库曲目。无库或无数据时静默返回空。"""
    if pool is None:
        return [], {}
    min_calm = 45.0 if vibe_mode == "calm" else None
    max_energy = 70.0 if vibe_mode == "calm" else None
    sim_rows: list[dict[str, Any]] = []
    vibe_rows: list[dict[str, Any]] = []
    try:
        async with pool.acquire() as conn:
            if not await music_audio.table_ready(conn):
                return [], {}
            if seed_ids:
                use_seeds = seed_ids[:1] if is_song_station else seed_ids[:6]
                sim_rows = await music_audio.similar_to_seeds(
                    conn,
                    use_seeds,
                    limit=45 if is_song_station else 36,
                    exclude=avoid,
                    min_calm=min_calm,
                    max_energy=max_energy,
                )
            if vibe_mode == "calm":
                vibe_rows = await music_audio.vibe_songs(conn, min_calm=58.0, max_energy=58.0, exclude=avoid, limit=40)
            elif vibe_mode == "upbeat":
                vibe_rows = await music_audio.vibe_songs(conn, min_energy=58.0, exclude=avoid, limit=36)
            elif prompt_spec and prompt_spec.get("queries"):
                tags = [str(q).strip() for q in (prompt_spec.get("queries") or []) if str(q).strip()]
                if tags:
                    vibe_rows = await music_audio.vibe_songs(conn, tags=tags, exclude=avoid, limit=20)
    except Exception:  # noqa: BLE001 听感底座不可用时平滑降级，绝不阻塞主电台
        return [], {}

    feats = {str(r["id"]): r for r in (*sim_rows, *vibe_rows) if r.get("id")}
    vibe_songs, sim_songs = await asyncio.gather(
        _hydrate_audio_rows(client, vibe_rows, "lib_audio_vibe", db_path=db_path, db_user=db_user),
        _hydrate_audio_rows(client, sim_rows, "lib_audio_sim", db_path=db_path, db_user=db_user),
    )
    return vibe_songs + sim_songs, feats


def _yt_vid(song_id: str) -> str:
    sid = str(song_id or "")
    return sid.split(":", 2)[2] if sid.startswith("online:youtube:") else ""


def is_native_station(station_id: str) -> bool:
    """这个电台的歌全由 YouTube Music 挑：私人电台和「从这首起电台」。"""
    return station_id in ("personal", "auto") or station_id.startswith("song:")


async def ytm_native_batch(
    online: Any,
    *,
    station_id: str,
    queue_ids: list[str],
    seed_song: dict[str, Any] | None,
    avoid: set[str],
    exclude_songs: list[dict[str, Any]] | None,
    count: int,
    rejected: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """YouTube Music 原生电台的下一批：跟 YTM 一样，从队列里最后一首 YouTube 的歌接着起电台，一直往下放。
    私人电台是账号的「マイ ミックス 1」：开播从它开头，往下接也在它里面接；单曲电台从那首歌起（不是 YouTube 的歌让网关按歌名找）。
    只去掉已经在队列里、点过不喜欢、刚听过的。没登录或 YTM 没给歌时返回空列表。"""
    blocked = {s["id"] for s in rejected or [] if s.get("id")}
    blocked_keys = {music_recs.loose_key(s) for s in rejected or [] if s.get("title")}
    seen_keys = blocked_keys | {music_recs.loose_key(s) for s in exclude_songs or [] if s.get("title")}
    if seed_song and (seed_song.get("id") in blocked or music_recs.loose_key(seed_song) in blocked_keys):
        if station_id == "auto":
            queue_ids = queue_ids[:-1]
        seed_song = None
    cur = next((v for sid in reversed(queue_ids) if sid not in blocked and (v := _yt_vid(sid))), "")
    if not cur and seed_song:
        cur = _yt_vid(str(seed_song.get("id") or ""))
    if cur:
        params: dict[str, str] | None = {"id": cur, "mix": "1"} if station_id == "personal" else {"id": cur}
    elif seed_song and seed_song.get("title"):
        params = {"q": f"{seed_song['title']} {seed_song.get('artist') or ''}".strip()}
    elif station_id == "personal":
        params = None            # 开播：账号的「マイ ミックス 1」（网关 ytm-mix）
    else:
        return []
    out: list[dict[str, Any]] = []
    taken = blocked | ({f"online:youtube:{cur}"} if cur else set())
    cursors: set[str] = set()
    for _ in range(3):           # YTM 每次给 50 首，和已放过的重得多时再往下接一次
        cursor = (params or {}).get("id", "")
        if cursor in cursors:
            break
        cursors.add(cursor)
        try:
            page = await (online.browse("ytm-mix", {}) if params is None else online.browse("ytm-radio", params))
        except Exception:  # 后页临时失败时保住前页的原生推荐
            if out:
                break
            raise
        tracks = [t for t in (page.get("tracks") or []) if _yt_vid(str(t.get("id") or ""))]
        # 首页那几栏里混着直播、几个小时的合集：不是一首歌的不放
        playable = [t for t in tracks if music_title_clean.is_music_video(str(t.get("title") or ""), t.get("duration") or 0)]
        for t in playable:
            sid = str(t["id"])
            k = music_recs.loose_key(t)
            if sid in avoid or sid in taken or (k[0] and k in seen_keys):
                continue
            taken.add(sid)
            seen_keys.add(k)
            out.append(t)
        if len(out) >= count or not tracks:
            break
        tail = next((s for s in reversed(tracks) if s["id"] not in blocked and music_recs.loose_key(s) not in blocked_keys), None)
        if tail is None:
            break
        params = {**(params or {}), "id": _yt_vid(tail["id"])}
        params.pop("q", None)
        if station_id == "personal":
            params["mix"] = "1"
    # 普通续播仍归原队列管理，不能把下一批交给电台控制器。
    tag = {} if station_id == "auto" else {"radioStation": station_id}
    if station_id == "personal":
        tag["radioTag"] = "YouTube Music"
    return [music_foryou.song_view(t) | tag | {"routes": ["ytm_native"]} for t in out[:count]]


async def next_batch(
    client: Any,
    *,
    station_id: str,
    stations: list[dict[str, Any]],
    taste: dict[str, Any],
    library: dict[str, Any] | None,
    plays: list[dict[str, Any]],
    recent: list[dict[str, Any]],
    avoid: set[str],
    heard: set[str],
    avoided: list[dict[str, Any]],
    local_now: datetime,
    style: str | None = None,
    elsewhere: dict[str, Any] | None = None,
    online: Any = None,
    lookup: Any = None,
    weights: dict[str, float] | None = None,
    now_playing: dict[str, Any] | None = None,
    seed_song: dict[str, Any] | None = None,
    prompt_spec: dict[str, Any] | None = None,
    session_liked: list[dict[str, Any]] | None = None,
    session_skipped: list[dict[str, Any]] | None = None,
    exclude_songs: list[dict[str, Any]] | None = None,
    count: int = DEFAULT_BATCH,
    bypass_cache: bool = False,
    pool: Any = None,
    db_path: str = "",
    db_user: str = "",
    rng: random.Random | None = None,
    moments: list[dict[str, Any]] | None = None,
    queue_ids: list[str] | None = None,
    feedback: bool = False,
) -> dict[str, Any]:
    """统一无限流供歌：支持主私人电台 / 主题混音电台 / 任意单曲起电台 / 一句话定调电台。"""
    rng = rng or random.Random()
    requested = station_id
    fallback = ""
    rejected = [*avoided, *(session_skipped or [])]
    blocked = {s["id"] for s in rejected if s.get("id")}
    avoid = avoid | blocked
    blocked_keys = {music_recs.loose_key(s) for s in rejected if s.get("title")}

    def usable(s: dict[str, Any] | None) -> bool:
        return bool(s and (s.get("id") or s.get("song_id")) not in blocked and music_recs.loose_key(s) not in blocked_keys)

    session_liked = [s for s in session_liked or [] if usable(s)]
    if not usable(seed_song):
        seed_song = None
    if not usable(now_playing):
        now_playing = None
    finished_recent = [r for r in recent if r.get("outcome") == "finished" and usable(r)]
    recent_plays = [r for r in recent if (r.get("song_id") or r.get("id")) in avoid]
    excluded = [*(exclude_songs or []), *recent_plays]
    if feedback:
        # 只有先按编号和同曲版本过滤过的正向信号能当起点。没有就从原生 mix 开头接。
        anchors = [now_playing, *reversed(session_liked), *finished_recent]
        queue_ids = [str(s.get("id") or s.get("song_id") or "") for s in reversed(anchors) if s]
    elif rejected:
        aliases = {s.get("id") for s in excluded if not usable(s)}
        queue_ids = [sid for sid in queue_ids or [] if sid not in aliases]
    if is_native_station(station_id):
        native: list[dict[str, Any]] = []
        fallback = "offline" if online is None else "no_usable_tracks"
        if online is not None:
            try:
                native = await ytm_native_batch(
                    online, station_id=station_id, queue_ids=list(queue_ids or []),
                    seed_song=now_playing if station_id == "auto" else seed_song, avoid=avoid,
                    exclude_songs=excluded, rejected=rejected, count=count)
            except Exception as exc:  # noqa: BLE001 单批回退，仅记录错误类型
                fallback = type(exc).__name__
        if native:
            if station_id == "auto":
                meta = {"id": "auto", "title": "自动续播", "kind": "auto", "tag": "YouTube Music"}
            elif station_id == "personal":
                meta = dict(_station_by_id(stations, "personal"))
            else:
                meta = {"id": station_id, "title": f"《{(seed_song or {}).get('title') or '这首'}》电台", "kind": "song",
                        "tag": str((seed_song or {}).get("artist") or "YouTube Music")}
            return {"station": {k: meta[k] for k in ("id", "title", "kind", "tag", "covers") if k in meta},
                    "style": music_recs.style_of(style or music_recs.DEFAULT_STYLE), "songs": native,
                    "source": "ytm_native"}
        if station_id in ("personal", "auto") or not (seed_song or {}).get("title"):
            station_id = "mix"
    is_song_station = station_id.startswith("song:") and bool(seed_song and seed_song.get("title"))
    is_prompt_station = station_id.startswith("prompt:") and bool(prompt_spec)

    if is_song_station:
        st_meta = {
            "id": station_id,
            "title": f"《{seed_song['title']}》电台",
            "kind": "song",
            "tag": str(seed_song.get("artist") or "单曲电台"),
            "artists": [str(seed_song.get("artist") or "")] if seed_song.get("artist") else [],
            "novel_share": None,
        }
    elif is_prompt_station:
        st_meta = {
            "id": station_id,
            "title": str(prompt_spec.get("title") or "定制电台"),
            "kind": "prompt",
            "tag": str(prompt_spec.get("prompt") or "一句话定调")[:24],
            "artists": list(prompt_spec.get("artists") or []),
            "novel_share": prompt_spec.get("novel_share"),
            "ne_mode": "SCENE_RCMD" if prompt_spec.get("ne_submode") else "",
            "ne_submode": str(prompt_spec.get("ne_submode") or ""),
        }
    else:
        st_meta = dict(_station_by_id(stations, station_id))

    eff_style = music_recs.style_of(style or st_meta.get("style") or music_recs.DEFAULT_STYLE)
    novel_share = st_meta.get("novel_share") if style is None else None
    if station_id == "radar":
        novel_share = max(0.75, music_recs.STYLES[eff_style]["novel_share"])
    elif station_id == "comfort" and style is None:
        novel_share = 0.15

    # 只有主动选的箱庭混合扩圈。保留单曲、主题、私人电台及其临时回退的原有选歌方式。
    expand_mix = requested == "mix" and eff_style != "familiar"
    anchor_now = seed_song if is_song_station else now_playing
    vibe_mode = _vibe_mode_for(st_meta["id"], prompt_spec)
    session_seeds = session_liked[:3] + finished_recent[:4]
    if expand_mix:
        # 同一歌手被自动连放多次，不应占据听感向量中心的多个位置。
        chosen = sorted(finished_recent, key=lambda s: s.get("started_by") != "user")
        session_seeds = _distinct_artists([*reversed(session_liked), *chosen])[:6]
    audio_seeds = [anchor_now, *session_seeds] if not is_song_station else [seed_song]
    library_seeds = [s for s in audio_seeds if s and not music.is_online_id(str(s.get("id") or s.get("song_id") or ""))]
    if expand_mix:
        library_seeds = _distinct_artists(library_seeds)
    audio_seed_ids = list(dict.fromkeys(str(s.get("id") or s.get("song_id")) for s in library_seeds
                                       if s.get("id") or s.get("song_id")))

    starred_all = await client.starred_songs()
    cluster_artists = [a for a in (st_meta.get("artists") or []) if a]
    lib_coro = music_picks.candidates(
        client, taste, library, avoid, heard, rng,
        limit=48, elsewhere=(elsewhere or {}).get("songs"), style=eff_style,
    )
    cluster_coro = (
        _cluster_library_songs(client, cluster_artists, starred_all, avoid, rng, limit=32)
        if cluster_artists and st_meta.get("id") not in ("mix", "comfort")
        else asyncio.sleep(0, result=[])
    )
    audio_coro = _audio_recall(
        pool, client,
        seed_ids=audio_seed_ids, avoid=avoid, vibe_mode=vibe_mode,
        prompt_spec=prompt_spec, is_song_station=is_song_station,
        db_path=db_path, db_user=db_user,
    )
    # 主题电台如果没有当前播放种子，从该主题歌手簇的曲库歌里挑 2 首做 YTM related 种子
    lib_pool, cluster_pool, (audio_pool, audio_feats) = await asyncio.gather(lib_coro, cluster_coro, audio_coro)
    merged_lib = audio_pool + cluster_pool + lib_pool
    if pool is not None and vibe_mode and merged_lib:
        missing_feat_ids = [
            str(s["id"]) for s in merged_lib
            if s.get("id") and not music.is_online_id(str(s["id"])) and str(s["id"]) not in audio_feats
        ]
        if missing_feat_ids:
            try:
                async with pool.acquire() as conn:
                    audio_feats.update(await music_audio.features_for(conn, missing_feat_ids))
            except Exception:  # noqa: BLE001
                pass
    if cluster_pool and not is_song_station:
        theme_seeds = rng.sample(cluster_pool, min(2, len(cluster_pool)))
        online_seeds = list(session_liked or [])[:2] + theme_seeds
    else:
        online_seeds = session_seeds

    extra_queries = list((prompt_spec or {}).get("queries") or [])
    ne_mode = str(st_meta.get("ne_mode") or "")
    ne_submode = str(st_meta.get("ne_submode") or "")
    if not ne_mode and eff_style == "familiar":
        ne_mode = "FAMILIAR"
    elif not ne_mode and eff_style == "explore":
        ne_mode = "EXPLORE"

    online_pool: dict[str, list[dict[str, Any]]] = {}
    if online is not None:
        online_pool = await music_recs.online_candidates(
            online,
            anchor_now,
            cluster_artists or [a["artist"] for a in (taste.get("top_artists") or [])[:6] if a.get("artist")],
            rng,
            style=eff_style,
            seeds=online_seeds,
            bypass_cache=bypass_cache,
            ne_mode=ne_mode,
            ne_submode=ne_submode,
            extra_queries=extra_queries,
            include_home=not (is_song_station or is_prompt_station),
            include_heart=not is_prompt_station,
        )

    long_ago = (datetime.now(timezone.utc) - timedelta(days=music_picks.LONG_AGO_DAYS)).isoformat()
    pool_limit = max(count * 3, 45)
    boost_set = set(cluster_artists) if st_meta.get("kind") in ("theme", "song", "prompt") else set()
    eff_skipped = music_recs.recent_session_skips(recent, local_now, extra=session_skipped)
    avoid_keys = blocked_keys | {music_recs.loose_key(s) for s in excluded if s.get("title")}
    ranked = await music_recs.build(
        merged_lib,
        online_pool,
        sig=music_recs.signals(plays, library, elsewhere),
        avoid=avoid,
        heard=heard,
        long_ago=long_ago,
        weights=weights,
        lookup=lookup,
        fetch_song=getattr(client, "song", None),
        avoided=avoided,
        limit=pool_limit,
        novel_share=novel_share,
        style=eff_style,
        session_liked=session_liked,
        session_skipped=eff_skipped,
        boost_artists=boost_set,
        audio_features=audio_feats,
        vibe_mode=vibe_mode,
        avoid_keys=avoid_keys,
        diverse=True,
        now=local_now,
        moments=moments,
    )
    eff_novel_share = music_recs.STYLES[eff_style]["novel_share"] if novel_share is None else float(novel_share)
    if expand_mix:
        history = [*reversed(recent_plays), *(exclude_songs or [])]
        ranked = _spread_mix(ranked, history, eff_novel_share)
    chosen = _mix_novel_and_familiar(ranked, count, eff_novel_share)
    if fallback:
        if requested == "personal":
            st_meta = dict(_station_by_id(stations, "personal"))
        elif requested == "auto":
            st_meta = {"id": "auto", "title": "自动续播", "kind": "auto"}
        elif station_id == "mix":
            st_meta = {"id": requested, "title": "单曲电台", "kind": "song"}
        st_meta["tag"] = "箱庭混合"
    tag = {} if requested == "auto" else {"radioStation": st_meta["id"]}
    if fallback and requested == "personal":
        tag["radioTag"] = st_meta["tag"]
    songs = [music_foryou.song_view(s) | tag | {"routes": s.get("routes", []), "score": s.get("score", 0)}
             for s in chosen[:count]]
    return {
        "station": {k: st_meta[k] for k in ("id", "title", "kind", "tag", "covers") if k in st_meta},
        "style": eff_style,
        "source": "hakoniwa",
        "fallback": fallback,
        "songs": songs,
    }


def _rule_tune(prompt: str) -> dict[str, Any]:
    """模型不可用或超时时的本地秒级兜底解析。"""
    text = prompt.strip()
    low = text.casefold()
    ne_submode = ""
    if any(k in low for k in ("深夜", "夜", "雨", "安静", "抒情", "睡", "助眠", "calm", "quiet", "night")):
        ne_submode = "NIGHT_EMO" if any(k in low for k in ("夜", "雨", "emo")) else "RELAX"
    elif any(k in low for k in ("专注", "学习", "写代码", "工作", "focus")):
        ne_submode = "FOCUS"
    elif any(k in low for k in ("轻音乐", "纯音乐", "钢琴", "piano", "ambient")):
        ne_submode = "LIGHT"
    elif any(k in low for k in ("动漫", "acg", "燃", "二次元", "乐队", "摇滚")):
        ne_submode = "ACG"
    elif any(k in low for k in ("日语", "日系", "jp", "jpop", "翻唱", "神椿")):
        ne_submode = "JAPANESE"
    style = "explore" if any(k in low for k in ("新歌", "没听过", "换换口味", "探索")) else ("familiar" if any(k in low for k in ("熟悉", "常听", "老歌")) else "balanced")
    title = text[:12] + ("…" if len(text) > 12 else "")
    return {
        "title": f"{title}电台",
        "prompt": text,
        "style": style,
        "queries": [text],
        "artists": [],
        "ne_submode": ne_submode,
        "novel_share": 0.6 if style == "explore" else (0.2 if style == "familiar" else 0.5),
    }


async def tune_prompt(cfg: Config, prompt: str, *, taste_artists: list[str] | None = None, transport: Any = None) -> dict[str, Any]:
    """把用户自然语言一句定调转成结构化电台配方（短超时 + 本地兜底，不卡主链路）。"""
    clean = " ".join(str(prompt or "").split())[:120]
    if not clean:
        raise ValueError("说说想听什么氛围或风格吧")
    fallback = _rule_tune(clean)
    if not getattr(cfg, "ready", False):
        return fallback
    sys_msg = "你是音乐电台调音师。把用户的自然语言听歌需求转成简洁 JSON，不要输出多余文字。"
    user_msg = (
        f"预期：「{clean}」\n"
        f"用户平时常听的歌手参考：{', '.join((taste_artists or [])[:8]) or '暂无'}\n"
        "请只输出一个 JSON 对象：\n"
        '{"title":"简短电台名(不超过10字)","style":"familiar或balanced或explore",'
        '"queries":["用于多源搜歌的2-3个精准日/中/英关键词短语"],'
        '"artists":["0-4位贴合该氛围的歌手名"],'
        '"ne_submode":"从 RELAX/FOCUS/SLEEP_HELP/LIGHT/ACG/JAPANESE/NIGHT_EMO/CURE 里选最贴合的1个，没有留空"}'
    )
    llm = LLM(cfg, transport=transport, timeout=15, purpose="music.radio.tune", interactive=True)
    try:
        reply = await llm.chat(cfg.model(deep=False), sys_msg, [{"role": "user", "content": user_msg}], [], max_tokens=400)
        m = re.search(r"\{.*\}", reply.text or "", re.S)
        if not m:
            return fallback
        d = json.loads(m.group(0))
        valid_sub = {"RELAX", "FOCUS", "SLEEP_HELP", "LIGHT", "ACG", "JAPANESE", "NIGHT_EMO", "CURE"}
        sub = str(d.get("ne_submode") or "").upper()
        queries = [str(q).strip()[:80] for q in (d.get("queries") or []) if str(q).strip()][:3]
        artists = [str(a).strip()[:60] for a in (d.get("artists") or []) if str(a).strip()][:4]
        st = music_recs.style_of(d.get("style") or fallback["style"])
        return {
            "title": str(d.get("title") or fallback["title"]).strip()[:18] or fallback["title"],
            "prompt": clean,
            "style": st,
            "queries": queries or [clean],
            "artists": artists,
            "ne_submode": sub if sub in valid_sub else fallback["ne_submode"],
            "novel_share": 0.65 if st == "explore" else (0.2 if st == "familiar" else 0.5),
        }
    except (LLMError, ValueError, TypeError):
        return fallback
    finally:
        await llm.aclose()


def fast_daily(pool: list[dict[str, Any]], local_now: datetime, style: str) -> tuple[list[dict[str, Any]], str]:
    """不让用户干等 60 秒 LLM：直接用多源融合 + 多样性间隔重排秒出 20 首今日精选。"""
    picked = music_recs.interleave_diverse(pool, min_artist_gap=3, min_title_gap=6)[:music_foryou.DAILY_COUNT]
    novel_n = sum(1 for s in picked if s.get("novel"))
    st_label = music_recs.STYLES[music_recs.style_of(style)]["label"]
    line = f"按「{st_label}」口味合出的今日 {len(picked)} 首，包含 {novel_n} 首新发现。"
    return picked, line
