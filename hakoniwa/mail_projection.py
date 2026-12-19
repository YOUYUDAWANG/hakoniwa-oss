"""邮箱域只读投影边界（Step 5.5 · Mail PR 3）。

职责：
1. 作为核心层唯一允许读取邮箱摘要/原信/发件箱/账号状态的只读边界，隔离全部核心模块对 `mail`/`mailbox`/`mail_search` 的直接导入与 `mail_*` 裸 SQL；
2. 聚合摘要与盲索引检索优先委托给 `domain_registry.MailProjectionProvider`（默认同进程由 `mail`/`mailbox` 注册，PR 4 可无感切换为 `mail_runtime_adapter` HTTP 提供器），未注册时平滑降级返回空结构；
3. 零 `mail*` / `mailbox*` 导入、零延迟内部导入。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

import asyncpg

from . import domain_registry, jobs_registry
from .seal import Sealer

DEFAULT_MAX_SEARCH_DOC_TOKENS = 512


def todo_key(domain: str, kind: str) -> str:
    """管家从一组邮件待办生成的提醒用的 key（同一发件方的同类信一组）。"""
    return "mail-todo:" + re.sub(r"[^a-z0-9_\-]+", "-", f"{domain or 'mail'}-{kind}".lower()).strip("-")[:55]


# ---------- 可插拔 Provider 委托（未注册时平滑降级） ----------


async def info(
    conn: asyncpg.Connection,
    sealer: Sealer,
    days: int = 14,
    kind: str | None = None,
    important: bool = False,
    todo: bool = False,
    limit: int = 60,
    *,
    include_suppressed: bool = False,
) -> list[dict[str, Any]]:
    provider = domain_registry.get_mail_projection_provider()
    if provider is None or provider.info_fn is None:
        return []
    return await provider.info_fn(
        conn,
        sealer,
        days=days,
        kind=kind,
        important=important,
        todo=todo,
        limit=limit,
        include_suppressed=include_suppressed,
    )


async def info_today(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, Any]:
    provider = domain_registry.get_mail_projection_provider()
    if provider is None or provider.info_today_fn is None:
        return {"todo": [], "todo_total": 0, "todo_more": 0}
    return await provider.info_today_fn(conn, sealer, today_)


async def todo_groups(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> list[dict[str, Any]]:
    provider = domain_registry.get_mail_projection_provider()
    if provider is None or provider.todo_groups_fn is None:
        return []
    return await provider.todo_groups_fn(conn, sealer, today_)


async def mailbox_today(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    provider = domain_registry.get_mail_projection_provider()
    if provider is None or provider.mailbox_today_fn is None:
        return {"pending": [], "unsure": [], "reauth": []}
    return await provider.mailbox_today_fn(conn, sealer)


async def outbox(conn: asyncpg.Connection, sealer: Sealer, limit: int = 30) -> dict[str, Any]:
    provider = domain_registry.get_mail_projection_provider()
    if provider is None or provider.outbox_fn is None:
        return {"pending": [], "drafts": [], "queued": [], "recent": []}
    return await provider.outbox_fn(conn, sealer, limit=limit)


async def today_summary(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, Any]:
    """首页 /api/today 用的邮箱合集（pending/unsure/reauth + todo/todo_total/todo_more）。"""
    return await mailbox_today(conn, sealer) | await info_today(conn, sealer, today_)


async def search_indexed_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    q: str,
    *,
    limit: int = 240,
    include_archived: bool = True,
    include_spam: bool = True,
    include_trash: bool = True,
) -> tuple[list[Any], bool]:
    provider = domain_registry.get_mail_projection_provider()
    if provider is None or provider.fetch_indexed_candidates_fn is None:
        return [], False
    return await provider.fetch_indexed_candidates_fn(
        conn,
        sealer,
        q,
        limit=limit,
        include_archived=include_archived,
        include_spam=include_spam,
        include_trash=include_trash,
    )


def max_search_doc_tokens() -> int:
    provider = domain_registry.get_mail_projection_provider()
    if provider is not None and provider.max_doc_tokens:
        return int(provider.max_doc_tokens)
    return DEFAULT_MAX_SEARCH_DOC_TOKENS


# ---------- 核心只读投影查询（单入口收口 mail_* 表读取） ----------


async def _table_exists(conn: asyncpg.Connection, table: str) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", f"public.{table}"))


async def has_mail_info_table(conn: asyncpg.Connection) -> bool:
    return await _table_exists(conn, "mail_info")


async def mail_health_probe(conn: asyncpg.Connection, stale_after: float) -> dict[str, Any]:
    """/health/deep 用的邮箱账号同步聚合探针。"""
    if not await _table_exists(conn, "mail_accounts"):
        return {"total": 0, "ok_cnt": 0, "stale_errors": 0, "mail_age": None}
    row = await conn.fetchrow(
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE NOT needs_reauth) AS ok_cnt,
                  count(*) FILTER (
                      WHERE NOT needs_reauth AND last_error <> ''
                        AND (last_sync IS NULL OR extract(epoch FROM now() - last_sync) > $1)
                  ) AS stale_errors,
                  extract(epoch FROM now() - min(last_sync) FILTER (WHERE NOT needs_reauth)) AS mail_age
           FROM mail_accounts""",
        float(stale_after),
    )
    if row is None:
        return {"total": 0, "ok_cnt": 0, "stale_errors": 0, "mail_age": None}
    return {
        "total": int(row["total"] or 0),
        "ok_cnt": int(row["ok_cnt"] or 0),
        "stale_errors": int(row["stale_errors"] or 0),
        "mail_age": row["mail_age"],
    }


async def latest_mail_sync(conn: asyncpg.Connection) -> Any:
    """data_sources 水位探针：最近一次同步完成的邮箱时间。"""
    if not await _table_exists(conn, "mail_accounts"):
        return None
    return await conn.fetchval("SELECT max(last_sync) FROM mail_accounts")


async def count_mail_status(conn: asyncpg.Connection) -> dict[str, int]:
    """订阅页 /api/subscriptions 展示用的邮箱账号与待抽取新信计数。"""
    accounts = (
        int(await conn.fetchval("SELECT count(*) FROM mail_accounts") or 0)
        if await _table_exists(conn, "mail_accounts")
        else 0
    )
    pending = (
        int(await conn.fetchval("SELECT count(*) FROM mail_messages WHERE status='new'") or 0)
        if await _table_exists(conn, "mail_messages")
        else 0
    )
    return {"accounts": accounts, "pending": pending}


async def count_unread_messages(conn: asyncpg.Connection) -> int:
    """space_bootstrap 未读角标计数。"""
    if not await _table_exists(conn, "mail_messages"):
        return 0
    return int(await conn.fetchval("SELECT count(*) FROM mail_messages WHERE unread = true") or 0)


async def list_reauth_account_emails(conn: asyncpg.Connection, *, limit: int = 3) -> list[str]:
    """nijika_bridge 提示掉授权邮箱。"""
    if not await _table_exists(conn, "mail_accounts"):
        return []
    rows = await conn.fetch(
        "SELECT email FROM mail_accounts WHERE needs_reauth = true ORDER BY email LIMIT $1",
        max(1, int(limit)),
    )
    return [str(r["email"]) for r in rows if r["email"]]


async def fetch_recent_messages(conn: asyncpg.Connection, *, limit: int = 20) -> list[Any]:
    return list(
        await conn.fetch(
            "SELECT id, subject, sender, received_at FROM mail_messages ORDER BY received_at DESC NULLS LAST LIMIT $1",
            max(1, int(limit)),
        )
    )


async def fetch_message_detail(conn: asyncpg.Connection, msg_id: str) -> tuple[Any, Any]:
    """返回单封信（含正文与 thread_id/account）与对应 mail_info 摘要行。"""
    msg = await conn.fetchrow(
        "SELECT id, account, subject, sender, received_at, thread_id, body, sealed_body FROM mail_messages WHERE id = $1",
        msg_id,
    )
    if msg is None:
        return None, None
    info_row = await conn.fetchrow(
        "SELECT kind, summary, action, due, order_ref FROM mail_info WHERE message_id = $1",
        msg_id,
    )
    return msg, info_row


async def fetch_message_brief(conn: asyncpg.Connection, msg_id: str) -> Any:
    return await conn.fetchrow(
        "SELECT id, subject, sender, received_at, thread_id FROM mail_messages WHERE id = $1",
        msg_id,
    )


async def fetch_thread_peers(
    conn: asyncpg.Connection,
    thread_id: str,
    exclude_id: str,
    *,
    limit: int = 8,
) -> list[Any]:
    return list(
        await conn.fetch(
            "SELECT id, subject, sender, received_at FROM mail_messages WHERE thread_id = $1 AND id <> $2 ORDER BY received_at DESC LIMIT $3",
            thread_id,
            exclude_id,
            max(1, int(limit)),
        )
    )


async def fetch_watch_thread_replies(
    conn: asyncpg.Connection,
    orig_msg_id: str,
    since_at: datetime,
    receipt_id: str | None = None,
    *,
    limit: int = 20,
) -> list[Any]:
    return list(
        await conn.fetch(
            """SELECT m.id, m.subject, m.sender
               FROM mail_messages m
               JOIN mail_messages orig ON m.account = orig.account AND m.thread_id = orig.thread_id
               WHERE orig.id = $1
                 AND m.id <> orig.id
                 AND m.thread_id <> ''
                 AND ($3::text IS NULL OR m.id = $3)
                 AND m.received_at >= $2
                 AND m.received_at > orig.received_at
               ORDER BY m.received_at DESC
               LIMIT $4""",
            orig_msg_id,
            since_at,
            receipt_id,
            max(1, int(limit)),
        )
    )


async def fetch_outbox_item(conn: asyncpg.Connection, outbox_id: int) -> Any:
    return await conn.fetchrow("SELECT * FROM mail_outbox WHERE id = $1", int(outbox_id))


async def fetch_latest_pending_outbox(conn: asyncpg.Connection) -> Any:
    if not await _table_exists(conn, "mail_outbox"):
        return None
    return await conn.fetchrow(
        "SELECT id, to_addrs, subject FROM mail_outbox WHERE status = 'pending' ORDER BY created_at DESC LIMIT 1"
    )


async def fetch_pending_outbox_briefs(conn: asyncpg.Connection, *, limit: int = 20) -> list[Any]:
    if not await _table_exists(conn, "mail_outbox"):
        return []
    return list(
        await conn.fetch(
            "SELECT id, subject, thread_id FROM mail_outbox WHERE status = 'pending' ORDER BY id LIMIT $1",
            max(1, int(limit)),
        )
    )


async def fetch_outbox_mark_status(conn: asyncpg.Connection, outbox_id: int) -> Any:
    if not await _table_exists(conn, "mail_outbox"):
        return None
    return await conn.fetchrow(
        "SELECT subject AS title, status IN ('sent', 'cancelled') AS settled FROM mail_outbox WHERE id = $1",
        int(outbox_id),
    )


async def fetch_cellar_mail_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    q: str,
    terms: list[str],
) -> list[Any]:
    """原件地窖跨源搜索用的邮件候选拉取（复用盲索引 + 未索引/近 400 封零漏召回）。"""
    if not q:
        return list(
            await conn.fetch(
                """SELECT m.id, m.subject, m.sender, m.received_at, m.sealed_body, i.summary, i.action
                   FROM mail_messages m LEFT JOIN mail_info i ON i.message_id = m.id
                   ORDER BY m.received_at DESC NULLS LAST LIMIT 80"""
            )
        )
    idx_rows, used_idx = await search_indexed_candidates(
        conn, sealer, q, limit=240, include_archived=True, include_spam=True, include_trash=True,
    )
    cjk_only_lossless = (
        used_idx
        and bool(terms)
        and all(
            len(t) >= 2
            and all(
                "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af"
                for ch in t
            )
            for t in terms
        )
    )
    seen_m = {str(r["id"]) for r in idx_rows}
    if cjk_only_lossless:
        unindexed = await conn.fetch(
            """SELECT m.id, m.subject, m.sender, m.received_at, m.sealed_body, i.summary, i.action
               FROM mail_messages m LEFT JOIN mail_info i ON i.message_id = m.id
               WHERE cardinality(m.search_tokens) = 0 OR cardinality(m.search_tokens) >= $1
               ORDER BY m.received_at DESC NULLS LAST LIMIT 400""",
            max_search_doc_tokens(),
        )
        return [*idx_rows, *(r for r in unindexed if str(r["id"]) not in seen_m)]
    recent = await conn.fetch(
        """SELECT m.id, m.subject, m.sender, m.received_at, m.sealed_body, i.summary, i.action
           FROM mail_messages m LEFT JOIN mail_info i ON i.message_id = m.id
           ORDER BY m.received_at DESC NULLS LAST LIMIT 400"""
    )
    return [*idx_rows, *(r for r in recent if str(r["id"]) not in seen_m)]


async def fetch_mail_info_by_ids(conn: asyncpg.Connection, ids: list[str]) -> list[Any]:
    if not ids:
        return []
    return list(
        await conn.fetch(
            "SELECT message_id, sender, sender_domain, summary, action, due FROM mail_info WHERE message_id = ANY($1::text[]) ORDER BY received_at DESC",
            ids,
        )
    )


async def fetch_day_techo_mail_clues(
    conn: asyncpg.Connection,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 8,
) -> list[Any]:
    return list(
        await conn.fetch(
            """SELECT received_at, sender, sender_domain, kind, summary, action, needs_action
               FROM mail_info
               WHERE received_at >= $1 AND received_at < $2
                 AND coalesce(kind, '') NOT IN ('promo', 'marketing', 'newsletter', 'spam', 'ad')
               ORDER BY needs_action DESC, received_at ASC
               LIMIT $3""",
            lo,
            hi,
            max(1, int(limit)),
        )
    )


async def fetch_recent_mail_info_for_review(conn: asyncpg.Connection, *, limit: int = 60) -> list[Any]:
    return list(
        await conn.fetch(
            """SELECT message_id, received_at, sender, summary, action
               FROM mail_info
               ORDER BY received_at DESC
               LIMIT $1""",
            max(1, int(limit)),
        )
    )


async def fetch_mail_info_by_kinds(conn: asyncpg.Connection, kinds: list[str]) -> list[Any]:
    if not kinds:
        return []
    return list(
        await conn.fetch(
            "SELECT * FROM mail_info WHERE kind = ANY($1::text[]) ORDER BY received_at",
            list(kinds),
        )
    )


async def fetch_mail_info_action_meta(conn: asyncpg.Connection, message_id: str) -> Any:
    """核查单封邮件在 mail_info 中的动作属性（供 app_insights 判断是否仅限本人办理）。"""
    if not message_id:
        return None
    return await conn.fetchrow(
        "SELECT kind, sender_domain, action_kind, can_agent_act FROM mail_info WHERE message_id = $1 LIMIT 1",
        message_id,
    )


async def fetch_shops_hifi_candidates(conn: asyncpg.Connection, *, days: int = 180) -> list[Any]:
    """attention 扫描近期 mercari-shops.com 卖家侧 HiFi 订单候选邮件。"""
    return list(
        await conn.fetch(
            """SELECT m.id, m.sender_domain AS msg_domain, m.sender AS msg_sender, m.subject AS msg_subject,
                      m.sealed_body, m.body,
                      i.sender_domain AS info_domain, i.sender AS info_sender, i.kind, i.summary, i.action, i.order_ref
               FROM mail_messages m
               LEFT JOIN mail_info i ON i.message_id = m.id
               WHERE m.received_at > now() - make_interval(days => $1)
                 AND (
                   lower(coalesce(m.sender_domain, '')) = 'mercari-shops.com'
                   OR lower(coalesce(m.sender_domain, '')) LIKE '%.mercari-shops.com'
                   OR lower(coalesce(i.sender_domain, '')) = 'mercari-shops.com'
                   OR lower(coalesce(i.sender_domain, '')) LIKE '%.mercari-shops.com'
                 )
               ORDER BY m.received_at DESC
               LIMIT 300""",
            max(1, min(int(days or 180), 400)),
        )
    )


async def fetch_message_bodies_by_ids(conn: asyncpg.Connection, ids: list[str]) -> list[Any]:
    if not ids:
        return []
    return list(
        await conn.fetch(
            "SELECT id, sealed_body, body FROM mail_messages WHERE id = ANY($1::text[])",
            ids,
        )
    )


async def fetch_todo_thread_refs(conn: asyncpg.Connection, ids: list[str]) -> dict[str, Any]:
    if not ids:
        return {}
    rows = await conn.fetch(
        """SELECT i.message_id, i.order_ref, coalesce(m.thread_id, '') AS thread_id
           FROM mail_info i LEFT JOIN mail_messages m ON m.id = i.message_id
           WHERE i.message_id = ANY($1::text[])""",
        ids,
    )
    return {str(r["message_id"]): r for r in rows}


async def fetch_yahoo_mail_rows(conn: asyncpg.Connection, *, since_days: int) -> list[Any]:
    """yahoo_mail_ledger 读取指定天数内的疑似 Yahoo 邮件。"""
    return list(
        await conn.fetch(
            """SELECT id, account, received_at, sender_domain, sender, subject, body, sealed_body
               FROM mail_messages
               WHERE received_at >= now() - ($1::int * interval '1 day')
                 AND (sender_domain ILIKE '%yahoo.co.jp%' OR sender_domain = '' OR sender_domain IS NULL)
               ORDER BY received_at ASC""",
            int(since_days),
        )
    )


async def fetch_coalescer_sibling_mails(
    conn: asyncpg.Connection,
    *,
    exclude_id: str,
    base_domain: str,
    due: Any,
    ref_now: datetime,
    lookback_days: int,
) -> list[Any]:
    """event_coalescer 查证同基础域名 + 同截止日（或近期无截止）兄弟邮件。"""
    if due is not None:
        return list(
            await conn.fetch(
                """SELECT mi.message_id, COALESCE(NULLIF(mi.sender_domain, ''), mm.sender_domain, '') AS sender_domain,
                          mi.due, mi.done_at, mi.order_ref, mm.sender, mm.subject
                   FROM mail_info mi
                   JOIN mail_messages mm ON mm.id = mi.message_id
                   WHERE mi.message_id <> $1
                     AND mi.due = $2
                     AND (lower(COALESCE(NULLIF(mi.sender_domain, ''), mm.sender_domain, '')) = $3
                          OR lower(COALESCE(NULLIF(mi.sender_domain, ''), mm.sender_domain, '')) LIKE '%.' || $3)
                   ORDER BY mi.received_at DESC
                   LIMIT 200""",
                exclude_id,
                due,
                base_domain,
            )
        )
    return list(
        await conn.fetch(
            """SELECT mi.message_id, COALESCE(NULLIF(mi.sender_domain, ''), mm.sender_domain, '') AS sender_domain,
                      mi.due, mi.done_at, mi.order_ref, mm.sender, mm.subject
               FROM mail_info mi
               JOIN mail_messages mm ON mm.id = mi.message_id
               WHERE mi.message_id <> $1
                 AND mi.due IS NULL
                 AND (lower(COALESCE(NULLIF(mi.sender_domain, ''), mm.sender_domain, '')) = $3
                      OR lower(COALESCE(NULLIF(mi.sender_domain, ''), mm.sender_domain, '')) LIKE '%.' || $3)
                 AND mi.received_at >= $2::timestamptz - make_interval(days => $4)
               ORDER BY mi.received_at DESC
               LIMIT 200""",
            exclude_id,
            ref_now,
            base_domain,
            int(lookback_days),
        )
    )


async def fetch_done_mail_ids(conn: asyncpg.Connection, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    rows = await conn.fetch(
        "SELECT message_id FROM mail_info WHERE message_id = ANY($1::text[]) AND done_at IS NOT NULL",
        ids,
    )
    return {str(r["message_id"]) for r in rows}


async def fetch_legacy_mail_info_map(conn: asyncpg.Connection, ids: list[str]) -> dict[str, Any]:
    if not ids:
        return {}
    rows = await conn.fetch(
        "SELECT message_id, sender_domain, due, order_ref, kind FROM mail_info WHERE message_id = ANY($1::text[])",
        sorted(set(ids)),
    )
    return {str(r["message_id"]): r for r in rows}


async def fetch_message_received_map(conn: asyncpg.Connection, msg_ids: list[str]) -> dict[str, datetime]:
    """finance.sync_charges 批量查询邮件收信时间，替代 charges LEFT JOIN mail_messages。"""
    clean = sorted({str(m) for m in msg_ids if m})
    if not clean:
        return {}
    rows = await conn.fetch(
        "SELECT id, received_at FROM mail_messages WHERE id = ANY($1::text[])",
        clean,
    )
    return {str(r["id"]): r["received_at"] for r in rows if r["received_at"] is not None}


async def fetch_info_order_ref_map(
    conn: asyncpg.Connection,
    pairs: list[tuple[str, str]],
) -> dict[tuple[str, str], str]:
    """finance.mark_dups 批量查询 (message_id, account) -> mail_info.order_ref。"""
    clean = sorted({(str(mid), str(acct)) for mid, acct in pairs if mid})
    if not clean:
        return {}
    mids = sorted({mid for mid, _ in clean})
    rows = await conn.fetch(
        "SELECT message_id, account, coalesce(order_ref, '') AS order_ref FROM mail_info WHERE message_id = ANY($1::text[])",
        mids,
    )
    wanted = set(clean)
    return {
        (str(r["message_id"]), str(r["account"])): str(r["order_ref"] or "")
        for r in rows
        if (str(r["message_id"]), str(r["account"])) in wanted
    }


async def fetch_mail_dedup_meta_map(
    conn: asyncpg.Connection,
    pairs: list[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """finance.mark_dups 批量查询邮件发件域名、收信时间与 mail_info.order_ref，替代跨表四重 LEFT JOIN。"""
    clean = sorted({(str(mid), str(acct)) for mid, acct in pairs if mid})
    if not clean:
        return {}
    mids = sorted({mid for mid, _ in clean})
    wanted = set(clean)
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in await conn.fetch(
        "SELECT id, account, coalesce(sender_domain, '') AS sender_domain, received_at FROM mail_messages WHERE id = ANY($1::text[])",
        mids,
    ):
        key = (str(r["id"]), str(r["account"]))
        if key in wanted:
            out[key] = {
                "sender_domain": str(r["sender_domain"] or ""),
                "received_at": r["received_at"],
                "info_order_ref": "",
            }
    for r in await conn.fetch(
        "SELECT message_id, account, coalesce(order_ref, '') AS order_ref FROM mail_info WHERE message_id = ANY($1::text[])",
        mids,
    ):
        key = (str(r["message_id"]), str(r["account"]))
        if key in wanted:
            slot = out.setdefault(key, {"sender_domain": "", "received_at": None, "info_order_ref": ""})
            slot["info_order_ref"] = str(r["order_ref"] or "")
    return out


def register_mail_projection_probes() -> None:
    """将邮箱健康探针与数据源水位探针注册到基础层与核心注册表（幂等）。"""
    jobs_registry.register_mail_health_probe(mail_health_probe)
    domain_registry.register_source_probe("mail", latest_mail_sync)


register_mail_projection_probes()
