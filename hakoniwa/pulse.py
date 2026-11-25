"""跨领域处境与张力合成（2026-11-07 自主开发）。
不靠模型猜，直接把年轮（项目、待办）和「人生」（目标进展、答应别人的事、月预算、资源额度、近 7 天行动密度）对表，
算出当前精力散在哪、哪些目标与行动脱节、哪些承诺或预算亮红灯。今天页、目标页和管家共用这一份。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import asyncpg

from . import domains, gcal, quotas, views
from .nenrin import NenrinClient
from .seal import Sealer

WAITING_STALE_DAYS = 14


def _days_since(today_: date, iso_text: str | None) -> int | None:
    if not iso_text:
        return None
    try:
        return (today_ - date.fromisoformat(str(iso_text)[:10])).days
    except ValueError:
        return None


async def build(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, d: date, sealed: bool) -> dict[str, Any]:
    """合成当前处境：focus（摊子与重心）、momentum_7d（近 7 天行动密度）、tensions（跨领域矛盾与失衡信号）。"""
    raw_projects = await nenrin.projects()
    held = views.held_projects(raw_projects)
    nexts = [n for n in views.nexts(await nenrin.facts(["next"])) if n["project"] not in held]
    projects, _ = views.projects(raw_projects, nexts, d)

    active_projects = [p for p in projects if p["status"] == "active"]
    stale_projects = [
        {"name": p["name"], "days_quiet": p["days_quiet"], "waiting": p["waiting"], "nexts": p["nexts"]}
        for p in active_projects
        if (p["days_quiet"] or 0) > views.STALE_DAYS
    ]
    stale_projects.sort(key=lambda x: -(x["days_quiet"] or 0))

    waiting = [n for n in nexts if n["waiting"]]
    waiting_stale = [n for n in waiting if (_days_since(d, n.get("evidence_date")) or 0) > WAITING_STALE_DAYS]
    waiting_by_proj: dict[str, int] = {}
    for n in waiting:
        waiting_by_proj[n["project"]] = waiting_by_proj.get(n["project"], 0) + 1

    async with pool.acquire() as conn:
        goals = await domains.goals_digest(conn, d)
        quotas_alerts = (await quotas.digest(conn, d))["alerts"]
        goal_logs_7d = int(await conn.fetchval("SELECT count(*) FROM goal_logs WHERE on_date > $1::date - 7", d) or 0)
        events_7d = int(await conn.fetchval("SELECT count(*) FROM life_events WHERE on_date > $1::date - 7", d) or 0)
        butler_done_7d = int(await conn.fetchval(
            """SELECT count(*) FROM (
                 SELECT CASE WHEN atype='dispatch' OR kind='派活' THEN
                     CASE WHEN exec->>'state'='done' AND coalesce(exec->>'verified_by','') NOT IN ('', 'devloop')
                         AND (exec->>'verified_by'<>'butler' OR exec->>'has_receipt'='true')
                         THEN (exec->>'verified_at')::timestamptz END
                   WHEN status='done' THEN coalesce(decided_at,created_at)
                   WHEN atype NOT IN ('','none') THEN decided_at END AS finished
                 FROM butler_items WHERE status IN ('done','accepted')
               ) s WHERE (finished AT TIME ZONE 'Asia/Tokyo')::date BETWEEN $1::date-6 AND $1""", d
        ) or 0)
        morning_brief = await conn.fetchrow("SELECT id, waiting FROM briefs WHERE kind='早报' AND on_date=$1", d)
        interactions_7d = 0
        due_promises: list[dict[str, Any]] = []
        budget_alerts: list[dict[str, Any]] = []
        fast_burn_budgets: list[dict[str, Any]] = []
        health_due: list[dict[str, Any]] = []
        sleep_avg_7d: float | None = None
        sleep_sense: dict[str, Any] = {"state": "unconfigured", "valid_nights": 0, "partial_nights": 0}
        if sealed:
            interactions_7d = int(await conn.fetchval("SELECT count(*) FROM interactions WHERE on_date > $1::date - 7", d) or 0)
            people = await domains.people_digest(conn, sealer, d)
            due_promises = [
                p for p in people["promises"]
                if p["direction"] == "我答应的" and p["in_days"] is not None and p["in_days"] <= 3
            ]
            fin = await domains.finance_digest(conn, sealer, d)
            budget_alerts = [b for b in fin["budgets"] if b["over"] or b["warn"]]
            if d.day <= 15:
                pace = d.day / 30.0
                fast_burn_budgets = [
                    b for b in fin["budgets"]
                    if not (b["over"] or b["warn"]) and b["ratio"] >= 0.6 and b["ratio"] >= pace + 0.25
                ]
            hlth = await domains.health_digest(conn, d)
            health_due = [h for h in hlth["due"] if h["in_days"] <= 7]
            # 只拿「整晚」的睡眠判断作息。单日 < 3.5 小时的是手表夜里断电只录到的残片（partial），
            # 当整晚算会误报失眠（2026-11-11：3.49h/2.44h 两段残片曾拉出 high 级「平均睡眠仅 3.0 小时」）。
            sleep_sense = hlth["sleep"]
            valid_sleep = sleep_sense["avg_7d"]   # None 表示完整的夜晚不足 2 晚：不下判断
            if valid_sleep is not None:
                sleep_avg_7d = valid_sleep

    # 感知五态（fresh / stale / partial / missing / unconfigured）：让「没数据」「数据残缺」「没接」能和「没事」分开。
    # 睡眠残片只在这里说明白，不进张力；日历没授权是 unconfigured，不是「今天没安排」。
    cal = await _calendar_state(pool)
    sensing = {"sleep": sleep_sense, "calendar": {"state": cal}} if sealed else {"calendar": {"state": cal}}

    progressed_7d = sum(1 for g in goals if g["week_logs"] > 0)
    stuck_goals = [
        {
            "id": g["id"], "title": g["title"], "area": g["area"], "progress": g["progress"],
            "days_quiet": g["days_quiet"], "days_left": g["days_left"], "late": g["late"],
            "overdue_steps": g.get("overdue_steps", 0),
        }
        for g in goals if g["record_stale"] or g["record_missing"] or g["late"] or g.get("overdue_steps", 0) > 0
    ]

    tensions: list[dict[str, Any]] = []

    # 1. 目标停滞或投入脱节
    if goals and (stuck_goals or progressed_7d == 0):
        late_cnt = sum(1 for g in stuck_goals if g["late"])
        severity = "high" if late_cnt > 0 else "info"
        parts = []
        for g in stuck_goals[:4]:
            if g["late"] and g["days_left"] is not None:
                tag = f"已超期 {-g['days_left']} 天"
            elif g.get("overdue_steps", 0) > 0:
                tag = f"{g['overdue_steps']} 步已过截止"
            elif g["days_quiet"] is not None:
                tag = f"{g['days_quiet']} 天无新记录"
            else:
                tag = "从未记进展"
            parts.append(f"{g['title']}（{tag}）")
        tensions.append({
            "kind": "goal_stall",
            "severity": severity,
            "title": f"{len(goals)} 个进行中目标里，近 7 天有记录的 {progressed_7d} 个，{len(stuck_goals)} 个需核对记录或期限",
            "detail": ("；".join(parts) if parts else "近 7 天没有目标进展记录") + "。缺少记录不代表没有实际行动。",
            "action": "",
            "href": "#/goals",
        })

    # 2. 项目战线过长或长期静默
    if stale_projects or len(active_projects) > 6:
        severity = "info"
        if stale_projects:
            title = f"{len(active_projects)} 个进行中项目里，{len(stale_projects)} 个已超 {views.STALE_DAYS} 天无新记录"
            detail = "；".join(f"{p['name']}（静默 {p['days_quiet']} 天）" for p in stale_projects[:4])
        else:
            title = f"同时铺开 {len(active_projects)} 个进行中项目，需结合实际投入判断"
            detail = "；".join(p["name"] for p in active_projects[:5])
        tensions.append({
            "kind": "project_spread",
            "severity": severity,
            "title": title,
            "detail": detail,
            "action": "",
            "href": "#/projects",
        })

    # 3. 待办积压
    if len(waiting_stale) >= 3 or len(waiting) >= 8:
        severity = "high" if (len(waiting_stale) >= 5 or len(waiting) >= 12) else "warn"
        top_proj = sorted(waiting_by_proj.items(), key=lambda x: -x[1])[:4]
        tensions.append({
            "kind": "waiting_backlog",
            "severity": severity,
            "title": f"年轮里有 {len(waiting)} 条待办等你处理，其中 {len(waiting_stale)} 条已积压超 {WAITING_STALE_DAYS} 天",
            "detail": "分布：" + "、".join(f"{k} {v} 条" for k, v in top_proj),
            "action": "",
            "href": f"#/chat?brief={morning_brief['id']}" if morning_brief else "#/",
        })

    # 4. 答应别人的事逾期或临期
    if due_promises:
        overdue = [p for p in due_promises if (p["in_days"] or 0) < 0]
        severity = "high" if overdue else "warn"
        details = []
        for p in due_promises[:3]:
            d_cnt = p["in_days"] or 0
            when = f"已逾期 {-d_cnt} 天" if d_cnt < 0 else ("今天到期" if d_cnt == 0 else f"{d_cnt} 天后到期")
            details.append(f"答应{p['person'] or '对方'}「{p['what']}」（{when}）")
        tensions.append({
            "kind": "promise_overdue",
            "severity": severity,
            "title": f"有 {len(due_promises)} 件答应别人的事{'已逾期' if overdue else ' 3 天内到期'}",
            "detail": "；".join(details),
            "action": "",
            "href": "#/people",
        })

    # 5. 月度预算超支或预警
    if budget_alerts:
        over = [b for b in budget_alerts if b["over"]]
        severity = "high" if over else "warn"
        details = [
            f"{b['owner']}·{b['category']} 已用 {int(round(b['ratio'] * 100))}%（{b['spent']}/{b['monthly_limit']} {b['currency']}）"
            for b in budget_alerts[:3]
        ]
        tensions.append({
            "kind": "budget_over",
            "severity": severity,
            "title": f"本月有 {len(budget_alerts)} 项预算{'已超支' if over else '接近上限'}",
            "detail": "；".join(details),
            "action": "",
            "href": "#/finance",
        })

    # 6. 资源额度告急
    urgent_quotas = [q for q in quotas_alerts if q["status"] in ("exhausted", "expired", "expiring", "low")]
    if urgent_quotas:
        critical = [q for q in urgent_quotas if q["status"] in ("exhausted", "expired")]
        severity = "high" if critical else "warn"
        tensions.append({
            "kind": "quota_alert",
            "severity": severity,
            "title": f"{len(urgent_quotas)} 项资源额度{'已耗尽或过期' if critical else '偏低或临期'}",
            "detail": "；".join(q["text"] for q in urgent_quotas[:3]),
            "action": "",
            "href": "#/resources",
        })

    # 7. 月度预算上半月消耗过快（尚未触及 80% 线但远超时间进度）
    if fast_burn_budgets:
        details = [
            f"{b['owner']}·{b['category']} 仅 {d.day} 天已用 {int(round(b['ratio'] * 100))}%（{b['spent']}/{b['monthly_limit']} {b['currency']}）"
            for b in fast_burn_budgets[:3]
        ]
        tensions.append({
            "kind": "burn_rate",
            "severity": "warn",
            "title": f"本月刚过 {d.day} 天，有 {len(fast_burn_budgets)} 项预算已消耗过六成",
            "detail": "；".join(details),
            "action": "",
            "href": "#/finance",
        })

    # 8. 健康复查到期或近期睡眠明显透支
    if health_due or (sleep_avg_7d is not None and sleep_avg_7d < 6.0):
        overdue_h = [h for h in health_due if h["in_days"] < 0]
        severity = "high" if (overdue_h or (sleep_avg_7d is not None and sleep_avg_7d < 5.5)) else "warn"
        h_parts = []
        for h in health_due[:3]:
            when = f"已逾期 {-h['in_days']} 天" if h["in_days"] < 0 else ("今天到期" if h["in_days"] == 0 else f"{h['in_days']} 天后到期")
            h_parts.append(f"{h['title']}（{when}）")
        if sleep_avg_7d is not None and sleep_avg_7d < 6.0:
            h_parts.append(f"近 7 天平均睡眠仅 {sleep_avg_7d} 小时")
        tensions.append({
            "kind": "health_rhythm",
            "severity": severity,
            "title": "身心状态提醒：" + ("；".join(h_parts[:2])),
            "detail": "；".join(h_parts),
            "action": "",
            "href": "#/health",
        })

    tensions.sort(key=lambda t: 0 if t["severity"] == "high" else 1)

    return {
        "today": d.isoformat(),
        "focus": {
            "active_projects": len(active_projects),
            "stale_projects": stale_projects,
            "active_goals": len(goals),
            "progressed_7d": progressed_7d,
            "stuck_goals": stuck_goals,
            "waiting_total": len(waiting),
            "waiting_stale": len(waiting_stale),
        },
        "momentum_7d": {
            "goal_logs": goal_logs_7d,
            "interactions": interactions_7d,
            "life_events": events_7d,
            "butler_done": butler_done_7d,
        },
        "tensions": tensions,
        "sensing": sensing,
    }


async def _calendar_state(pool: asyncpg.Pool) -> str:
    async with pool.acquire() as conn:
        cov = await gcal.coverage(conn)
    if not cov["connected"]:
        return "unconfigured"
    return "stale" if cov["stale"] else "fresh"
