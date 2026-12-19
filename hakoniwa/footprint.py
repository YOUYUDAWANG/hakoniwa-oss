"""足迹文件的唯一解析器（后端规范 4「数据口径」，2026-11-15）。

饭耳通过 WebDAV 传来的足迹文件存在 fanear_files。原来有两套解析：
- 复盘（review_hub）认饭耳的 {route, stops, motions}，按 coordinateSystem 把 GCJ-02 纠回 WGS-84，文件上限 4MB；
- 虹夏的上下文（life_sense）通用取点，命中第一个键就返回（饭耳的文件只取 route，带地名的 stops 丢了），不纠偏，上限 1.5MB。
同一天的足迹，复盘页有停留点和纠偏后的路线，虹夏拿到的是没地名、没纠偏的稀疏点；1.5–4MB 的文件她那边直接没有。

现在都从这里读：load 按日期挑文件、parse 解一个文件。这里只解析，不切日：
复盘按凌晨 4 点归到哪一天、虹夏按 0 点归，由调用方拿 at 自己分。

parse 的结果：
  {path, rich（是不是饭耳的 route/stops 格式）, file_date, coord_sys, distance_m, moving_s,
   route  [{lat, lon, at, speed, acc, name, departed_at}]   有坐标的点，已纠成 WGS-84；name 只有通用格式（GPX、GeoJSON、点列表）才可能有
   stops  [{lat, lon, arrived_at, departed_at, name}]       饭耳的停留点（可以没有坐标），和通用格式里有地名没坐标的点
   motions [{start, end, mode}]}                            walking / cycling / transit
时间都是带时区的 datetime，认不出是 None（调用方用 file_date 补）。
"""

from __future__ import annotations

import base64
import json
import math
import re
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from html import unescape
from typing import Any

import asyncpg

from .seal import Sealer

MAX_FILE_BYTES = 4_000_000      # 一个足迹文件最多读多大（原来复盘 4MB、虹夏 1.5MB）
MAX_FILES = 120
PATH_HINT = r"足迹|路線|路线|track|footprint|gps|geojson|\.gpx$|location|places"
PATH_HINT_RE = re.compile(PATH_HINT, re.I)
SKIP_EXT = (".m4a", ".aac", ".mp3", ".wav", ".caf", ".mp4", ".mov", ".bin")

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PATH_DATE = re.compile(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})")
_MD_STOP = re.compile(r"^(?:[-*]\s*)?(?:(\d{4}-\d{2}-\d{2})[ T])?(\d{1,2}:\d{2})(?::\d{2})?\s+(\S.*?)\s*$")
_TRKPT = re.compile(r"<(?:\w+:)?(?:trkpt|wpt)\b([^>]*)>(.*?)</(?:\w+:)?(?:trkpt|wpt)>", re.I | re.S)
_ATTR = re.compile(r"""\b(lat|lon)\s*=\s*["']([^"']+)["']""", re.I)
_TAG = re.compile(r"<(?:\w+:)?(time|name)\b[^>]*>(.*?)</(?:\w+:)?(?:time|name)>", re.I | re.S)


# ---------- 小工具 ----------

def open_bytes(sealer: Sealer, stored: str) -> bytes:
    """fanear_files.content 解密：WebDAV 存的是 base64，早期有直接存文字的。"""
    raw = sealer.open(stored) if stored else ""
    if not raw:
        return b""
    try:
        return base64.b64decode(raw, validate=True)
    except (ValueError, TypeError):
        return raw.encode()


def path_date(path: str) -> date | None:
    m = _PATH_DATE.search(path or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def parse_at(raw: Any, tz: tzinfo) -> datetime | None:
    """认时间：秒或毫秒的时间戳、ISO 写法；不带时区的按 tz。"""
    if raw in (None, ""):
        return None
    s = str(raw).strip()
    if re.fullmatch(r"\d{10,13}", s):
        n = int(s)
        if n > 10_000_000_000:
            n //= 1000
        return datetime.fromtimestamp(n, timezone.utc)
    s = s.replace("Z", "+00:00")
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=tz)
    return t


def _num(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) < 1e7 else None  # 丢掉 NaN


def valid_coord(lat: Any, lon: Any) -> tuple[float, float] | None:
    try:
        la = float(lat)
        lo = float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(la) and math.isfinite(lo)):
        return None
    if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
        return None
    if abs(la) < 1e-4 and abs(lo) < 1e-4:
        return None
    return la, lo


def gcj_delta(lat: float, lon: float) -> tuple[float, float]:
    a = 6378245.0
    ee = 0.00669342162296594323
    x = lon - 105.0
    y = lat - 35.0
    dlat = (
        -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
        + (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        + (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
        + (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    )
    dlon = (
        300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
        + (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        + (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
        + (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    )
    radlat = math.radians(lat)
    magic = 1.0 - ee * (math.sin(radlat) ** 2)
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrtmagic) * math.pi)
    dlon = (dlon * 180.0) / (a / sqrtmagic * math.cos(radlat) * math.pi)
    return dlat, dlon


def _in_china_mainland(lat: float, lon: float) -> bool:
    """粗筛中国大陆 GCJ-02 生效区域，明确排除日本全境（含关西/中部/九州/冲绳）、韩国、台湾及港澳。"""
    if not (73.5 <= lon <= 135.1 and 18.0 <= lat <= 53.6):
        return False
    # 排除韩国与日本西南部（东经 124.2° 以东且北纬 38.5° 以下的非东北区域）
    if lon > 124.2 and lat < 38.5:
        return False
    # 排除台湾与琉球/冲绳（东经 119.5° 以东且北纬 26.2° 以下）
    if lon > 119.5 and lat < 26.2:
        return False
    # 排除香港与澳门（按真实边界分块，避免把深圳福田/南山/罗湖与珠海误排除出大陆）
    if 113.83 <= lon <= 114.44 and 22.14 <= lat <= 22.505:
        return False
    if 113.52 <= lon <= 113.60 and 22.10 <= lat <= 22.22:
        return False
    return True


def to_wgs84(lat: float, lon: float, coord_sys: str) -> tuple[float, float]:
    """文件声明 GCJ-02 且坐标落在中国大陆区域内时反算回 WGS-84；日本及境外 WGS-84 原样保留。"""
    if str(coord_sys or "").upper().startswith("GCJ") and _in_china_mainland(lat, lon):
        dlat, dlon = gcj_delta(lat, lon)
        return round(lat - dlat, 6), round(lon - dlon, 6)
    return round(lat, 6), round(lon, 6)


def motion_mode(raw_kind: str, speed_mps: float | None = None) -> str:
    k = (raw_kind or "").strip().lower()
    if k in ("stationary", "still", "idle", "rest"):
        return "stationary"
    if k in ("walking", "walk", "on_foot", "running", "run", "hiking"):
        return "walking"
    if k in ("cycling", "bicycle", "bike"):
        return "cycling"
    if k in ("automotive", "driving", "car", "transit", "train", "subway", "bus", "vehicle"):
        return "transit"
    if speed_mps is not None and speed_mps >= 0:
        if speed_mps < 0.25:
            return "stationary"
        if speed_mps < 2.4:
            return "walking"
        if speed_mps < 5.8:
            return "cycling"
        return "transit"
    return "walking"


def _nonneg(v: Any, nd: int) -> float | None:
    try:
        n = float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
    return round(n, nd) if n is not None and n >= 0 else None


# ---------- 通用格式：点列表、GeoJSON、GPX、按行写的停留 ----------

def _point(obj: dict[str, Any]) -> dict[str, Any] | None:
    lat = _num(obj.get("lat", obj.get("latitude", obj.get("y"))))
    lon = _num(obj.get("lon", obj.get("lng", obj.get("longitude", obj.get("x")))))
    coords = obj.get("coordinates")
    if lat is None and isinstance(coords, (list, tuple)) and len(coords) >= 2 and not isinstance(coords[0], (list, tuple, dict)):
        lon, lat = _num(coords[0]), _num(coords[1])
    name = ""
    for key in ("place_name", "placeName", "place", "name", "title", "label", "address", "poi"):
        if obj.get(key):
            name = str(obj[key]).strip()
            break
    props = obj.get("properties")
    if isinstance(props, dict):
        if not name:
            for key in ("place_name", "placeName", "place", "name", "title", "label", "address"):
                if props.get(key):
                    name = str(props[key]).strip()
                    break
        for key in ("at", "time", "timestamp", "ts", "datetime", "t", "start", "arrived_at", "arrived"):
            if obj.get(key) in (None, "") and props.get(key) not in (None, ""):
                obj = {**obj, key: props.get(key)}
                break
    at = None
    for key in ("at", "time", "timestamp", "ts", "datetime", "t", "start", "arrived_at", "arrived"):
        if obj.get(key) not in (None, ""):
            at = str(obj[key])
            break
    departed = obj.get("departed_at") or obj.get("departed") or obj.get("end") or obj.get("leave")
    if lat is not None and not -90 <= lat <= 90:
        lat = None
    if lon is not None and not -180 <= lon <= 180:
        lon = None
    if (lat is None or lon is None) and not name:
        return None
    out: dict[str, Any] = {"place_name": name[:80], "at": at, "departed_at": str(departed) if departed else None}
    if lat is not None and lon is not None:
        out["lat"] = round(lat, 5)
        out["lon"] = round(lon, 5)
    return out


def _points_from_json(data: Any, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 5:
        return []
    if isinstance(data, list):
        out: list[dict[str, Any]] = []
        for item in data:
            if isinstance(item, dict):
                if item.get("type") == "Feature" or "geometry" in item:
                    out.extend(_points_from_json(item, depth + 1))
                else:
                    p = _point(item)
                    if p:
                        out.append(p)
            elif isinstance(item, (list, tuple)) and len(item) >= 2 and not isinstance(item[0], (list, tuple, dict)):
                p = _point({"coordinates": item})
                if p:
                    out.append(p)
        return out
    if not isinstance(data, dict):
        return []
    if data.get("type") == "FeatureCollection":
        return _points_from_json(data.get("features") or [], depth + 1)
    if data.get("type") == "Feature":
        geom = data.get("geometry") if isinstance(data.get("geometry"), dict) else {}
        props = data.get("properties") if isinstance(data.get("properties"), dict) else {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if gtype == "Point" and isinstance(coords, (list, tuple)):
            p = _point({"coordinates": coords, **props})
            return [p] if p else []
        if gtype == "LineString" and isinstance(coords, list):
            pts = []
            for i, pair in enumerate(coords):
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    extra = props if i == 0 else {}
                    p = _point({"coordinates": pair, **extra})
                    if p:
                        pts.append(p)
            return pts
        return _points_from_json(props, depth + 1)
    for key in ("points", "track", "tracks", "locations", "path", "coordinates", "visits", "footprints", "places"):
        if key in data and isinstance(data[key], list):
            got = _points_from_json(data[key], depth + 1)
            if got:
                return got
    one = _point(data)
    return [one] if one and (one.get("lat") is not None or one.get("place_name")) else []


def _points_from_gpx(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for attrs, inner in _TRKPT.findall(text):
        lat = lon = None
        for key, val in _ATTR.findall(attrs):
            if key.lower() == "lat":
                lat = _num(val)
            else:
                lon = _num(val)
        named: dict[str, str] = {}
        for tag, val in _TAG.findall(inner):
            named[tag.lower()] = unescape(re.sub(r"<[^>]+>", "", val)).strip()
        p = _point({"lat": lat, "lon": lon, "name": named.get("name") or "", "time": named.get("time") or None})
        if p:
            out.append(p)
    return out


def _points_from_markdown(text: str, path: str) -> list[dict[str, Any]]:
    day = path_date(path)
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        m = _MD_STOP.match(line.strip())
        if not m:
            continue
        day_s, hm, place = m.group(1), m.group(2), m.group(3).strip()
        place = re.split(r"\s*(?:→|->|—|–|至)\s*", place)[0].strip(" 。，,.")
        if not place:
            continue
        hh, mm = (int(x) for x in hm.split(":", 1))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            continue
        on = day_s or (day.isoformat() if day else "")
        at = f"{on}T{hh:02d}:{mm:02d}:00" if on else None
        out.append({"place_name": place[:80], "at": at, "departed_at": None})
    return out


def _generic_points(path: str, text: str, data: Any) -> list[dict[str, Any]] | None:
    """通用格式认出来就返回点，认不出回 None。纯文字的总结不要被当成路线。"""
    hinted = bool(PATH_HINT_RE.search(path))
    if data is not None:
        pts = _points_from_json(data)
        return pts if pts and (hinted or any(p.get("lat") is not None for p in pts)) else None
    if text.lstrip().startswith("<") and ("trkpt" in text.lower() or "<gpx" in text[:300].lower()):
        return _points_from_gpx(text) or None
    if hinted:
        return _points_from_markdown(text, path) or None
    return None


# ---------- 解一个文件 ----------

def _rich(path: str, obj: dict[str, Any], tz: tzinfo) -> dict[str, Any]:
    """饭耳的足迹格式：{coordinateSystem, date, distanceMeters, movingSeconds, route, stops, motions}。"""
    csys = str(obj.get("coordinateSystem") or "WGS-84").strip()
    file_d = path_date(path)
    raw_date = str(obj.get("date") or "").strip()
    if _DAY.match(raw_date):
        try:
            file_d = date.fromisoformat(raw_date)
        except ValueError:
            pass
    route: list[dict[str, Any]] = []
    for rp in obj.get("route") or []:
        if not isinstance(rp, dict):
            continue
        pair = valid_coord(rp.get("latitude", rp.get("lat")), rp.get("longitude", rp.get("lon")))
        if not pair:
            continue
        lat, lon = to_wgs84(pair[0], pair[1], csys)
        route.append({"lat": lat, "lon": lon, "at": parse_at(rp.get("time") or rp.get("at"), tz),
                      "speed": _nonneg(rp.get("speed"), 2), "acc": _nonneg(rp.get("accuracyMeters"), 1),
                      "name": "", "departed_at": None})
    stops: list[dict[str, Any]] = []
    for st in obj.get("stops") or []:
        if not isinstance(st, dict):
            continue
        name = str(st.get("name") or "").strip()
        if not name and isinstance(st.get("place"), str):
            name = st["place"].strip()
        pair = valid_coord(st.get("latitude", st.get("lat")), st.get("longitude", st.get("lon")))
        if not pair and not name:
            continue
        lat, lon = to_wgs84(pair[0], pair[1], csys) if pair else (None, None)
        stops.append({"lat": lat, "lon": lon, "name": name[:80],
                      "arrived_at": parse_at(st.get("arrival") or st.get("arrived_at") or st.get("start"), tz),
                      "departed_at": parse_at(st.get("departure") or st.get("departed_at") or st.get("end"), tz)})
    motions: list[dict[str, Any]] = []
    for mo in obj.get("motions") or []:
        if not isinstance(mo, dict):
            continue
        start, end = parse_at(mo.get("start"), tz), parse_at(mo.get("end"), tz)
        if start and end and end >= start:
            motions.append({"start": start, "end": end, "mode": motion_mode(str(mo.get("kind") or ""))})
    out = {"path": path, "rich": True, "file_date": file_d, "coord_sys": csys, "distance_m": 0.0, "moving_s": 0,
           "route": route, "stops": stops, "motions": motions}
    try:
        dm = float(obj.get("distanceMeters") or 0.0)
        if math.isfinite(dm) and dm >= 0:
            out["distance_m"] = dm
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        ms = float(obj.get("movingSeconds") or 0)
        if math.isfinite(ms) and ms >= 0:
            out["moving_s"] = int(round(ms))
    except (TypeError, ValueError, OverflowError):
        pass
    return out


def parse(path: str, body: bytes, tz: tzinfo) -> dict[str, Any] | None:
    """解一个足迹文件；不是足迹（录音、总结之类）回 None。"""
    if path.lower().endswith(SKIP_EXT):
        return None
    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    data = None
    if text[0] in "{[":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
    if isinstance(data, dict) and ("route" in data or "stops" in data):
        return _rich(path, data, tz)
    pts = _generic_points(path, text, data)
    if not pts:
        return None
    route: list[dict[str, Any]] = []
    stops: list[dict[str, Any]] = []
    for p in pts:
        at, dep = parse_at(p.get("at"), tz), parse_at(p.get("departed_at"), tz)
        pair = valid_coord(p.get("lat"), p.get("lon")) if p.get("lat") is not None else None
        if pair:
            route.append({"lat": p["lat"], "lon": p["lon"], "at": at, "speed": None, "acc": None,
                          "name": p.get("place_name") or "", "departed_at": dep})
        elif p.get("place_name"):
            stops.append({"lat": None, "lon": None, "name": p["place_name"], "arrived_at": at, "departed_at": dep})
    if not route and not stops:
        return None
    return {"path": path, "rich": False, "file_date": path_date(path), "coord_sys": "WGS-84", "distance_m": 0.0, "moving_s": 0,
            "route": route, "stops": stops, "motions": []}


def is_footprint(path: str, body: bytes) -> bool:
    return parse(path, body, UTC) is not None


def points(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """一个文件里的点压成一列（给虹夏的足迹时间线）：路线点和停留点，{at, place_name, lat, lon, departed_at}，按文件里的顺序。"""
    out: list[dict[str, Any]] = []
    for p in parsed["route"]:
        out.append({"at": p["at"], "place_name": p.get("name") or "", "lat": p["lat"], "lon": p["lon"], "departed_at": p.get("departed_at")})
    for s in parsed["stops"]:
        out.append({"at": s["arrived_at"], "place_name": s["name"], "lat": s["lat"], "lon": s["lon"], "departed_at": s["departed_at"]})
    return out


# ---------- 按日期挑文件 ----------

def _path_pats(days: list[date]) -> list[str]:
    pats: list[str] = []
    for d in days:
        pats += [f"%{d.isoformat()}%", f"%{d.year}/{d.month:02d}/{d.day:02d}%", f"%{d.year}/{d.month}/{d.day}%"]
    return pats


async def load(conn: asyncpg.Connection, sealer: Sealer, days: list[date], tz: tzinfo) -> list[dict[str, Any]]:
    """这几天（前后各多看一天，跨时区、跨凌晨的点不漏）可能有的足迹文件，解好按更新时间从旧到新排。

    路径里有这几天日期的先挑，再挑路径像足迹、没写日期的新文件，一共最多 MAX_FILES 个。
    原来复盘按更新时间从旧到新取前 120 个：足迹文件攒过 120 个以后，新的那天会被老文件挤掉。
    """
    if not days:
        return []
    lo, hi = min(days) - timedelta(days=1), max(days) + timedelta(days=1)
    scan = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    rows = await conn.fetch(
        """SELECT path, content, updated_at FROM fanear_files
           WHERE NOT is_dir AND content <> '' AND bytes > 0 AND bytes <= $1
             AND (path LIKE ANY($2::text[]) OR path ~* $3)
           ORDER BY (path LIKE ANY($2::text[])) DESC, updated_at DESC
           LIMIT $4""",
        MAX_FILE_BYTES, _path_pats(scan), PATH_HINT, MAX_FILES)
    out: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: r["updated_at"]):
        try:
            body = open_bytes(sealer, row["content"])
        except Exception:  # noqa: BLE001
            continue
        parsed = parse(str(row["path"] or ""), body, tz) if body else None
        if parsed:
            out.append(parsed)

    # Overland 与刷卡锚点按精确查询窗前后各留 2 小时缓冲，避免单日查 72h / 14 天无上限全量解密
    win_lo = datetime.combine(min(days), datetime.min.time(), tzinfo=tz) - timedelta(hours=2)
    win_hi = datetime.combine(max(days) + timedelta(days=1), datetime.min.time(), tzinfo=tz) + timedelta(hours=2)
    ov_route, ov_motions = await load_overland_points(conn, sealer, win_lo, win_hi, tz)
    tap_route = await _load_transit_tap_points(conn, sealer, win_lo, win_hi, tz)
    if ov_route or tap_route:
        out.append({
            "path": "overland/gps_points",
            "rich": False,
            "source_kind": "overland",
            "file_date": None,
            "coord_sys": "WGS-84",
            "distance_m": 0.0,
            "moving_s": 0,
            "route": sorted([*ov_route, *tap_route], key=lambda p: p["at"]),
            "stops": [],
            "motions": ov_motions,
        })
    return out


_MAX_OVERLAND_READ = 12000


async def load_overland_points(
    conn: asyncpg.Connection,
    sealer: Sealer,
    win_lo: datetime,
    win_hi: datetime,
    tz: tzinfo,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """读取指定窗口内的 Overland 连续定位点与 CoreMotion 运动区间（读全窗后再均匀抽稀，避免 SQL LIMIT 截丢傍晚轨迹）。"""
    try:
        rows = await conn.fetch(
            "SELECT recorded_at, payload_sealed FROM gps_points WHERE recorded_at >= $1 AND recorded_at < $2 ORDER BY recorded_at ASC",
            win_lo,
            win_hi,
        )
    except asyncpg.UndefinedTableError:
        return [], []
    if len(rows) > _MAX_OVERLAND_READ:
        stride = (len(rows) - 1) / float(_MAX_OVERLAND_READ - 1)
        idxs = sorted({0, len(rows) - 1, *(int(round(k * stride)) for k in range(1, _MAX_OVERLAND_READ - 1))})
        rows = [rows[i] for i in idxs]
    pts: list[dict[str, Any]] = []
    motions: list[dict[str, Any]] = []
    cur_mode: str | None = None
    cur_start: datetime | None = None
    cur_end: datetime | None = None
    for row in rows:
        try:
            obj = json.loads(sealer.open(row["payload_sealed"]) or "{}")
        except Exception:  # noqa: BLE001
            continue
        c = valid_coord(obj.get("lat"), obj.get("lon"))
        if c is None:
            continue
        at_dt = row["recorded_at"].astimezone(tz)
        pts.append({
            "lat": c[0],
            "lon": c[1],
            "at": at_dt,
            "departed_at": None,
            "speed": _nonneg(obj.get("speed"), 2),
            "acc": _nonneg(obj.get("acc"), 1),
            "name": "",
        })
        raw_m = obj.get("motion")
        mode_raw = str(raw_m[0]) if isinstance(raw_m, list) and raw_m else (str(raw_m) if isinstance(raw_m, str) else "")
        mode = motion_mode(mode_raw, _nonneg(obj.get("speed"), 2)) if mode_raw else ""
        if mode:
            if cur_mode == mode and cur_end is not None and (at_dt - cur_end).total_seconds() <= 180:
                cur_end = at_dt
            else:
                if cur_mode and cur_start is not None and cur_end is not None:
                    motions.append({"start": cur_start, "end": cur_end, "mode": cur_mode})
                cur_mode, cur_start, cur_end = mode, at_dt, at_dt
    if cur_mode and cur_start is not None and cur_end is not None:
        motions.append({"start": cur_start, "end": cur_end, "mode": cur_mode})
    return pts, motions


async def _load_transit_tap_points(
    conn: asyncpg.Connection,
    sealer: Sealer,
    win_lo: datetime,
    win_hi: datetime,
    tz: tzinfo,
) -> list[dict[str, Any]]:
    """读取 Apple Pay 交通卡刷卡锚点，补充到当日轨迹点序列中。"""
    try:
        rows = await conn.fetch(
            "SELECT tapped_at, payload_sealed FROM transit_taps WHERE tapped_at >= $1 AND tapped_at < $2 ORDER BY tapped_at ASC",
            win_lo,
            win_hi,
        )
    except asyncpg.UndefinedTableError:
        return []
    pts: list[dict[str, Any]] = []
    for row in rows:
        try:
            obj = json.loads(sealer.open(row["payload_sealed"]) or "{}")
        except Exception:  # noqa: BLE001
            continue
        c = valid_coord(obj.get("lat"), obj.get("lon"))
        if c is None:
            continue
        pts.append({
            "lat": c[0],
            "lon": c[1],
            "at": row["tapped_at"].astimezone(tz),
            "departed_at": None,
            "speed": None,
            "acc": 30.0,
            "name": "",
            "transit_tap": True,
        })
    return pts
