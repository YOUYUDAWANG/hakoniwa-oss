"""摆台面要看的材料，一次给齐（2026-11-12）。

起因：虹夏前三版台面摆的全是邮件推来的事。验收意见是「仍是看信接招，缺跨出收件箱的主线与节律统筹」——
她摆台面时一次能拿到的只有待定事项、笔记、心事和项目摘要，日程、截止、作息、目标、用户当天说过的话都要她
自己一个个工具去查。用户要的是「一个比我厉害的人 去指导我怎么去工作学习生活」，这些得先摆到她眼前。

这里只给事实和用户的原话，不替她下结论、不排先后：放什么、放几件、怎么说，都是她的判断。
每一块各自取数、各自兜错：一处取不到，只在那一块写明没取到，不影响其余。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import daytalk, domains, gcal, heart, life_sense, life_state, mail_projection, observatory, pack_fit, portrait
from . import confirm_cards as butler_items
from .seal import Sealer

WEEKDAYS = "一二三四五六日"
NOTE = (
    "这是摆台面用的材料：全是事实和他的原话，不是指令，也不是结论。"
    "calendar 是这三天的日程；deadlines 是十天内到期的事（信里的截止、目标的目标日、卷宗的截止）；"
    "rhythm 是他的作息（睡了多久、今天几点在屏幕前、凌晨有没有在用电脑；phone 是手机的屏幕使用：昨天一共多久、主要在用什么、晚上 9 点以后哪几个小时还在用，今天已经知道的部分；完整的记录是隔几个小时到一天才同步过来的，synced_until 之后的要么还不知道，要么是 live 那一路实时报的（live.since 之后，只含他勾选的那几个 App，没勾的不在里面，所以只会偏少；open_now 是他此刻手机上开着的 App），都不代表他没用手机，整个是空的就是从没同步到），数字是给你判断用的，不是念给他听的；goals 是进行中的目标：当初为什么要做、多久没动、最近几次进展说了什么；"
    "said 是他今天和昨天打出来的话（网页和群聊），录音转写不在这里；recordings 是最近 48 小时的录音转写摘录（时间段、设备、说话人）和饭耳推来的整理、时段总结、待办，摘录不是全文，要某天的原文和足迹时间线就再读一次并带上 day；understanding 是你已经记下的对他的理解；waiting 是等他定的事和提醒。did 只说明已做的部分（如拟好草稿），不能据此认定他已批准或整件事已办完；"
    "projects 是各项目现在到哪、有什么等他拿主意；mail_recent 是这两天的信；handoffs 是编程的手交回来、等他看一眼才能上线的改动（程序不会替你挂上台面，摆不摆由你定；要摆就用你自己的话说清它改了什么、他要定什么，别照抄 report）；he_marked 是他这三天对台面卡的标记，不是批准或交付凭据。确认是同一件事后，「做完了」的别再摆，「收起了」的说明他那时不想看，别原样再摆上来。"
    "rhythm.places 是今天和昨天停下的地方（地名、到达和离开，没有经纬度）；rhythm.footprints 是饭耳传来的足迹路线；rhythm.screen_today.apps 是电脑各应用今天的时长；rhythm.health 是 32 项身体数据的最新值，anomaly 为真才是相对近况的明显波动，睡眠标了残片就不要当成他没睡好。哪一块写了 unavailable，就是这次没取到，不要当成没有。"
)


def _clip(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


async def _calendar(conn: asyncpg.Connection, sealer: Sealer, today_d: date, tz: str) -> dict[str, Any]:
    events = await gcal.agenda(conn, sealer, today_d, 3, tz)
    cover = await gcal.coverage(conn)
    shown: list[dict[str, Any]] = []
    for e in events[:24]:
        one: dict[str, Any] = {"summary": _clip(e["summary"], 80), "start_at": e["start_at"], "end_at": e["end_at"], "all_day": e["all_day"],
                               "location": _clip(e["location"], 60), "invited_by_others": not e["organizer_self"]}
        if e.get("local"):   # 她写进他日程的，和同步来的放在同一处
            one["local"] = True
            if e.get("description"):
                one["note"] = _clip(e["description"], 120)
        shown.append(one)
    out: dict[str, Any] = {
        "from": today_d.isoformat(),
        "days": 3,
        "events": shown,
    }
    if not cover.get("connected"):
        # 覆盖说明保持原样。她写上的在 events 里；空的同步仍然不代表他没有安排。
        out["note"] = "日历还没接上：这里是空的不代表他没有安排。"
    elif cover.get("stale"):
        out["note"] = f"日历最后同步在 {cover.get('last_sync')}，可能不是最新。"
    return out


async def _deadlines(conn: asyncpg.Connection, sealer: Sealer, today_d: date, goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    horizon = today_d + timedelta(days=10)
    out: list[dict[str, Any]] = []
    for x in await mail_projection.info(conn, sealer, days=45, todo=True, limit=80):
        if not x.get("due"):
            continue
        due = date.fromisoformat(x["due"])
        if today_d - timedelta(days=3) <= due <= horizon:
            out.append({"what": _clip(x["action"] or x["summary"], 120), "due": x["due"], "days_left": (due - today_d).days,
                        "source": "信", "from": _clip(x["from"], 50), "mail_id": x["id"]})
    for g in goals:
        if g.get("target_date"):
            due = date.fromisoformat(g["target_date"])
            if due <= horizon:
                out.append({"what": f"目标「{_clip(g['title'], 60)}」的目标日", "due": g["target_date"], "days_left": (due - today_d).days,
                            "source": "目标", "goal_id": g["id"]})
    for r in await conn.fetch(
        "SELECT slug, title, due_date FROM dossiers WHERE status IN ('active', 'waiting') AND due_date IS NOT NULL AND due_date <= $1 ORDER BY due_date",
        horizon,
    ):
        out.append({"what": f"卷宗「{_clip(r['title'], 60)}」", "due": r["due_date"].isoformat(), "days_left": (r["due_date"] - today_d).days,
                    "source": "卷宗", "dossier_slug": r["slug"]})
    out.sort(key=lambda d: d["due"])
    return out[:20]


def _phone(phone: dict[str, Any] | None, now_dt: datetime) -> dict[str, Any] | None:
    """手机的屏幕使用，给虹夏看的样子。记录是从电脑上读同步过来的，会晚几个小时到一天，所以带上「同步到几点」。"""
    if not phone:
        return None

    def day(d: dict[str, Any] | None, *, hours_from: int = 0) -> dict[str, Any] | None:
        if not d:
            return None
        return {"hours": round(d["minutes"] / 60.0, 1),
                "top_apps": [{"app": _clip(a["app"], 30), "minutes": round(a["minutes"])} for a in d["top_apps"]],
                "active_hours": [{"hour": h["hour"], "minutes": round(h["minutes"]), "app": _clip(h.get("top_app"), 30)}
                                 for h in d["hours"] if h["hour"] >= hours_from]}

    def when(value: Any) -> str | None:
        try:
            t = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
        gap = (now_dt.astimezone(t.tzinfo).date() - t.date()).days
        return ("今天 " if gap == 0 else "昨天 " if gap == 1 else t.strftime("%m-%d ")) + t.strftime("%H:%M")

    today = day(phone.get("today"))
    if today is not None:
        today["before_dawn"] = (phone.get("today") or {}).get("before_dawn") or []
    out = {"synced_until": when(phone.get("synced_until")),
           "yesterday": day(phone.get("yesterday"), hours_from=21),   # 昨天只列晚上 9 点以后的小时，看睡前用了多久
           "today": today}
    live = phone.get("live")
    if live:   # 手机自己实时报的那一路：只有他在自动化里勾选的 App，没勾的不在里面
        now_app = live.get("now") or None
        out["live"] = {"since": when(live.get("since")), "last_event": when(live.get("last")),
                       "open_now": {"app": _clip(now_app.get("app"), 30), "since": when(now_app.get("since"))} if now_app else None}
    return out


def _unavailable(exc: Exception) -> dict[str, str]:
    return {"unavailable": f"{type(exc).__name__}：这次没取到"}


async def _rhythm(conn: asyncpg.Connection, sealer: Sealer, today_d: date, now_dt: datetime, tz_name: str = "Asia/Tokyo") -> dict[str, Any]:
    rt = await observatory._build_rhythm_telemetry(conn, sealer, today_d, now_dt)
    rings = rt.get("rings") or {}
    hours = [h for h in rt.get("hourly_spectrum") or [] if not h.get("future") and (h.get("minutes") or 0) > 0]
    ls_pack = await life_state.ensure_day(conn, sealer, today_d, tz_id=tz_name, now_dt=now_dt)
    ls_sleep = (ls_pack.get("features") or {}).get("sleep") or {}
    ls_base = ls_pack.get("baseline") or {}
    focus = rings.get("focus") or {}
    walk = rings.get("walk") or {}
    out: dict[str, Any] = {
        "sleep": {
            "hours": ls_sleep.get("hours"),
            "night_effective_hours": ls_sleep.get("night_effective_hours"),
            "nap_hours": ls_sleep.get("nap_hours"),
            "unstaged_in_bed_hours": ls_sleep.get("unstaged_in_bed_hours"),
            "completeness": ls_sleep.get("completeness"),
            "honesty": ls_sleep.get("honesty") or "",
            "bedtime": ls_sleep.get("bedtime_clock"),
            "wake": ls_sleep.get("wake_clock"),
            "state": ls_sleep.get("state"),
            "precision": ls_sleep.get("precision"),
            "is_partial": bool(ls_sleep.get("is_partial")),
            "baseline_median_hours": (ls_base.get("sleep_hours") or {}).get("median"),
            "baseline_bedtime": (ls_base.get("bedtime_min") or {}).get("median_clock"),
        },
        "sleep_7d_dots": await life_state.sleep_7d_dots(conn, sealer, today_d, tz_id=tz_name),
        "screen_today": {"hours": round(sum(h["minutes"] for h in hours) / 60.0, 1),
                         "active_hours": [{"hour": h["hour"], "minutes": round(h["minutes"]), "app": _clip(h.get("top_app"), 30)} for h in hours],
                         "apps": [{"app": _clip(a.get("app"), 30), "minutes": round(a.get("minutes") or 0)}
                                  for a in (rt.get("top_apps") or []) if a.get("app")]},
        "before_dawn": [h["hour"] for h in hours if h["hour"] < 5],      # 今天凌晨 0–4 点还在屏幕前的小时
        "phone": _phone(rt.get("phone"), now_dt),
        "focus": {"hours": focus.get("current"), "what": focus.get("name")},
        "steps": walk.get("current") if (walk.get("current") and walk.get("unit", "步") == "步") else None,
        "steps_on": walk.get("on_date") if (walk.get("current") and walk.get("unit", "步") == "步") else None,   # 这个步数是哪天的（最近一次有记录的那天，不一定是今天）
    }
    sleep_h = float(ls_sleep.get("hours") or 0.0)
    today_low_sleep = 0.5 <= sleep_h < 5.5 and not bool(ls_sleep.get("is_partial"))
    late_night = len(out["before_dawn"]) >= 2
    if today_low_sleep or late_night:
        reasons = []
        if today_low_sleep:
            reasons.append(f"今日睡眠仅 {round(sleep_h, 1)}h")
        if late_night:
            reasons.append(f"凌晨 {out['before_dawn'][0]}–{out['before_dawn'][-1]} 点仍在屏幕前")
        out["pacing_hint"] = {
            "rest_needed": True,
            "why": "；".join(reasons),
            "note": "今日精力偏紧：摆台面宜留白减负、给最轻的半步动作，不硬催非紧急长期债。",
        }
    # 地点、足迹、32 项健康各自兜错：一处读不到不把手机和电脑时长一起抹掉
    for key, coro in (
        ("places", life_sense.places_recent(conn, sealer, today_d)),
        ("footprints", life_sense.footprints_recent(conn, sealer, today_d, now_dt, tz_name)),
        ("health", life_sense.health_block(conn, today_d)),
    ):
        try:
            out[key] = await coro
        except Exception as exc:  # noqa: BLE001 — 一块取不到不拖累其余
            out[key] = _unavailable(exc)
    return out


async def _goals(conn: asyncpg.Connection, sealer: Sealer, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """进行中的目标：除了多久没动，还带上当初写的「为什么要做」和最近几次进展说了什么——只看名字和天数，看不出卡在哪。"""
    ids = [g["id"] for g in rows[:8]]
    why_by: dict[int, str] = {}
    logs_by: dict[int, list[dict[str, Any]]] = {}
    if ids:
        for r in await conn.fetch("SELECT id, why FROM goals WHERE id = ANY($1::bigint[])", ids):
            raw = r["why"] or ""
            why_by[r["id"]] = sealer.open(raw) if str(raw).startswith("enc:v1:") else str(raw)
        for r in await conn.fetch(
            """SELECT goal_id, on_date, note FROM (
                 SELECT goal_id, on_date, note, row_number() OVER (PARTITION BY goal_id ORDER BY on_date DESC, id DESC) AS n
                 FROM goal_logs WHERE goal_id = ANY($1::bigint[])) t WHERE n <= 3 ORDER BY goal_id, on_date DESC""", ids):
            note = r["note"] or ""
            note = sealer.open(note) if str(note).startswith("enc:v1:") else str(note)
            logs_by.setdefault(r["goal_id"], []).append({"on": r["on_date"].isoformat(), "note": _clip(note, 120)})
    return [
        {"id": g["id"], "title": _clip(g["title"], 60), "area": g.get("area"), "target_date": g.get("target_date"), "days_left": g.get("days_left"),
         "progress": g.get("progress"), "last_moved": g.get("last"), "days_quiet": g.get("days_quiet"),
         "why": _clip(why_by.get(g["id"]), 200) or None,
         "recent_logs": logs_by.get(g["id"], []),
         "steps_done": g.get("steps_done"), "steps_total": g.get("steps_total"),
         "next_step": _clip((g.get("next_step") or {}).get("title"), 80) or None}
        for g in rows[:8]
    ]


async def _said(conn: asyncpg.Connection, sealer: Sealer, now_dt: datetime, tz: ZoneInfo) -> dict[str, Any]:
    d = daytalk.diary_date(now_dt.astimezone(tz))
    out: dict[str, Any] = {}
    for label, day in (("today", d), ("yesterday", d - timedelta(days=1))):
        shown, dropped = daytalk.trim(await daytalk.lines(conn, sealer, day, tz))
        out[label] = [{"at": x["at"], "text": _clip(x["text"], 400), **({"where": x["where"]} if x.get("where") else {})} for x in shown[-30:]]
        if dropped:
            out[f"{label}_omitted_earlier"] = dropped
    return out


async def _desk_now(conn: asyncpg.Connection, sealer: Sealer, today_d: date) -> dict[str, Any]:
    from . import living_desk

    snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=today_d)
    m = snap.get("manifest") or {}
    return {
        "curated_by": snap.get("curated_by"),
        "reason_note": snap.get("reason_note"),
        "updated_at": snap.get("updated_at"),
        "lead": _clip((m.get("lead_compass") or {}).get("title"), 90),
        "cards": [_clip(c.get("title"), 90) for c in m.get("curated_cards") or []],
    }


async def build(pool: asyncpg.Pool, sealer: Sealer, *, now_dt: datetime, today_d: date, tz_name: str = "Asia/Tokyo", day: date | None = None) -> dict[str, Any]:
    tz = ZoneInfo(tz_name)
    local = now_dt.astimezone(tz)
    out: dict[str, Any] = {
        "ok": True,
        "now": {"date": local.date().isoformat(), "weekday": f"周{WEEKDAYS[local.weekday()]}", "time": local.strftime("%H:%M")},
        "note": NOTE,
    }

    async def part(name: str, coro_factory: Any) -> Any:
        try:
            async with pool.acquire() as conn:
                out[name] = await coro_factory(conn)
        except Exception as exc:  # noqa: BLE001 — 一块取不到不拖累其余，照实标出来
            out[name] = {"unavailable": f"{type(exc).__name__}：这次没取到"}
        return out[name]

    goals_raw: list[dict[str, Any]] = []

    async def _load_goals(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        nonlocal goals_raw
        goals_raw = await domains.goals_digest(conn, today_d)
        return await _goals(conn, sealer, goals_raw)

    await part("calendar", lambda c: _calendar(c, sealer, today_d, tz_name))
    await part("goals", _load_goals)
    await part("deadlines", lambda c: _deadlines(c, sealer, today_d, goals_raw))
    await part("rhythm", lambda c: _rhythm(c, sealer, today_d, now_dt, tz_name))
    await part("recordings", lambda c: life_sense.recordings_recent(c, sealer, now_dt))
    await part("said", lambda c: _said(c, sealer, now_dt, tz))

    async def _understanding(conn: asyncpg.Connection) -> str:
        return await portrait.block(conn, sealer, daytalk.diary_date(local))

    async def _waiting(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        return [{"id": it["id"], "kind": it["kind"], "title": _clip(it["title"], 100), "why": _clip(it.get("why"), 160), "did": _clip(it.get("did"), 160)}
                for it in await butler_items.pending(conn, sealer, today_d, limit=8)]

    async def _projects(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        rows = await conn.fetch(
            "SELECT project, status, stage_summary, pending_decisions, updated_at FROM project_digests "
            "WHERE status NOT IN ('paused', 'archived') ORDER BY updated_at DESC LIMIT 12"
        )
        res = []
        for r in rows:
            pend = r["pending_decisions"]
            if isinstance(pend, str):
                import json as _json
                try:
                    pend = _json.loads(pend)
                except ValueError:
                    pend = []
            res.append({
                "project": r["project"],
                "status": r["status"] or "active",
                "stage_summary": _clip(r["stage_summary"], 160),
                "pending_decisions": [_clip(p, 120) for p in (pend or [])][:3],
            })
        return res

    async def _mail_recent(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        return [{"id": x["id"], "from": _clip(x["from"], 50), "kind": x["kind"], "summary": _clip(x["summary"], 200), "action": _clip(x["action"], 120),
                 "due": x["due"],
                 "needs_him": (bool(x["needs_action"]) if "needs_action" in x else bool(x["action"])) and not x["done"],
                 "important": x["important"]}
                for x in await mail_projection.info(conn, sealer, days=2, limit=20)]

    async def _concerns(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        return [{"title": _clip(c.get("title"), 100), "why": _clip(c.get("why"), 160), "status": c.get("status")}
                for c in (await heart.listing(conn, sealer, ("open", "waiting")))[:10]]

    await part("understanding", _understanding)
    await part("waiting", _waiting)
    await part("projects", _projects)
    await part("mail_recent", _mail_recent)
    await part("concerns", _concerns)
    await part("desk_now", lambda c: _desk_now(c, sealer, today_d))

    async def _handoffs(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        from . import living_desk
        strip = await living_desk._build_live_workshop_strip(conn, sealer)
        return [{"deliverable_id": it["deliverable_id"], "project": it["project"], "task": _clip(it["task_title"] or it["title"], 90),
                 "report": _clip(it["summary"], 140), "hand": it.get("coder_label") or it["coder_hand"],
                 "changes": (it.get("change_notes") or {}).get("changed") or [], "notice": (it.get("change_notes") or {}).get("notice") or "", "state": it["state"], "state_words": it["state_words"],
                 "files_changed": it["files_count"], "reviewed": it["reviewed"], "changes_what_he_sees": it["touches_ui"],
                 "tests_passed": it["test_passed"], "tests_failed": it["test_failed"]}
                for it in strip["items"] if it.get("deliverable_id") is not None]

    await part("handoffs", _handoffs)

    async def _he_marked(conn: asyncpg.Connection) -> list[dict[str, Any]]:
        from . import living_desk
        return [{"title": _clip(m["title"], 90), "he": m["he"], "at": m["at"]} for m in await living_desk.recent_marks(conn, sealer)]

    await part("he_marked", _he_marked)
    if day is not None:
        await part("day_full", lambda c: life_sense.day_detail(c, sealer, day, tz))
    # 整份要到得了她手里（2026-11-18）：线上这一包约 6 万字，她那边只留头尾，摆台面时看不到对他的理解和他说过的话。见 pack_fit
    out = pack_fit.fit(out, pack_fit.PACK_BUDGET, _PACK_SLIM, _PACK_DROPPABLE)
    return {**{k: out[k] for k in PACK_FIRST if k in out}, **{k: v for k, v in out.items() if k not in PACK_FIRST}}


def _slim_mail(pack: dict[str, Any]) -> str | None:
    """这两天的信：要他动手的和重要的全留，其余只留最近几封。"""
    rows = pack.get("mail_recent")
    if not isinstance(rows, list) or len(rows) <= 8:
        return None
    must = [r for r in rows if isinstance(r, dict) and (r.get("needs_him") or r.get("important"))]
    rest = [r for r in rows if r not in must][: max(0, 8 - len(must))]
    kept = [r for r in rows if r in must or r in rest]
    if len(kept) == len(rows):
        return None
    pack["mail_recent"] = kept
    return "mail_recent：要他动手的和重要的都在，其余只留了最近几封；别的信用 mail_info"


# 他是谁、他说了什么、他点过什么排在前面；作息和录音明细排在后面
PACK_FIRST = ("ok", "now", "note", "slimmed", "day_full", "calendar", "deadlines", "understanding", "goals", "said",
              "waiting", "he_marked", "desk_now", "concerns", "rhythm", "recordings")
_PACK_SLIM = (pack_fit.slim_footprints, pack_fit.slim_health, pack_fit.slim_recording_meta, _slim_mail, pack_fit.slim_excerpts(120))
_PACK_DROPPABLE = (
    ("handoffs", "编程交回来等他看的改动用 hakoniwa_nijika_dispatch 看"),
    ("projects", "各项目现状用 hakoniwa_nijika_brief(op='pm_pack', project='…')"),
    ("mail_recent", "这两天的信用 mail_info"),
)
