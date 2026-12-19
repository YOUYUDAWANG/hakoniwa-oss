"""财务账单导入、邮箱扣费同步与固定订阅管理路由（Step 5.5 PR 1 从 mail_http.py 剥离）。"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import finance, mail_projection, streams, subscriptions
from .auth import Principal
from .http_core import _body, _json, api, audit, state, today


@api("sealed")
async def api_subscriptions(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        out = await subscriptions.subscriptions(conn, today())
        out["mail"] = await mail_projection.count_mail_status(conn)
    return _json(200, out)


@api("write", owner_only=True)
async def api_subscription_manual(request: Request, who: Principal) -> Response:
    body = await _body(request)
    async with state.pool.acquire() as conn:
        row = await subscriptions.save_manual_subscription(conn, body)
    streams.publish_space_event("resource_changed", {"collection": "manual_subscriptions"})
    await audit(who, "subscription_manual", {"id": row["id"]}, {"ok": True})
    return _json(200, {"subscription": row})


@api("write", owner_only=True)
async def api_subscription_mute(request: Request, who: Principal) -> Response:
    body = await _body(request)
    async with state.pool.acquire() as conn:
        out = await subscriptions.mute_subscription(conn, body)
    streams.publish_space_event("resource_changed", {"collection": "manual_subscriptions"})
    await audit(who, "subscription_mute", {"sub_key": out.get("sub_key", "")}, {"ok": True})
    return _json(200, out)


@api("sealed")
async def api_finance_import(request: Request, who: Principal) -> Response:
    if not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "要 write 作用域"})
    b = await _body(request)
    csv_text = str(b.get("csv") or "")
    if not csv_text.strip():
        return _json(400, {"error": "invalid", "detail": "csv 不能为空"})
    acct_id = b.get("account_id")
    try:
        acct_int = int(acct_id) if acct_id not in (None, "") else None
    except (TypeError, ValueError):
        return _json(400, {"error": "invalid", "detail": "account_id 要是整数"})
    async with state.pool.acquire() as conn:
        out = await finance.import_csv(
            conn, state.sealer, csv_text, who.actor,
            default_owner=str(b.get("owner") or "个人"),
            default_currency=str(b.get("currency") or "JPY"),
            account_id=acct_int,
        )
    await audit(who, "finance_import", {"source": out["source"]}, {"imported": out["imported"], "skipped": out["skipped"]})
    return _json(200, out)


@api("sealed")
async def api_finance_sync_charges(request: Request, who: Principal) -> Response:
    if not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "要 write 作用域"})
    async with state.pool.acquire() as conn:
        out = await finance.sync_charges(conn, state.sealer, who.actor)
    await audit(who, "finance_sync_charges", {}, out)
    return _json(200, out)


def routes() -> list[Route]:
    return [
        Route("/api/subscriptions", api_subscriptions),
        Route("/api/subscriptions/manual", api_subscription_manual, methods=["POST"]),
        Route("/api/subscriptions/mute", api_subscription_mute, methods=["POST"]),
        Route("/api/finance/import", api_finance_import, methods=["POST"]),
        Route("/api/finance/sync-charges", api_finance_sync_charges, methods=["POST"]),
    ]
