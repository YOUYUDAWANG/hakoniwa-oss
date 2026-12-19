"""复盘视图：14 天信号条、一日时间线编织与身心节律聚合（由 review_hub.py 外拆，Wave C）。"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import calendar_hub, daytalk, domains, footprint, life_sense, life_state_math, living_desk, observatory, place_names, review_day24, screen_time
from .config import Settings
from .seal import Sealer, open_if_sealed as _safe_open

_WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_HEALTH_CATEGORY_ORDER = (
    "睡眠与恢复",
    "日常活动",
    "心血管与呼吸",
    "听觉与环境",
    "身体成分",
    "其他体征",
)
_MEANINGFUL_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]")
_GPS_MAX_FILE_BYTES = footprint.MAX_FILE_BYTES
_DELIV_NOISE_TITLE_RE = review_day24.DELIV_NOISE_RE


def review_window(on_d: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """复盘自然日窗口：[当日 00:00, 次日 00:00)。"""
    lo = datetime(on_d.year, on_d.month, on_d.day, 0, 0, tzinfo=tz)
    return lo, lo + timedelta(days=1)


def logical_review_date(dt: datetime, tz: ZoneInfo) -> date:
    """自然日归属：按所在时区的真实日历日归属。"""
    return dt.astimezone(tz).date()


def _is_real_deliverable(dv: dict[str, Any]) -> bool:
    if dv.get("state") not in ("deployed", "verified"):
        return False
    title = str(dv.get("title") or "").strip()
    return bool(title) and not _DELIV_NOISE_TITLE_RE.search(title)


def _format_duration_zh(minutes: int) -> str:
    m = max(0, int(minutes))
    if m < 60:
        return f"{m}m"
    h, r = divmod(m, 60)
    return f"{h}h{r:02d}m" if r else f"{h}h"


async def _load_sleep_evidence_bundle(
    conn: asyncpg.Connection,
    scan_lo: datetime,
    scan_hi: datetime,
    tz: ZoneInfo,
) -> list[tuple[datetime, datetime, str]]:
    """一次查询拉取 [scan_lo, scan_hi) 及其跨午夜邻域内的真实睡眠与卧床分段样本。"""
    return await domains.load_sleep_sample_segments(conn, scan_lo, scan_hi, tz, kinds=("睡眠", "卧床时间"))




# ============================================================================
# 14 天信号速览条 + 全天实况时间线 + 身心节律（单日明细 + 7d/14d/30d 历史趋势）
# ============================================================================


def _review_clock_minutes(hhmm: str) -> int:
    """复用 review_day24.clock_offset_minutes 将 HH:MM 转为自然日递增分钟偏移。"""
    val = review_day24.clock_offset_minutes(hhmm)
    return 9999 if val is None else val


def _resolve_window_bounds(on_d: date, today_d: date, days: int) -> tuple[date, date]:
    """锚定历史区间：若选中日在最近 N 天内则固定以 today 收尾（切换日期时横轴不乱跳）；更早历史则围绕选中日居中。"""
    span = max(7, min(60, int(days or 14)))
    if on_d > today_d:
        win_end = on_d
    elif on_d >= today_d - timedelta(days=span - 1):
        win_end = today_d
    else:
        win_end = min(today_d, on_d + timedelta(days=span // 2))
    win_start = win_end - timedelta(days=span - 1)
    return win_start, win_end


def _build_day_timeline(
    *,
    events: list[dict[str, Any]],
    places: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    day_notes: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    talk_lines: list[dict[str, Any]],
    journals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把一日内散落在各表的足迹、日程、录音对话、代码交付与聊天簇按真实钟点编织为单条时间线。

    day_notes 参数保留签名兼容；2026-11-15 起饭耳整理弃用，调用方应传空列表。
    """
    del day_notes
    items: list[dict[str, Any]] = []

    for ev in events:
        all_day = bool(ev.get("all_day"))
        st = "" if all_day else str(ev.get("start_time") or "")
        et = "" if all_day else str(ev.get("end_time") or "")
        loc_txt = str(ev.get("location") or "").strip()
        items.append({
            "sort_key": (-10, 0) if all_day else (_review_clock_minutes(st), 1),
            "time": "全天" if all_day else (st or "日程"),
            "end_time": et,
            "kind": "event",
            "badge": "日程",
            "title": str(ev.get("title") or "日程安排"),
            "sub": loc_txt,
        })

    for pl in places:
        st = str(pl.get("start_time") or "")
        et = str(pl.get("end_time") or "")
        stay_m = 0
        if st and et:
            stay_m = max(0, _review_clock_minutes(et) - _review_clock_minutes(st))
        area = str(pl.get("area") or "").strip()
        items.append({
            "sort_key": (_review_clock_minutes(st), 2),
            "time": st or "停留",
            "end_time": et,
            "kind": "place",
            "badge": f"足迹 · 待了约 {_format_duration_zh(stay_m)}" if stay_m else "足迹",
            "title": str(pl.get("label") or "外出停留"),
            "sub": area,
        })

    # 2026-11-15：饭耳整理弃掉，不再并进录音说明、也不单列小结
    for s in sessions:
        st = str(s.get("start_time") or "")
        et = str(s.get("end_time") or "")
        sub_parts: list[str] = [f"{s['duration_minutes']} 分钟"]
        if s.get("place"):
            sub_parts.append(str(s["place"]))
        if s.get("promise_count"):
            sub_parts.append(f"{s['promise_count']} 项约定")
        sum_txt = str(s.get("summary") or "").strip()
        if not sum_txt and s.get("lead_conclusion") and s.get("analysis_source") == "llm_verified":
            # 程序初筛的「要点」只是挑了最长的一句原话，放在这里像是结论，不放
            sum_txt = str(s["lead_conclusion"]).strip()
        if sum_txt:
            sub_parts.append(sum_txt[:56])
        items.append({
            "sort_key": (_review_clock_minutes(st), 0),
            "time": st,
            "end_time": et,
            "kind": "session",
            "badge": "★ 重点录音" if s.get("flagged") else "录音对话",
            "title": str(s.get("title") or "对话记录"),
            "sub": " · ".join(sub_parts),
            "session_id": int(s["id"]),
            "flagged": bool(s.get("flagged")),
            "review_state": s.get("review_state") or "pending",
        })

    # 工坊交付只放真正上线且非运维故障态的功能交付
    for dv in deliverables:
        if not _is_real_deliverable(dv):
            continue
        tm = str(dv.get("updated_time") or "")
        items.append({
            "sort_key": (_review_clock_minutes(tm) if tm else 990, 4),
            "time": tm or "上线",
            "end_time": "",
            "kind": "deliverable",
            "badge": f"{dv['project']}上线",
            "title": str(dv["title"]),
            "sub": "",
            "deliverable_id": int(dv["id"]),
        })

    # 将碎片聊天原话按 <=35 分钟聚成对话簇，避免刷屏同时保留真实时刻
    clusters: list[dict[str, Any]] = []
    for ln in talk_lines:
        at = str(ln.get("at") or "")
        cm = _review_clock_minutes(at)
        where = str(ln.get("where") or "对话")
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        if clusters and cm - clusters[-1]["last_cm"] <= 35 and clusters[-1]["where"] == where:
            clusters[-1]["last_cm"] = cm
            clusters[-1]["end_time"] = at
            clusters[-1]["count"] += 1
            if len(clusters[-1]["samples"]) < 2:
                clusters[-1]["samples"].append(txt[:72])
        else:
            clusters.append({
                "start_cm": cm,
                "last_cm": cm,
                "time": at,
                "end_time": "",
                "where": where,
                "count": 1,
                "samples": [txt[:72]],
            })
    for cl in clusters:
        items.append({
            "sort_key": (cl["start_cm"], 5),
            "time": cl["time"] or "对话",
            "end_time": cl["end_time"] if cl["end_time"] != cl["time"] else "",
            "kind": "talk",
            "badge": f"{cl['where']} · {cl['count']} 条" if cl["count"] > 1 else cl["where"],
            "title": cl["samples"][0],
            "sub": cl["samples"][1] if len(cl["samples"]) > 1 else "",
        })

    for jr in journals:
        body_txt = str(jr.get("body") or "").strip()
        if not body_txt:
            continue
        # 兼容旧版「原话：...\n\n整理：...」与新版「正文\n\n---原话依据---」，时间线只取干净日记正文
        if "\n\n整理：\n" in body_txt and body_txt.startswith("原话："):
            body_txt = body_txt.split("\n\n整理：\n", 1)[1].strip()
        elif f"\n\n{daytalk.DIARY_QUOTES_MARKER}\n" in body_txt:
            body_txt = body_txt.split(f"\n\n{daytalk.DIARY_QUOTES_MARKER}\n", 1)[0].strip()
        if not body_txt:
            continue
        items.append({
            "sort_key": (1380, 6),
            "time": "留痕",
            "end_time": "",
            "kind": "journal",
            "badge": f"日记 · {jr['tags']}" if jr.get("tags") else "日记",
            "title": body_txt.splitlines()[0][:64],
            "sub": " ".join(body_txt.splitlines()[1:])[:96],
        })

    items.sort(key=lambda x: x["sort_key"])
    for it in items:
        it.pop("sort_key", None)
    return items


SHORT_STOP_MIN = 45


def _fold_short_stops(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """连着的几处短停留（每处不到 45 分钟）是在路上，折成一条「南麻布 → 三田 → 芝」；待得久的地方单独一条。

    2026-11-15：11-14 时间线上 8 条足迹连成一片（三田2丁目两次），把录音和日程挤到了下面。
    """
    def short(it: dict[str, Any]) -> bool:
        if it.get("kind") != "place" or not it.get("end_time"):
            return False
        return _review_clock_minutes(str(it["end_time"])) - _review_clock_minutes(str(it["time"])) < SHORT_STOP_MIN

    def town(label: str) -> str:
        return re.sub(r"\d+丁目.*$", "", label).strip() or label

    out: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []

    def flush() -> None:
        if len(run) < 2:
            out.extend(run)
        else:
            towns: list[str] = []
            areas: list[str] = []
            for it in run:
                t = town(str(it.get("title") or ""))
                if t and (not towns or towns[-1] != t):
                    towns.append(t)
                a = str(it.get("sub") or "").strip()
                if a and (not areas or areas[-1] != a):
                    areas.append(a)
            if len(towns) > 5:
                towns = towns[:2] + ["…"] + towns[-2:]
            out.append({
                **run[0],
                "end_time": run[-1].get("end_time") or run[-1].get("time"),
                "badge": f"路上 · {len(run)} 处",
                "title": " → ".join(towns),
                "sub": " → ".join(areas),
                "stops": len(run),
            })
        run.clear()

    for it in items:
        if short(it):
            run.append(it)
            continue
        flush()
        out.append(it)
    flush()
    return out


async def _build_signal_ribbon(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    on_d: date,
    today_d: date,
    tz: ZoneInfo,
    days: int = 14,
    now_dt: datetime | None = None,
) -> list[dict[str, Any]]:
    """构建顶栏下方近 14 天信号速览条：反映每天屏幕/步数活跃高度与是否有录音/随身笔记琥珀圆点。"""
    win_start, win_end = _resolve_window_bounds(on_d, today_d, days)
    dt_lo = datetime(win_start.year, win_start.month, win_start.day, 0, 0, tzinfo=tz)
    dt_hi = datetime(win_end.year, win_end.month, win_end.day, 0, 0, tzinfo=tz) + timedelta(days=1, hours=4)

    # 每天的屏幕分钟（电脑 + 手机）和一日总览、节律页同一个出处、同一个自然日界（00:00–24:00）
    st = await screen_time.load(conn, sealer, review_window(win_start, tz)[0], review_window(win_end, tz)[1],
                                now=now_dt or datetime.now(tz), tz=tz)
    screen_by_day: dict[date, float] = {}
    phone_by_day: dict[date, float] = {}
    for i in range((win_end - win_start).days + 1):
        d = win_start + timedelta(days=i)
        d_lo, d_hi = review_window(d, tz)
        screen_by_day[d] = st.mac_minutes(d_lo, d_hi) or 0.0
        phone_by_day[d] = float((st.phone_day(d_lo, d_hi) or {}).get("minutes") or 0)

    steps_by_day: dict[date, int] = {}
    sleep_by_day: dict[date, float] = {}
    hm_rows = await conn.fetch(
        """SELECT on_date, kind, value, unit, source
           FROM health_metrics
           WHERE on_date >= $1 AND on_date <= $2
           ORDER BY on_date ASC, id ASC""",
        win_start,
        win_end,
    )
    step_rows_by_day: dict[date, list[asyncpg.Record]] = {}
    sleep_rows_by_day: dict[date, list[asyncpg.Record]] = {}
    for hr in hm_rows:
        if hr["value"] is None:
            continue
        canon_k = domains.canonical_health_kind(hr["kind"])
        if canon_k == "步数":
            step_rows_by_day.setdefault(hr["on_date"], []).append(hr)
        elif canon_k == "睡眠":
            sleep_rows_by_day.setdefault(hr["on_date"], []).append(hr)
    for d_key, r_list in step_rows_by_day.items():
        val_dec, _ = domains.combine_day("步数", r_list)
        steps_by_day[d_key] = int(round(float(val_dec)))
    # 存在真实分段样本时，统一用跨午夜整觉（include_in_bed=True，尊重手记）归属醒来日
    rib_segs = await domains.load_sleep_sample_segments(conn, dt_lo, dt_hi, tz, kinds=("睡眠", "卧床时间"))
    if rib_segs:
        ep_by_d, ep_cov = domains.daily_sleep_from_episodes(domains.merge_sleep_episodes(rib_segs, tz, include_in_bed=True))
        merged_sleep = domains.apply_sleep_episodes_to_daily(
            sleep_rows_by_day, ep_by_d, ep_cov, min_date=win_start, max_date=win_end,
        )
        for d_wake, (val_dec, _) in merged_sleep.items():
            if win_start <= d_wake <= win_end:
                sleep_by_day[d_wake] = round(float(val_dec), 1)
    else:
        for d_key, r_list in sleep_rows_by_day.items():
            val_dec, _ = domains.combine_day("睡眠", r_list)
            sleep_by_day[d_key] = round(float(val_dec), 1)

    audio_by_day: dict[date, int] = {}
    rec_rows = await conn.fetch(
        """SELECT started_at, on_date, flagged, transcript
           FROM day_recordings
           WHERE (started_at >= $1 AND started_at < $2)
              OR (on_date >= $3 AND on_date <= $4)""",
        dt_lo,
        dt_hi,
        win_start,
        win_end,
    )
    for rr in rec_rows:
        st = rr["started_at"]
        ld = logical_review_date(st, tz) if isinstance(st, datetime) else rr["on_date"]
        if not (win_start <= ld <= win_end):
            continue
        plain = _safe_open(sealer, rr["transcript"])
        if rr["flagged"] or len(_MEANINGFUL_CHAR_RE.findall(plain)) >= 18:
            audio_by_day[ld] = audio_by_day.get(ld, 0) + 1

    # 2026-11-15 起饭耳整理（fanear_notes）已弃用，14 天信号条不再读该死表
    note_by_day: dict[date, int] = {}

    gps_days: set[date] = set()
    gps_path_rows = await conn.fetch(
        """SELECT path FROM fanear_files
           WHERE NOT is_dir AND bytes > 24 AND bytes <= $1
             AND path ~* $2
           ORDER BY updated_at DESC
           LIMIT 240""",
        _GPS_MAX_FILE_BYTES,
        footprint.PATH_HINT,
    )
    for gr in gps_path_rows:
        gd = life_sense.path_date(str(gr["path"] or ""))
        if gd is not None and win_start <= gd <= win_end:
            gps_days.add(gd)
    ph_gps_rows = await conn.fetch(
        """SELECT DISTINCT on_date FROM photo_assets
           WHERE on_date >= $1 AND on_date <= $2 AND NOT trashed
             AND latitude <> '' AND longitude <> ''""",
        win_start,
        win_end,
    )
    for pr in ph_gps_rows:
        if pr["on_date"]:
            gps_days.add(pr["on_date"])
    win_lo_dt, _ = review_window(win_start, tz)
    _, win_hi_dt = review_window(win_end, tz)
    for tbl, col in (("gps_points", "recorded_at"), ("transit_taps", "tapped_at")):
        try:
            async with conn.transaction():
                t_rows = await conn.fetch(
                    f"""SELECT DISTINCT ({col} AT TIME ZONE $3)::date AS on_d
                        FROM {tbl}
                        WHERE {col} >= $1 AND {col} < $2""",
                    win_lo_dt,
                    win_hi_dt,
                    tz.key,
                )
            for tr in t_rows:
                if tr["on_d"] and win_start <= tr["on_d"] <= win_end:
                    gps_days.add(tr["on_d"])
        except asyncpg.UndefinedTableError:
            pass

    ribbon: list[dict[str, Any]] = []
    span_len = (win_end - win_start).days + 1
    for i in range(span_len):
        d = win_start + timedelta(days=i)
        scr = int(round(screen_by_day.get(d, 0.0) + phone_by_day.get(d, 0.0)))
        stp = steps_by_day.get(d)
        slp = sleep_by_day.get(d)
        aud = audio_by_day.get(d, 0)
        nt = note_by_day.get(d, 0)
        has_gps = d in gps_days

        # 活跃度柱高（0..100）：完全无数据时诚实为 0
        raw_score = 0.0
        if scr > 0:
            raw_score += min(65.0, (scr / 360.0) * 65.0)
        if stp:
            raw_score += min(35.0, (stp / 9000.0) * 35.0)
        if raw_score == 0.0 and (aud > 0 or nt > 0 or slp or has_gps):
            raw_score = 22.0
        pct = int(round(min(100.0, raw_score))) if raw_score > 0 else 0

        tip_parts = [f"{d.isoformat()} {_WEEKDAY_ZH[d.weekday()]}"]
        if scr > 0:
            tip_parts.append(f"屏幕 {scr}m")
        if stp is not None:
            tip_parts.append(f"{stp:,} 步")
        if slp is not None:
            tip_parts.append(f"睡眠 {slp:.1f}h")
        if has_gps:
            tip_parts.append("含 GPS 轨迹")
        if aud > 0 or nt > 0:
            tip_parts.append(f"录音/笔记 {aud + nt} 条")
        if len(tip_parts) == 1:
            tip_parts.append("无采集记录")

        ribbon.append({
            "date": d.isoformat(),
            "label": f"{d.month}/{d.day}",
            "day_num": f"{d.day:02d}",
            "weekday": _WEEKDAY_ZH[d.weekday()],
            "is_today": d == today_d,
            "is_selected": d == on_d,
            "screen_minutes": scr,
            "steps": stp,
            "sleep_hours": slp,
            "audio_count": aud,
            "note_count": nt,
            "has_audio": bool(aud > 0 or nt > 0),
            "has_gps": has_gps,
            "intensity_pct": pct,
            "tooltip": " · ".join(tip_parts),
        })
    return ribbon


async def build_rhythm_review(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    *,
    on_d: date,
    today_d: date,
    now_dt: datetime,
    days: int = 14,
) -> dict[str, Any]:
    """构建「复盘 → 身心节律」完整快照：选中日三环 + Mac/手机 24h 柱状图 + 近 7/14/30 天历史趋势与全量健康矩阵。"""
    tz_name = settings.timezone or "Asia/Tokyo"
    tz = ZoneInfo(tz_name)
    now_loc = now_dt.astimezone(tz)
    span = max(7, min(60, int(days or 14)))
    win_start, win_end = _resolve_window_bounds(on_d, today_d, span)

    # 和一日总览同一个自然日界：当天 00:00 到 24:00（slot 0 = 00:00，slot 23 = 23:00）。
    dt_lo, _ = review_window(win_start, tz)
    _, dt_hi = review_window(win_end, tz)
    day_start, day_end = review_window(on_d, tz)

    def _slot(ws: datetime) -> int:
        return int((ws - review_window(logical_review_date(ws, tz), tz)[0]).total_seconds() // 3600)

    # 1. 电脑和手机每小时多久：一次读完历史窗口（选中日总在窗口里），怎么算在 screen_time（后端规范 4）
    st = await screen_time.load(
        conn, sealer, dt_lo - timedelta(hours=7), dt_hi + timedelta(hours=7), now=now_dt, tz=tz
    )

    def _mac_windows(d: date) -> list[tuple[int, dict[str, Any]]]:
        return st.mac_windows(*review_window(d, tz))

    def _now_slot(d: date) -> int:
        if d > today_d:
            return -1
        return _slot(now_loc) if logical_review_date(now_loc, tz) == d else 23

    now_hour_day = _now_slot(on_d)
    day_aw_windows = _mac_windows(on_d)
    mac_spectrum, mac_deep_min, mac_app_totals = observatory.spectrum_from_windows(day_aw_windows, now_hour_day)
    for bar in mac_spectrum:
        slot = int(bar["hour"])
        at = day_start + timedelta(hours=slot)
        bar["slot"] = slot
        bar["hour"] = at.hour
        bar["ref"] = {"kind": "rhythm", "id": f"{at.date().isoformat()}@hour:{at.hour:02d}"}
    mac_total_min = round(sum(float(b["minutes"]) for b in mac_spectrum if not b.get("future")), 1)
    mac_synced_day = len(day_aw_windows) > 0
    mac_top_apps = [
        {"app": name, "minutes": round(mins, 1), "kind": observatory.classify_app(name)}
        for name, mins in sorted(mac_app_totals.items(), key=lambda kv: -kv[1])[:8]
        if mins >= 1.0
    ]

    # 2. 手机屏幕时长：选中日 24h 与历史每日合计，都用 screen_time.phone_day（和一日总览、信号条同一个数）
    # 同步到哪：同步那一路最新一个小时的结束，和实时那一路最后一条，取晚的
    horizon_candidates = [x.astimezone(tz) for x in (st.phone_synced_until, st.live_last) if x is not None]
    phone_horizon = max(horizon_candidates) if horizon_candidates else None

    day_phone_usage = st.phone_day(day_start, day_end)
    # 从第几个小时（从 04:00 起算）开始还没同步到
    if on_d > today_d or phone_horizon is None or phone_horizon <= day_start:
        unknown_from_hour = 0
    elif phone_horizon >= day_end:
        unknown_from_hour = 24
    else:
        unknown_from_hour = min(24, math.ceil((phone_horizon - day_start).total_seconds() / 3600))

    phone_day_synced = day_phone_usage is not None

    phone_mins_by_day: dict[date, float] = {}
    for i in range(span):
        d = win_start + timedelta(days=i)
        d_usage = st.phone_day(*review_window(d, tz))
        if d_usage is not None:
            phone_mins_by_day[d] = float(d_usage["minutes"])

    # 3. Apple Health 全量历史指标矩阵 + 每日关键体征
    hm_rows = await conn.fetch(
        """SELECT kind, on_date, value, unit, source
           FROM health_metrics
           WHERE on_date >= $1 AND on_date <= $2
           ORDER BY kind, on_date ASC, id ASC""",
        win_start,
        win_end,
    )
    latest_hm_rows = await conn.fetch(
        """WITH latest_day AS (
               SELECT kind, max(on_date) AS max_d
               FROM health_metrics
               WHERE on_date <= $1
               GROUP BY kind
           )
           SELECT m.kind, m.on_date, m.value, m.unit, m.source
           FROM health_metrics m
           JOIN latest_day ld ON ld.kind = m.kind AND ld.max_d = m.on_date
           ORDER BY m.kind, m.id ASC""",
        on_d,
    )

    # metric_slug -> meta + {date: [Record]}
    metric_meta: dict[str, dict[str, str]] = {}
    metric_day_records: dict[str, dict[date, list[asyncpg.Record]]] = {}
    fallback_day_records: dict[str, dict[date, list[asyncpg.Record]]] = {}
    metric_latest_fallback: dict[str, tuple[date, float, str]] = {}

    for lr in latest_hm_rows:
        m_slug, m_lbl, m_cat, m_unit, comb_k = living_desk.resolve_health_metric_meta(
            str(lr["kind"]), str(lr["unit"] or "")
        )
        metric_meta.setdefault(m_slug, {
            "metric": m_slug,
            "label": m_lbl,
            "category": m_cat,
            "unit": m_unit,
            "combine_kind": comb_k,
        })
        fallback_day_records.setdefault(m_slug, {}).setdefault(lr["on_date"], []).append(lr)

    for m_slug, d_map in fallback_day_records.items():
        latest_d = max(d_map)
        comb_k = metric_meta[m_slug]["combine_kind"]
        dec_v, u_resolved = domains.combine_day(comb_k, d_map[latest_d])
        unit_out = str(u_resolved or metric_meta[m_slug]["unit"] or "")
        if unit_out and not metric_meta[m_slug]["unit"]:
            metric_meta[m_slug]["unit"] = unit_out
        metric_latest_fallback[m_slug] = (latest_d, float(dec_v), unit_out)

    for hr in hm_rows:
        m_slug, m_lbl, m_cat, m_unit, comb_k = living_desk.resolve_health_metric_meta(
            str(hr["kind"]), str(hr["unit"] or "")
        )
        metric_meta.setdefault(m_slug, {
            "metric": m_slug,
            "label": m_lbl,
            "category": m_cat,
            "unit": m_unit,
            "combine_kind": comb_k,
        })
        metric_day_records.setdefault(m_slug, {}).setdefault(hr["on_date"], []).append(hr)

    metric_daily_val: dict[str, dict[date, float]] = {}
    for m_slug, d_map in metric_day_records.items():
        comb_k = metric_meta[m_slug]["combine_kind"]
        metric_daily_val[m_slug] = {}
        for d_key, r_list in d_map.items():
            dec_v, u_resolved = domains.combine_day(comb_k, r_list)
            metric_daily_val[m_slug][d_key] = float(dec_v)
            if u_resolved and not metric_meta[m_slug]["unit"]:
                metric_meta[m_slug]["unit"] = str(u_resolved)

    # 统一加载区间跨午夜睡眠/卧床分段，预先对 sleep_hours 完成整觉归属（与顶部 14 天条和 health_digest 完全同源）
    win_sample_segs = await _load_sleep_evidence_bundle(
        conn, dt_lo - timedelta(hours=6), dt_hi + timedelta(hours=6), tz
    )
    if win_sample_segs:
        ep_by_d, ep_cov = domains.daily_sleep_from_episodes(
            domains.merge_sleep_episodes(win_sample_segs, tz, include_in_bed=True)
        )
        if ep_cov:
            merged_slp = domains.apply_sleep_episodes_to_daily(
                metric_day_records.get("sleep_hours", {}), ep_by_d, ep_cov, min_date=win_start, max_date=win_end,
            )
            if merged_slp or "sleep_hours" in metric_daily_val:
                metric_meta.setdefault("sleep_hours", {
                    "metric": "sleep_hours",
                    "label": "睡眠时长",
                    "category": "睡眠与恢复",
                    "unit": "小时",
                    "combine_kind": "睡眠",
                })
                metric_daily_val["sleep_hours"] = {
                    d_k: float(val_dec) for d_k, (val_dec, _) in merged_slp.items()
                }

    def _m_val(d_key: date, *slugs: str) -> float | None:
        for s_name in slugs:
            v = metric_daily_val.get(s_name, {}).get(d_key)
            if v is not None:
                return v
        return None

    # 4. 选中日停留点
    pv_rows = await conn.fetch(
        """SELECT id, arrived_at, departed_at, name, area
           FROM place_visits
           WHERE on_date = $1 OR (arrived_at >= $2 AND arrived_at < $3)
           ORDER BY arrived_at ASC""",
        on_d,
        day_start,
        day_end,
    )
    day_places: list[dict[str, Any]] = []
    for vr in pv_rows:
        arr = vr["arrived_at"].astimezone(tz)
        dep = vr["departed_at"].astimezone(tz) if vr["departed_at"] else None
        lbl = place_names.name(_safe_open(sealer, vr["name"])) or place_names.area(_safe_open(sealer, vr["area"]))
        if not lbl:
            continue
        day_places.append({
            "id": int(vr["id"]),
            "label": lbl,
            "start_time": arr.strftime("%H:%M"),
            "end_time": dep.strftime("%H:%M") if dep else "",
        })

    # 5. 选中日三同心环（专注 / 睡眠 / 步数）—— 只用选中日真实测量值，未测项诚实标 measured=False
    day_sleep = _m_val(on_d, "sleep_hours", "sleep")
    day_steps = _m_val(on_d, "steps")
    day_rhr = _m_val(on_d, "resting_heart_rate", "resting_hr")
    day_hrv = _m_val(on_d, "heart_rate_variability", "hrv")
    day_kcal = _m_val(on_d, "active_energy")
    day_hp_db = _m_val(on_d, "headphone_audio_exposure", "headphone_audio")
    day_dist = _m_val(on_d, "walking_running_distance", "distance")

    focus_hours = round(mac_deep_min / 60.0, 1)
    focus_target_min = domains.DAILY_DEEP_FOCUS_TARGET_HOURS * 60.0
    focus_pct = min(100, int(round((mac_deep_min / focus_target_min) * 100))) if mac_synced_day else 0
    sleep_pct = min(100, int(round((day_sleep / domains.DAILY_SLEEP_TARGET_HOURS) * 100))) if day_sleep is not None else 0
    walk_pct = min(100, int(round((day_steps / float(domains.DAILY_STEPS_TARGET)) * 100))) if day_steps is not None else 0

    measured_pcts: list[int] = []
    if mac_synced_day:
        measured_pcts.append(focus_pct)
    if day_sleep is not None:
        measured_pcts.append(sleep_pct)
    if day_steps is not None:
        measured_pcts.append(walk_pct)
    score_pct = int(round(sum(measured_pcts) / len(measured_pcts))) if measured_pcts else None

    rhythm_notes: list[str] = []
    if mac_synced_day:
        rhythm_notes.append(f"Mac 深度专注 {focus_hours:.1f}h（总亮屏 {int(round(mac_total_min))}m）")
    if day_phone_usage:
        rhythm_notes.append(f"手机 {int(round(day_phone_usage['minutes']))}m")
    if day_sleep is not None:
        rhythm_notes.append(f"睡眠 {day_sleep:.1f}h")
    if day_steps is not None:
        rhythm_notes.append(f"步数 {int(round(day_steps)):,}")
    nijika_note = " · ".join(rhythm_notes) if rhythm_notes else "该日暂无屏幕或健康同步样本，点击下方趋势图可跳回有记录的日期。"

    # 6. 组装历史序列 series（逐日对齐，供可交互 SVG 趋势图使用）
    series: list[dict[str, Any]] = []
    for i in range(span):
        d = win_start + timedelta(days=i)
        d_aw = _mac_windows(d)
        d_now_hr = _now_slot(d)
        if d_aw:
            d_spec, d_deep, _ = observatory.spectrum_from_windows(d_aw, d_now_hr)
            d_mac_tot = int(round(sum(float(b["minutes"]) for b in d_spec if not b.get("future"))))
            d_mac_deep = int(round(d_deep))
            d_mac_synced = True
        else:
            d_mac_tot = None
            d_mac_deep = None
            d_mac_synced = False

        d_ph_has = d in phone_mins_by_day
        d_ph_min = int(round(phone_mins_by_day[d])) if d_ph_has else None
        scr_tot = (
            (d_mac_tot or 0) + (d_ph_min or 0)
            if (d_mac_synced or d in phone_mins_by_day)
            else None
        )

        s_steps = _m_val(d, "steps")
        s_dist = _m_val(d, "walking_running_distance", "distance")
        s_sleep = _m_val(d, "sleep_hours", "sleep")
        s_rhr = _m_val(d, "resting_heart_rate", "resting_hr")
        s_hrv = _m_val(d, "heart_rate_variability", "hrv")
        s_kcal = _m_val(d, "active_energy")
        s_ex = _m_val(d, "exercise_minutes")
        s_hp = _m_val(d, "headphone_audio_exposure", "headphone_audio")
        s_env = _m_val(d, "environmental_audio_exposure", "environmental_audio")

        series.append({
            "date": d.isoformat(),
            "label": f"{d.month}/{d.day}",
            "day_num": f"{d.day:02d}",
            "weekday": _WEEKDAY_ZH[d.weekday()],
            "is_today": d == today_d,
            "is_selected": d == on_d,
            "mac_synced": d_mac_synced,
            "mac_minutes": d_mac_tot,
            "mac_deep_minutes": d_mac_deep,
            "phone_synced": bool(d in phone_mins_by_day or d_ph_has),
            "phone_minutes": d_ph_min,
            "screen_total_minutes": scr_tot,
            "steps": int(round(s_steps)) if s_steps is not None else None,
            "distance_km": round(s_dist, 2) if s_dist is not None else None,
            "sleep_hours": round(s_sleep, 1) if s_sleep is not None else None,
            "resting_hr": int(round(s_rhr)) if s_rhr is not None else None,
            "hrv_ms": round(s_hrv, 1) if s_hrv is not None else None,
            "active_kcal": int(round(s_kcal)) if s_kcal is not None else None,
            "exercise_minutes": int(round(s_ex)) if s_ex is not None else None,
            "headphone_db": round(s_hp, 1) if s_hp is not None else None,
            "env_db": round(s_env, 1) if s_env is not None else None,
        })

    # 7. 组装分类 Apple Health 历史矩阵
    def _fmt_metric_num(v: float | None, slug: str, unit: str) -> str:
        if v is None:
            return "—"
        if slug in (
            "steps", "flights_climbed", "flights", "active_energy", "basal_energy",
            "resting_heart_rate", "resting_hr", "heart_rate", "exercise_minutes", "time_in_daylight",
        ):
            num_s = f"{int(round(v)):,}"
        elif slug in ("walking_running_distance", "distance"):
            num_s = f"{v:.2f}"
        else:
            num_s = f"{int(v)}" if float(round(v, 1)).is_integer() and slug not in ("sleep_hours", "sleep", "weight") else f"{v:.1f}"
        return f"{num_s} {unit}".strip() if unit else num_s

    grouped_cards: dict[str, list[dict[str, Any]]] = {c: [] for c in _HEALTH_CATEGORY_ORDER}
    for m_slug, meta in metric_meta.items():
        cat = meta["category"] if meta["category"] in grouped_cards else "其他体征"
        unit = meta["unit"]
        pts: list[dict[str, Any]] = []
        win_vals: list[float] = []
        for i in range(span):
            d = win_start + timedelta(days=i)
            v = _m_val(d, m_slug)
            if v is not None:
                win_vals.append(v)
            pts.append({
                "date": d.isoformat(),
                "label": f"{d.month}/{d.day}",
                "is_selected": d == on_d,
                "value": round(v, 2) if v is not None else None,
            })
        day_v = _m_val(on_d, m_slug)
        fb = metric_latest_fallback.get(m_slug)
        if not win_vals and fb is None:
            continue

        avg_v = (sum(win_vals) / len(win_vals)) if win_vals else None
        min_v = min(win_vals) if win_vals else None
        max_v = max(win_vals) if win_vals else None

        grouped_cards[cat].append({
            "metric": m_slug,
            "label": meta["label"],
            "category": cat,
            "unit": unit,
            "day_measured": day_v is not None,
            "day_value": round(day_v, 2) if day_v is not None else None,
            "day_display": _fmt_metric_num(day_v, m_slug, unit) if day_v is not None else "当日未测",
            "latest_date": fb[0].isoformat() if fb else "",
            "latest_display": _fmt_metric_num(fb[1], m_slug, unit) if fb else "",
            "recorded_days": len(win_vals),
            "avg_display": _fmt_metric_num(avg_v, m_slug, unit) if avg_v is not None else "—",
            "range_display": (
                f"{_fmt_metric_num(min_v, m_slug, '')} – {_fmt_metric_num(max_v, m_slug, unit)}"
                if (min_v is not None and max_v is not None and len(win_vals) >= 2)
                else (_fmt_metric_num(win_vals[0], m_slug, unit) if len(win_vals) == 1 else "区间暂无样本")
            ),
            "max_value": round(max_v, 2) if max_v is not None else None,
            "points": pts,
        })

    health_groups = [
        {"category": cat, "items": sorted(items, key=lambda x: (-x["recorded_days"], x["label"]))}
        for cat, items in grouped_cards.items()
        if items
    ]

    ribbon_14d = await _build_signal_ribbon(conn, sealer, on_d=on_d, today_d=today_d, tz=tz, days=14, now_dt=now_dt)

    # 8. 多日 24h 作息节律色带矩阵（供「身心节律」跨天对比作息漂移、专注分布与外出时段）
    win_pv_rows = await conn.fetch(
        """SELECT id, arrived_at, departed_at, name, area
           FROM place_visits
           WHERE (on_date >= $1 AND on_date <= $2) OR (arrived_at >= $3 AND arrived_at < $4)
           ORDER BY arrived_at ASC""",
        win_start,
        win_end,
        dt_lo,
        dt_hi,
    )
    win_sleep_notes_rows = await conn.fetch(
        """SELECT on_date, note FROM health_samples
           WHERE kind = ANY($1::text[]) AND on_date >= $2 AND on_date <= $3 AND note <> ''
           ORDER BY id DESC LIMIT 160""",
        domains.health_kind_aliases_for(["睡眠", "卧床时间"]),
        win_start - timedelta(days=1),
        win_end + timedelta(days=1),
    )
    sleep_notes_by_day: dict[date, list[str]] = {}
    for snr in win_sleep_notes_rows:
        nt_txt = _safe_open(sealer, snr["note"])
        if nt_txt:
            sleep_notes_by_day.setdefault(snr["on_date"], []).append(nt_txt)

    sleep_ring_target = f"目标 {domains.DAILY_SLEEP_TARGET_HOURS:.1f}h"
    selected_sleep_present: dict[str, Any] | None = None
    day_strips: list[dict[str, Any]] = []
    for i in range(span):
        d = win_start + timedelta(days=i)
        d_lo, d_hi = review_window(d, tz)
        d_mac_min_map: dict[int, float] = {k: 0.0 for k in range(24)}
        d_mac_apps_map: dict[int, dict[str, float]] = {k: {} for k in range(24)}
        d_mac_hrs = st.mac_hours(d_lo, d_hi)
        for mh in d_mac_hrs:
            sl_i = int((mh.start - d_lo).total_seconds() // 3600)
            if 0 <= sl_i < 24:
                d_mac_min_map[sl_i] = mh.minutes
                d_mac_apps_map[sl_i] = dict(mh.apps)
        d_ph_min_map: dict[int, float] = {k: 0.0 for k in range(24)}
        d_ph_app_map: dict[int, str] = {}
        d_ph_live_map: dict[int, bool] = {}
        d_ph_usage = st.phone_day(d_lo, d_hi)
        if d_ph_usage:
            for he in d_ph_usage.get("hours") or []:
                sl_i = int(he["hour"]) % 24
                d_ph_min_map[sl_i] = float(he.get("minutes") or 0.0)
                d_ph_app_map[sl_i] = str(he.get("top_app") or "")
                d_ph_live_map[sl_i] = bool(he.get("live"))
        d_pls: list[dict[str, Any]] = []
        d_act_spans: list[tuple[datetime, datetime]] = []
        for ph in st.phone_hours(d_lo - timedelta(hours=6), d_hi + timedelta(hours=4)):
            if ph.minutes >= 4.0:
                d_act_spans.append((ph.start, ph.start + timedelta(minutes=max(15, round(ph.minutes)))))
        for vr in win_pv_rows:
            arr_t = vr["arrived_at"].astimezone(tz)
            dep_t = (vr["departed_at"] or (vr["arrived_at"] + timedelta(minutes=40))).astimezone(tz)
            if dep_t <= d_lo or arr_t >= d_hi:
                continue
            d_act_spans.append((arr_t - timedelta(minutes=5), arr_t + timedelta(minutes=10)))
            if vr["departed_at"] is not None:
                d_act_spans.append((dep_t - timedelta(minutes=10), dep_t + timedelta(minutes=5)))
                if (dep_t - arr_t) <= timedelta(minutes=75):
                    d_act_spans.append((arr_t, dep_t))
            lbl_p = place_names.name(_safe_open(sealer, vr["name"])) or place_names.area(_safe_open(sealer, vr["area"]))
            if lbl_p:
                d_pls.append({
                    "id": int(vr["id"]),
                    "label": lbl_p,
                    "area": "",
                    "start_time": max(d_lo, arr_t).strftime("%H:%M"),
                    "end_time": min(d_hi - timedelta(minutes=1), dep_t).strftime("%H:%M"),
                })
        for mh in st.mac_hours(d_lo - timedelta(hours=6), d_hi + timedelta(hours=4)):
            if mh.minutes >= 4.0:
                d_act_spans.append((mh.start, mh.start + timedelta(minutes=max(15, round(mh.minutes)))))
        s_slp = _m_val(d, "sleep_hours", "sleep")
        d_segs_sub = [
            seg for seg in win_sample_segs
            if seg[1] > d_lo - timedelta(hours=12) and seg[0] < d_hi + timedelta(hours=12)
        ]
        d_slp_spans = review_day24.resolve_day_sleep_spans(
            win_lo=d_lo,
            win_hi=d_hi,
            now_loc=now_loc,
            tz=tz,
            sleep_hours=s_slp,
            sleep_notes=sleep_notes_by_day.get(d, []),
            prev_sleep_notes=sleep_notes_by_day.get(d - timedelta(days=1), []),
            next_sleep_notes=sleep_notes_by_day.get(d + timedelta(days=1), []),
            sample_segments=d_segs_sub,
            active_spans=d_act_spans,
        )
        d_rec = review_day24.build_day_24h_reconstruction(
            win_lo=d_lo,
            win_hi=d_hi,
            now_loc=now_loc,
            sleep_spans=d_slp_spans,
            mac_slot_min=d_mac_min_map,
            mac_slot_apps=d_mac_apps_map,
            mac_synced=bool(d_mac_hrs),
            phone_slot_min=d_ph_min_map,
            phone_slot_app=d_ph_app_map,
            phone_slot_live=d_ph_live_map,
            phone_live_spans=st.phone_spans_in(d_lo, d_hi, tz),
            phone_horizon=phone_horizon,
            places=d_pls,
            footprints=None,
            sessions=[],
            events=[],
            deliverables=[],
            talk_lines=[],
            tx_items=[],
        )
        slp_lbl = " / ".join(f"{sp['start_time']}–{sp['end_time']}" for sp in d_rec["sleep_spans"])
        s_row = series[i]
        if d_slp_spans and any(sp["source"] in ("health_segments", "health_window", "in_bed") for sp in d_slp_spans):
            d_slp_sum = review_day24.summarize_day_sleep(d_slp_spans, d)
            s_row["sleep_hours"] = d_slp_sum["eval_hours"]
            if d == on_d:
                day_sleep = d_slp_sum["eval_hours"]
                if d_slp_sum["is_in_bed"]:
                    sleep_ring_target = "按卧床记录 · 目标 7.5h"
                elif d_slp_sum["extends_only"] and d_slp_sum["tag"]:
                    sleep_ring_target = d_slp_sum["tag"]
        elif s_row["sleep_hours"] is None:
            inbed_d = _m_val(d, "in_bed")
            if inbed_d is not None and inbed_d > 0:
                s_row["sleep_completeness"] = "in_bed_only"
                if d == on_d:
                    day_sleep = None
                    selected_sleep_present = life_state_math.present_sleep({
                        "completeness": "in_bed_only",
                        "status": "in_bed_only",
                        "night_effective_hours": None,
                        "nap_hours": 0,
                        "unstaged_in_bed_hours": round(float(inbed_d), 2),
                        "honesty": "只有卧床，没有睡眠分期",
                    })
                    sleep_ring_target = selected_sleep_present["target_display"]
        if d_segs_sub:
            accounted = life_state_math.account_day_segments(d_segs_sub, d, tz)
            if accounted is not None:
                s_row["sleep_hours"] = accounted["series_hours"]
                s_row["sleep_completeness"] = (accounted.get("breakdown") or {}).get("completeness")
                if d == on_d:
                    day_sleep = accounted["scored_hours"]
                    selected_sleep_present = accounted
                    sleep_ring_target = accounted["target_display"]
        day_strips.append({
            "date": d.isoformat(),
            "label": s_row["label"],
            "weekday": s_row["weekday"],
            "is_today": d == today_d,
            "is_selected": d == on_d,
            "sleep_hours": s_row["sleep_hours"],
            "sleep_window": slp_lbl,
            "mac_deep_minutes": s_row["mac_deep_minutes"],
            "screen_total_minutes": s_row["screen_total_minutes"],
            "cells": d_rec["compact_cells"],
        })

    # 以整觉归属后的最终 series[i]["sleep_hours"] 同步回填 health_groups 里的睡眠卡片，保证上下两处睡眠口径完全一致
    for grp in health_groups:
        for card in grp.get("items") or []:
            if card.get("metric") in ("sleep", "sleep_hours"):
                synced_vals: list[float] = []
                for idx_pt, pt in enumerate(card.get("points") or []):
                    if idx_pt < len(series) and series[idx_pt].get("sleep_hours") is not None:
                        pt["value"] = round(float(series[idx_pt]["sleep_hours"]), 2)
                    if pt.get("value") is not None:
                        synced_vals.append(float(pt["value"]))
                if day_sleep is not None:
                    card["day_measured"] = True
                    card["day_value"] = round(float(day_sleep), 2)
                    card["day_display"] = _fmt_metric_num(day_sleep, card["metric"], card.get("unit") or "h")
                if synced_vals:
                    card["recorded_days"] = len(synced_vals)
                    card["avg_display"] = _fmt_metric_num(sum(synced_vals) / len(synced_vals), card["metric"], card.get("unit") or "h")
                    card["max_value"] = round(max(synced_vals), 2)
                    if len(synced_vals) >= 2:
                        card["range_display"] = f"{_fmt_metric_num(min(synced_vals), card['metric'], '')} – {_fmt_metric_num(max(synced_vals), card['metric'], card.get('unit') or 'h')}"

    # 圆环只按夜间有效睡眠给进度。残片和纯卧床留数字，不拿来拉低当天分数。
    if selected_sleep_present is not None:
        day_sleep = selected_sleep_present["scored_hours"]
        sleep_pct = int(selected_sleep_present["pct"]) if selected_sleep_present["measured"] else 0
        sleep_ring_measured = bool(selected_sleep_present["measured"])
        sleep_ring_value = str(selected_sleep_present["value_display"])
        sleep_ring_target = str(selected_sleep_present["target_display"])
        sleep_ring_breakdown = selected_sleep_present.get("breakdown")
    else:
        sleep_pct = min(100, int(round((day_sleep / domains.DAILY_SLEEP_TARGET_HOURS) * 100))) if day_sleep is not None else 0
        sleep_ring_measured = day_sleep is not None
        sleep_ring_value = f"{day_sleep:.1f}h" if day_sleep is not None else "未测"
        sleep_ring_breakdown = None
    m_pcts = (
        ([focus_pct] if mac_synced_day else [])
        + ([sleep_pct] if sleep_ring_measured else [])
        + ([walk_pct] if day_steps is not None else [])
    )
    score_pct = int(round(sum(m_pcts) / len(m_pcts))) if m_pcts else None
    rhythm_notes = []
    if mac_synced_day:
        rhythm_notes.append(f"Mac 深度专注 {focus_hours:.1f}h（总亮屏 {int(round(mac_total_min))}m）")
    if day_phone_usage:
        rhythm_notes.append(f"手机 {int(round(day_phone_usage['minutes']))}m")
    if day_sleep is not None:
        rhythm_notes.append(f"睡眠 {day_sleep:.1f}h")
    elif sleep_ring_target and sleep_ring_target != "目标 7.5h":
        rhythm_notes.append(sleep_ring_target)
    if day_steps is not None:
        rhythm_notes.append(f"步数 {int(round(day_steps)):,}")
    nijika_note = " · ".join(rhythm_notes) if rhythm_notes else "该日暂无屏幕或健康同步样本，点击下方趋势图可跳回有记录的日期。"

    return {
        "ok": True,
        "date": on_d.isoformat(),
        "weekday": _WEEKDAY_ZH[on_d.weekday()],
        "today": today_d.isoformat(),
        "is_today": on_d == today_d,
        "days": span,
        "window_start": win_start.isoformat(),
        "window_end": win_end.isoformat(),
        "ribbon_14d": ribbon_14d,
        "selected_day": {
            "score_pct": score_pct,
            "nijika_note": nijika_note,
            "rings": {
                "focus": {
                    "label": "深度专注",
                    "measured": mac_synced_day,
                    "pct": focus_pct,
                    "value_display": f"{focus_hours:.1f}h" if mac_synced_day else "未同步",
                    "target_display": f"目标 {domains.DAILY_DEEP_FOCUS_TARGET_HOURS:.1f}h",
                },
                "sleep": {
                    "label": "睡眠恢复",
                    "measured": sleep_ring_measured,
                    "pct": sleep_pct,
                    "value_display": sleep_ring_value,
                    "target_display": sleep_ring_target,
                    "breakdown": sleep_ring_breakdown,
                },
                "walk": {
                    "label": "日常步数",
                    "measured": day_steps is not None,
                    "pct": walk_pct,
                    "value_display": f"{int(round(day_steps)):,}" if day_steps is not None else "未测",
                    "target_display": f"目标 {domains.DAILY_STEPS_TARGET:,} 步",
                },
            },
            "vitals": [
                v
                for v in (
                    {"label": "静息心率", "value": f"{int(round(day_rhr))} bpm"} if day_rhr is not None else None,
                    {"label": "HRV", "value": f"{day_hrv:.0f} ms"} if day_hrv is not None else None,
                    {"label": "活动能量", "value": f"{int(round(day_kcal)):,} kcal"} if day_kcal is not None else None,
                    {"label": "步行距离", "value": f"{day_dist:.2f} km"} if day_dist is not None else None,
                    {"label": "耳机音量", "value": f"{day_hp_db:.0f} dB"} if day_hp_db is not None else None,
                )
                if v is not None
            ],
            "mac": {
                "synced": mac_synced_day,
                "total_minutes": int(round(mac_total_min)) if mac_synced_day else None,
                "deep_minutes": int(round(mac_deep_min)) if mac_synced_day else None,
                "hourly_spectrum": mac_spectrum,
                "top_apps": mac_top_apps,
            },
            "phone": {
                "synced": phone_day_synced,
                "synced_until": phone_horizon.isoformat() if phone_horizon else None,
                "unknown_from_hour": unknown_from_hour,
                "day_usage": day_phone_usage,
            },
            "places": day_places,
        },
        "history": {
            "days": span,
            "window_start": win_start.isoformat(),
            "window_end": win_end.isoformat(),
            "series": series,
            "day_strips": day_strips,
            "health_groups": health_groups,
        },
    }


