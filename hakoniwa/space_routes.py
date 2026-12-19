"""空间通用核心路由：跨页心跳控制（/api/space/sessions）、角落轻语（/api/say）与顺手提议（/api/offers）。

Step 5.3 PR 1 从 `music_http.py` 剥离，归位至箱庭核心层，确保 Music 域路由纯化为 `/api/music/*`。
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import control_park as _control_park, goal_sync, offers, say, space_control
from .auth import Principal
from .http_core import _body, _json, api, audit, now, state, today

_OWNER_KEY = "owner"


def _canonical_owner(who: Principal) -> str:
    return _OWNER_KEY if who.kind == "owner" else who.actor


@api("write", owner_only=True, audit_writes=False)
async def api_space_session(request: Request, who: Principal) -> Response:
    """看图 / 放映厅心跳：上报 snapshot，取下一条待执行指令。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        commands = await space_control.heartbeat(
            conn,
            request.path_params["sid"],
            who.actor,
            b.get("surface") or "",
            b.get("state") or {},
            b.get("enabled") is True,
        )
    return _json(200, {"commands": commands})


@api("write", owner_only=True)
async def api_space_receipt(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        ok = await space_control.acknowledge(
            conn,
            request.path_params["sid"],
            who.actor,
            request.path_params["cid"],
            b,
        )
    return _json(200, {"ok": ok})


@api("write", owner_only=True)
async def api_offer_outcome(request: Request, who: Principal) -> Response:
    """网页报这条提议后来怎么样了：点了哪个选项（采纳）、撤掉或「别再提这个」（拒绝）、没理它（忽略）。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        offer_id = request.path_params["offer_id"]
        row = await conn.fetchrow(
            "SELECT owner,kind FROM nijika_offers WHERE id=$1 AND owner=ANY($2::text[])",
            offer_id,
            [who.actor, _canonical_owner(who)],
        )
        if not row:
            return _json(200, {"ok": False})
        ok = await offers.decide(conn, row["owner"], offer_id, b.get("outcome"), str(b.get("action") or ""))
        if b.get("mute") is True:
            await offers.mute(conn, row["kind"], True, who.actor)
    return _json(200, {"ok": ok})


@api("sealed", owner_only=True)
async def api_say_whisper(request: Request, who: Principal) -> Response:
    """用户不在虹夏窗口里时，网页来问有没有一句要挂在角落（有 N 件事等你定）。程序拼的，不调模型；节制见 hakoniwa/say.py。"""
    async with state.pool.acquire() as conn:
        return _json(200, await say.whisper(conn, state.sealer, who.actor, today(), now()))


@api("sealed", owner_only=True, audit_writes=False)   # 台面每次轮到它都会问一声，不改用户数据；出现记在 nijika_offers 里
async def api_say_her(request: Request, who: Principal) -> Response:
    """新空间台面来问：她先开口、他还没看的话，现在要不要在左下角挂一句（计划阶段 2.3）。节制见 hakoniwa/say.py 的 her_line。"""
    async with state.pool.acquire() as conn:
        return _json(200, await say.her_line(conn, state.sealer, who.actor, now()))


@api("read", owner_only=True)
async def api_offer_stats(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, await offers.stats(conn, who.actor))


@api("write", owner_only=True)
async def api_offer_mute(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        await offers.mute(conn, str(b.get("kind") or ""), b.get("on") is True, who.actor)
        return _json(200, await offers.stats(conn, who.actor))


@api("sealed", owner_only=True)
async def api_offer_context(request: Request, who: Principal) -> Response:
    """为桌面专注抽屉里的具体对象（goal / event / person / finance）取一条结构化顺手提议。"""
    b = await _body(request)
    domain = str(b.get("domain") or "").strip().lower()
    raw_id = b.get("target_id")
    if not isinstance(raw_id, int) or isinstance(raw_id, bool):
        try:
            target_id = int(str(raw_id or "").strip())
        except ValueError:
            return _json(400, {"error": "invalid", "detail": "target_id 必须是正整数"})
    else:
        target_id = raw_id
    try:
        cfg = await state.brain.config()
        async with state.pool.acquire() as conn:
            out = await offers.build_context_offer(
                conn,
                state.sealer,
                owner=who.actor,
                domain=domain,
                target_id=target_id,
                today_=today(),
                now_=now(),
                llm_cfg=cfg,
                transport=getattr(state, "llm_transport", None),
            )
    except offers.OfferActionError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_offer_act(request: Request, who: Principal) -> Response:
    """执行一条领域顺手动作（关键字段未确认时先返回 needs_confirm，普通改动原地生效并给撤销凭证）。"""
    b = await _body(request)
    raw_oid = b.get("offer_id")
    try:
        offer_id = int(raw_oid) if not isinstance(raw_oid, bool) else 0
    except (TypeError, ValueError):
        offer_id = 0
    if offer_id <= 0:
        return _json(400, {"error": "invalid", "detail": "offer_id 必须是正整数"})
    action = str(b.get("action") or "").strip()
    arg = str(b.get("arg") or "").strip()
    confirmed = b.get("confirmed") is True
    try:
        async with state.pool.acquire() as conn:
            out = await offers.execute_offer_action(
                conn,
                state.sealer,
                owner=who.actor,
                offer_id=offer_id,
                action=action,
                arg=arg,
                confirmed=confirmed,
                actor=who.actor,
                today_=today(),
            )
            if out.get("ok") and action == "goal.defer_target" and (out.get("updated") or {}).get("item"):
                await goal_sync.sync(conn, state.nenrin, out["updated"]["item"], who, today().isoformat(), {"target_date"})
    except LookupError as exc:
        return _json(404, {"error": "not_found", "detail": str(exc)})
    except offers.OfferActionError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    await audit(who, "offer_act", {"offer_id": offer_id, "action": action, "confirmed": confirmed}, {"ok": out.get("ok", False)})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_offer_undo(request: Request, who: Principal) -> Response:
    """撤销刚才采纳的一条领域顺手改动。"""
    b = await _body(request)
    raw_oid = b.get("offer_id")
    try:
        offer_id = int(raw_oid) if not isinstance(raw_oid, bool) else 0
    except (TypeError, ValueError):
        offer_id = 0
    if offer_id <= 0:
        return _json(400, {"error": "invalid", "detail": "offer_id 必须是正整数"})
    try:
        async with state.pool.acquire() as conn:
            out = await offers.undo_offer_action(conn, state.sealer, owner=who.actor, offer_id=offer_id, actor=who.actor)
    except LookupError as exc:
        return _json(404, {"error": "not_found", "detail": str(exc)})
    except offers.OfferActionError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    await audit(who, "offer_undo", {"offer_id": offer_id}, {"ok": True})
    return _json(200, out)


def routes() -> list[Route]:
    return [
        Route("/api/space/sessions/{sid}", api_space_session, methods=["POST"]),
        Route("/api/space/sessions/{sid}/commands/{cid:int}", api_space_receipt, methods=["POST"]),
        Route("/api/say/whisper", api_say_whisper, methods=["POST"]),
        Route("/api/say/her", api_say_her, methods=["POST"]),
        Route("/api/offers/context", api_offer_context, methods=["POST"]),
        Route("/api/offers/act", api_offer_act, methods=["POST"]),
        Route("/api/offers/undo", api_offer_undo, methods=["POST"]),
        Route("/api/offers/stats", api_offer_stats),
        Route("/api/offers/mute", api_offer_mute, methods=["POST"]),
        Route("/api/offers/{offer_id:int}", api_offer_outcome, methods=["POST"]),
    ]
