"""Mail 域 MCP 编排、拍板卡执行与只读投影本地实现（Step 5.5 PR 4）。

职责：
1. 将原 `mcp_tools.py` 中 8 个邮箱 MCP 工具（`mail_search` / `mail_read` / `mail_draft` / `mail_info` /
   `mail_info_done` / `mail_site_message` 线索同步 / `mail_routes` / `mail_outbox`）的域侧查询与写操作完整收口，
   彻底消除核心层对 `mail`/`mail_threads`/`mail_triage`/`mailbox` 的直接导入及 `mail_*` 裸 SQL；
2. 供进程内直调（`mail_runtime_adapter.py`）与独立 ASGI 服务（`mail_app.py`）共用同一份业务真源；
3. 安全铁闸：`mail_draft_local` 只写 `pending` 草稿，本模块绝不暴露任何 `send` / `queue_send` / `flush_due_queued` 入口。
"""

from __future__ import annotations

from datetime import date
from typing import Any

import asyncpg

from . import auth, clock, google_oauth, mail, mail_projection, mail_threads, mail_triage, mailbox
from .mail import MailError, ReauthError
from .seal import Sealer

UNTRUSTED = mailbox.UNTRUSTED
ALLOWED_MCP_OPS = frozenset({"search", "read", "draft", "info", "info_done", "routes", "outbox"})
_FORBIDDEN_OP_TOKENS = ("send", "flush", "queue")


def normalize_routes_op(op: str) -> str:
    act = (op or "list").strip().lower()
    if act in ("save", "set"):
        return "upsert"
    if act == "remove":
        return "delete"
    return act


def _check_safe_op_name(op: str) -> str:
    act = (op or "").strip().lower()
    if any(tok in act for tok in _FORBIDDEN_OP_TOKENS):
        raise PermissionError("内部邮箱通道严禁任何发信/出队操作；真实发信仅限本人外部路由")
    if act not in ALLOWED_MCP_OPS:
        raise ValueError(f"不支持的邮箱 MCP 操作：{op}")
    return act


async def mail_search_local(
    st: Any,
    *,
    query: str = "",
    limit: int = 20,
    page: str | None = None,
    account: str | None = None,
    origin: str = "",
) -> dict[str, Any]:
    eff_origin = (origin or str(getattr(getattr(st, "settings", None), "origin", "") or "")).rstrip("/")
    reauth_url = f"{eff_origin}/api/connect/gmail/start" if eff_origin else "/api/connect/gmail/start"
    settings_url = f"{eff_origin}/#/settings?tab=mail" if eff_origin else "/#/settings?tab=mail"
    try:
        async with google_oauth.google_http_for_state(st) as http, st.pool.acquire() as conn:
            acct = await mailbox.find_account(conn, account or None)
            got = await mailbox.listing(http, conn, st.sealer, acct, query, limit, page)
            all_accts = await mailbox.accounts(conn)
            accts = [a["email"] for a in all_accts]
            reauth_needed = [a["email"] for a in all_accts if a.get("needs_reauth")]
    except MailError as exc:
        msg = str(exc)
        if isinstance(exc, ReauthError) or "重新连接" in msg or "授权" in msg:
            msg = f"{msg}（请让用户在自己的浏览器打开 {reauth_url} 或 {settings_url} 重新授权）"
        raise MailError(msg) from exc
    out: dict[str, Any] = {"account": acct["email"], "accounts": accts, **got, "note": UNTRUSTED}
    if reauth_needed:
        out["needs_reauth_accounts"] = reauth_needed
        out["reauth_url"] = reauth_url
        out["settings_url"] = settings_url
    return out


async def mail_read_local(st: Any, *, msg_id: str) -> dict[str, Any]:
    async with google_oauth.google_http_for_state(st) as http, st.pool.acquire() as conn:
        msg = mailbox.for_model(await mailbox.read_original(http, conn, st.sealer, msg_id))
    return {"message": msg, "note": UNTRUSTED}


async def mail_draft_local(
    st: Any,
    *,
    actor: str,
    body: str,
    to: str | list[str] | None = None,
    subject: str | None = None,
    cc: str | list[str] | None = None,
    reply_to: str | None = None,
    why: str = "",
    account: str | None = None,
) -> dict[str, Any]:
    """只落 `pending` 草稿，严禁任何发信或进发送队列行为。"""
    async with google_oauth.google_http_for_state(st) as http, st.pool.acquire() as conn:
        acct, reply = await mailbox.sender_for(
            http, conn, st.sealer, account_email=account or None, reply_to=reply_to or None,
        )
        it = await mailbox.draft(
            conn,
            st.sealer,
            actor,
            to=to,
            cc=cc,
            subject=subject,
            body=body,
            reply=reply,
            why=why,
            account_email=acct["email"],
        )
    return {
        "outbox": {k: it[k] for k in ("id", "account", "to", "cc", "subject", "status")},
        "note": "已放进发件箱，等用户在「箱庭」点「发送」；用 mail_outbox 看发没发",
    }


async def mail_info_local(
    st: Any,
    *,
    days: int = 7,
    kind: str | None = None,
    important: bool = False,
    todo: bool = False,
    limit: int = 40,
    include_suppressed: bool = False,
) -> dict[str, Any]:
    async with st.pool.acquire() as conn:
        items = await mail.info(
            conn,
            st.sealer,
            days,
            kind,
            important,
            todo,
            limit,
            include_suppressed=bool(include_suppressed),
        )
    return {"items": items, "note": UNTRUSTED}


async def mail_info_done_local(
    st: Any,
    *,
    ids: list[str],
    today_d: date | None = None,
) -> dict[str, Any]:
    target_ids = [str(x).strip() for x in ids if str(x).strip()]
    if not target_ids:
        raise ValueError("请传 id 或 ids")
    tz = getattr(getattr(st, "settings", None), "timezone", None)
    d = today_d or clock.today(tz)
    mail_todo_rem = 0
    async with st.pool.acquire() as conn:
        n = await mail.info_done(conn, target_ids)
        if n:
            await mail_threads.sync_threads(conn)
            try:
                mail_todo_rem = int(
                    await conn.fetchval(
                        """SELECT count(*) FROM (
                             SELECT 1 FROM mail_info WHERE needs_action AND done_at IS NULL
                               AND CASE WHEN due IS NOT NULL THEN due BETWEEN $1::date - 3 AND $1::date + $2::int
                                        ELSE received_at >= $1::date - $3::int END
                             GROUP BY sender_domain, kind, CASE WHEN order_ref LIKE 'jmty:%' THEN order_ref ELSE '' END
                           ) g""",
                        d,
                        mail.HOME_AHEAD,
                        mail.HOME_DAYS,
                    )
                    or 0
                )
            except Exception:  # noqa: BLE001
                mail_todo_rem = 0
    return {"ok": True, "marked": n, "ids": target_ids, "mail_todo_remaining": mail_todo_rem}


async def mail_routes_local(
    st: Any,
    who: auth.Principal,
    *,
    op: str = "list",
    match_type: str = "domain",
    match_value: str = "",
    route: str = "bundle",
    allow_urgent: bool = True,
    display_name: str = "",
    category: str = "",
    apply_existing: bool = True,
    rules: list[dict[str, Any]] | None = None,
    route_id: int | None = None,
    mode: str = "smart",
    dry_run: bool = True,
) -> dict[str, Any]:
    act = normalize_routes_op(op)
    if act not in ("list", "upsert", "delete", "sweep"):
        raise ValueError("op 只能是 list、upsert、delete 或 sweep")

    async with st.pool.acquire() as conn:
        if act == "list":
            shield = await mail_threads.shield_overview(conn)
            focus_rows = await conn.fetch(
                f"""SELECT t.sender_domain, t.primary_kind,
                           COUNT(*)::int AS threads,
                           COUNT(*) FILTER (WHERE t.has_action)::int AS actions
                    FROM mail_threads t
                    WHERE t.box = 'inbox' AND (t.snoozed_until IS NULL OR t.snoozed_until <= now())
                      AND t.lane = 'focus'
                      AND (t.has_action OR t.is_important OR (t.unread_count > 0 AND t.is_direct) OR t.route_rule_id IS NOT NULL)
                      AND t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'
                    GROUP BY t.sender_domain, t.primary_kind
                    ORDER BY COUNT(*) DESC
                    LIMIT 25"""
            )
            return {
                "ok": True,
                "routes": shield["sender_routes"],
                "attention_rules": shield["attention_rules"],
                "stats": shield["stats"],
                "focus_top_domains": [
                    {
                        "domain": r["sender_domain"],
                        "display_name": mail_triage.platform_display_name(r["sender_domain"] or ""),
                        "primary_kind": r["primary_kind"],
                        "threads": int(r["threads"] or 0),
                        "actions": int(r["actions"] or 0),
                    }
                    for r in focus_rows
                ],
            }

        if act == "upsert":
            batch: list[dict[str, Any]] = []
            if rules is not None:
                if not isinstance(rules, list) or not 1 <= len(rules) <= 30:
                    raise ValueError("rules 需要 1 到 30 条规则对象")
                for item in rules:
                    if not isinstance(item, dict):
                        raise ValueError("rules 里每一项必须是对象")
                    batch.append(dict(item))
            else:
                if not (match_value or "").strip():
                    raise ValueError("请提供 match_value 或 rules")
                batch.append({
                    "match_type": match_type,
                    "match_value": match_value,
                    "route": route,
                    "allow_urgent": allow_urgent,
                    "display_name": display_name,
                    "category": category,
                })
            src_default = "user" if who.kind == "owner" else "nijika"
            saved: list[dict[str, Any]] = []
            total_kept, total_bundle, total_arch = 0, 0, 0
            for raw in batch:
                payload = {
                    "match_type": str(raw.get("match_type") or match_type or "domain").strip().lower(),
                    "match_value": str(raw.get("match_value") or "").strip().lower(),
                    "route": str(raw.get("route") or route or "bundle").strip().lower(),
                    "allow_urgent": bool(raw.get("allow_urgent", allow_urgent)),
                    "display_name": str(raw.get("display_name") or "").strip(),
                    "category": str(raw.get("category") or "").strip(),
                    "source": str(raw.get("source") or src_default).strip().lower()[:24],
                }
                res = await mail_threads.apply_sender_route(
                    conn,
                    st.sealer,
                    payload,
                    apply_existing=bool(raw.get("apply_existing", apply_existing)),
                )
                saved.append(res["rule"])
                total_kept += int(res.get("kept_focus") or 0)
                total_bundle += int(res.get("moved_bundle") or 0)
                total_arch += int(res.get("archived_noise") or 0)
            shield = await mail_threads.shield_overview(conn)
            return {
                "ok": True,
                "saved": saved,
                "kept_focus": total_kept,
                "moved_bundle": total_bundle,
                "archived_noise": total_arch,
                "stats": shield["stats"],
                "note": "分流偏好已保存并应用到本地邮局视图（未改动外部邮件提供商状态，可随时用 op='delete' 撤销）",
            }

        if act == "delete":
            target_id = route_id
            if target_id is None:
                mv = (match_value or "").strip().lower()
                if not mv:
                    raise ValueError("delete 需要提供 route_id 或 match_value")
                mt = (match_type or "").strip().lower()
                if mt in mail_triage.MATCH_TYPES:
                    row = await conn.fetchrow(
                        "SELECT id FROM mail_sender_routes WHERE match_type = $1 AND match_value = $2 LIMIT 1",
                        mt,
                        mail_triage.base_domain(mv) if mt == "base_domain" else mv,
                    )
                else:
                    row = await conn.fetchrow(
                        "SELECT id FROM mail_sender_routes WHERE match_value = $1 ORDER BY id DESC LIMIT 1",
                        mv,
                    )
                if row is None:
                    raise ValueError(f"找不到分流规则：{mv}")
                target_id = int(row["id"])
            return await mail_threads.remove_sender_route(conn, int(target_id), sealer=st.sealer)

        return await mail_threads.triage_sweep(conn, st.sealer, mode=mode, dry_run=bool(dry_run))


async def mail_outbox_local(st: Any, *, actor: str, limit: int = 20) -> dict[str, Any]:
    async with st.pool.acquire() as conn:
        box = await mailbox.outbox(conn, st.sealer, limit=limit)
    pending = [{k: v for k, v in it.items() if k != "body"} for it in box["pending"]]
    return {"pending": pending, "recent": box["recent"], "by_you": actor}


async def mail_mcp_op_local(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    act = _check_safe_op_name(op)
    p = params or {}
    if act == "search":
        auth.require(who, "mail")
        return await mail_search_local(
            st,
            query=str(p.get("query") or ""),
            limit=int(p.get("limit") if p.get("limit") is not None else 20),
            page=p.get("page") or None,
            account=p.get("account") or None,
            origin=str(p.get("origin") or ""),
        )
    if act == "read":
        auth.require(who, "mail")
        return await mail_read_local(st, msg_id=str(p.get("id") or ""))
    if act == "draft":
        auth.require(who, "mail_draft")
        return await mail_draft_local(
            st,
            actor=who.actor,
            body=str(p.get("body") or ""),
            to=p.get("to"),
            subject=p.get("subject"),
            cc=p.get("cc"),
            reply_to=p.get("reply_to"),
            why=str(p.get("why") or ""),
            account=p.get("account") or None,
        )
    if act == "info":
        auth.require(who, "mail")
        return await mail_info_local(
            st,
            days=int(p.get("days") if p.get("days") is not None else 7),
            kind=p.get("kind") or None,
            important=bool(p.get("important", False)),
            todo=bool(p.get("todo", False)),
            limit=int(p.get("limit") if p.get("limit") is not None else 40),
            include_suppressed=bool(p.get("include_suppressed", False)),
        )
    if act == "info_done":
        auth.require(who, "mail")
        if who.kind != "owner" and not who.can_any("write", "nijika"):
            raise PermissionError("需要 write 作用域")
        raw_today = p.get("today")
        today_d = (
            raw_today
            if isinstance(raw_today, date)
            else (date.fromisoformat(str(raw_today)) if raw_today else None)
        )
        raw_ids = p.get("ids") if isinstance(p.get("ids"), list) else []
        return await mail_info_done_local(st, ids=[str(x) for x in raw_ids], today_d=today_d)
    if act == "routes":
        routes_op = normalize_routes_op(str(p.get("op") or "list"))
        is_write = routes_op in ("upsert", "delete") or (routes_op == "sweep" and not bool(p.get("dry_run", True)))
        auth.require(who, "mail")
        if is_write and who.kind != "owner" and not who.can_any("write", "nijika"):
            raise PermissionError("需要 write 作用域")
        raw_rid = p.get("route_id")
        rid_val = int(raw_rid) if isinstance(raw_rid, int) and not isinstance(raw_rid, bool) else None
        return await mail_routes_local(
            st,
            who,
            op=str(p.get("op") or "list"),
            match_type=str(p.get("match_type") or "domain"),
            match_value=str(p.get("match_value") or ""),
            route=str(p.get("route") or "bundle"),
            allow_urgent=bool(p.get("allow_urgent", True)),
            display_name=str(p.get("display_name") or ""),
            category=str(p.get("category") or ""),
            apply_existing=bool(p.get("apply_existing", True)),
            rules=p.get("rules") if isinstance(p.get("rules"), list) else None,
            route_id=rid_val,
            mode=str(p.get("mode") or "smart"),
            dry_run=bool(p.get("dry_run", True)),
        )
    # act == "outbox"
    auth.require(who, "mail")
    return await mail_outbox_local(
        st,
        actor=who.actor,
        limit=int(p.get("limit") if p.get("limit") is not None else 20),
    )


# ---------- 拍板卡动作（mail_done / mail_reopen）与投影/同步原语 ----------


async def check_mail_done_ids_local(conn: asyncpg.Connection, ids: list[str]) -> set[str]:
    clean = [str(x).strip() for x in ids if str(x).strip()]
    if not clean:
        return set()
    rows = await conn.fetch(
        "SELECT message_id FROM mail_info WHERE message_id = ANY($1::text[]) AND done_at IS NULL",
        clean,
    )
    return {str(r["message_id"]) for r in rows}


async def execute_mail_done_local(conn: asyncpg.Connection, ids: list[str]) -> int:
    clean = [str(x).strip() for x in ids if str(x).strip()]
    if not clean:
        return 0
    return int(await mail.info_done(conn, clean))


async def reopen_mail_done_local(conn: asyncpg.Connection, ids: list[str]) -> int:
    clean = [str(x).strip() for x in ids if str(x).strip()]
    if not clean:
        return 0
    return int(await mail.reopen_info_done(conn, clean))


async def today_projection_local(conn: asyncpg.Connection, sealer: Sealer, today_d: date) -> dict[str, Any]:
    return await mailbox.today(conn, sealer) | await mail.info_today(conn, sealer, today_d)


async def info_today_local(conn: asyncpg.Connection, sealer: Sealer, today_d: date) -> dict[str, Any]:
    return await mail.info_today(conn, sealer, today_d)


async def mailbox_today_local(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    return await mailbox.today(conn, sealer)


async def health_probe_local(conn: asyncpg.Connection, stale_after: float) -> dict[str, Any]:
    return await mail_projection.mail_health_probe(conn, stale_after)


async def sync_threads_local(
    conn: asyncpg.Connection,
    *,
    account: str | None = None,
    thread_key: str | None = None,
    sealer: Sealer | None = None,
    allow_watermark_skip: bool = False,
) -> None:
    await mail_threads.sync_threads(
        conn,
        account=account,
        thread_key=thread_key,
        sealer=sealer,
        allow_watermark_skip=allow_watermark_skip,
    )


def invalidate_sync_cache_local() -> None:
    mail_threads.invalidate_sync_cache()
