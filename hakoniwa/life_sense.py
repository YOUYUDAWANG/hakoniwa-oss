"""把已经采集的全天生活感知读给虹夏（2026-11-13）。

录音转写从 recording_text 读（逐句、说话人按声纹、去掉不是人声的和复盘清洗收起的行；老录音回落到 day_recordings 的整段文字），
饭耳的整理、时段总结和待办在 fanear_notes，
原文文件在 fanear_files。地点停留在 place_visits（迁移 021：只存地名和区域，不存经纬度；
对外叫 place_name）。饭耳传来的足迹在 fanear_files 里，用 footprint 解开（和复盘同一个解析器），按 0 点切日排成时间线。
身体数据是 connectors.APPLE_METRIC_MAP 里的 32 项，最新值在 health_metrics。

这里只解密、摘录、按时间排好，不下结论。默认窗口是最近 48 小时的摘录，加上今天和昨天的地点与足迹。
某一天的完整转写原文和足迹时间线走 day_detail，由 hakoniwa_nijika_context / desk pack 的 day 参数带出来。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import connectors, domains, footprint, recording_text
from .footprint import open_bytes as _open_bytes, parse_at, path_date  # noqa: F401  复盘等处按 life_sense.parse_at / path_date 用
from .seal import Sealer

WINDOW_HOURS = 48
EXCERPT_CHARS = 360
SUMMARY_CHARS = 120
MAX_RECORDINGS = 40
MAX_NOTES = 30
MAX_FILES = 80
MAX_FILE_BYTES = 1_500_000      # 饭耳文字文件（总结、待办）的上限；足迹文件的上限在 footprint.MAX_FILE_BYTES
MAX_TRACK_POINTS = 60
FULL_TEXT_CAP = 20_000
NOTE_KINDS = ("summary", "period_note", "todo")

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SPEAKER = re.compile(r"^([^：\n]{1,20})：")


def _canonical_health() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for kind, unit in connectors.APPLE_METRIC_MAP.values():
        if kind in seen:
            continue
        seen.add(kind)
        out.append((kind, unit))
    return out


# 苹果健康导入能对上的全部项目。顺序跟 APPLE_METRIC_MAP 第一次出现的中文名一致。
HEALTH_KINDS: list[tuple[str, str]] = _canonical_health()


def parse_day(raw: str | None) -> date | None:
    """空字符串表示不按天查。写成别的样子就拒绝，不把「昨天」猜成某一天。"""
    text = (raw or "").strip()
    if not text:
        return None
    if not _DAY.match(text):
        raise ValueError("day 要写成 YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("day 要写成 YYYY-MM-DD") from exc


def _clip(text: str, n: int) -> str:
    s = text.strip()
    if len(s) <= n:
        return s
    cut = s.rfind("\n", 0, n)
    if cut < n // 2:
        cut = s.rfind(" ", 0, n)
    if cut < n // 2:
        cut = n - 1
    return s[:cut].rstrip() + "…"


def one_line(text: str, n: int = SUMMARY_CHARS) -> str:
    s = " ".join(text.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def speakers_of(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        m = _SPEAKER.match(line.strip())
        if m and m.group(1) not in out:
            out.append(m.group(1))
            if len(out) >= 8:
                break
    return out


def text_kind(path: str) -> str | None:
    p = path.lower()
    if p.endswith(footprint.SKIP_EXT) or footprint.PATH_HINT_RE.search(path):
        return None
    if re.search(r"待办|todo", p):
        return "todo"
    if re.search(r"总结|整理|summary|digest", p):
        return "summary"
    if re.search(r"时段|period|笔记|note", p):
        return "period_note"
    if p.endswith(".md") or re.search(r"对话|转写|transcript", p):
        return "summary"
    return None


def anomaly_shift(latest: float, prior: list[float]) -> tuple[bool, str | None]:
    """跟此前几天比。不足 3 天不判；拉开到两倍标准差（或近况完全没波动时相对变化超过 15%）才标异常。"""
    if len(prior) < 3:
        return False, None
    mean = sum(prior) / len(prior)
    var = sum((x - mean) ** 2 for x in prior) / len(prior)
    sd = var ** 0.5
    delta = latest - mean
    if sd < 1e-9:
        if abs(delta) <= max(abs(mean) * 0.15, 1e-6):
            return False, None
    elif abs(delta) / sd < 2:
        return False, None
    return True, "高于近况" if delta > 0 else "低于近况"


def _prior(value: float, on_date: str, pts: list[Any]) -> list[float]:
    vals = [(str(d), float(v)) for d, v in pts]
    if vals and vals[-1][0] == on_date:
        return [v for _, v in vals[:-1]]
    return [v for d, v in vals if d != on_date]


def _recording_item(rec: dict[str, Any], *, full: bool) -> dict[str, Any] | None:
    """recording_text 整理好的一块录音（声纹判的说话人、去掉不是人声的和清洗收起的行）→ 给虹夏的一条。"""
    text = recording_text.as_text(rec["lines"])
    if not text.strip():
        return None
    item = {
        "id": rec["id"],
        "device": rec["device"],
        "started_at": rec["started_at"].isoformat(),
        "ended_at": rec["ended_at"].isoformat(),
        "on_date": rec["on_date"].isoformat(),
        "lang": rec["lang"],
        "flagged": rec["flagged"],
        "speakers": speakers_of(text),
        "speaker_basis": rec["speaker_basis"],     # voice 声纹判的 / fanear 声纹还没处理、按饭耳标的 / transcript 老转写 / mixed
        "dropped": rec["dropped"],                 # 去掉了几行：nonspeech 不是人声、cleaned 复盘清洗收起
        "chars": len(text),
    }
    if full:
        item["transcript"] = text if len(text) <= FULL_TEXT_CAP else text[: FULL_TEXT_CAP - 1] + "…"
        item["truncated"] = len(text) > FULL_TEXT_CAP
    else:
        item["summary"] = one_line(text)
        item["excerpt"] = _clip(text, EXCERPT_CHARS)
    return item


async def recordings_recent(
    conn: asyncpg.Connection,
    sealer: Sealer,
    now_dt: datetime,
    *,
    max_recordings: int = MAX_RECORDINGS,
    max_notes: int = MAX_NOTES,
) -> dict[str, Any]:
    since = now_dt - timedelta(hours=WINDOW_HOURS)
    total = await recording_text.count_between(conn, since=since)
    recs = await recording_text.recordings_between(conn, sealer, since=since, order="newest", limit=max_recordings)
    items = [x for r in reversed(recs) if (x := _recording_item(r, full=False))]
    notes = await _fanear_notes(conn, sealer, since=since, on=None, full=False, limit=max_notes)
    files = await _fanear_file_texts(conn, sealer, since=since, days=_two_days(now_dt), full=False)
    return {
        "window_hours": WINDOW_HOURS,
        "since": since.isoformat(),
        "items": items,
        "omitted": max(0, total - len(recs)),
        "fanear": (notes + files)[:max_notes],
    }


def _two_days(now_dt: datetime, tz_name: str = "Asia/Tokyo") -> list[date]:
    local = now_dt.astimezone(ZoneInfo(tz_name)).date()
    return [local, local - timedelta(days=1)]


async def _fanear_notes(conn: asyncpg.Connection, sealer: Sealer, *, since: datetime | None, on: date | None, full: bool, limit: int = MAX_NOTES) -> list[dict[str, Any]]:
    if on is not None:
        rows = await conn.fetch(
            """SELECT note_key, kind, title, on_date, body, updated_at FROM fanear_notes
               WHERE kind = ANY($1::text[]) AND on_date = $2 ORDER BY updated_at DESC LIMIT $3""",
            list(NOTE_KINDS), on, limit)
    else:
        rows = await conn.fetch(
            """SELECT note_key, kind, title, on_date, body, updated_at FROM fanear_notes
               WHERE kind = ANY($1::text[]) AND updated_at >= $2 ORDER BY updated_at DESC LIMIT $3""",
            list(NOTE_KINDS), since, limit)
    out = []
    for r in rows:
        text = sealer.open(r["body"]) if r["body"] else ""
        if not text.strip():
            continue
        item: dict[str, Any] = {
            "source": "fanear_notes",
            "kind": r["kind"],
            "title": r["title"] or "",
            "on_date": r["on_date"].isoformat() if r["on_date"] else None,
            "at": r["updated_at"].isoformat() if r["updated_at"] else None,
            "chars": len(text),
        }
        if full:
            item["body"] = text if len(text) <= FULL_TEXT_CAP else text[: FULL_TEXT_CAP - 1] + "…"
            item["truncated"] = len(text) > FULL_TEXT_CAP
        else:
            item["excerpt"] = _clip(text, EXCERPT_CHARS)
        out.append(item)
    return out


def _path_pats(days: list[date]) -> list[str]:
    pats: list[str] = []
    for d in days:
        pats.append(f"%{d.isoformat()}%")
        pats.append(f"%{d.year}/{d.month:02d}/{d.day:02d}%")
    return pats


async def _file_rows(conn: asyncpg.Connection, *, since: datetime | None, days: list[date]) -> list[Any]:
    pats = _path_pats(days)
    if since is None:
        return await conn.fetch(
            """SELECT path, content, updated_at FROM fanear_files
               WHERE NOT is_dir AND content <> '' AND bytes > 0 AND bytes <= $1 AND path LIKE ANY($2::text[])
               ORDER BY updated_at DESC LIMIT $3""",
            MAX_FILE_BYTES, pats, MAX_FILES)
    return await conn.fetch(
        """SELECT path, content, updated_at FROM fanear_files
           WHERE NOT is_dir AND content <> '' AND bytes > 0 AND bytes <= $1
             AND (updated_at >= $2 OR path LIKE ANY($3::text[]))
           ORDER BY updated_at DESC LIMIT $4""",
        MAX_FILE_BYTES, since, pats, MAX_FILES)


async def _fanear_file_texts(conn: asyncpg.Connection, sealer: Sealer, *, since: datetime | None, days: list[date], full: bool) -> list[dict[str, Any]]:
    out = []
    for row in await _file_rows(conn, since=since, days=days):
        kind = text_kind(row["path"])
        if not kind:
            continue
        try:
            body = _open_bytes(sealer, row["content"])
        except Exception:
            continue
        if footprint.is_footprint(row["path"], body):
            continue
        text = body.decode("utf-8", errors="replace").strip()
        if text[:1] in "{[":
            try:
                text = json.dumps(json.loads(text), ensure_ascii=False)
            except json.JSONDecodeError:
                pass
        if not text or text.count("\ufffd") > 8:
            continue
        on = path_date(row["path"])
        if full and on not in days:
            continue
        item: dict[str, Any] = {
            "source": "fanear_files",
            "kind": kind,
            "title": row["path"].rsplit("/", 1)[-1],
            "path": row["path"],
            "on_date": on.isoformat() if on else None,
            "at": row["updated_at"].isoformat() if row["updated_at"] else None,
            "chars": len(text),
        }
        if full:
            item["body"] = text if len(text) <= FULL_TEXT_CAP else text[: FULL_TEXT_CAP - 1] + "…"
            item["truncated"] = len(text) > FULL_TEXT_CAP
        else:
            item["excerpt"] = _clip(text, EXCERPT_CHARS)
        out.append(item)
    return out


def _place_item(row: Any, sealer: Sealer, *, name: str | None = None, area: str | None = None) -> dict[str, Any]:
    dec_name = name if name is not None else (sealer.open(row["name"]) if row["name"] else "")
    dec_area = area if area is not None else (sealer.open(row["area"]) if row["area"] else "")
    return {
        "id": row["client_id"],
        "place_name": dec_name or dec_area,
        "area": dec_area,
        "arrived_at": row["arrived_at"].isoformat(),
        "departed_at": row["departed_at"].isoformat() if row["departed_at"] else None,
        "on_date": row["on_date"].isoformat(),
    }


async def places_between(conn: asyncpg.Connection, sealer: Sealer, days: list[date]) -> list[dict[str, Any]]:
    if not days:
        return []
    rows = await conn.fetch(
        """SELECT client_id, arrived_at, departed_at, on_date, name, area FROM place_visits
           WHERE on_date = ANY($1::date[]) ORDER BY arrived_at, id""",
        days)
    out: list[dict[str, Any]] = []
    for r in rows:
        name = sealer.open(r["name"]) if r["name"] else ""
        area = sealer.open(r["area"]) if r["area"] else ""
        if name or area:
            out.append(_place_item(r, sealer, name=name, area=area))
    return out


async def places_recent(conn: asyncpg.Connection, sealer: Sealer, today_d: date) -> dict[str, Any]:
    days = [today_d, today_d - timedelta(days=1)]
    items = await places_between(conn, sealer, days)
    return {
        "today": [p for p in items if p["on_date"] == today_d.isoformat()],
        "yesterday": [p for p in items if p["on_date"] == (today_d - timedelta(days=1)).isoformat()],
    }


def _thin(points: list[dict[str, Any]], cap: int = MAX_TRACK_POINTS) -> tuple[list[dict[str, Any]], int]:
    if len(points) <= cap:
        return points, 0
    keep = {0, len(points) - 1}
    keep.update(i for i, p in enumerate(points) if p.get("place_name"))
    stride = max(1, len(points) // cap)
    i = 0
    while len(keep) < cap and i < len(points):
        keep.add(i)
        i += stride
    chosen = [points[i] for i in sorted(keep)[:cap]]
    return chosen, len(points) - len(chosen)


def _routes(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for p in points:
        groups[(p.get("source") or "", p.get("on_date") or "")].append(p)
    out = []
    for (source, on), pts in groups.items():
        named = [p.get("place_name") or "" for p in pts if p.get("place_name")]
        out.append({
            "source": source,
            "on_date": on,
            "points": len(pts),
            "from_place": named[0] if named else "",
            "to_place": named[-1] if named else "",
            "started_at": pts[0].get("at"),
            "ended_at": pts[-1].get("at"),
        })
    out.sort(key=lambda r: (r["on_date"], r["started_at"] or ""))
    return out


async def footprint_points(conn: asyncpg.Connection, sealer: Sealer, days: list[date], tz: ZoneInfo) -> list[dict[str, Any]]:
    """这几天的足迹点（按 0 点切日）。文件怎么解在 footprint：饭耳的路线和带地名的停留点都在，GCJ-02 已纠成 WGS-84。"""
    wanted = set(days)
    out: list[dict[str, Any]] = []
    for parsed in await footprint.load(conn, sealer, days, tz):
        fallback = parsed["file_date"]
        for p in footprint.points(parsed):
            at = p["at"]
            if at is None and fallback is not None:
                at = datetime.combine(fallback, time.min, tz)
            if at is None:
                continue
            local = at.astimezone(tz).date()
            if local not in wanted:
                continue
            item: dict[str, Any] = {
                "at": at.isoformat(),
                "place_name": p["place_name"] or "",
                "source": parsed["path"],
                "on_date": local.isoformat(),
            }
            if p["lat"] is not None and p["lon"] is not None:
                item["lat"] = p["lat"]
                item["lon"] = p["lon"]
            if p["departed_at"]:
                item["departed_at"] = p["departed_at"].isoformat()
            out.append(item)
    # 偏移不同的时间不能按字符串排：01:00Z 其实晚于 09:30+09:00
    out.sort(key=lambda x: datetime.fromisoformat(x["at"]))
    return out


async def footprints_recent(conn: asyncpg.Connection, sealer: Sealer, today_d: date, now_dt: datetime, tz_name: str = "Asia/Tokyo") -> dict[str, Any]:
    del now_dt   # 原来按更新时间多挑 48 小时内改过的文件；现在按日期挑（footprint.load），留着参数给调用方
    tz = ZoneInfo(tz_name)
    days = [today_d, today_d - timedelta(days=1)]
    points = await footprint_points(conn, sealer, days, tz)
    routes = _routes(points)
    omitted = 0
    buckets: dict[str, list[dict[str, Any]]] = {"today": [], "yesterday": []}
    yday = (today_d - timedelta(days=1)).isoformat()
    for label, day in (("today", today_d.isoformat()), ("yesterday", yday)):
        chunk = [p for p in points if p["on_date"] == day]
        kept, dropped = _thin(chunk)
        buckets[label] = kept
        omitted += dropped
    return {**buckets, "routes": routes, "omitted": omitted}


async def health_block(conn: asyncpg.Connection, today_d: date) -> dict[str, Any]:
    digest = await domains.health_digest(conn, today_d)
    by = {x["kind"]: x for x in digest.get("latest") or []}
    series = digest.get("series") or {}
    states = digest.get("states") or {}
    configured = bool(by) or bool(await conn.fetchval("SELECT EXISTS(SELECT 1 FROM health_samples)"))
    metrics: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    for kind, unit in HEALTH_KINDS:
        row = by.get(kind)
        if row is None:
            metrics.append({
                "kind": kind, "value": None, "unit": unit, "on_date": None,
                "anomaly": False, "shift": None, "partial": False,
                "state": domains.sense_state(None, today_d, domains.SENSE_STALE_DAYS.get(kind, 30), configured=configured),
            })
            continue
        value = float(row["value"])
        partial = kind == "睡眠" and not domains.sleep_complete(value, row["unit"] or unit)
        if partial:
            flagged, shift = False, "残片，不当整晚"
        else:
            flagged, shift = anomaly_shift(value, _prior(value, row["on_date"], series.get(kind) or []))
        item = {
            "kind": kind, "value": value, "unit": row["unit"] or unit, "on_date": row["on_date"],
            "anomaly": flagged, "shift": shift, "partial": partial, "state": states.get(kind),
        }
        metrics.append(item)
        if flagged:
            anomalies.append({"kind": kind, "value": value, "unit": item["unit"], "on_date": row["on_date"], "shift": shift})
    sleep_metric = next(m for m in metrics if m["kind"] == "睡眠")
    sl = digest.get("sleep") or {}
    return {
        "metrics": metrics,
        "count": len(metrics),
        "anomalies": anomalies,
        "sleep": {
            "latest": sleep_metric,
            "avg_7d": sl.get("avg_7d"),
            "valid_nights": sl.get("valid_nights"),
            "partial_nights": sl.get("partial_nights"),
            "state": sl.get("state"),
            "min_hours": sl.get("min_hours"),
        },
    }


def _timeline(places: list[dict[str, Any]], points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for p in places:
        events.append({
            "at": p["arrived_at"], "kind": "place", "place_name": p["place_name"], "area": p["area"],
            "arrived_at": p["arrived_at"], "departed_at": p["departed_at"], "id": p["id"],
        })
    for p in points:
        item = {"at": p["at"], "kind": "footprint", "place_name": p.get("place_name") or "", "source": p.get("source") or ""}
        if p.get("lat") is not None:
            item["lat"] = p["lat"]
            item["lon"] = p["lon"]
        if p.get("departed_at"):
            item["departed_at"] = p["departed_at"]
        events.append(item)
    # 偏移不同的时间不能按字符串排：01:00Z 其实晚于 09:30+09:00
    events.sort(key=lambda e: parse_at(e.get("at"), ZoneInfo("Asia/Tokyo")) or datetime.max.replace(tzinfo=timezone.utc))
    return events


async def day_detail(conn: asyncpg.Connection, sealer: Sealer, on: date, tz: ZoneInfo) -> dict[str, Any]:
    """某一天的录音转写原文（不截成摘录）和地点、足迹合成的时间线。"""
    recordings = [x for r in await recording_text.recordings_between(conn, sealer, on=on) if (x := _recording_item(r, full=True))]
    notes = await _fanear_notes(conn, sealer, since=None, on=on, full=True)
    notes += await _fanear_file_texts(conn, sealer, since=None, days=[on], full=True)
    places = await places_between(conn, sealer, [on])
    points = await footprint_points(conn, sealer, [on], tz)
    kept, omitted = _thin(points, cap=200)
    return {
        "day": on.isoformat(),
        "recordings": recordings,
        "notes": notes,
        "places": places,
        "footprints": kept,
        "footprints_omitted": omitted,
        "timeline": _timeline(places, kept),
    }
