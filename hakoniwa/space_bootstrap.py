"""首屏单次并行引导接口（GET /api/space/bootstrap）。

将空间冷启动原本分发的 auth / desk / companion_pulse / wallpaper / chat_unread / unread
收敛为一次 HTTP 往返，内部按权限边界并发取数：
- 严格复用现有 Principal / sealed / mail / persona_cards / viewer 只读边界；
- 任一子块失败时如实标记 {"unavailable": true}，绝不伪造零值，也不拖垮首屏。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import gcal, living_desk, mail_projection, persona_cards, plain_chat, space_wallpaper
from .auth import Principal
from .http_core import _json, api, now, state, today

log = logging.getLogger("hakoniwa.space_bootstrap")


async def _safe(coro: Any, label: str) -> dict[str, Any]:
    try:
        res = await coro
        return res if isinstance(res, dict) else {"data": res}
    except Exception as exc:  # noqa: BLE001
        log.warning("space_bootstrap %s unavailable: %s", label, type(exc).__name__)
        return {"unavailable": True}


async def _boot_auth(who: Principal) -> dict[str, Any]:
    owner = who.kind == "owner"
    async with state.pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM passkeys")
    return {
        "logged_in": owner,
        "device": who.name.removeprefix("passkey:").removeprefix("oidc:") if owner else None,
        "has_passkeys": bool(n),
        "oidc_enabled": bool(state.settings.oidc_enabled),
        "kind": who.kind,
        "is_viewer": who.is_viewer,
        "scopes": sorted(who.scopes),
    }


async def _boot_desk(d: Any) -> dict[str, Any]:
    tz_name = getattr(getattr(state, "settings", None), "timezone", "Asia/Tokyo") or "Asia/Tokyo"
    brain = getattr(state, "brain", None)
    now_dt = brain.now_fn() if brain is not None and hasattr(brain, "now_fn") else None
    async with state.pool.acquire() as conn:
        return await living_desk.get_desk_snapshot(conn, state.sealer, today_d=d, now_dt=now_dt, tz_name=tz_name)


async def _boot_pulse(who: Principal, d: Any) -> dict[str, Any]:
    tz_name = getattr(getattr(state, "settings", None), "timezone", "Asia/Tokyo") or "Asia/Tokyo"
    brain = getattr(state, "brain", None)
    now_dt = brain.now_fn() if brain is not None and hasattr(brain, "now_fn") else None
    async with state.pool.acquire() as conn:
        pulse_data = await living_desk.get_companion_pulse(
            conn,
            state.sealer,
            today_d=d,
            now_dt=now_dt,
            tz_name=tz_name,
        )
        if who.can("sealed"):
            due = await living_desk.read_due_present(
                conn, state.sealer, d, nenrin=getattr(state, "nenrin", None), now_dt=now_dt,
            )
            pulse_data["due_soon"] = due["items"]
            pulse_data["renewal_source"] = due["renewal_source"]
            pulse_data["calendar_source"] = await gcal.pulse_source(conn, now_dt)
            pulse_data["dismissed_whispers"] = due["dismissed_whispers"]
        else:
            pulse_data["due_soon"] = []
            pulse_data["dismissed_whispers"] = []
    return pulse_data


async def _boot_wallpaper() -> dict[str, Any]:
    async with state.pool.acquire() as conn:
        return await space_wallpaper.current_meta(conn)


async def _boot_chat_unread(who: Principal) -> dict[str, Any]:
    if not who.can("sealed"):
        return {"threads": 0}
    async with state.pool.acquire() as conn:
        n = await plain_chat.unread_count(conn, include_personas=persona_cards.owner_can_read(who))
    return {"threads": int(n or 0)}


async def _boot_unread(who: Principal) -> dict[str, Any]:
    open_items = 0
    unread_mail = 0
    if not who.can("sealed") and not who.can("mail"):
        return {"open_decisions": 0, "unread_mail": 0}
    async with state.pool.acquire() as conn:
        if who.can("sealed"):
            open_items = int(
                await conn.fetchval(
                    "SELECT count(*) FROM butler_items WHERE mode='suggested' AND status='open'"
                ) or 0
            )
        if who.can("mail"):
            unread_mail = await mail_projection.count_unread_messages(conn)
    return {"open_decisions": open_items, "unread_mail": unread_mail}


@api("read")
async def api_space_bootstrap(request: Request, who: Principal) -> Response:
    """单次往返首屏引导：并发汇总 auth + desk + companion_pulse + wallpaper + chat_unread + unread。"""
    del request
    d = today()
    ts = now()
    auth_res, desk_res, pulse_res, wall_res, chat_unread_res, unread_res = await asyncio.gather(
        _safe(_boot_auth(who), "auth"),
        _safe(_boot_desk(d), "desk"),
        _safe(_boot_pulse(who, d), "companion_pulse"),
        _safe(_boot_wallpaper(), "wallpaper"),
        _safe(_boot_chat_unread(who), "chat_unread"),
        _safe(_boot_unread(who), "unread"),
    )
    resp = _json(200, {
        "sampled_at": ts.isoformat(),
        "today": d.isoformat(),
        "auth": auth_res,
        "desk": desk_res,
        "companion_pulse": pulse_res,
        "wallpaper": wall_res,
        "chat_unread": chat_unread_res,
        "unread": unread_res,
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


def routes() -> list[Route]:
    return [Route("/api/space/bootstrap", api_space_bootstrap, methods=["GET"])]
