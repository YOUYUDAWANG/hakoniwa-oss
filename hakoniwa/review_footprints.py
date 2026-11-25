"""复盘足迹与 GPS 轨迹合成（由 review_hub.py 外拆，Wave C）。"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import calendar_hub, footprint, life_sense, map_match, place_names, review_rhythm, tokyo_rail
from .config import Settings
from .review_rhythm import (
    _WEEKDAY_ZH,
    _build_signal_ribbon,
    _resolve_window_bounds,
    _safe_open,
    logical_review_date,
    review_window,
)
from .seal import Sealer


# ============================================================================
# 足迹与 GPS 轨迹合成（融合 fanear_files WGS-84 轨迹 + place_visits + 录音/照片锚点）
# ============================================================================

# 足迹文件怎么挑、怎么解（饭耳的 route / stops / motions、GCJ-02 纠偏、4MB 上限）在 footprint，助手的上下文也用它（规范 4）
_GPS_MAX_FILE_BYTES = footprint.MAX_FILE_BYTES
_valid_gps_coord = footprint.valid_coord


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(min(1.0, a)), math.sqrt(max(0.0, 1.0 - a)))


_gcj_delta = footprint.gcj_delta
_normalize_wgs84 = footprint.to_wgs84


def _fmt_distance(meters: float) -> str:
    m = max(0.0, float(meters or 0.0))
    if m >= 1000.0:
        return f"{m / 1000.0:.2f} km"
    return f"{int(round(m))} m"


def _fmt_duration_min(minutes: int) -> str:
    m = max(0, int(minutes))
    if m >= 60:
        h, rem = divmod(m, 60)
        return f"{h}h {rem}m" if rem else f"{h}h"
    return f"{m}m"


_normalize_motion_mode = footprint.motion_mode


def _mode_zh(mode: str) -> str:
    return {
        "walking": "步行",
        "cycling": "骑行",
        "transit": "乘车/交通",
        "gap": "地下/信号中断区间",
    }.get(mode, "移动")


def _clean_gps_route_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按时间去重并剔除室内多径漂移尖刺（单点瞬移 >65 m/s 且前后两点距离正常）。"""
    if not points:
        return []
    ordered = sorted(points, key=lambda x: x["dt"])
    has_accurate = sum(1 for p in ordered if (p.get("acc") or 0) <= 120) >= max(3, len(ordered) // 4)
    filtered: list[dict[str, Any]] = []
    for p in ordered:
        if has_accurate and (p.get("acc") or 0) > 320:
            continue
        if filtered:
            prev = filtered[-1]
            dt_s = (p["dt"] - prev["dt"]).total_seconds()
            dist = _haversine_m(prev["lat"], prev["lon"], p["lat"], p["lon"])
            if dt_s <= 1.0 and dist < 2.5:
                continue
        filtered.append(p)

    if len(filtered) < 3:
        return filtered

    out: list[dict[str, Any]] = [filtered[0]]
    for i in range(1, len(filtered) - 1):
        prev = out[-1]
        cur = filtered[i]
        nxt = filtered[i + 1]
        d1 = _haversine_m(prev["lat"], prev["lon"], cur["lat"], cur["lon"])
        d2 = _haversine_m(cur["lat"], cur["lon"], nxt["lat"], nxt["lon"])
        d_bridge = _haversine_m(prev["lat"], prev["lon"], nxt["lat"], nxt["lon"])
        dt1 = max(1.0, (cur["dt"] - prev["dt"]).total_seconds())
        dt2 = max(1.0, (nxt["dt"] - cur["dt"]).total_seconds())
        # 典型基站/Wi-Fi 飞点：单步速度 > 60 m/s 且回到原位附近
        if d1 > 300 and d2 > 300 and d_bridge < min(d1, d2) * 0.35 and (d1 / dt1 > 55 or d2 / dt2 > 55):
            continue
        out.append(cur)
    out.append(filtered[-1])
    return out


def _downsample_coords(pts: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    if len(pts) <= cap or cap < 2:
        return pts
    keep = {0, len(pts) - 1}
    stride = (len(pts) - 1) / float(cap - 1)
    for i in range(1, cap - 1):
        keep.add(int(round(i * stride)))
    return [pts[idx] for idx in sorted(keep)]


def _interpolate_coord_at(
    target_dt: datetime,
    route_pts: list[dict[str, Any]],
    stops: list[dict[str, Any]],
    *,
    max_gap_s: float = 2700.0,
) -> tuple[float, float, int | None, str] | None:
    """将某个时刻（如一场录音或一条地名到访）对齐到当日停留点或轨迹插值坐标。"""
    for st in stops:
        arr = st.get("arr_dt")
        dep = st.get("dep_dt") or (arr + timedelta(minutes=30) if isinstance(arr, datetime) else None)
        if isinstance(arr, datetime) and isinstance(dep, datetime):
            if (arr - timedelta(minutes=15)) <= target_dt <= (dep + timedelta(minutes=15)):
                return st["lat"], st["lon"], st.get("index"), str(st.get("name") or "")

    if not route_pts:
        return None

    best_idx = 0
    best_diff = abs((route_pts[0]["dt"] - target_dt).total_seconds())
    for idx, pt in enumerate(route_pts):
        diff = abs((pt["dt"] - target_dt).total_seconds())
        if diff < best_diff:
            best_diff = diff
            best_idx = idx
        if pt["dt"] >= target_dt and idx > 0:
            prev = route_pts[idx - 1]
            span = (pt["dt"] - prev["dt"]).total_seconds()
            if prev["dt"] <= target_dt <= pt["dt"] and 0 < span <= max_gap_s:
                ratio = (target_dt - prev["dt"]).total_seconds() / span
                la = round(prev["lat"] + (pt["lat"] - prev["lat"]) * ratio, 6)
                lo = round(prev["lon"] + (pt["lon"] - prev["lon"]) * ratio, 6)
                return la, lo, None, ""
            break

    if best_diff <= max_gap_s:
        near = route_pts[best_idx]
        return near["lat"], near["lon"], None, ""
    return None


async def _load_gps_days_bundle(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    days: list[date],
    tz: ZoneInfo,
) -> dict[date, dict[str, Any]]:
    """这几天的结构化轨迹，按凌晨 4 点归日。文件的挑选和解析在 footprint（助手的上下文用同一个），这里只分到哪一天。"""
    if not days:
        return {}
    wanted = set(days)
    buckets: dict[date, dict[str, Any]] = {
        d: {
            "route": [],
            "stops": [],
            "motions": [],
            "reported_distance_m": 0.0,
            "reported_moving_s": 0,
            "coord_sys": "WGS-84",
        }
        for d in days
    }

    def _day_of(loc_dt: datetime, file_d: date | None, rich: bool) -> date | None:
        ld = logical_review_date(loc_dt, tz)
        if ld in wanted:
            return ld
        # 饭耳的文件写明了是哪一天：凌晨 4 点前的点照旧算这一天
        if rich and file_d in wanted and loc_dt.date() == file_d:
            return file_d
        return None

    for f in await footprint.load(conn, sealer, days, tz):
        file_d = f["file_date"]
        rich = f["rich"]
        src_kind = str(f.get("source_kind") or ("overland" if str(f.get("path") or "").startswith("overland/") else "fanear"))
        noon = datetime.combine(file_d, time(12, 0), tzinfo=tz) if file_d is not None else None
        if rich and file_d in wanted:
            b_file = buckets[file_d]
            b_file["coord_sys"] = f["coord_sys"]
            b_file["reported_distance_m"] = max(b_file["reported_distance_m"], f["distance_m"])
            b_file["reported_moving_s"] = max(b_file["reported_moving_s"], f["moving_s"])
        for rp in f["route"]:
            dt_val = rp["at"] or noon
            if dt_val is None:
                continue
            loc_dt = dt_val.astimezone(tz)
            ld = _day_of(loc_dt, file_d, rich)
            if ld is None:
                continue
            buckets[ld]["route"].append({
                "lat": rp["lat"],
                "lon": rp["lon"],
                "dt": loc_dt,
                "speed": rp["speed"],
                "acc": rp["acc"],
                "src": src_kind,
                "transit_tap": bool(rp.get("transit_tap")),
            })
            if rp["name"]:      # 通用格式里带地名的点也是一个停留点
                dep = rp["departed_at"]
                buckets[ld]["stops"].append({"lat": rp["lat"], "lon": rp["lon"], "arr_dt": loc_dt,
                                             "dep_dt": dep.astimezone(tz) if dep else None, "name": rp["name"][:80]})
        for st in f["stops"]:
            if st["lat"] is None:      # 轨迹页要画在地图上：没坐标的停留点不收
                continue
            arr_dt = st["arrived_at"] or noon
            if arr_dt is None:
                continue
            arr_loc = arr_dt.astimezone(tz)
            ld = _day_of(arr_loc, file_d, rich)
            if ld is None:
                continue
            dep = st["departed_at"]
            buckets[ld]["stops"].append({"lat": st["lat"], "lon": st["lon"], "arr_dt": arr_loc,
                                         "dep_dt": dep.astimezone(tz) if dep else None, "name": st["name"]})
        for mo in f["motions"]:
            m_st = mo["start"].astimezone(tz)
            ld = _day_of(m_st, file_d, rich)
            if ld is None:
                continue
            buckets[ld]["motions"].append({"start_dt": m_st, "end_dt": mo["end"].astimezone(tz), "mode": mo["mode"]})

    return buckets


def _event_for_stop(events: list[dict[str, Any]], arr: datetime, dep: datetime | None, stop_name: str) -> str:
    """这一站对得上的日程名：时间重叠，且日程地点里出现这一站的町名（只靠时间会把在家开的线上会也挂上）。"""
    town = re.sub(r"\d+丁目.*$", "", stop_name or "").strip()
    if len(town) < 2:
        return ""
    st_end = dep or (arr + timedelta(minutes=30))
    for ev in events:
        loc = str(ev.get("location") or "")
        if town not in loc:
            continue
        try:
            e0 = datetime.fromisoformat(str(ev.get("start_at") or ""))
        except ValueError:
            continue
        try:
            e1 = datetime.fromisoformat(str(ev.get("end_at") or "")) if ev.get("end_at") else e0 + timedelta(hours=2)
        except ValueError:
            e1 = e0 + timedelta(hours=2)
        if min(st_end, e1) > max(arr, e0):
            return str(ev.get("title") or "")[:60]
    return ""


def _auto_detect_stops_from_route(route_pts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """当 GPX/通用轨迹未显式附带 stops 时，按 65m 驻留半径 >= 12 分钟自动聚类识别停留点。"""
    if len(route_pts) < 6:
        return []
    stops: list[dict[str, Any]] = []
    i = 0
    n = len(route_pts)
    while i < n:
        j = i + 1
        sum_lat = route_pts[i]["lat"]
        sum_lon = route_pts[i]["lon"]
        cnt = 1
        while j < n:
            c_lat = sum_lat / cnt
            c_lon = sum_lon / cnt
            if _haversine_m(c_lat, c_lon, route_pts[j]["lat"], route_pts[j]["lon"]) <= 65.0:
                sum_lat += route_pts[j]["lat"]
                sum_lon += route_pts[j]["lon"]
                cnt += 1
                j += 1
            else:
                break
        dur_s = (route_pts[j - 1]["dt"] - route_pts[i]["dt"]).total_seconds()
        if dur_s >= 720 and cnt >= 3:
            stops.append({
                "lat": round(sum_lat / cnt, 6),
                "lon": round(sum_lon / cnt, 6),
                "arr_dt": route_pts[i]["dt"],
                "dep_dt": route_pts[j - 1]["dt"],
                "name": "",
            })
            i = j
        else:
            i += 1
    return stops


def _prefer_primary_route_source(raw_pts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 5 分钟桶确立足迹主源优先级（overland > fanear），消除双源交错混排拉锯齿与里程虚高。"""
    ov_buckets = {int(p["dt"].timestamp() // 300) for p in raw_pts if p.get("src") == "overland"}
    if not ov_buckets:
        return raw_pts
    return [
        p for p in raw_pts
        if p.get("src") == "overland" or int(p["dt"].timestamp() // 300) not in ov_buckets
    ]


async def _build_day_footprint_summary(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    on_d: date,
    tz: ZoneInfo,
    active_sessions: list[dict[str, Any]] | None = None,
    raw_day_bundle: dict[str, Any] | None = None,
    compact: bool = False,
    bg_pool: Any = None,
) -> dict[str, Any]:
    """构建单日 GPS 轨迹、分段运动方式、停留点、录音/照片空间锚点与行程明细。"""
    if raw_day_bundle is None:
        bundles = await _load_gps_days_bundle(conn, sealer, days=[on_d], tz=tz)
        raw_day_bundle = bundles.get(on_d) or {
            "route": [],
            "stops": [],
            "motions": [],
            "reported_distance_m": 0.0,
            "reported_moving_s": 0,
        }

    route_pts = _clean_gps_route_points(_prefer_primary_route_source(raw_day_bundle.get("route") or []))
    motions = sorted(raw_day_bundle.get("motions") or [], key=lambda m: m["start_dt"])
    raw_stops = sorted(raw_day_bundle.get("stops") or [], key=lambda s: s["arr_dt"])
    # 即使饭耳已有 1 个停留点，仍用 Overland/融合轨迹补全未重叠时段的自动聚停，避免漏掉停留气泡
    if len(route_pts) >= 6:
        auto_stops = _auto_detect_stops_from_route(route_pts)
        for ast in auto_stops:
            a0, a1 = ast["arr_dt"], ast["dep_dt"] or (ast["arr_dt"] + timedelta(minutes=30))
            if not any(
                min(a1, s["dep_dt"] or (s["arr_dt"] + timedelta(minutes=30))) > max(a0, s["arr_dt"])
                for s in raw_stops
            ):
                raw_stops.append(ast)
        raw_stops.sort(key=lambda s: s["arr_dt"])

    # 合并邻近重复停留点（<= 80m 且间隔 <= 10m）
    merged_stops: list[dict[str, Any]] = []
    for st in raw_stops:
        if merged_stops:
            prev = merged_stops[-1]
            prev_end = prev["dep_dt"] or prev["arr_dt"]
            gap_s = (st["arr_dt"] - prev_end).total_seconds()
            dist_m = _haversine_m(prev["lat"], prev["lon"], st["lat"], st["lon"])
            if dist_m <= 80.0 and -300.0 <= gap_s <= 600.0:
                if st["dep_dt"] and (prev["dep_dt"] is None or st["dep_dt"] > prev["dep_dt"]):
                    prev["dep_dt"] = st["dep_dt"]
                if not prev["name"] and st["name"]:
                    prev["name"] = st["name"]
                continue
        merged_stops.append(dict(st))

    win_lo, win_hi = review_window(on_d, tz)
    visit_rows = await conn.fetch(
        """SELECT id, arrived_at, departed_at, name, area
           FROM place_visits
           WHERE on_date = $1 OR (arrived_at >= $2 AND arrived_at < $3)
           ORDER BY arrived_at ASC""",
        on_d,
        win_lo - timedelta(hours=2),
        win_hi,
    )
    unlocated_places: list[dict[str, Any]] = []
    # 停留点和到访对名字（2026-11-15 重写）：每个 GPS 停留点取和它时间重叠最多的那次到访来命名；
    # 落在某个停留点时间里的短到访（同一处挪了几次位置）不另算一站。
    # 原来按到访顺序各找「到达最近」的停留点：到访 11 条、停留点 7 个，配着配着整体错一位，
    # 11-14 在神田錦町待的 3 小时 45 分钟标成了内神田，还多插出几站重复的。
    visits: list[dict[str, Any]] = []
    for vr in visit_rows:
        arr = vr["arrived_at"].astimezone(tz)
        dep = vr["departed_at"].astimezone(tz) if vr["departed_at"] else None
        if logical_review_date(arr, tz) != on_d and (not dep or dep <= win_lo):
            continue
        v_name = place_names.name(_safe_open(sealer, vr["name"]))
        v_area = place_names.area(_safe_open(sealer, vr["area"]), label=v_name)
        if not v_name and not v_area:
            continue
        visits.append({"id": int(vr["id"]), "arr": arr, "dep": dep, "end": dep or (arr + timedelta(minutes=30)),
                       "name": v_name or v_area, "area": v_area if v_name else ""})

    def _overlap_s(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
        return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())

    claimed_visits: set[int] = set()
    for st in merged_stops:
        st_end = st["dep_dt"] or (st["arr_dt"] + timedelta(minutes=30))
        best, best_key = None, None
        for v in visits:
            if v["id"] in claimed_visits:
                continue
            ov = _overlap_s(st["arr_dt"], st_end, v["arr"], v["end"])
            gap = abs((st["arr_dt"] - v["arr"]).total_seconds())
            if ov <= 0 and gap > 600:
                continue
            key = (ov, -gap)
            if best_key is None or key > best_key:
                best, best_key = v, key
        if best is not None:
            claimed_visits.add(best["id"])
            st["name"], st["area"] = best["name"], best["area"]
        else:
            st["name"] = place_names.name(st.get("name") or "")
            st.setdefault("area", "")

    for v in visits:
        if v["id"] in claimed_visits:
            continue
        v_len = max(60.0, (v["end"] - v["arr"]).total_seconds())
        inside = any(
            _overlap_s(st["arr_dt"], st["dep_dt"] or (st["arr_dt"] + timedelta(minutes=30)), v["arr"], v["end"]) >= 0.5 * v_len
            for st in merged_stops
        )
        if inside:
            continue
        interp = _interpolate_coord_at(v["arr"], route_pts, [], max_gap_s=900.0)
        if interp is not None:
            merged_stops.append({"lat": interp[0], "lon": interp[1], "arr_dt": v["arr"], "dep_dt": v["dep"],
                                 "name": v["name"], "area": v["area"]})
        else:
            dur_m = int(round((v["dep"] - v["arr"]).total_seconds() / 60.0)) if v["dep"] and v["dep"] > v["arr"] else None
            unlocated_places.append({
                "id": v["id"],
                "name": v["name"],
                "area": v["area"],
                "start_time": v["arr"].strftime("%H:%M"),
                "end_time": v["dep"].strftime("%H:%M") if v["dep"] else "",
                "duration_minutes": dur_m,
            })

    merged_stops.sort(key=lambda s: s["arr_dt"])

    # 当天的日程：停留点和日程时间对得上、地点里有这一站的町名，就在这一站下面写日程名
    # （2026-11-15：11-14 12:25–13:06 在三田那一站就是日程里的「Astrize 场贩」，页面只写着「三田3丁目」）
    cal_lo = datetime.combine(on_d, time.min, tz)
    day_events = [
        calendar_hub.serialize_event_row(er, sealer, tz)
        for er in await conn.fetch(
            """SELECT * FROM calendar_events
               WHERE status <> 'cancelled' AND NOT all_day AND start_at < $2 AND (end_at > $1 OR (end_at IS NULL AND start_at >= $1))
               ORDER BY start_at LIMIT 30""",
            cal_lo, cal_lo + timedelta(days=1),
        )
        if er["start_at"]
    ]

    # 读取当天带坐标的照片元数据，既作为地图相机锚点，也可辅助给匿名停留点补地名
    photo_rows = await conn.fetch(
        """SELECT taken_at, latitude, longitude, place, place_detail, favorite
           FROM photo_assets
           WHERE on_date = $1 AND NOT trashed AND latitude <> '' AND longitude <> ''
           ORDER BY taken_at ASC""",
        on_d,
    )
    photo_clusters: list[dict[str, Any]] = []
    for pr in photo_rows:
        la_s = _safe_open(sealer, pr["latitude"])
        lo_s = _safe_open(sealer, pr["longitude"])
        pair = _valid_gps_coord(la_s, lo_s)
        if not pair:
            continue
        p_dt = pr["taken_at"].astimezone(tz)
        p_place = _safe_open(sealer, pr["place_detail"]).strip() or _safe_open(sealer, pr["place"]).strip()
        if photo_clusters:
            prev_c = photo_clusters[-1]
            if (
                _haversine_m(prev_c["lat"], prev_c["lon"], pair[0], pair[1]) <= 65.0
                and abs((p_dt - prev_c["last_dt"]).total_seconds()) <= 1500.0
            ):
                prev_c["count"] += 1
                if pr["favorite"]:
                    prev_c["favorite_count"] += 1
                prev_c["last_dt"] = p_dt
                if not prev_c["place"] and p_place:
                    prev_c["place"] = p_place
                continue
        photo_clusters.append({
            "lat": round(pair[0], 6),
            "lon": round(pair[1], 6),
            "dt": p_dt,
            "last_dt": p_dt,
            "time": p_dt.strftime("%H:%M"),
            "count": 1,
            "favorite_count": 1 if pr["favorite"] else 0,
            "place": p_place[:60],
        })

    stops_out: list[dict[str, Any]] = []
    for idx, st in enumerate(merged_stops, 1):
        arr = st["arr_dt"]
        dep = st.get("dep_dt")
        dur_m = max(1, int(round((dep - arr).total_seconds() / 60.0))) if isinstance(dep, datetime) and dep > arr else None
        st_name = (st.get("name") or "").strip()
        if not st_name:
            for pc in photo_clusters:
                if pc["place"] and _haversine_m(st["lat"], st["lon"], pc["lat"], pc["lon"]) <= 120.0:
                    st_name = pc["place"]
                    break
        stops_out.append({
            "index": idx,
            "lat": st["lat"],
            "lon": st["lon"],
            "arr_dt": arr,
            "dep_dt": dep,
            "start_time": arr.strftime("%H:%M"),
            "end_time": dep.strftime("%H:%M") if isinstance(dep, datetime) else "",
            "duration_minutes": dur_m,
            "duration_display": _fmt_duration_min(dur_m) if dur_m is not None else "",
            "name": st_name or f"停留点 {idx}",
            "is_unnamed": not bool(st_name),
            "area": (st.get("area") or "").strip(),
            "event": _event_for_stop(day_events, arr, dep, st_name),
            "sessions": [],
            "photo_count": sum(
                pc["count"]
                for pc in photo_clusters
                if _haversine_m(st["lat"], st["lon"], pc["lat"], pc["lon"]) <= 95.0
            ),
        })

    # 若调用方未传入 active_sessions，则做纯只读查询（兼容 hk_view 只读连接）
    if active_sessions is None:
        s_rows = await conn.fetch(
            """SELECT id, session_key, started_at, ended_at, title, session_kind
               FROM recording_sessions
               WHERE on_date = $1 AND session_kind <> 'noise'
               ORDER BY started_at ASC""",
            on_d,
        )
        active_sessions = [
            {
                "id": int(sr["id"]),
                "session_key": str(sr["session_key"]),
                "started_at": sr["started_at"].isoformat(),
                "ended_at": sr["ended_at"].isoformat(),
                "start_time": sr["started_at"].astimezone(tz).strftime("%H:%M"),
                "end_time": sr["ended_at"].astimezone(tz).strftime("%H:%M"),
                "duration_minutes": max(1, int(round((sr["ended_at"] - sr["started_at"]).total_seconds() / 60.0))),
                "title": _safe_open(sealer, sr["title"]).strip() or "对话记录",
                "session_kind": str(sr["session_kind"]),
            }
            for sr in s_rows
        ]

    session_pins: list[dict[str, Any]] = []
    for sess in active_sessions:
        s_dt = life_sense.parse_at(sess.get("started_at"), tz)
        e_dt = life_sense.parse_at(sess.get("ended_at"), tz)
        if s_dt is None:
            continue
        mid_dt = s_dt + (e_dt - s_dt) / 2 if e_dt and e_dt > s_dt else s_dt
        loc_hit = _interpolate_coord_at(mid_dt, route_pts, stops_out, max_gap_s=2700.0)
        if loc_hit is None:
            loc_hit = _interpolate_coord_at(s_dt, route_pts, stops_out, max_gap_s=2700.0)
        if loc_hit is None:
            continue
        la, lo, stop_idx, stop_nm = loc_hit
        pin_obj = {
            "id": sess["id"],
            "session_key": sess.get("session_key") or "",
            "title": sess.get("title") or "对话记录",
            "start_time": sess.get("start_time") or s_dt.astimezone(tz).strftime("%H:%M"),
            "end_time": sess.get("end_time") or (e_dt.astimezone(tz).strftime("%H:%M") if e_dt else ""),
            "duration_minutes": sess.get("duration_minutes") or 1,
            "lat": la,
            "lon": lo,
            "stop_index": stop_idx,
            "place": stop_nm or sess.get("place") or "",
        }
        session_pins.append(pin_obj)
        if stop_idx is not None and 1 <= stop_idx <= len(stops_out):
            stops_out[stop_idx - 1]["sessions"].append({
                "id": sess["id"],
                "title": pin_obj["title"],
                "start_time": pin_obj["start_time"],
                "duration_minutes": pin_obj["duration_minutes"],
            })

    # 切分运动方式分段（walking / cycling / transit / gap）并统计里程
    def _motion_at(t_mid: datetime, spd_mps: float | None) -> str:
        for mo in motions:
            if mo["start_dt"] <= t_mid <= mo["end_dt"]:
                return mo["mode"]
        return _normalize_motion_mode("", spd_mps)

    segments: list[dict[str, Any]] = []
    calc_distance_m = 0.0
    calc_moving_s = 0.0
    walking_m = 0.0
    transit_m = 0.0
    max_speed_kmh = 0.0

    for i in range(len(route_pts) - 1):
        p0 = route_pts[i]
        p1 = route_pts[i + 1]
        dt_s = max(0.0, (p1["dt"] - p0["dt"]).total_seconds())
        step_m = _haversine_m(p0["lat"], p0["lon"], p1["lat"], p1["lon"])
        spd_mps = p1["speed"] if p1.get("speed") is not None else (step_m / dt_s if dt_s > 0 else 0.0)
        t_mid = p0["dt"] + (p1["dt"] - p0["dt"]) / 2

        involves_tap = bool(p0.get("transit_tap") or p1.get("transit_tap"))
        if (dt_s > 300.0 and step_m > 450.0) or (involves_tap and step_m > 450.0):
            rail = tokyo_rail.find_rail_path(p0["lat"], p0["lon"], p1["lat"], p1["lon"])
            if rail and len(rail["points"]) >= 2:
                # 地下断档命中东京地铁/铁道站序：插值为沿途经过车站的乘车折线
                chain = [(p0["lat"], p0["lon"])] + [(st["lat"], st["lon"]) for st in rail["points"]] + [(p1["lat"], p1["lon"])]
                rail_dist_m = sum(_haversine_m(chain[k][0], chain[k][1], chain[k + 1][0], chain[k + 1][1]) for k in range(len(chain) - 1))
                avg_kmh = round(min(120.0, (rail_dist_m / max(1.0, dt_s)) * 3.6), 1)
                t0_ts = p0["dt"].timestamp()
                rail_pts = [
                    [
                        round(la, 6),
                        round(lo, 6),
                        int(round(t0_ts + dt_s * (idx / max(1, len(chain) - 1)))),
                        avg_kmh,
                    ]
                    for idx, (la, lo) in enumerate(chain)
                ]
                calc_distance_m += rail_dist_m
                calc_moving_s += dt_s
                transit_m += rail_dist_m
                segments.append({
                    "mode": "transit",
                    "mode_label": f"乘车 · {rail['from_station']}→{rail['to_station']}",
                    "rail_label": f"{rail['from_station']}→{rail['to_station']}",
                    "is_gap": False,
                    "start_time": p0["dt"].strftime("%H:%M"),
                    "end_time": p1["dt"].strftime("%H:%M"),
                    "distance_m": round(rail_dist_m, 1),
                    "duration_s": int(round(dt_s)),
                    "points": rail_pts,
                })
                continue
            step_mode = "gap"
            is_gap = True
        elif involves_tap:
            # 刷卡进出站锚点与地面 GPS 轨迹隔离，不拼进步行/骑行段避免拉扯畸变
            step_mode = "gap"
            is_gap = True
        else:
            step_mode = _motion_at(t_mid, spd_mps)
            is_gap = False
            if step_m >= 3.0:
                calc_distance_m += step_m
                if dt_s <= 300.0 and step_m / max(1.0, dt_s) >= 0.35:
                    calc_moving_s += dt_s
                if step_mode in ("walking", "cycling"):
                    walking_m += step_m
                else:
                    transit_m += step_m
                spd_kmh = min(160.0, (spd_mps or 0.0) * 3.6)
                if spd_kmh > max_speed_kmh:
                    max_speed_kmh = spd_kmh

        pt0_arr = [p0["lat"], p0["lon"], int(p0["dt"].timestamp()), round((p0.get("speed") or 0.0) * 3.6, 1)]
        pt1_arr = [p1["lat"], p1["lon"], int(p1["dt"].timestamp()), round((spd_mps or 0.0) * 3.6, 1)]
        if segments and segments[-1]["mode"] == step_mode:
            seg = segments[-1]
            seg["points"].append(pt1_arr)
            seg["distance_m"] = round(seg["distance_m"] + step_m, 1)
            seg["duration_s"] = int(round(seg["duration_s"] + dt_s))
            seg["end_time"] = p1["dt"].strftime("%H:%M")
        else:
            segments.append({
                "mode": step_mode,
                "mode_label": _mode_zh(step_mode),
                "is_gap": is_gap,
                "start_time": p0["dt"].strftime("%H:%M"),
                "end_time": p1["dt"].strftime("%H:%M"),
                "distance_m": round(step_m, 1),
                "duration_s": int(round(dt_s)),
                "points": [pt0_arr, pt1_arr],
            })

    # 非紧凑模式：仅读数据库缓存做毫秒级路网吸附，缺失段交由后台异步回填，绝不在 GET 同步阻塞等公共 OSRM
    if not compact and segments:
        await map_match.match_segments(conn, segments, sealer=sealer, cache_only=True, bg_pool=bg_pool)

    # 单日紧凑预览或高密轨迹控制单段点数上限，避免超大载荷
    seg_cap = 90 if compact else 280
    total_seg_pts = sum(len(s["points"]) for s in segments)
    if total_seg_pts > seg_cap and segments:
        ratio = seg_cap / float(total_seg_pts)
        for seg in segments:
            if len(seg["points"]) > 4:
                target_n = max(2, int(round(len(seg["points"]) * ratio)))
                stride = (len(seg["points"]) - 1) / float(target_n - 1)
                idxs = sorted({0, len(seg["points"]) - 1, *(int(round(k * stride)) for k in range(1, target_n - 1))})
                seg["points"] = [seg["points"][k] for k in idxs]

    rep_dist = float(raw_day_bundle.get("reported_distance_m") or 0.0)
    rep_mov_s = int(raw_day_bundle.get("reported_moving_s") or 0)
    # 取融合分项累计里程与上报里程的较大值：既不让局部饭耳小里程覆写 Overland + 铁道总里程，也保留纯饭耳稀疏采样时的设备计步里程
    final_dist_m = max(calc_distance_m, rep_dist)
    final_mov_s = max(int(round(calc_moving_s)), rep_mov_s)

    # 坐标边界（合并轨迹点、停留点与照片点）
    all_coords: list[tuple[float, float]] = (
        [(p["lat"], p["lon"]) for p in route_pts]
        + [(s["lat"], s["lon"]) for s in stops_out]
        + ([] if compact else [(c["lat"], c["lon"]) for c in photo_clusters])
    )
    has_gps = len(all_coords) > 0
    bounds: dict[str, float] | None = None
    if has_gps:
        lats = [c[0] for c in all_coords]
        lons = [c[1] for c in all_coords]
        bounds = {
            "min_lat": round(min(lats), 6),
            "max_lat": round(max(lats), 6),
            "min_lon": round(min(lons), 6),
            "max_lon": round(max(lons), 6),
            "center_lat": round((min(lats) + max(lats)) / 2.0, 6),
            "center_lon": round((min(lons) + max(lons)) / 2.0, 6),
        }

    # 构建右侧「停留与移动明细」时间轴（停留点 + 相邻停留间的移动段）
    itinerary: list[dict[str, Any]] = []
    if not compact:
        for idx, st in enumerate(stops_out):
            if idx > 0:
                prev_st = stops_out[idx - 1]
                t0 = prev_st["dep_dt"] or prev_st["arr_dt"]
                t1 = st["arr_dt"]
                leg_pts = [p for p in route_pts if t0 <= p["dt"] <= t1]
                leg_m = 0.0
                for k in range(len(leg_pts) - 1):
                    leg_m += _haversine_m(leg_pts[k]["lat"], leg_pts[k]["lon"], leg_pts[k + 1]["lat"], leg_pts[k + 1]["lon"])
                if leg_m < 10.0:
                    leg_m = _haversine_m(prev_st["lat"], prev_st["lon"], st["lat"], st["lon"])
                leg_min = max(1, int(round((t1 - t0).total_seconds() / 60.0))) if t1 > t0 else 1
                if leg_m >= 80.0 or leg_min >= 3:
                    mid_t = t0 + (t1 - t0) / 2 if t1 > t0 else t0
                    t0_ts, t1_ts = int(t0.timestamp()), int(t1.timestamp())
                    span_segs = [
                        sg for sg in segments
                        if sg["points"] and sg["points"][-1][2] >= t0_ts and sg["points"][0][2] <= t1_ts
                    ]
                    rail_labels = [sg["rail_label"] for sg in span_segs if sg.get("rail_label")]
                    has_transit_or_gap = any(sg["mode"] in ("transit", "gap") for sg in span_segs)
                    has_explicit_cycling = any(
                        mo["mode"] == "cycling" and mo["start_dt"] <= mid_t <= mo["end_dt"]
                        for mo in motions
                    )
                    if rail_labels or has_transit_or_gap or (leg_m >= 1800.0 and not has_explicit_cycling):
                        leg_mode = "transit"
                        # 若区间内有插值出来的铁道折线，同步采用更准确的折线距离
                        seg_dist = sum(sg["distance_m"] for sg in span_segs if sg.get("rail_label"))
                        if seg_dist > leg_m:
                            leg_m = seg_dist
                    else:
                        leg_mode = _motion_at(mid_t, (leg_m / max(60.0, leg_min * 60.0)))
                    mode_lbl = f"乘车 · {rail_labels[0]}" if rail_labels else _mode_zh(leg_mode)
                    itinerary.append({
                        "kind": "move",
                        "mode": leg_mode,
                        "mode_label": mode_lbl,
                        "start_time": t0.strftime("%H:%M"),
                        "end_time": t1.strftime("%H:%M"),
                        "duration_minutes": leg_min,
                        "distance_m": int(round(leg_m)),
                        "distance_display": _fmt_distance(leg_m),
                    })
            itinerary.append({
                "kind": "stop",
                "index": st["index"],
                "name": st["name"],
                "is_unnamed": st["is_unnamed"],
                "area": st["area"],
                "event": st.get("event") or "",
                "start_time": st["start_time"],
                "end_time": st["end_time"],
                "duration_minutes": st["duration_minutes"],
                "duration_display": st["duration_display"],
                "lat": st["lat"],
                "lon": st["lon"],
                "sessions": st["sessions"],
                "photo_count": st["photo_count"],
            })

    # 剥离内部 datetime 字段
    clean_stops = [
        {k: v for k, v in st.items() if k not in ("arr_dt", "dep_dt")}
        for st in stops_out
    ]

    replay_pts: list[dict[str, Any]] = []
    if not compact and len(route_pts) >= 2:
        sampled = _downsample_coords(route_pts, 320)
        for p in sampled:
            spd_kmh = round((p.get("speed") or 0.0) * 3.6, 1)
            replay_pts.append({
                "lat": p["lat"],
                "lon": p["lon"],
                "t": int(p["dt"].timestamp()),
                "time": p["dt"].strftime("%H:%M"),
                "speed_kmh": spd_kmh,
                "mode": _motion_at(p["dt"], p.get("speed")),
            })

    out: dict[str, Any] = {
        "has_gps": has_gps,
        "point_count": len(route_pts),
        "stop_count": len(clean_stops),
        "photo_pin_count": len(photo_clusters),
        "session_pin_count": len(session_pins),
        "distance_m": int(round(final_dist_m)),
        "distance_display": _fmt_distance(final_dist_m) if has_gps else "0 m",
        "moving_minutes": int((final_mov_s + 30.0) // 60.0) if final_mov_s > 0 else 0,
        "walking_m": int(round(walking_m)),
        "walking_display": _fmt_distance(walking_m),
        "transit_m": int(round(transit_m)),
        "transit_display": _fmt_distance(transit_m),
        "max_speed_kmh": round(max_speed_kmh, 1),
        "start_time": route_pts[0]["dt"].strftime("%H:%M") if route_pts else (clean_stops[0]["start_time"] if clean_stops else ""),
        "end_time": route_pts[-1]["dt"].strftime("%H:%M") if route_pts else (clean_stops[-1]["end_time"] or clean_stops[-1]["start_time"] if clean_stops else ""),
        "bounds": bounds,
        "segments": segments,
        "stops": clean_stops,
        "session_pins": session_pins,
        "unlocated_places": unlocated_places,
    }
    if not compact:
        out["photo_pins"] = [
            {k: v for k, v in pc.items() if k not in ("dt", "last_dt")}
            for pc in photo_clusters
        ]
        out["itinerary"] = itinerary
        out["replay_points"] = replay_pts
    return out


async def build_footprints_review(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    *,
    on_d: date,
    today_d: date,
    days: int = 1,
    bg_pool: Any = None,
) -> dict[str, Any]:
    """构建「复盘 · 足迹轨迹」全画幅交互地图视图载荷（支持单日精析与近 7/14 日多日轨迹叠印）。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    span = 14 if days >= 14 else (7 if days >= 7 else 1)
    win_start, win_end = _resolve_window_bounds(on_d, today_d, max(span, 14))
    overlay_start, overlay_end = _resolve_window_bounds(on_d, today_d, span)

    query_days: list[date] = []
    cur = win_start
    while cur <= win_end:
        query_days.append(cur)
        cur += timedelta(days=1)

    bundles = await _load_gps_days_bundle(conn, sealer, days=query_days, tz=tz)
    ribbon_14d = await _build_signal_ribbon(conn, sealer, on_d=on_d, today_d=today_d, tz=tz, days=14)

    selected_day = await _build_day_footprint_summary(
        conn,
        sealer,
        on_d=on_d,
        tz=tz,
        raw_day_bundle=bundles.get(on_d),
        compact=False,
        bg_pool=bg_pool,
    )

    overlay_trails: list[dict[str, Any]] = []
    all_overlay_coords: list[tuple[float, float]] = []
    if selected_day.get("bounds"):
        b = selected_day["bounds"]
        all_overlay_coords.extend([(b["min_lat"], b["min_lon"]), (b["max_lat"], b["max_lon"])])

    if span > 1:
        d_iter = overlay_start
        while d_iter <= overlay_end:
            if d_iter != on_d:
                b_day = bundles.get(d_iter)
                pts_clean = _clean_gps_route_points((b_day or {}).get("route") or [])
                if len(pts_clean) >= 2:
                    sampled = _downsample_coords(pts_clean, 110)
                    coords = [[p["lat"], p["lon"]] for p in sampled]
                    all_overlay_coords.extend((p["lat"], p["lon"]) for p in sampled)
                    dist_m = float((b_day or {}).get("reported_distance_m") or 0.0)
                    if dist_m <= 0:
                        dist_m = sum(
                            _haversine_m(pts_clean[k]["lat"], pts_clean[k]["lon"], pts_clean[k + 1]["lat"], pts_clean[k + 1]["lon"])
                            for k in range(len(pts_clean) - 1)
                        )
                    overlay_trails.append({
                        "date": d_iter.isoformat(),
                        "label": f"{d_iter.month}/{d_iter.day}",
                        "weekday": _WEEKDAY_ZH[d_iter.weekday()],
                        "distance_m": int(round(dist_m)),
                        "distance_display": _fmt_distance(dist_m),
                        "stop_count": len((b_day or {}).get("stops") or []),
                        "points": coords,
                    })
            d_iter += timedelta(days=1)

    overlay_bounds = selected_day.get("bounds")
    if all_overlay_coords:
        lats = [c[0] for c in all_overlay_coords]
        lons = [c[1] for c in all_overlay_coords]
        overlay_bounds = {
            "min_lat": round(min(lats), 6),
            "max_lat": round(max(lats), 6),
            "min_lon": round(min(lons), 6),
            "max_lon": round(max(lons), 6),
            "center_lat": round((min(lats) + max(lats)) / 2.0, 6),
            "center_lon": round((min(lons) + max(lons)) / 2.0, 6),
        }

    # 统计近 14 日总里程与有轨迹天数
    days_with_gps_14d = 0
    total_dist_14d = 0.0
    for d_k, b_v in bundles.items():
        if win_start <= d_k <= win_end and (b_v["route"] or b_v["stops"]):
            days_with_gps_14d += 1
            rep = float(b_v.get("reported_distance_m") or 0.0)
            if rep <= 0 and len(b_v["route"]) >= 2:
                pts_c = _clean_gps_route_points(b_v["route"])
                rep = sum(
                    _haversine_m(pts_c[k]["lat"], pts_c[k]["lon"], pts_c[k + 1]["lat"], pts_c[k + 1]["lon"])
                    for k in range(len(pts_c) - 1)
                )
            total_dist_14d += rep

    return {
        "ok": True,
        "date": on_d.isoformat(),
        "weekday": _WEEKDAY_ZH[on_d.weekday()],
        "today": today_d.isoformat(),
        "is_today": on_d == today_d,
        "days": span,
        "ribbon_14d": ribbon_14d,
        "selected_day": selected_day,
        "overlay": {
            "days": span,
            "window_start": overlay_start.isoformat(),
            "window_end": overlay_end.isoformat(),
            "bounds": overlay_bounds,
            "trails": overlay_trails,
            "days_with_gps_14d": days_with_gps_14d,
            "total_distance_14d_m": int(round(total_dist_14d)),
            "total_distance_14d_display": _fmt_distance(total_dist_14d),
        },
    }


