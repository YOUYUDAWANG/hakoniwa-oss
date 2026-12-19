"""统一生活态的纯数学与评估逻辑（无数据库依赖，供 life_state 与单测共用）。

核心约束：
1. 睡眠按醒来日归属。同一夜拆开的分期合并为夜间有效睡眠；午睡和未分期卧床分开计。短于 3.5h 的残片不进基线、不触发失眠判断。
2. 入睡时刻以醒来日 00:00 为原点（23:50 = -10，00:10 = +10），中位数落在 00:00 而不是中午。
3. 28 天个人基线使用中位数 + IQR + MAD，样本不足 5 天如实标 insufficient_history，MAD=0 不造伪 z-score。
4. 习惯目标按动量评估（优于本人近期中位数即正向推进），缺数据标 insufficient_evidence 绝不判 0%/失败；用户纠正永远优先。
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from . import domains

BASELINE_WINDOW_DAYS = 28
BASELINE_MIN_DAYS = 5
NAP_MAX_HOURS = 2.5
MAIN_SLEEP_MIN_HOURS = float(domains.SLEEP_COMPLETE_MIN_HOURS)


def semantic_digest(obj: Any) -> str:
    """对语义结构算确定性摘要（不含密文随机盐与 computed_at），用于只在真变化时增版。"""
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def signed_minutes_from_midnight(ts: datetime, wake_day: date, tz: tzinfo) -> int:
    """相对 wake_day 00:00 的有符号分钟数：前一天 23:40 -> -20，当天 00:25 -> +25，当天 07:30 -> +450。"""
    anchor = datetime.combine(wake_day, time.min, tz)
    return int(round((ts.astimezone(tz) - anchor).total_seconds() / 60.0))


def format_clock_minutes(signed_min: int | float | None) -> str | None:
    """将相对午夜的有符号分钟数格式化为 HH:MM（如 -20 -> '23:40', 25 -> '00:25', 450 -> '07:30'）。"""
    if signed_min is None:
        return None
    m = int(round(float(signed_min))) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_hhmm_relative_to_midnight(hhmm: str, *, side: str) -> int | None:
    """把目标时刻转成相对醒来日 00:00 的有符号分钟。
    side='bed' 时 18:00–23:59 视为前夜（-360..-1），00:00–06:00 视为凌晨（0..360）。
    side='wake' 时直接返回 0..1439。
    """
    txt = str(hhmm or "").strip()
    if ":" not in txt:
        return None
    try:
        h_s, m_s = txt.split(":", 1)
        h, m = int(h_s), int(m_s)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return None
    except ValueError:
        return None
    total = h * 60 + m
    if side == "bed" and total >= 18 * 60:
        return total - 1440
    return total


_SCORED_SLEEP = frozenset({"complete", "split_night", "mixed_with_in_bed"})
_READ_AS = (
    "night_effective_hours 是夜间睡着的时长，nap_hours 是午睡，"
    "unstaged_in_bed_hours 是没被分期覆盖的卧床。三者不要相加。"
    "completeness 为 fragment_or_unworn 或 in_bed_only 时，不要说成缺觉或失眠。"
)


def _blank_sleep(*, nap_hours: float, state: str, source: str | None, precision: str) -> dict[str, Any]:
    return {
        "hours": None,
        "night_effective_hours": None,
        "span_hours": None,
        "start_at": None,
        "end_at": None,
        "bedtime_min": None,
        "wake_min": None,
        "bedtime_clock": None,
        "wake_clock": None,
        "nap_hours": round(float(nap_hours), 2),
        "unstaged_in_bed_hours": 0.0,
        "raw_total_hours": round(float(nap_hours), 2),
        "episode_count": 0,
        "completeness": "missing",
        "status": "missing",
        "honesty": "没有夜间睡眠" if nap_hours else "",
        "read_as": _READ_AS,
        "source": source,
        "state": state,
        "precision": precision,
        "is_partial": False,
        "observed_at": None,
    }


def _feature_from_account(
    account: dict[str, Any],
    local_day: date,
    tz: tzinfo,
    *,
    has_any_health_data: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把 domains.account_sleep_episodes 收成生活态特征和可落库的片段。"""
    status = str(account.get("completeness") or "missing")
    night_eps: list[dict[str, Any]] = list(account.get("night_episodes") or [])
    nap_eps: list[dict[str, Any]] = list(account.get("nap_episodes") or [])
    extra_eps: list[dict[str, Any]] = list(account.get("extra_episodes") or [])
    night_hrs = account.get("night_effective_hours")
    nap_hours = round(float(account.get("nap_hours") or 0.0), 2)
    unstaged = round(float(account.get("unstaged_in_bed_hours") or 0.0), 2)
    is_partial = status == "fragment_or_unworn" or (
        status == "mixed_with_in_bed" and (night_hrs or 0) < MAIN_SLEEP_MIN_HOURS
    )
    if is_partial:
        state = "partial"
    elif status in _SCORED_SLEEP and night_hrs is not None:
        state = "fresh"
    elif status == "missing":
        state = "missing" if has_any_health_data else "unconfigured"
    else:
        state = status
    canonical: list[dict[str, Any]] = []
    tz_key = getattr(tz, "key", "Asia/Tokyo")
    start = account.get("start")
    end = account.get("end")
    if night_eps and start is not None and end is not None:
        earliest = start.astimezone(tz)
        latest = end.astimezone(tz)
        span_hrs = round((latest - earliest).total_seconds() / 3600.0, 2)
        bed_min = signed_minutes_from_midnight(earliest, local_day, tz)
        wake_min = signed_minutes_from_midnight(latest, local_day, tz)
        primary = max(night_eps, key=lambda e: float(e.get("asleep_hours") or 0.0))
        canonical.append({
            "kind": "sleep",
            "anchor_key": f"sleep:{tz_key}:{local_day.isoformat()}",
            "local_day": local_day,
            "start_at": earliest,
            "end_at": latest,
            "status": "partial" if is_partial else "closed",
            "payload": {
                "asleep_hours": night_hrs,
                "span_hours": span_hrs,
                "bedtime_min": bed_min,
                "wake_min": wake_min,
                "bedtime_clock": format_clock_minutes(bed_min),
                "wake_clock": format_clock_minutes(wake_min),
                "source": primary.get("source") or "health_segments",
                "label": primary.get("label") or "睡眠记录",
                "is_partial": is_partial,
                "segment_count": len(night_eps),
                "completeness": status,
                "precision": "minute",
            },
        })
        for idx, ex in enumerate(extra_eps):
            canonical.append({
                "kind": "sleep_extra",
                "anchor_key": f"sleep_extra:{tz_key}:{local_day.isoformat()}:{idx}",
                "local_day": local_day,
                "start_at": ex["start"].astimezone(tz),
                "end_at": ex["end"].astimezone(tz),
                "status": "closed",
                "payload": {
                    "asleep_hours": round(float(ex.get("asleep_hours") or 0.0), 2),
                    "source": ex.get("source") or "health_segments",
                    "precision": "minute",
                },
            })
        for idx, np in enumerate(nap_eps):
            canonical.append({
                "kind": "sleep_nap",
                "anchor_key": f"sleep_nap:{tz_key}:{local_day.isoformat()}:{idx}",
                "local_day": local_day,
                "start_at": np["start"].astimezone(tz),
                "end_at": np["end"].astimezone(tz),
                "status": "closed",
                "payload": {
                    "asleep_hours": round(float(np.get("asleep_hours") or 0.0), 2),
                    "source": np.get("source") or "health_segments",
                    "precision": "minute",
                },
            })
        return {
            "hours": night_hrs,
            "night_effective_hours": night_hrs,
            "span_hours": span_hrs,
            "start_at": earliest.isoformat(),
            "end_at": latest.isoformat(),
            "bedtime_min": bed_min,
            "wake_min": wake_min,
            "bedtime_clock": format_clock_minutes(bed_min),
            "wake_clock": format_clock_minutes(wake_min),
            "nap_hours": nap_hours,
            "unstaged_in_bed_hours": unstaged,
            "raw_total_hours": account.get("raw_total_hours"),
            "episode_count": int(account.get("episode_count") or len(night_eps)),
            "completeness": status,
            "status": status,
            "honesty": account.get("honesty") or "",
            "read_as": account.get("read_as") or _READ_AS,
            "source": primary.get("source") or "health_segments",
            "state": state,
            "precision": "minute",
            "is_partial": is_partial,
            "observed_at": latest.isoformat(),
        }, canonical
    feat = _blank_sleep(
        nap_hours=nap_hours,
        state=state,
        source="in_bed" if status == "in_bed_only" else None,
        precision="none",
    )
    feat.update({
        "unstaged_in_bed_hours": unstaged,
        "raw_total_hours": account.get("raw_total_hours"),
        "completeness": status,
        "status": status,
        "honesty": account.get("honesty") or "",
        "read_as": account.get("read_as") or _READ_AS,
        "state": state,
        "is_partial": is_partial,
    })
    if start is not None and end is not None and status == "in_bed_only":
        earliest = start.astimezone(tz)
        latest = end.astimezone(tz)
        feat["start_at"] = earliest.isoformat()
        feat["end_at"] = latest.isoformat()
        feat["observed_at"] = latest.isoformat()
    return feat, canonical


def classify_day_sleep(
    episodes: list[dict[str, Any]],
    local_day: date,
    tz: tzinfo,
    *,
    fallback_metric_hours: float | None = None,
    has_any_health_data: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """从 domains.merge_sleep_episodes 产出的整觉里分出夜间有效睡眠、午睡和未分期卧床。

    返回 (sleep_feature, canonical_episodes)。hours 与 night_effective_hours 相同，不含午睡和卧床。
    """
    account = domains.account_sleep_episodes(episodes, local_day, tz)
    if account["night_episodes"] or account["completeness"] != "missing":
        return _feature_from_account(account, local_day, tz, has_any_health_data=has_any_health_data)

    if fallback_metric_hours is not None and fallback_metric_hours > 0:
        hrs = round(float(fallback_metric_hours), 2)
        is_partial = hrs < MAIN_SLEEP_MIN_HOURS
        status = "fragment_or_unworn" if is_partial else "complete"
        return {
            "hours": hrs,
            "night_effective_hours": hrs,
            "span_hours": hrs,
            "start_at": None,
            "end_at": None,
            "bedtime_min": None,
            "wake_min": None,
            "bedtime_clock": None,
            "wake_clock": None,
            "nap_hours": round(float(account.get("nap_hours") or 0.0), 2),
            "unstaged_in_bed_hours": 0.0,
            "raw_total_hours": hrs,
            "episode_count": 1,
            "completeness": status,
            "status": status,
            "honesty": "只有每日汇总，没有分段" if not is_partial else "不到 3.5 小时，分不清是短睡还是没录全",
            "read_as": _READ_AS,
            "source": "health_metrics",
            "state": "partial" if is_partial else "fresh",
            "precision": "day",
            "is_partial": is_partial,
            "observed_at": None,
        }, []

    return _blank_sleep(
        nap_hours=float(account.get("nap_hours") or 0.0),
        state="missing" if has_any_health_data else "unconfigured",
        source=None,
        precision="none",
    ), []


def present_sleep(feat: dict[str, Any] | None) -> dict[str, Any]:
    """圆环和复盘评分怎么用这一晚：只给夜间有效睡眠打进度，残片和纯卧床不画成缺觉。"""
    feat = feat or {}
    status = str(feat.get("completeness") or feat.get("status") or "missing")
    night = feat.get("night_effective_hours")
    if night is None and status in _SCORED_SLEEP:
        night = feat.get("hours")
    nap = float(feat.get("nap_hours") or 0.0)
    bed = float(feat.get("unstaged_in_bed_hours") or 0.0)
    honesty = str(feat.get("honesty") or "")
    scored = (
        status in _SCORED_SLEEP
        and night is not None
        and float(night) >= MAIN_SLEEP_MIN_HOURS
    )
    series_hours: float | None
    if status == "fragment_or_unworn" and night is not None:
        value = f"{float(night):.1f}h"
        target = honesty or "不到 3.5h，分不清"
        series_hours = round(float(night), 2)
        scored_hours = None
        measured = False
    elif status == "in_bed_only":
        value = f"卧床 {bed:.1f}h" if bed else "只有卧床"
        target = honesty or "没有睡眠分期"
        series_hours = None
        scored_hours = None
        measured = False
    elif status == "missing" and nap > 0:
        value = f"午睡 {nap:.1f}h"
        target = honesty or "没有夜间睡眠"
        series_hours = None
        scored_hours = None
        measured = False
    elif scored and night is not None:
        value = f"{float(night):.1f}h"
        bits: list[str] = []
        if status == "split_night":
            bits.append("分了几段")
        if nap > 0:
            bits.append(f"午睡 {nap:.1f}h")
        if bed > 0:
            bits.append(f"卧床 {bed:.1f}h")
        target = " · ".join(bits) if bits else f"目标 {domains.DAILY_SLEEP_TARGET_HOURS:.1f}h"
        series_hours = round(float(night), 2)
        scored_hours = series_hours
        measured = True
    elif night is not None:
        value = f"{float(night):.1f}h"
        target = honesty or "记录不完整"
        series_hours = round(float(night), 2)
        scored_hours = None
        measured = False
    else:
        value = "未测"
        target = f"目标 {domains.DAILY_SLEEP_TARGET_HOURS:.1f}h"
        series_hours = None
        scored_hours = None
        measured = False
    pct = min(100, int(round((float(scored_hours) / domains.DAILY_SLEEP_TARGET_HOURS) * 100))) if scored_hours else 0
    return {
        "measured": measured,
        "pct": pct,
        "value_display": value,
        "target_display": target,
        "series_hours": series_hours,
        "scored_hours": scored_hours,
        "breakdown": {
            "night_hours": None if night is None else round(float(night), 2),
            "nap_hours": round(nap, 2),
            "in_bed_hours": round(bed, 2),
            "completeness": status,
            "note": honesty,
        },
    }


def account_day_segments(
    segments: list[tuple[datetime, datetime, str]],
    local_day: date,
    tz: tzinfo,
) -> dict[str, Any] | None:
    """有真实分段时返回圆环用的呈现；没有分段或这一天没有归属到的记录时返回 None。"""
    if not segments:
        return None
    episodes = domains.merge_sleep_episodes(list(segments), tz, include_in_bed=True)
    feat, _canon = classify_day_sleep(episodes, local_day, tz)
    if feat.get("completeness") in (None, "missing") and not feat.get("nap_hours"):
        return None
    presented = present_sleep(feat)
    presented["feature"] = feat
    return presented


def sleep_account_summary(sl_now: dict[str, Any] | None) -> dict[str, Any] | None:
    """给生活态/MCP 透传紧凑同源夜间睡眠、午睡与未分期卧床分栏。"""
    if not sl_now:
        return None
    return {
        "night_effective_hours": sl_now.get("night_effective_hours"),
        "nap_hours": sl_now.get("nap_hours"),
        "unstaged_in_bed_hours": sl_now.get("unstaged_in_bed_hours"),
        "completeness": sl_now.get("completeness"),
        "honesty": sl_now.get("honesty") or "",
        "read_as": sl_now.get("read_as") or "",
    }


def resolve_review_sleep_state(
    *,
    sleep_hours: float | None,
    sleep_spans: list[dict[str, Any]],
    hm_by_kind: dict[str, dict[str, Any]],
    sample_segs_daily: list[tuple[datetime, datetime, str]],
    on_d: date,
    tz: tzinfo,
    summarize_fn: Any,
) -> dict[str, Any]:
    """复盘单日睡眠语义收口：按夜间有效睡眠、午睡、未分期卧床分栏，严守只用真实记录。"""
    tag = ""
    extends_only = False
    extends_label = ""
    mentor_note = ""
    sleep_account: dict[str, Any] | None = None
    if sleep_spans and any(sp["source"] in ("health_segments", "health_window", "in_bed") for sp in sleep_spans):
        slp_sum = summarize_fn(sleep_spans, on_d)
        sleep_hours = slp_sum["eval_hours"]
        tag = slp_sum["tag"]
        extends_only = bool(slp_sum["extends_only"])
        extends_label = str(slp_sum["extends_label"] or "")
        mentor_note = str(slp_sum["mentor_note"] or "")
    elif sleep_hours is None and "卧床时间" in hm_by_kind and float(hm_by_kind["卧床时间"]["value"]) > 0:
        sleep_account = present_sleep({
            "completeness": "in_bed_only",
            "status": "in_bed_only",
            "night_effective_hours": None,
            "nap_hours": 0,
            "unstaged_in_bed_hours": round(float(hm_by_kind["卧床时间"]["value"]), 2),
            "honesty": "只有卧床，没有睡眠分期",
        })
        sleep_hours = None
        tag = "只有卧床，没有睡眠分期"
    if sample_segs_daily:
        accounted = account_day_segments(sample_segs_daily, on_d, tz)
        if accounted is not None:
            sleep_account = accounted
            feat = accounted["feature"]
            sleep_hours = feat.get("hours")
            clock = ""
            if feat.get("bedtime_clock") and feat.get("wake_clock") and feat.get("completeness") != "in_bed_only":
                clock = f"{feat['bedtime_clock']}–{feat['wake_clock']}"
            tag = " · ".join(x for x in (clock, str(feat.get("honesty") or "")) if x)
    return {
        "sleep_hours": sleep_hours,
        "sleep_inferred_tag": tag,
        "sleep_extends_only": extends_only,
        "sleep_extends_label": extends_label,
        "sleep_mentor_note": mentor_note,
        "sleep_account": sleep_account,
    }


def build_review_sleep_kpi(
    *,
    sleep_account: dict[str, Any] | None,
    sleep_hours: float | None,
    sleep_inferred_tag: str,
    sleep_extends_only: bool,
    sleep_extends_label: str,
    steps_val: int | None,
    resting_hr: float | int | None,
) -> dict[str, Any]:
    """统一拼装复盘睡眠 KPI 卡与健康摘要字段。"""
    breakdown = (sleep_account or {}).get("breakdown") if sleep_account else None
    extra_bits: list[str] = []
    if steps_val is not None:
        extra_bits.append(f"步数 {steps_val:,}")
    if resting_hr:
        extra_bits.append(f"静息 {resting_hr} bpm")
    if sleep_account and (breakdown or {}).get("completeness") == "in_bed_only":
        disp = str(sleep_account["value_display"])
        bits = ([sleep_inferred_tag] if sleep_inferred_tag else []) + extra_bits
        sub = " · ".join(bits) if bits else "没有睡眠分期"
    elif sleep_hours is not None:
        disp = f"{sleep_hours:.1f}h"
        bits = ([sleep_inferred_tag] if sleep_inferred_tag else []) + extra_bits
        sub = " · ".join(bits) if bits else "已同步今日睡眠"
    elif sleep_extends_only:
        disp = sleep_extends_label or "已早睡"
        bits = ([sleep_inferred_tag] if sleep_inferred_tag else []) + extra_bits
        sub = " · ".join(bits) if bits else "当晚提前入睡至次日"
    elif steps_val is not None:
        disp = f"{steps_val:,} 步"
        sub = "当日无睡眠记录" + (f" · 静息 {resting_hr} bpm" if resting_hr else "")
    elif resting_hr is not None:
        disp = f"{resting_hr} bpm"
        sub = "静息心率 · 当日无睡眠记录"
    else:
        disp = "未同步"
        sub = "身体数据待同步"
    return {
        "synced": bool(sleep_hours is not None or sleep_extends_only or breakdown),
        "any_body_synced": bool(sleep_hours is not None or sleep_extends_only or breakdown or steps_val is not None or resting_hr is not None),
        "hours": sleep_hours,
        "night_effective_hours": None if not breakdown else breakdown.get("night_hours"),
        "nap_hours": None if not breakdown else breakdown.get("nap_hours"),
        "unstaged_in_bed_hours": None if not breakdown else breakdown.get("in_bed_hours"),
        "completeness": None if not breakdown else breakdown.get("completeness"),
        "steps": steps_val,
        "resting_hr": resting_hr,
        "display": disp,
        "sub": sub,
    }


def robust_metric_baseline(
    history_values: list[float],
    current_value: float | None,
    *,
    unit: str,
    is_clock_min: bool = False,
    min_days: int = BASELINE_MIN_DAYS,
) -> dict[str, Any]:
    """用中位数 + IQR + MAD 计算过去 28 天个人基线（冷启动 <5 天与 MAD=0 均如实降级，非有限值安全忽略）。"""
    clean = [float(v) for v in history_values if v is not None and math.isfinite(float(v))]
    cur = float(current_value) if (current_value is not None and math.isfinite(float(current_value))) else None
    n = len(clean)
    if n < min_days or n == 0:
        return {
            "status": "insufficient_history",
            "sample_days": n,
            "min_days": min_days,
            "unit": unit,
            "median": None,
            "iqr": None,
            "mad": None,
            "current": round(cur, 2) if cur is not None else None,
            "delta": None,
            "robust_z": None,
        }
    clean_sorted = sorted(clean)
    med = float(statistics.median(clean_sorted))
    if n == 1:
        q1 = q3 = med
    else:
        q1 = float(statistics.median(clean_sorted[: n // 2]))
        q3 = float(statistics.median(clean_sorted[(n + 1) // 2 :]))
    iqr = round(q3 - q1, 2)
    mad = float(statistics.median([abs(x - med) for x in clean_sorted]))
    delta = round(cur - med, 2) if cur is not None else None
    robust_z = round(0.6745 * (cur - med) / mad, 2) if (cur is not None and mad > 1e-6) else None
    out: dict[str, Any] = {
        "status": "ready",
        "sample_days": n,
        "unit": unit,
        "median": round(med, 2),
        "iqr": iqr,
        "mad": round(mad, 2),
        "current": round(cur, 2) if cur is not None else None,
        "delta": delta,
        "robust_z": robust_z,
    }
    if is_clock_min:
        out["median_clock"] = format_clock_minutes(med)
        out["current_clock"] = format_clock_minutes(cur)
    return out


def compute_personal_baseline(
    prior_days_features: list[dict[str, Any]],
    current_features: dict[str, Any],
) -> dict[str, Any]:
    """根据过去 28 天（不含今天）的日特征生成个人基线包。"""
    def _hist_sleep(field: str) -> list[float]:
        out: list[float] = []
        for f in prior_days_features:
            sl = f.get("sleep") or {}
            if sl.get("state") == "fresh" and not sl.get("is_partial") and sl.get(field) is not None:
                out.append(float(sl[field]))
        return out

    def _hist_metric(key: str) -> list[float]:
        out: list[float] = []
        for f in prior_days_features:
            m = (f.get("metrics") or {}).get(key) or {}
            if m.get("value") is not None:
                out.append(float(m["value"]))
        return out

    cur_sl = current_features.get("sleep") or {}
    cur_complete = cur_sl.get("state") == "fresh" and not cur_sl.get("is_partial")
    cur_m = current_features.get("metrics") or {}
    return {
        "window_days": BASELINE_WINDOW_DAYS,
        "history_days_loaded": len(prior_days_features),
        "sleep_hours": robust_metric_baseline(_hist_sleep("hours"), cur_sl.get("hours") if cur_complete else None, unit="小时"),
        "bedtime_min": robust_metric_baseline(_hist_sleep("bedtime_min"), cur_sl.get("bedtime_min") if cur_complete else None, unit="分钟", is_clock_min=True),
        "wake_min": robust_metric_baseline(_hist_sleep("wake_min"), cur_sl.get("wake_min") if cur_complete else None, unit="分钟", is_clock_min=True),
        "hrv_ms": robust_metric_baseline(_hist_metric("hrv_ms"), (cur_m.get("hrv_ms") or {}).get("value"), unit="ms"),
        "resting_hr_bpm": robust_metric_baseline(_hist_metric("resting_hr_bpm"), (cur_m.get("resting_hr_bpm") or {}).get("value"), unit="bpm"),
        "steps": robust_metric_baseline(_hist_metric("steps"), (cur_m.get("steps") or {}).get("value"), unit="步"),
        "daylight_min": robust_metric_baseline(_hist_metric("daylight_min"), (cur_m.get("daylight_min") or {}).get("value"), unit="分钟"),
        "walking_speed_kmh": robust_metric_baseline(_hist_metric("walking_speed_kmh"), (cur_m.get("walking_speed_kmh") or {}).get("value"), unit="km/h"),
    }


def evaluate_habit_goal(
    spec: dict[str, Any],
    features: dict[str, Any],
    baseline: dict[str, Any],
    user_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按动量评估私域习惯目标。绝不输出 0%/羞耻文案；人工纠正永远优先。"""
    if user_override and isinstance(user_override, dict) and user_override.get("status"):
        return {
            "status": str(user_override["status"]),
            "momentum": str(user_override.get("momentum") or "user_corrected"),
            "source": "user_override",
            "note": str(user_override.get("note") or "")[:200],
            "sides": user_override.get("sides") or {},
        }

    kind = str(spec.get("kind") or "").strip().lower()
    if kind == "sleep_schedule":
        sl = features.get("sleep") or {}
        if sl.get("precision") != "minute" or sl.get("is_partial") or sl.get("hours") is None:
            return {
                "status": "insufficient_evidence",
                "momentum": "neutral",
                "source": "sensor_observed",
                "reason": sl.get("state") or "missing",
                "sides": {"bed": "insufficient", "wake": "insufficient"},
            }
        bed_target = parse_hhmm_relative_to_midnight(str(spec.get("bed_before") or ""), side="bed")
        wake_target = parse_hhmm_relative_to_midnight(str(spec.get("wake_before") or ""), side="wake")
        bed_actual = sl.get("bedtime_min")
        wake_actual = sl.get("wake_min")
        bed_med = (baseline.get("bedtime_min") or {}).get("median")
        wake_med = (baseline.get("wake_min") or {}).get("median")

        def _judge(actual: int | None, target: int | None, med: float | None) -> str:
            if target is None:
                return "not_tracked"
            if actual is None:
                return "insufficient"
            if actual <= target:
                return "met"
            if med is not None and actual <= med - 15:
                return "earlier_than_baseline"
            return "later"

        bed_res = _judge(bed_actual, bed_target, bed_med)
        wake_res = _judge(wake_actual, wake_target, wake_med)
        tracked = [r for r in (bed_res, wake_res) if r != "not_tracked"]
        if not tracked:
            status, momentum = "insufficient_evidence", "neutral"
        elif all(r == "met" for r in tracked):
            status, momentum = "met", "steady"
        elif any(r in ("met", "earlier_than_baseline") for r in tracked):
            status, momentum = "partial_progress", "improving"
        else:
            status, momentum = "off_target", "neutral"
        return {
            "status": status,
            "momentum": momentum,
            "source": "sensor_observed",
            "bedtime_clock": sl.get("bedtime_clock"),
            "wake_clock": sl.get("wake_clock"),
            "bed_delta_vs_baseline_min": (int(bed_actual - round(bed_med)) if (bed_actual is not None and bed_med is not None) else None),
            "sides": {"bed": bed_res, "wake": wake_res},
        }

    if kind == "daily_metric":
        metric_key = str(spec.get("metric") or "").strip()
        min_val = spec.get("min_value")
        cur = ((features.get("metrics") or {}).get(metric_key) or {}).get("value")
        if cur is None or min_val is None:
            return {"status": "insufficient_evidence", "momentum": "neutral", "source": "sensor_observed"}
        met = float(cur) >= float(min_val)
        med = (baseline.get(metric_key) or {}).get("median")
        improving = (med is not None and float(cur) > float(med))
        return {
            "status": "met" if met else ("partial_progress" if improving else "off_target"),
            "momentum": "steady" if met else ("improving" if improving else "neutral"),
            "source": "sensor_observed",
            "value": cur,
            "target": min_val,
        }

    return {"status": "unsupported_spec", "momentum": "neutral", "source": "sensor_observed"}


def sleep_dot_status(sleep_feat: dict[str, Any] | None) -> str:
    """7 晚零羞耻圆点态：full(>=7h) / ok(>=5.5h) / short(3.5..5.5h) / partial(<3.5h 残片) / none。"""
    if not sleep_feat or sleep_feat.get("hours") is None:
        return "none"
    if sleep_feat.get("is_partial") or sleep_feat.get("state") == "partial":
        return "partial"
    hrs = float(sleep_feat["hours"])
    if hrs >= 7.0:
        return "full"
    if hrs >= 5.5:
        return "ok"
    return "short"
