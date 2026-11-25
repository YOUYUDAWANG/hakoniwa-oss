"""邮箱、Gmail/Google OAuth、订阅关注规则、年轮待办与财务同步的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from . import attention, finance, gdrive, gphotos, mail, mailbox, nexts, streams
from .auth import Principal
from .http_core import _body, _json, api, audit, state, today

log = logging.getLogger("hakoniwa")

# ---------- 邮箱（Gmail 只读）：订阅和扣费 ----------

def _google_http() -> Any:
    import httpx as _httpx
    return _httpx.AsyncClient(timeout=_httpx.Timeout(30.0, connect=10.0), transport=getattr(state, "google_transport", None), headers={"User-Agent": "alife-mail"})


@api("sealed", owner_only=True)
async def api_mail(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, await mail.status(conn, state.sealer, state.settings))


@api("sealed", owner_only=True)
async def api_mail_config(request: Request, who: Principal) -> Response:
    b = await _body(request)
    async with state.pool.acquire() as conn:
        await mail.save_client(conn, state.sealer, str(b.get("client_id") or ""), str(b.get("client_secret") or ""), who.actor)
        out = await mail.status(conn, state.sealer, state.settings)
    await audit(who, "mail_config", {}, {"has_secret": out["has_secret"]})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_mail_primary(request: Request, who: Principal) -> Response:
    """设主邮箱：邮箱页默认看它、agent 不指定邮箱时搜它、新写的信默认从它发。只有本人能设；重新连接不会改它。"""
    b = await _body(request)
    async with state.pool.acquire() as conn:
        email = await mail.set_primary(conn, str(b.get("email") or ""), who.actor)
        out = await mail.status(conn, state.sealer, state.settings)
    await audit(who, "mail_primary", {"account": email}, {"ok": True})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_mail_imap(request: Request, who: Principal) -> Response:
    """加一个 IMAP 邮箱：先真登录一次、只读打开收件箱，成了才存。授权码加密。"""
    b = await _body(request)
    try:
        port = int(b.get("port") or 993)
    except (TypeError, ValueError):
        return _json(400, {"error": "invalid", "detail": "端口要是数字"})
    async with state.pool.acquire() as conn:
        out = await mail.add_imap(conn, state.sealer, str(b.get("provider") or ""), str(b.get("email") or ""), str(b.get("password") or ""), who.actor,
                                  host=str(b.get("host") or ""), port=port)
    await audit(who, "mail_imap_add", {"provider": b.get("provider")}, {"ok": True})
    if state.brain.spawn:
        state.brain.spawn(_mail_now)
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_gmail_start(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        url = await mail.start(conn, state.sealer, state.settings, who.actor)
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@api("sealed", owner_only=True)
async def api_gmail_callback(request: Request, who: Principal) -> Response:
    q = request.query_params
    async with state.pool.acquire() as conn:
        for_drive = await gdrive.is_ours(conn, q.get("state", ""))
        for_photos = await gphotos.is_ours(conn, q.get("state", ""))
    if for_drive:      # 谷歌网盘的授权和 Gmail 共用这个回调地址，按发起时记下的 provider 分流
        return await _gdrive_callback(q, who)
    if for_photos:
        return await _gphotos_callback(q, who)
    if q.get("error"):
        return RedirectResponse(f"/#/settings?mail={q.get('error')}", status_code=302)
    try:
        async with _google_http() as http, state.pool.acquire() as conn:
            email = await mail.finish(conn, state.sealer, state.settings, http, q.get("code", ""), q.get("state", ""), who.actor)
    except mail.MailError as exc:
        await audit(who, "gmail_connect", {}, {"error": str(exc)}, ok=False)
        from urllib.parse import quote
        return RedirectResponse(f"/#/settings?mail_error={quote(str(exc))}", status_code=302)
    await audit(who, "gmail_connect", {"account": email}, {"ok": True})
    state.brain.spawn(_mail_now) if state.brain.spawn else None  # 连上就先同步一次
    return RedirectResponse("/#/settings?mail=ok", status_code=302)


async def _gdrive_callback(q: Any, who: Principal) -> Response:
    """网盘授权的回调：成没成都给一页看得见的结果，不跳回设置页（那里不显示网盘的报错）。"""
    def page(ok: bool, msg: str, **kw: str) -> Response:
        return HTMLResponse(gdrive.result_page(ok, msg, **kw), headers={"cache-control": "no-store", "referrer-policy": "no-referrer"})
    if q.get("error"):
        async with state.pool.acquire() as conn:
            await conn.execute("DELETE FROM oauth_states WHERE state = $1", q.get("state", ""))
        return page(False, "在 Google 的同意页上取消了，什么都没存。" if q.get("error") == "access_denied" else f"Google 返回了：{q.get('error')}")
    try:
        async with _google_http() as http, state.pool.acquire() as conn:
            email = await gdrive.finish(conn, state.sealer, state.settings, http, q.get("code", ""), q.get("state", ""), who.actor)
            gd_st = await gdrive.status(conn)
    except gdrive.ApiDisabled as exc:
        await audit(who, "gdrive_connect", {}, {"error": str(exc)}, ok=False)
        async with state.pool.acquire() as conn:
            client = await mail.load_client(conn, state.sealer)
        return page(False, "你在 Google 那边同意了，但这个 Google Cloud 项目还没启用 Google Drive API，箱庭读不了网盘，所以没存授权。点下面的按钮启用，等一两分钟再连一次。",
                    link=gdrive.enable_url(client.client_id if client else ""), link_text="去启用 Google Drive API")
    except gdrive.DriveError as exc:
        await audit(who, "gdrive_connect", {}, {"error": str(exc)}, ok=False)
        return page(False, str(exc))
    await audit(who, "gdrive_connect", {"account": email, "writable": gd_st["writable"]}, {"ok": True})
    acc = next((a for a in (gd_st.get("accounts") or []) if a.get("email") == email), None)
    acc_writable = bool(acc.get("writable")) if acc else bool(gd_st["writable"])
    mode_note = "已开启读取与自建文件夹写入，可以回到和助手的对话继续了。" if acc_writable else "只读权限已就绪。"
    return page(True, f"账号 {email} 已连上谷歌网盘，{mode_note}")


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


async def _gphotos_callback(q: Any, who: Principal) -> Response:
    def page(ok: bool, msg: str, **kw: str) -> Response:
        return HTMLResponse(gphotos.result_page(ok, msg, **kw), headers={"cache-control": "no-store", "referrer-policy": "no-referrer"})
    if q.get("error"):
        async with state.pool.acquire() as conn:
            await conn.execute("DELETE FROM oauth_states WHERE state = $1", q.get("state", ""))
        return page(False, "在 Google 的同意页上取消了，什么都没存。" if q.get("error") == "access_denied" else f"Google 返回了：{q.get('error')}")
    try:
        async with _google_http() as http, state.pool.acquire() as conn:
            label = await gphotos.finish(conn, state.sealer, state.settings, http, q.get("code", ""), q.get("state", ""), who.actor)
            await gphotos.ensure_album(conn, state.sealer, http, who.actor)
    except gphotos.ApiDisabled as exc:
        await audit(who, "gphotos_connect", {}, {"error": str(exc)}, ok=False)
        async with state.pool.acquire() as conn:
            client = await mail.load_client(conn, state.sealer)
        return page(False, "你在 Google 那边同意了，但这个 Google Cloud 项目还没启用 Google Photos Library API，箱庭存不了图，所以没存授权。点下面启用，等一两分钟再连一次。",
                    link=gphotos.enable_url(client.client_id if client else ""), link_text="去启用 Google Photos Library API")
    except gphotos.PhotosError as exc:
        await audit(who, "gphotos_connect", {}, {"error": str(exc)}, ok=False)
        return page(False, str(exc))
    await audit(who, "gphotos_connect", {"account": label}, {"ok": True})
    return page(True, "可以往「箱庭」专辑里存壁纸和助手画的图了。回箱庭打开看图，点「迁到谷歌相册」。")


@api("sealed", owner_only=True)
async def api_gphotos_start(request: Request, who: Principal) -> Response:
    try:
        async with state.pool.acquire() as conn:
            url = await gphotos.start(conn, state.sealer, state.settings, who.actor)
    except gphotos.PhotosError as exc:
        return _json(400, {"error": "gphotos", "detail": str(exc)})
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


async def _mail_now() -> None:
    try:
        await mail.sync_and_extract(state.pool, state.sealer, state.brain, getattr(state, "google_transport", None))
    except Exception:  # noqa: BLE001
        log.exception("mail sync now failed")


@api("sealed", owner_only=True)
async def api_mail_sync(request: Request, who: Principal) -> Response:
    if state.brain.spawn:
        state.brain.spawn(_mail_now)
    else:
        await _mail_now()
    await audit(who, "mail_sync", {}, {"ok": True})
    return _json(200, {"ok": True})


@api("sealed", owner_only=True)
async def api_mail_disconnect(request: Request, who: Principal) -> Response:
    email = request.path_params["email"]
    async with _google_http() as http, state.pool.acquire() as conn:
        ok = await mail.disconnect(conn, state.sealer, http, email)
        if ok:   # 断开的正好是主邮箱：设置清掉，退回按连接先后算
            await conn.execute("DELETE FROM settings WHERE key=$1 AND value=$2", mail.PRIMARY_KEY, email)
    await audit(who, "gmail_disconnect", {"account": email}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})


@api("sealed")
async def api_subscriptions(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        out = await mail.subscriptions(conn, today())
        out["mail"] = {"accounts": await conn.fetchval("SELECT count(*) FROM mail_accounts"), "pending": await conn.fetchval("SELECT count(*) FROM mail_messages WHERE status='new'")}
    return _json(200, out)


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


@api("write", owner_only=True)
async def api_subscription_manual(request: Request, who: Principal) -> Response:
    body = await _body(request)
    async with state.pool.acquire() as conn:
        row = await mail.save_manual_subscription(conn, body)
    streams.publish_space_event("resource_changed", {"collection": "manual_subscriptions"})
    await audit(who, "subscription_manual", {"id": row["id"]}, {"ok": True})
    return _json(200, {"subscription": row})


@api("write", owner_only=True)
async def api_subscription_mute(request: Request, who: Principal) -> Response:
    body = await _body(request)
    async with state.pool.acquire() as conn:
        out = await mail.mute_subscription(conn, body)
    streams.publish_space_event("resource_changed", {"collection": "manual_subscriptions"})
    await audit(who, "subscription_mute", {"sub_key": out.get("sub_key", "")}, {"ok": True})
    return _json(200, out)

# ---------- 邮箱：你和 agent 都能看的主 Gmail（看信现查 Gmail；agent 只能拟稿，你点「发送」才发） ----------

@api("mail")
async def api_mailbox(request: Request, who: Principal) -> Response:
    """邮箱列表。空间默认 view=aggregate（跨邮箱 + 筛选）；单邮箱可带 account=。
    单邮箱：fresh=1 强制拉远端并刷新列表缓存；平时先读缓存（15 分钟内不打 Gmail/IMAP）。
    聚合：读的是后台收信写进来的信，fresh=1 是现在收一次信；回包里的 sync 写明各邮箱上次收信的情况。"""
    q = request.query_params
    view = (q.get("view") or "").strip().lower()
    filt = (q.get("filter") or "useful").strip().lower()
    fresh = q.get("fresh") in ("1", "true", "yes")
    want_account = (q.get("account") or "").strip()
    aggregate = view == "aggregate" or want_account.lower() in ("all", "聚合") or (view == "" and want_account == "" and q.get("space") == "1")
    async with _google_http() as http, state.pool.acquire() as conn:
        accts = await mailbox.accounts(conn)   # 连着的所有邮箱（Gmail、QQ、iCloud……）
        if not accts:
            return _json(200, {"account": None, "accounts": [], "messages": [], "next_page": None, "view": "aggregate", "filter": filt})
        query = (q.get("q") or "").strip()
        if aggregate:
            # 有没有搜词都走聚合本地库。以前 `aggregate and not q` 才进这里，带 q 会落到主账号远端 listing，
            # 聚合页搜信只查了一个邮箱（2026-11-16 UX）。搜词在已收进库的跨邮箱信里匹配。
            refreshed = None
            if fresh:
                refreshed = await mailbox.receive_now(state.pool, state.sealer, getattr(state, "google_transport", None))
                if refreshed["new"] and state.brain.spawn:
                    state.brain.spawn(_mail_now)   # 新信的信息接着抽，不等下一轮定时
                accts = await mailbox.accounts(conn)   # 收信可能改了「要重新登录」
            got = await mailbox.aggregate_inbox(
                conn, state.sealer, filt=filt,
                account=None if want_account.lower() in ("", "all", "聚合") else want_account,
                limit=int(q.get("limit") or mailbox.AGGREGATE_LIMIT), q=query)
            primary = accts[0]
            head = {"account": "all", "kind": "aggregate", "accounts": accts, "can_send": any(a.get("can_send") for a in accts),
                    "needs_reauth": any(a.get("needs_reauth") for a in accts), "view": "aggregate", "filter": got.get("filter", filt),
                    "primary": primary["email"],
                    "sync": await mailbox.sync_state(conn, refresh=refreshed)}
            if refreshed is not None:
                head["refresh"] = refreshed
            await audit(who, "mailbox_search", {"view": "aggregate", "filter": head["filter"], "fresh": fresh, "q": bool(query)},
                        {"n": len(got["messages"])})
            return _json(200, head | got)
        acct = await mailbox.find_account(conn, want_account or None)
        head = {"account": acct["email"], "kind": acct["kind"], "accounts": accts, "can_send": mailbox.can_send(acct),
                "needs_reauth": acct["needs_reauth"], "view": "account", "filter": "all"}
        try:
            got = await mailbox.listing(http, conn, state.sealer, acct, q.get("q", ""), int(q.get("limit") or 25), q.get("page") or None, force=fresh)
        except mail.MailError as exc:
            return _json(200, head | {"messages": [], "next_page": None, "error": str(exc), "needs_reauth": isinstance(exc, mail.ReauthError) or acct["needs_reauth"]})
    await audit(who, "mailbox_search", {"q": bool(q.get("q")), "kind": acct["kind"], "fresh": fresh, "cached": bool(got.get("cached"))}, {"n": len(got["messages"])})
    return _json(200, head | got)


@api("mail")
async def api_mailbox_message(request: Request, who: Principal) -> Response:
    """看原信：本地加密原文优先，历史上清空的旧信按所属邮箱（任意 Gmail、QQ、雅虎等 IMAP）回源并补存。返回完整正文、安全 HTML 和完整可点的链接。"""
    async with _google_http() as http, state.pool.acquire() as conn:
        msg = await mailbox.read_for_user(http, conn, state.sealer, request.path_params["msg_id"], request.query_params.get("account") or None)
    await audit(who, "mailbox_read", {"id": msg["id"]}, {"ok": True, "source": msg.get("source")})
    return _json(200, msg)


@api("mail", owner_only=True)
async def api_mailbox_change(request: Request, who: Principal) -> Response:
    """收拾一封信：归档 / 删除（进 Gmail 废纸篓，可恢复）/ 标成未读，以及撤销（unarchive / untrash / read）。同时改 Gmail。"""
    action = request.path_params["action"]
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mailbox.change(http, conn, state.sealer, request.path_params["msg_id"], action, request.query_params.get("account") or None)
    await audit(who, "mailbox_change", {"id": out["id"], "action": action}, {"box": out.get("box")})
    return _json(200, out)


@api("mail")
async def api_mail_info(request: Request, who: Principal) -> Response:
    """从信里抽出来的信息（所有连上的 Gmail）。"""
    q = request.query_params
    async with state.pool.acquire() as conn:
        items = await mail.info(conn, state.sealer, int(q.get("days") or 14), q.get("kind") or None, q.get("important") == "1", q.get("todo") == "1", int(q.get("limit") or 60))
    return _json(200, {"items": items})


@api("mail")
async def api_mail_info_done(request: Request, who: Principal) -> Response:
    """标成处理了：路径里一封，或者 body 里 ids 一组（「都处理了」）。"""
    ids = request.path_params.get("msg_id") or [str(i) for i in ((await _body(request)).get("ids") or [])]
    async with state.pool.acquire() as conn:
        n = await mail.info_done(conn, ids)
    await audit(who, "mail_info_done", {"n": len(ids) if isinstance(ids, list) else 1}, {"done": n})
    return _json(200 if n else 404, {"ok": bool(n), "done": n})


@api("mail")
async def api_mail_todo(request: Request, who: Principal) -> Response:
    """邮箱页用：信里要你做的，全部分组（首页只放前几组）。"""
    async with state.pool.acquire() as conn:
        return _json(200, {"groups": await mail.todo_groups(conn, state.sealer, today())})


@api("mail")
async def api_mailbox_outbox(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        return _json(200, await mailbox.outbox(conn, state.sealer))


@api("mail")
async def api_mailbox_compose(request: Request, who: Principal) -> Response:
    """写一封。本人写的带 send=true 就直接发；key（agent、脚本）写的只进发件箱等本人点「发送」。"""
    if who.kind != "owner" and not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "拟稿要 write 作用域"})
    b = await _body(request)
    async with _google_http() as http, state.pool.acquire() as conn:
        # 回信从收到那封信的邮箱发；新写的信用 account 指定的邮箱，没指定用主邮箱
        acct, reply = await mailbox.sender_for(http, conn, state.sealer, account_email=str(b.get("account") or "") or None,
                                               reply_to=str(b["reply_to"]) if b.get("reply_to") else None)
        it = await mailbox.draft(conn, state.sealer, who.actor, to=b.get("to"), cc=b.get("cc"), subject=b.get("subject"), body=b.get("body"),
                                 reply=reply, why=str(b.get("why") or ""), account_email=acct["email"])
        if who.kind == "owner" and b.get("send"):
            it = await mailbox.send(http, conn, state.sealer, it["id"], who.actor)
    await audit(who, "mailbox_send" if it["status"] == "sent" else "mailbox_draft", {"id": it["id"], "to": len(it["to"])}, {"status": it["status"]})
    return _json(201, it)


@api("mail", owner_only=True)
async def api_mailbox_send(request: Request, who: Principal) -> Response:
    """本人点「发送」：发件箱里那封（可以先改收件人、主题、正文）。"""
    b = await _body(request)
    edits = {k: b[k] for k in ("to", "cc", "subject", "body") if k in b}
    oid = request.path_params["outbox_id"]
    async with _google_http() as http, state.pool.acquire() as conn:
        try:
            it = await mailbox.send(http, conn, state.sealer, oid, who.actor, edits)
        except mail.MailError as exc:
            await audit(who, "mailbox_send", {"id": oid}, {"error": str(exc)[:200]}, ok=False)
            raise
    await audit(who, "mailbox_send", {"id": oid, "to": len(it["to"]), "edited": sorted(edits)}, {"status": it["status"]})
    return _json(200, it)


@api("mail")
async def api_mailbox_cancel(request: Request, who: Principal) -> Response:
    oid = request.path_params["outbox_id"]
    async with state.pool.acquire() as conn:
        ok = await mailbox.cancel(conn, oid, who.actor, who.kind == "owner")
    await audit(who, "mailbox_cancel", {"id": oid}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})


# ---------- 年轮待办：在「人生」里标「处理过了」 ----------

@api("sealed", owner_only=True)
async def api_next_draft(request: Request, who: Principal) -> Response:
    note = str((await _body(request)).get("note") or "").strip()
    if not note or len(note) > 1000:
        return _json(400, {"error": "invalid", "detail": "写一句处理了哪些，不超过 1000 字"})
    f = await nexts.find(state.nenrin, request.path_params["fact_id"])
    out = await nexts.draft(await state.brain.config(), f, note, today(), transport=getattr(state, "llm_transport", None))
    await audit(who, "next_draft", {"fact": f["id"]}, {"chars": len(out["remaining"])})
    return _json(200, {"original": f["text"], "version": f["version"], **out})


@api("sealed", owner_only=True)
async def api_next_close(request: Request, who: Principal) -> Response:
    b = await _body(request)
    try:
        version = int(b.get("version"))
    except (TypeError, ValueError):
        return _json(400, {"error": "invalid", "detail": "要带 version"})
    f = await nexts.find(state.nenrin, request.path_params["fact_id"])
    out = await nexts.close(state.nenrin, f, version, today(), remaining=str(b.get("remaining") or ""), done=str(b.get("done") or ""))
    await audit(who, "next_close", {"fact": f["id"], "partial": bool(str(b.get("remaining") or "").strip())}, out)
    return _json(200, out)


# ---------- 钱（CSV 账单导入 & 邮箱扣费同步） ----------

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
        Route("/api/mail", api_mail),
        Route("/api/mailbox", api_mailbox),
        Route("/api/mailbox/messages/{msg_id}", api_mailbox_message),
        Route("/api/mailbox/messages/{msg_id}/{action}", api_mailbox_change, methods=["POST"]),
        Route("/api/mail/info", api_mail_info),
        Route("/api/mail/info/{msg_id}/done", api_mail_info_done, methods=["POST"]),
        Route("/api/mail/info/done", api_mail_info_done, methods=["POST"]),
        Route("/api/mail/todo", api_mail_todo),
        Route("/api/mailbox/outbox", api_mailbox_outbox, methods=["GET"]),
        Route("/api/mailbox/outbox", api_mailbox_compose, methods=["POST"]),
        Route("/api/mailbox/outbox/{outbox_id:int}/send", api_mailbox_send, methods=["POST"]),
        Route("/api/mailbox/outbox/{outbox_id:int}/cancel", api_mailbox_cancel, methods=["POST"]),
        Route("/api/mail/config", api_mail_config, methods=["POST"]),
        Route("/api/mail/sync", api_mail_sync, methods=["POST"]),
        Route("/api/mail/imap", api_mail_imap, methods=["POST"]),
        Route("/api/mail/primary", api_mail_primary, methods=["POST"]),
        Route("/api/mail/accounts/{email}/delete", api_mail_disconnect, methods=["POST"]),
        Route("/api/connect/gmail/start", api_gmail_start),
        Route("/api/connect/gmail/callback", api_gmail_callback),
        Route("/api/connect/gdrive/start", api_gdrive_start),
        Route("/api/connect/gdrive", api_gdrive, methods=["GET", "DELETE"]),
        Route("/api/connect/gphotos/start", api_gphotos_start),
        # GET/DELETE 状态在 gphotos.build_routes 的 /api/connect/gphotos
        Route("/api/subscriptions", api_subscriptions),
        Route("/api/subscriptions/manual", api_subscription_manual, methods=["POST"]),
        Route("/api/subscriptions/mute", api_subscription_mute, methods=["POST"]),
        Route("/api/attention/rules", api_attention_rules),
        Route("/api/attention/rules", api_attention_rule_save, methods=["POST"]),
        Route("/api/attention/rules/{rule_id:int}", api_attention_rule_delete, methods=["DELETE"]),
        Route("/api/nexts/{fact_id:int}/draft", api_next_draft, methods=["POST"]),
        Route("/api/nexts/{fact_id:int}/close", api_next_close, methods=["POST"]),
        Route("/api/finance/import", api_finance_import, methods=["POST"]),
        Route("/api/finance/sync-charges", api_finance_sync_charges, methods=["POST"]),
    ]
