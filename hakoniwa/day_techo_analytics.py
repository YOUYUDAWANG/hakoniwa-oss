"""那一天手账数据分析与现场物证对齐（2026-12-01 V2）。

职责边界（复用箱庭现有表，零新表、零防御性补丁）：
1. 个人 28 天基线偏移（复用 life_state）+ 近 3 天睡眠债；
2. 听歌行为细分（自动连播占比 / 切歌 / 完播 / OpenMuQ 声学氛围）与电脑小时专注度；
3. 跨日连续剧（昨日手账承接）与外部触发源（重要邮件摘要、手表书签、专注/睡前跑道会话）；
4. 时段现场物证确定性挂载（画桌/曲绘缩略图 + 代表歌曲播放胶囊，按真实钟点对齐，不靠模型编 ID）；
5. 近 30 天误判校准汇总与纯统计跨天规律发现（样本不足绝不硬凑）。
"""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import domain_registry, life_state, mail_projection, music_projection
from .seal import Sealer, open_if_sealed

_TIME_RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[–—\-~～到]\s*(\d{1,2}):(\d{2})")
_TIME_SINGLE_RE = re.compile(r"(\d{1,2}):(\d{2})")

_SESSION_KIND_LABELS = {
    "body_doubling": "一起做",
    "departure": "出门倒计时",
    "wind_down": "睡前跑道",
    "micro_ignition": "微点火",
}


def _safe_open(sealer: Sealer, raw: str | None) -> str:
    return open_if_sealed(sealer, raw, strip=True)


def _hhmm(ts: datetime | None, tz: ZoneInfo) -> str:
    return ts.astimezone(tz).strftime("%H:%M") if ts else ""


# 次日凌晨只把 00:00–04:00 看成基准日的下一天。白天章节保持当天钟点。
_LATE_EVENING_MIN = 20 * 60
_NEXT_MORNING_MIN = 4 * 60


def _wall_minute(ts: datetime, tz: ZoneInfo, anchor: date) -> int:
    """相对基准日 00:00 的单调分钟。次日 00:20 是 1460，不是回绕成 20。"""
    local = ts.astimezone(tz)
    return (local.date() - anchor).days * 1440 + local.hour * 60 + local.minute


def _earliest_local_date(rows: list[Any], tz: ZoneInfo) -> date | None:
    earliest: date | None = None
    for r in rows:
        ts = r["started_at"] if "started_at" in r else None
        if ts is None:
            continue
        d = ts.astimezone(tz).date()
        if earliest is None or d < earliest:
            earliest = d
    return earliest


def _parse_clock_range(label: str) -> tuple[int, int] | None:
    """将 '02:20–08:20' 解析为相对基准日 00:00 的分钟区间。跨午夜上界保留 1440 以上。"""
    s = str(label or "").strip()
    m = _TIME_RANGE_RE.search(s)
    if m:
        sh, sm, eh, em = (int(m.group(i)) for i in range(1, 5))
        if 0 <= sh <= 24 and 0 <= sm <= 59 and 0 <= eh <= 24 and 0 <= em <= 59:
            lo = sh * 60 + sm
            hi = eh * 60 + em
            if hi < lo:
                hi += 1440
            return lo, max(lo + 1, hi)
    m1 = _TIME_SINGLE_RE.search(s)
    if m1:
        sh, sm = int(m1.group(1)), int(m1.group(2))
        if 0 <= sh <= 23 and 0 <= sm <= 59:
            lo = sh * 60 + sm
            return lo, min(1440, lo + 60)
    return None


def _monotonic_chapter_span(label: str, prev_end: int | None) -> tuple[int, int] | None:
    """章节钟点没有日期。跨午夜区间上界已在次日；排在深夜之后、自身落在 00:00–04:00 的，也是次日凌晨。

    单独出现或排在白天之前的 00:00–04:00 仍是基准日清晨，不加 1440。
    """
    span = _parse_clock_range(label)
    if span is None:
        return None
    lo, hi = span
    if (
        prev_end is not None
        and prev_end >= _LATE_EVENING_MIN
        and lo <= _NEXT_MORNING_MIN
        and hi <= _NEXT_MORNING_MIN
    ):
        lo += 1440
        hi += 1440
    return lo, hi


def _fmt_min_delta(delta_min: float) -> str:
    mins = abs(round(delta_min))
    if mins < 60:
        return f"{mins}分钟"
    h, r = divmod(mins, 60)
    return f"{h}小时{r}分" if r else f"{h}小时"


def cluster_music_behavior(
    rows: list[asyncpg.Record],
    tz: ZoneInfo,
    *,
    anchor: date | None = None,
) -> list[dict[str, Any]]:
    """把听歌流水按 <=40m 间隙聚合，区分背景连播 / 频繁切歌 / 单曲循环，并附声学氛围与代表 song_id。

    `_start_min` / `_end_min` 是相对基准日 00:00 的单调分钟。展示用的 `time` 仍是墙上的钟点。
    """
    if anchor is None:
        anchor = _earliest_local_date(rows, tz)
    clusters: list[dict[str, Any]] = []
    for r in rows:
        ts = r["started_at"].astimezone(tz)
        title = str(r["title"] or "").strip()
        if not title:
            continue
        minute = _wall_minute(ts, tz, anchor) if anchor is not None else ts.hour * 60 + ts.minute
        artist = str(r["artist"] or "").strip()
        song_id = str(r.get("song_id") or "").strip() if hasattr(r, "get") else str(r["song_id"] or "").strip()
        outcome = str(r["outcome"] or "partial") if "outcome" in r else "partial"
        started_by = str(r["started_by"] or "user") if "started_by" in r else "user"
        energy = r["energy"] if "energy" in r else None
        calm = r["calm"] if "calm" in r else None
        bpm = r["bpm"] if "bpm" in r else None
        key = f"{title} - {artist}" if artist else title

        if clusters and (ts - clusters[-1]["_last_dt"]) <= timedelta(minutes=40):
            cur = clusters[-1]
            cur["_last_dt"] = ts
            cur["to"] = ts.strftime("%H:%M")
            cur["_end_min"] = minute
            cur["plays"] += 1
        else:
            cur = {
                "_last_dt": ts,
                "_start_min": minute,
                "_end_min": minute,
                "from": ts.strftime("%H:%M"),
                "to": ts.strftime("%H:%M"),
                "plays": 1,
                "_counts": {},
                "_song_meta": {},
                "_auto": 0,
                "_skipped": 0,
                "_finished": 0,
                "_energy": [],
                "_calm": [],
                "_bpm": [],
            }
            clusters.append(cur)

        cur["_counts"][key] = cur["_counts"].get(key, 0) + 1
        if key not in cur["_song_meta"] and song_id:
            cur["_song_meta"][key] = {"song_id": song_id, "title": title, "artist": artist}
        if started_by == "auto":
            cur["_auto"] += 1
        if outcome == "skipped":
            cur["_skipped"] += 1
        elif outcome == "finished":
            cur["_finished"] += 1
        if isinstance(energy, (int, float)):
            cur["_energy"].append(float(energy))
        if isinstance(calm, (int, float)):
            cur["_calm"].append(float(calm))
        if isinstance(bpm, (int, float)) and bpm > 0:
            cur["_bpm"].append(float(bpm))

    out: list[dict[str, Any]] = []
    for c in clusters:
        n = c["plays"]
        top = sorted(c["_counts"].items(), key=lambda kv: (-kv[1], kv[0]))[:4]
        auto_ratio = round(c["_auto"] / n, 2) if n else 0.0
        skip_ratio = round(c["_skipped"] / n, 2) if n else 0.0
        top_count = top[0][1] if top else 0

        if n >= 8 and auto_ratio >= 0.65:
            mode = "挂着自动连播当背景音"
        elif n >= 5 and skip_ratio >= 0.45:
            mode = "切歌较多（像在找对胃口的歌）"
        elif top_count >= 3 and (top_count / n) >= 0.35:
            mode = "单曲循环集中"
        elif n >= 4 and c["_finished"] >= max(2, int(n * 0.6)):
            mode = "完整听歌"
        else:
            mode = "随手放了几首"

        mood_parts: list[str] = []
        if c["_calm"] and statistics.mean(c["_calm"]) >= 0.62:
            mood_parts.append("偏安静舒缓")
        elif c["_energy"] and statistics.mean(c["_energy"]) >= 0.65:
            mood_parts.append("偏高能提神")
        if c["_bpm"]:
            avg_bpm = round(statistics.mean(c["_bpm"]))
            mood_parts.append(f"约{avg_bpm}BPM")

        top_meta = c["_song_meta"].get(top[0][0]) if top else None
        item: dict[str, Any] = {
            "time": c["from"] if c["from"] == c["to"] else f"{c['from']}–{c['to']}",
            "plays": n,
            "tracks": [f"《{name}》×{cnt}" if cnt > 1 else f"《{name}》" for name, cnt in top],
            "listening_mode": mode,
            "auto_plays": c["_auto"],
            "skipped": c["_skipped"],
            "finished": c["_finished"],
            "_start_min": c["_start_min"],
            "_end_min": c["_end_min"],
        }
        if mood_parts:
            item["audio_mood"] = " · ".join(mood_parts)
        if top_meta:
            item["_top_song"] = {**top_meta, "plays": top_count}
        out.append(item)
    return out


def enrich_mac_hourly(mac_hours: list[Any], tz: ZoneInfo) -> list[dict[str, Any]]:
    """在每小时 Mac 活跃里补上主应用占比与专注/切屏判断。"""
    out: list[dict[str, Any]] = []
    for h in mac_hours:
        if h.minutes < 3:
            continue
        sorted_apps = sorted(h.apps.items(), key=lambda kv: (-kv[1], kv[0]))
        active_apps = [(a, m) for a, m in sorted_apps if m >= 1]
        total_app_m = sum(m for _, m in active_apps) or float(h.minutes)
        top_share = round(active_apps[0][1] / total_app_m, 2) if active_apps else 0.0
        n_apps = len(active_apps)
        if h.minutes >= 25 and top_share >= 0.72:
            focus = "深度专注"
        elif n_apps >= 5 and top_share < 0.42:
            focus = "多应用高频切屏"
        else:
            focus = "常规交替"
        out.append({
            "hour": f"{h.start.astimezone(tz):%H:00}–{(h.start + timedelta(hours=1)).astimezone(tz):%H:00}",
            "minutes": round(h.minutes),
            "apps": [f"{a} {round(m)}m" for a, m in active_apps[:4]],
            "focus": focus,
            "top_app_share": top_share,
        })
    return out


async def load_baseline_and_shifts(
    conn: asyncpg.Connection,
    sealer: Sealer,
    day: date,
    *,
    now: datetime,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """复用 life_state 28 天个人基线 + 近 3 天睡眠债，提炼今天真正偏离常态的客观变化。"""
    shifts: list[str] = []
    summary: dict[str, Any] = {}
    try:
        st = await life_state.read_state(
            conn, sealer, day=day, tz_id=tz.key, now_dt=now, include=("baseline",),
        )
        base = st.get("baseline") or {}
    except Exception:  # noqa: BLE001
        base = {}

    if isinstance(base, dict) and base:
        sl = base.get("sleep_hours") or {}
        if sl.get("status") == "ready" and sl.get("current") is not None and sl.get("median") is not None:
            cur, med = float(sl["current"]), float(sl["median"])
            diff = round(cur - med, 1)
            summary["sleep_hours"] = {"today": round(cur, 1), "median_28d": round(med, 1), "delta": diff}
            if abs(diff) >= 1.2:
                tag = "多睡了" if diff > 0 else "少睡了"
                shifts.append(f"睡眠 {round(cur, 1)}h（比近28天中位数 {round(med, 1)}h {tag}{abs(diff)}h）")

        bed = base.get("bedtime_min") or {}
        if bed.get("status") == "ready" and bed.get("delta") is not None and bed.get("median_clock"):
            dmin = float(bed["delta"])
            summary["bedtime"] = {
                "today": bed.get("current_clock"),
                "median_28d": bed.get("median_clock"),
                "delta_min": round(dmin),
            }
            if abs(dmin) >= 60:
                dir_lbl = "晚了" if dmin > 0 else "早了"
                shifts.append(
                    f"入睡 {bed.get('current_clock') or '?'}（比平时中位数 {bed['median_clock']} {dir_lbl}{_fmt_min_delta(dmin)}）"
                )

        hrv = base.get("hrv_ms") or {}
        if hrv.get("status") == "ready" and hrv.get("current") is not None and hrv.get("median") is not None:
            cur, med = float(hrv["current"]), float(hrv["median"])
            diff = round(cur - med, 1)
            summary["hrv_ms"] = {"today": round(cur, 1), "median_28d": round(med, 1), "delta": diff}
            if med > 0 and (diff / med) <= -0.18:
                shifts.append(f"HRV {round(cur)}ms（低于平时中位数 {round(med)}ms，身体恢复偏弱）")

        steps = base.get("steps") or {}
        if steps.get("status") == "ready" and steps.get("current") is not None and steps.get("median") is not None:
            cur, med = round(float(steps["current"])), round(float(steps["median"]))
            summary["steps"] = {"today": cur, "median_28d": med}
            if med >= 1500 and cur >= med * 1.8 and cur >= 5000:
                shifts.append(f"步数 {cur} 步（明显高于平时中位数 {med} 步）")
            elif med >= 3000 and cur <= med * 0.35:
                shifts.append(f"步数 {cur} 步（远低于平时中位数 {med} 步，基本宅着）")

    # 近 3 天睡眠债（含当天前三天，来自 life_days）
    try:
        rows = await conn.fetch(
            """SELECT local_day, features_sealed FROM life_days
               WHERE tz_id = $1 AND local_day >= $2 AND local_day < $3
               ORDER BY local_day DESC LIMIT 3""",
            tz.key, day - timedelta(days=3), day,
        )
        recent_sleeps: list[dict[str, Any]] = []
        for r in rows:
            feat = json.loads(_safe_open(sealer, r["features_sealed"]) or "{}")
            sl_f = feat.get("sleep") or {}
            if sl_f.get("hours") is not None:
                recent_sleeps.append({
                    "date": r["local_day"].isoformat(),
                    "hours": round(float(sl_f["hours"]), 1),
                    **({"bedtime": sl_f["bedtime_clock"]} if sl_f.get("bedtime_clock") else {}),
                })
        if recent_sleeps:
            summary["recent_3d_sleep"] = recent_sleeps
            low_days = [x for x in recent_sleeps if x["hours"] < 6.0]
            if len(low_days) >= 2:
                avg_h = round(statistics.mean(x["hours"] for x in recent_sleeps), 1)
                shifts.append(f"前几天已连着欠觉（近{len(recent_sleeps)}天均睡 {avg_h}h）")
    except Exception:  # noqa: BLE001
        pass

    return {"baseline_summary": summary, "notable_shifts": shifts[:5]}


async def load_cross_day_and_triggers(
    conn: asyncpg.Connection,
    sealer: Sealer,
    day: date,
    lo: datetime,
    hi: datetime,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """加载跨日连续剧（昨日手账收尾）与当天外部触发源（重要邮件、手表书签、专注/睡前跑道）。"""
    prev_ctx: dict[str, Any] = {}
    try:
        prev_raw = await conn.fetchval(
            "SELECT techo_sealed FROM daily_reviews WHERE on_date = $1", day - timedelta(days=1),
        )
        if prev_raw:
            prev_obj = json.loads(_safe_open(sealer, prev_raw) or "{}")
            if isinstance(prev_obj, dict) and prev_obj.get("chapters"):
                last_ch = prev_obj["chapters"][-1]
                prev_ctx = {
                    "date": (day - timedelta(days=1)).isoformat(),
                    "lead": str(prev_obj.get("lead") or "")[:120],
                    "last_slot": str(last_ch.get("time") or ""),
                    "last_doing": str(last_ch.get("doing") or "")[:160],
                }
    except Exception:  # noqa: BLE001
        prev_ctx = {}

    mail_clues: list[dict[str, Any]] = []
    try:
        m_rows = await mail_projection.fetch_day_techo_mail_clues(conn, lo, hi, limit=8)
        for r in m_rows:
            s_txt = _safe_open(sealer, r["summary"])
            if not s_txt:
                continue
            sender = _safe_open(sealer, r["sender"]) or str(r["sender_domain"] or "")
            act = _safe_open(sealer, r["action"])
            item = {
                "at": _hhmm(r["received_at"], tz),
                "from": sender[:48],
                "kind": str(r["kind"] or ""),
                "summary": s_txt[:140],
            }
            if act:
                item["action"] = act[:80]
            mail_clues.append(item)
    except Exception:  # noqa: BLE001
        mail_clues = []

    bookmarks: list[dict[str, Any]] = []
    try:
        bm_rows = await conn.fetch(
            """SELECT recorded_at, clip_transcript_sealed FROM watch_bookmarks
               WHERE local_day = $1 ORDER BY recorded_at ASC LIMIT 8""",
            day,
        )
        for r in bm_rows:
            txt = _safe_open(sealer, r["clip_transcript_sealed"])
            bookmarks.append({
                "at": _hhmm(r["recorded_at"], tz),
                **({"excerpt": txt[:140]} if txt else {}),
            })
    except Exception:  # noqa: BLE001
        bookmarks = []

    focus_sessions: list[dict[str, Any]] = []
    try:
        adhd_rows = await conn.fetch(
            """SELECT kind, status, title_sealed, started_at, ended_at, target_at
               FROM adhd_sessions
               WHERE started_at >= $1 AND started_at < $2
               ORDER BY started_at ASC LIMIT 10""",
            lo, hi,
        )
        for r in adhd_rows:
            end_ts = r["ended_at"] or r["target_at"]
            dur_m = None
            if r["started_at"] and end_ts:
                dur_m = max(1, round((end_ts - r["started_at"]).total_seconds() / 60))
            title = _safe_open(sealer, r["title_sealed"])
            focus_sessions.append({
                "time": f"{_hhmm(r['started_at'], tz)}–{_hhmm(end_ts, tz)}" if end_ts else _hhmm(r["started_at"], tz),
                "kind": _SESSION_KIND_LABELS.get(str(r["kind"] or ""), str(r["kind"] or "")),
                "status": str(r["status"] or ""),
                **({"title": title[:60]} if title else {}),
                **({"minutes": dur_m} if dur_m else {}),
            })
    except Exception:  # noqa: BLE001
        focus_sessions = []

    return {
        "prev_day_context": prev_ctx,
        "mail_clues": mail_clues[:6],
        "watch_bookmarks": bookmarks[:6],
        "focus_sessions": focus_sessions[:8],
    }


async def attach_chapter_artifacts(
    conn: asyncpg.Connection,
    sealer: Sealer,
    day: date,
    lo: datetime,
    hi: datetime,
    tz: ZoneInfo,
    chapters: list[dict[str, Any]],
    music_clusters: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """按真实钟点确定性挂载每段最多 2 个现场物证（画桌/曲绘缩略图 + 代表歌曲播放胶囊），不靠模型编 ID。"""
    if not chapters:
        return chapters

    # 基准日自然日，再多看次日 00:00–04:00，好让跨午夜章节挂上凌晨的画和歌。
    tail = hi + timedelta(hours=4)
    # 1. 拉取当日画桌/曲绘作品（含普通画桌与曲绘，按时间升序）
    art_events: list[dict[str, Any]] = []
    try:
        art_rows = await conn.fetch(
            """SELECT v.created_at, w.title, w.author,
                      (SELECT i.id FROM atelier_images i
                       WHERE i.version_id = v.id AND i.role = 'result'
                       ORDER BY i.id DESC LIMIT 1) AS image_id
               FROM atelier_versions v
               JOIN atelier_works w ON w.id = v.work_id
               WHERE v.created_at >= $1 AND v.created_at < $2 AND w.archived_at IS NULL
               ORDER BY v.created_at ASC LIMIT 40""",
            lo, tail,
        )
        seen_img: set[int] = set()
        for r in art_rows:
            img_id = r["image_id"]
            if img_id is None or int(img_id) in seen_img:
                continue
            seen_img.add(int(img_id))
            ts = r["created_at"].astimezone(tz)
            title = _safe_open(sealer, r["title"]) or ("曲绘" if r["author"] == "song_art" else "画桌作品")
            art_events.append({
                "_min": _wall_minute(ts, tz, day),
                "kind": "art",
                "at": ts.strftime("%H:%M"),
                "image_id": int(img_id),
                "thumb_url": f"/api/atelier/images/{int(img_id)}/image?thumb=1",
                "image_url": f"/api/atelier/images/{int(img_id)}/image",
                "title": title[:36],
            })
    except Exception:  # noqa: BLE001
        art_events = []

    # 2. 若未传 music_clusters，轻量查当日听歌簇用于挂载播放胶囊
    m_clusters = music_clusters
    if m_clusters is None:
        try:
            m_prov = domain_registry.get_music_analytics_providers()
            if m_prov and m_prov.techo_plays_fn is not None:
                play_rows = await m_prov.techo_plays_fn(conn, lo, tail, 250)
            else:
                play_rows = await music_projection.plays_in_window_from_events(conn, sealer, lo, tail, limit=250)
            m_clusters = cluster_music_behavior(play_rows, tz, anchor=day)
        except Exception:  # noqa: BLE001
            m_clusters = []

    used_songs: set[str] = set()
    used_imgs: set[int] = set()
    prev_end: int | None = None
    for ch in chapters:
        span = _monotonic_chapter_span(str(ch.get("time") or ""), prev_end)
        if span is None:
            continue
        c_lo, c_hi = span
        prev_end = c_hi
        artifacts: list[dict[str, Any]] = []

        # 优先挂本时段画桌/曲绘缩略图（取该时段最新一张，最接近定稿）
        matched_arts = [a for a in art_events if c_lo - 10 <= a["_min"] <= c_hi + 10 and a["image_id"] not in used_imgs]
        if matched_arts:
            pick_art = matched_arts[-1]
            used_imgs.add(pick_art["image_id"])
            artifacts.append({k: v for k, v in pick_art.items() if not k.startswith("_")})

        # 再挂本时段代表歌曲胶囊（优先循环多或重叠度最高的听歌簇）
        best_cluster = None
        best_score = 0
        for mc in (m_clusters or []):
            top_s = mc.get("_top_song")
            if not isinstance(top_s, dict) or not top_s.get("song_id"):
                continue
            if top_s["song_id"] in used_songs:
                continue
            ms, me = int(mc.get("_start_min", -1)), int(mc.get("_end_min", -1))
            if ms < 0:
                continue
            if me >= c_lo - 10 and ms <= c_hi + 10:
                overlap = max(1, min(me, c_hi) - max(ms, c_lo) + 1)
                score = overlap + int(top_s.get("plays", 1)) * 20
                if score > best_score:
                    best_score = score
                    best_cluster = mc
        if best_cluster is not None:
            top_s = best_cluster["_top_song"]
            used_songs.add(top_s["song_id"])
            artifacts.append({
                "kind": "song",
                "song_id": top_s["song_id"],
                "title": str(top_s["title"])[:40],
                "artist": str(top_s.get("artist") or "")[:32],
                "plays": int(top_s.get("plays") or 1),
                "mode": str(best_cluster.get("listening_mode") or ""),
            })

        if artifacts:
            ch["artifacts"] = artifacts[:2]
    return chapters


async def build_calibration_summary(
    conn: asyncpg.Connection,
    sealer: Sealer,
    day: date,
    *,
    lookback_days: int = 30,
) -> dict[str, Any]:
    """汇总近 30 天「猜中了 / 想歪了」统计与可查看/可撤销的误判校准备忘。"""
    rows = await conn.fetch(
        """SELECT on_date, techo_sealed FROM daily_reviews
           WHERE on_date >= $1 AND on_date <= $2 AND techo_sealed <> ''
           ORDER BY on_date DESC LIMIT 35""",
        day - timedelta(days=lookback_days),
        day + timedelta(days=2),
    )
    spot_on = 0
    off_mark = 0
    rules: list[dict[str, Any]] = []
    for r in rows:
        obj_txt = _safe_open(sealer, r["techo_sealed"])
        if not obj_txt:
            continue
        try:
            obj = json.loads(obj_txt)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        d_iso = r["on_date"].isoformat()
        targets: list[tuple[str, str, str, dict[str, Any]]] = []
        for ch in (obj.get("chapters") or []):
            if isinstance(ch, dict) and isinstance(ch.get("feedback"), dict):
                targets.append((str(ch.get("id") or ""), str(ch.get("time") or ""), str(ch.get("guess") or ""), ch["feedback"]))
        if isinstance(obj.get("overall_feedback"), dict):
            targets.append(("overall", "全天整体", str(obj.get("overall_guess") or ""), obj["overall_feedback"]))
        for hist in (obj.get("corrections_history") or []):
            if isinstance(hist, dict) and str(hist.get("note") or hist.get("truth") or "").strip():
                rules.append({
                    "date": d_iso,
                    "target_id": str(hist.get("target_id") or "history"),
                    "time": str(hist.get("time") or "")[:32],
                    "old_guess": str(hist.get("old_guess") or "")[:120],
                    "truth": str(hist.get("note") or hist.get("truth") or "")[:240],
                    "at": str(hist.get("at") or ""),
                })
        for tid, slot_lbl, g_txt, fb in targets:
            v = fb.get("verdict")
            if v == "spot_on":
                spot_on += 1
            elif v == "off_mark":
                off_mark += 1
                note = str(fb.get("note") or "").strip()
                if note:
                    rules.append({
                        "date": d_iso,
                        "target_id": tid,
                        "time": slot_lbl[:32],
                        "old_guess": g_txt[:120],
                        "truth": note[:240],
                        "at": str(fb.get("at") or ""),
                    })
    total = spot_on + off_mark
    return {
        "window_days": lookback_days,
        "spot_on": spot_on,
        "off_mark": off_mark,
        "total": total,
        "hit_rate": round(spot_on / total, 2) if total > 0 else None,
        "rules": rules[:12],
    }


async def build_cross_day_patterns(
    conn: asyncpg.Connection,
    sealer: Sealer,
    day: date,
    tz: ZoneInfo,
    *,
    lookback_days: int = 30,
) -> list[dict[str, Any]]:
    """纯数据统计近 30 天跨天行为规律；仅在样本充分且差异显著时输出（0～3 条），绝不硬凑。"""
    patterns: list[dict[str, Any]] = []
    start_d = day - timedelta(days=lookback_days - 1)

    # 1. 读取近 30 天 life_days（睡眠、入睡钟点、午睡、步数）
    days_data: dict[date, dict[str, Any]] = {}
    try:
        rows = await conn.fetch(
            """SELECT local_day, features_sealed FROM life_days
               WHERE tz_id = $1 AND local_day >= $2 AND local_day <= $3
               ORDER BY local_day ASC""",
            tz.key, start_d, day,
        )
        for r in rows:
            txt = _safe_open(sealer, r["features_sealed"])
            if not txt:
                continue
            try:
                feat = json.loads(txt)
            except ValueError:
                continue
            if isinstance(feat, dict):
                days_data[r["local_day"]] = feat
    except Exception:  # noqa: BLE001
        days_data = {}

    if days_data:
        # 规律 A：熬夜（入睡 >= 02:00 或主睡眠 < 5.5h）后的次日补觉/午睡模式
        late_days = 0
        next_day_naps: list[float] = []
        for d, feat in sorted(days_data.items()):
            sl = feat.get("sleep") or {}
            bed_m = sl.get("bedtime_min")
            hrs = sl.get("hours")
            is_late = (isinstance(bed_m, (int, float)) and bed_m >= 120) or (isinstance(hrs, (int, float)) and 0 < hrs < 5.5)
            if not is_late:
                continue
            nxt = days_data.get(d + timedelta(days=1))
            if nxt is None:
                continue
            late_days += 1
            nxt_sl = nxt.get("sleep") or {}
            nap_h = float(nxt_sl.get("nap_hours") or 0.0)
            # 也把当天白天长睡（如熬通宵下午才睡）算进补觉
            same_nap = float(sl.get("nap_hours") or 0.0)
            eff_nap = max(nap_h, same_nap)
            if eff_nap >= 1.0:
                next_day_naps.append(eff_nap)
        if late_days >= 3 and len(next_day_naps) / late_days >= 0.6:
            avg_nap = round(statistics.mean(next_day_naps), 1)
            patterns.append({
                "id": "late_nap",
                "text": f"熬夜后多半会靠白天补觉回血，平均要补 {avg_nap} 小时。",
                "evidence": f"近{lookback_days}天 {late_days} 次晚睡/短睡里，有 {len(next_day_naps)} 次出现 ≥1h 补觉",
            })

        # 规律 B：出门步数（>=5000）vs 宅家（<2500）的夜间入睡时间差
        # 按工作日/周末分层对照（Mantel-Haenszel 调和加权 + 反方向拦截 + 显式例外天数），防止仅因作息混杂报出伪相关。
        strata: dict[str, tuple[list[float], list[float]]] = {"weekday": ([], []), "weekend": ([], [])}
        for d, feat in sorted(days_data.items()):
            steps_v = ((feat.get("metrics") or {}).get("steps") or {}).get("value")
            if not isinstance(steps_v, (int, float)):
                continue
            nxt = days_data.get(d + timedelta(days=1))
            nxt_bed = ((nxt or {}).get("sleep") or {}).get("bedtime_min")
            if not isinstance(nxt_bed, (int, float)) or not (-360 <= nxt_bed <= 420):
                continue
            bucket = strata["weekend" if d.weekday() >= 5 else "weekday"]
            if steps_v >= 5000:
                bucket[0].append(float(nxt_bed))
            elif steps_v < 2500:
                bucket[1].append(float(nxt_bed))
        valid_strata: list[tuple[str, float, float, list[float], list[float]]] = []
        for s_name, (act, hom) in strata.items():
            if len(act) >= 2 and len(hom) >= 2:
                w = (len(act) * len(hom)) / (len(act) + len(hom))
                delta = statistics.median(hom) - statistics.median(act)
                valid_strata.append((s_name, w, delta, act, hom))
        total_act = sum(len(x[3]) for x in valid_strata)
        total_hom = sum(len(x[4]) for x in valid_strata)
        if valid_strata and total_act >= 3 and total_hom >= 3:
            w_sum = sum(x[1] for x in valid_strata)
            diff_min = sum(x[1] * x[2] for x in valid_strata) / w_sum
            # 若工作日与周末两层都足够且方向明显相反（均 ≥20min 反向），视为存在显著异质性，不强行合并下结论
            opposite = (
                len(valid_strata) == 2
                and (valid_strata[0][2] * valid_strata[1][2] < 0)
                and min(abs(valid_strata[0][2]), abs(valid_strata[1][2])) >= 20
            )
            if not opposite and 35 <= abs(diff_min) <= 240:
                earlier_or_later = "早" if diff_min > 0 else "晚"
                exceptions = 0
                for _, _, _, act, hom in valid_strata:
                    hom_med = statistics.median(hom)
                    if diff_min > 0:
                        exceptions += sum(1 for b in act if b > hom_med)
                    else:
                        exceptions += sum(1 for b in act if b < hom_med)
                stratum_names = {"weekday": "工作日", "weekend": "周末"}
                scope_label = "同为" + "/".join(stratum_names[x[0]] for x in valid_strata) + "内对照"
                patterns.append({
                    "id": "steps_bedtime",
                    "text": f"出门走动超过 5000 步的日子，当晚入睡中位数比宅家日{earlier_or_later}约 {_fmt_min_delta(diff_min)}。",
                    "evidence": f"{scope_label}：{total_act} 个出门日 vs {total_hom} 个宅家日（其中 {exceptions} 天例外，已排除工作日/周末混杂与白天补觉）",
                })

    # 规律 C：近 30 天听歌习惯（背景自动连播占比 + 最高单曲循环）
    try:
        lo_30 = datetime.combine(start_d, datetime.min.time(), tz)
        hi_30 = datetime.combine(day + timedelta(days=1), datetime.min.time(), tz)
        m_prov = domain_registry.get_music_analytics_providers()
        if m_prov and m_prov.techo_lookback_stats_fn is not None:
            m_stat = await m_prov.techo_lookback_stats_fn(conn, lo_30, hi_30)
        else:
            ev_plays = await music_projection.plays_in_window_from_events(conn, sealer, lo_30, hi_30, limit=5000)
            c_top: Counter[tuple[str, str]] = Counter((p["title"], p["artist"]) for p in ev_plays if p["title"])
            top_pair = sorted(c_top.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:1]
            m_stat = {
                "total": len(ev_plays),
                "auto_n": sum(1 for p in ev_plays if p.get("started_by") == "auto"),
                "skip_n": sum(1 for p in ev_plays if p.get("outcome") == "skipped"),
                "top_song": {"title": top_pair[0][0][0], "artist": top_pair[0][0][1], "n": top_pair[0][1]} if top_pair else None,
            }
        total_p = int((m_stat or {}).get("total") or 0)
        if total_p >= 25:
            auto_pct = round(int((m_stat or {}).get("auto_n") or 0) * 100 / total_p)
            top_song = (m_stat or {}).get("top_song")
            top_part = f"，播得最多的是《{top_song['title']}》（{int(top_song['n'])} 次）" if top_song and int(top_song["n"]) >= 4 else ""
            if auto_pct >= 65:
                patterns.append({
                    "id": "music_bg",
                    "text": f"近 {lookback_days} 天听歌大多是挂着自动连播当背景音{top_part}。",
                    "evidence": f"共 {total_p} 次播放，{auto_pct}% 为自动接播",
                })
            elif top_song and int(top_song["n"]) >= 8:
                patterns.append({
                    "id": "music_top",
                    "text": f"近 {lookback_days} 天最常循环的歌是《{top_song['title']}》（播了 {int(top_song['n'])} 次）。",
                    "evidence": f"近{lookback_days}天共播放 {total_p} 次",
                })
    except Exception:  # noqa: BLE001
        pass

    return patterns[:3]
