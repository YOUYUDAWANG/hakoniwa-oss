"""复盘自然日 24h（00:00 → 24:00）完整复原纯计算模块。

职责：
1. 只认真实睡眠记录（health_samples 分段真时刻、iPhone 卧床记录、显式 sleep_window 备注、或已入库的真实睡眠汇总），无记录时诚实显示未睡/通宵，绝不按心率或熄屏臆测；
2. 对跨过 00:00 午夜边界的连续整觉或连续工作生成首尾连贯标注（carry_prev / carry_next），既对齐自然日历又不断裂体感；
3. 生成 96 格（15 分钟粒度）全景胶片条数据与首尾相接的 8～14 段连续时间块账本。
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from . import domains, observatory

SLICE_MINUTES = 15
SLICE_COUNT = 96  # 24h * 4 = 96 个 15 分钟切片
_SLEEP_WIN_RE = re.compile(r"sleep_window:([^.|]+)\.\.([^.|]+)")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_ANON_STOP_RE = re.compile(r"^停留点\s*\d+$")
DELIV_NOISE_RE = re.compile(r"(?:复查超时|复查暂时没接上|稍后自动再试|复查失败|等待复查)")
_DELIV_NOISE_RE = DELIV_NOISE_RE
_HOME_LABELS = frozenset({"家", "家里", "家中", "住所", "回家", "Home", "home"})


def _parse_iso_dt(raw: str, tz: tzinfo) -> datetime | None:
    txt = (raw or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=tz)).astimezone(tz)


def parse_sleep_window_note(note: str, tz: tzinfo) -> tuple[datetime, datetime] | None:
    """解析备注里的 sleep_window:start..end，返回 (入睡时刻, 醒来时刻)。"""
    m = _SLEEP_WIN_RE.search(note or "")
    if not m:
        return None
    s_dt = _parse_iso_dt(m.group(1), tz)
    e_dt = _parse_iso_dt(m.group(2), tz)
    if not s_dt or not e_dt or e_dt <= s_dt:
        return None
    if (e_dt - s_dt) > timedelta(hours=18):
        return None
    return s_dt, e_dt


def clock_offset_minutes(hhmm: str) -> int | None:
    """将 HH:MM 转为自然日 00:00 起的分钟偏移 [0, 1440]。"""
    raw = (hhmm or "").strip()
    if raw == "24:00":
        return 1440
    m = _HHMM_RE.match(raw)
    if not m:
        return None
    mins = int(m.group(1)) * 60 + int(m.group(2))
    if mins < 0 or mins > 1440:
        return None
    return mins


def fmt_offset_hhmm(win_lo: datetime, offset_min: int) -> str:
    if offset_min >= 1440:
        return "24:00"
    dt = win_lo + timedelta(minutes=max(0, offset_min))
    return dt.strftime("%H:%M")


def fmt_duration_compact(minutes: int) -> str:
    m = max(1, int(round(minutes)))
    if m < 60:
        return f"{m}m"
    h, rem = divmod(m, 60)
    return f"{h}h {rem}m" if rem else f"{h}h"


def _merge_intervals(spans: list[tuple[datetime, datetime]], gap_tol: timedelta = timedelta(0)) -> list[tuple[datetime, datetime]]:
    valid = sorted(((a, b) for a, b in spans if b > a), key=lambda x: x[0])
    if not valid:
        return []
    merged: list[tuple[datetime, datetime]] = [valid[0]]
    for a, b in valid[1:]:
        pa, pb = merged[-1]
        if a <= pb + gap_tol:
            merged[-1] = (pa, max(pb, b))
        else:
            merged.append((a, b))
    return merged


def _find_quiet_windows(
    scan_lo: datetime,
    scan_hi: datetime,
    active_spans: list[tuple[datetime, datetime]],
    *,
    min_duration: timedelta,
) -> list[tuple[datetime, datetime]]:
    """在 [scan_lo, scan_hi) 中找出避开所有活跃段（容忍 <=10m 偶发抖动间隙合并）的连续静默窗口。"""
    if scan_hi <= scan_lo:
        return []
    busy = _merge_intervals(
        [(max(scan_lo, a), min(scan_hi, b)) for a, b in active_spans if b > scan_lo and a < scan_hi],
        gap_tol=timedelta(minutes=10),
    )
    quiet: list[tuple[datetime, datetime]] = []
    cur = scan_lo
    for a, b in busy:
        if a - cur >= min_duration:
            quiet.append((cur, a))
        cur = max(cur, b)
    if scan_hi - cur >= min_duration:
        quiet.append((cur, scan_hi))
    return quiet


def resolve_day_sleep_spans(
    *,
    win_lo: datetime,
    win_hi: datetime,
    now_loc: datetime,
    tz: tzinfo,
    sleep_hours: float | None,
    sleep_notes: list[str],
    next_sleep_notes: list[str] = (),
    prev_sleep_notes: list[str] = (),
    sample_segments: list[tuple[datetime, datetime, str]] = (),
    active_spans: list[tuple[datetime, datetime]] = (),
) -> list[dict[str, Any]]:
    """还原自然日 [win_lo, min(win_hi, now_loc))（00:00 → 24:00）内的真实睡眠时段。

    严格只认真实睡眠记录（不按心率或熄屏臆测睡眠）：
    1. health_samples 真实分段样本（睡眠阶段优先，其次 iPhone 卧床记录），自动合并 <=45m 翻身间隙并保留跨午夜整觉连贯标注；
    2. 备注里的显式 sleep_window:start..end（含前一日跨夜、当日与次日备注）；
    3. 历史仅存每日汇总小时数（无分段起止时刻）的真实记录，按晨间起床活跃时刻对齐定位。
    无任何真实睡眠记录时返回空列表，如实呈现通宵或未睡。
    """
    eff_hi = min(win_hi, now_loc)
    if eff_hi <= win_lo:
        return []

    raw_full_spans: list[tuple[datetime, datetime, float, str, str]] = []

    # 1a. health_samples 真实分段时间戳：统一调用 domains.merge_sleep_episodes（合并 <=60m 翻身间隙，算真实有效睡眠时长）
    episodes = domains.merge_sleep_episodes(list(sample_segments), tz, include_in_bed=True)
    for ep in episodes:
        raw_full_spans.append((ep["start"], ep["end"], float(ep["asleep_hours"]), str(ep["source"]), str(ep["label"])))

    # 1b. 显式睡眠起止备注（前一日、当日、次日）
    note_wins: list[tuple[datetime, datetime]] = []
    for nt in (*prev_sleep_notes, *sleep_notes, *next_sleep_notes):
        win = parse_sleep_window_note(nt, tz)
        if win:
            note_wins.append(win)
    for full_s, full_e in _merge_intervals(note_wins, gap_tol=timedelta(minutes=domains.SLEEP_GAP_TOL_MINUTES)):
        if not any(_overlap_minutes(full_s, full_e, x[0], x[1]) >= 20 for x in raw_full_spans):
            span_hrs = round((full_e - full_s).total_seconds() / 3600.0, 2)
            raw_full_spans.append((full_s, full_e, span_hrs, "health_window", "睡眠记录"))

    results: list[dict[str, Any]] = []
    on_d = win_lo.date()
    for full_s, full_e, asleep_hrs, src, lbl in raw_full_spans:
        s_dt, e_dt = max(win_lo, full_s), min(eff_hi, full_e)
        if e_dt - s_dt < timedelta(minutes=15):
            continue
        full_hrs = round(float(asleep_hrs), 1)
        carry_prev = f"承接前夜 {full_s.strftime('%H:%M')} · 整觉 {full_hrs}h" if full_s < win_lo - timedelta(minutes=5) else ""
        carry_next = f"延至次日 {full_e.strftime('%H:%M')} · 整觉 {full_hrs}h" if full_e > win_hi + timedelta(minutes=5) else ""
        extends_to_next = full_e > win_hi + timedelta(minutes=5)
        belongs_to_day = (not extends_to_next) and (full_e.date() == on_d or e_dt <= win_hi)
        results.append({
            "start": s_dt,
            "end": e_dt,
            "full_start": full_s,
            "full_end": full_e,
            "full_start_time": full_s.strftime("%H:%M"),
            "full_end_time": full_e.strftime("%H:%M"),
            "full_hours": full_hrs,
            "belongs_to_day": belongs_to_day,
            "extends_to_next": extends_to_next,
            "carry_prev": carry_prev,
            "carry_next": carry_next,
            "source": src,
            "label": lbl,
        })

    # 2. 历史纯汇总记录回退：仅当确实有已记录的 sleep_hours > 0 但没有任何分段时间戳时，对齐晨间静默窗定位
    if not results and sleep_hours is not None and sleep_hours > 0:
        dur = timedelta(hours=min(14.0, max(0.5, float(sleep_hours))))
        morn_scan_lo = win_lo - timedelta(hours=4)
        morn_scan_hi = min(eff_hi, win_lo + timedelta(hours=15))
        quiet_wins = _find_quiet_windows(
            morn_scan_lo, morn_scan_hi, list(active_spans), min_duration=timedelta(hours=1, minutes=30)
        )
        cands = [w for w in quiet_wins if w[1] > win_lo + timedelta(minutes=25) and w[0] <= win_lo + timedelta(hours=11)]
        best_q = max(cands, key=lambda w: (w[1] - max(w[0], win_lo))) if cands else None
        if best_q is not None:
            q_lo, q_hi = best_q
            if abs((q_hi - eff_hi).total_seconds()) < 300 and eff_hi < win_lo + timedelta(hours=11):
                est_lo = max(q_lo, win_lo)
                est_hi = min(eff_hi, est_lo + dur)
            else:
                est_hi = q_hi
                est_lo = max(q_lo, est_hi - dur)
            s_dt, e_dt = max(win_lo, est_lo), min(eff_hi, est_hi)
            if e_dt - s_dt >= timedelta(minutes=20):
                carry_prev = f"承接前夜 {est_lo.strftime('%H:%M')} · 共 {round(float(sleep_hours), 1)}h" if est_lo < win_lo - timedelta(minutes=5) else ""
                results.append({
                    "start": s_dt,
                    "end": e_dt,
                    "full_start": est_lo,
                    "full_end": est_hi,
                    "full_start_time": est_lo.strftime("%H:%M"),
                    "full_end_time": est_hi.strftime("%H:%M"),
                    "full_hours": round(float(sleep_hours), 1),
                    "belongs_to_day": True,
                    "extends_to_next": False,
                    "carry_prev": carry_prev,
                    "carry_next": "",
                    "source": "health_aligned",
                    "label": "睡眠 · 按起床活动对齐",
                })
        else:
            e_dt = min(eff_hi, win_lo + min(dur, timedelta(hours=8)))
            if e_dt - win_lo >= timedelta(minutes=30) and not any(a < e_dt and b > win_lo for a, b in active_spans):
                results.append({
                    "start": win_lo,
                    "end": e_dt,
                    "full_start": win_lo,
                    "full_end": e_dt,
                    "full_start_time": win_lo.strftime("%H:%M"),
                    "full_end_time": e_dt.strftime("%H:%M"),
                    "full_hours": round(float(sleep_hours), 1),
                    "belongs_to_day": True,
                    "extends_to_next": False,
                    "carry_prev": "",
                    "carry_next": "",
                    "source": "health_estimate",
                    "label": "睡眠 · 已记汇总时长",
                })

    # 去重合并重叠睡眠段
    results.sort(key=lambda x: x["start"])
    merged_out: list[dict[str, Any]] = []
    for item in results:
        s_dt, e_dt = item["start"], item["end"]
        end_lbl = "24:00" if e_dt >= win_hi else e_dt.strftime("%H:%M")
        same_source = merged_out and merged_out[-1].get("source") == item.get("source")
        if same_source and s_dt <= merged_out[-1]["end"] + timedelta(minutes=15):
            prev = merged_out[-1]
            prev["end"] = max(prev["end"], e_dt)
            prev["minutes"] = int(round((prev["end"] - prev["start"]).total_seconds() / 60.0))
            prev["hours"] = round(prev["minutes"] / 60.0, 1)
            prev["end_time"] = "24:00" if prev["end"] >= win_hi else prev["end"].strftime("%H:%M")
            prev["full_hours"] = round(max(float(prev["full_hours"]), float(item["full_hours"])), 1)
            prev["belongs_to_day"] = bool(prev.get("belongs_to_day") or item.get("belongs_to_day"))
            prev["extends_to_next"] = bool(prev.get("extends_to_next") or item.get("extends_to_next"))
            if item["carry_next"]:
                prev["carry_next"] = item["carry_next"]
        else:
            mins = int(round((e_dt - s_dt).total_seconds() / 60.0))
            merged_out.append({
                "start": s_dt,
                "end": e_dt,
                "start_time": s_dt.strftime("%H:%M"),
                "end_time": end_lbl,
                "minutes": mins,
                "hours": round(mins / 60.0, 1),
                "full_start_time": item.get("full_start_time") or s_dt.strftime("%H:%M"),
                "full_end_time": item.get("full_end_time") or end_lbl,
                "full_hours": item["full_hours"],
                "belongs_to_day": bool(item.get("belongs_to_day", True)),
                "extends_to_next": bool(item.get("extends_to_next", False)),
                "carry_prev": item["carry_prev"],
                "carry_next": item["carry_next"],
                "source": item["source"],
                "label": item["label"],
            })
    return merged_out


def summarize_day_sleep(sleep_spans: list[dict[str, Any]], on_d: date | None = None) -> dict[str, Any]:
    """根据自然日睡眠段计算「睡眠评估口径」（供 KPI、导师点评、身心节律共用）。

    物理 24h 时间轴继续忠实画 00:00–24:00 切片；但判断是否睡眠不足、画睡眠圆环与趋势折线时，
    一律使用「归属当日醒来的完整整觉时长（full_hours）」，绝不拿跨午夜腰斩后的半截时长触发缺觉警报。
    若当日未醒来、仅晚间早睡并延续至次日（extends_only），返回 eval_hours=None 并给出清楚说明。
    """
    del on_d
    if not sleep_spans:
        return {
            "eval_hours": None,
            "window_hours": None,
            "primary_full_hours": None,
            "extends_only": False,
            "is_in_bed": False,
            "tag": "",
            "mentor_note": "",
            "extends_label": "",
        }
    window_hours = round(sum(int(sp.get("minutes") or 0) for sp in sleep_spans) / 60.0, 1)
    is_in_bed = all(sp.get("source") == "in_bed" for sp in sleep_spans)
    belong = [sp for sp in sleep_spans if sp.get("belongs_to_day", True) and not sp.get("extends_to_next", False)]
    extending = [sp for sp in sleep_spans if sp.get("extends_to_next", False)]

    if belong:
        eval_hours = round(sum(float(sp.get("full_hours") or sp.get("hours") or 0.0) for sp in belong), 1)
        primary = max(belong, key=lambda sp: float(sp.get("full_hours") or sp.get("hours") or 0.0))
        tag_parts: list[str] = []
        if is_in_bed:
            tag_parts.append("按卧床记录")
        if primary.get("carry_prev"):
            tag_parts.append(f"前夜 {primary.get('full_start_time', '')} 入睡 · {primary.get('full_end_time', primary.get('end_time', ''))} 醒")
        elif primary.get("full_start_time") and primary.get("full_end_time"):
            tag_parts.append(f"{primary['full_start_time']}–{primary['full_end_time']}")
        if extending:
            ext = extending[-1]
            tag_parts.append(f"当晚 {ext.get('start_time', '')} 已入睡")
        return {
            "eval_hours": eval_hours,
            "window_hours": window_hours,
            "primary_full_hours": round(float(primary.get("full_hours") or eval_hours), 1),
            "extends_only": False,
            "is_in_bed": is_in_bed,
            "tag": " · ".join(p for p in tag_parts if p),
            "mentor_note": "",
            "extends_label": "",
        }

    # 当日仅有晚间早睡延续到次日醒来（如 19:48 入睡到次日 05:08，整觉 9.2h）
    ext = max(extending or sleep_spans, key=lambda sp: float(sp.get("full_hours") or sp.get("hours") or 0.0))
    full_h = round(float(ext.get("full_hours") or ext.get("hours") or window_hours), 1)
    st_t = str(ext.get("full_start_time") or ext.get("start_time") or "")
    et_t = str(ext.get("full_end_time") or "")
    tag = f"{st_t} 入睡 · 延至次日 {et_t}（整觉 {full_h:.1f}h）" if (st_t and et_t) else str(ext.get("carry_next") or f"延至次日 · 整觉 {full_h:.1f}h")
    if is_in_bed:
        tag = f"按卧床记录 · {tag}"
    return {
        "eval_hours": None,
        "window_hours": window_hours,
        "primary_full_hours": full_h,
        "extends_only": True,
        "is_in_bed": is_in_bed,
        "tag": tag,
        "mentor_note": f"当晚 {st_t} 提前入睡并睡至次日 {et_t}（整觉 {full_h:.1f} 小时）" if (st_t and et_t) else f"当晚提前入睡至次日（整觉 {full_h:.1f} 小时）",
        "extends_label": f"{st_t} 早睡" if st_t else f"整觉 {full_h:.1f}h",
    }


def _overlap_minutes(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    lo = max(a0, b0)
    hi = min(a1, b1)
    return max(0.0, (hi - lo).total_seconds() / 60.0) if hi > lo else 0.0


def _top_app_label(apps: dict[str, float], limit: int = 2) -> str:
    items = [(k, v) for k, v in sorted(apps.items(), key=lambda kv: -kv[1]) if k and v >= 1.0]
    return " · ".join(f"{k} {int(round(v))}m" for k, v in items[:limit])


def build_day_24h_reconstruction(
    *,
    win_lo: datetime,
    win_hi: datetime,
    now_loc: datetime,
    sleep_spans: list[dict[str, Any]],
    mac_slot_min: dict[int, float],
    mac_slot_apps: dict[int, dict[str, float]],
    mac_synced: bool,
    phone_slot_min: dict[int, float],
    phone_slot_app: dict[int, str],
    phone_slot_live: dict[int, bool],
    phone_live_spans: list[tuple[str, datetime, datetime]],
    phone_horizon: datetime | None,
    places: list[dict[str, Any]],
    footprints: dict[str, Any] | None,
    sessions: list[dict[str, Any]],
    events: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    talk_lines: list[dict[str, Any]],
    tx_items: list[dict[str, Any]],
    timed_spends: list[dict[str, Any]] = (),
    resting_hr: int | None = None,
    prev_active_since: str = "",
    next_active_until: str = "",
    computer_detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成 96 格 15m 双屏全景条数据、24 格跨日浓缩条与 8～14 段连续时间块账本。"""
    eff_hi = min(win_hi, now_loc)

    # 1. 整理空间停留与移动段（优先使用 GPS stops/segments 的精细起止，补充 place_visits）
    stop_spans: list[dict[str, Any]] = []
    for st in (footprints or {}).get("stops") or []:
        s_off = clock_offset_minutes(str(st.get("start_time") or ""))
        e_off = clock_offset_minutes(str(st.get("end_time") or ""))
        if s_off is None:
            continue
        if e_off is None or e_off <= s_off:
            e_off = min(1440, s_off + max(15, int(st.get("duration_minutes") or 30)))
        nm = str(st.get("name") or "").strip()
        if nm:
            stop_spans.append({
                "s_dt": win_lo + timedelta(minutes=s_off),
                "e_dt": win_lo + timedelta(minutes=min(1440, e_off)),
                "label": nm,
                "area": str(st.get("area") or "").strip(),
            })
    for pl in places:
        s_off = clock_offset_minutes(str(pl.get("start_time") or ""))
        e_off = clock_offset_minutes(str(pl.get("end_time") or ""))
        if s_off is None:
            continue
        if e_off is None or e_off <= s_off:
            e_off = min(1440, s_off + 45)
        s_dt = win_lo + timedelta(minutes=s_off)
        e_dt = win_lo + timedelta(minutes=min(1440, e_dt_min := e_off))
        del e_dt_min
        if any(_overlap_minutes(s_dt, e_dt, x["s_dt"], x["e_dt"]) >= 10 for x in stop_spans):
            continue
        nm = str(pl.get("label") or "").strip()
        if nm:
            stop_spans.append({
                "s_dt": s_dt,
                "e_dt": e_dt,
                "label": nm,
                "area": str(pl.get("area") or "").strip(),
            })
    stop_spans.sort(key=lambda x: x["s_dt"])

    move_spans: list[dict[str, Any]] = []
    for seg in (footprints or {}).get("segments") or []:
        if seg.get("is_gap"):
            continue
        s_off = clock_offset_minutes(str(seg.get("start_time") or ""))
        e_off = clock_offset_minutes(str(seg.get("end_time") or ""))
        if s_off is None or e_off is None or e_off <= s_off:
            continue
        s_dt = win_lo + timedelta(minutes=s_off)
        e_dt = win_lo + timedelta(minutes=min(1440, e_off))
        if (e_dt - s_dt) >= timedelta(minutes=5):
            move_spans.append({
                "s_dt": s_dt,
                "e_dt": e_dt,
                "mode": str(seg.get("mode") or "walking"),
                "mode_label": str(seg.get("mode_label") or "移动"),
                "distance_m": float(seg.get("distance_m") or 0.0),
            })

    # 2. 计算 96 个 15 分钟切片的 Mac / 手机分摊（扣除同小时内的明确睡眠分片，使唤醒点不毛刺，且整小时加总不变）
    hour_awake_quarters: dict[int, list[int]] = {h: [] for h in range(24)}
    q_sleep_hit: list[dict[str, Any] | None] = [None] * SLICE_COUNT
    for q in range(SLICE_COUNT):
        q0 = win_lo + timedelta(minutes=q * SLICE_MINUTES)
        q1 = q0 + timedelta(minutes=SLICE_MINUTES)
        if q0 >= eff_hi:
            continue
        sh = next((sp for sp in sleep_spans if _overlap_minutes(q0, q1, sp["start"], sp["end"]) >= 8.0), None)
        q_sleep_hit[q] = sh
        if sh is None:
            hour_awake_quarters[q // 4].append(q)

    # 手机实时路精细分摊：若某小时是实时路且有 live_spans，按真实分钟重叠分配
    live_q_min: dict[int, float] = {}
    live_q_app: dict[int, dict[str, float]] = {}
    for app, ls, le in phone_live_spans:
        for q in range(SLICE_COUNT):
            q0 = win_lo + timedelta(minutes=q * SLICE_MINUTES)
            q1 = q0 + timedelta(minutes=SLICE_MINUTES)
            ov = _overlap_minutes(q0, q1, ls, le)
            if ov > 0:
                live_q_min[q] = min(15.0, live_q_min.get(q, 0.0) + ov)
                live_q_app.setdefault(q, {})[app] = live_q_app.get(q, {}).get(app, 0.0) + ov

    segments: list[dict[str, Any]] = []
    for q in range(SLICE_COUNT):
        q0 = win_lo + timedelta(minutes=q * SLICE_MINUTES)
        q1 = q0 + timedelta(minutes=SLICE_MINUTES)
        h_slot = q // 4
        st_lbl = q0.strftime("%H:%M")
        et_lbl = q1.strftime("%H:%M")
        is_future = q0 >= eff_hi

        if is_future:
            segments.append({
                "idx": q, "start_time": st_lbl, "end_time": et_lbl,
                "track": "future", "future": True,
                "mac_minutes": 0.0, "mac_pct": 0, "mac_kind": "rest", "mac_app": "",
                "phone_minutes": 0.0, "phone_pct": 0, "phone_app": "", "phone_live": False,
                "place": "", "tooltip": f"{st_lbl}–{et_lbl} · 未到",
            })
            continue

        awake_qs = hour_awake_quarters[h_slot]
        denom = max(1, len(awake_qs))
        in_awake = q in awake_qs

        # Mac 15m 分摊（已确认为睡眠的分片不再平摊同小时或夜间无人值守后台窗口分钟数）
        h_mac_total = mac_slot_min.get(h_slot, 0.0)
        q_mac = round(min(15.0, h_mac_total / denom), 1) if (in_awake and h_mac_total > 0) else 0.0
        h_apps = mac_slot_apps.get(h_slot) or {}
        top_mac = max(h_apps.items(), key=lambda kv: kv[1])[0] if (h_apps and q_mac > 0) else ""
        mac_kind = observatory.classify_app(top_mac) if top_mac else ("general" if q_mac > 0 else "rest")

        # 手机 15m 分摊
        is_live_hr = bool(phone_slot_live.get(h_slot))
        if is_live_hr and any((h_slot * 4 + i) in live_q_min for i in range(4)):
            q_phone = round(live_q_min.get(q, 0.0), 1)
            q_p_apps = live_q_app.get(q) or {}
            top_phone = max(q_p_apps.items(), key=lambda kv: kv[1])[0] if q_p_apps else phone_slot_app.get(h_slot, "")
        else:
            h_ph_total = phone_slot_min.get(h_slot, 0.0)
            q_phone = round(min(15.0, h_ph_total / denom), 1) if (in_awake and h_ph_total > 0) else 0.0
            top_phone = phone_slot_app.get(h_slot, "") if q_phone > 0 else ""

        stop_hit = next((sp for sp in stop_spans if _overlap_minutes(q0, q1, sp["s_dt"], sp["e_dt"]) >= 5.0), None)
        move_hit = None if stop_hit else next((mv for mv in move_spans if _overlap_minutes(q0, q1, mv["s_dt"], mv["e_dt"]) >= 4.0), None)
        sess_hit = next((
            s for s in sessions
            if (s_o := clock_offset_minutes(str(s.get("start_time") or ""))) is not None
            and _overlap_minutes(
                q0, q1,
                win_lo + timedelta(minutes=s_o),
                win_lo + timedelta(minutes=min(1440, s_o + max(10, int(s.get("duration_minutes") or 15)))),
            ) >= 3.0
        ), None)

        ph_unsynced = phone_horizon is None or q0 >= phone_horizon
        is_unsynced = (
            q_sleep_hit[q] is None and q_mac <= 0 and q_phone <= 0
            and stop_hit is None and move_hit is None and sess_hit is None
            and (not mac_synced or ph_unsynced)
        )

        phone_pending = bool(ph_unsynced and mac_synced and q_phone < 0.5 and q_sleep_hit[q] is None)
        is_substantive_sess = bool(sess_hit and sess_hit.get("session_kind") == "substantive")

        if q_sleep_hit[q] is not None and q_mac < 3.0 and q_phone < 3.0:
            track = "sleep"
        elif move_hit is not None and q_mac < 5.0:
            track = "transit"
        elif stop_hit is not None and q_mac < 6.0:
            track = "place"
        elif mac_kind in ("deep_code", "reading") and q_mac >= 2.0 and q_mac >= q_phone * 0.7:
            track = "mac_deep"
        elif q_mac >= 1.8 and q_mac >= q_phone:
            track = "mac_light"
        elif is_substantive_sess and q_phone < 6.0:
            track = "place" if stop_hit else "rest"
        elif q_phone >= 1.5:
            track = "phone"
        elif stop_hit is not None:
            track = "place"
        elif is_unsynced:
            track = "unsynced"
        else:
            track = "rest"

        place_lbl = stop_hit["label"] if stop_hit else (move_hit["mode_label"] if move_hit else "")
        tips = [f"{st_lbl}–{et_lbl}"]
        if track == "sleep" and q_sleep_hit[q]:
            tips.append(q_sleep_hit[q]["label"])
        if stop_hit:
            tips.append(f"在 {stop_hit['label']}")
        elif move_hit:
            tips.append(move_hit["mode_label"])
        if q_mac >= 0.5:
            tips.append(f"Mac {top_mac + ' ' if top_mac else ''}{int(round(q_mac))}m")
        if q_phone >= 0.5:
            tips.append(f"手机 {top_phone + ' ' if top_phone else ''}{int(round(q_phone))}m")
        elif phone_pending:
            tips.append("手机待续传")
        if sess_hit:
            tips.append(f"录音：{sess_hit.get('title') or '对话'}")
        if track == "unsynced":
            tips.append("设备记录待同步")

        segments.append({
            "idx": q,
            "start_time": st_lbl,
            "end_time": et_lbl,
            "track": track,
            "future": False,
            "mac_minutes": q_mac,
            "mac_pct": min(100, int(round((q_mac / 15.0) * 100))) if q_mac >= 0.8 else 0,
            "mac_kind": mac_kind,
            "mac_app": top_mac,
            "phone_minutes": q_phone,
            "phone_pct": min(100, int(round((q_phone / 15.0) * 100))) if q_phone >= 0.8 else 0,
            "phone_app": top_phone,
            "phone_live": is_live_hr,
            "phone_pending": phone_pending,
            "place": place_lbl,
            "sleep_label": q_sleep_hit[q]["label"] if q_sleep_hit[q] else "",
            "tooltip": " · ".join(tips),
        })

    # 3. 底沿连续驻留/移动锚点条（百分比坐标，供全景胶片条底轨绘制）
    place_spans_out: list[dict[str, Any]] = []
    for sp in stop_spans:
        s_pct = max(0.0, min(100.0, ((sp["s_dt"] - win_lo).total_seconds() / 86400.0) * 100.0))
        e_pct = max(s_pct, min(100.0, ((sp["e_dt"] - win_lo).total_seconds() / 86400.0) * 100.0))
        if e_pct - s_pct >= 0.8:
            place_spans_out.append({
                "kind": "place",
                "label": sp["label"],
                "start_time": sp["s_dt"].strftime("%H:%M"),
                "end_time": sp["e_dt"].strftime("%H:%M"),
                "offset_pct": round(s_pct, 2),
                "span_pct": round(max(1.2, e_pct - s_pct), 2),
            })

    # 4. 24 格浓缩状态条（供跨天 24h 作息矩阵与旧 slots 兼容）
    compact_cells: list[dict[str, Any]] = []
    for h in range(24):
        qs = segments[h * 4:(h + 1) * 4]
        h_dt = win_lo + timedelta(hours=h)
        h_lbl = f"{h_dt.hour:02d}:00"
        if all(x["future"] for x in qs):
            c_track = "future"
        else:
            counts: dict[str, float] = {}
            for x in qs:
                if x["future"]:
                    continue
                t = x["track"]
                w = 1.35 if t in ("sleep", "mac_deep", "place", "transit") else 1.0
                counts[t] = counts.get(t, 0.0) + w
            c_track = max(counts.items(), key=lambda kv: kv[1])[0] if counts else "rest"
        m_sum = round(sum(x["mac_minutes"] for x in qs), 1)
        p_sum = round(sum(x["phone_minutes"] for x in qs), 1)
        pl_lbl = next((x["place"] for x in qs if x["place"]), "")
        compact_cells.append({
            "slot": h,
            "hour": h_dt.hour,
            "hour_label": h_lbl,
            "track": c_track,
            "future": c_track == "future",
            "mac_minutes": m_sum,
            "phone_minutes": p_sum,
            "place": pl_lbl,
        })

    # 5. 合成为首尾相接的 8～14 段连续时间块账本
    past_segs = [s for s in segments if not s["future"]]
    day_blocks = _synthesize_day_blocks(
        win_lo=win_lo,
        past_segs=past_segs,
        sleep_spans=sleep_spans,
        mac_slot_apps=mac_slot_apps,
        sessions=sessions,
        events=events,
        deliverables=deliverables,
        talk_lines=talk_lines,
        timed_spends=list(timed_spends),
        resting_hr=resting_hr,
        prev_active_since=prev_active_since,
        next_active_until=next_active_until,
        computer_detail=computer_detail,
    )

    return {
        "segments": segments,
        "place_spans": place_spans_out,
        "sleep_spans": [
            {
                "start_time": sp["start_time"],
                "end_time": sp["end_time"],
                "minutes": sp["minutes"],
                "hours": sp["hours"],
                "full_hours": sp.get("full_hours", sp["hours"]),
                "carry_prev": sp.get("carry_prev", ""),
                "carry_next": sp.get("carry_next", ""),
                "source": sp["source"],
                "label": sp["label"],
            }
            for sp in sleep_spans
        ],
        "compact_cells": compact_cells,
        "day_blocks": day_blocks,
    }


def _group_key_of_seg(seg: dict[str, Any]) -> tuple[str, str]:
    tr = seg["track"]
    if tr == "sleep":
        return ("sleep", "")
    if tr == "place":
        return ("place", seg["place"] or "外出停留")
    if tr == "transit":
        return ("transit", "")
    if tr == "mac_deep":
        return ("mac_deep", "")
    if tr in ("mac_light", "phone"):
        return ("screen", "")
    if tr == "unsynced":
        return ("unsynced", "")
    return ("rest", "")


def _synthesize_day_blocks(
    *,
    win_lo: datetime,
    past_segs: list[dict[str, Any]],
    sleep_spans: list[dict[str, Any]],
    mac_slot_apps: dict[int, dict[str, float]],
    sessions: list[dict[str, Any]],
    events: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    talk_lines: list[dict[str, Any]],
    timed_spends: list[dict[str, Any]] = (),
    resting_hr: int | None,
    prev_active_since: str = "",
    next_active_until: str = "",
    computer_detail: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """将 15m 连续切片按真实活动自然聚合成连续时间块，并把离散事件作为伴随项内嵌进去。"""
    runs: list[dict[str, Any]] = []
    for seg in past_segs:
        gk, gl = _group_key_of_seg(seg)
        q_start = seg["idx"] * SLICE_MINUTES
        q_end = q_start + SLICE_MINUTES
        if runs and runs[-1]["g_kind"] == gk and runs[-1]["g_label"] == gl and runs[-1]["end_off"] == q_start:
            runs[-1]["end_off"] = q_end
            runs[-1]["segs"].append(seg)
        else:
            runs.append({
                "g_kind": gk,
                "g_label": gl,
                "start_off": q_start,
                "end_off": q_end,
                "segs": [seg],
            })

    # 平滑 <= 30 分钟的短暂 rest 间隙，避免喝水/起身把连续工作或驻留劈碎
    smoothed: list[dict[str, Any]] = []
    i = 0
    while i < len(runs):
        cur = runs[i]
        dur = cur["end_off"] - cur["start_off"]
        if cur["g_kind"] == "rest" and dur <= 30:
            if smoothed and i + 1 < len(runs) and smoothed[-1]["g_kind"] == runs[i + 1]["g_kind"] and smoothed[-1]["g_label"] == runs[i + 1]["g_label"]:
                nxt = runs[i + 1]
                smoothed[-1]["end_off"] = nxt["end_off"]
                smoothed[-1]["segs"].extend(cur["segs"] + nxt["segs"])
                i += 2
                continue
            if smoothed and smoothed[-1]["g_kind"] not in ("sleep", "unsynced"):
                smoothed[-1]["end_off"] = cur["end_off"]
                smoothed[-1]["segs"].extend(cur["segs"])
                i += 1
                continue
            if i + 1 < len(runs) and runs[i + 1]["g_kind"] not in ("sleep", "unsynced"):
                runs[i + 1]["start_off"] = cur["start_off"]
                runs[i + 1]["segs"] = cur["segs"] + runs[i + 1]["segs"]
                i += 1
                continue
        if smoothed and smoothed[-1]["g_kind"] == cur["g_kind"] and smoothed[-1]["g_label"] == cur["g_label"]:
            smoothed[-1]["end_off"] = cur["end_off"]
            smoothed[-1]["segs"].extend(cur["segs"])
        else:
            smoothed.append(cur)
        i += 1

    # 2026-11-23 解绑：不再强压段数到 8–14 块而吞噬真实的短暂外出或桌面工作段
    return _attach_companions_and_format(
        win_lo=win_lo,
        runs=smoothed,
        sleep_spans=sleep_spans,
        mac_slot_apps=mac_slot_apps,
        sessions=sessions,
        events=events,
        deliverables=deliverables,
        talk_lines=talk_lines,
        timed_spends=list(timed_spends),
        resting_hr=resting_hr,
        prev_active_since=prev_active_since,
        next_active_until=next_active_until,
        computer_detail=computer_detail,
    )


def _attach_companions_and_format(
    *,
    win_lo: datetime,
    runs: list[dict[str, Any]],
    sleep_spans: list[dict[str, Any]],
    mac_slot_apps: dict[int, dict[str, float]],
    sessions: list[dict[str, Any]],
    events: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    talk_lines: list[dict[str, Any]],
    timed_spends: list[dict[str, Any]] = (),
    resting_hr: int | None,
    prev_active_since: str = "",
    next_active_until: str = "",
    computer_detail: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """将录音、日程、上线交付与对话簇装入对应的连续时间块，输出前端可直接渲染的 day_blocks。"""
    for idx, r in enumerate(runs):
        r["companions"] = []
        r["_idx"] = idx

    def _find_run_for_offset(off: int | None) -> dict[str, Any] | None:
        if off is None or not runs:
            return None
        for r in runs:
            if r["start_off"] <= off < r["end_off"]:
                return r
        # 若略微越界（如贴在边界上），找最近且不超过 20m 的块
        best = min(runs, key=lambda r: min(abs(off - r["start_off"]), abs(off - r["end_off"])))
        dist = min(abs(off - best["start_off"]), abs(off - best["end_off"]))
        return best if dist <= 20 else None

    upcoming_blocks: list[dict[str, Any]] = []
    all_day_notes: list[str] = []

    # 1. 日程安排
    for ev in events:
        title = str(ev.get("title") or "日程安排").strip()
        if ev.get("all_day"):
            all_day_notes.append(title)
            continue
        st = str(ev.get("start_time") or "")
        et = str(ev.get("end_time") or "")
        off = clock_offset_minutes(st)
        loc = str(ev.get("location") or "").strip()
        target = _find_run_for_offset(off)
        comp = {
            "kind": "event",
            "time": f"{st}–{et}" if (st and et) else st,
            "badge": "日程",
            "title": title,
            "sub": loc,
        }
        if target is not None:
            target["companions"].append(comp)
        elif st:
            upcoming_blocks.append({
                "start_time": st,
                "end_time": et,
                "duration_minutes": max(0, (clock_offset_minutes(et) or off or 0) - (off or 0)) if et else 0,
                "duration_label": "待进行",
                "kind": "event",
                "badge": "计划日程",
                "title": title,
                "sub": loc,
                "companions": [],
            })

    # 2. 录音对话（携带 session_id 直跳原话）
    for s in sessions:
        st = str(s.get("start_time") or "")
        et = str(s.get("end_time") or "")
        off = clock_offset_minutes(st)
        sub_parts = [f"{int(s.get('duration_minutes') or 0)}m"]
        if s.get("promise_count"):
            sub_parts.append(f"{s['promise_count']} 项约定")
        sum_txt = str(s.get("summary") or "").strip()
        if not sum_txt and s.get("lead_conclusion") and s.get("analysis_source") == "llm_verified":
            sum_txt = str(s["lead_conclusion"]).strip()
        if sum_txt:
            sub_parts.append(sum_txt[:56])
        comp = {
            "kind": "session",
            "time": f"{st}–{et}" if (st and et) else st,
            "badge": "★ 重点录音" if s.get("flagged") else "录音对话",
            "title": str(s.get("title") or "对话记录"),
            "sub": " · ".join(sub_parts),
            "session_id": int(s["id"]),
            "flagged": bool(s.get("flagged")),
        }
        target = _find_run_for_offset(off)
        if target is not None:
            target["companions"].append(comp)

    # 3. 已上线的代码交付（过滤复查超时等运维过程状态）
    for dv in deliverables:
        if dv.get("state") not in ("deployed", "verified"):
            continue
        dv_title = str(dv.get("title") or "").strip()
        if not dv_title or _DELIV_NOISE_RE.search(dv_title):
            continue
        tm = str(dv.get("updated_time") or "")
        off = clock_offset_minutes(tm) if tm else None
        comp = {
            "kind": "deliverable",
            "time": tm,
            "badge": f"{dv.get('project') or '箱庭'}上线",
            "title": dv_title,
            "sub": "",
            "deliverable_id": int(dv["id"]),
        }
        # 找不到明确时刻的交付只挂最后一个非睡眠块，绝不塞进「当晚入睡」
        target = _find_run_for_offset(off) or next((r for r in reversed(runs) if r["g_kind"] != "sleep"), None)
        if target is not None:
            target["companions"].append(comp)

    # 3a. 本机 Git 提交（挂入对应时间块作为细粒度开发产出伴随项；兼容 git_commits 与 commits 键名）
    git_commits = (computer_detail or {}).get("git_commits") or (computer_detail or {}).get("commits") or []
    for gc in git_commits:
        if not isinstance(gc, dict):
            continue
        at_raw = str(gc.get("at") or "")
        tm = ""
        off: int | None = None
        if at_raw:
            try:
                gdt = datetime.fromisoformat(at_raw.replace("Z", "+00:00")).astimezone(win_lo.tzinfo)
                tm = gdt.strftime("%H:%M")
                off = int((gdt - win_lo).total_seconds() // 60)
                if not (0 <= off < 1440):
                    off = None
            except ValueError:
                off = None
        target = _find_run_for_offset(off)
        if target is not None and target["g_kind"] != "sleep":
            repo = str(gc.get("repo") or "repo")[:24]
            subj = str(gc.get("subject") or "")[:80]
            target["companions"].append({
                "kind": "git",
                "time": tm,
                "badge": f"提交 · {repo}",
                "title": subj or "代码提交",
                "sub": str(gc.get("sha") or "")[:8],
            })

    # 3b. 带精确时间戳的刷卡/消费锚点
    for sp in timed_spends[:10]:
        tm = str(sp.get("time") or "")
        off = clock_offset_minutes(tm)
        target = _find_run_for_offset(off)
        if target is not None:
            target["companions"].append({
                "kind": "spend",
                "time": tm,
                "badge": str(sp.get("badge") or "消费"),
                "title": str(sp.get("title") or "支付记录"),
                "sub": str(sp.get("amount_text") or ""),
            })

    # 4. 聊天原话簇（<=35 分钟合并）
    talk_clusters: list[dict[str, Any]] = []
    for ln in talk_lines:
        at = str(ln.get("at") or "")
        off = clock_offset_minutes(at)
        if off is None:
            continue
        where = str(ln.get("where") or "对话")
        txt = str(ln.get("text") or "").strip()
        if not txt:
            continue
        if talk_clusters and off - talk_clusters[-1]["last_off"] <= 35 and talk_clusters[-1]["where"] == where:
            talk_clusters[-1]["last_off"] = off
            talk_clusters[-1]["end_time"] = at
            talk_clusters[-1]["count"] += 1
        else:
            talk_clusters.append({
                "start_off": off,
                "last_off": off,
                "time": at,
                "end_time": "",
                "where": where,
                "count": 1,
                "sample": txt[:68],
            })
    for cl in talk_clusters:
        target = _find_run_for_offset(cl["start_off"])
        if target is not None:
            target["companions"].append({
                "kind": "talk",
                "time": cl["time"],
                "badge": f"{cl['where']} · {cl['count']} 条" if cl["count"] > 1 else cl["where"],
                "title": cl["sample"],
                "sub": "",
            })

    # 5. 格式化每个连续时间块
    out: list[dict[str, Any]] = []
    if all_day_notes:
        out.append({
            "start_time": "全天",
            "end_time": "",
            "duration_minutes": 0,
            "duration_label": "全天",
            "kind": "event",
            "badge": "全天日程",
            "title": " · ".join(all_day_notes[:3]),
            "sub": "",
            "companions": [],
        })

    for r in runs:
        st_lbl = fmt_offset_hhmm(win_lo, r["start_off"])
        et_lbl = fmt_offset_hhmm(win_lo, r["end_off"])
        dur_min = max(15, r["end_off"] - r["start_off"])
        dur_lbl = fmt_duration_compact(dur_min)
        gk = r["g_kind"]
        segs = r["segs"]

        mac_m = round(sum(s["mac_minutes"] for s in segs), 1)
        ph_m = round(sum(s["phone_minutes"] for s in segs), 1)

        # 统计该块内的桌面与手机主要应用
        app_bag: dict[str, float] = {}
        best_h_slot: int | None = None
        best_h_min = 0.0
        touched_hours = sorted({s["idx"] // 4 for s in segs})
        for hs in touched_hours:
            h_m = sum(s["mac_minutes"] for s in segs if s["idx"] // 4 == hs)
            if h_m <= 0:
                continue
            if h_m > best_h_min:
                best_h_min = h_m
                best_h_slot = hs
            h_apps = mac_slot_apps.get(hs) or {}
            h_app_total = sum(h_apps.values())
            scale = (h_m / h_app_total) if h_app_total > 0 else 0.0
            for a_name, a_min in h_apps.items():
                app_bag[a_name] = app_bag.get(a_name, 0.0) + a_min * scale

        ph_apps: list[str] = []
        for s in segs:
            pa = s.get("phone_app") or ""
            if pa and pa not in ph_apps:
                ph_apps.append(pa)

        hour_ref = None
        hour_ref_label = ""
        if best_h_slot is not None and best_h_min >= 5.0:
            h_dt = win_lo + timedelta(hours=best_h_slot)
            hour_ref = {"kind": "rhythm", "id": f"{h_dt.date().isoformat()}@hour:{h_dt.hour:02d}"}
            hour_ref_label = f"{h_dt.date().isoformat()} {h_dt.hour:02d}:00 桌面窗口采样"

        comps = r["companions"]
        place_name = ""
        primary_session_id = None
        carry_prev = ""
        carry_next = ""

        if gk == "sleep":
            kind = "sleep"
            badge = "睡眠"
            # 找对应的睡眠来源说明与跨午夜连贯标注
            block_lo = win_lo + timedelta(minutes=r["start_off"])
            block_hi = win_lo + timedelta(minutes=r["end_off"])
            overlaps = [
                sp for sp in sleep_spans
                if _overlap_minutes(block_lo, block_hi, sp["start"], sp["end"]) >= 15
            ]
            staged = [sp for sp in overlaps if sp.get("source") != "in_bed"]
            hit_sp = (staged or overlaps or [None])[0]
            if r["start_off"] >= 1080:
                title = "夜间入睡"
            elif r["start_off"] >= 660:
                title = "日间补觉 / 小憩"
            else:
                title = "夜间睡眠"
            sub_bits = []
            if resting_hr:
                sub_bits.append(f"静息 {resting_hr} bpm")
            if hit_sp:
                carry_prev = str(hit_sp.get("carry_prev") or "")
                carry_next = str(hit_sp.get("carry_next") or "")
                if hit_sp.get("label") and "·" in hit_sp["label"]:
                    sub_bits.append(hit_sp["label"].split("·", 1)[1].strip())
            sub = " · ".join(sub_bits)
        elif gk == "place":
            kind = "place"
            raw_place = (r["g_label"] or "").strip()
            is_home = raw_place in _HOME_LABELS
            if _ANON_STOP_RE.match(raw_place):
                raw_place = ""
            badge = "在家" if is_home else "外出驻留"
            place_name = raw_place or "外出停留"
            if is_home and ph_m >= 5 and ph_apps and mac_m < 5:
                title = f"在家 · {' / '.join(ph_apps[:2])}"
            elif is_home and mac_m >= 5:
                top_names = [k for k, v in sorted(app_bag.items(), key=lambda kv: -kv[1]) if k and v >= 2.0][:2]
                title = f"在家 · {' / '.join(top_names)}" if top_names else "在家"
            else:
                title = place_name
            sub_bits = []
            if mac_m >= 5:
                sub_bits.append(f"Mac {_top_app_label(app_bag, 1) or f'{int(round(mac_m))}m'}")
            if ph_m >= 5:
                sub_bits.append(f"手机 {ph_apps[0] + ' ' if ph_apps else ''}{int(round(ph_m))}m")
            sub = " · ".join(sub_bits)
        elif gk == "transit":
            kind = "transit"
            badge = "移动途中"
            modes = list(dict.fromkeys(s["place"] for s in segs if s["place"]))
            title = r["g_label"] if r["g_label"] else (" · ".join(modes[:2]) if modes else "外出移动")
            sub_bits = []
            if ph_m >= 4:
                sub_bits.append(f"手机 {ph_apps[0] + ' ' if ph_apps else ''}{int(round(ph_m))}m")
            if mac_m >= 4:
                sub_bits.append(f"Mac {int(round(mac_m))}m")
            sub = " · ".join(sub_bits)
        elif gk == "mac_deep":
            kind = "mac_deep"
            badge = "深度创作"
            top_names = [k for k, v in sorted(app_bag.items(), key=lambda kv: -kv[1]) if k and v >= 2.0][:2]
            title = f"桌面深度创作 · {' / '.join(top_names)}" if top_names else "桌面深度创作"
            sub_bits = [_top_app_label(app_bag, 3) or f"Mac {int(round(mac_m))}m"]
            if ph_m >= 5:
                sub_bits.append(f"期间手机 {ph_apps[0] + ' ' if ph_apps else ''}{int(round(ph_m))}m")
            sub = " · ".join(x for x in sub_bits if x)
        elif gk == "screen":
            if mac_m >= ph_m and mac_m >= 5:
                kind = "mac_light"
                badge = "桌面日常"
                top_names = [k for k, v in sorted(app_bag.items(), key=lambda kv: -kv[1]) if k and v >= 2.0][:2]
                title = f"桌面阅读与处理 · {' / '.join(top_names)}" if top_names else "桌面阅读与日常处理"
            else:
                kind = "phone"
                badge = "手机屏幕"
                title = "手机浏览与消息" + (f" · {' / '.join(ph_apps[:2])}" if ph_apps else "")
            sub_bits = []
            if mac_m >= 3:
                sub_bits.append(f"Mac {_top_app_label(app_bag, 2) or f'{int(round(mac_m))}m'}")
            if ph_m >= 3:
                sub_bits.append(f"手机 {ph_apps[0] + ' ' if ph_apps else ''}{int(round(ph_m))}m")
            sub = " · ".join(sub_bits)
        elif gk == "unsynced":
            kind = "unsynced"
            badge = "待同步"
            title = "设备记录尚未同步"
            sub = "等待电脑或手机采集上报"
        else:
            # 原本无屏幕与定位的时段：若有录音或日程伴随，直接以该核心事项命名
            sess_comps = [c for c in comps if c["kind"] == "session"]
            ev_comps = [c for c in comps if c["kind"] == "event"]
            if sess_comps:
                lead = sess_comps[0]
                kind = "session"
                badge = lead["badge"]
                title = lead["title"]
                sub = lead["sub"]
                primary_session_id = lead["session_id"]
                comps = [c for c in comps if c is not lead]
            elif ev_comps:
                lead = ev_comps[0]
                kind = "event"
                badge = "日程时段"
                title = lead["title"]
                sub = lead["sub"]
                comps = [c for c in comps if c is not lead]
            else:
                kind = "rest"
                badge = "离线留白"
                title = "离线休息与留白"
                sub = "无屏幕亮起与外出移动记录"

        if gk in ("mac_deep", "screen", "place", "transit"):
            if r["_idx"] == 0 and r["start_off"] == 0 and prev_active_since and not carry_prev:
                carry_prev = f"承接前夜 {prev_active_since} 连续活跃"
            if r["_idx"] == len(runs) - 1 and r["end_off"] >= 1440 and next_active_until and not carry_next:
                carry_next = f"跨午夜延续至次日 {next_active_until}"

        out.append({
            "start_time": st_lbl,
            "end_time": et_lbl,
            "duration_minutes": dur_min,
            "duration_label": dur_lbl,
            "kind": kind,
            "badge": badge,
            "title": title,
            "sub": sub,
            "carry_prev": carry_prev,
            "carry_next": carry_next,
            "place_name": place_name,
            "session_id": primary_session_id,
            "hour_ref": hour_ref if kind in ("mac_deep", "mac_light") else None,
            "hour_ref_label": hour_ref_label if kind in ("mac_deep", "mac_light") else "",
            "companions": comps,
        })

    out.extend(upcoming_blocks)
    return out
