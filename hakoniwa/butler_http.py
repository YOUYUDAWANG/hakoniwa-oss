"""管家、虹夏信箱、简报、笔记与心跳的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from typing import Any

import anyio
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from . import (
    attachments,
    attention,
    auth as auth_gate,
    card_followup,
    chat_tasks,
    daytalk,
    domains,
    events,
    follow,
    heart,
    insight,
    jobs_registry,
    live,
    mail_projection,
    music_runtime_adapter,
    nijika_artifacts,
    nijika_bridge,
    ops_health,
    plain_chat,
    persona_cards,
    portrait,
    task_execution,
    task_reliability,
    relayed_consent,
    space_control,
    views,
)
from .auth import SCOPES, Principal
from . import chat_bridge_runtime as butler_jobs, confirm_cards as butler_items
from .brain import (
    llm as butler_llm,
    schedule as butler_schedule,
    stream as butler_stream,
)
from .chat_bridge_runtime import (
    ButlerOff,
    IntentError,
    MAX_NOTE,
    NOTE_KEY_RE,
    clean_chat_input,
    extract_tool_log,
    get_prefs,
    resolve_intent,
    set_prefs,
)
from .chat_scope import scope_key, scoped_parent
from .http_core import _body, _json, _normalize_focus_context, api, audit, jobs_on, now, server_stopping, state, today
from .making_clean import present_making_brief
from .nenrin import NenrinError

log = logging.getLogger("hakoniwa")
heart.bind_bridge_status(
    lambda conn: nijika_bridge.bridge_is_online(conn),
    lambda conn: nijika_bridge.bridge_ever_connected(conn),
)

# ---------- 管家 ----------

ASK_JOBS = ("ask", "intake", "mentor")  # 带 sealed+write 的 key（爱丽丝、Grok Bot）能用的；别的只有本人能点
PERIODIC_BRIEF_KINDS = ("早报", "晚间整理", "周回顾", "月报", "年度回顾")
MAKING_BASE_KINDS = ("自由时间制物", "深研手记", "晨间带回")


def _normalize_brief_kind(raw_kind: str) -> tuple[str, bool]:
    base = (raw_kind or "").split("·", 1)[0]
    return base, base in MAKING_BASE_KINDS


def _enrich_making_brief_item(item: dict[str, Any], title: str, body: str, kind: str, slug: str) -> dict[str, Any]:
    pres = present_making_brief(title, body, kind=kind, slug=slug)
    item["title"] = pres["title"]
    item["raw_title"] = title
    item["summary"] = pres["summary"]
    item["clean_body"] = pres["clean_body"]
    item["meta_lines"] = pres["meta_lines"]
    return item


async def _briefs(conn: Any, d: Any) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT DISTINCT ON (kind) id, kind, slug, on_date, title, body, waiting, created_at, seen_at FROM briefs
           WHERE (kind IN ('早报', '晚间整理') AND on_date >= $1::date - 1)
              OR (kind = '周回顾' AND on_date > $1::date - 7)
              OR (kind = '月报' AND on_date > $1::date - 31)
              OR (kind = '年度回顾' AND on_date > $1::date - 366)
           ORDER BY kind, on_date DESC""", d)
    making_rows = await conn.fetch(
        """SELECT id, kind, slug, on_date, title, body, waiting, created_at, seen_at FROM briefs
           WHERE kind NOT IN ('早报', '晚间整理', '周回顾', '月报', '年度回顾')
             AND on_date > $1::date - 30
           ORDER BY on_date DESC, id DESC LIMIT 6""",
        d,
    )
    order = {"早报": 0, "晚间整理": 1, "周回顾": 2, "月报": 3, "年度回顾": 4, "自由时间制物": 5, "深研手记": 6, "晨间带回": 7}
    out = []
    seen_ids: set[int] = set()
    for r in [*rows, *making_rows]:
        if r["id"] in seen_ids:
            continue
        seen_ids.add(r["id"])
        title, body = state.sealer.open(r["title"]), state.sealer.open(r["body"])
        raw_waiting = r["waiting"] or []
        waiting = json.loads(raw_waiting) if isinstance(raw_waiting, str) else raw_waiting
        base_kind, is_making = _normalize_brief_kind(r["kind"])
        item: dict[str, Any] = {"id": r["id"], "kind": base_kind, "raw_kind": r["kind"], "slug": r["slug"] or "", "is_making": is_making,
                                "on_date": r["on_date"].isoformat(), "title": title, "body": body,
                                "waiting": waiting if isinstance(waiting, list) else [],
                                "created_at": r["created_at"].isoformat(),
                                "seen_at": r["seen_at"].isoformat() if r["seen_at"] else None,
                                "changed": await follow.changed_since(conn, follow.refs(title, body), r["created_at"])}
        if is_making:
            _enrich_making_brief_item(item, title, body, base_kind, r["slug"] or "")
        out.append(item)
    return sorted(out, key=lambda b: (b["is_making"], b["on_date"] != d.isoformat(), order.get(b["kind"], 9)))


async def _with_changes(conn: Any, its: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """建议写下之后，它依据的事实（why 里的 #编号、要取代的那条）有没有变。"""
    from datetime import datetime as _dt
    for i in its:
        ids = follow.refs(i["why"], i["title"]) + ([i["basis"]] if i.get("basis") else [])
        i["changed"] = await follow.changed_since(conn, sorted(set(ids)), _dt.fromisoformat(i["created_at"]))
    return its


@api("sealed")
async def api_butler(request: Request, who: Principal) -> Response:
    """管家的现状：今天的话、等你定的建议、最近做了什么、最近几轮、对话流历史、设置（key 只给尾号）。"""
    d = today()
    async with state.pool.acquire() as conn:
        cfg = await butler_llm.load_config(conn, state.sealer)
        recent_items = await butler_items.recent(conn, state.sealer, d, days=14, limit=60)
        run_rows = await conn.fetch(
            """WITH RECURSIVE chats AS (
                 SELECT id, id AS root_id FROM butler_runs
                 WHERE thread_id IS NULL AND job IN ('ask','intake','mentor','organize','inspect','backfill')
                 UNION ALL SELECT r.id,c.root_id FROM butler_runs r JOIN chats c ON r.thread_id=c.id
               ), selected AS (
                 SELECT root_id FROM chats GROUP BY root_id ORDER BY max(id) DESC LIMIT 30
               ) SELECT r.*, c.root_id FROM butler_runs r LEFT JOIN chats c ON c.id=r.id
               WHERE (c.root_id IN (SELECT root_id FROM selected)
                  OR r.id IN (SELECT id FROM butler_runs WHERE trigger <> 'heart' ORDER BY id DESC LIMIT 12))
                 AND ($1 OR (
                      NOT EXISTS (SELECT 1 FROM chat_messages cm JOIN persona_cards pc ON pc.thread_id=cm.thread_id WHERE cm.run_id=r.id)
                      AND NOT EXISTS (SELECT 1 FROM chat_threads ct WHERE ct.id=r.origin_thread_id AND ct.thread_kind='task')
                      AND NOT EXISTS (SELECT 1 FROM chat_messages cm JOIN chat_threads ct ON ct.id=cm.thread_id WHERE cm.run_id=r.id AND ct.thread_kind='task')
                 ))   -- 心跳一天上百轮，不占「最近几轮」，在「她的心事」里看
               ORDER BY r.id DESC""", persona_cards.owner_can_read(who)
        )
        items_by_run: dict[int, list[dict[str, Any]]] = {}
        run_ids = [r["id"] for r in run_rows]
        linked = await conn.fetch("""SELECT i.*, i.run_id AS chat_run FROM butler_items i WHERE i.run_id=ANY($1::bigint[])
            UNION SELECT i.*, l.run_id AS chat_run FROM butler_items i JOIN butler_chat_items l ON l.item_id=i.id
            WHERE l.run_id=ANY($1::bigint[]) ORDER BY id""", run_ids)
        for row in linked:
            items_by_run.setdefault(row["chat_run"], []).append(butler_items._out(row, state.sealer, d))
        formatted_runs: list[dict[str, Any]] = []
        for r in run_rows:
            raw_in = state.sealer.open(r["input"]) if r["input"] else ""
            cleaned = clean_chat_input(raw_in, r["job"])
            raw_tx = state.sealer.open(r["transcript"]) if r["transcript"] else ""
            live = state.brain.live_runs.get(r["id"])
            tool_log = list(live.get("tool_log") or []) if live else (extract_tool_log(raw_tx) if raw_tx else [])
            attached = await attachments.describe(conn, state.sealer, r["request_context"])
            rc_data: dict[str, Any] = {}
            if r["request_context"]:
                with contextlib.suppress(ValueError, TypeError):
                    rc_data = json.loads(state.sealer.open(r["request_context"]) or "{}")
            formatted_runs.append({
                "attachments": attached,
                "focus_context": rc_data.get("focus_context"),
                "chat_scope": rc_data.get("chat_scope"),
                "id": r["id"],
                "job": r["job"],
                "label": butler_jobs.JOBS[r["job"]].label if r["job"] in butler_jobs.JOBS else r["job"],
                "trigger": r["trigger"],
                "model": r["model"],
                "status": r["status"],
                "steps": max(int(r["steps"] or 0), int((live or {}).get("steps") or 0)),
                "tokens_in": r["tokens_in"],
                "tokens_out": r["tokens_out"],
                "error": r["error"],
                "answer": butler_llm.visible_reply(state.sealer.open(r["summary"])) if r["summary"] else butler_llm.visible_reply((live or {}).get("partial_text") or "", streaming=True),
                "detail": state.sealer.open(r["detail"]) if r.get("detail") else "",
                "input": raw_in,
                "display_input": cleaned["display_input"],
                "context_question": cleaned["context_question"],
                "context_area": cleaned["context_area"],
                "thread_id": r["thread_id"],
                "root_id": r["root_id"],
                "tool_log": tool_log,
                "live": {
                    "phase": live.get("phase", "thinking"),
                    "active_tool": live.get("active_tool"),
                    "partial_text": butler_llm.visible_reply(live.get("partial_text", ""), streaming=True),
                    "steps": max(int(r["steps"] or 0), int(live.get("steps") or 0)),
                } if live else None,
                "items": items_by_run.get(r["id"], []),
                "started_at": r["started_at"].isoformat(),
                "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            })
        out = {
            "config": butler_llm.public_config(cfg),
            "prefs": await get_prefs(conn),
            "loop": state.loop is not None,
            "briefs": await _briefs(conn, d),
            "pending": await _with_changes(conn, await butler_items.pending(conn, state.sealer, d)),
            "info_gaps": [],  # Raw field gaps are only evidence for the model, never questions to the user.
            "recent": recent_items[:30],
            "stats": await butler_items.stats(conn),
            "inflight": await butler_items.inflight(conn, state.sealer, d),
            "usage": await state.brain.usage(conn),
            "goals_unsynced": [dict(r) for r in await conn.fetch(
                "SELECT id, title, sync_state, sync_error FROM goals WHERE sync_state <> 'ok' ORDER BY id")],
            "jobs": [{"name": j.name, "label": j.label} for j in butler_jobs.JOBS.values()],
            "runs": formatted_runs[:12],
            "missed": await butler_schedule.missed(conn, now()),
            "schedule_plan": butler_schedule.plan(),   # 实际会定时跑的任务和时刻；设置页照它显示
            "chat_turns": [r for r in reversed(formatted_runs) if r["job"] in ("ask", "intake", "mentor", "organize", "inspect", "backfill")],
            "chat_titles": await _chat_titles(conn),
            "chat_archived": await _chat_archived(conn),
        }
    return _json(200, out)


PORTRAIT_SHOWN = 3   # 「等你定」里一次摆几条她对你的理解（数值是 agent 定的，和她一天最多提 3 条对齐）


@api("sealed")
async def api_space_decide(request: Request, who: Principal) -> Response:
    """新空间顶栏「等你定」（2026-11-15）：旧桌面「今天」里要你点头的几样，一次取齐。
    设计约定：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。
    /api/butler 一次五六百 KB（带着对话历史），/api/today 还要连年轮算资源；顶栏的件数隔一会儿要刷新，不能每次拉那两个。
    每一样都和那两个接口里同名的字段是同一个函数算的、同样的筛法，意思不变；定、回、发、标处理了仍走原来的接口。
    sampled_at：这份件数是什么时候采的（backend-standard 规范 1）；读不到时前端标 unavailable，不把失败画成「0 件刚刷新」。"""
    d = today()
    sampled = now().isoformat()
    async with state.pool.acquire() as conn:
        people = await domains.people_digest(conn, state.sealer, d)
        out: dict[str, Any] = {
            "sampled_at": sampled,
            "pending": await _with_changes(conn, await butler_items.pending(conn, state.sealer, d)),   # 同 /api/butler 的 pending
            "cards": [c for c in await views.cards(conn) if c["state"] == "open" and c["kind"] == "ask"],   # 同旧「今天」：别的 agent 在等回话的
            "promises": [p for p in people["promises"]   # 同 /api/today 的 promises
                         if p["direction"] == "我答应的" and p["in_days"] is not None and p["in_days"] <= 3],
            "drafts": [],
            "mail_todo": [],
            # 她对你的理解、等你确认的（计划阶段 2.1：要你处理的事只在一处）。以前只在旧桌面的「对你的理解」里，新空间看不到。
            # 一次只摆最新的 PORTRAIT_SHOWN 条（她一天最多提 3 条，攒下的一下全摆出来会把件数撑大），定掉一条再补下一条
            "portrait": [{"id": x["id"], "facet_label": x["facet_label"], "text": x["text"], "quotes": (x.get("quotes") or [])[:2],
                          "created_at": x["created_at"]}
                         for x in (await portrait.listing(conn, state.sealer, d, ("proposed",)))[:PORTRAIT_SHOWN]],
        }
        if who.can("mail"):   # 同 /api/today 的 mail.pending 和 mail.todo
            out["drafts"] = (await mail_projection.mailbox_today(conn, state.sealer))["pending"]
            out["mail_todo"] = (await mail_projection.info_today(conn, state.sealer, d))["todo"]
    return _json(200, out)


THREAD_TITLE_PREFIX = "chat_title:"   # 会话改名：settings 里一条一个，标题是用户自己的话，和对话内容一样封存
THREAD_ARCHIVED_PREFIX = "chat_archived:"  # 会话归档：与标题同用 settings，有键即归档（LibreChat 式侧栏，不新开表）


async def _chat_titles(conn: Any) -> dict[str, str]:
    rows = await conn.fetch("SELECT key, value FROM settings WHERE key LIKE $1", THREAD_TITLE_PREFIX + "%")
    out: dict[str, str] = {}
    for r in rows:
        with contextlib.suppress(Exception):
            title = state.sealer.open(r["value"])
            if title:
                out[r["key"][len(THREAD_TITLE_PREFIX):]] = title
    return out


async def _chat_archived(conn: Any) -> list[str]:
    rows = await conn.fetch("SELECT key FROM settings WHERE key LIKE $1", THREAD_ARCHIVED_PREFIX + "%")
    return sorted(r["key"][len(THREAD_ARCHIVED_PREFIX):] for r in rows)


async def _require_thread_root(conn: Any, root: int) -> bool:
    return bool(await conn.fetchval(
        "SELECT 1 FROM butler_runs WHERE id=$1 AND trigger='owner' AND thread_id IS NULL", root))


@api("sealed", owner_only=True)
async def api_butler_thread_title(request: Request, who: Principal) -> Response:
    """给一段对话（以它第一轮的编号为准）改名；传空就恢复成按第一句话自动起的名字。"""
    root = request.path_params["root_id"]
    b = await _body(request)
    title = " ".join(str(b.get("title") or "").split())[:40]
    key = f"{THREAD_TITLE_PREFIX}{root}"
    async with state.pool.acquire() as conn:
        if not await _require_thread_root(conn, root):
            return _json(404, {"error": "not_found", "detail": "没有这段对话"})
        if title:
            await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                                  ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                               key, state.sealer.seal(title), who.actor)
        else:
            await conn.execute("DELETE FROM settings WHERE key=$1", key)
    await audit(who, "butler_thread_title", {"root": root, "chars": len(title)}, {"ok": True})
    return _json(200, {"root_id": root, "title": title})


@api("sealed", owner_only=True)
async def api_butler_thread_archive(request: Request, who: Principal) -> Response:
    """归档 / 取消归档一段对话（assistant-ui ThreadList onArchive / onUnarchive）。"""
    root = request.path_params["root_id"]
    b = await _body(request)
    archived = b.get("archived", True) is not False
    key = f"{THREAD_ARCHIVED_PREFIX}{root}"
    async with state.pool.acquire() as conn:
        if not await _require_thread_root(conn, root):
            return _json(404, {"error": "not_found", "detail": "没有这段对话"})
        if archived:
            await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                                  ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                               key, state.sealer.seal("1"), who.actor)
        else:
            await conn.execute("DELETE FROM settings WHERE key=$1", key)
    await audit(who, "butler_thread_archive", {"root": root, "archived": archived}, {"ok": True})
    return _json(200, {"root_id": root, "archived": archived})

_MODEL_FAULT_KEYS = frozenset({"model", "image", "insight"})


@api("sealed", owner_only=True)
async def api_butler_config_get(request: Request, who: Principal) -> Response:
    """设置「模型与定时」轻量读取：网关配置、开关、调度时刻、模型相关开着故障与思考层同步状态，不带对话历史。"""
    async with state.pool.acquire() as conn:
        cfg = await butler_llm.load_config(conn, state.sealer)
        open_faults = [f for f in await ops_health.list_open(conn, limit=20) if f.get("key") in _MODEL_FAULT_KEYS]
        fail_rows = await conn.fetch(
            """SELECT model, count(*) AS fails, max(at) AS last_at,
                      (array_agg(error ORDER BY at DESC))[1] AS last_error
               FROM model_calls
               WHERE NOT ok AND at >= now() - interval '24 hours' AND model <> ''
               GROUP BY model
               ORDER BY fails DESC, last_at DESC
               LIMIT 8"""
        )
        hg_slots: dict[str, Any] = {}
        hg_console_url = ""
        if cfg.base_url and cfg.api_key and any(
            str(m or "").strip().startswith("slot/")
            for m in (cfg.model_chat, cfg.model_deep, cfg.model_fast, cfg.model_image, cfg.model_review, cfg.model_song_art)
        ):
            client = butler_llm.LLM(cfg, transport=getattr(state, "llm_transport", None), timeout=3.0)
            try:
                hg_slots = await client.slots()
            finally:
                await client.aclose()
            hg_console_url = os.environ.get("HAKONIWA_HG_CONSOLE_URL", "").strip()
            if not hg_console_url and cfg.base_url.startswith(("https://", "http://")):
                from urllib.parse import urlsplit
                u = urlsplit(cfg.base_url)
                host = u.netloc
                if host:
                    if u.scheme == "https":
                        if host.startswith("cpa."):
                            host = "hg." + host[4:]
                        hg_console_url = f"https://{host}/#slots"
                    elif hg_slots:
                        hg_console_url = f"http://{host}/#slots"
        out = {
            "config": butler_llm.public_config(cfg),
            "prefs": await get_prefs(conn),
            "loop": state.loop is not None,
            "schedule_plan": butler_schedule.plan(),
            "faults": open_faults,
            "insight": insight.read_runtime_status(state.settings, cfg),
            "hg_slots": hg_slots,
            "hg_console_url": hg_console_url,
            "recent_failures": [
                {
                    "model": r["model"],
                    "fails": int(r["fails"]),
                    "last_at": r["last_at"].isoformat() if r["last_at"] else None,
                    "last_error": str(r["last_error"] or "")[:200],
                }
                for r in fail_rows
            ],
        }
    return _json(200, out)


_OPS_SOURCE_LABELS = {
    "mac": "Mac 采集器（日记、照片）",
    "mac-collector": "Mac 采集器",
    "github": "GitHub",
    "nenrin": "年轮",
    "hibi": "日々 Hibi",
    "iphone": "iPhone 快捷指令",
    "wallet": "Apple Pay 流水",
    "apple_health": "Apple 健康",
    "health": "Apple 健康",
}


@api("sealed", owner_only=True)
async def api_butler_ops(request: Request, who: Principal) -> Response:
    """「机器」页运维面板轻量读取：采集源断流、周期任务健康、用量统计、最近 12 轮非心跳运行记录与漏跑期次，不带对话历史。"""
    sampled = now()
    async with state.pool.acquire() as conn:
        cfg = await butler_llm.load_config(conn, state.sealer)
        usage = await state.brain.usage(conn)
        missed = await butler_schedule.missed(conn, sampled)
        jobs = await jobs_registry.health(conn, jobs_on())
        srcs = await events.sources(conn)
        sources_down = [
            {
                "source": s["source"],
                "label": _OPS_SOURCE_LABELS.get(s["source"], s["source"]),
                "hours": round(s["age"] / 3600) if s.get("age") is not None else None,
                "last_at": s.get("last_at"),
                "expect": s.get("expect"),
            }
            for s in srcs
            if s.get("stale")
        ]
        run_rows = await conn.fetch(
            """SELECT id, job, trigger, model, status, steps, tokens_in, tokens_out, error, summary, started_at, finished_at
               FROM butler_runs WHERE trigger <> 'heart'
                 AND ($1 OR (
                      NOT EXISTS (SELECT 1 FROM chat_messages cm JOIN persona_cards pc ON pc.thread_id=cm.thread_id WHERE cm.run_id=butler_runs.id)
                      AND NOT EXISTS (SELECT 1 FROM chat_threads ct WHERE ct.id=butler_runs.origin_thread_id AND ct.thread_kind='task')
                      AND NOT EXISTS (SELECT 1 FROM chat_messages cm JOIN chat_threads ct ON ct.id=cm.thread_id WHERE cm.run_id=butler_runs.id AND ct.thread_kind='task')
                 ))
               ORDER BY id DESC LIMIT 12""", persona_cards.owner_can_read(who)
        )
        runs_out: list[dict[str, Any]] = []
        for r in run_rows:
            live = state.brain.live_runs.get(r["id"])
            answer = (
                butler_llm.visible_reply(state.sealer.open(r["summary"]))
                if r["summary"]
                else butler_llm.visible_reply((live or {}).get("partial_text") or "", streaming=True)
            )
            runs_out.append({
                "id": r["id"],
                "job": r["job"],
                "label": butler_jobs.JOBS[r["job"]].label if r["job"] in butler_jobs.JOBS else r["job"],
                "trigger": r["trigger"],
                "model": r["model"],
                "status": r["status"],
                "steps": max(int(r["steps"] or 0), int((live or {}).get("steps") or 0)),
                "tokens_in": r["tokens_in"],
                "tokens_out": r["tokens_out"],
                "error": r["error"],
                "answer": answer,
                "started_at": r["started_at"].isoformat(),
                "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            })
    return _json(200, {
        "ready": cfg.ready,
        "sampled_at": sampled.isoformat(),
        "sources_down": sources_down,
        "jobs": jobs,
        "usage": usage,
        "runs": runs_out,
        "missed": missed,
    })


@api("sealed", owner_only=True)
async def api_butler_config(request: Request, who: Principal) -> Response:
    b = await _body(request)
    prefs = b.pop("prefs", None)
    async with state.pool.acquire() as conn:
        await butler_llm.save_config(conn, state.sealer, b, who.actor)
        if prefs:
            await set_prefs(conn, prefs, who.actor)
        cfg = await butler_llm.load_config(conn, state.sealer)
        out: dict[str, Any] = {"config": butler_llm.public_config(cfg), "prefs": await get_prefs(conn)}
    insight_sync = (
        {"ok": True, "changed": False, "skipped": "native_backend"}
        if insight.uses_native(state.settings)
        else await insight.sync_runtime_config(state.settings, cfg, restart=True, wait_ready=False)
    )
    out["insight_sync"] = insight_sync
    out["insight"] = (
        {"backend": "native", "ok": True}
        if insight.uses_native(state.settings)
        else insight.read_runtime_status(state.settings, cfg)
    )
    await audit(who, "butler_config", {"fields": sorted(b), "prefs": sorted(prefs or {})}, {"ready": cfg.ready, "insight_changed": bool(insight_sync.get("changed"))})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_butler_models(request: Request, who: Principal) -> Response:
    """从网关拉一遍模型列表。可以带还没保存的地址和 key 先试。"""
    b = await _body(request)
    cfg = await state.brain.config()
    for k in ("kind", "base_url", "api_key"):
        if str(b.get(k) or "").strip():
            setattr(cfg, k, str(b[k]).strip().rstrip("/") if k == "base_url" else str(b[k]).strip())
    if not cfg.api_key:
        return _json(400, {"error": "invalid", "detail": "先填 key"})
    client = butler_llm.LLM(cfg, transport=getattr(state, "llm_transport", None), timeout=20.0)
    try:
        models = await client.models()
    finally:
        await client.aclose()
    return _json(200, {"models": models})


REPLY_FORMS = ("bubble", "page", "long", "voice_call")   # 从哪个入口说的：气泡、整页对话、请她细说


@api("sealed")
async def api_butler_run(request: Request, who: Principal) -> Response:
    b = await _body(request)
    job = str(b.get("job") or "")
    if who.kind != "owner" and (job not in ASK_JOBS or not auth_gate.allows(who, "butler_turn")):   # 和 MCP 的 butler_ask 同一道闸门
        return _json(403, {"error": "forbidden", "detail": f"key 只能问管家（ask）和一句话录入（intake）；{auth_gate.RESOURCE_HINTS['butler_turn']}"})
    thread = b.get("thread")
    thread_id = int(thread) if isinstance(thread, int) and not isinstance(thread, bool) else None
    if thread_id is not None:
        async with state.pool.acquire() as conn:
            if not await persona_cards.can_read_run(conn, who, thread_id):
                return _json(404, {"detail": "没有这一轮"})
    depth = str(b.get("depth") or "auto")
    context: dict[str, Any] = {}
    text = str(b.get("text") or "")
    focus_ctx = _normalize_focus_context(b.get("focus_context")) if who.kind == "owner" and "focus_context" in b else None
    if focus_ctx:
        context["focus_context"] = focus_ctx
    chat_scope = scope_key(b.get("chat_scope")) if who.kind == "owner" else None
    if chat_scope:
        context["chat_scope"] = chat_scope
        async with state.pool.acquire() as conn:
            thread_id = await scoped_parent(conn, state.sealer, thread_id, chat_scope)
        thread = thread_id
    # 从哪个入口说的：气泡（随口一句）、整页对话、请她细说。用户 2026-11-12：「有时候想要长文本 有时候想要气泡
    # 有时候就想要一整页的对话」「我觉得这种还是用入口来区分形态吧」。只认这三个值，别的不带。
    reply_form = str(b.get("reply_form") or "").strip().lower()
    if who.kind == "owner" and reply_form in REPLY_FORMS:
        context["reply_form"] = reply_form
    if who.kind == "owner" and isinstance(b.get("intent"), dict) and b["intent"].get("kind") == "suggest_decide":
        iid = int(b["intent"].get("item_id") or 0) if str(b["intent"].get("item_id") or "").lstrip("-").isdigit() else 0
        if iid > 0:
            async with state.pool.acquire() as conn:
                b_row = await conn.fetchrow("SELECT key, status FROM butler_items WHERE id=$1", iid)
                unified_bridge = await nijika_bridge.bridge_is_online(conn) or await nijika_bridge.bridge_ever_connected(conn)
            if b_row and str(b_row["key"] or "").startswith("brought:"):
                if b_row["status"] not in ("open", "later"):
                    return _json(400, {"error": "invalid", "detail": "这条建议已经不在等你定了"})
                if unified_bridge:
                    ans_txt = str(b["intent"].get("answer") or "").strip()
                    async with state.pool.acquire() as conn:
                        replied_it = await butler_items.reply(conn, state.brain.env(), iid, ans_txt, who)
                    prompt_b = _build_inquire_reply_prompt(replied_it, ans_txt)
                    run_id = await state.brain.start(
                        "ask",
                        "owner",
                        prompt_b,
                        thread_id=thread_id,
                        depth=depth,
                        context={**context, "answered_quote": ans_txt, "replied_item_id": iid, "brought_key": str(b_row["key"] or "")},
                    )
                    await audit(who, "butler_run:ask", {"chars": len(ans_txt), "intent": "suggest_decide", "bridged": True}, {"run": run_id})
                    return _json(200, {"run": run_id})
                bridged = await _bridge_brought_reply(who, item_id=iid, answer=str(b["intent"].get("answer") or ""), thread_id=thread_id, wait_inline=False)
                await audit(who, "butler_run:ask", {"chars": len(str(b["intent"].get("answer") or "")), "intent": "suggest_decide", "bridged": True}, {"run": bridged["run"]})
                return _json(200, {"run": bridged["run"]})
    if who.kind == "owner" and job == "ask" and thread_id is not None and not b.get("intent") and not b.get("attachments"):
        async with state.pool.acquire() as conn:
            p_model = await conn.fetchval("SELECT model FROM butler_runs WHERE id=$1 AND trigger='owner'", thread_id)
            unified_bridge = await nijika_bridge.bridge_is_online(conn) or await nijika_bridge.bridge_ever_connected(conn)
        if p_model == "hermes-nijika" and not unified_bridge:
            bridged = await _bridge_brought_reply(who, item_id=None, answer=text, thread_id=thread_id, wait_inline=False)
            await audit(who, "butler_run:ask", {"chars": len(text), "thread": thread_id, "bridged": True}, {"run": bridged["run"]})
            return _json(200, {"run": bridged["run"]})
    if isinstance(b.get("intent"), dict):   # 前端按钮只传意图，提示词在服务端拼（2026-11-08）
        try:
            async with state.pool.acquire() as conn:
                resolved = await resolve_intent(conn, state.sealer, b["intent"], today(), who.kind, can_mail=who.kind == "owner" or who.can("mail"))
        except IntentError as exc:
            return _json(400, {"error": "invalid", "detail": str(exc)})
        text, job, depth = resolved["text"], resolved["job"], str(b.get("depth") or resolved["depth"])
        if resolved["items"] and who.kind == "owner":
            context["items"] = resolved["items"]
    if who.kind == "owner" and job == "ask":
        visible = b.get("visible_items") or []
        if not isinstance(visible, list) or len(visible) > 30:
            return _json(400, {"detail": "确认事项过多或格式不正确"})
        shown = []
        async with state.pool.acquire() as conn:
            for ref in visible:
                if not isinstance(ref, dict) or not isinstance(ref.get("id"), int):
                    return _json(400, {"detail": "确认事项格式不正确"})
                item = await butler_items.get(conn, state.sealer, ref["id"], today())
                if not item or item["status"] not in ("open", "later"):
                    continue
                shown.append({k: item[k] for k in ("id", "revision", "title", "why", "action", "status")})
            if isinstance(b.get("brief_id"), int) and not isinstance(b.get("brief_id"), bool):
                raw_w = await conn.fetchval("SELECT waiting FROM briefs WHERE id=$1", int(b["brief_id"]))
                w_list = json.loads(raw_w) if isinstance(raw_w, str) else (raw_w or [])
                for w in w_list if isinstance(w_list, list) else []:
                    iid = int(w.get("item_id") or 0) if isinstance(w, dict) else 0
                    if iid:
                        item = await butler_items.get(conn, state.sealer, iid, today())
                        if item and item["status"] in ("open", "later"):
                            shown.append({k: item[k] for k in ("id", "revision", "title", "why", "action", "status")})
        context["items"] = [*context.get("items", []), *[x for x in shown if x["id"] not in {y["id"] for y in context.get("items", [])}]]
    if b.get("attachments"):
        if who.kind != "owner" or job not in ("ask", "intake", "mentor", "organize", "backfill", "inspect"):
            return _json(403, {"detail": "附件只能用于本人的聊天"})
        async with state.pool.acquire() as conn:
            context["attachments"] = await attachments.validate(conn, who.actor, b["attachments"])
    if who.kind == "owner" and job == "ask" and b.get("music_session"):
        async with state.pool.acquire() as conn:
            music_ctx = await music_runtime_adapter.verify_music_session(
                conn, b["music_session"], who.actor, max_age_seconds=30,
            )
        if music_ctx:
            context["music"] = music_ctx
    if who.kind == "owner" and job == "ask" and b.get("space_session"):
        sid = space_control.session_id(b["space_session"])
        surface = str(b.get("space_surface") or "").strip().lower()
        async with state.pool.acquire() as conn:
            if surface in space_control.SURFACES:
                r = await conn.fetchrow(
                    "SELECT revision, surface FROM space_sessions WHERE id=$1 AND owner=$2 AND surface=$3 AND enabled AND updated_at>now()-interval '15 seconds'",
                    sid, who.actor, surface,
                )
            else:
                r = await conn.fetchrow(
                    "SELECT revision, surface FROM space_sessions WHERE id=$1 AND owner=$2 AND enabled AND updated_at>now()-interval '15 seconds'",
                    sid, who.actor,
                )
        if r:
            context["space"] = {"session": sid, "revision": r["revision"], "surface": r["surface"]}
    context["_caller_scopes"] = sorted(who.scopes)
    raw_cid = str(b.get("consent_id") or "").strip()
    raw_rc = b.get("relayed_consent")
    if raw_cid or raw_rc is not None:
        async with state.pool.acquire() as conn, conn.transaction():
            consent = await relayed_consent.resolve_for_enqueue(
                conn, state.sealer, state.settings, who,
                consent_id=raw_cid, relayed_consent=raw_rc, default_matter=text[:400],
            )
        if consent is not None:
            context.update(relayed_consent.enqueue_context_fields(consent))
    run_id = await state.brain.start(job, "owner" if who.kind == "owner" else who.actor, text,
                                     int(thread) if isinstance(thread, int) and not isinstance(thread, bool) else None, depth=depth, context=context)
    await audit(who, f"butler_run:{job}", {"chars": len(text), "depth": depth, "intent": (b.get("intent") or {}).get("kind") if isinstance(b.get("intent"), dict) else None, **({"consent_id": context["relayed_consent_id"]} if context.get("relayed_consent_id") else {})}, {"run": run_id})
    return _json(200, {"run": run_id, **({"consent_id": context["relayed_consent_id"]} if context.get("relayed_consent_id") else {})})


@api("sealed", owner_only=True)
async def api_butler_upload(request: Request, who: Principal) -> Response:
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > attachments.MAX_BYTES:
            return _json(413, {"detail": "每个附件不能超过 10 MB"})
    async with state.brain.sem:
        result = await attachments.ingest(state.pool, state.sealer, state.brain, who.actor,
                                          request.query_params.get("name", ""), bytes(raw))
    await audit(who, "chat_upload", {"chars": result["chars"]}, {"id":result["id"], "method": result["method"]})
    return _json(200, result)


@api("sealed")
async def api_butler_events(request: Request, who: Principal) -> Response:
    run_id = request.path_params["run_id"]
    async with state.pool.acquire() as conn:
        if not await persona_cards.can_read_run(conn, who, run_id):
            return _json(404, {"detail": "没有这一轮"})
    res = await state.brain.result(run_id)
    if res is None or (who.kind != "owner" and res["trigger"] != who.actor):
        return _json(404, {"detail": "没有这一轮"})
    async def events():
        last, prev_run, ticks = None, None, 0
        agui = request.query_params.get("protocol") == "ag-ui"
        agui_state: dict[str, Any] = {}
        while not await request.is_disconnected() and not server_stopping():
            current = await card_followup.present(state, who, await state.brain.result(run_id))
            payload = json.dumps(current, ensure_ascii=False, default=str)
            if payload != last:
                if agui:   # 标准 AG-UI 事件：增量在前，STATE_SNAPSHOT 在后（快照是真相），RUN_FINISHED / RUN_ERROR 压轴
                    events_now = butler_stream.agui_events(prev_run, current, agui_state) if current is not None else []
                    for ev in [e for e in events_now if e["type"] not in butler_stream.AGUI_FINAL]:
                        yield butler_stream.agui_sse(ev)
                    yield butler_stream.agui_sse({"type": "STATE_SNAPSHOT", "snapshot": {"run": current}})
                    for ev in [e for e in events_now if e["type"] in butler_stream.AGUI_FINAL]:
                        yield butler_stream.agui_sse(ev)
                    if current is not None:
                        prev_run = current
                else:
                    yield "event: run\ndata: " + payload + "\n\n"   # 整轮快照，老客户端照旧
                    if current is not None:   # 类型化事件（2026-11-08）：delta / tool / item / ask / recorded / error / done
                        for name, data in butler_stream.diff_events(prev_run, current):
                            yield butler_stream.sse(name, json.dumps(data, ensure_ascii=False, default=str))
                        prev_run = current
                last = payload
            elif ticks % 60 == 0:
                yield ": keepalive\n\n"
            if current is None or current["status"] != "running":
                return
            ticks += 1
            await anyio.sleep(0.04)
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control":"no-cache, no-transform", "X-Accel-Buffering":"no"})


@api("sealed", owner_only=True)
async def api_portrait(request: Request, who: Principal) -> Response:
    """虹夏对用户的理解：确认过的、她提过还没确认的，每条带依据的原话。只有本人能看。"""
    async with state.pool.acquire() as conn:
        rows = await portrait.listing(conn, state.sealer, daytalk.diary_date(now()), for_editor=True)
    return _json(200, {"items": rows, "facets": {k: {"label": v[0], "can_share": v[1] and k in portrait.SHARE_SLOTS} for k, v in portrait.FACETS.items()}})


@api("sealed", owner_only=True)
async def api_portrait_decide(request: Request, who: Principal) -> Response:
    """本人对一条理解的回应：verdict = confirm / correct（带 words）/ drop；或只改 share。"""
    b = await _body(request)
    item_id = request.path_params["item_id"]
    d = daytalk.diary_date(now())
    async with state.pool.acquire() as conn:
        try:
            if b.get("verdict"):
                out = await portrait.decide(conn, state.sealer, item_id, str(b["verdict"]), str(b.get("words") or ""), d, who.actor)
            elif isinstance(b.get("share"), bool):
                out = await portrait.set_share(conn, state.sealer, item_id, b["share"])
            else:
                return _json(400, {"error": "invalid", "detail": "要带 verdict 或 share"})
        except portrait.PortraitError as exc:
            return _json(400, {"error": "invalid", "detail": str(exc)})
        shared = await portrait.sync_shared(conn, state.sealer, state.nenrin, d)   # 开关、纠正、别记：当场写进或收回年轮那条
        out = await portrait.get(conn, state.sealer, item_id) or out
    await audit(who, "portrait_decide", {"item": item_id, "verdict": b.get("verdict"), "share": b.get("share")}, {"status": out.get("status"), "nenrin": {k: len(v) for k, v in shared.items()}})
    return _json(200, {"item": out})


@api("read")
async def api_butler_cancel(request: Request, who: Principal) -> Response:
    """停下正在跑的一轮。本人能停所有的；用 key 的 agent 只能停自己开的那几轮。"""
    run_id = request.path_params["run_id"]
    async with state.pool.acquire() as conn:
        if not await persona_cards.can_read_run(conn, who, run_id):
            return _json(404, {"detail": "没有这一轮"})
    res = await state.brain.result(run_id)
    if res is None or (who.kind != "owner" and res["trigger"] != who.actor):
        return _json(404, {"error": "not_found", "detail": "没有这一轮"})
    stopped = await state.brain.cancel(run_id)
    await audit(who, "butler_cancel", {"run": run_id}, {"stopped": stopped})
    return _json(200, {"stopped": stopped, "detail": "已经叫它停下：正在等模型回话的马上停，正在做的那一步做完就停" if stopped else "这一轮已经结束了"})


@api("sealed", owner_only=True)
async def api_butler_steer(request: Request, who: Principal) -> Response:
    """忙时插话：不另开一轮，注入虹夏正在跑的这一轮（steer）。"""
    run_id = int(request.path_params["run_id"])
    b = await _body(request)
    text = str(b.get("text") or "").strip()
    if not text:
        return _json(400, {"error": "invalid", "detail": "插话不能是空的"})
    async with state.pool.acquire() as conn:
        if not await persona_cards.can_read_run(conn, who, run_id):
            return _json(404, {"detail": "没有这一轮"})
    res = await state.brain.result(run_id)
    if res is None or res.get("status") != "running":
        return _json(409, {"error": "not_running", "detail": "这一轮已经不在跑了，直接发新的一句吧"})
    ok = await nijika_bridge.queue_steer(state.pool, run_id, text)
    if not ok:
        return _json(409, {"error": "not_running", "detail": "这一轮已经不在跑了，直接发新的一句吧"})
    await audit(who, "butler_steer", {"run": run_id, "chars": len(text)}, {"ok": True})
    return _json(200, {"ok": True, "detail": "已插进这一轮，她下一步工具调用后会听到"})


@api("sealed")
async def api_butler_result(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        if not await persona_cards.can_read_run(conn, who, request.path_params["run_id"]):
            return _json(404, {"detail": "没有这一轮"})
    res = await state.brain.result(request.path_params["run_id"])
    if res is None or (who.kind != "owner" and res["trigger"] != who.actor):
        return _json(404, {"error": "not_found", "detail": "没有这一轮"})
    return _json(200, await card_followup.present(state, who, res))


@api("sealed", owner_only=True)
async def api_butler_item_get(request: Request, who: Principal) -> Response:
    del who
    item_id = int(request.path_params["item_id"])
    async with state.pool.acquire() as conn:
        item = await butler_items.get(conn, state.sealer, item_id, today())
    if item is None:
        return _json(404, {"error": "not_found", "detail": "没有这一条待确认事项"})
    hi_reason = task_reliability.high_impact_reason(item) or ""
    hi = bool(hi_reason) or item.get("kind") in ("派活", "结案") or bool(item.get("due"))
    item = {**item, "high_risk": hi, "high_impact_reason": hi_reason, "can_allow_24h": not hi}
    return _json(200, {"item": item})


@api("sealed", owner_only=True)
async def api_butler_decide(request: Request, who: Principal) -> Response:
    b = await _body(request)
    decision = str(b.get("decision") or "")
    allow_24h = bool(b.get("allow_24h"))
    only = b.get("only")
    if only is not None and not (isinstance(only, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in only)):
        return _json(400, {"error": "invalid", "detail": "only 要是待办编号的列表"})
    async with state.pool.acquire() as conn:
        item = await butler_items.decide(conn, state.brain.env(), request.path_params["item_id"], decision, who, only, reason=str(b.get("reason") or ""))
        async with conn.transaction():
            rc_dec = await relayed_consent.on_confirm_item_decided(conn, state.sealer, state.brain, item_id=int(item["id"]), decision=decision, who=who)
            rel_dec = await task_reliability.record_approval_decision(conn, state.sealer, item=item, decision=decision, allow_24h=allow_24h, who=who)
            tasks_changed = await chat_tasks.on_confirm_item_decided(
                conn, state.sealer, item_id=int(item["id"]),
                resumed_threads=rel_dec.get("resumed_threads") or [],
                decision=decision, item_title=str(item.get("title") or ""),
            )
    if tasks_changed:
        task_execution.publish_tasks_changed_after_commit("approval_decided")
    resumed_threads: list[int] = []
    if rel_dec.get("resumed_threads"):
        resumed_threads = await task_reliability.resume_tasks_after_approval(
            state.pool, state.sealer,
            thread_ids=rel_dec["resumed_threads"], decision=decision,
            item_title=str(item.get("title") or ""), who=who,
            approval_item_id=int(item["id"]),
            recover_launch_fn=chat_tasks._runtime_hooks.get("recover_launch"),
        )
    secret = item.pop("secret", None) or {}   # 邀请码：只回给这一次请求，不进审计、不进库
    await audit(who, f"butler_decide:{decision}", {"item": item["id"], "allow_24h": allow_24h}, {"status": item["status"], "grant_created": rel_dec["grant_created"], **({"invite": True} if secret.get("invite_code") else {}), **({"relayed_consent": rc_dec["consent_id"]} if rc_dec else {})})
    return _json(200, {
        "item": item,
        "grant_created": rel_dec["grant_created"],
        "grant_expires_at": rel_dec["grant_expires_at"],
        "resumed_task_threads": resumed_threads,
        **({"invite_code": secret["invite_code"], "invite_minutes": secret.get("minutes")} if secret.get("invite_code") else {}),
        **({"relayed_consent": rc_dec} if rc_dec else {}),
    })


@api("sealed", owner_only=True)
async def api_butler_unclear(request: Request, who: Principal) -> Response:
    """用户点「没看懂」：不算拒绝，管家把这张卡改写成大白话（2026-11-09）。"""
    async with state.pool.acquire() as conn:
        item = await butler_items.unclear(conn, state.brain.env(), request.path_params["item_id"], who, await state.brain.config(),
                                          transport=getattr(state, "llm_transport", None))
    await audit(who, "butler_unclear", {"item": item["id"]}, {"status": item["status"], "reworded": item.get("reworded")})
    return _json(200, {"item": item})


@api("sealed", owner_only=True)
async def api_butler_verify_dispatch(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        item = await butler_items.verify_dispatch(conn, state.brain.env(), request.path_params["item_id"],
                                                  str(b.get("outcome") or ""), str(b.get("evidence") or ""), who)
    await audit(who, "dispatch_verify", {"item": item["id"]}, {"state": item["exec"]["state"]})
    return _json(200, {"item": item})


@api("sealed", owner_only=True)
async def api_butler_self_verify(request: Request, who: Principal) -> Response:
    """让虹夏自己核实一件派活（2026-11-09）：开一轮「核实派活」，她查完把一句话结论记到卡上。"""
    item_id = int(request.path_params["item_id"])
    async with state.pool.acquire() as conn:
        it = await butler_items.get(conn, state.sealer, item_id, today())
    if not it or it["action"].get("type") != "dispatch" or it["status"] != "accepted":
        return _json(404, {"detail": "没有这件派活"})
    try:
        run_id = await state.brain.start("verify", "owner", butler_items.verify_text(it))
    except ButlerOff as exc:
        return _json(409, {"detail": str(exc)})
    await audit(who, "dispatch_self_verify", {"item": item_id}, {"run": run_id})
    return _json(200, {"run": run_id})


NIJIKA_WAKE_WAIT_SECONDS = 8.0
NIJIKA_CLAIM_TIMEOUT_SECONDS = 180.0
NIJIKA_OFFLINE_MSG = "小夏那边的书房暂时离线，留言已存进收件箱，她醒来接着回"


def _can_nijika_inbox(who: Principal, write: bool) -> bool:
    """虹夏收件箱、制物：nijika，或写要 write 加 sealed、读要 sealed。
    以前按名字给 nijika-home-out 开特例（只带 write 也行）；2026-11-14 起它带 nijika 作用域，特例去掉（年轮问题记录）。"""
    if who.kind == "owner" or who.can("nijika"):
        return True
    if write:
        return who.can("write") and who.can("sealed")
    return who.can("sealed")


async def _guard_claimed_nijika_run(run_id: int, event_id: int) -> None:
    await anyio.sleep(NIJIKA_CLAIM_TIMEOUT_SECONDS)
    async with state.pool.acquire() as conn, conn.transaction():
        note = await conn.fetchval("SELECT note FROM events WHERE id=$1 FOR UPDATE", event_id)
        if note == "claimed":
            await conn.execute("UPDATE events SET note='pending', routed_at=now() WHERE id=$1", event_id)
            await conn.execute(
                "UPDATE butler_runs SET status='done', summary=$2, finished_at=now() WHERE id=$1 AND status='running'",
                run_id, state.sealer.seal(NIJIKA_OFFLINE_MSG),
            )
            state.brain.live_runs.pop(run_id, None)


async def _wait_or_settle_nijika_bridge(run_id: int, event_id: int, item_id: int | None) -> str:
    wait_s = max(0.0, float(NIJIKA_WAKE_WAIT_SECONDS))
    step_s = min(0.2, max(0.02, wait_s / 10.0)) if wait_s > 0 else 0.0
    deadline = asyncio.get_running_loop().time() + wait_s
    while True:
        async with state.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT status, note FROM events WHERE id=$1", event_id)
        note = str(row["note"] or "") if row else ""
        status = str(row["status"] or "") if row else ""
        if note == "done" or status == "done":
            return "done"
        if note == "claimed":
            if state.brain.spawn is not None:
                state.brain.spawn(_guard_claimed_nijika_run, run_id, event_id)
            return "started"
        if note.startswith("failed:"):
            return "failed"
        if asyncio.get_running_loop().time() >= deadline:
            break
        await anyio.sleep(step_s)
    async with state.pool.acquire() as conn, conn.transaction():
        cur = await conn.fetchrow("SELECT status, note FROM events WHERE id=$1 FOR UPDATE", event_id)
        cur_note = str(cur["note"] or "") if cur else ""
        if cur_note == "done" or (cur and cur["status"] == "done"):
            return "done"
        if cur_note == "claimed":
            if state.brain.spawn is not None:
                state.brain.spawn(_guard_claimed_nijika_run, run_id, event_id)
            return "started"
        await conn.execute(
            "UPDATE butler_runs SET status='done', summary=$2, finished_at=now() WHERE id=$1 AND status='running'",
            run_id, state.sealer.seal(NIJIKA_OFFLINE_MSG),
        )
        if item_id is not None:
            await conn.execute(
                """UPDATE butler_items SET result=$2,
                     exec=exec || jsonb_build_object('state', 'queued_nijika_inbox', 'offline_notice', true, 'processing_run', $3::bigint)
                   WHERE id=$1""",
                item_id, NIJIKA_OFFLINE_MSG, run_id,
            )
        state.brain.live_runs.pop(run_id, None)
        return "queued_offline"


async def _bridge_brought_reply(
    who: Principal, *, item_id: int | None, answer: str, thread_id: int | None, wait_inline: bool,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    ans = (answer or "").strip()
    if not ans or len(ans) > 1000:
        raise butler_items.ItemError("回答不能为空且不超过 1000 字")
    async with state.pool.acquire() as conn, conn.transaction():
        ancestor, seen = thread_id, set()
        while ancestor is not None:
            if ancestor in seen:
                if who.kind == "owner" and item_id is not None:
                    thread_id = None
                    break
                raise ValueError("会话链无效")
            seen.add(ancestor)
            parent = await conn.fetchrow("SELECT trigger, thread_id, job FROM butler_runs WHERE id=$1", ancestor)
            if parent is None or parent["job"] not in ("ask", "intake", "mentor", "organize", "inspect", "backfill"):
                if who.kind == "owner" and item_id is not None:
                    thread_id = None
                    break
                raise ValueError("接着问的那一轮不存在")
            if who.kind != "owner" and parent["trigger"] != who.actor:
                raise ValueError("无权继续这条会话")
            ancestor = parent["thread_id"]
        if item_id is not None:
            item = await butler_items.reply(conn, state.brain.env(), item_id, ans, who, expected_revision=expected_revision)
            item_key = str(item["key"] or "")
            brought_date = item_key.removeprefix("brought:")[:10]
            brought_title = str(item.get("title") or "")
            brought_detail = str(item.get("detail") or "")
            prev_sid = ""
            raw_input = f"你之前主动问我：「{brought_title}」。\n我现在回答你：「{ans}」。"
        else:
            p_raw = await conn.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", thread_id)
            p_ctx = json.loads(state.sealer.open(p_raw) or "{}") if p_raw else {}
            item = None
            item_id = p_ctx.get("brought_item_id")
            item_key = str(p_ctx.get("brought_key") or "")
            brought_date = str(p_ctx.get("brought_date") or today().isoformat())[:10]
            brought_title = str(p_ctx.get("brought_title") or "")
            brought_detail = str(p_ctx.get("brought_detail") or "")
            prev_sid = str(p_ctx.get("session_id") or "")
            raw_input = ans
        rc = {
            "answered_quote": ans,
            "brought_key": item_key,
            "brought_date": brought_date,
            "brought_item_id": item_id,
            "brought_title": brought_title[:200],
            "brought_detail": brought_detail[:3000],
            "session_id": prev_sid,
        }
        run_id = await conn.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, status, input, thread_id, request_context)
               VALUES ('ask', 'owner', 'hermes-nijika', 'running', $1, $2, $3) RETURNING id""",
            state.sealer.seal(raw_input), thread_id, state.sealer.seal(json.dumps(rc, ensure_ascii=False)),
        )
        if item_id is not None:
            await conn.execute("INSERT INTO butler_chat_items(run_id, item_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", run_id, int(item_id))
            await conn.execute(
                """UPDATE butler_items SET result=$2,
                     exec=exec || jsonb_build_object('state', 'queued_nijika_inbox', 'processing_run', $3::bigint)
                   WHERE id=$1""",
                int(item_id), "已投递到小夏书房收件箱，等她续聊回复", run_id,
            )
        ev_payload = {
            "item_id": item_id,
            "item_key": item_key,
            "date": brought_date,
            "title": brought_title[:200],
            "detail": brought_detail[:3000],
            "answer": ans,
            "run_id": run_id,
            "thread_id": thread_id,
            "session_id": prev_sid,
        }
        ing = await events.ingest(
            conn, state.sealer, source="hakoniwa-reply", kind="brought", payload=ev_payload,
            actor=who.actor, external_id=f"run:{run_id}", title=f"回复 {item_key or brought_date}：{ans[:40]}", urgency="quiet",
        )
        event_id = int(ing["id"])
        await conn.execute(
            "UPDATE events SET status='routed', routed_to='nijika_inbox', note='pending', routed_at=now() WHERE id=$1",
            event_id,
        )
    state.brain.live_runs[run_id] = {"phase": "thinking", "steps": 0, "active_tool": "nijika_inbox", "tool_log": [], "partial_text": ""}
    if wait_inline or state.brain.spawn is None:
        processing = await _wait_or_settle_nijika_bridge(run_id, event_id, item_id)
    else:
        state.brain.spawn(_wait_or_settle_nijika_bridge, run_id, event_id, item_id)
        processing = "started"
    if item_id is not None:
        async with state.pool.acquire() as conn:
            item = await butler_items.get(conn, state.sealer, int(item_id), today())
    return {
        "item": item,
        "run": run_id,
        "event_id": event_id,
        "processing": processing,
        **({"status_message": NIJIKA_OFFLINE_MSG} if processing == "queued_offline" else {}),
    }


async def nijika_inbox_op(
    who: Principal, *, action: str = "poll", event_id: int | None = None, answer: str = "",
    session_id: str = "", error: str = "", claim: bool = False, limit: int = 10,
) -> dict[str, Any]:
    act = (action or "poll").strip().lower()
    if act not in ("poll", "reply", "fail"):
        raise ValueError("action 只能是 poll、reply 或 fail")
    need_write = act != "poll" or bool(claim)
    if not _can_nijika_inbox(who, write=need_write):
        raise PermissionError("403 需要虹夏书房受控钥匙或对应读写作用域")
    if act == "poll":
        lim = max(1, min(int(limit or 10), 50))
        async with state.pool.acquire() as conn:
            if claim:
                async with conn.transaction():
                    rows = await conn.fetch(
                        """SELECT * FROM events
                           WHERE source='hakoniwa-reply' AND routed_to='nijika_inbox'
                             AND (note='pending' OR (note='claimed' AND routed_at < now() - interval '5 minutes'))
                           ORDER BY id ASC LIMIT $1 FOR UPDATE SKIP LOCKED""",
                        lim,
                    )
                    if rows:
                        await conn.execute("UPDATE events SET note='claimed', routed_at=now() WHERE id = ANY($1::bigint[])", [r["id"] for r in rows])
            else:
                rows = await conn.fetch(
                    """SELECT * FROM events
                       WHERE source='hakoniwa-reply' AND routed_to='nijika_inbox' AND note IN ('pending', 'claimed')
                       ORDER BY id ASC LIMIT $1""",
                    lim,
                )
        items_out: list[dict[str, Any]] = []
        for r in rows:
            p = json.loads(state.sealer.open(r["payload"]) or "{}") if r["payload"] else {}
            rid = p.get("run_id")
            if claim and isinstance(rid, int) and rid in state.brain.live_runs:
                state.brain.live_runs[rid] = {
                    "phase": "thinking",
                    "steps": 1,
                    "active_tool": "hermes_resume",
                    "tool_log": [{"step": 1, "name": "hermes_resume", "label": "唤醒小夏书房续聊", "ok": True}],
                    "partial_text": "",
                }
            items_out.append({
                "event_id": r["id"],
                "note": "claimed" if claim else r["note"],
                "received_at": r["received_at"].isoformat(),
                "item_id": p.get("item_id"),
                "item_key": p.get("item_key", ""),
                "date": p.get("date", ""),
                "title": p.get("title", ""),
                "detail": p.get("detail", ""),
                "answer": p.get("answer", ""),
                "run_id": rid,
                "thread_id": p.get("thread_id"),
                "session_id": p.get("session_id", ""),
            })
        await audit(who, "nijika_inbox:poll", {"claim": bool(claim), "limit": lim}, {"count": len(items_out)})
        return {"items": items_out}

    if not isinstance(event_id, int) or isinstance(event_id, bool) or event_id <= 0:
        raise ValueError("请提供有效的 event_id")
    if act == "fail":
        err_msg = (error or "小夏书房续聊失败").strip()[:300]
        async with state.pool.acquire() as conn, conn.transaction():
            r = await conn.fetchrow("SELECT * FROM events WHERE id=$1 AND source='hakoniwa-reply' AND routed_to='nijika_inbox' FOR UPDATE", event_id)
            if r is None:
                raise ValueError("没有这条待处理留言")
            p = json.loads(state.sealer.open(r["payload"]) or "{}") if r["payload"] else {}
            rid = p.get("run_id")
            await conn.execute("UPDATE events SET note=$2, routed_at=now() WHERE id=$1", event_id, f"failed:{err_msg[:120]}")
            if isinstance(rid, int):
                await conn.execute("UPDATE butler_runs SET status='failed', error=$2, finished_at=now() WHERE id=$1 AND status='running'", rid, err_msg)
                state.brain.live_runs.pop(rid, None)
        await audit(who, "nijika_inbox:fail", {"event_id": event_id}, {"ok": True}, ok=False)
        return {"ok": True, "event_id": event_id, "failed": True}

    clean_ans = (answer or "").strip()[:6000]
    if not clean_ans:
        raise ValueError("answer 不能为空")
    sid_clean = (session_id or "").strip()[:160]
    async with state.pool.acquire() as conn, conn.transaction():
        r = await conn.fetchrow("SELECT * FROM events WHERE id=$1 AND source='hakoniwa-reply' AND routed_to='nijika_inbox' FOR UPDATE", event_id)
        if r is None:
            raise ValueError("没有这条待处理留言")
        p = json.loads(state.sealer.open(r["payload"]) or "{}") if r["payload"] else {}
        rid = p.get("run_id")
        iid = p.get("item_id")
        if r["note"] == "done" and r["status"] == "done":
            return {"ok": True, "already_done": True, "event_id": event_id, "run_id": rid, "item_id": iid}
        p["replied_at"] = now().isoformat()
        if sid_clean:
            p["session_id"] = sid_clean
        if isinstance(rid, int):
            cur_run = await conn.fetchrow("SELECT summary, request_context FROM butler_runs WHERE id=$1 FOR UPDATE", rid)
            if cur_run is not None:
                rc = json.loads(state.sealer.open(cur_run["request_context"]) or "{}") if cur_run["request_context"] else {}
                if sid_clean:
                    rc["session_id"] = sid_clean
                old_sum = state.sealer.open(cur_run["summary"]) if cur_run["summary"] else ""
                detail_txt = f"（此前离线提示：{old_sum}）" if old_sum == NIJIKA_OFFLINE_MSG else ""
                tx = json.dumps([
                    {"role": "user", "content": str(p.get("answer") or "")},
                    {"role": "assistant", "content": clean_ans},
                ], ensure_ascii=False)
                await conn.execute(
                    """UPDATE butler_runs
                       SET status='done', steps=1, summary=$2, detail=$3, error='', transcript=$4, request_context=$5, finished_at=now()
                       WHERE id=$1""",
                    rid, state.sealer.seal(clean_ans), state.sealer.seal(detail_txt) if detail_txt else "",
                    state.sealer.seal(tx), state.sealer.seal(json.dumps(rc, ensure_ascii=False)),
                )
            state.brain.live_runs.pop(rid, None)
        if isinstance(iid, int):
            await conn.execute(
                """UPDATE butler_items
                   SET result=$2,
                       exec=exec || jsonb_build_object('state', 'answered', 'processing_status', 'done', 'processing_run', $3::bigint, 'offline_notice', false, 'nijika_session', $4::text)
                   WHERE id=$1""",
                iid, "小夏已在书房回信，见对话", int(rid or 0), sid_clean,
            )
        await conn.execute(
            "UPDATE events SET status='done', note='done', payload=$2, routed_at=now() WHERE id=$1",
            event_id, state.sealer.seal(json.dumps(p, ensure_ascii=False)),
        )
    await audit(who, "nijika_inbox:reply", {"event_id": event_id, "chars": len(clean_ans)}, {"run": rid, "item": iid})
    return {"ok": True, "event_id": event_id, "run_id": rid, "item_id": iid}


@api(SCOPES)   # 认证、跨站检查走 api()；谁能读、谁能回由 nijika_inbox_op 按动作判
async def api_nijika_inbox(request: Request, who: Principal) -> Response:
    """虹夏 WSL 书房收件箱（适配单向隧道轮询拉取与回传续聊结果）。"""
    try:
        if request.method == "GET":
            claim = request.query_params.get("claim", "").lower() in ("1", "true", "yes")
            limit = int(request.query_params.get("limit") or 10)
            out = await nijika_inbox_op(who, action="poll", claim=claim, limit=limit)
        else:
            b = await _body(request)
            out = await nijika_inbox_op(
                who,
                action=str(b.get("action") or "reply"),
                event_id=int(b["event_id"]) if b.get("event_id") is not None else None,
                answer=str(b.get("answer") or ""),
                session_id=str(b.get("session_id") or ""),
                error=str(b.get("error") or ""),
                claim=bool(b.get("claim")),
                limit=int(b.get("limit") or 10),
            )
        return _json(200, out)
    except PermissionError as exc:
        return _json(403, {"error": "forbidden", "detail": str(exc)})
    except (ValueError, TypeError) as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})


async def nijika_making_op(
    who: Principal,
    *,
    slug: str,
    title: str,
    body: str,
    on_date: str | None = None,
    kind: str = "自由时间制物",
) -> dict[str, Any]:
    """虹夏 WSL 自由时间制物 / 晨间带回长文幂等入库（受 nijika-home-out 写钥匙或本人权限保护）。"""
    if not _can_nijika_inbox(who, write=True):
        raise PermissionError("403 需要虹夏书房受控写钥匙或本人权限")
    clean_slug = re.sub(r"[^a-zA-Z0-9._:/-]+", "-", (slug or "").strip()).strip("-")[:120]
    if len(clean_slug) < 2:
        raise ValueError("slug 不能为空且至少 2 个字符")
    base_kind = (kind or "自由时间制物").strip()
    if base_kind not in MAKING_BASE_KINDS:
        raise ValueError(f"kind 只能是：{'、'.join(MAKING_BASE_KINDS)}")
    clean_title = (title or "").strip()[:200]
    if not clean_title:
        raise ValueError("title 不能为空")
    clean_body = (body or "").strip()[:40000]
    if not clean_body:
        raise ValueError("body 不能为空")
    try:
        d_val = domains.coerce(domains.F("on_date", "日期", "date"), on_date) if on_date else today()
    except domains.Invalid as exc:
        raise ValueError(str(exc)) from exc

    sealed_title = state.sealer.seal(clean_title)
    sealed_body = state.sealer.seal(clean_body)

    async with state.pool.acquire() as conn, conn.transaction():
        existing = await conn.fetchrow("SELECT id, kind, on_date, body, seen_at FROM briefs WHERE slug=$1 FOR UPDATE", clean_slug)
        if existing is not None and existing["on_date"] == d_val and existing["kind"].split("·", 1)[0] == base_kind:
            db_kind = existing["kind"]
        else:
            ex_id = int(existing["id"]) if existing is not None else None
            used = {
                r["kind"]
                for r in await conn.fetch(
                    "SELECT kind FROM briefs WHERE on_date=$1 AND ($2::bigint IS NULL OR id <> $2)",
                    d_val, ex_id,
                )
            }
            candidates = [base_kind] + [f"{base_kind}·{n}" for n in range(2, 60)]
            db_kind = next((c for c in candidates if c not in used), f"{base_kind}·99")

        if existing is not None:
            prev_body = state.sealer.open(existing["body"]).strip() if existing["body"] else ""
            next_seen = existing["seen_at"] if prev_body == clean_body else None
            row = await conn.fetchrow(
                "UPDATE briefs SET kind=$2, on_date=$3, title=$4, body=$5, seen_at=$6 WHERE id=$1 RETURNING id, kind, on_date, slug, created_at",
                existing["id"], db_kind, d_val, sealed_title, sealed_body, next_seen,
            )
            created = False
        else:
            row = await conn.fetchrow(
                "INSERT INTO briefs(kind, on_date, title, body, slug) VALUES ($1, $2, $3, $4, $5) RETURNING id, kind, on_date, slug, created_at",
                db_kind, d_val, sealed_title, sealed_body, clean_slug,
            )
            created = True

    await audit(
        who,
        "nijika_making:upsert",
        {"slug": clean_slug, "on_date": d_val.isoformat(), "kind": base_kind, "chars": len(clean_body)},
        {"id": row["id"], "created": created},
    )
    return {
        "ok": True,
        "id": row["id"],
        "slug": clean_slug,
        "kind": base_kind,
        "raw_kind": row["kind"],
        "on_date": row["on_date"].isoformat(),
        "created": created,
    }


@api(SCOPES)   # 认证、跨站检查走 api()；谁能写由 nijika_making_op 判
async def api_nijika_making(request: Request, who: Principal) -> Response:
    """虹夏 WSL 制物长文受控幂等同步接口（支持 nijika-home-out 出口钥匙与本人会话）。"""
    try:
        b = await _body(request)
        out = await nijika_making_op(
            who,
            slug=str(b.get("slug") or ""),
            title=str(b.get("title") or ""),
            body=str(b.get("body") or b.get("body_md") or ""),
            on_date=str(b.get("on_date") or "") or None,
            kind=str(b.get("kind") or "自由时间制物"),
        )
        return _json(200, out)
    except PermissionError as exc:
        return _json(403, {"error": "forbidden", "detail": str(exc)})
    except (ValueError, TypeError) as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})


def _build_inquire_reply_prompt(item: dict[str, Any], answer: str) -> str:
    """组装叩问卡回答的对话提示词：带齐卡片真实背景与已自动收口回执，避免前后台盲搜或误把前台逼进后台。"""
    title = str(item.get("title") or "").strip()
    act = item.get("action") if isinstance(item.get("action"), dict) else {}
    ctx_parts: list[str] = []
    for raw in (item.get("why"), act.get("context"), item.get("detail")):
        piece = str(raw or "").strip()
        if not piece or any(piece in existing for existing in ctx_parts):
            continue
        ctx_parts = [existing for existing in ctx_parts if existing not in piece]
        ctx_parts.append(piece)
    ctx = "\n".join(ctx_parts)
    if len(ctx) > 420:
        ctx = ctx[:419] + "…"

    refs: list[str] = []
    if item.get("id"):
        refs.append(f"卡片 #{item['id']}")
    key = str(item.get("key") or "").strip()
    if key:
        refs.append(f"key={key}")
    ck = str(item.get("concern_key") or "").strip()
    if ck:
        refs.append(f"关联心事={ck}")
    basis = item.get("basis")
    if isinstance(basis, int) and not isinstance(basis, bool) and basis > 0:
        refs.append(f"来源年轮 #{basis}")

    done_bits: list[str] = ["该卡片已由系统记为已回答"]
    ns = (item.get("exec") or {}).get("nenrin_sync") if isinstance(item.get("exec"), dict) else None
    if isinstance(ns, dict):
        if ns.get("closed_fact"):
            rep = ns.get("replaced_by")
            done_bits.append(f"年轮 #{ns['closed_fact']} 已自动结案" + (f"并记为 #{rep}" if rep else ""))
        elif ns.get("already_closed"):
            done_bits.append(f"年轮 #{ns.get('basis') or basis} 原待办此前已关闭")
        elif ns.get("error"):
            done_bits.append(f"年轮同步失败（{str(ns['error'])[:80]}）")

    lines = [
        f"你之前主动问我：「{title}」。",
        f"我现在回答你：「{answer}」。",
    ]
    if ctx:
        lines.append(f"原问题相关背景：{ctx}")
    meta_parts = ["，".join(refs)] if refs else []
    meta_parts.append("；".join(done_bits))
    lines.append(f"卡片状态：{'；'.join(meta_parts)}。")
    lines.append(
        "原卡片已自动收口，无需重复建卡或再收该卡；如果只需顺着回答自然接话或追问细节，直接回复我就好；"
        "只有确实需要另改心事、记长期备忘或后续查办时，再交后台处理。"
    )
    return "\n".join(lines)


@api("sealed", owner_only=True)
async def api_butler_reply(request: Request, who: Principal) -> Response:
    b = await _body(request)
    answer = str(b.get("answer") or "").strip()
    expected_revision = b.get("expected_revision")
    if "expected_revision" in b and (not isinstance(expected_revision, str) or not expected_revision):
        raise butler_items.ItemError("问题版本无效，请重新查看后回答")
    thread = b.get("thread")
    thread_id = int(thread) if isinstance(thread, int) and not isinstance(thread, bool) else None
    item_id = int(request.path_params["item_id"])
    async with state.pool.acquire() as conn:
        item_key = await conn.fetchval("SELECT key FROM butler_items WHERE id=$1", item_id)
        unified_bridge = await nijika_bridge.bridge_is_online(conn) or await nijika_bridge.bridge_ever_connected(conn)
    if isinstance(item_key, str) and item_key.startswith("brought:") and not unified_bridge:
        out = await _bridge_brought_reply(who, item_id=item_id, answer=answer, thread_id=thread_id, wait_inline=True,
                                          expected_revision=expected_revision)
        await audit(who, "butler_reply", {"item": item_id, "chars": len(answer), "bridged": True}, {"status": (out["item"] or {}).get("status"), "run": out["run"], "processing": out["processing"]})
        return _json(200, {k: v for k, v in out.items() if k != "event_id"})
    async with state.pool.acquire() as conn:
        item = await butler_items.reply(conn, state.brain.env(), item_id, answer, who, expected_revision=expected_revision)
    run_id: int | None = None
    prompt = _build_inquire_reply_prompt(item, answer)
    chat_thread: int | None = None
    message_id: int | None = None
    if who.kind == "owner" and thread_id is None:
        # 接进她提问的那段对话（计划阶段 2.1）：卡片是哪一轮写的就回哪一段，找不到就进「虹夏找你」；他的原话进那段对话
        async with state.pool.acquire() as conn:
            origin_run = await conn.fetchval("SELECT run_id FROM butler_items WHERE id=$1", int(item["id"]))
            origin_thread = await plain_chat.thread_of_run(conn, origin_run)
        with contextlib.suppress(ButlerOff, ValueError):
            got = await plain_chat.answer_in_thread(thread_id=origin_thread, answer=answer, prompt=prompt, who=who,
                                                    context={"answered_quote": answer, "replied_item_id": int(item["id"])})
            run_id, chat_thread, message_id = got["run_id"], got["thread_id"], got["message_id"]
    else:
        with contextlib.suppress(ButlerOff, ValueError):
            run_id = await state.brain.start(
                "ask",
                "owner" if who.kind == "owner" else who.actor,
                prompt,
                thread_id=thread_id,
                depth="auto",
                context={"answered_quote": answer, "replied_item_id": int(item["id"])},
            )
    await audit(who, "butler_reply", {"item": item["id"], "chars": len(answer)}, {"status": item["status"], "run": run_id})
    return _json(200, {"item": item, "run": run_id, "thread": chat_thread, "processing": "started" if run_id else "not_started",
                       **({"message_id": message_id} if message_id else {})})


@api("sealed", owner_only=True)
async def api_butler_undo(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        item = await butler_items.undo(conn, state.brain.env(), request.path_params["item_id"], who)
    await audit(who, "butler_undo", {"item": item["id"]}, {"ok": True})
    return _json(200, {"item": item})


@api("sealed")
async def api_briefs(request: Request, who: Principal) -> Response:
    kind = request.query_params.get("kind") or None
    q = (request.query_params.get("q") or "").strip().lower()
    limit = max(1, min(int(request.query_params.get("limit", "30")), 100))
    fetch_limit = max(limit, 400) if q else limit
    async with state.pool.acquire() as conn:
        if kind == "自由时间":
            rows = await conn.fetch(
                "SELECT id, kind, slug, on_date, title, body, waiting, run_id, created_at, seen_at FROM briefs WHERE kind NOT IN ('早报', '晚间整理', '周回顾', '月报', '年度回顾') ORDER BY on_date DESC, id DESC LIMIT $1",
                fetch_limit,
            )
        elif kind == "周期简报":
            rows = await conn.fetch(
                "SELECT id, kind, slug, on_date, title, body, waiting, run_id, created_at, seen_at FROM briefs WHERE kind IN ('早报', '晚间整理', '周回顾', '月报', '年度回顾') ORDER BY on_date DESC, id DESC LIMIT $1",
                fetch_limit,
            )
        elif kind in MAKING_BASE_KINDS:
            rows = await conn.fetch(
                "SELECT id, kind, slug, on_date, title, body, waiting, run_id, created_at, seen_at FROM briefs WHERE (kind=$1 OR kind LIKE $1 || '·%') ORDER BY on_date DESC, id DESC LIMIT $2",
                kind, fetch_limit,
            )
        else:
            rows = await conn.fetch(
                "SELECT id, kind, slug, on_date, title, body, waiting, run_id, created_at, seen_at FROM briefs WHERE ($1::text IS NULL OR kind=$1) ORDER BY on_date DESC, id DESC LIMIT $2",
                kind, fetch_limit,
            )
        run_ids = [r["run_id"] for r in rows if r["run_id"] is not None]
        by_run: dict[int, list[dict[str, Any]]] = {}
        if run_ids:
            i_rows = await conn.fetch(
                "SELECT id, run_id, mode, kind, title, status, result FROM butler_items WHERE run_id = ANY($1::int[]) ORDER BY id",
                run_ids,
            )
            for ir in i_rows:
                by_run.setdefault(ir["run_id"], []).append({
                    "id": ir["id"],
                    "mode": ir["mode"],
                    "kind": ir["kind"],
                    "title": state.sealer.open(ir["title"]),
                    "status": ir["status"],
                    "result": state.sealer.open(ir["result"] or ""),
                })
    briefs_out = []
    for r in rows:
        title = state.sealer.open(r["title"])
        body = state.sealer.open(r["body"])
        base_kind, is_making = _normalize_brief_kind(r["kind"])
        slug_val = r["slug"] or ""
        if q and q not in f"{title} {body} {r['on_date'].isoformat()} {base_kind} {slug_val}".lower():
            continue
        raw_waiting = r["waiting"] or []
        waiting = json.loads(raw_waiting) if isinstance(raw_waiting, str) else raw_waiting
        item: dict[str, Any] = {
            "id": r["id"],
            "kind": base_kind,
            "raw_kind": r["kind"],
            "slug": slug_val,
            "is_making": is_making,
            "on_date": r["on_date"].isoformat(),
            "title": title,
            "body": body,
            "waiting": waiting if isinstance(waiting, list) else [],
            "run_id": r["run_id"],
            "items": by_run.get(r["run_id"], []),
            "created_at": r["created_at"].isoformat(),
            "seen_at": r["seen_at"].isoformat() if r["seen_at"] else None,
        }
        if is_making:
            _enrich_making_brief_item(item, title, body, base_kind, slug_val)
        briefs_out.append(item)
        if len(briefs_out) >= limit:
            break
    return _json(200, {"briefs": briefs_out, **({"scanned": len(rows)} if q else {})})


@api("sealed")
async def api_brief_seen(request: Request, who: Principal) -> Response:
    brief_id = int(request.path_params["brief_id"])
    async with state.pool.acquire() as conn:
        exists = await conn.fetchrow("SELECT id, seen_at FROM briefs WHERE id = $1", brief_id)
        if exists is None:
            return _json(404, {"ok": False, "error": "没有这篇简报或制物"})
        if who.kind == "owner":
            seen_at = await conn.fetchval(
                "UPDATE briefs SET seen_at = coalesce(seen_at, now()) WHERE id = $1 RETURNING seen_at",
                brief_id,
            )
        else:
            seen_at = exists["seen_at"]
    return _json(200, {"ok": True, "id": brief_id, "seen_at": seen_at.isoformat() if seen_at else None})


@api("sealed", owner_only=True)
async def api_butler_notes(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        rows = await conn.fetch("SELECT key, body, updated_at, by_user FROM butler_notes ORDER BY by_user DESC, updated_at DESC")
    return _json(200, {"notes": [{"key": r["key"], "body": state.sealer.open(r["body"]), "updated_at": r["updated_at"].isoformat(), "by_user": r["by_user"]}
                                 for r in rows]})


@api("sealed", owner_only=True)
async def api_butler_note_save(request: Request, who: Principal) -> Response:
    """本人改一条管家笔记，或者新写一条「告诉管家」：以本人的为准，管家以后不能覆盖、不能删。"""
    key, body = request.path_params["key"], str((await _body(request)).get("body") or "").strip()
    if not NOTE_KEY_RE.match(key):
        return _json(400, {"error": "bad_key", "detail": "key 不能有空格和大写字母，3 到 61 个字符"})
    if not body or len(body) > MAX_NOTE:
        return _json(400, {"error": "bad_body", "detail": f"写点什么，不超过 {MAX_NOTE} 字；不要了就删掉"})
    async with state.pool.acquire() as conn:
        await conn.execute("""INSERT INTO butler_notes(key, body, by_user) VALUES ($1, $2, true)
                              ON CONFLICT (key) DO UPDATE SET body=EXCLUDED.body, by_user=true, updated_at=now()""", key, state.sealer.seal(body))
    await audit(who, "butler_note_save", {"key": key}, {"ok": True})
    return _json(200, {"ok": True})


IDENTITY_PROJECT = "用户画像与偏好"


# ---------- 虹夏的心跳：她心里挂着的事，她怎么看、做过什么（影子模式：只想不动、不开口） ----------

@api("sealed", owner_only=True)
async def api_heart(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        out = await heart.overview(conn, state.sealer, now())
    await audit(who, "heart", {}, {"concerns": len(out["concerns"])})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_heart_set(request: Request, who: Principal) -> Response:
    b = await _body(request)
    if not isinstance(b.get("enabled"), bool):
        return _json(400, {"error": "bad_request", "detail": "enabled 要是 true 或 false"})
    async with state.pool.acquire() as conn:
        await heart.set_enabled(conn, b["enabled"], who.actor)
    await audit(who, "heart_set", {"enabled": b["enabled"]}, {"ok": True})
    return _json(200, {"enabled": b["enabled"]})


@api("sealed", owner_only=True)
async def api_heart_add(request: Request, who: Principal) -> Response:
    """本人让她留意一件事。"""
    b = await _body(request)
    title = str(b.get("title") or "").strip()
    try:
        async with state.pool.acquire() as conn:
            cid = await heart.add(conn, state.sealer, "user", f"user:{now():%Y%m%d%H%M%S}", title, str(b.get("why") or ""))
    except heart.HeartError as exc:
        return _json(400, {"error": "bad_request", "detail": str(exc)})
    await audit(who, "heart_add", {}, {"id": cid})
    return _json(200, {"id": cid})


@api("sealed", owner_only=True)
async def api_heart_mark(request: Request, who: Principal) -> Response:
    """本人对一条心事说：这个更重要（pin）、别管这个（mute）、取消（clear）、你想错了其实是…（correct，带 text）。"""
    b = await _body(request)
    try:
        async with state.pool.acquire() as conn:
            out = await heart.user_mark(conn, state.sealer, request.path_params["concern_id"], str(b.get("mark") or ""), str(b.get("text") or ""), now())
    except heart.HeartError as exc:
        return _json(400, {"error": "bad_request", "detail": str(exc)})
    await audit(who, "heart_mark", {"id": request.path_params["concern_id"], "mark": b.get("mark")}, {"status": out["status"]})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_understanding(request: Request, who: Principal) -> Response:
    """管家（和所有 agent）对你的理解：年轮身份层里的事实（能改）、从你的拍板里学到的。管家笔记另见 /api/butler/notes。"""
    identity, err = [], ""
    try:
        ctx = await state.nenrin.call_tool("context_for_task", task="了解用户本人：偏好和习惯", budget_tokens=600)
        mine = {f["id"]: f for f in await state.nenrin.facts(None, IDENTITY_PROJECT)}
        identity = [{"id": f["id"], "text": f["text"], "evidence_date": f.get("evidence_date"), "version": f.get("version"),
                     "category": mine.get(f["id"], {}).get("category"), "correctable": f["id"] in mine} for f in ctx.get("identity") or []]
    except NenrinError as exc:
        err = f"年轮暂时读不到：{str(exc)[:120]}"
    async with state.pool.acquire() as conn:
        stats = await butler_items.stats(conn)
        mine_items = await portrait.listing(conn, state.sealer, daytalk.diary_date(now()), for_editor=True)
    # 2026-11-10 连接：三处「理解」一次给全，网页放在同一页。虹夏的理解（要用户确认）、思考层的速写和洞察（机器综合）、年轮身份层（所有 agent 看到的）。
    sketch, models = "", []
    if insight.enabled(state.settings):
        sketch = await insight.brief(state.settings, pool=state.pool, sealer=state.sealer)
        try:
            models = [
                m for m in (await insight.models(state.settings, pool=state.pool, sealer=state.sealer)).get("models", [])
                if m["id"] != insight.BRIEF_ID
            ]
        except Exception:  # noqa: BLE001 — 思考层读不到不影响另外两处
            models = []
    return _json(200, {"identity": identity, "identity_error": err, "feedback": stats,
                       "portrait": {"items": mine_items, "facets": {k: {"label": v[0], "can_share": v[1] and k in portrait.SHARE_SLOTS} for k, v in portrait.FACETS.items()}},
                       "insight": {"enabled": insight.enabled(state.settings), "sketch": sketch, "models": models}})


@api("sealed", owner_only=True)
async def api_understanding_insight(request: Request, who: Principal) -> Response:
    """思考层一份常驻洞察的全文。机器读完全部记录（含封存内容）写的，所以只有本人能看，key 再大也不行。"""
    mid = request.path_params["model_id"]
    if mid not in {m[0] for m in insight.MODELS}:
        return _json(404, {"error": "not_found", "detail": "没有这一份"})
    if not insight.enabled(state.settings):
        return _json(409, {"error": "insight_off", "detail": "思考层没开"})
    try:
        ask_fn = None
        if insight.uses_native(state.settings):
            cfg = await state.brain.config()
            if cfg.ready:
                async def _ask_native(purpose: str, sys_p: str, usr_p: str) -> str:
                    cli = butler_llm.LLM(cfg, purpose=purpose)
                    rep = await cli.chat(cfg.model(deep=True), sys_p, [{"role": "user", "content": usr_p}], [])
                    return rep.text or ""
                ask_fn = _ask_native
        m = await insight.models(
            state.settings, mid, pool=state.pool, sealer=state.sealer,
            nenrin=getattr(state, "nenrin", None), ask=ask_fn, today_d=daytalk.diary_date(now()),
        )
    except Exception as exc:  # noqa: BLE001 — 思考层读不到：说清楚，不当成空白
        log.info("思考层洞察 %s 读不到：%s", mid, str(exc)[:120])
        return _json(502, {"error": "insight", "detail": "思考层暂时读不到，过一会儿再试"})
    return _json(200, m)


@api("sealed", owner_only=True)
async def api_understanding_correct(request: Request, who: Principal) -> Response:
    """本人纠正年轮身份层里的一条：请求里的 text 原样作为原话，写一条用户决定取代它。"""
    fid = request.path_params["fact_id"]
    b = await _body(request)
    text = str(b.get("text") or "").strip()
    if not text or len(text) > 600:
        return _json(400, {"error": "bad_text", "detail": "写清改成什么，不超过 600 字"})
    mine = {f["id"]: f for f in await state.nenrin.facts(None, IDENTITY_PROJECT)}
    f = mine.get(fid)
    if f is None:
        return _json(404, {"error": "not_found", "detail": f"年轮 #{fid} 不在「{IDENTITY_PROJECT}」里，或者已经被改过了，刷新再看"})
    try:
        res = await state.nenrin.write_fact(project=f["project"], category=f["category"], text=text, supersedes=fid,
                                            expected_version=int(b.get("version") or f["version"]), source_kind="user_decision",
                                            source_quote=text[:300], evidence_date=today().isoformat())
    except NenrinError as exc:
        return _json(409, {"error": "nenrin", "detail": f"年轮没收：{str(exc)[:200]}"})
    new = (res.get("fact") or {}).get("id")
    await audit(who, "understanding_correct", {"fact": fid}, {"new": new})
    return _json(200, {"ok": True, "fact": new})


@api("sealed", owner_only=True)
async def api_butler_note_delete(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        ok = await conn.execute("DELETE FROM butler_notes WHERE key=$1", request.path_params["key"]) == "DELETE 1"
    await audit(who, "butler_note_delete", {"key": request.path_params["key"]}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})





@api("sealed")
async def api_attention_rules(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, {"rules": await attention.list_rules(conn)})


@api("write", owner_only=True)
async def api_attention_rule_save(request: Request, who: Principal) -> Response:
    body = await _body(request)
    async with state.pool.acquire() as conn:
        row = await attention.upsert_rule(conn, body)
    await audit(who, "attention_rule", {"id": row["id"], "kind": row["kind"]}, {"ok": True})
    return _json(200, {"rule": row})


@api("write", owner_only=True)
async def api_attention_rule_delete(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        ok = await attention.delete_rule(conn, int(request.path_params["rule_id"]))
    await audit(who, "attention_rule_delete", {"id": request.path_params["rule_id"]}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})


def routes() -> list[Route]:
    return [
        Route("/api/attention/rules", api_attention_rules),
        Route("/api/attention/rules", api_attention_rule_save, methods=["POST"]),
        Route("/api/attention/rules/{rule_id:int}", api_attention_rule_delete, methods=["DELETE"]),
        Route("/api/butler", api_butler),
        Route("/api/space/decide", api_space_decide),
        Route("/api/butler/config", api_butler_config_get, methods=["GET"]),
        Route("/api/butler/config", api_butler_config, methods=["POST"]),
        Route("/api/butler/ops", api_butler_ops, methods=["GET"]),
        Route("/api/butler/models", api_butler_models, methods=["POST"]),
        Route("/api/butler/attachments", api_butler_upload, methods=["POST"]),
        Route("/api/butler/runs/{run_id:int}/events", api_butler_events),
        Route("/api/butler/run", api_butler_run, methods=["POST"]),
        Route("/api/portrait", api_portrait),
        Route("/api/portrait/{item_id:int}", api_portrait_decide, methods=["POST"]),
        Route("/api/butler/runs/{run_id:int}", api_butler_result),
        Route("/api/butler/runs/{run_id:int}/cancel", api_butler_cancel, methods=["POST"]),
        Route("/api/butler/runs/{run_id:int}/steer", api_butler_steer, methods=["POST"]),
        Route("/api/butler/items/{item_id:int}", api_butler_item_get, methods=["GET"]),
        Route("/api/butler/items/{item_id:int}/decide", api_butler_decide, methods=["POST"]),
        Route("/api/butler/items/{item_id:int}/reply", api_butler_reply, methods=["POST"]),
        Route("/api/nijika/inbox", api_nijika_inbox, methods=["GET", "POST"]),
        Route("/api/nijika/making", api_nijika_making, methods=["POST"]),
        *nijika_bridge.build_routes(),
        *nijika_artifacts.routes(),
        Route("/api/butler/items/{item_id:int}/unclear", api_butler_unclear, methods=["POST"]),
        Route("/api/butler/items/{item_id:int}/verify", api_butler_verify_dispatch, methods=["POST"]),
        Route("/api/butler/items/{item_id:int}/self-verify", api_butler_self_verify, methods=["POST"]),
        Route("/api/butler/items/{item_id:int}/undo", api_butler_undo, methods=["POST"]),
        Route("/api/butler/threads/{root_id:int}/title", api_butler_thread_title, methods=["POST"]),
        Route("/api/butler/threads/{root_id:int}/archive", api_butler_thread_archive, methods=["POST"]),
        Route("/api/butler/notes", api_butler_notes),
        Route("/api/butler/notes/{key}/delete", api_butler_note_delete, methods=["POST"]),
        Route("/api/butler/notes/{key}", api_butler_note_save, methods=["POST"]),
        Route("/api/heart", api_heart, methods=["GET"]),
        Route("/api/heart", api_heart_set, methods=["POST"]),
        Route("/api/heart/concerns", api_heart_add, methods=["POST"]),
        Route("/api/heart/concerns/{concern_id:int}", api_heart_mark, methods=["POST"]),
        Route("/api/understanding", api_understanding),
        Route("/api/understanding/identity/{fact_id:int}", api_understanding_correct, methods=["POST"]),
        Route("/api/understanding/insight/{model_id}", api_understanding_insight),
        Route("/api/briefs", api_briefs),
        Route("/api/briefs/{brief_id:int}/seen", api_brief_seen, methods=["POST"]),
    ]
