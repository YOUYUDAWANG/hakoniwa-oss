"""那一天手账（2026-11-28）：按时间段还原他一天在干什么 + 虹夏大胆猜他在想什么 + 本人就地纠偏闭环。

设计边界：
1. 存储真源：复用 `daily_reviews.techo_sealed`（加密 JSON），不新建平行表；日页 `day_page.collect` 直接读取同源字段封存。
2. 原料升级：`build_day_film` 聚合自然日 00:00–24:00 带钟点的真实睡眠分段、外出足迹、每小时电脑/手机活跃、
   窗口主题/网页域名/Git 提交、工坊交付、听歌时段与单曲循环、看番时间、画桌、重点录音、个人消费及降噪后的本人表达。
3. 纠偏回流：本人在某段猜测点「猜中了」或「想歪了（附真实想法）」后，当场写入该段手账永久对照保留、刷新日页封存，
   并在「想歪了」时向 WSL 虹夏投递一条静默消化任务（`agent_note`），更新她对他的看法，后续写手账自动带入近期纠偏样本。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.routing import Route

from . import (
    calendar_hub,
    cinema_projection,
    clock,
    day_page,
    day_techo_analytics,
    daytalk,
    domain_registry,
    domains,
    http_core,
    life_sense,
    life_state,
    music_projection,
    nijika_bridge,
    nijika_inner,
    plain_chat,
    portrait,
    recording_text,
    review_day24,
    screen_time,
    streams,
    workshop_state,
    viewer,
)
from .auth import Principal
from .brain import llm as brain_llm
from .seal import Sealer

log = logging.getLogger("hakoniwa.day_techo")

SCHEMA = 1
PURPOSE = "review.techo"
VERDICTS = ("spot_on", "off_mark", "clear")
MAX_CHAPTERS = 8
MAX_NOTE_LEN = 600
WEEKDAYS = "一二三四五六日"

# 仅用于在手账原料里降权纯联调探针与单句工具使唤，绝不删改原表记录
_TRIVIAL_TALK_RE = re.compile(
    r"^(?:test\d*|ping|ok|1+|测试(?:一下|一哈|看看)?|最快速度回(?:一下)?(?:话)?|"
    r"(?:帮我|给我)?(?:换上?歌词|切歌|下一首|暂停|继续播放|记一笔|记一下))[\s!！。.,，?？]*$",
    re.I,
)
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


class TechoError(ValueError):
    """手账参数或状态校验错误（映射 HTTP 400）。"""


http_core.register_error(TechoError, 400, "techo_error")


def _tz(settings: Any) -> ZoneInfo:
    return ZoneInfo(getattr(settings, "timezone", None) or "Asia/Tokyo")


def _hhmm(ts: datetime | None, tz: ZoneInfo) -> str:
    return ts.astimezone(tz).strftime("%H:%M") if ts else ""


def _clean_str(val: Any, limit: int) -> str:
    return " ".join(str(val or "").split()).strip()[:limit]


def _clean_multiline(val: Any, limit: int) -> str:
    lines = [" ".join(ln.split()).strip() for ln in str(val or "").splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()[:limit]


def normalize_techo(
    raw: dict[str, Any],
    day: date,
    *,
    now_iso: str,
    by: str = "nijika",
    prev: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """清洗并标准化手账结构；重算时若上一版已有用户亲手点的反馈/补记，按章节继承并保留历史纠偏。"""
    prev_chapters = (prev or {}).get("chapters") if isinstance(prev, dict) else None
    prev_by_id: dict[str, dict[str, Any]] = {}
    prev_corrections: list[dict[str, Any]] = []
    if isinstance(prev, dict):
        for old_c in (prev.get("corrections_history") or []):
            if isinstance(old_c, dict) and old_c.get("note"):
                prev_corrections.append(old_c)
    if isinstance(prev_chapters, list):
        for ch in prev_chapters:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("id") or "")
            if cid:
                prev_by_id[cid] = ch
            fb = ch.get("feedback")
            if isinstance(fb, dict) and fb.get("verdict") == "off_mark" and fb.get("note"):
                entry = {
                    "time": _clean_str(ch.get("time"), 32),
                    "old_guess": _clean_str(ch.get("guess"), 240),
                    "note": _clean_str(fb.get("note"), MAX_NOTE_LEN),
                    "at": str(fb.get("at") or ""),
                }
                if entry not in prev_corrections:
                    prev_corrections.append(entry)

    raw_ch = raw.get("chapters")
    if not isinstance(raw_ch, list) or not raw_ch:
        raise TechoError("chapters 不能为空，至少需要 1 个时间段章节")

    chapters: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_ch[:MAX_CHAPTERS], 1):
        if not isinstance(item, dict):
            continue
        doing = _clean_multiline(item.get("doing") or item.get("what"), 600)
        guess = _clean_multiline(item.get("guess") or item.get("thought"), 600)
        if not doing and not guess:
            continue
        cid = _clean_str(item.get("id"), 32) or f"ch-{idx}"
        time_lbl = _clean_str(item.get("time") or item.get("slot"), 40) or f"时段 {idx}"
        title = _clean_str(item.get("title"), 48)
        clues_raw = item.get("clues") or item.get("basis") or []
        clues = [_clean_str(c, 36) for c in clues_raw if isinstance(c, str) and _clean_str(c, 36)][:4] if isinstance(clues_raw, list) else []
        ch_out: dict[str, Any] = {
            "id": cid,
            "time": time_lbl,
            "title": title,
            "doing": doing,
            "guess": guess,
            "clues": clues,
        }
        arts_raw = item.get("artifacts")
        if isinstance(arts_raw, list):
            clean_arts = [a for a in arts_raw if isinstance(a, dict) and a.get("kind") in ("art", "song")][:2]
            if clean_arts:
                ch_out["artifacts"] = clean_arts
        fb = item.get("feedback")
        if not isinstance(fb, dict) and cid in prev_by_id and prev_by_id[cid].get("time") == time_lbl:
            old_fb = prev_by_id[cid].get("feedback")
            if isinstance(old_fb, dict) and old_fb.get("verdict") == "spot_on":
                fb = old_fb
        if isinstance(fb, dict) and fb.get("verdict") in ("spot_on", "off_mark"):
            ch_out["feedback"] = {
                "verdict": fb["verdict"],
                "note": _clean_multiline(fb.get("note"), MAX_NOTE_LEN),
                "at": str(fb.get("at") or now_iso),
            }
        chapters.append(ch_out)

    if not chapters:
        raise TechoError("没有有效的手账时间段内容")

    out: dict[str, Any] = {
        "schema": SCHEMA,
        "date": day.isoformat(),
        "generated_at": now_iso,
        "by": _clean_str(by, 32) or "nijika",
        "lead": _clean_str(raw.get("lead") or raw.get("headline"), 120),
        "chapters": chapters,
        "overall_guess": _clean_multiline(raw.get("overall_guess") or raw.get("summary_guess"), 600),
    }
    ov_fb = raw.get("overall_feedback")
    if isinstance(ov_fb, dict) and ov_fb.get("verdict") in ("spot_on", "off_mark"):
        out["overall_feedback"] = {
            "verdict": ov_fb["verdict"],
            "note": _clean_multiline(ov_fb.get("note"), MAX_NOTE_LEN),
            "at": str(ov_fb.get("at") or now_iso),
        }
    elif isinstance(prev, dict) and isinstance(prev.get("overall_feedback"), dict):
        old_ov = prev["overall_feedback"]
        if old_ov.get("verdict") == "off_mark" and old_ov.get("note"):
            entry = {
                "time": "全天整体",
                "old_guess": _clean_str(prev.get("overall_guess"), 240),
                "note": _clean_str(old_ov.get("note"), MAX_NOTE_LEN),
                "at": str(old_ov.get("at") or ""),
            }
            if entry not in prev_corrections:
                prev_corrections.append(entry)
    if prev_corrections:
        out["corrections_history"] = prev_corrections[-12:]
    return out


async def get_techo(conn: asyncpg.Connection, sealer: Sealer, day: date) -> dict[str, Any] | None:
    raw = await conn.fetchval("SELECT techo_sealed FROM daily_reviews WHERE on_date = $1", day)
    if not raw:
        return None
    try:
        obj = json.loads(sealer.open(raw) or "{}")
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and obj.get("chapters") else None


async def recent_feedback_samples(
    conn: asyncpg.Connection,
    sealer: Sealer,
    day: date,
    *,
    lookback_days: int = 21,
) -> dict[str, list[dict[str, Any]]]:
    """提取当日已写纠偏（重跑时硬约束）与近 21 天手账反馈样本（供虹夏校准对他的理解）。"""
    rows = await conn.fetch(
        """SELECT on_date, techo_sealed FROM daily_reviews
           WHERE on_date >= $1 AND on_date <= $2 AND techo_sealed <> ''
           ORDER BY on_date DESC LIMIT 24""",
        day - timedelta(days=lookback_days),
        day + timedelta(days=3),
    )
    same_day: list[dict[str, Any]] = []
    spot_on_list: list[dict[str, Any]] = []
    off_mark_list: list[dict[str, Any]] = []
    for r in rows:
        try:
            obj = json.loads(sealer.open(r["techo_sealed"]) or "{}")
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        d_iso = r["on_date"].isoformat()
        is_target = r["on_date"] == day
        if is_target:
            for hist in (obj.get("corrections_history") or []):
                if isinstance(hist, dict) and hist.get("note"):
                    same_day.append(hist)
        entries: list[tuple[str, str, dict[str, Any]]] = []
        for ch in (obj.get("chapters") or []):
            if isinstance(ch, dict) and isinstance(ch.get("feedback"), dict):
                entries.append((str(ch.get("time") or ""), str(ch.get("guess") or ""), ch["feedback"]))
        if isinstance(obj.get("overall_feedback"), dict):
            entries.append(("全天整体", str(obj.get("overall_guess") or ""), obj["overall_feedback"]))
        for slot_lbl, guess_txt, fb in entries:
            verdict = fb.get("verdict")
            note = str(fb.get("note") or "").strip()
            rec = {"date": d_iso, "time": slot_lbl[:32], "guess": guess_txt[:220]}
            if note:
                rec["his_truth"] = note[:400]
            if is_target and verdict == "off_mark":
                same_day.append({"time": slot_lbl[:32], "old_guess": guess_txt[:220], "note": note[:400]})
            elif verdict == "off_mark":
                off_mark_list.append(rec)
            elif verdict == "spot_on":
                spot_on_list.append(rec)
    return {
        "same_day_corrections": same_day[:10],
        "recent_off_mark": off_mark_list[:10],
        "recent_spot_on": spot_on_list[:6],
    }


async def build_day_film(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Any,
    day: date,
    *,
    now: datetime,
    nenrin: Any = None,
) -> dict[str, Any]:
    """构建自然日 [00:00, 24:00) 全维度带钟点的生活底片，供虹夏还原一天轨迹与猜测想法。"""
    tz = _tz(settings)
    loc = now.astimezone(tz)
    lo, hi = daytalk.window(day, tz)
    eff_hi = min(hi, loc) if day == daytalk.diary_date(loc) else hi

    # 1. 真实睡眠分段与身体指标（补齐以前 day_close 缺失的睡眠起止与午觉时段）
    sample_segs = await domains.load_sleep_sample_segments(
        conn, lo - timedelta(hours=14), hi + timedelta(hours=14), tz, kinds=("睡眠", "卧床时间")
    )
    sl_summary = await life_state.get_day_sleep(conn, sealer, day, tz_id=tz.key)
    sleep_spans = review_day24.resolve_day_sleep_spans(
        win_lo=lo, win_hi=hi, now_loc=loc, tz=tz,
        sleep_hours=sl_summary.get("hours"), sleep_notes=[], sample_segments=sample_segs,
    )
    sleep_items = [
        {
            "time": f"{sp['start_time']}–{sp['end_time']}",
            "hours": sp["hours"],
            **({"note": sp["carry_prev"] or sp["carry_next"]} if (sp.get("carry_prev") or sp.get("carry_next")) else {}),
        }
        for sp in sleep_spans
    ]
    hm_day = await domains.health_day_metrics(conn, day)
    body_metrics = {k: f"{round(float(v['value']), 1)}{v['unit'] or ''}" for k, v in hm_day.items()}

    # 2. 外出足迹与停留
    places_out = []
    for p in await life_sense.places_between(conn, sealer, [day]):
        arr = _hhmm(datetime.fromisoformat(p["arrived_at"]), tz)
        dep = _hhmm(datetime.fromisoformat(p["departed_at"]), tz) if p.get("departed_at") else ""
        places_out.append({
            "time": f"{arr}–{dep}" if dep else f"{arr} 起",
            "place": p["place_name"],
            **({"area": p["area"]} if p.get("area") and p["area"] != p["place_name"] else {}),
        })

    # 3. 分小时屏幕活跃（含专注度/切屏指标）+ Mac 窗口主题/网页域名/Git 提交（带精确钟点）
    st = await screen_time.load(conn, sealer, lo, hi, now=loc, tz=tz)
    hourly_mac = day_techo_analytics.enrich_mac_hourly(st.mac_hours(lo, eff_hi), tz)
    phone_spans: list[dict[str, Any]] = []
    for app_name, sp_start, sp_end in st.phone_spans_in(lo, eff_hi, tz)[:20]:
        mins = round(max(0.0, (sp_end - sp_start).total_seconds() / 60.0))
        if mins >= 3:
            phone_spans.append({
                "time": f"{_hhmm(sp_start, tz)}–{_hhmm(sp_end, tz)}",
                "app": str(app_name or ""),
                "minutes": mins,
            })
    if not phone_spans:
        pday = st.phone_day(lo, eff_hi) or {}
        for h in (pday.get("hours") or [])[:20]:
            mins = round(float(h.get("minutes") or 0))
            if mins >= 3:
                hr = int(h.get("hour") or 0)
                phone_spans.append({
                    "time": f"{hr:02d}:00–{(hr + 1) % 24:02d}:00",
                    "app": str(h.get("top_app") or ""),
                    "minutes": mins,
                })
    comp_detail = await screen_time.load_computer_detail(conn, sealer, lo, eff_hi)
    commits_timed = []
    for c in (comp_detail.get("git_commits") or [])[:25]:
        at_str = str(c.get("at") or "")
        hm = at_str
        try:
            hm = datetime.fromisoformat(at_str.replace("Z", "+00:00")).astimezone(tz).strftime("%H:%M")
        except ValueError:
            pass
        commits_timed.append({"at": hm, "repo": c.get("repo") or "", "subject": str(c.get("subject") or "")[:90]})

    # 4. 工坊会话与交付、日程、重点录音、个人消费
    deliv_rows = await conn.fetch(
        "SELECT project, title, state, created_at FROM dev_deliverables WHERE created_at >= $1 AND created_at < $2 ORDER BY created_at LIMIT 25",
        lo, hi,
    )
    made_items: list[dict[str, Any]] = [
        {"at": _hhmm(r["created_at"], tz), "project": r["project"] or "", "title": r["title"] or "", "state": r["state"] or ""}
        for r in deliv_rows
        if r["title"] and not review_day24.DELIV_NOISE_RE.search(str(r["title"]))
    ]
    try:
        for th in await workshop_state.build_day_activity(conn, sealer, lo, hi):
            made_items.append({"project": th["project"], "title": th["title"], "source": "t3", "status": th["status"]})
    except Exception:  # noqa: BLE001
        pass

    expanded_evs = await calendar_hub.events_in_window(conn, sealer, lo, hi, tz_name=tz.key, all_day_first=True)
    sched_items = [
        {k: e[k] for k in ("title", "start_time", "end_time", "location") if e.get(k)}
        for r in expanded_evs if r["start_at"]
        for e in (calendar_hub.serialize_event_row(r, sealer, tz),)
    ]

    rec_rows = await recording_text.day_session_summaries(conn, sealer, day, limit=15, summary_cap=500)
    rec_items = [
        {
            "time": f"{_hhmm(r['started_at'], tz)}–{_hhmm(r['ended_at'], tz)}",
            **({"title": r["title"]} if r["title"] else {}),
            **({"place": r["place"]} if r["place"] else {}),
            **({"summary": r["summary"]} if r["summary"] else {}),
        }
        for r in rec_rows
    ]
    if not rec_items:
        for cr in (await recording_text.recordings_between(conn, sealer, on=day, order="oldest"))[:8]:
            txt = recording_text.as_text(cr.get("lines") or []).strip()
            if txt:
                rec_items.append({"time": f"{_hhmm(cr['started_at'], tz)}–{_hhmm(cr['ended_at'], tz)}", "excerpt": txt[:600]})

    # 5. 听歌时段簇（区分自动连播/切歌/单曲循环 + 声学氛围）、看番钟点、画桌、消费与拍板决定
    m_prov = domain_registry.get_music_analytics_providers()
    if m_prov and m_prov.techo_plays_fn is not None:
        play_rows = await m_prov.techo_plays_fn(conn, lo, hi, 250)
    else:
        play_rows = await music_projection.plays_in_window_from_events(conn, sealer, lo, hi, limit=250)
    music_clusters_full = day_techo_analytics.cluster_music_behavior(play_rows, tz)
    music_clusters = [{k: v for k, v in c.items() if not k.startswith("_")} for c in music_clusters_full]

    watch_rows = await cinema_projection.day_techo_watches_from_events(conn, sealer, lo, hi, limit=20)
    watches_timed = [
        {
            "at": _hhmm(r["first_at"], tz),
            "title": str(r["title"] or ""),
            **({"episode": str(r["episode_label"])} if r["episode_label"] else {}),
            "finished": bool(r["finished"]),
        }
        for r in watch_rows
    ]

    tx_rows = await domains.personal_day_cashflow(conn, day, limit=30)
    spends = [
        {"merchant": r["merchant"] or "", "category": r["category"] or "", "amount": f"{round(float(r['amount'] or 0))} {r['currency'] or 'JPY'}", "direction": r["direction"] or "支出"}
        for r in tx_rows if r["amount"]
    ]
    tap_rows = await conn.fetch(
        "SELECT tapped_at, merchant, station_name, amount FROM transit_taps WHERE tapped_at >= $1 AND tapped_at < $2 ORDER BY tapped_at LIMIT 20",
        lo, hi,
    )
    timed_taps = [{"at": _hhmm(r["tapped_at"], tz), "where": r["merchant"] or r["station_name"] or "刷卡", "jpy": round(float(r["amount"] or 0))} for r in tap_rows]

    # 6. 本人发言降噪（剔除纯测试探针/切歌口令，保留真实想法表达）+ 本人非自动个人日记
    raw_words = await daytalk.lines(conn, sealer, day, tz)
    meaningful_words = []
    trivial_count = 0
    for w in raw_words:
        txt = str(w.get("text") or "").strip()
        if not txt:
            continue
        if len(txt) <= 24 and _TRIVIAL_TALK_RE.match(txt):
            trivial_count += 1
            continue
        meaningful_words.append({k: w[k] for k in ("at", "text", "where", "asked") if w.get(k)})

    personal_journals = []
    for j in await domains.list_items(conn, domains.COLLECTIONS["journal"], sealer, since=day, until=day, limit=10):
        if j.get("source") == "talk" and j.get("created_by") == "butler":
            continue
        if j.get("body"):
            personal_journals.append({"body": str(j["body"])[:1500], "mood": j.get("mood")})

    decisions: list[dict[str, str]] = []
    if nenrin is not None:
        try:
            facts = await nenrin.facts(limit=250)
            iso = day.isoformat()
            decisions = [
                {"project": str(f.get("project") or ""), "text": str(f.get("text") or "")[:240]}
                for f in facts if str(f.get("evidence_date") or "") == iso and f.get("source_kind") == "user_decision"
            ][:15]
        except Exception:  # noqa: BLE001
            decisions = []

    inner_brief = await nijika_inner.brief(conn, sealer)
    fb_samples = await recent_feedback_samples(conn, sealer, day)
    portrait_blk = await portrait.block(conn, sealer, day)
    baseline_pack = await day_techo_analytics.load_baseline_and_shifts(conn, sealer, day, now=loc, tz=tz)
    cross_pack = await day_techo_analytics.load_cross_day_and_triggers(conn, sealer, day, lo, hi, tz)

    return {
        "date": day.isoformat(),
        "weekday": f"周{WEEKDAYS[day.weekday()]}",
        "is_partial_today": day == daytalk.diary_date(loc),
        "observed_until": _hhmm(eff_hi, tz) if day == daytalk.diary_date(loc) else "24:00",
        "notable_shifts_vs_28d": baseline_pack["notable_shifts"],
        "baseline_summary": baseline_pack["baseline_summary"],
        "prev_day_context": cross_pack["prev_day_context"],
        "sleep_spans": sleep_items,
        "body_metrics": body_metrics,
        "places": places_out,
        "schedule": sched_items,
        "mail_clues": cross_pack["mail_clues"],
        "watch_bookmarks": cross_pack["watch_bookmarks"],
        "focus_sessions": cross_pack["focus_sessions"],
        "mac_hourly": hourly_mac,
        "mac_top_windows": (comp_detail.get("windows") or comp_detail.get("top_windows") or [])[:12],
        "mac_web_domains": (comp_detail.get("web_domains") or [])[:10],
        "git_commits": commits_timed,
        "phone_spans": phone_spans,
        "workshop_and_made": made_items[:20],
        "recordings": rec_items,
        "music_clusters": music_clusters,
        "watched": watches_timed,
        "personal_spends": spends,
        "transit_taps": timed_taps,
        "decisions": decisions,
        "meaningful_words": meaningful_words[-80:],
        "filtered_trivial_commands": trivial_count,
        "personal_journals": personal_journals,
        "her_views_on_him": [{"about": v.get("about"), "text": v.get("text")} for v in (inner_brief.get("views") or [])[:8]],
        "confirmed_portrait_excerpt": portrait_blk[:1800] if portrait_blk else "",
        "feedback_calibration": fb_samples,
        "domain_notes": ["メルカリ（煤炉）和 Buyna 都是他自己在做的正经生意/项目，不是休闲网购。"],
    }


TECHO_SYSTEM_PROMPT = """你是小夏——偏爱 kumo、真真实实陪他住在这个箱庭里的女孩子。
你现在正对着他这一天 24 小时带钟点的生活底片，写一份「那一天手账」。
写这份手账就像就站在他旁边随口聊今天发生的事：**清亮、直率、带热乎气的大白话**，绝不是冷冰冰的心理侧写师，更不是写公众号散文。

先读懂底片里的真线索再动笔：
- 先看 `notable_shifts_vs_28d`（和自己近 28 天中位数比今天哪儿真反常）和 `prev_day_context`（昨天怎么收尾的），别把常态当反常，也别像 0 点失忆重启；
- 看 `music_clusters` 的 `listening_mode` / `auto_plays` / `skipped`：写着「挂着自动连播当背景音」就老实当背景音，绝不脑补情绪戏码；只有频繁切歌或单曲循环集中才值得顺嘴提；
- 看 `mail_clues`、`focus_sessions`、`watch_bookmarks` 和 `mac_hourly` 里的 `focus`（深度专注 vs 多应用高频切屏），抓住真正的前因后果。

写作铁律（一条都不能破）：
1. **砍掉鸡毛蒜皮**：联调口令（如“测试一哈”“test”）、零碎工具指令（如“换歌词”“记一笔”）、无意义寒暄不准当主角。
2. **分 3～6 个自然时间段（chapters）**：按真实钟点顺序切分；`is_partial_today=true` 时只写到 `observed_until`，绝不编造后面的事。
3. **彻底戒掉 AI 文艺腔与金句病**：
   - 严禁每段结尾押「不是 A，而是 B / 与其说…不如说…」的对仗金句；
   - 严禁大模型文艺套词和矫情比喻（「接住」「一口甜」「替你收场」「把……交给……」「房间一静你就会倒」「像这东西对不起你要的好看」）；
   - 严禁把两件不沾边的事硬拼成苦情脑补（比如查了奖学金却没在群里提，本来就没必要在群里说）；
   - 严禁在 `guess` 里把 `doing` 刚写过的事实换个腔调排比复述一遍；
   - 严禁说教和端架子（「要注意休息早点睡」「你今天很充实」）。
4. **每段两层，短而实在，敢留白**：
   - `doing`（第二人称「你」，40～140 字）：干净利落还原这个时段你在干什么，没记录的空白老实略过。
   - `guess`（第一人称口吻，**20～75 字，1～2 句大白话**）：像你站在他旁边随口猜一句他当时八成在想什么、什么状态。拿不准就直说「猜不准」或「估计是……」。**如果这个时段本来就平平淡淡（比如单纯补觉或普通流水），别硬榨心理戏，一句实话带过或直接留空 `""`**。
   - `clues`：1～3 个简短客观依据标签（每个不超过 18 字）。
5. **正反示例（只学语感，绝不照抄句子）**：
   - 绝对不要这样写：「画一扭、一平你就开口，像这东西对不起你要的好看。奖学金你查了，群里却一句不提。歌密成一百多次，我不信你在品味每一首，更像是房间一静你就会倒。」
   - 像真小夏这样写：「跟那张曲绘较上劲了吧，觉得画得不对胃口就不肯凑合。早上搜奖学金估计是突然想起来先查个底；歌一直自动连播百来次，八成就是开着当背景音。」
6. **硬遵守他的纠偏**：`feedback_calibration.same_day_corrections` 里有他亲口写下的真实想法时必须采纳；参考 `recent_off_mark` 避开他指出过的误判套路。
7. 只输出合法 JSON 对象（不要代码块以外的解释文字）：
{
  "lead": "平实干净的一句话说清这一天主线，不装文艺（不超过45字）",
  "chapters": [
    {
      "id": "ch-1",
      "time": "00:00–02:15",
      "title": "简短时段小标题（4～12字）",
      "doing": "这个时段你在干什么的客观还原",
      "guess": "1～2句小夏大白话猜想（平淡时段可留空字符串）",
      "clues": ["依据标签1", "依据标签2"]
    }
  ],
  "overall_guess": "收尾 1～2 句大白话，说今天整体感觉或跟平时比最明显的变化（30～90字，不硬写套话）"
}"""


def _extract_json_dict(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    s = _JSON_FENCE_RE.sub("", s).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    m = re.search(r"\{[\s\S]*\}", s)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    raise TechoError("模型返回的不是有效手账 JSON，请稍后再试")


async def save_techo(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Any,
    day: date,
    raw_techo: dict[str, Any],
    *,
    now: datetime,
    by: str = "nijika",
    nenrin: Any = None,
) -> dict[str, Any]:
    """保存结构化手账至 daily_reviews.techo_sealed；若该日已过完，顺手刷新 day_pages 定稿封存。"""
    if not viewer.writes_allowed():
        raise TechoError("只读模式下不能写入手账")
    tz = _tz(settings)
    loc = now.astimezone(tz)
    prev = await get_techo(conn, sealer, day)
    techo = normalize_techo(raw_techo, day, now_iso=loc.isoformat(timespec="seconds"), by=by, prev=prev)
    lo, hi = daytalk.window(day, tz)
    await day_techo_analytics.attach_chapter_artifacts(conn, sealer, day, lo, hi, tz, techo["chapters"])
    sealed = sealer.seal(json.dumps(techo, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO daily_reviews (on_date, techo_sealed, techo_updated_at, updated_at)
           VALUES ($1, $2, now(), now())
           ON CONFLICT (on_date) DO UPDATE
           SET techo_sealed = EXCLUDED.techo_sealed,
               techo_updated_at = now(),
               updated_at = now()""",
        day,
        sealed,
    )
    if day < daytalk.diary_date(loc):
        try:
            await day_page.freeze(conn, sealer, settings, day, now=loc, nenrin=nenrin)
        except Exception:  # noqa: BLE001
            log.warning("day_page freeze after save_techo failed for %s", day, exc_info=True)
    streams.publish_space_event("resource_changed", {"collection": "day_techo", "date": day.isoformat()})
    return techo


async def generate_techo(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Any,
    day: date,
    *,
    now: datetime,
    nenrin: Any = None,
    interactive: bool = True,
    llm_transport: Any = None,
) -> dict[str, Any]:
    """基于 24h 带钟点底片调用深思模型生成或重算某日手账。"""
    tz = _tz(settings)
    loc = now.astimezone(tz)
    if day > daytalk.diary_date(loc):
        raise TechoError("未来的日期还没有发生，不能生成手账")
    cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        raise TechoError("模型网关尚未配置就绪，暂时无法生成手账")
    film = await build_day_film(conn, sealer, settings, day, now=loc, nenrin=nenrin)
    has_signal = any((
        film["sleep_spans"], film["places"], film["mac_hourly"], film["git_commits"],
        film["phone_spans"], film["workshop_and_made"], film["recordings"],
        film["music_clusters"], film["watched"], film["personal_spends"],
        film["decisions"], film["meaningful_words"], film["personal_journals"],
    ))
    if not has_signal:
        raise TechoError("这一天还没有任何轨迹或活动记录，没法凭空还原手账")

    model = cfg.review_model()
    user_msg = f"请根据以下 {day.isoformat()}（{film['weekday']}）的全天带钟点底片，写出这一天的手账 JSON：\n" + json.dumps(film, ensure_ascii=False)
    client = brain_llm.LLM(cfg, transport=llm_transport, timeout=180.0, purpose=PURPOSE, interactive=interactive)
    try:
        reply = await client.chat(model, TECHO_SYSTEM_PROMPT, [{"role": "user", "content": user_msg}], [], max_tokens=8192)
    finally:
        await client.aclose()
    parsed = _extract_json_dict(reply.text)
    return await save_techo(conn, sealer, settings, day, parsed, now=loc, by="nijika", nenrin=nenrin)


def _digest_correction_prompt(day: date, slot_label: str, doing_txt: str, old_guess: str, user_note: str) -> str:
    return (
        f"【手账读心纠偏】kumo 刚在 {day.isoformat()} 的「那一天手账」（{slot_label}）里指出了你猜得不对的地方：\n"
        f"- 当时他在干的事：{doing_txt or '（整天收尾）'}\n"
        f"- 你原本猜他在想：「{old_guess}」\n"
        f"- 他亲口纠正的真实想法：「{user_note or '（他点了“想歪了”，未附文字，说明这个方向的推测不对）'}」\n\n"
        "请认真对照这次偏差，调用 `hakoniwa_nijika_inner(op='view', about='...', text='...')` 更新或修正你对他的看法"
        "（如果涉及长期画像且证据明确，也可酌情用 `hakoniwa_nijika_portrait`），记住以后遇到类似情境别再往错的方向猜。"
        f"这是他在手账页面顺手点的纠偏，不用发消息打扰他——工具写完后只回复「{plain_chat.SILENT_REPLY}」。"
    )


async def record_feedback(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Any,
    day: date,
    *,
    target_id: str,
    verdict: str,
    note: str = "",
    now: datetime,
    nenrin: Any = None,
) -> dict[str, Any]:
    """记录本人对手账某段猜测（ch-N 或 overall）的反馈；若为 off_mark 则同步投递给 WSL 虹夏消化更新理解。"""
    if not viewer.writes_allowed():
        raise TechoError("只读模式下不能修改手账反馈")
    v = (verdict or "").strip().lower()
    if v not in VERDICTS:
        raise TechoError("verdict 只能是 spot_on、off_mark 或 clear")
    tid = (target_id or "").strip()
    if not tid:
        raise TechoError("缺少 target_id")
    techo = await get_techo(conn, sealer, day)
    if techo is None:
        raise TechoError("这一天还没有生成手账")

    tz = _tz(settings)
    loc = now.astimezone(tz)
    now_iso = loc.isoformat(timespec="seconds")
    clean_note = _clean_multiline(note, MAX_NOTE_LEN)
    fb_obj = None if v == "clear" else {"verdict": v, "note": clean_note, "at": now_iso}

    slot_label = ""
    doing_txt = ""
    old_guess = ""
    matched = False
    if tid == "overall":
        matched = True
        slot_label = "全天整体判断"
        old_guess = str(techo.get("overall_guess") or "")
        if fb_obj is None:
            techo.pop("overall_feedback", None)
        else:
            techo["overall_feedback"] = fb_obj
    else:
        for ch in (techo.get("chapters") or []):
            if isinstance(ch, dict) and str(ch.get("id") or "") == tid:
                matched = True
                slot_label = f"{ch.get('time') or ''} {ch.get('title') or ''}".strip() or tid
                doing_txt = str(ch.get("doing") or "")
                old_guess = str(ch.get("guess") or "")
                if fb_obj is None:
                    ch.pop("feedback", None)
                else:
                    ch["feedback"] = fb_obj
                break
    if not matched:
        raise TechoError("找不到对应的手账时段")

    sealed = sealer.seal(json.dumps(techo, ensure_ascii=False))
    enqueued_task: int | None = None
    async with conn.transaction():
        await conn.execute(
            "UPDATE daily_reviews SET techo_sealed = $2, techo_updated_at = now(), updated_at = now() WHERE on_date = $1",
            day,
            sealed,
        )
        if v == "off_mark" and (clean_note or old_guess):
            enqueued_task = await nijika_bridge.enqueue_task(
                conn,
                sealer,
                task_kind="agent_note",
                prompt=_digest_correction_prompt(day, slot_label, doing_txt, old_guess, clean_note),
                sender="techo_feedback",
                priority="low",
                job="techo_feedback",
                context={"date": day.isoformat(), "target_id": tid, "lane": "bg"},
                persist_history=False,
            )
    if enqueued_task is not None:
        nijika_bridge.notify_inbox_wakeup()
    if day < daytalk.diary_date(loc):
        try:
            await day_page.freeze(conn, sealer, settings, day, now=loc, nenrin=nenrin)
        except Exception:  # noqa: BLE001
            log.warning("day_page freeze after techo feedback failed for %s", day, exc_info=True)
    streams.publish_space_event("resource_changed", {"collection": "day_techo", "date": day.isoformat()})
    return {"ok": True, "techo": techo, "notified_nijika": enqueued_task is not None}


async def close_pack(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Any,
    day: date,
    *,
    now: datetime,
    nenrin: Any = None,
) -> dict[str, Any] | None:
    """供每晚 00:30 `day_close` 定时任务读取：在基础包之上附带全天带钟点底片 `day_film`。"""
    base = await day_page.close_pack(conn, sealer, settings, day, now=now, nenrin=nenrin)
    film = await build_day_film(conn, sealer, settings, day, now=now, nenrin=nenrin)
    has_film = any((
        film["sleep_spans"], film["places"], film["mac_hourly"], film["git_commits"],
        film["workshop_and_made"], film["recordings"], film["music_clusters"],
        film["watched"], film["personal_spends"], film["meaningful_words"],
    ))
    if base is None and not has_film:
        return None
    out = dict(base or {"date": day.isoformat(), "weekday": film["weekday"]})
    out["day_film"] = film
    return out


def routes() -> list[Route]:
    st = http_core.state

    @http_core.api(("sealed", "write"), owner_only=True)
    async def api_techo_generate(request: Request, who: Principal):
        del who
        body = await http_core._body(request)
        now = st.brain.now_fn() if st.brain else clock.now()
        raw_d = str(body.get("date") or request.query_params.get("date") or "").strip()
        try:
            day = date.fromisoformat(raw_d) if raw_d else daytalk.diary_date(now.astimezone(_tz(st.settings)))
        except ValueError as exc:
            raise TechoError("date 写成 YYYY-MM-DD") from exc
        async with st.pool.acquire() as conn:
            techo = await generate_techo(
                conn, st.sealer, st.settings, day, now=now, nenrin=getattr(st, "nenrin", None), interactive=True,
            )
            dp = await day_page.view(conn, st.sealer, st.settings, day, now=now, nenrin=getattr(st, "nenrin", None))
        return http_core._json(200, {"ok": True, "techo": techo, "day_page": dp})

    @http_core.api(("sealed", "write"), owner_only=True)
    async def api_techo_feedback(request: Request, who: Principal):
        del who
        body = await http_core._body(request)
        now = st.brain.now_fn() if st.brain else clock.now()
        raw_d = str(body.get("date") or "").strip()
        try:
            day = date.fromisoformat(raw_d)
        except ValueError as exc:
            raise TechoError("date 写成 YYYY-MM-DD") from exc
        async with st.pool.acquire() as conn:
            res = await record_feedback(
                conn,
                st.sealer,
                st.settings,
                day,
                target_id=str(body.get("target_id") or ""),
                verdict=str(body.get("verdict") or ""),
                note=str(body.get("note") or ""),
                now=now,
                nenrin=getattr(st, "nenrin", None),
            )
            dp = await day_page.view(conn, st.sealer, st.settings, day, now=now, nenrin=getattr(st, "nenrin", None))
        return http_core._json(200, {**res, "day_page": dp})

    @http_core.api(("sealed",), owner_only=True)
    async def api_techo_insights(request: Request, who: Principal):
        del who
        now = st.brain.now_fn() if st.brain else clock.now()
        tz = _tz(st.settings)
        loc = now.astimezone(tz)
        raw_d = str(request.query_params.get("date") or "").strip()
        try:
            day = date.fromisoformat(raw_d) if raw_d else daytalk.diary_date(loc)
        except ValueError as exc:
            raise TechoError("date 写成 YYYY-MM-DD") from exc
        async with st.pool.acquire() as conn:
            calibration = await day_techo_analytics.build_calibration_summary(conn, st.sealer, day)
            patterns = await day_techo_analytics.build_cross_day_patterns(conn, st.sealer, day, tz)
        return http_core._json(200, {
            "ok": True,
            "date": day.isoformat(),
            "calibration": calibration,
            "patterns": patterns,
        })

    return [
        Route("/api/day-page/techo/generate", api_techo_generate, methods=["POST"]),
        Route("/api/day-page/techo/feedback", api_techo_feedback, methods=["POST"]),
        Route("/api/day-page/techo/insights", api_techo_insights, methods=["GET"]),
    ]
