"""地面 GPS 轨迹路网吸附（Map Matching）与数据库缓存。

默认关闭（不向公网第三方服务发送真实 GPS 经纬度坐标）；仅在显式配置 HAKONIWA_MAP_MATCH_URL 指向自建离线 OSRM 实例时启用。
每个室外段按坐标哈希写入 map_match_cache（配合 Sealer 加密与过期 TTL 及负缓存）；
沿路径弧长插值保留真实时间戳与速度梯度，GET 请求路径默认 cache_only 零阻塞并异步回填。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
import httpx

from . import viewer

DEFAULT_MAP_MATCH_URL = ""
_MAX_INPUT_POINTS = 70
_MAX_ONLINE_CALLS_PER_DAY = 4
_MIN_CONFIDENCE = 0.25
_MAX_SUBMATCH_JUMP_M = 300.0
_CACHE_TTL_DAYS = 30
_MISS_TTL_HOURS = 6
_BG_INFLIGHT: set[str] = set()


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _match_url() -> str:
    raw = os.environ.get("HAKONIWA_MAP_MATCH_URL")
    if raw is None:
        return DEFAULT_MAP_MATCH_URL
    cleaned = raw.strip().rstrip("/")
    if cleaned.lower() in ("", "0", "off", "false", "none"):
        return ""
    return cleaned


def _profile_for(mode: str) -> str:
    if mode == "transit":
        return "driving"
    if mode == "cycling":
        return "cycling"
    return "foot"


def _downsample(pts: list[list[Any]], cap: int) -> list[list[Any]]:
    if cap <= 0:
        return []
    if len(pts) <= cap:
        return pts
    if cap == 1:
        return [pts[0]]
    stride = (len(pts) - 1) / float(cap - 1)
    idxs = sorted({0, len(pts) - 1, *(int(round(k * stride)) for k in range(1, cap - 1))})
    return [pts[i] for i in idxs]


def _seg_hash(profile: str, pts: list[list[Any]]) -> str:
    coords = ";".join(f"{round(float(p[1]), 5)},{round(float(p[0]), 5)}" for p in pts)
    return hashlib.sha1(f"{profile}:{coords}".encode("utf-8")).hexdigest()


def _interpolate_along_arc(
    coords: list[list[float]],
    src_pts: list[list[Any]],
) -> list[list[Any]]:
    """按匹配路径累计弧长比例，从原始点列插值时间戳与瞬时速度，保留速度渐变曲线。"""
    src_cum = [0.0]
    for i in range(1, len(src_pts)):
        src_cum.append(src_cum[-1] + _haversine_m(float(src_pts[i - 1][0]), float(src_pts[i - 1][1]), float(src_pts[i][0]), float(src_pts[i][1])))
    src_total = max(src_cum[-1], 1e-6)
    src_fracs = [d / src_total for d in src_cum] if src_cum[-1] > 0 else [i / max(1, len(src_pts) - 1) for i in range(len(src_pts))]

    dst_cum = [0.0]
    for i in range(1, len(coords)):
        dst_cum.append(dst_cum[-1] + _haversine_m(float(coords[i - 1][1]), float(coords[i - 1][0]), float(coords[i][1]), float(coords[i][0])))
    dst_total = max(dst_cum[-1], 1e-6)

    out: list[list[Any]] = []
    j = 0
    last_src = len(src_pts) - 1
    for i, c in enumerate(coords):
        f = (dst_cum[i] / dst_total) if dst_cum[-1] > 0 else (i / max(1, len(coords) - 1))
        if i == len(coords) - 1:
            p_end = src_pts[last_src]
            t_val = int(p_end[2])
            s_val = float(p_end[3]) if len(p_end) >= 4 else 4.0
            out.append([round(float(c[1]), 6), round(float(c[0]), 6), t_val, round(s_val, 2)])
            continue
        while j < last_src - 1 and src_fracs[j + 1] < f:
            j += 1
        f0, f1 = src_fracs[j], src_fracs[min(j + 1, last_src)]
        alpha = max(0.0, min(1.0, (f - f0) / max(1e-6, f1 - f0))) if f1 > f0 else 0.0
        p0, p1 = src_pts[j], src_pts[min(j + 1, last_src)]
        t_val = int(round(int(p0[2]) + (int(p1[2]) - int(p0[2])) * alpha))
        s0 = float(p0[3]) if len(p0) >= 4 else 4.0
        s1 = float(p1[3]) if len(p1) >= 4 else s0
        spd = round(s0 + (s1 - s0) * alpha, 1)
        out.append([round(float(c[1]), 6), round(float(c[0]), 6), t_val, spd])
    return out


async def _read_cache(conn: asyncpg.Connection, h: str, sealer: Any = None) -> tuple[str, list[list[Any]] | None]:
    """返回 ('hit', pts) / ('miss', None) / ('absent', None)。兼容旧明文与新 Sealer 加密缓存。"""
    try:
        row = await conn.fetchrow("SELECT points_json, is_miss, expires_at FROM map_match_cache WHERE seg_hash = $1", h)
    except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError, AttributeError):
        try:
            raw = await conn.fetchval("SELECT points_json FROM map_match_cache WHERE seg_hash = $1", h)
        except asyncpg.UndefinedTableError:
            return "absent", None
        if not raw:
            return "absent", None
        row = {"points_json": raw, "is_miss": False, "expires_at": None}
    if not row:
        return "absent", None
    exp = row.get("expires_at") if isinstance(row, dict) else row["expires_at"]
    if isinstance(exp, datetime) and exp < datetime.now(timezone.utc):
        return "absent", None
    is_miss = bool(row.get("is_miss") if isinstance(row, dict) else row["is_miss"])
    if is_miss:
        return "miss", None
    raw = str((row.get("points_json") if isinstance(row, dict) else row["points_json"]) or "")
    if not raw:
        return "absent", None
    if raw.startswith("enc:v1:") and sealer is not None:
        try:
            raw = sealer.open(raw)
        except Exception:  # noqa: BLE001
            return "absent", None
    try:
        parsed = json.loads(raw)
        return ("hit", parsed) if isinstance(parsed, list) and len(parsed) >= 2 else ("absent", None)
    except ValueError:
        return "absent", None


async def _write_cache(
    conn: asyncpg.Connection,
    h: str,
    profile: str,
    pts: list[list[Any]] | None,
    *,
    is_miss: bool = False,
    sealer: Any = None,
) -> None:
    if not viewer.writes_allowed():
        return
    now_utc = datetime.now(timezone.utc)
    expires_at = now_utc + (timedelta(hours=_MISS_TTL_HOURS) if is_miss else timedelta(days=_CACHE_TTL_DAYS))
    payload = "" if is_miss else json.dumps(pts or [], separators=(",", ":"))
    if payload and sealer is not None:
        payload = sealer.seal(payload)
    try:
        await conn.execute(
            """INSERT INTO map_match_cache(seg_hash, profile, points_json, is_miss, expires_at)
               VALUES ($1, $2, $3, $4, $5)
               ON CONFLICT (seg_hash) DO UPDATE
               SET points_json = EXCLUDED.points_json,
                   is_miss = EXCLUDED.is_miss,
                   expires_at = EXCLUDED.expires_at""",
            h, profile, payload, is_miss, expires_at,
        )
    except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
        if not is_miss:
            try:
                await conn.execute(
                    """INSERT INTO map_match_cache(seg_hash, profile, points_json)
                       VALUES ($1, $2, $3)
                       ON CONFLICT (seg_hash) DO NOTHING""",
                    h, profile, payload,
                )
            except asyncpg.UndefinedTableError:
                pass


async def _fetch_osrm_match(
    http: httpx.AsyncClient,
    base_url: str,
    profile: str,
    pts: list[list[Any]],
) -> list[list[Any]] | None:
    coords_str = ";".join(f"{float(p[1]):.6f},{float(p[0]):.6f}" for p in pts)
    url = f"{base_url}/match/v1/{profile}/{coords_str}"
    params: dict[str, str] = {
        "geometries": "geojson",
        "overview": "full",
        "tidy": "true",
        "radiuses": ";".join("25" for _ in pts),
    }
    ts_list = [int(p[2]) for p in pts]
    if all(ts_list[i] > ts_list[i - 1] for i in range(1, len(ts_list))):
        params["timestamps"] = ";".join(str(t) for t in ts_list)
    try:
        resp = await http.get(url, params=params, timeout=3.0)
        if resp.status_code != 200:
            return None
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return None

    matchings = data.get("matchings")
    if not isinstance(matchings, list) or not matchings:
        return None
    coords: list[list[float]] = []
    for m in matchings:
        if not isinstance(m, dict):
            continue
        conf = m.get("confidence")
        if conf is not None and float(conf) < _MIN_CONFIDENCE:
            continue
        geom = m.get("geometry") or {}
        c_list = geom.get("coordinates")
        if not isinstance(c_list, list) or len(c_list) < 2:
            continue
        # 若多个子匹配之间出现跨街区断裂跳变，不强拼成直线，直接回退原始轨迹
        if coords:
            jump_m = _haversine_m(float(coords[-1][1]), float(coords[-1][0]), float(c_list[0][1]), float(c_list[0][0]))
            if jump_m > _MAX_SUBMATCH_JUMP_M:
                return None
        for c in c_list:
            if isinstance(c, list) and len(c) >= 2:
                if not coords or coords[-1] != c:
                    coords.append(c)
    if len(coords) < 2:
        return None
    return _interpolate_along_arc(coords, pts)


async def match_segments(
    conn: asyncpg.Connection,
    segments: list[dict[str, Any]],
    *,
    base_url: str | None = None,
    http: httpx.AsyncClient | None = None,
    sealer: Any = None,
    cache_only: bool = False,
    bg_pool: Any = None,
) -> list[dict[str, Any]]:
    """对室外连续轨迹段执行路网吸附。cache_only=True 时只读缓存零阻塞，并将缺失段派往后台异步回填。"""
    url = _match_url() if base_url is None else base_url.strip().rstrip("/")
    if not url or not segments:
        return segments

    own_http = http is None and not cache_only
    client = http if http is not None else (None if cache_only else httpx.AsyncClient(timeout=3.5))
    online_calls = 0
    bg_todo: list[tuple[str, str, list[list[Any]]]] = []
    try:
        for seg in segments:
            if seg.get("is_gap") or seg.get("rail_label"):
                continue
            pts = seg.get("points") or []
            if len(pts) < 4 or float(seg.get("distance_m") or 0.0) < 120.0:
                continue
            profile = _profile_for(str(seg.get("mode") or "walking"))
            sampled = _downsample(pts, _MAX_INPUT_POINTS)
            h = _seg_hash(profile, sampled)

            status, cached = await _read_cache(conn, h, sealer=sealer)
            if status == "hit" and cached is not None:
                seg["points"] = cached
                seg["map_matched"] = True
                continue
            if status == "miss":
                continue
            if cache_only:
                if len(bg_todo) < _MAX_ONLINE_CALLS_PER_DAY and h not in _BG_INFLIGHT:
                    bg_todo.append((h, profile, sampled))
                continue
            if online_calls >= _MAX_ONLINE_CALLS_PER_DAY:
                continue
            online_calls += 1
            assert client is not None
            matched = await _fetch_osrm_match(client, url, profile, sampled)
            if matched is not None:
                await _write_cache(conn, h, profile, matched, is_miss=False, sealer=sealer)
                seg["points"] = matched
                seg["map_matched"] = True
            else:
                await _write_cache(conn, h, profile, None, is_miss=True, sealer=sealer)
    finally:
        if own_http and client is not None:
            await client.aclose()

    if cache_only and bg_todo and bg_pool is not None:
        schedule_background_match(bg_pool, url, bg_todo, sealer=sealer)
    return segments


def schedule_background_match(
    pool: Any,
    base_url: str,
    jobs: list[tuple[str, str, list[list[Any]]]],
    *,
    sealer: Any = None,
) -> None:
    """后台异步回填 OSRM 路网吸附缓存，绝不阻塞 GET /api/space/review/footprints。"""
    if not viewer.writes_allowed():
        return
    todo = [j for j in jobs if j[0] not in _BG_INFLIGHT]
    if not todo:
        return
    for h, _, _ in todo:
        _BG_INFLIGHT.add(h)

    async def _worker() -> None:
        try:
            async with httpx.AsyncClient(timeout=3.5) as client:
                for h, profile, sampled in todo:
                    matched = await _fetch_osrm_match(client, base_url, profile, sampled)
                    try:
                        async with pool.acquire() as conn:
                            await _write_cache(conn, h, profile, matched, is_miss=(matched is None), sealer=sealer)
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            for h, _, _ in todo:
                _BG_INFLIGHT.discard(h)

    try:
        asyncio.create_task(_worker())
    except RuntimeError:
        for h, _, _ in todo:
            _BG_INFLIGHT.discard(h)
