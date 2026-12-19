"""纯邮箱（Gmail / IMAP / 收件箱 / 线索 / 发件箱）的 HTTP 路由（Step 5.5 PR 1 已剥离非邮箱核心路由）。"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote, unquote

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import apns, confirm_cards, google_oauth, mail, mail_drivers, mail_threads, mail_triage, mailbox, streams, viewer
from .auth import Principal
from .http_core import _body, _json, api, audit, state, today

log = logging.getLogger("hakoniwa")

# ---------- 邮箱（Gmail / IMAP 连接与同步） ----------

def _google_http() -> Any:
    return google_oauth.google_http_for_state(state)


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
async def api_mail_account_meta(request: Request, who: Principal) -> Response:
    """设置某个已连邮箱的展示短名（如「早大」「主箱」）与色标键。"""
    b = await _body(request)
    email_addr = request.path_params["email"]
    async with state.pool.acquire() as conn:
        updated = await mail.update_account_meta(
            conn, email_addr,
            display_label=b.get("display_label") if "display_label" in b else None,
            color_tag=b.get("color_tag") if "color_tag" in b else None,
        )
        out = await mail.status(conn, state.sealer, state.settings)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mail_account_meta", {"account": updated["email"]}, {"ok": True})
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


async def handle_gmail_oauth_callback(
    q: Any,
    who: Principal,
    *,
    state: Any,
    google_http: Any,
    audit_fn: Any,
) -> Response:
    """处理 Gmail OAuth 回调（经 google_oauth 回调注册表由公共回调动态派发）。"""
    if q.get("error"):
        if q.get("state"):
            async with state.pool.acquire() as conn:
                await conn.execute("DELETE FROM oauth_states WHERE state = $1 AND provider = $2", q.get("state", ""), mail.PROVIDER)
        return RedirectResponse(f"/#/settings?mail={q.get('error')}", status_code=302)
    try:
        async with google_http() as http, state.pool.acquire() as conn:
            email = await mail.finish(conn, state.sealer, state.settings, http, q.get("code", ""), q.get("state", ""), who.actor)
    except mail.MailError as exc:
        await audit_fn(who, "gmail_connect", {}, {"error": str(exc)}, ok=False)
        return RedirectResponse(f"/#/settings?mail_error={quote(str(exc))}", status_code=302)
    await audit_fn(who, "gmail_connect", {"account": email}, {"ok": True})
    if state.brain.spawn:
        state.brain.spawn(_mail_now)  # 连上就先同步一次
    return RedirectResponse("/#/settings?mail=ok", status_code=302)


def register_oauth_callback() -> None:
    google_oauth.register_callback_handler(
        mail.PROVIDER,
        is_ours_fn=mail.is_ours,
        handle_callback_fn=handle_gmail_oauth_callback,
    )


def unregister_oauth_callback() -> None:
    google_oauth.unregister_callback_handler(mail.PROVIDER)


register_oauth_callback()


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
    is_space = q.get("space") == "1"
    aggregate = view == "aggregate" or want_account.lower() in ("all", "聚合") or (view == "" and want_account == "" and is_space)
    # M2 单一真源：新空间（space=1）无论聚合还是切单邮箱，统一读本地 mail_messages + mail_info，不再分裂到 mailbox_list_cache
    use_local = aggregate or (is_space and want_account != "")
    async with _google_http() as http, state.pool.acquire() as conn:
        accts = await mailbox.accounts(conn)   # 连着的所有邮箱（Gmail、QQ、iCloud……）
        if not accts:
            return _json(200, {"account": None, "accounts": [], "messages": [], "next_page": None, "view": "aggregate", "filter": filt})
        query = (q.get("q") or "").strip()
        if use_local:
            scope_acct = None if (aggregate or want_account.lower() in ("", "all", "聚合")) else want_account
            acct_meta = None
            if scope_acct is not None:
                acct_row = await mailbox.find_account(conn, scope_acct)
                scope_acct = acct_row["email"]
                acct_meta = next((a for a in accts if a["email"] == scope_acct), None)
            refreshed = None
            if fresh and viewer.writes_allowed():
                refreshed = await mailbox.receive_now(state.pool, state.sealer, getattr(state, "google_transport", None), account_email=scope_acct)
                if refreshed["new"] and state.brain.spawn:
                    state.brain.spawn(_mail_now)   # 新信的信息接着抽，不等下一轮定时
                accts = await mailbox.accounts(conn)
                if scope_acct is not None:
                    acct_meta = next((a for a in accts if a["email"] == scope_acct), acct_meta)
            effective_filt = filt if scope_acct is None else (q.get("filter") or "all").strip().lower()
            got = await mailbox.aggregate_inbox(
                conn, state.sealer, filt=effective_filt,
                account=scope_acct,
                limit=int(q.get("limit") or mailbox.AGGREGATE_LIMIT), q=query)
            primary = accts[0]
            if scope_acct is None:
                head: dict[str, Any] = {
                    "account": "all", "kind": "aggregate", "accounts": accts,
                    "can_send": any(a.get("can_send") for a in accts),
                    "needs_reauth": any(a.get("needs_reauth") for a in accts),
                    "view": "aggregate", "filter": got.get("filter", effective_filt),
                    "primary": primary["email"],
                    "sync": await mailbox.sync_state(conn, refresh=refreshed),
                }
            else:
                head = {
                    "account": scope_acct, "kind": (acct_meta or {}).get("kind", "gmail"), "accounts": accts,
                    "can_send": bool((acct_meta or {}).get("can_send")),
                    "needs_reauth": bool((acct_meta or {}).get("needs_reauth")),
                    "view": "account", "filter": got.get("filter", effective_filt),
                    "primary": primary["email"],
                    "sync": await mailbox.sync_state(conn, refresh=refreshed),
                }
                got = {**got, "view": "account"}
            if refreshed is not None:
                head["refresh"] = refreshed
            await audit(who, "mailbox_search", {"view": head["view"], "filter": head["filter"], "fresh": fresh, "q": bool(query)},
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
    """看原信：本地加密原文优先，历史上清空的旧信按所属邮箱（任意 Gmail、QQ、雅虎等 IMAP）回源并补存。支持 ?show_images=1 按需走代理显示远程图。"""
    show_images = request.query_params.get("show_images") in ("1", "true", "yes")
    async with _google_http() as http, state.pool.acquire() as conn:
        msg = await mailbox.read_for_user(
            http, conn, state.sealer, request.path_params["msg_id"],
            request.query_params.get("account") or None,
            show_images=show_images,
        )
    await audit(who, "mailbox_read", {"id": msg["id"]}, {"ok": True, "source": msg.get("source")})
    return _json(200, msg)


@api("mail")
async def api_mailbox_attachment(request: Request, who: Principal) -> Response:
    """按需流式下载/预览邮件附件。"""
    msg_id = request.path_params["msg_id"]
    part_id = request.path_params["part_id"]
    inline = request.query_params.get("inline") in ("1", "true", "yes")
    async with _google_http() as http, state.pool.acquire() as conn:
        raw, mime, fname = await mailbox.fetch_attachment(
            http, conn, state.sealer, msg_id, part_id,
            account_email=request.query_params.get("account") or None,
        )
    safe_inline = inline and (mime.startswith("image/") or mime == "application/pdf") and mime != "image/svg+xml"
    disp = "inline" if safe_inline else "attachment"
    safe_name = fname.replace('"', "").replace("\r", "").replace("\n", "") or "attachment"
    headers = {
        "Content-Disposition": f"{disp}; filename*=UTF-8''{quote(safe_name)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    return Response(raw, media_type=mime if safe_inline else "application/octet-stream", headers=headers)


@api("mail")
async def api_mailbox_cid(request: Request, who: Principal) -> Response:
    """安全输出邮件内嵌 cid: 图片（如电子票/快递二维码）。"""
    msg_id = request.path_params["msg_id"]
    cid = request.path_params["cid"]
    async with _google_http() as http, state.pool.acquire() as conn:
        raw, mime, _ = await mailbox.fetch_attachment(
            http, conn, state.sealer, msg_id, "", cid=cid,
            account_email=request.query_params.get("account") or None,
        )
    if not mime.startswith("image/") or mime == "image/svg+xml":
        return _json(400, {"error": "invalid", "detail": "非安全位图内嵌资源"})
    return Response(raw, media_type=mime, headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    })


@api("mail", owner_only=True)
async def api_mailbox_img_proxy(request: Request, who: Principal) -> Response:
    """服务端签名图片代理：剥离用户 IP / Referer / Cookie，强校验 HMAC 签名与 SSRF 防护。"""
    url = str(request.query_params.get("url") or "").strip()
    sig = str(request.query_params.get("sig") or "").strip()
    if not mail_drivers.verify_img_sig(state.sealer, url, sig):
        return _json(403, {"error": "forbidden", "detail": "图片代理签名无效"})
    raw, mime = await mail_drivers.fetch_proxied_image(url, transport=getattr(state, "img_proxy_transport", None))
    return Response(raw, media_type=mime, headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    })


@api("mail", owner_only=True)
async def api_mailbox_image_trust(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        if request.method == "GET":
            return _json(200, {"senders": await mail_drivers.list_trusted_image_senders(conn)})
        b = await _body(request)
        sender = str(b.get("sender") or request.query_params.get("sender") or "").strip()
        if request.method == "DELETE":
            ok = await mail_drivers.untrust_image_sender(conn, sender)
            await audit(who, "mail_image_untrust", {"sender": sender}, {"ok": ok})
            return _json(200, {"ok": ok, "senders": await mail_drivers.list_trusted_image_senders(conn)})
        saved = await mail_drivers.trust_image_sender(conn, sender, who.actor)
        await audit(who, "mail_image_trust", {"sender": saved}, {"ok": True})
        return _json(200, {"ok": True, "sender": saved, "senders": await mail_drivers.list_trusted_image_senders(conn)})


@api("mail", owner_only=True)
async def api_mailbox_mute_sender(request: Request, who: Principal) -> Response:
    """一键静音发件人/邮件列表（写 attention_rules），可选归档同源收件并触发 RFC 8058 一键退订。"""
    msg_id = request.path_params["msg_id"]
    b = await _body(request)
    archive_existing = bool(b.get("archive_existing", True))
    unsubscribe = bool(b.get("unsubscribe", False))
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mail_drivers.mute_sender_rule(
            conn, state.sealer, msg_id,
            archive_existing=archive_existing,
            unsubscribe=unsubscribe,
            transport=getattr(state, "unsubscribe_transport", None),
        )
        # 顺手把当前这封在远端 Gmail/IMAP 也归档（远端异常不影响静音规则落库）
        if archive_existing:
            try:
                acct = await mailbox.find_account(conn, out["account"])
                if mailbox.can_modify(acct):
                    await mailbox.change(http, conn, state.sealer, msg_id, "archive", out["account"])
            except mail.MailError:
                pass
        await mail_threads.sync_threads(conn, account=out["account"])
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_mute_sender", {"id": msg_id, "unsubscribe": unsubscribe}, {"archived": out["archived_count"], "unsubscribed": out["unsubscribed"]})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_change(request: Request, who: Principal) -> Response:
    """收拾一封信：归档 / 删除（进 Gmail 废纸篓，可恢复）/ 标成未读，以及撤销（unarchive / untrash / read）。同时改 Gmail/IMAP 并刷新会话表。"""
    action = request.path_params["action"]
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mailbox.change(http, conn, state.sealer, request.path_params["msg_id"], action, request.query_params.get("account") or None)
        await mail_threads.refresh_for_message(conn, out["id"])
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_change", {"id": out["id"], "action": action}, {"box": out.get("box")})
    return _json(200, out)


@api("mail")
async def api_mailbox_threads(request: Request, who: Principal) -> Response:
    """会话聚合与智能分流视图（v3）：支持 todo/focus/unread/waiting/snoozed/bundle/finance/school/archived_noise/all，
    支持 unread_only/has_attachment/domain/grouped/offset 分页与跨全历史盲索引搜索。"""
    q = request.query_params
    tab = (q.get("tab") or "todo").strip().lower()
    fresh = q.get("fresh") in ("1", "true", "yes")
    want_account = (q.get("account") or "all").strip()
    query = (q.get("q") or "").strip()
    unread_only = q.get("unread_only") in ("1", "true", "yes")
    has_attachment = q.get("has_attachment") in ("1", "true", "yes")
    domain = (q.get("domain") or "").strip().lower()
    grouped = q.get("grouped") in ("1", "true", "yes")
    try:
        limit = int(q.get("limit") or mail_threads.THREAD_LIMIT)
    except (TypeError, ValueError):
        limit = mail_threads.THREAD_LIMIT
    try:
        offset = int(q.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    async with state.pool.acquire() as conn:
        accts = await mailbox.accounts(conn)
        if not accts:
            return _json(200, {
                "account": None, "accounts": [], "held_action_done": None, "threads": [], "messages": [], "clusters": [],
                "counts": {
                    "todo": 0, "focus": 0, "unread": 0, "waiting": 0, "snoozed": 0,
                    "bundle": 0, "bundle_platforms": 0, "finance": 0, "school": 0,
                    "archived_noise": 0, "sent": 0, "spam": 0, "trash": 0, "all": 0, "pending_outbox": 0, "shield_rules": 0,
                },
                "per_account_unread": {}, "has_more": False,
                "tab": tab, "view": "aggregate", "can_send": False, "needs_reauth": False,
            })
        scope_acct: str | None = None
        acct_meta = None
        if want_account and want_account.lower() not in ("all", "聚合"):
            acct_row = await mailbox.find_account(conn, want_account)
            scope_acct = acct_row["email"]
            acct_meta = next((a for a in accts if a["email"] == scope_acct), None)
        refreshed = None
        if fresh and viewer.writes_allowed():
            refreshed = await mailbox.receive_now(state.pool, state.sealer, getattr(state, "google_transport", None), account_email=scope_acct)
            if refreshed["new"] and state.brain.spawn:
                state.brain.spawn(_mail_now)
            accts = await mailbox.accounts(conn)
            if scope_acct is not None:
                acct_meta = next((a for a in accts if a["email"] == scope_acct), acct_meta)
        got = await mail_threads.list_threads(
            conn, state.sealer,
            tab=tab, account=scope_acct, q=query, limit=limit, offset=offset,
            unread_only=unread_only, has_attachment=has_attachment, domain=domain, grouped=grouped,
        )
        # 保留原信/快回时，只核对该账号该会话的这一封；列表缺项或无可见记录都不是已办。
        held = request.headers.get("x-hakoniwa-held-action", "").split("|")
        held_done = None
        if len(held) == 3 and all(held) and (scope_acct is None or scope_acct == unquote(held[1])):
            held_mid, held_account, held_thread = map(unquote, held)
            held_done = await conn.fetchval(
                """SELECT i.done_at IS NOT NULL
                   FROM mail_messages m JOIN mail_accounts a ON a.email = m.account
                   JOIN mail_info i ON i.message_id = m.id AND i.account = m.account
                   WHERE m.id = $1 AND m.account = $2 AND COALESCE(NULLIF(m.thread_id, ''), m.id) = $3
                     AND m.box = 'inbox' AND i.needs_action""", held_mid, held_account, held_thread)
        per_unread = got.get("per_account_unread") or {}
        for a in accts:
            a["unread_count"] = int(per_unread.get(a["email"], 0))
        primary = accts[0]
        head: dict[str, Any] = {
            "account": scope_acct or "all",
            "held_action_done": held_done,
            "kind": (acct_meta or {}).get("kind", "aggregate") if scope_acct else "aggregate",
            "view": "account" if scope_acct else "aggregate",
            "accounts": accts,
            "primary": primary["email"],
            "can_send": bool((acct_meta or {}).get("can_send")) if scope_acct else any(a.get("can_send") for a in accts),
            "needs_reauth": bool((acct_meta or {}).get("needs_reauth")) if scope_acct else any(a.get("needs_reauth") for a in accts),
            "sync": await mailbox.sync_state(conn, refresh=refreshed),
        }
        if refreshed is not None:
            head["refresh"] = refreshed
    await audit(who, "mailbox_threads", {"tab": tab, "account": scope_acct or "all", "fresh": fresh, "q": bool(query)}, {"n": len(got["threads"])})
    return _json(200, head | got)


@api("mail", owner_only=True)
async def api_mailbox_threads_batch(request: Request, who: Principal) -> Response:
    """批量操作最多 50 条会话（archive/trash/read/unread/snooze/to_focus/to_bundle/to_archive）。"""
    b = await _body(request)
    items = b.get("items") or b.get("thread_keys") or []
    action = str(b.get("action") or "").strip().lower()
    if not isinstance(items, list) or not items:
        return _json(400, {"error": "invalid", "detail": "请至少选中一条会话"})
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mail_threads.batch_thread_action(
            http, conn, state.sealer, items, action,
            preset=str(b.get("preset") or ""),
            until=str(b.get("until") or ""),
        )
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_threads_batch", {"action": action, "n": len(items)}, {"succeeded": out["succeeded"]})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_mark_all_read(request: Request, who: Principal) -> Response:
    """一键将指定视图/账号/平台簇下的全部未读邮件标为已读，并批量同步回 Gmail / IMAP。"""
    b = await _body(request)
    tab = str(b.get("tab") or "all").strip().lower()
    account = str(b.get("account") or "").strip() or None
    domain = str(b.get("domain") or "").strip().lower()
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mail_threads.mark_all_read(http, conn, state.sealer, tab=tab, account=account, domain=domain)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_mark_all_read", {"tab": tab, "account": account or "all", "domain": domain}, {"messages": out["affected_messages"]})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_sender_routes(request: Request, who: Principal) -> Response:
    """发件人/域名分流门卫规则列表与保存（读过一次即帮你筛，实时应用到存量与未来收信）。"""
    async with state.pool.acquire() as conn:
        if request.method == "GET":
            return _json(200, {"routes": await mail_triage.list_sender_routes(conn)})
        b = await _body(request)
        apply_existing = bool(b.get("apply_existing", True))
        out = await mail_threads.apply_sender_route(conn, state.sealer, b, apply_existing=apply_existing)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_sender_route", {"match": out["rule"]["match_value"], "route": out["rule"]["route"]}, {"affected": out["affected"]})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_sender_route_delete(request: Request, who: Principal) -> Response:
    """撤销一条发件人分流规则并立即重算其历史会话归属。"""
    rid = int(request.path_params["route_id"])
    async with state.pool.acquire() as conn:
        out = await mail_threads.remove_sender_route(conn, rid, sealer=state.sealer)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_sender_route_delete", {"id": rid}, {"ok": True})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_bundle_action(request: Request, who: Principal) -> Response:
    """对「自动聚合」里的整个平台簇执行一键操作（全部已读 / 全部归类存档 / 智能筛留要紧 / 移回值得看）。"""
    b = await _body(request)
    domain = str(b.get("domain") or "").strip().lower()
    action = str(b.get("action") or "").strip().lower()
    allow_urgent = bool(b.get("allow_urgent", False))
    account = str(b.get("account") or "").strip() or None
    if account and account.lower() in ("all", "聚合"):
        account = None
    if action == "read_all":
        async with _google_http() as http, state.pool.acquire() as conn:
            out = await mail_threads.bundle_action(
                conn, state.sealer, domain, action, allow_urgent=allow_urgent, http=http, account=account,
            )
    else:
        async with state.pool.acquire() as conn:
            out = await mail_threads.bundle_action(
                conn, state.sealer, domain, action, allow_urgent=allow_urgent, account=account,
            )
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_bundle_action", {"domain": domain, "action": action, "account": account}, {"ok": True})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_triage_sweep(request: Request, who: Principal) -> Response:
    """一键智能筛查预览与执行（整理高频自动平台 / 收起已读低价值自动通知）。"""
    b = await _body(request)
    mode = str(b.get("mode") or "read_noise").strip().lower()
    dry_run = bool(b.get("dry_run", True))
    async with state.pool.acquire() as conn:
        out = await mail_threads.triage_sweep(conn, state.sealer, mode=mode, dry_run=dry_run)
    if not dry_run:
        streams.publish_space_event("resource_changed", {"collection": "mail"})
        await audit(who, "mailbox_triage_sweep", {"mode": mode}, {"ok": True})
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_shield(request: Request, who: Principal) -> Response:
    """邮局内「护盾」总览：分流规则、注意力规则、信任发件人图片白名单与实时统计。"""
    async with state.pool.acquire() as conn:
        out = await mail_threads.shield_overview(conn)
    return _json(200, out)


@api("mail")
async def api_mailbox_thread_detail(request: Request, who: Principal) -> Response:
    """读取整条邮件会话时间线（含收信与本地发件箱已发/待发回复）。"""
    tk = request.path_params["thread_key"]
    show_images = request.query_params.get("show_images") in ("1", "true", "yes")
    acct = request.query_params.get("account") or None
    target_msg_id = (request.query_params.get("message_id") or "").strip() or None
    async with _google_http() as http, state.pool.acquire() as conn:
        detail = await mail_threads.get_thread_detail(
            http, conn, state.sealer, tk,
            account=acct, target_msg_id=target_msg_id, show_images=show_images,
        )
    await audit(who, "mailbox_thread_read", {"thread_key": detail["thread"]["thread_key"]}, {"n": len(detail["messages"])})
    return _json(200, detail)


@api("mail", owner_only=True)
async def api_mailbox_thread_action(request: Request, who: Principal) -> Response:
    """整条会话快捷动作：archive/unarchive/trash/untrash/read/unread/snooze/unsnooze/wait_reply/clear_wait。"""
    tk = request.path_params["thread_key"]
    action = request.path_params["action"]
    b = await _body(request)
    acct = str(b.get("account") or request.query_params.get("account") or "").strip() or None
    try:
        days = int(b.get("days") or 3)
    except (TypeError, ValueError):
        days = 3
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mail_threads.thread_action(
            http, conn, state.sealer, tk, action,
            account=acct,
            preset=str(b.get("preset") or ""),
            until=str(b.get("until") or ""),
            days=days,
        )
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_thread_action", {"thread_key": out["thread_key"], "action": action}, {"ok": True})
    return _json(200, out)


@api("mail")
async def api_mail_info(request: Request, who: Principal) -> Response:
    """从信里抽出来的信息（所有连上的 Gmail）。"""
    q = request.query_params
    async with state.pool.acquire() as conn:
        items = await mail.info(
            conn, state.sealer, int(q.get("days") or 14), q.get("kind") or None,
            q.get("important") == "1", q.get("todo") == "1", int(q.get("limit") or 60),
            include_suppressed=q.get("include_suppressed") in ("1", "true"),
        )
    return _json(200, {"items": items})


@api("mail")
async def api_mail_info_done(request: Request, who: Principal) -> Response:
    """标成处理了：路径里一封，或者 body 里 ids 一组（「都处理了」）。"""
    ids = request.path_params.get("msg_id")
    if not ids:
        body = await _body(request)
        raw_ids = body.get("ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return _json(400, {"error": "invalid_ids", "detail": "请选择要处理的来信。"})
        # 旧阅读页的单封按钮会提交整串编号。哪怕只剩一封未办，也可能不是点选的那封。
        if len(raw_ids) > 1 and body.get("scope") != "group":
            return _json(409, {
                "error": "mail_scope_required",
                "detail": "旧版页面没说明要处理哪几封。这次没有标记任何邮件，请刷新网页版后重新选择。",
            })
        ids = [str(i) for i in raw_ids]
    targets = [ids] if isinstance(ids, str) else list(dict.fromkeys(ids))
    if len(targets) > 500:  # mail.info_done 的单次上限，不能静默截断后声称整组已办。
        return _json(400, {"error": "invalid_ids", "detail": "一次最多处理 500 封。"})
    async with state.pool.acquire() as conn:
        # 只锁点选时的原集合。别处已办、已不再需要处理或不存在，均不能冒充本次改动。
        async with conn.transaction():
            rows = await conn.fetch(
                """SELECT message_id, done_at FROM mail_info
                   WHERE message_id = ANY($1::text[]) AND needs_action
                   ORDER BY message_id FOR UPDATE""", targets)
            pending = [r["message_id"] for r in rows if r["done_at"] is None]
            already = len(rows) - len(pending)
            unavailable = len(targets) - len(rows)
            n = await mail.info_done(conn, pending) if pending else 0
        if n:
            await mail_threads.sync_threads(conn)
            rem = 0
            try:
                d = today()
                rem = int(await confirm_cards.decision_open_count(conn, d) or 0)
                rem += int(await conn.fetchval(
                    """SELECT count(*) FROM (
                         SELECT 1 FROM mail_info WHERE needs_action AND done_at IS NULL
                           AND CASE WHEN due IS NOT NULL THEN due BETWEEN $1::date - 3 AND $1::date + $2::int
                                    ELSE received_at >= $1::date - $3::int END
                         GROUP BY sender_domain, kind, CASE WHEN order_ref LIKE 'jmty:%' THEN order_ref ELSE '' END
                       ) g""",
                    d, mail.HOME_AHEAD, mail.HOME_DAYS,
                ) or 0)
            except Exception:  # noqa: BLE001
                pass
            tag_id = ids if isinstance(ids, str) else (ids[0] if ids else "batch")
            await apns.enqueue_decide_sync(conn, rem, tag=f"mail-done-{str(tag_id)[:24]}")
    if n:
        streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mail_info_done", {"n": len(ids) if isinstance(ids, list) else 1}, {"done": n})
    detail = f"本次标记 {n} 封"
    if already:
        detail += f"，另有 {already} 封此前已处理"
    if unavailable:
        detail += f"，{unavailable} 封不再是待办或未找到，未标记"
    receipt = {"ok": bool(n), "done": n, "already_done": already, "unavailable": unavailable, "detail": detail}
    if not n:  # 保留旧客户端 0 改动非成功语义。
        return _json(404, {**receipt, "error": "mail_no_change"})
    return _json(200, receipt)


@api("mail")
async def api_mail_todo(request: Request, who: Principal) -> Response:
    """邮箱页用：信里要你做的，全部分组（首页只放前几组）。"""
    async with state.pool.acquire() as conn:
        return _json(200, {"groups": await mail.todo_groups(conn, state.sealer, today())})


@api("mail")
async def api_mailbox_outbox(request: Request, who: Principal) -> Response:
    async with _google_http() as http, state.pool.acquire() as conn:
        await mailbox.flush_due_queued(http, conn, state.sealer)
        return _json(200, await mailbox.outbox(conn, state.sealer))


@api("mail")
async def api_mailbox_compose(request: Request, who: Principal) -> Response:
    """写一封。本人写的带 send=true 且 undo_seconds>0 进 10s 撤回队列；undo_seconds=0 直接发；key 写的只进 pending。"""
    if who.kind != "owner" and not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "拟稿要 write 作用域"})
    b = await _body(request)
    async with _google_http() as http, state.pool.acquire() as conn:
        # 回信从收到那封信的邮箱发；新写的信用 account 指定的邮箱，没指定用主邮箱
        acct, reply = await mailbox.sender_for(http, conn, state.sealer, account_email=str(b.get("account") or "") or None,
                                               reply_to=str(b["reply_to"]) if b.get("reply_to") else None)
        oid_raw = b.get("outbox_id")
        oid_int = int(oid_raw) if oid_raw not in (None, "") else None
        if who.kind == "owner" and b.get("send") and oid_int is not None:
            edits = {k: b[k] for k in ("to", "cc", "bcc", "subject", "body", "attachments") if k in b}
            edits["account"] = acct["email"]
            undo_secs = int(b.get("undo_seconds") or 0)
            if undo_secs > 0:
                it = await mailbox.queue_send(conn, state.sealer, oid_int, who.actor, undo_seconds=undo_secs, edits=edits)
            else:
                it = await mailbox.send(http, conn, state.sealer, oid_int, who.actor, edits)
            if b.get("wait_reply_days"):
                try:
                    w_days = max(1, min(int(b.get("wait_reply_days")), 60))
                except (TypeError, ValueError):
                    w_days = 3
                tk = mail_threads.thread_key_for(it.get("reply_to") or f"outbox:{it['id']}", it.get("thread_id") or "")
                await mail_threads.mark_waiting_reply(conn, it["account"], tk, days=w_days)
        else:
            want_status = "draft" if (who.kind == "owner" and b.get("draft_only")) else "pending"
            it = await mailbox.draft(
                conn, state.sealer, who.actor,
                to=b.get("to"), cc=b.get("cc"), bcc=b.get("bcc"),
                subject=b.get("subject"), body=b.get("body"),
                attachments=b.get("attachments") if isinstance(b.get("attachments"), list) else None,
                reply=reply, why=str(b.get("why") or ""), account_email=acct["email"],
                status=want_status, outbox_id=oid_int,
            )
            if who.kind == "owner" and b.get("send"):
                undo_secs = int(b.get("undo_seconds") or 0)
                if undo_secs > 0:
                    it = await mailbox.queue_send(conn, state.sealer, it["id"], who.actor, undo_seconds=undo_secs)
                else:
                    it = await mailbox.send(http, conn, state.sealer, it["id"], who.actor)
                if b.get("wait_reply_days"):
                    try:
                        w_days = max(1, min(int(b.get("wait_reply_days")), 60))
                    except (TypeError, ValueError):
                        w_days = 3
                    tk = mail_threads.thread_key_for(it.get("reply_to") or f"outbox:{it['id']}", it.get("thread_id") or "")
                    await mail_threads.mark_waiting_reply(conn, it["account"], tk, days=w_days)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_send" if it["status"] in ("sent", "queued") else "mailbox_draft", {"id": it["id"], "to": len(it["to"])}, {"status": it["status"]})
    return _json(201, it)


@api("mail", owner_only=True)
async def api_mailbox_draft_save(request: Request, who: Principal) -> Response:
    """本人自动保存/更新草稿（刷新不丢，OM-3）；若草稿已离开 draft 返回 409 防重插。"""
    b = await _body(request)
    async with _google_http() as http, state.pool.acquire() as conn:
        acct, reply = await mailbox.sender_for(http, conn, state.sealer, account_email=str(b.get("account") or "") or None,
                                               reply_to=str(b["reply_to"]) if b.get("reply_to") else None)
        oid_raw = b.get("outbox_id")
        oid_int = int(oid_raw) if oid_raw not in (None, "") else None
        target_status = "pending" if (bool(b.get("preserve_pending")) and oid_int is not None) else "draft"
        try:
            it = await mailbox.draft(
                conn, state.sealer, who.actor,
                to=b.get("to"), cc=b.get("cc"), bcc=b.get("bcc"),
                subject=b.get("subject"), body=b.get("body"),
                attachments=b.get("attachments") if isinstance(b.get("attachments"), list) else None,
                reply=reply, account_email=acct["email"], status=target_status, outbox_id=oid_int,
            )
        except mailbox.DraftConflictError as exc:
            return _json(409, {"error": "conflict", "detail": str(exc)})
    return _json(200, it)


@api("mail", owner_only=True)
async def api_mailbox_get_outbox_attachment(request: Request, who: Principal) -> Response:
    """下载/预览发件箱或草稿中的加密附件。"""
    blob_key = request.path_params["blob_key"]
    inline = request.query_params.get("inline") in ("1", "true", "yes")
    async with state.pool.acquire() as conn:
        raw, mime, fname = await mailbox.fetch_outbox_attachment(conn, state.sealer, blob_key)
    safe_inline = inline and (mime.startswith("image/") or mime == "application/pdf") and mime != "image/svg+xml"
    disp = "inline" if safe_inline else "attachment"
    safe_name = fname.replace('"', "").replace("\r", "").replace("\n", "") or "attachment"
    headers = {
        "Content-Disposition": f"{disp}; filename*=UTF-8''{quote(safe_name)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    return Response(raw, media_type=mime if safe_inline else "application/octet-stream", headers=headers)


@api("mail", owner_only=True)
async def api_mailbox_upload_attachment(request: Request, who: Principal) -> Response:
    """上传加密发件附件到 blobstore（流式限 15MB，拒绝超大包撑爆内存）。"""
    cl_raw = request.headers.get("content-length")
    if cl_raw and cl_raw.isdigit() and int(cl_raw) > mailbox.MAX_ATT_BYTES + 1024 * 1024:
        return _json(413, {"error": "too_large", "detail": "单个附件不能超过 15 MB"})
    form = await request.form()
    up = form.get("file")
    if up is None or not hasattr(up, "read"):
        return _json(400, {"error": "invalid", "detail": "请选择要上传的附件"})
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await up.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > mailbox.MAX_ATT_BYTES:
            return _json(413, {"error": "too_large", "detail": "单个附件不能超过 15 MB"})
        chunks.append(chunk)
    meta = await mailbox.upload_attachment(
        b"".join(chunks),
        filename=str(getattr(up, "filename", "") or "attachment"),
        mime=str(getattr(up, "content_type", "") or "application/octet-stream"),
        sealer=state.sealer,
    )
    await audit(who, "mailbox_attachment_upload", {"filename": meta["filename"], "size": meta["size"]}, {"ok": True})
    return _json(201, meta)


@api("mail", owner_only=True)
async def api_mailbox_copy_attachment_from_msg(request: Request, who: Principal) -> Response:
    """转发时把原信附件复制到发件箱加密存储，返回发件附件元数据。"""
    b = await _body(request)
    mid = str(b.get("msg_id") or "").strip()
    part_id = str(b.get("part_id") or "").strip()
    account = str(b.get("account") or "").strip() or None
    if not mid or not part_id:
        return _json(400, {"error": "invalid", "detail": "缺少 msg_id 或 part_id"})
    async with _google_http() as http, state.pool.acquire() as conn:
        meta = await mailbox.copy_message_attachment_to_outbox(
            http, conn, state.sealer, mid, part_id, account_email=account,
        )
    return _json(201, meta)


@api("mail", owner_only=True)
async def api_mailbox_send(request: Request, who: Principal) -> Response:
    """本人点「发送」：发件箱/草稿/撤回队列那封；undo_seconds>0 进撤回窗口，否则立刻发出。"""
    b = await _body(request)
    edits = {k: b[k] for k in ("to", "cc", "bcc", "subject", "body", "account", "attachments") if k in b}
    oid = request.path_params["outbox_id"]
    undo_secs = int(b.get("undo_seconds") or 0)
    async with _google_http() as http, state.pool.acquire() as conn:
        try:
            if undo_secs > 0:
                it = await mailbox.queue_send(conn, state.sealer, oid, who.actor, undo_seconds=undo_secs, edits=edits)
            else:
                it = await mailbox.send(http, conn, state.sealer, oid, who.actor, edits)
        except mail.MailError as exc:
            await audit(who, "mailbox_send", {"id": oid}, {"error": str(exc)[:200]}, ok=False)
            raise
        if b.get("wait_reply_days"):
            try:
                w_days = max(1, min(int(b.get("wait_reply_days")), 60))
            except (TypeError, ValueError):
                w_days = 3
            tk = mail_threads.thread_key_for(it.get("reply_to") or f"outbox:{it['id']}", it.get("thread_id") or "")
            await mail_threads.mark_waiting_reply(conn, it["account"], tk, days=w_days)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_send", {"id": oid, "to": len(it["to"]), "edited": sorted(edits)}, {"status": it["status"]})
    return _json(200, it)


@api("mail", owner_only=True)
async def api_mailbox_undo_send(request: Request, who: Principal) -> Response:
    """10 秒后悔药：撤销尚未发出的 queued 邮件并退回草稿。"""
    oid = request.path_params["outbox_id"]
    async with state.pool.acquire() as conn:
        it = await mailbox.undo_send(conn, state.sealer, oid, who.actor)
    streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_undo_send", {"id": oid}, {"status": it["status"]})
    return _json(200, it)


@api("mail", owner_only=True)
async def api_mailbox_flush_queued(request: Request, who: Principal) -> Response:
    """投递已到期的 queued 邮件（支持传 outbox_id 精准投递单封，不误发同队列其他信）。"""
    oid: int | None = None
    try:
        b = await _body(request)
        if isinstance(b, dict) and b.get("outbox_id") not in (None, ""):
            oid = int(b["outbox_id"])
    except Exception:  # noqa: BLE001
        oid = None
    async with _google_http() as http, state.pool.acquire() as conn:
        sent_list = await mailbox.flush_due_queued(http, conn, state.sealer, outbox_id=oid)
    if sent_list:
        streams.publish_space_event("resource_changed", {"collection": "mail"})
    return _json(200, {"sent": sent_list, "count": len(sent_list)})


@api("mail")
async def api_mailbox_contacts(request: Request, who: Principal) -> Response:
    q = str(request.query_params.get("q") or "")
    try:
        lim = int(request.query_params.get("limit") or 12)
    except ValueError:
        lim = 12
    # people 表是封存数据：仅 owner 或带 sealed 权限的钥匙可联想人脉
    include_people = who.kind == "owner" or who.can("sealed")
    async with state.pool.acquire() as conn:
        items = await mailbox.suggest_contacts(conn, state.sealer, q=q, limit=lim, include_people=include_people)
    return _json(200, {"items": items})


@api("mail")
async def api_mailbox_remote_search(request: Request, who: Principal) -> Response:
    q = str(request.query_params.get("q") or "").strip()
    account = str(request.query_params.get("account") or "").strip() or None
    try:
        lim = int(request.query_params.get("limit") or 20)
    except ValueError:
        lim = 20
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mailbox.remote_search(http, conn, state.sealer, q, account_email=account, limit=lim)
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_translate(request: Request, who: Principal) -> Response:
    b = await _body(request)
    mid = request.path_params["msg_id"]
    target = str(b.get("target_lang") or "zh-CN")
    account = str(b.get("account") or "").strip() or None
    async with state.pool.acquire() as conn:
        out = await mailbox.translate_message(
            conn, state.sealer, mid, target_lang=target, account_email=account,
            transport=getattr(state, "llm_transport", None),
        )
    return _json(200, out)


@api("mail", owner_only=True)
async def api_mailbox_ics_rsvp(request: Request, who: Principal) -> Response:
    b = await _body(request)
    mid = request.path_params["msg_id"]
    status = str(b.get("status") or "accept")
    account = str(b.get("account") or "").strip() or None
    send_reply = bool(b.get("send_reply", True))
    async with _google_http() as http, state.pool.acquire() as conn:
        out = await mailbox.respond_ics(
            http, conn, state.sealer, mid, status,
            account_email=account, send_reply=send_reply, actor=who.actor,
        )
    streams.publish_space_event("resource_changed", {"collection": "calendar"})
    await audit(who, "mailbox_ics_rsvp", {"msg_id": mid, "status": status}, {"ok": True, "replied": out.get("replied")})
    return _json(200, out)


@api("mail")
async def api_mailbox_cancel(request: Request, who: Principal) -> Response:
    oid = request.path_params["outbox_id"]
    async with state.pool.acquire() as conn:
        ok = await mailbox.cancel(conn, oid, who.actor, who.kind == "owner", sealer=state.sealer)
    if ok:
        streams.publish_space_event("resource_changed", {"collection": "mail"})
    await audit(who, "mailbox_cancel", {"id": oid}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})


def routes() -> list[Route]:
    return [
        Route("/api/mail", api_mail),
        Route("/api/mailbox", api_mailbox),
        Route("/api/mailbox/threads", api_mailbox_threads),
        Route("/api/mailbox/threads/batch", api_mailbox_threads_batch, methods=["POST"]),
        Route("/api/mailbox/threads/mark-all-read", api_mailbox_mark_all_read, methods=["POST"]),
        Route("/api/mailbox/threads/{thread_key:path}/{action}", api_mailbox_thread_action, methods=["POST"]),
        Route("/api/mailbox/threads/{thread_key:path}", api_mailbox_thread_detail),
        Route("/api/mailbox/sender-routes", api_mailbox_sender_routes, methods=["GET", "POST"]),
        Route("/api/mailbox/sender-routes/{route_id:int}", api_mailbox_sender_route_delete, methods=["DELETE"]),
        Route("/api/mailbox/bundles/action", api_mailbox_bundle_action, methods=["POST"]),
        Route("/api/mailbox/triage-sweep", api_mailbox_triage_sweep, methods=["POST"]),
        Route("/api/mailbox/shield", api_mailbox_shield),
        Route("/api/mailbox/img-proxy", api_mailbox_img_proxy),
        Route("/api/mailbox/image-trust", api_mailbox_image_trust, methods=["GET", "POST", "DELETE"]),
        Route("/api/mailbox/messages/{msg_id}/attachments/{part_id:path}", api_mailbox_attachment),
        Route("/api/mailbox/messages/{msg_id}/cid/{cid:path}", api_mailbox_cid),
        Route("/api/mailbox/messages/{msg_id}/mute-sender", api_mailbox_mute_sender, methods=["POST"]),
        Route("/api/mailbox/messages/{msg_id}/translate", api_mailbox_translate, methods=["POST"]),
        Route("/api/mailbox/messages/{msg_id}/ics-rsvp", api_mailbox_ics_rsvp, methods=["POST"]),
        Route("/api/mailbox/messages/{msg_id}", api_mailbox_message),
        Route("/api/mailbox/messages/{msg_id}/{action}", api_mailbox_change, methods=["POST"]),
        Route("/api/mailbox/contacts", api_mailbox_contacts),
        Route("/api/mailbox/remote-search", api_mailbox_remote_search),
        Route("/api/mailbox/drafts", api_mailbox_draft_save, methods=["POST"]),
        Route("/api/mail/info", api_mail_info),
        Route("/api/mail/info/{msg_id}/done", api_mail_info_done, methods=["POST"]),
        Route("/api/mail/info/done", api_mail_info_done, methods=["POST"]),
        Route("/api/mail/todo", api_mail_todo),
        Route("/api/mailbox/outbox", api_mailbox_outbox, methods=["GET"]),
        Route("/api/mailbox/outbox", api_mailbox_compose, methods=["POST"]),
        Route("/api/mailbox/outbox/attachments", api_mailbox_upload_attachment, methods=["POST"]),
        Route("/api/mailbox/outbox/attachments/from-message", api_mailbox_copy_attachment_from_msg, methods=["POST"]),
        Route("/api/mailbox/outbox/attachments/{blob_key}", api_mailbox_get_outbox_attachment, methods=["GET"]),
        Route("/api/mailbox/outbox/flush", api_mailbox_flush_queued, methods=["POST"]),
        Route("/api/mailbox/outbox/{outbox_id:int}/send", api_mailbox_send, methods=["POST"]),
        Route("/api/mailbox/outbox/{outbox_id:int}/undo", api_mailbox_undo_send, methods=["POST"]),
        Route("/api/mailbox/outbox/{outbox_id:int}/cancel", api_mailbox_cancel, methods=["POST"]),
        Route("/api/mail/config", api_mail_config, methods=["POST"]),
        Route("/api/mail/sync", api_mail_sync, methods=["POST"]),
        Route("/api/mail/imap", api_mail_imap, methods=["POST"]),
        Route("/api/mail/primary", api_mail_primary, methods=["POST"]),
        Route("/api/mail/accounts/{email}/meta", api_mail_account_meta, methods=["POST"]),
        Route("/api/mail/accounts/{email}/delete", api_mail_disconnect, methods=["POST"]),
        Route("/api/connect/gmail/start", api_gmail_start),
        # /api/connect/gmail/callback 与 /api/connect/gdrive* 归属 connectors_http.routes()
        # /api/connect/gphotos* 路由归属 gphotos.build_routes()
        # /api/subscriptions* 与 /api/finance/* 归属 finance_http.routes()
        # /api/attention/rules* 归属 butler_http.routes()
        # /api/nexts/* 归属 records_http.routes()
    ]
