"""「箱庭」的网页和 HTTP 接口。

- /、/static/*、/manifest.webmanifest、/sw.js：网页本身（可装到手机主屏），不带数据。
- /api/*：网页和 agent 用。本人经 Cloudflare Access 登录；agent 带 hk_ key，按作用域放行。
- /health：只有在不在线。
读年轮只经它的 HTTP 接口，写年轮只经它的 MCP 工具。中台的卡片和提醒在后台任务里跑。
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import asyncio
import json
import random
import re
import sys
import uuid
import time
from importlib import resources
from typing import Any, Awaitable, Callable

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.middleware import Middleware
from starlette.routing import Mount, Route

from . import apns, app_insights, attachments, attention, connectors, daylog, daytalk, domain_hooks, domains, events, fanear, fanear_dav, finance, follow, gcal, github_hook, goal_sync, hands, inventory, live, loop, mail, mail_projection, mcp_tools, music, music_bring, music_control, music_history, music_media, music_picks, music_recs, music_say, nexts, offers, notify, overview, photos, pm, portrait, pulse, quota_unified, quotas, say, space_control, t3_dispatch, trajectory, views
from .seal import Sealer, SealError
from .passkeys import COOKIE, PasskeyError, Passkeys, create_invite
from . import gallery_runtime_adapter, gallery_sources, gdrive, gdrive_ops, google_oauth, gphotos, heart, nijika_bridge, oauth, oidc as oidc_mod, viewer
from . import atelier, caldav, calendar_hub, cellar, cinema, cinema_runtime_adapter, core_profile, day_page, day_techo, ephemeral_instruments, event_coalescer, living_desk, mail_runtime_adapter, matter_hub, memory_film, music_runtime_adapter, nijika_drawings, observatory, presence, proactivity_metrics, proactivity_policy, review_actions, review_hub, sanctuary, together, space_wallpaper
from . import bg_task_api, butler_http, collab_letters, connectors_http, excerpts_bridge, external_collab, finance_http, mail_http, mail_threads, maintain_card_bridge, map_tiles, records_http, books_http, relayed_consent, resources as personal_resources, space_routes, streams, workshop_artifacts
from .records_http import search_snippet


def _google_http() -> Any:
    return google_oauth.google_http_for_state(state)


_mail_now = mail_http._mail_now  # noqa: SLF001 — 保留 server._mail_now 测试 monkeypatch 兼容入口
from .butler_http import (
    NIJIKA_OFFLINE_MSG,
    NIJIKA_WAKE_WAIT_SECONDS,
    _can_nijika_inbox,
    _enrich_making_brief_item,
    _normalize_brief_kind,
    _normalize_focus_context,
    nijika_inbox_op,
    nijika_making_op,
)
from . import music_artist, music_feedback, music_foryou, music_http, music_lore, music_lyrics_check, music_mv, music_online, music_remux, music_song_art, music_song_art_v2, music_talk
from .music_http import (
    _music_client,
    _music_conf,
    _music_library,
    _music_online,
    _music_rec_inputs,
    _online_client,
    settle_playlist_waits_soon,
)
from . import growth, life_state, panorama, persona_cards, plain_chat, cognition_retrieval, archive_export, receipt_parse, t3_workspace
from . import jobs_registry, ops_health, cluster_epoch
from . import probe as probing
from . import auth as auth_gate
from .auth import SCOPES, AuthError, Authenticator, Principal, ScopeError, create_key
from .config import Settings, get_settings
from .db import create_pool, heartbeat, migrate
from .nenrin import NenrinClient, NenrinError
from . import confirm_cards as butler_items
from .brain import llm as butler_llm, schedule as butler_schedule
from .card_actions import ActionError
from .chat_bridge_runtime import Brain, ButlerOff, JOBS as _BUTLER_JOBS, clean_chat_input, extract_tool_log, get_prefs, set_prefs
from . import http_core
from .http_core import (
    BUILD, NO_CACHE, _BUILTIN_ERRORS, _JS_IMPORT_RE, _MODULE_ERRORS, _REQUEST_AUDIT,
    Handler, STOP_POLL, State, Static, WRITE_METHODS, _body, _error_response, _json,
    api, audit, now, register_error, run_until_stopping, same_origin, server_stopping,
    state, stop_aware_receive, today,
)
from . import chat_tasks, compute_outputs, data_sources, fx as _fx, mail_realtime, routines, sense_sync as _sense_sync, space_bootstrap, task_artifacts, task_events, task_reliability, voice_call, wechat_archive
events.set_jimoty_deliver_hooks(
    chat_poster=plain_chat.post_from_her,
    reach_logger=growth.log_reach,
    resource_emitter=lambda c: streams.publish_space_event("resource_changed", {"collection": c}),
    thread_syncer=mail_runtime_adapter.sync_threads,
    mail_cache_invalidator=mail_runtime_adapter.invalidate_sync_cache,
)

log = logging.getLogger("hakoniwa")
STATIC = resources.files("hakoniwa").joinpath("static")


def _source(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _set_session(resp: Response, token: str) -> Response:
    resp.set_cookie(COOKIE, token, max_age=state.settings.session_days * 86400, httponly=True, samesite="lax",
                    secure=state.settings.origin.startswith("https://"), path="/")
    return resp


# ---------- 只读旁观（viewer.py） ----------

async def auth_view_page(request: Request) -> Response:
    """虹夏的浏览器打开 /auth/view#<令牌>：页面把 # 后面的令牌 POST 过来换 cookie，令牌不进服务器和 CDN 日志。"""
    return HTMLResponse(viewer.LOGIN_PAGE, headers={"cache-control": "no-store", "referrer-policy": "no-referrer"})


async def auth_view_exchange(request: Request) -> Response:
    b, err = await http_core._origin_body(request)
    if err is not None:
        return err
    token = str(b.get("token") or "")
    async with state.pool.acquire() as conn:
        seat = await viewer.lookup(conn, token)
    if not seat:
        await audit(None, "viewer_login", {"source": _source(request)}, {"error": "令牌无效、过期或已吊销"}, ok=False)
        return _json(401, {"error": "unauthorized", "detail": "令牌无效、过期或已吊销"})
    await audit(None, "viewer_login", {"source": _source(request), "name": seat["name"]}, {"ok": True})
    resp = _json(200, {"ok": True, "read_only": True})
    max_age = max(60, int((seat["expires_at"] - now()).total_seconds()))
    resp.set_cookie(viewer.COOKIE, token, max_age=max_age, httponly=True, samesite="lax",
                    secure=state.settings.origin.startswith("https://"), path="/")
    return resp


# ---------- 通行密钥 ----------

async def auth_state(request: Request) -> Response:
    """网页开头问一句：登录了没有。认所有本人身份（通行密钥会话、Cloudflare Access、本机开发），key 不算。"""
    try:
        who = await state.auth.principal(request.headers, request.client.host if request.client else None, request.cookies)
    except AuthError:
        who = None
    owner = who is not None and who.kind == "owner"
    async with state.pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM passkeys")
    return _json(200, {"logged_in": owner, "device": who.name.removeprefix("passkey:").removeprefix("oidc:") if owner else None, "has_passkeys": n > 0, "oidc_enabled": bool(state.settings.oidc_enabled)})


async def auth_register_options(request: Request) -> Response:
    b, err = await http_core._origin_body(request)
    if err is not None:
        return err
    owner = await state.passkeys.session_owner(request.cookies.get(COOKIE))
    try:
        out = await state.passkeys.register_options(logged_in=owner is not None, invite=b.get("invite"), source=_source(request))
    except PasskeyError as exc:
        await audit(None, "passkey_register_options", {"source": _source(request)}, {"error": str(exc)}, ok=False)
        return _json(400, {"error": "passkey", "detail": str(exc)})
    return _json(200, out)


async def auth_register_verify(request: Request) -> Response:
    b, err = await http_core._origin_body(request)
    if err is not None:
        return err
    try:
        token = await state.passkeys.register_verify(challenge_id=str(b.get("challenge_id") or ""), credential=b.get("credential") or {},
                                                     name=str(b.get("name") or ""), user_agent=request.headers.get("user-agent", ""))
    except PasskeyError as exc:
        await audit(None, "passkey_register", {"source": _source(request)}, {"error": str(exc)}, ok=False)
        return _json(400, {"error": "passkey", "detail": str(exc)})
    await audit(None, "passkey_register", {"source": _source(request), "name": b.get("name")}, {"ok": True})
    return _set_session(_json(200, {"ok": True}), token)


async def auth_login_options(request: Request) -> Response:
    if not same_origin(request):
        return _json(403, {"error": "forbidden", "detail": "跨站提交，不处理"})
    try:
        return _json(200, await state.passkeys.login_options(_source(request)))
    except PasskeyError as exc:
        return _json(429, {"error": "rate_limited", "detail": str(exc)})


async def auth_login_verify(request: Request) -> Response:
    b, err = await http_core._origin_body(request)
    if err is not None:
        return err
    try:
        token = await state.passkeys.login_verify(challenge_id=str(b.get("challenge_id") or ""), credential=b.get("credential") or {},
                                                  user_agent=request.headers.get("user-agent", ""))
    except PasskeyError as exc:
        await audit(None, "passkey_login", {"source": _source(request)}, {"error": str(exc)}, ok=False)
        return _json(400, {"error": "passkey", "detail": str(exc)})
    await audit(None, "passkey_login", {"source": _source(request)}, {"ok": True})
    return _set_session(_json(200, {"ok": True}), token)


async def auth_logout(request: Request) -> Response:
    if not same_origin(request):
        return _json(403, {"error": "forbidden", "detail": "跨站提交，不处理"})
    await state.passkeys.logout(request.cookies.get(COOKIE))
    resp = _json(200, {"ok": True})
    for name in (COOKIE, oidc_mod.SESSION_COOKIE):
        resp.delete_cookie(name, path="/")
    return resp


@api("sealed", owner_only=True)
async def auth_invite(request: Request, who: Principal) -> Response:
    """已登录的设备给新设备发一张十分钟的邀请码。"""
    async with state.pool.acquire() as conn:
        code = await create_invite(conn, who.actor, minutes=10)
    await audit(who, "invite", {}, {"ok": True})
    return _json(200, {"code": code, "minutes": 10})


@api("sealed", owner_only=True)
async def auth_passkeys(request: Request, who: Principal) -> Response:
    return _json(200, {"passkeys": await state.passkeys.list(request.cookies.get(COOKIE)), "you": who.name})


@api("sealed", owner_only=True)
async def auth_passkey_delete(request: Request, who: Principal) -> Response:
    pid = request.path_params["passkey_id"]
    try:
        ok = await state.passkeys.remove(pid)
    except PasskeyError as exc:
        return _json(409, {"error": "passkey", "detail": str(exc)})
    await audit(who, "passkey_delete", {"id": pid}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})


# ---------- 页面 ----------

async def index(request: Request) -> HTMLResponse:
    return HTMLResponse(http_core.render_index_html(STATIC), headers=NO_CACHE)


async def manifest(request: Request) -> Response:
    return Response(STATIC.joinpath("manifest.webmanifest").read_text(encoding="utf-8"), media_type="application/manifest+json", headers=NO_CACHE)


async def service_worker(request: Request) -> Response:
    return Response(STATIC.joinpath("sw.js").read_text(encoding="utf-8"), media_type="text/javascript", headers=NO_CACHE)


async def health(request: Request) -> JSONResponse:
    ro = cluster_epoch.is_read_only_config(getattr(state, "settings", None))
    try:
        async with state.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return JSONResponse({"ok": True, "service": "alife", "alias": "hakoniwa", "loop": state.loop is not None, "read_only": ro})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": type(exc).__name__, "read_only": ro}, status_code=503)


async def health_deep(request: Request) -> JSONResponse:
    """不只看进程活着：登记表（jobs_registry.py）里的每个周期任务最近有没有跑。年轮探这个。
    2026-11-08 审查：/health 只测 SELECT 1，后台循环死了探不出来。2026-11-15：要求哪些、多久算停了都从登记表来，这里不另写一份。"""
    try:
        async with state.pool.acquire() as conn:
            out = await jobs_registry.health(conn, http_core.jobs_on())
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": type(exc).__name__}, status_code=503)
    return JSONResponse(out, status_code=200 if out["ok"] else 503)


# ---------- 接口 ----------

@api("read")
async def me(request: Request, who: Principal) -> Response:
    return _json(200, {"kind": who.kind, "name": who.name, "scopes": sorted(who.scopes), "loop": state.loop is not None})


@api("read")
async def api_today(request: Request, who: Principal) -> Response:
    """今天：等你处理的一切。卡片和盯梢状态只给本人或带 sealed 的 key。"""
    out = await overview.build(state.pool, state.nenrin, state.sealer, today(), who.can("sealed"))
    if who.can("mail"):  # 等你点「发送」的信、要重连的邮箱
        async with state.pool.acquire() as conn:
            out["mail"] = await mail_projection.today_summary(conn, state.sealer, today())
    if who.can("sealed"):  # 事件收件箱：落不进规则、要人看一眼的；今天的日程
        async with state.pool.acquire() as conn:
            out["events"] = await events.inbox(conn, state.sealer)
            out["agenda"] = await gcal.agenda(conn, state.sealer, today(), 1, state.settings.timezone)
            out["photos"] = await photos.summary(conn, state.sealer, today())
            out["github"] = await events.github_today(conn, state.sealer, today(), state.settings.timezone)
            await overview.attach_attention(conn, state.sealer, out, today())
    await audit(who, "today", {}, {"waiting": len(out["waiting"]), "cards": len(out["cards"])})
    return _json(200, out)


# ---------- 事件进料口与推送（2026-11-08） ----------

STREAM_PING = 25.0   # 事件流多久没动静发一行注释保活（测试里调小）
_SERVER: uvicorn.Server | None = None   # main() 里赋值；测试可换成带 should_exit 的替身（http_core.server_stopping 会同步读取）

@api(("write", "nijika"))
async def api_ingest(request: Request, who: Principal) -> Response:
    """任何来源往这里送事件：{source, kind, payload, external_id?, occurred_at?, title?, urgency?}，或 {events: [...]} 一次送多条。
    只收不处理，调度器随后按规则落地。常规来源要求 write 作用域；nijika 作用域仅允许投递 source='nijika-home'。"""
    b = await _body(request)
    batch = b.get("events") if isinstance(b.get("events"), list) else [b]
    if len(batch) > 200:
        return _json(400, {"error": "invalid", "detail": "一次最多 200 条"})
    if not who.can("write"):
        only_nijika_home = bool(batch) and all(isinstance(it, dict) and str(it.get("source") or "") == "nijika-home" for it in batch)
        if not (who.can("nijika") and only_nijika_home):
            return _json(403, {"error": "forbidden", "detail": "需要 write 作用域"})
    out = []
    making_syncs: list[dict[str, Any]] = []
    can_making = _can_nijika_inbox(who, write=True)
    if not all(isinstance(item, dict) for item in batch):
        return _json(400, {"error": "invalid", "detail": "每条事件要是一个对象"})
    async with state.pool.acquire() as conn, conn.transaction():
        for item in batch:
            src = str(item.get("source") or "")
            knd = str(item.get("kind") or "")
            payload = (
                item.get("payload")
                if isinstance(item.get("payload"), dict)
                else {k: v for k, v in item.items() if k not in ("source", "kind", "external_id", "occurred_at", "title", "urgency")}
            )
            out.append(await events.ingest(conn, state.sealer, source=src, kind=knd,
                                           payload=payload,
                                           actor=who.actor, external_id=item.get("external_id"), occurred_at=item.get("occurred_at"),
                                           title=str(item.get("title") or ""), urgency=str(item.get("urgency") or "normal")))
            if can_making and src == "nijika-home" and knd == "making":
                raw_slug = str(payload.get("slug") or "").strip().strip("-")
                raw_body = str(payload.get("text") or payload.get("body") or payload.get("body_md") or "").strip()
                raw_title = str(payload.get("title") or item.get("title") or "").strip()
                if not raw_title and raw_body:
                    raw_title = raw_body.splitlines()[0].lstrip("#").strip()[:160] or raw_slug
                if raw_slug and len(raw_body) >= 20:
                    norm_slug = raw_slug if raw_slug.startswith(("making:", "bring:")) else f"making:{raw_slug}"
                    making_syncs.append({
                        "slug": norm_slug,
                        "title": raw_title,
                        "body": raw_body,
                        "on_date": str(payload.get("date") or payload.get("on_date") or "").strip() or None,
                        "kind": "自由时间制物",
                    })
    for mk in making_syncs:
        try:
            await nijika_making_op(who, **mk)
        except ValueError:
            pass
    await audit(who, "ingest", {"n": len(batch), "sources": sorted({str(i.get("source")) for i in batch})}, {"created": sum(1 for o in out if o["created"])})
    return _json(200, {"events": out} if "events" in b else out[0])


@api("read")
async def api_events(request: Request, who: Principal) -> Response:
    """最近的事件（正文只给能看封存的）、每个来源的健康。"""
    q = request.query_params
    async with state.pool.acquire() as conn:
        items = await events.recent(conn, state.sealer, can_sealed=who.can("sealed"), source=q.get("source"), status=q.get("status"), limit=int(q.get("limit") or 50))
        src = await events.sources(conn)
        inputs = await events.data_sources(conn)
    return _json(200, {"events": items, "sources": src, "inputs": inputs, "push": notify.vapid_ready(state.settings)})


@api("sealed", owner_only=True)
async def api_event_done(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        ok = await events.mark_done(conn, int(request.path_params["event_id"]))
    return _json(200 if ok else 404, {"ok": ok})


@api("write")
async def api_events_route(request: Request, who: Principal) -> Response:
    """立刻跑一遍调度（测试和手动补跑用；平时调度器自己醒）。"""
    return _json(200, await events.route_pending(state.events_env))


@api("read")
async def api_events_stream(request: Request, who: Principal) -> Response:
    """实时事件流（SSE）：事件新建和状态变化时推一行 {id, source, kind, status, urgency}，正文回表读。每 25 秒一行注释保活。"""
    once = request.query_params.get("once") == "1"   # 收到第一批（或第一次保活）就结束：测试和脚本探活用

    async def gen():
        conn = await state.pool.acquire()
        queue: list[str] = []
        wake = anyio.Event()

        def on_notify(_c, _pid, _ch, payload):
            queue.append(payload)
            wake.set()
        try:
            await conn.add_listener("alife_events", on_notify)
            yield "event: ready\ndata: {}\n\n"
            while True:
                if await request.is_disconnected():
                    return
                wake = anyio.Event()
                deadline = anyio.current_time() + STREAM_PING
                while not wake.is_set() and not server_stopping() and anyio.current_time() < deadline:
                    with anyio.move_on_after(min(STOP_POLL, max(0.0, deadline - anyio.current_time()))):
                        await wake.wait()
                if server_stopping():
                    return
                if queue:
                    for p in queue:
                        yield f"event: event\ndata: {p}\n\n"
                    queue.clear()
                else:
                    yield ": ping\n\n"
                if once:
                    return
        finally:
            try:
                await conn.remove_listener("alife_events", on_notify)
            finally:
                await state.pool.release(conn)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api("sealed")
async def api_calendar(request: Request, who: Principal) -> Response:
    """日程：?date=YYYY-MM-DD&days=N（默认今天起 7 天）；同步状态在 status 里。"""
    q = request.query_params
    on = domains.coerce(domains.F("date", "date", "date"), q.get("date")) if q.get("date") else today()
    async with state.pool.acquire() as conn:
        out = {"agenda": await gcal.agenda(conn, state.sealer, on, int(q.get("days") or 7), state.settings.timezone), "status": await gcal.status(conn, state.sealer)}
    return _json(200, out)


@api("read")
async def api_push_vapid(request: Request, who: Principal) -> Response:
    return _json(200, {"public_key": state.settings.vapid_public_key, "ready": notify.vapid_ready(state.settings)})


@api("sealed", owner_only=True)
async def api_push_subscribe(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await notify.subscribe(conn, b.get("subscription") or {}, str(b.get("device") or ""), who.actor)
    await audit(who, "push_subscribe", {"device": str(b.get("device") or "")[:80]}, out)
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_push_unsubscribe(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        ok = await notify.unsubscribe(conn, str(b.get("endpoint") or ""))
    return _json(200, {"ok": ok})


@api("sealed", owner_only=True)
async def api_push_test(request: Request, who: Principal) -> Response:
    out = await notify.push(state.pool, state.settings, template="test", tag="test")
    async with state.pool.acquire() as conn:
        out["subscriptions"] = await notify.subscriptions(conn)
    return _json(200, out | {"apns": await apns.send_test_push(state.pool, state.sealer, state.settings, await _body(request))})


async def push_page(request: Request) -> Response:
    return HTMLResponse(STATIC.joinpath("push.html").read_text(encoding="utf-8"), headers=NO_CACHE)


async def push_worker(request: Request) -> Response:
    return Response(STATIC.joinpath("push-sw.js").read_text(encoding="utf-8"), media_type="text/javascript", headers=NO_CACHE)


async def apple_app_site_association(request: Request) -> Response:
    """让箱庭 iPhone / Mac、原生音栖、独立阅读 App 书箱、独立放映厅、独立看图与独立信箱使用网页的通行密钥。Apple 会直接来拉。"""
    s = state.settings
    apps = list(dict.fromkeys(f"{s.ios_team_id}.{b}" for b in (s.ios_bundle_id, s.mac_bundle_id, s.ios_music_bundle_id, s.ios_books_bundle_id, s.mac_books_bundle_id, s.mac_cinema_bundle_id, s.mac_gallery_bundle_id, s.mac_mail_bundle_id) if b))
    if not s.ios_team_id or not apps:
        return _json(404, {"error": "not_found", "detail": "没有配置 Apple 团队或客户端包名"})
    return JSONResponse({"webcredentials": {"apps": apps}}, headers={"Cache-Control": "public, max-age=3600"})


@api("read")
async def api_pulse(request: Request, who: Principal) -> Response:
    """跨领域处境与张力合成：目标停滞、项目战线、待办积压、约定与预算预警、近 7 天行动密度。"""
    out = await pulse.build(state.pool, state.nenrin, state.sealer, today(), who.can("sealed"))
    await audit(who, "pulse", {}, {"tensions": len(out["tensions"])})
    return _json(200, out)


@api("read")
async def api_trajectory(request: Request, who: Principal) -> Response:
    """人生轨迹：统一时间流（经历、认知结论、决定、随笔、目标进展、重要往来）、按领域串联脉络与知行对照洞察。"""
    out = await trajectory.build(state.pool, state.nenrin, state.sealer, today(), who.can("sealed"))
    await audit(who, "trajectory", {}, {"years": len(out["years"]), "insights": len(out["insights"])})
    return _json(200, out)


@api("read")
async def api_projects(request: Request, who: Principal) -> Response:
    d = today()
    nexts = views.nexts(await state.nenrin.facts(["next"]))
    projects, archived = views.projects(await state.nenrin.projects(), nexts, d)
    await audit(who, "projects", {}, {"projects": len(projects)})
    return _json(200, {"today": d.isoformat(), "stale_days": views.STALE_DAYS, "projects": projects, "archived": archived, "nexts": nexts})


@api("read")
async def api_resources(request: Request, who: Principal) -> Response:
    d = today()
    res = views.resources(await state.nenrin.graph(views.GRAPH_TYPES), d)
    async with state.pool.acquire() as conn:
        up = await views.uptime(conn, 7)
    await audit(who, "resources", {}, {"services": len(res["services"])})
    return _json(200, {"today": d.isoformat(), "soon_days": views.SOON_DAYS, **res, "uptime": up})


@api("read")
async def api_probe(request: Request, who: Principal) -> Response:
    """探一遍登记过的对外地址。地址只从年轮里取，查询参数里的一概不理。"""
    graph = await state.nenrin.graph(views.GRAPH_TYPES, ["service.endpoint"])
    values = sorted({v["value"] for s in graph for v in s["cur"].get("service.endpoint", [])})
    results = await probing.probe(values)
    await (probing.record(state.pool, results) if viewer.writes_allowed() else asyncio.sleep(0))
    await audit(who, "probe", {}, {"targets": len(values), "down": sorted(v for v, r in results.items() if r["state"] == "down")})
    return _json(200, {"results": {k: {x: y for x, y in v.items() if x != "cached"} for k, v in results.items()}})


# 各领域通用增删改查、全局搜索与密钥审计路由已拆至 hakoniwa/records_http.py（阶段 5.2）。

# 管家、虹夏信箱、简报、笔记与心跳路由已拆至 hakoniwa/butler_http.py（阶段 5.2）。

# ---------- 实际在跑什么（采集器写的清单） ----------

@api("read")
async def api_inventory(request: Request, who: Principal) -> Response:
    res = views.resources(await state.nenrin.graph(views.GRAPH_TYPES), today())
    async with state.pool.acquire() as conn:
        snap = await inventory.snapshot(conn)
    if not auth_gate.allows(who, "secrets"):   # 密钥位置和 MCP 的 hakoniwa_secrets 同一道闸门（规范 5）
        snap = inventory.without_secrets(snap, auth_gate.RESOURCE_HINTS["secrets"])
    await audit(who, "inventory", {}, {"sources": len(snap["runs"]), "secrets": auth_gate.allows(who, "secrets")})
    return _json(200, inventory.mark_registered(snap, res["services"]))

# ---------- 额度（Colab CU、Grok、各家模型 API 的余额或配额） ----------

async def _quota_view(conn: Any, with_sources: bool) -> dict[str, Any]:
    out = await quotas.digest(conn, today(), now())
    out["manual"] = [{k: m[k] for k in ("service", "unit", "reset_kind", "why")} for m in quotas.MANUAL]
    if with_sources:
        out["sources"] = await quotas.sources(conn, state.sealer)
    return out


@api("read")
async def api_hands(request: Request, who: Principal) -> Response:
    """能力表：虹夏能调动的每一只手，每种方式要不要批准；今天直接派了几件。"""
    async with state.pool.acquire() as conn:
        out = {"hands": await hands.all_hands(conn), "direct_today": await hands.direct_today(conn), "direct_limit": hands.DIRECT_PER_DAY,
               "paused": await hands.paused(conn)}
    await audit(who, "hands", {}, {"hands": len(out["hands"])})
    return _json(200, out)


@api("write", owner_only=True)
async def api_hands_pause(request: Request, who: Principal) -> Response:
    """一键全停 / 恢复：停了以后虹夏不再直接派活、定时调度不跑；已经在跑的活不打断。"""
    b = await _body(request)
    if not isinstance(b.get("paused"), bool):
        return _json(400, {"error": "invalid", "detail": "paused 要是 true 或 false"})
    async with state.pool.acquire() as conn:
        await hands.set_paused(conn, b["paused"], who.actor)
    await audit(who, "hands_pause", {"paused": b["paused"]}, {"ok": True})
    return _json(200, {"paused": b["paused"]})


@api("sealed")
async def api_item_reports(request: Request, who: Principal) -> Response:
    """一件派活交回来的报告全文。"""
    async with state.pool.acquire() as conn:
        out = await hands.reports(conn, state.sealer, item_id=request.path_params["item_id"], limit=5, full=True)
    await audit(who, "hand_reports", {"item": request.path_params["item_id"]}, {"n": len(out)})
    return _json(200, {"reports": out})


@api("read")
async def api_quotas(request: Request, who: Principal) -> Response:
    """额度页：每一项还剩多少、什么时候重置或到期、最后确认时间、自动还是手工；快用完、快到期的单独列。"""
    async with state.pool.acquire() as conn:
        out = await _quota_view(conn, True)
    await audit(who, "quotas", {}, {"items": len(out["items"]), "alerts": len(out["alerts"])})
    return _json(200, out)



# 音乐库「音栖」、MV、库外带歌、顺手提议路由已拆至 hakoniwa/music_http.py（阶段 5.2）。

@api("write", owner_only=True)
async def api_quotas_refresh(request: Request, who: Principal) -> Response:
    """现在就查一遍 Colab 各账号的 CU 和填了 key 的模型 API 余额（CPA 的窗口和 Grok 由 MacBook 每小时采，这里采不到）。"""
    async with state.pool.acquire() as conn:
        batches = [await quotas.collect_colab()] + await quotas.collect_api(conn, state.sealer)
        done = {b["source"]: (b.get("error") or await quotas.ingest(conn, b)) for b in batches}
        out = await _quota_view(conn, True)
    await audit(who, "quotas_refresh", {}, {k: (v if isinstance(v, str) else v.get("items")) for k, v in done.items()})
    return _json(200, out | {"refreshed": done})


@api("sealed", owner_only=True)
async def api_quota_keys(request: Request, who: Principal) -> Response:
    """设置页填或删各家余额接口的 key。key 加密存，页面上只看得到尾号。"""
    async with state.pool.acquire() as conn:
        if request.method == "POST":
            b = await _body(request)
            provider = str(b.get("provider") or "")
            await quotas.save_key(conn, state.sealer, provider, None if b.get("clear") else str(b.get("api_key") or ""), who.actor)
            await audit(who, "quota_key", {"provider": provider, "clear": bool(b.get("clear"))}, {})
        out = {"sources": await quotas.sources(conn, state.sealer)}
    return _json(200, out)


# ---------- 机器的实时占用（读 Beszel） ----------

@api("read")
async def api_live(request: Request, who: Principal) -> Response:
    return _json(200, await state.live.snapshot(force=(request.query_params.get("force") == "1" and viewer.writes_allowed())))


# 邮箱、年轮待办与财务导入路由已拆至 hakoniwa/mail_http.py（阶段 5.2）。

# 连接器与回填路由已拆至 hakoniwa/connectors_http.py（阶段 5.2）。

LegacyHost = http_core.LegacyHost


def build_app(settings: Settings | None = None) -> Starlette:
    domain_hooks.install_domain_hooks()
    # 无论 mount_mail_in_core / mount_gallery_in_core 开关如何，Core 均承接统一 /api/connect/gmail/callback 回调分发
    gdrive.register_oauth_callback()
    gphotos.register_oauth_callback()
    mail_http.register_oauth_callback()
    s = settings or get_settings()
    state.settings = s
    cognition_retrieval.set_runtime_settings(s)
    cinema_runtime_adapter.set_runtime_state(state)
    music_runtime_adapter.set_runtime_state(state)
    gallery_runtime_adapter.set_runtime_state(state)
    mail_runtime_adapter.set_runtime_state(state)
    mail.set_post_sync_hook(mail_threads.sync_threads if s.mount_mail_in_core else mail_runtime_adapter.sync_threads)
    if s.mail_internal_url:
        mail_runtime_adapter.install_remote_projection_providers()

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        ro_mode = cluster_epoch.is_read_only_config(s)
        if not ro_mode:
            applied = await migrate(s.dsn)
            if applied:
                log.info("migrations applied: %s", applied)
        else:
            log.info("read_only/standby 模式: 跳过数据库迁移与全部后台写入循环")
        state.pool = await create_pool(s.dsn, s.db_pool_min, s.db_pool_max, s.timezone)
        _fx.bind_pool(state.pool)
        ops_health.bind_pool(state.pool)   # 模型网关、邮件的成功失败记进故障表（调用方手里没有连接时用这个池）
        state.passkeys, state.oidc = Passkeys(state.pool, s), oidc_mod.OIDCAuth(s)
        state.sealer = Sealer(s.seal_key.get_secret_value())
        if not state.sealer.ready:
            log.warning("HAKONIWA_SEAL_KEY 没配：封存领域只能读不能写")
        state.auth = Authenticator(state.pool, s, state.passkeys, state.oidc)
        state.nenrin = NenrinClient(s)
        state.loop = None if ro_mode else (loop.LoopClient(s) if s.loop_url and s.loop_channel_key.get_secret_value() else None)
        state.live = live.Live(s)
        state.pinned_epoch = None
        try:
            if not ro_mode:
                async with state.pool.acquire() as conn:
                    state.pinned_epoch = await cluster_epoch.claim_startup_epoch(conn, node_role=s.node_role, expected_epoch=s.expected_epoch, read_only_mode=s.read_only_mode, node_id=s.node_id)
            state.brain = Brain(state.pool, state.sealer, state.nenrin, state.loop, s, today, now, transport=getattr(state, "llm_transport", None))
            state.brain.pinned_epoch = state.pinned_epoch
            state.brain.live = state.live
            state.brain.google_transport = getattr(state, "google_transport", None)
            if not ro_mode:
                await atelier.startup(state)   # 画桌：上次没画完的接着画（2026-11-16）
                await gdrive_ops.startup(state)   # 云盘转存：服务重启后按 Postgres 清单自动续传
                if s.mount_music_in_core:
                    try:   # 曲绘：以前画的还没并进画桌的并进去（2026-11-16 需求：「画的曲绘没有进画桌里面」）
                        async with state.pool.acquire() as conn:
                            await music_song_art.backfill_atelier(conn, state.sealer)
                    except Exception:  # noqa: BLE001 — 并不进来不挡启动
                        log.exception("song_art: 回填画桌出错")
                    try:   # 曲绘：上次重启时停在写分镜这一步的接着做，不让页面一直显示构思
                        await music_song_art.resume_pending(state)
                    except Exception:  # noqa: BLE001 — 接不上不挡启动
                        log.exception("song_art: 重启后接着画出错")
            mcp_tools.bind(state)
            t3_dispatch.bind(state, bridge=nijika_bridge)
            t3_workspace.bind_native_hooks(state)
            sanctuary.bind(state)
            state.events_env = events.Env(state.pool, state.sealer, s, state.nenrin if s.nenrin_key.get_secret_value() else None, state.brain, state.loop, today, pinned_epoch=state.pinned_epoch)
            async with mcp_tools.mcp.session_manager.run(), anyio.create_task_group() as tg:
                if not ro_mode:
                    state.brain.spawn = tg.start_soon
                    await state.brain.recover()
                    await plain_chat.startup(state.pool)   # 先恢复对话任务，再按恢复后的状态收尾消息
                    async with state.pool.acquire() as res_conn:
                        await personal_resources.sync_local_index_file(res_conn)
                    tg.start_soon(butler_schedule.run_schedule, state.brain)
                    tg.start_soon(events.run_router, state.events_env)          # 事件调度器：常驻，NOTIFY 醒
                    if s.mount_mail_in_core:
                        tg.start_soon(mail_realtime.run_mail_realtime, state.pool, state.sealer)  # 实时收信：IMAP IDLE + Gmail 增量脉搏
                    tg.start_soon(_sense_sync.run_sense_sync, state.pool, state.sealer, today, now)  # life/mail→concerns 与 T3 同步（不调 LLM）
                    tg.start_soon(t3_workspace.run_workshop_sync, state)
                    if s.nenrin_key.get_secret_value():
                        tg.start_soon(events.run_nenrin_feed, state.events_env)  # 年轮变更流 → 事件
                    if s.background_loops and s.mount_mail_in_core:   # 否则收信和盯梢由 systemd timer 调命令行跑（2026-11-08）
                        tg.start_soon(mail.run_mail, state.pool, state.sealer, state.brain)
                    if state.loop is not None:
                        tg.start_soon(loop.run_channel, state.pool, state.loop, state.sealer)
                        if s.loop_source_key.get_secret_value() and s.background_loops:
                            tg.start_soon(loop.run_watch, state.pool, state.loop, state.nenrin, s, today, state.sealer)
                        log.info("agent-autoloop: channel%s on %s", " + watch" if s.loop_source_key.get_secret_value() else "", s.loop_url)
                try:
                    yield
                finally:
                    if not ro_mode:
                        await gdrive_ops.shutdown()   # 云盘转存：优雅停下协程，保留数据库断点
                        await plain_chat.shutdown()   # 新对话页：停下盯着的任务（要在连接池关掉之前）
                        await t3_workspace.shutdown() # 工坊：取消远端设备后台刷新任务并回收长连接池
                    state.heart_scope = None
                    tg.cancel_scope.cancel()
        finally:
            state.pinned_epoch = None
            _fx.bind_pool(None)
            ops_health.bind_pool(None)
            if state.loop is not None:
                await state.loop.aclose()
            await state.nenrin.aclose()
            await state.pool.close()

    mcp_app = mcp_tools.http_app([h.strip() for h in s.allowed_hosts.split(",") if h.strip()])
    api_routes: list[Any] = [
        Route("/", index),
        Route("/manifest.webmanifest", manifest),
        Route("/sw.js", service_worker),
        Route("/health", health),
        Route("/health/deep", health_deep),
        Route("/.well-known/apple-app-site-association", apple_app_site_association),
        Route("/api/me", me),
        Route("/api/auth/state", auth_state),
        Route("/auth/view", auth_view_page),
        Route(viewer.EXCHANGE_PATH, auth_view_exchange, methods=["POST"]),
        Route("/api/auth/register/options", auth_register_options, methods=["POST"]),
        Route("/api/auth/register/verify", auth_register_verify, methods=["POST"]),
        Route("/api/auth/login/options", auth_login_options, methods=["POST"]),
        Route("/api/auth/login/verify", auth_login_verify, methods=["POST"]),
        Route("/api/auth/logout", auth_logout, methods=["POST"]),
        Route("/api/auth/invite", auth_invite, methods=["POST"]),
        Route("/api/auth/passkeys", auth_passkeys),
        Route("/api/auth/passkeys/{passkey_id:int}/delete", auth_passkey_delete, methods=["POST"]),
        Route("/api/today", api_today),
        Route("/api/pulse", api_pulse),
        Route("/api/trajectory", api_trajectory),
        Route("/api/projects", api_projects),
        Mount("/api/pm", app=pm.router),   # 第 2 块：项目总管的人话看板（/projects、/projects/{name}、/projects/{name}/advance）
        Route("/api/resources", api_resources),
        Route("/api/probe", api_probe),
        *records_http.routes(),
        *butler_http.routes(),
        Route("/api/inventory", api_inventory),
        Route("/api/quotas", api_quotas),
        *quota_unified.routes(),
        *space_routes.routes(),
        Route("/api/hands", api_hands),
        Route("/api/hands/pause", api_hands_pause, methods=["POST"]),
        Route("/api/butler/items/{item_id:int}/reports", api_item_reports),
        Route("/api/quotas/refresh", api_quotas_refresh, methods=["POST"]),
        Route("/api/quotas/keys", api_quota_keys, methods=["GET", "POST"]),
        Route("/api/live", api_live),
        *finance_http.routes(),
        *connectors_http.routes(),
        Route("/api/ingest", api_ingest, methods=["POST"]),
        Route("/api/events", api_events),
        Route("/api/events/route", api_events_route, methods=["POST"]),
        Route("/api/events/stream", api_events_stream),
        Route("/api/events/{event_id:int}/done", api_event_done, methods=["POST"]),
        Route("/api/calendar", api_calendar),
        Route("/api/push/vapid", api_push_vapid),
        Route("/api/push/subscribe", api_push_subscribe, methods=["POST"]),
        Route("/api/push/unsubscribe", api_push_unsubscribe, methods=["POST"]),
        Route("/api/push/test", api_push_test, methods=["POST"]),
        Route("/push", push_page),
        Route("/push-sw.js", push_worker),
        *connectors_http.tail_routes(),
        *records_http.tail_routes(),
        *t3_dispatch.routes(http_core),
        *sanctuary.routes(),       # 自留地、工坊挂在 api() 上（规范 7，2026-11-15 阶段 4 并掉各自的 _auth_guard）
        *together.routes(),        # 虹夏和爱丽丝两个人的对话（2026-11-22）
    ]
    api_routes.extend(living_desk.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, today_fn=today))
    api_routes.extend(space_wallpaper.build_routes(api_wrap=api, state=state, json_fn=_json))
    api_routes.extend(nijika_drawings.build_routes(api_wrap=api, state=state, json_fn=_json))
    api_routes.extend(atelier.build_routes(api_wrap=api, state=state, json_fn=_json, body_fn=_body))
    api_routes.extend(observatory.build_routes(api_wrap=api, state=state, json_fn=_json, today_fn=today, now_fn=now))
    api_routes.extend(cellar.build_routes(api_wrap=api, state=state, json_fn=_json))
    api_routes.extend(presence.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json))
    api_routes.extend(calendar_hub.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, today_fn=today, http_factory=_google_http))
    api_routes.extend(review_actions.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, today_fn=today, now_fn=now))
    api_routes.extend([*day_page.build_routes(api_wrap=api, state=state, json_fn=_json, now_fn=now), *day_techo.routes()])
    api_routes.extend(archive_export.routes())
    api_routes.extend(receipt_parse.routes())
    api_routes.extend(app_insights.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, today_fn=today, now_fn=now))
    api_routes.extend([*plain_chat.routes(), *chat_tasks.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json), *task_reliability.build_routes(api_wrap=api, state=state, json_fn=_json), *task_artifacts.build_routes(api_wrap=api, state=state, json_fn=_json), *task_events.build_routes(api_wrap=api, state=state, json_fn=_json), *bg_task_api.routes(), *growth.routes(), *persona_cards.routes()])   # 新对话页 /api/chat/*；任务次对话、可靠性、成品详情与事件触发；成长回路
    api_routes.extend([*proactivity_metrics.build_routes(api_wrap=api, state=state, json_fn=_json), *proactivity_policy.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, now_fn=now, audit_fn=audit), *voice_call.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, today_fn=today, now_fn=now)])
    api_routes.extend(core_profile.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json))
    api_routes.extend(life_state.build_routes(api_wrap=api, state=state, body_fn=_body, json_fn=_json, today_fn=today, now_fn=now))
    api_routes.extend([*data_sources.routes(), *panorama.routes()])   # 数据源登记表 /api/sources（计划阶段 3.1）；全景图 /panorama（2026-11-22）
    api_routes.extend(compute_outputs.routes())   # 算力手跑出来的结果文件 /api/compute/outputs/*（2026-11-18）
    api_routes.extend(routines.routes())       # 她定期做的事 /api/routines（计划阶段 4.3）
    api_routes.extend(wechat_archive.routes())  # 微信历史聊天归档
    if s.mount_books_in_core:
        api_routes.extend(books_http.routes())  # 电子书 Z-Library / 微信读书（2026-11-29）；关闭后由独立 books_app 承接
    if s.mount_cinema_in_core:
        api_routes.extend(cinema.routes())      # 放映厅（2026-11-16）：接同机的 Emby；关闭后由独立 cinema_app 承接
    if s.mount_music_in_core:
        api_routes.extend([
            *music_http.routes(),
            *music_online.routes(music_http),   # 云音乐多源聚合与入库工作台（2026-11-17）
            *music_artist.routes(music_http),   # 音乐人页：曲库加四家去重后的全集（2026-11-18）
            *music_song_art_v2.build_routes(api_wrap=api, state=state, json_fn=_json, body_fn=_body),
        ])  # 音乐「音栖」；关闭后由独立 music_app 承接
    if s.mount_gallery_in_core:
        api_routes.extend(gphotos.build_routes(api_wrap=api, state=state, json_fn=_json, google_http=_google_http))
        api_routes.extend(gallery_sources.routes(state))   # 看图（PinPix + GPhotos）；关闭后由独立 gallery_app 承接
    if s.mount_mail_in_core:
        api_routes.extend(mail_http.routes())   # 邮箱（Gmail / IMAP / 收件箱 / 线索 / 发件箱）；关闭后由独立 mail_app 承接
    api_routes.extend(t3_workspace.routes())   # T3 工作台内嵌/轻量卡（仅本人）
    api_routes.extend(workshop_artifacts.routes())   # 工坊产物页：agent 交原件、本人按版本看（2026-12-13）
    api_routes.extend([*oidc_mod.routes(), *space_bootstrap.routes(), *matter_hub.routes(), *memory_film.routes(), *ephemeral_instruments.routes(), *external_collab.routes(), *collab_letters.routes(), *relayed_consent.routes(), *map_tiles.routes(), *personal_resources.routes(), *oauth.OAuthServer(state, audit).routes()])
    api_routes.extend([
        Mount("/static", app=Static(directory=str(STATIC), follow_symlink=True), name="static"),
        Mount("/", app=mcp_tools.KeyAuthMiddleware(mcp_app)),  # MCP 在 /mcp，认 hk_ key 和 OAuth 令牌
    ])
    mw = http_core.standard_middlewares(s)
    return Starlette(routes=api_routes, lifespan=lifespan, middleware=mw)


# 停服务时最多等还开着的长连接（网页的实时流、MCP 的流）这么多秒，之后强制断开、照常收尾。
# 不设的话 uvicorn 会一直等它们自己断，直到 systemd 90 秒后 SIGKILL：2026-11-07～08 一天 46 次部署重启
# 都这样卡满 90 秒，期间网页和接口都打不开，跑到一半的活被硬杀。
SHUTDOWN_GRACE_SECONDS = 10


def uvicorn_config(app, s: Settings, grace: float = SHUTDOWN_GRACE_SECONDS) -> uvicorn.Config:
    return uvicorn.Config(app, host=s.host, port=s.port, log_config=None, access_log=False, proxy_headers=True,
                          timeout_graceful_shutdown=grace)


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    global _SERVER
    _SERVER = uvicorn.Server(uvicorn_config(build_app(s), s))
    http_core._SERVER = _SERVER
    _SERVER.run()


if __name__ == "__main__":
    main()


class _ServerModule(type(sys)):
    """把测试对 server.<attr> 的 monkeypatch 同步转发给已外拆的 *_http / http_core 模块，免得新模块反向引 server。"""

    _MIRRORS: dict[str, tuple[Any, ...]] = {
        "_mail_now": (mail_http,),
        "NIJIKA_WAKE_WAIT_SECONDS": (butler_http,),
        "_music_client": (music_http,),
        "_music_conf": (music_http,),
        "_music_library": (music_http,),
        "_music_online": (music_http,),
        "_music_rec_inputs": (music_http,),
        "_online_client": (music_http,),
        "today": (http_core, butler_http, connectors_http, finance_http, mail_http, music_http, records_http, space_routes),
        "now": (http_core, butler_http, connectors_http, music_http, space_routes),
        "STOP_POLL": (http_core,),
        "_SERVER": (http_core,),
    }

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for mod in self._MIRRORS.get(name, ()):
            setattr(mod, name, value)


sys.modules[__name__].__class__ = _ServerModule
