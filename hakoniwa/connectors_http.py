"""连接器（Apple Health/Pay、GPS、语音、GitHub、Fanear、CalDAV、TLS、回填）的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import (
    auth as auth_gate,
    backfill,
    caldav,
    connectors,
    daylog,
    domains,
    events,
    fanear,
    fanear_dav,
    gdrive,
    github_hook,
    google_oauth,
    views,
    voice,
)
from .auth import Principal
from .http_core import _body, _json, api, audit, now, state, today


def _google_http() -> Any:
    return google_oauth.google_http_for_state(state)

# ---------- 连接器（Apple Health & TLS 证书到期） ----------

@api("write")
async def api_apple_health(request: Request, who: Principal) -> Response:
    if not auth_gate.allows(who, "write"):
        return _json(403, {"error": "forbidden", "detail": auth_gate.RESOURCE_HINTS["write"]})
    b, err = await _connector_body(request)
    if err is not None:
        return err
    async with state.pool.acquire() as conn:
        out = await connectors.ingest_apple_health(conn, state.sealer, b or {}, who.actor, today())
    await audit(who, "apple_health_ingest", {}, out)
    return _json(200, out)


_CONNECTOR_MAX_BYTES = 4 * 1024 * 1024


async def _connector_body(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
    raw = await request.body()
    if len(raw) > _CONNECTOR_MAX_BYTES:
        return None, _json(413, {"error": "payload_too_large", "detail": f"单次请求不得超过 {_CONNECTOR_MAX_BYTES // (1024 * 1024)}MB"})
    return await _body(request), None


@api("write")
async def api_apple_pay(request: Request, who: Principal) -> Response:
    if not auth_gate.allows(who, "write"):
        return _json(403, {"error": "forbidden", "detail": auth_gate.RESOURCE_HINTS["write"]})
    b, err = await _connector_body(request)
    if err is not None:
        return err
    async with state.pool.acquire() as conn:
        out = await connectors.ingest_apple_pay(conn, state.sealer, b or {}, who.actor, now())
    await audit(who, "apple_pay_ingest", connectors.apple_pay_audit_meta(b or {}), out)
    return _json(200, out)


@api("write", audit_writes=False)   # 高频批量轨迹点上报：不刷审计表
async def api_gps_overland(request: Request, who: Principal) -> Response:
    if not auth_gate.allows(who, "write"):
        return _json(403, {"error": "forbidden", "detail": auth_gate.RESOURCE_HINTS["write"]})
    b, err = await _connector_body(request)
    if err is not None:
        return err
    async with state.pool.acquire() as conn:
        out = await connectors.ingest_overland(conn, state.sealer, b or {})
    return _json(200, out)


async def api_github_webhook(request: Request) -> Response:
    """GitHub webhook：不走 key，用 X-Hub-Signature-256 验（密钥 HAKONIWA_GITHUB_WEBHOOK_SECRET）。压成要点后进事件进料口，按 X-GitHub-Delivery 去重。"""
    secret = state.settings.github_webhook_secret.get_secret_value()
    if not secret:
        return _json(503, {"error": "not_configured", "detail": "没配 HAKONIWA_GITHUB_WEBHOOK_SECRET"})
    body = await request.body()
    if not github_hook.verify(secret, body, request.headers.get("X-Hub-Signature-256")):
        await audit(None, "github_webhook", {"event": request.headers.get("X-GitHub-Event", "")}, {"error": "bad_signature"}, ok=False)
        return _json(401, {"error": "unauthorized", "detail": "签名不对"})
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return _json(400, {"error": "invalid", "detail": "不是 JSON"})
    if not isinstance(data, dict):
        return _json(400, {"error": "invalid", "detail": "要是一个对象"})
    event = request.headers.get("X-GitHub-Event", "")
    summary = github_hook.summarize(event, data, state.settings.github_login)
    if summary is None:
        return _json(200, {"ignored": True, "event": event})
    delivery = (request.headers.get("X-GitHub-Delivery") or "").strip()[:100]
    async with state.pool.acquire() as conn:
        out = await events.ingest(conn, state.sealer, source="github", kind=summary["kind"], payload=summary["payload"], actor="webhook:github",
                                  external_id=delivery or None, occurred_at=summary.get("occurred_at"), title=summary["title"], urgency=summary["urgency"])
    await audit(None, "github_webhook", {"event": event, "repo": summary["payload"].get("repo", "")}, out)
    return _json(200, out)


async def api_fanear_webhook(request: Request) -> Response:
    """饭耳 FanEar 的 Webhook：不走 key，用 HAKONIWA_FANEAR_WEBHOOK_SECRET 验。原样加密存下，同一份正文重发不重复存。"""
    secret = state.settings.fanear_webhook_secret.get_secret_value()
    if not secret:
        return _json(503, {"error": "not_configured", "detail": "没配 HAKONIWA_FANEAR_WEBHOOK_SECRET"})
    if not fanear.verify(secret, request.headers):
        await audit(None, "fanear_webhook", {}, {"error": "bad_token"}, ok=False)
        return _json(401, {"error": "unauthorized", "detail": "密钥不对"})
    body = await request.body()
    if len(body) > fanear.MAX_BYTES:
        return _json(413, {"error": "too_large", "detail": f"一次最多 {fanear.MAX_BYTES} 字节"})
    try:
        async with state.pool.acquire() as conn:
            out = await fanear.store(conn, state.sealer, body)
    except ValueError:
        return _json(400, {"error": "invalid", "detail": "不是 JSON"})
    await audit(None, "fanear_webhook", {"bytes": len(body)}, out)
    return _json(200, out)


async def fanear_dav_endpoint(request: Request) -> Response:
    """饭耳的 WebDAV 保存位置（/dav/fanear）：手机把每天的文字和足迹直接传上来。密码是饭耳 Webhook 那把密钥。"""
    dav = {"DAV": "1", "MS-Author-Via": "DAV"}
    if request.method == "OPTIONS":
        return Response(status_code=200, headers={**dav, "Allow": ", ".join(fanear_dav.METHODS)})
    secret = state.settings.fanear_webhook_secret.get_secret_value()
    if not secret:
        return _json(503, {"error": "not_configured", "detail": "没配 HAKONIWA_FANEAR_WEBHOOK_SECRET"})
    if not fanear_dav.check_basic(secret, request.headers.get("authorization")):
        return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="fanear"'})
    path = fanear_dav.clean(request.url.path)
    if path is None:
        return Response(status_code=400)
    m = request.method
    async with state.pool.acquire() as conn:
        if m == "PROPFIND":
            xml = await fanear_dav.propfind(conn, path, request.headers.get("depth", "1"))
            return Response(xml, status_code=207, media_type='application/xml; charset="utf-8"', headers=dav) if xml else Response(status_code=404)
        if m in ("GET", "HEAD"):
            got = await fanear_dav.get(conn, state.sealer, path)
            if got is None:
                return Response(status_code=404)
            body, etag, at = got
            head = {"ETag": f'"{etag}"', "Content-Length": str(len(body)), "Last-Modified": fanear_dav.http_date(at)}
            return Response(b"" if m == "HEAD" else body, media_type="application/octet-stream", headers=head)
        if m == "MKCOL":
            return Response(status_code=201 if await fanear_dav.mkcol(conn, path) else 405)
        if m == "PUT":
            if not path:
                return Response(status_code=405)
            declared = request.headers.get("content-length", "")
            refuse = Response("这里只收文字和足迹，录音请存到别的保存位置", status_code=507, media_type="text/plain; charset=utf-8")
            if fanear_dav.is_audio(path) or (declared.isdigit() and int(declared) > fanear_dav.MAX_FILE):
                return refuse
            body = await request.body()
            if len(body) > fanear_dav.MAX_FILE or fanear_dav.is_audio(path, body[:16]):
                return refuse
            fresh = await fanear_dav.put(conn, state.sealer, path, body)
            return Response(status_code=201 if fresh else 204)
        if m == "DELETE":
            return Response(status_code=204 if path and await fanear_dav.delete(conn, path) else 404)
        if m == "MOVE":
            dst = fanear_dav.destination(request.headers.get("destination"))
            if not path or not dst:
                return Response(status_code=400)
            return Response(status_code=await fanear_dav.move(conn, path, dst, request.headers.get("overwrite", "T").upper() != "F"))
    return Response(status_code=405)


async def caldav_endpoint(request: Request) -> Response:
    """箱庭日历的 CalDAV 双向同步入口（/dav/calendar）：iPhone / Mac 原生日历直连读写。"""
    if request.method.upper() in ("PUT", "DELETE"):
        async with _google_http() as g_http:
            return await caldav.handle_caldav(
                request, pool=state.pool, sealer=state.sealer, http=g_http, settings=state.settings,
            )
    return await caldav.handle_caldav(
        request, pool=state.pool, sealer=state.sealer, http=None, settings=state.settings,
    )


@api("sealed")
async def api_fanear_deliveries(request: Request, who: Principal) -> Response:
    """饭耳推来的东西：默认列最近的（只有字段名和大小），?id= 看某一次的原文。"""
    raw = request.query_params.get("id")
    async with state.pool.acquire() as conn:
        if raw:
            item = await fanear.one(conn, state.sealer, int(raw))
            return _json(200, item) if item else _json(404, {"error": "not_found"})
        return _json(200, {"deliveries": await fanear.recent(conn)})


@api("sealed")
async def api_day_log(request: Request, who: Principal) -> Response:
    """「日々 Hibi」app：POST 推录音转写和到访地点，GET ?date=YYYY-MM-DD 读那一天（默认今天）。"""
    if request.method == "GET":
        raw = request.query_params.get("date")
        on = domains.coerce(domains.F("date", "date", "date"), raw) if raw else today()
        async with state.pool.acquire() as conn:
            return _json(200, await daylog.day(conn, state.sealer, on))
    if not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "要 write 作用域"})
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await daylog.ingest(conn, state.sealer, b, who.actor)
    await audit(who, "day_log_ingest", {}, out)
    return _json(200, out)


@api("sealed", audit_writes=False)   # 手表与手机高频分段上传原音缓冲：不刷审计表
async def api_voice_audio(request: Request, who: Principal) -> Response:
    if not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "要 write 作用域"})
    from pathlib import Path
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > gdrive.MAX_AUDIO + 1024 * 1024:
        return _json(413, {"error": "too_large", "detail": f"一次最多 {gdrive.MAX_AUDIO} 字节"})
    ct = (request.headers.get("content-type") or "").lower()
    q = request.query_params
    if ct.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file") or form.get("audio")
        if upload is None or not hasattr(upload, "read"):
            raise domains.Invalid("multipart 缺少 file 音频字段")
        data = await upload.read()
        fname = str(getattr(upload, "filename", "") or "")
        ext_val = form.get("ext") or q.get("ext") or (Path(fname).suffix if fname else "") or ".m4a"
        cid = form.get("id") or form.get("chunk_id") or q.get("id") or q.get("chunk_id")
        dev = form.get("device") or q.get("device")
        s_at = form.get("started_at") or q.get("started_at")
        e_at = form.get("ended_at") or q.get("ended_at")
        flag = form.get("flagged") if "flagged" in form else q.get("flagged")
    else:
        data = await request.body()
        cid = q.get("id") or q.get("chunk_id")
        dev = q.get("device")
        s_at = q.get("started_at")
        e_at = q.get("ended_at")
        flag = q.get("flagged")
        ext_val = q.get("ext") or ".m4a"
    if len(data) > gdrive.MAX_AUDIO:
        return _json(413, {"error": "too_large", "detail": f"一次最多 {gdrive.MAX_AUDIO} 字节"})
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await voice.ingest_audio(
            conn, state.sealer, state.settings, http=http,
            chunk_id=cid, device=dev, started_at=s_at, ended_at=e_at,
            flagged=flag, ext=ext_val, data=data,
        )
    return _json(200, out)


@api("read")
async def api_voice_status(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, await voice.connector_status(conn, state.sealer, state.settings, now=now()))


@api("read")
async def api_backfill(request: Request, who: Principal) -> Response:
    """历史回填的进度：每个来源暂存了多少、写出去多少行。只有数字，没有正文。"""
    async with state.pool.acquire() as conn:
        return _json(200, await backfill.status(conn))


@api("sealed", owner_only=True)
async def api_backfill_undo(request: Request, who: Principal) -> Response:
    """整批撤掉一个来源回填出来的行；用户改过的留着。只有本人能点。"""
    b = await _body(request)
    source = str(b.get("source") or "").strip()
    if not source or ":" in source:
        return _json(400, {"error": "invalid", "detail": "要带 source"})
    async with state.pool.acquire() as conn:
        out = await backfill.undo(conn, source, purge=bool(b.get("purge")))
    await audit(who, "backfill_undo", {"source": source, "purge": bool(b.get("purge"))}, out)
    return _json(200, out)


@api("read")
async def api_tls_expiry(request: Request, who: Principal) -> Response:
    d = today()
    res = views.resources(await state.nenrin.graph(views.GRAPH_TYPES), d)
    hosts: list[str] = [ep for s in res["services"] for ep in s.get("endpoints", [])]
    async with state.pool.acquire() as conn:
        routes = await conn.fetch("SELECT name FROM inventory WHERE kind='route' AND gone_at IS NULL")
        hosts += [r["name"] for r in routes]
    certs = await connectors.check_tls_expiry(hosts, d)
    await audit(who, "tls_expiry", {}, {"checked": len(certs)})
    return _json(200, {"today": d.isoformat(), "certificates": certs})


@api("sealed", owner_only=True)
async def api_resources_account(request: Request, who: Principal) -> Response:
    """在「人生」资源页改账号的套餐、到期日或费用，「人生」替用户在年轮写一条取代事实。"""
    b = await _body(request)
    out = await connectors.update_nenrin_account(state.nenrin, str(b.get("name") or ""), b, today())
    await audit(who, "resources_account_update", {"name": out["name"]}, {"updated": len(out["updated"])})
    return _json(200, out)


@api("sealed")
async def api_sync_business(request: Request, who: Principal) -> Response:
    if not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "要 write 作用域"})
    b = await _body(request)
    async with state.pool.acquire() as conn:
        out = await connectors.sync_business_and_llm(conn, state.sealer, b, who.actor, today())
    await audit(who, "sync_business_llm", {}, {"imported": out["imported"], "skipped": out["skipped"]})
    return _json(200, out)




@api("sealed", owner_only=True)
async def api_google_oauth_callback(request: Request, who: Principal) -> Response:
    """统一 Google OAuth 回调宿主路由（/api/connect/gmail/callback）：经 google_oauth 注册表平等派发给 gmail/gdrive/gphotos。"""
    q = request.query_params
    state_token = q.get("state", "")
    async with state.pool.acquire() as conn:
        handler = await google_oauth.match_callback_handler(conn, state_token)
    if handler is not None:
        return await handler.handle_callback_fn(
            q, who, state=state, google_http=_google_http, audit_fn=audit,
        )
    gmail_handler = google_oauth.get_callback_handler("gmail")
    if gmail_handler is not None:
        return await gmail_handler.handle_callback_fn(
            q, who, state=state, google_http=_google_http, audit_fn=audit,
        )
    if q.get("error"):
        return RedirectResponse(f"/#/settings?mail={q.get('error')}", status_code=302)
    return _json(400, {"error": "oauth_state_invalid", "detail": "授权已过期或对应连接器未启用，请重新发起连接"})


@api("sealed", owner_only=True)
async def api_gdrive_start(request: Request, who: Principal) -> Response:
    mode = str(request.query_params.get("mode") or "primary").strip().lower()
    login_hint = str(request.query_params.get("login_hint") or "").strip()
    try:
        async with state.pool.acquire() as conn:
            url = await gdrive.start(conn, state.sealer, state.settings, who.actor, mode=mode, login_hint=login_hint)
    except gdrive.DriveError as exc:
        return _json(400, {"error": "gdrive", "detail": str(exc)})
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@api("sealed", owner_only=True)
async def api_gdrive(request: Request, who: Principal) -> Response:
    """GET 看连没连（含多账号列表）；DELETE 断开（支持 ?email= 按账号解绑）。"""
    email = str(request.query_params.get("email") or "").strip().lower()
    async with state.pool.acquire() as conn:
        if request.method == "DELETE":
            async with _google_http() as http:
                gone = await gdrive.disconnect(conn, state.sealer, http, email=email)
            await audit(who, "gdrive_disconnect", {"email": email} if email else {}, {"ok": gone})
        return _json(200, await gdrive.status(conn))


def routes() -> list[Route]:
    return [
        Route("/api/connect/gmail/callback", api_google_oauth_callback),
        Route("/api/connect/gdrive/start", api_gdrive_start),
        Route("/api/connect/gdrive", api_gdrive, methods=["GET", "DELETE"]),
        Route("/api/connectors/apple-health", api_apple_health, methods=["POST"]),
        Route("/api/connectors/apple-pay", api_apple_pay, methods=["POST"]),
        Route("/api/gps/overland", api_gps_overland, methods=["POST"]),
        Route("/api/connectors/day-log", api_day_log, methods=["GET", "POST"]),
        Route("/api/connectors/voice-audio", api_voice_audio, methods=["POST"]),
        Route("/api/connectors/voice-status", api_voice_status, methods=["GET"]),
        Route("/api/connectors/github", api_github_webhook, methods=["POST"]),
        Route("/api/connectors/fanear", api_fanear_webhook, methods=["POST"]),
        Route("/api/connectors/fanear/deliveries", api_fanear_deliveries, methods=["GET"]),
        Route("/dav/fanear", fanear_dav_endpoint, methods=fanear_dav.METHODS),
        Route("/dav/fanear/{rest:path}", fanear_dav_endpoint, methods=fanear_dav.METHODS),
        Route("/.well-known/caldav", caldav.well_known_caldav, methods=caldav.METHODS),
        Route("/dav/calendar", caldav_endpoint, methods=caldav.METHODS),
        Route("/dav/calendar/{rest:path}", caldav_endpoint, methods=caldav.METHODS),
    ]


def tail_routes() -> list[Route]:
    return [
        Route("/api/connectors/tls-expiry", api_tls_expiry),
        Route("/api/connectors/sync-business", api_sync_business, methods=["POST"]),
        Route("/api/backfill", api_backfill),
        Route("/api/backfill/undo", api_backfill_undo, methods=["POST"]),
        Route("/api/resources/accounts", api_resources_account, methods=["POST"]),
    ]
