"""记忆底片（Living Memory Film）只读感官聚合层（零新表、零编造、零 AI 抒情总结）。

核心红线：
1. 仅读取既有已授权表（music_plays / music_song_notes / music_song_art / day_pages / photo_assets / life_episodes），不建新表、不扩大权限；
2. 严守原件真实性：只返还真实记录，缺失维度显式列在 missing，绝不编造经历或生成 AI 旁白；
3. 绝不读取、不下发、不自动播放任何敏感环境录音音频；音乐试听地址仅返还既有 /api/music/stream/{id} 供用户手动点按；
4. 所有响应带 Cache-Control: no-store，要求 @api("sealed") 权限。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock, domain_registry, http_core, music_projection
from .auth import Principal
from .seal import Sealer, open_if_sealed

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _clip(text: Any, cap: int = 140) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= cap else s[: max(1, cap - 1)] + "…"


def _band_for_hour(hour: int) -> str:
    for lo, hi, name in music_projection.BANDS:
        if lo <= hour < hi:
            return name
    return ""


def _normalize_arc(coords: list[tuple[float, float]]) -> list[list[float]]:
    """把真实轨迹坐标压成 [0..1, 0..1] 相对几何折线（保留走势形状、不在前端截图中暴露精确经纬度）。"""
    if len(coords) < 2:
        return []
    # 等距降采样至最多 28 点，线条顺滑轻量
    if len(coords) > 28:
        step = (len(coords) - 1) / 27
        pts = [coords[round(i * step)] for i in range(28)]
    else:
        pts = coords
    xs = [p[1] for p in pts]
    ys = [p[0] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 1e-5)
    span_y = max(max_y - min_y, 1e-5)
    span = max(span_x, span_y)
    pad_x = (span - span_x) / 2.0
    pad_y = (span - span_y) / 2.0
    return [
        [round((x - min_x + pad_x) / span, 3), round(1.0 - (y - min_y + pad_y) / span, 3)]
        for y, x in pts
    ]


async def build_memory_film(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str = "owner",
    tz_id: str = "Asia/Tokyo",
    days: int = 120,
    focus_date: str = "",
    max_nights: int = 36,
) -> dict[str, Any]:
    tz = ZoneInfo(tz_id)
    today = clock.today(tz_id)
    win_days = max(14, min(int(days or 120), 365))
    since_day = today - timedelta(days=win_days)
    since_ts = datetime(since_day.year, since_day.month, since_day.day, tzinfo=tz)

    # 1. 有效听歌记录（优先 Music 提供器，未注册时降级读核心 events 纯投影）
    m_prov = domain_registry.get_music_analytics_providers()
    if m_prov and m_prov.memory_film_plays_fn is not None:
        play_rows = await m_prov.memory_film_plays_fn(conn, owner, since_ts, 2400)
    else:
        now_hi = datetime(today.year, today.month, today.day, tzinfo=tz) + timedelta(days=1)
        play_rows = await music_projection.plays_in_window_from_events(
            conn, sealer, since_ts, now_hi, owner=owner, limit=2400, newest_first=True,
        )
    song_key_fn = (m_prov.song_key_fn if (m_prov and m_prov.song_key_fn is not None) else music_projection.song_key_fallback)
    song_meta: dict[str, dict[str, Any]] = {}
    day_songs: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    song_day_sets: dict[str, set[str]] = defaultdict(set)
    song_totals: Counter[str] = Counter()

    for r in play_rows:
        title = str(r["title"] or "").strip()
        if not title:
            continue
        artist = str(r["artist"] or "").strip()
        sid = str(r["song_id"] or "").strip()
        sk = song_key_fn(title, artist)
        loc = r["started_at"].astimezone(tz)
        d_iso = loc.date().isoformat()
        band = _band_for_hour(loc.hour)
        song_totals[sk] += 1
        song_day_sets[sk].add(d_iso)
        if sk not in song_meta:
            song_meta[sk] = {"song_key": sk, "song_id": sid, "title": title, "artist": artist}
        elif not song_meta[sk]["song_id"] and sid:
            song_meta[sk]["song_id"] = sid
        slot = day_songs[d_iso].get(sk)
        if slot is None:
            day_songs[d_iso][sk] = {
                "song_key": sk,
                "song_id": sid,
                "title": title,
                "artist": artist,
                "plays": 1,
                "band": band,
            }
        else:
            slot["plays"] += 1
            if not slot["band"] and band:
                slot["band"] = band

    # 2. 用户对单曲写过的加密原话 & 已生成曲绘（经 domain_registry 提供器，未注册时平滑降级为空）
    song_notes_map: dict[str, list[str]] = defaultdict(list)
    if song_meta and sealer and sealer.ready and m_prov and m_prov.memory_film_notes_fn is not None:
        loaded_notes = await m_prov.memory_film_notes_fn(conn, sealer, owner, list(song_meta.keys())[:200], 200)
        for k, vals in loaded_notes.items():
            song_notes_map[k].extend(vals)

    art_by_song_id: dict[str, str] = {}
    all_sids = [m["song_id"] for m in song_meta.values() if m.get("song_id")]
    if all_sids and m_prov and m_prov.memory_film_art_fn is not None:
        try:
            art_by_song_id = await m_prov.memory_film_art_fn(conn, all_sids[:200], 200)
        except Exception:  # noqa: BLE001
            pass

    # 3. 已封存日页（原话、日记、地点、照片概况）
    dp_rows = await conn.fetch(
        """SELECT DISTINCT ON (on_date) on_date, payload
             FROM day_pages
            WHERE on_date >= $1
            ORDER BY on_date DESC, version DESC
            LIMIT 120""",
        since_day,
    )
    day_pages_map: dict[str, dict[str, Any]] = {}
    for dr in dp_rows:
        raw = open_if_sealed(sealer, dr["payload"])
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            day_pages_map[dr["on_date"].isoformat()] = parsed

    # 4. 真实照片元数据（地点与时间，仅非废纸篓）
    photo_rows = await conn.fetch(
        """SELECT on_date, taken_at, place, place_detail, favorite, latitude, longitude
             FROM photo_assets
            WHERE on_date >= $1 AND NOT trashed
            ORDER BY taken_at ASC
            LIMIT 2000""",
        since_day,
    )
    day_photos: dict[str, dict[str, Any]] = {}
    day_photo_coords: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for pr in photo_rows:
        d_iso = pr["on_date"].isoformat()
        slot = day_photos.setdefault(d_iso, {"count": 0, "favorites": 0, "places": [], "first_at": "", "last_at": ""})
        slot["count"] += 1
        if pr["favorite"]:
            slot["favorites"] += 1
        hhmm = pr["taken_at"].astimezone(tz).strftime("%H:%M") if pr["taken_at"] else ""
        if hhmm:
            if not slot["first_at"]:
                slot["first_at"] = hhmm
            slot["last_at"] = hhmm
        pname = _clip(open_if_sealed(sealer, pr["place"]) or open_if_sealed(sealer, pr["place_detail"]), 32)
        if pname and pname not in slot["places"]:
            slot["places"].append(pname)
        lat_s = open_if_sealed(sealer, pr["latitude"])
        lon_s = open_if_sealed(sealer, pr["longitude"])
        if lat_s and lon_s:
            try:
                day_photo_coords[d_iso].append((float(lat_s), float(lon_s)))
            except ValueError:
                pass

    # 5. 外出片段（life_episodes kind='outing' 的真实地名与站名，不碰录音）
    ep_rows = await conn.fetch(
        """SELECT local_day, start_at, end_at, payload_sealed
             FROM life_episodes
            WHERE local_day >= $1 AND kind = 'outing'
            ORDER BY local_day DESC, start_at ASC
            LIMIT 240""",
        since_day,
    )
    day_outings: dict[str, list[dict[str, str]]] = defaultdict(list)
    for er in ep_rows:
        d_iso = er["local_day"].isoformat()
        raw = open_if_sealed(sealer, er["payload_sealed"])
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        names = [
            _clip(x, 30)
            for x in [*(obj.get("places") or []), *(obj.get("stations") or [])]
            if str(x or "").strip()
        ]
        st_hhmm = er["start_at"].astimezone(tz).strftime("%H:%M") if er["start_at"] else ""
        en_hhmm = er["end_at"].astimezone(tz).strftime("%H:%M") if er["end_at"] else ""
        for nm in names[:4]:
            day_outings[d_iso].append({"name": nm, "area": "", "first_at": st_hhmm, "last_at": en_hhmm})

    # 6. 汇总候选夜晚（按多模态丰富度排序，并始终包含显式请求的 focus_date）
    candidate_days = sorted(
        set(day_songs.keys()) | set(day_pages_map.keys()) | set(day_photos.keys()) | set(day_outings.keys()),
        reverse=True,
    )
    scored: list[tuple[int, str]] = []
    for d_iso in candidate_days:
        dp = day_pages_map.get(d_iso) or {}
        richness = (
            (2 if day_songs.get(d_iso) else 0)
            + (2 if (dp.get("journal") or dp.get("words")) else 0)
            + (1 if (day_outings.get(d_iso) or dp.get("places")) else 0)
            + (1 if (day_photos.get(d_iso) or (dp.get("photos") or {}).get("count")) else 0)
        )
        if d_iso == focus_date:
            richness += 10
        if richness >= 2 or d_iso == focus_date:
            scored.append((richness, d_iso))
    scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    picked_days = sorted({d for _, d in scored[:max_nights]}, reverse=True)

    nights: list[dict[str, Any]] = []
    place_days: dict[str, list[str]] = defaultdict(list)
    place_songs: dict[str, Counter[str]] = defaultdict(Counter)

    for d_iso in picked_days:
        d_obj = date.fromisoformat(d_iso)
        dp = day_pages_map.get(d_iso) or {}
        songs_list = sorted(day_songs.get(d_iso, {}).values(), key=lambda s: (-s["plays"], s["title"]))[:6]
        formatted_songs = []
        for s in songs_list:
            sid = s["song_id"]
            sid_q = quote(sid, safe="") if sid else ""
            formatted_songs.append({
                **s,
                "cover_url": f"/api/music/cover/{sid_q}" if sid_q else "",
                "stream_url": f"/api/music/stream/{sid_q}" if sid_q else "",
                "art_url": art_by_song_id.get(sid, ""),
                "notes": song_notes_map.get(s["song_key"], [])[:2],
            })

        places_seen: set[str] = set()
        places_list: list[dict[str, str]] = []
        for p in day_outings.get(d_iso, []):
            if p["name"] not in places_seen:
                places_seen.add(p["name"])
                places_list.append(p)
        for raw_p in dp.get("places") or []:
            nm = _clip(raw_p.get("name") if isinstance(raw_p, dict) else raw_p, 30)
            if nm and nm not in places_seen:
                places_seen.add(nm)
                places_list.append({"name": nm, "area": "", "first_at": "", "last_at": ""})
        ph_info = day_photos.get(d_iso)
        if not ph_info and isinstance(dp.get("photos"), dict) and int(dp["photos"].get("count") or 0) > 0:
            raw_ph = dp["photos"]
            ph_info = {
                "count": int(raw_ph.get("count") or 0),
                "favorites": int(raw_ph.get("favorites") or 0),
                "places": [
                    _clip(x.get("name") if isinstance(x, dict) else x, 30)
                    for x in (raw_ph.get("places") or [])[:5]
                    if (x.get("name") if isinstance(x, dict) else x)
                ],
                "first_at": str(raw_ph.get("first_at") or ""),
                "last_at": str(raw_ph.get("last_at") or ""),
            }
        for pn in (ph_info or {}).get("places") or []:
            if pn and pn not in places_seen:
                places_seen.add(pn)
                places_list.append({"name": pn, "area": "相册地点", "first_at": "", "last_at": ""})

        # 仅保留真实原话（日记 / 当日原话 / 单曲笔记），绝不生成 AI 总结
        quotes: list[dict[str, str]] = []
        for j in (dp.get("journal") or [])[:2]:
            if isinstance(j, dict) and str(j.get("body") or "").strip():
                quotes.append({"source": "journal", "at": "", "text": _clip(j["body"], 140)})
        for w in (dp.get("words") or [])[:2]:
            if isinstance(w, dict) and str(w.get("text") or "").strip():
                quotes.append({"source": "words", "at": str(w.get("at") or ""), "text": _clip(w["text"], 120)})
        for s in formatted_songs[:2]:
            for nq in s["notes"][:1]:
                quotes.append({"source": "song_note", "at": s["title"], "text": nq})

        accent_art = ""
        for s in formatted_songs:
            if s["art_url"]:
                accent_art = s["art_url"]
                break
            if not accent_art and s["cover_url"]:
                accent_art = s["cover_url"]

        missing = []
        if not formatted_songs:
            missing.append("music")
        if not places_list:
            missing.append("places")
        if not ph_info or not ph_info.get("count"):
            missing.append("photos")
        if not quotes:
            missing.append("quotes")

        for pl in places_list[:4]:
            if d_iso not in place_days[pl["name"]]:
                place_days[pl["name"]].append(d_iso)
            for s in formatted_songs[:3]:
                place_songs[pl["name"]][s["title"]] += s["plays"]

        nights.append({
            "date": d_iso,
            "weekday": _WEEKDAYS_ZH[d_obj.weekday()],
            "songs": formatted_songs,
            "places": places_list[:6],
            "route_arc": _normalize_arc(day_photo_coords.get(d_iso, [])),
            "photos": ph_info or {"count": 0, "favorites": 0, "places": [], "first_at": "", "last_at": ""},
            "quotes": quotes[:4],
            "accent_art_url": accent_art,
            "missing": missing,
        })

    picked_set = set(picked_days)
    song_threads = []
    for sk, meta in song_meta.items():
        dates = sorted(song_day_sets[sk] & picked_set, reverse=True)
        if not dates:
            continue
        sid = meta["song_id"]
        sid_q = quote(sid, safe="") if sid else ""
        song_threads.append({
            "song_key": sk,
            "song_id": sid,
            "title": meta["title"],
            "artist": meta["artist"],
            "total_plays": int(song_totals[sk]),
            "cover_url": f"/api/music/cover/{sid_q}" if sid_q else "",
            "stream_url": f"/api/music/stream/{sid_q}" if sid_q else "",
            "art_url": art_by_song_id.get(sid, ""),
            "notes": song_notes_map.get(sk, [])[:3],
            "dates": dates,
        })
    song_threads.sort(key=lambda s: (-len(s["dates"]), -s["total_plays"], s["title"]))

    place_threads = [
        {
            "name": pname,
            "dates": sorted(set(ds), reverse=True),
            "songs": [title for title, _ in place_songs[pname].most_common(4)],
        }
        for pname, ds in place_days.items()
        if ds
    ]
    place_threads.sort(key=lambda p: (-len(p["dates"]), p["name"]))

    return {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": win_days,
        "has_real_memories": bool(nights),
        "nights": nights,
        "song_threads": song_threads[:24],
        "place_threads": place_threads[:24],
    }


def routes() -> list[Route]:
    @http_core.api("sealed")
    async def api_space_memory_film(request: Request, who: Principal) -> Response:
        del who
        raw_days = request.query_params.get("days") or "120"
        try:
            days = int(raw_days)
        except ValueError:
            days = 120
        focus_date = (request.query_params.get("date") or "").strip()[:10]
        tz_id = str(getattr(getattr(http_core.state, "settings", None), "tz", None) or "Asia/Tokyo")
        async with http_core.state.pool.acquire() as conn:
            out = await build_memory_film(
                conn,
                http_core.state.sealer,
                tz_id=tz_id,
                days=days,
                focus_date=focus_date,
            )
        resp = http_core._json(200, out)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return [Route("/api/space/memory-film", api_space_memory_film, methods=["GET"])]
