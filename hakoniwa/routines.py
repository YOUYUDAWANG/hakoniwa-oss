"""她定期做的事（2026-11-16，计划 docs/plans/one-agent-20261115.md 阶段 4.3）。

一张表（routines）存「每天或周几、几点、做什么」。定时循环每分钟看一眼（brain/schedule.py 的 tick 里调 tick()），
到点把那一期交给她：nijika_inbox 的 scheduled_job，job='routine'，上下文带 tell，她做完要说的话照「到点回来看」那条路写回
指定的那段对话（tell_thread）或常驻对话（pin_key），没指定就进「虹夏找你」。她回「（不打扰）」就不写。
她建例行走动作 routine_add（brain/actions.py）：他当面说的直接建，她自己想到的先提议；能撤销。
程序写死的早报、摆台面这些不在这张表里，设置里「她定期做的事」把两样列在一起，写死的那几样能停（settings 的 schedule.off.<job>）。

影音例行（2026-11-16）：`action` 有值时到点先跑 `media_routines.execute`（popular/subscribe/fetch/watchlist/music_ingest），
回执写入 `last_result`，交接话里带上结果；不另开下载链、不做重启类破坏操作。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta
from typing import Any

import asyncpg

from .seal import Sealer
from .brain import schedule as bsched
from . import http_core, interrupt_bandit, media_routines

CATCH_UP = timedelta(hours=2)   # 到点以后多久之内还补交（家里离线、服务重启时不丢这一期）
MAX_TIMES = 6
JOB = "routine"
WEEK = "一二三四五六日"
_HM = re.compile(r"^(\d{1,2}):(\d{2})$")
OFF_PREFIX = "schedule.off."    # 写死的定时任务停用：settings 的 schedule.off.<job> = 'on'

PROMPT = ("【例行的事】{title}\n{prompt}\n"
          "这是他请你定期做的事。做完了用一两句平常说话的口气告诉他结果；这次没什么值得说的，就只回「（不打扰）」。")

MEDIA_PROMPT = (
    "【影音例行】{title}\n"
    "程序已经按约定做完了这一期，结果：{summary}\n"
    "用一两句平常说话的口气告诉他；没什么值得说的，就只回「（不打扰）」。"
)


class RoutineError(ValueError):
    pass


def clean_times(raw: Any) -> list[str]:
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: set[str] = set()
    for x in items:
        m = _HM.match(str(x or "").strip())
        if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
            raise RoutineError("时间要写成 HH:MM，比如 08:30")
        out.add(f"{int(m.group(1)):02d}:{int(m.group(2)):02d}")
    if not 1 <= len(out) <= MAX_TIMES:
        raise RoutineError(f"一天写 1 到 {MAX_TIMES} 个时间")
    return sorted(out)


def clean_weekdays(raw: Any) -> list[int]:
    if raw in (None, "", []):
        return []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: set[int] = set()
    for x in items:
        s = str(x).strip().replace("周", "").replace("星期", "")
        if s in WEEK:
            out.add(WEEK.index(s))
        elif s.isdigit() and 0 <= int(s) <= 6:
            out.add(int(s))
        else:
            raise RoutineError("周几写 0–6（0 是周一）或「周一」这样的字")
    return sorted(out)


def when_text(times: list[str], weekdays: list[int]) -> str:
    days = "每天" if not weekdays else "、".join(f"周{WEEK[d]}" for d in weekdays)
    return f"{days} {'、'.join(times)}"


def slot_window(times: list[str], weekdays: list[int], last_slot: str, now: datetime) -> tuple[str, datetime] | None:
    """现在该交出去的那一期 (slot_name, scheduled_at)，没有就 None。到点后 CATCH_UP 之内补交；交过的不再交。"""
    for day in (now.date() - timedelta(days=1), now.date()):   # 23:30 的那一期过了零点还能补
        if weekdays and day.weekday() not in weekdays:
            continue
        for hm in times:
            hh, mm = (int(x) for x in hm.split(":"))
            at = datetime.combine(day, time(hh, mm), now.tzinfo)
            name = f"{day.isoformat()}-{hm}"
            if at <= now < at + CATCH_UP and name > (last_slot or ""):
                return name, at
    return None


def slot(times: list[str], weekdays: list[int], last_slot: str, now: datetime) -> str | None:
    """现在该交出去的那一期（「YYYY-MM-DD-HH:MM」），没有就 None。"""
    win = slot_window(times, weekdays, last_slot, now)
    return win[0] if win is not None else None


def _action_of(r: Any) -> dict[str, Any] | None:
    raw = r["action"] if "action" in r.keys() else None
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _result_of(r: Any) -> dict[str, Any] | None:
    raw = r["last_result"] if "last_result" in r.keys() else None
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _public(sealer: Sealer, r: Any) -> dict[str, Any]:
    times, weekdays = list(r["times"] or []), list(r["weekdays"] or [])
    out = {"id": int(r["id"]), "title": sealer.open(r["title"]), "prompt": sealer.open(r["prompt"]),
           "times": times, "weekdays": weekdays, "when": when_text(times, weekdays), "enabled": bool(r["enabled"]),
           "tell_thread": r["tell_thread"], "pin_key": r["pin_key"], "created_by": r["created_by"],
           "last_run_at": r["last_run_at"].isoformat() if r["last_run_at"] else None}
    action = _action_of(r)
    if action:
        out["action"] = action
        out["media"] = True
    result = _result_of(r)
    if result:
        out["last_result"] = result
    return out


async def create(conn: asyncpg.Connection, sealer: Sealer, *, title: str, prompt: str, times: Any, weekdays: Any = None,
                 created_by: str, tell_thread: int | None = None, pin_key: str | None = None,
                 action: Any = None) -> dict[str, Any]:
    title = " ".join(str(title or "").split())[:120]
    prompt = str(prompt or "").strip()[:2000] or title
    if not title:
        raise RoutineError("要写清做什么")
    action_obj = None
    if action not in (None, "", {}):
        try:
            action_obj = media_routines.clean_action(action)
        except media_routines.MediaRoutineError as exc:
            raise RoutineError(str(exc)) from exc
        if not prompt or prompt == title:
            prompt = f"影音例行：{action_obj['op']}"
    r = await conn.fetchrow(
        """INSERT INTO routines(title, prompt, times, weekdays, created_by, tell_thread, pin_key, action)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb) RETURNING *""",
        sealer.seal(title), sealer.seal(prompt), clean_times(times), clean_weekdays(weekdays),
        created_by, tell_thread, pin_key or None,
        json.dumps(action_obj, ensure_ascii=False) if action_obj else None)
    return _public(sealer, r)


async def listing(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    return [_public(sealer, r) for r in await conn.fetch("SELECT * FROM routines ORDER BY enabled DESC, id")]


async def update(conn: asyncpg.Connection, sealer: Sealer, rid: int, *, enabled: bool | None = None,
                 times: Any = None, weekdays: Any = None) -> dict[str, Any] | None:
    sets, args = ["updated_at = now()"], [rid]
    if enabled is not None:
        args.append(bool(enabled)); sets.append(f"enabled = ${len(args)}")
    if times is not None:
        args.append(clean_times(times)); sets.append(f"times = ${len(args)}")
    if weekdays is not None:
        args.append(clean_weekdays(weekdays)); sets.append(f"weekdays = ${len(args)}")
    r = await conn.fetchrow(f"UPDATE routines SET {', '.join(sets)} WHERE id = $1 RETURNING *", *args)
    return _public(sealer, r) if r else None


async def remove(conn: asyncpg.Connection, rid: int) -> bool:
    return (await conn.execute("DELETE FROM routines WHERE id = $1", rid)) == "DELETE 1"


async def builtin(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """程序写死的定时任务（brain/schedule.plan 那份）和它们停没停。"""
    off = await stopped_builtin(conn)
    return [{**p, "enabled": p["job"] not in off} for p in bsched.plan()]


async def set_builtin(conn: asyncpg.Connection, job: str, enabled: bool, who: str) -> None:
    if job not in {p["job"] for p in bsched.plan()}:
        raise RoutineError("没有这个定时任务")
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                       OFF_PREFIX + job, "off" if enabled else "on", who)


async def stopped_builtin(conn: asyncpg.Connection) -> set[str]:
    return {r["key"][len(OFF_PREFIX):] for r in await conn.fetch("SELECT key FROM settings WHERE key LIKE $1 AND value = 'on'", OFF_PREFIX + "%")}


async def run_media(st: Any, row: Any) -> dict[str, Any]:
    """立刻跑一条例行的影音动作（MCP run / 测试用）；更新 action 队列与 last_result。"""
    action = _action_of(row)
    if not action:
        raise RoutineError("这条例行没有影音动作")
    pool = getattr(st, "pool", None) or getattr(getattr(st, "brain", None), "pool", None)
    now_fn = getattr(st, "now_fn", None) or getattr(getattr(st, "brain", None), "now_fn", None)
    if pool is None or now_fn is None:
        raise RoutineError("跑影音例行缺 pool/now_fn")
    async with pool.acquire() as conn:
        result = await media_routines.execute(
            conn, st, action, owner=str(row["created_by"] or "owner"),
            day=now_fn().date(),
        )
        new_action = result.get("action_update")
        if new_action:
            await conn.execute(
                """UPDATE routines SET action = $2::jsonb, last_result = $3::jsonb, updated_at = now()
                   WHERE id = $1""",
                row["id"], json.dumps(new_action, ensure_ascii=False),
                json.dumps(result, ensure_ascii=False),
            )
        else:
            await conn.execute(
                """UPDATE routines SET last_result = $2::jsonb, updated_at = now() WHERE id = $1""",
                row["id"], json.dumps(result, ensure_ascii=False),
            )
    result["summary"] = media_routines.summarize(result)
    return result


async def tick(brain: Any, now: datetime) -> list[tuple[int, str, int | None]]:
    """到点的例行交给她。返回 [(例行编号, 这一期, 这一轮编号或 None)]。

    有影音 action 的：先程序执行，再把回执塞进交接话（她只负责口述，不另搜片）。
    非本人亲手定的软性找聊例行（如「有值得说的就来找他聊一句」）或影音播报：过一道专注断点赌博机门卫，
    深度专注中顺延等任务切换断点（最长 90 分钟兜底，早于 2 小时补交上限绝不丢期）；本人亲口定的硬时间提醒照常准点交。
    """
    ran: list[tuple[int, str, int | None]] = []
    async with brain.pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM routines WHERE enabled")
    for r in rows:
        win = slot_window(list(r["times"] or []), list(r["weekdays"] or []), r["last_slot"], now)
        if win is None:
            continue
        s, scheduled_at = win
        action = _action_of(r)
        is_soft_proactive = str(r["created_by"] or "") != "owner" or bool(action)
        if is_soft_proactive:
            async with brain.pool.acquire() as conn:
                gate = await interrupt_bandit.should_deliver_now(
                    conn, brain.sealer, oldest_queued_at=scheduled_at, now=now,
                )
            if not gate["deliver"]:
                continue
        if action:
            try:
                result = await run_media(brain, r)
                summary = result.get("summary") or media_routines.summarize(result)
            except Exception as exc:  # noqa: BLE001 — 例行失败也要交一期，避免卡槽
                summary = f"没做成：{type(exc).__name__}"
                result = {"ok": False, "error": str(exc)}
                async with brain.pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE routines SET last_result = $2::jsonb WHERE id = $1",
                        r["id"], json.dumps(result, ensure_ascii=False),
                    )
            prompt = MEDIA_PROMPT.format(
                title=brain.sealer.open(r["title"]), summary=summary,
            )
        else:
            prompt = PROMPT.format(title=brain.sealer.open(r["title"]), prompt=brain.sealer.open(r["prompt"]))
        enq = await bsched._enqueue_bridge_scheduled_job(
            brain, JOB, f"r{r['id']}-{s}", prompt,
            extra_ctx={"routine_id": int(r["id"]), "tell": True, "tell_thread": r["tell_thread"], "tell_topic": r["pin_key"],
                       "media": bool(action), "owner_scheduled": (str(r["created_by"] or "") == "owner" and not bool(action))},
            now=now, budgeted=False)
        async with brain.pool.acquire() as conn:
            await conn.execute("UPDATE routines SET last_slot = $2, last_run_at = now() WHERE id = $1", r["id"], s)
        ran.append((int(r["id"]), s, enq[1] if enq else None))
    return ran


# ---------- 设置里「她定期做的事」的接口 ----------

async def api_list(request: Any, who: Any) -> Any:
    """GET /api/routines → {mine: 她建的例行, builtin: 箱庭自带的定时任务和停没停}"""
    async with http_core.state.pool.acquire() as c:
        return http_core._json(200, {"mine": await listing(c, http_core.state.sealer), "builtin": await builtin(c)})


async def api_update(request: Any, who: Any) -> Any:
    """POST /api/routines/{id} {enabled?, times?, weekdays?}"""
    b = await http_core._body(request)
    try:
        async with http_core.state.pool.acquire() as c:
            r = await update(c, http_core.state.sealer, int(request.path_params["rid"]),
                             enabled=b.get("enabled") if isinstance(b.get("enabled"), bool) else None,
                             times=b.get("times"), weekdays=b.get("weekdays"))
    except RoutineError as exc:
        raise ValueError(str(exc)) from exc
    if r is None:
        return http_core._json(404, {"error": "not_found", "detail": "没有这条例行"})
    await http_core.audit(who, "routine_update", {"id": r["id"], "fields": sorted(k for k in b if k in ("enabled", "times", "weekdays"))}, {"ok": True})
    return http_core._json(200, {"routine": r})


async def api_delete(request: Any, who: Any) -> Any:
    async with http_core.state.pool.acquire() as c:
        ok = await remove(c, int(request.path_params["rid"]))
    await http_core.audit(who, "routine_delete", {"id": int(request.path_params["rid"])}, {"ok": ok})
    return http_core._json(200 if ok else 404, {"ok": ok})


async def api_builtin(request: Any, who: Any) -> Any:
    """POST /api/routines/builtin/{job} {enabled}：停或开箱庭自带的一个定时任务"""
    b = await http_core._body(request)
    if not isinstance(b.get("enabled"), bool):
        raise ValueError("enabled 要是 true 或 false")
    try:
        async with http_core.state.pool.acquire() as c:
            await set_builtin(c, request.path_params["job"], b["enabled"], who.actor)
    except RoutineError as exc:
        raise ValueError(str(exc)) from exc
    return http_core._json(200, {"ok": True})


def routes() -> list[Any]:
    from starlette.routing import Route

    owner = http_core.api("sealed", owner_only=True)
    return [
        Route("/api/routines", owner(api_list), methods=["GET"]),
        Route("/api/routines/builtin/{job}", owner(api_builtin), methods=["POST"]),
        Route("/api/routines/{rid:int}", owner(api_update), methods=["POST"]),
        Route("/api/routines/{rid:int}", owner(api_delete), methods=["DELETE"]),
    ]
