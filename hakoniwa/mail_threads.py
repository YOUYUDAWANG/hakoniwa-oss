"""邮件会话聚合、延后（Snooze）、等回复（Waiting on Reply）、批量动作与智能门卫分流引擎（M3 + v3）。

层级约束：依赖 attention / clock / mail / mail_drivers / mail_search / mail_triage / mailbox / viewer，
位于 mailbox 之上、mail_http 之下，零循环导入、零延迟导入。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from email.utils import parseaddr
import time as _monotonic_mod
from typing import Any

import anyio
import asyncpg
import httpx

from . import attention, clock, mail, mail_drivers, mail_safety, mail_search, mail_triage, mailbox, viewer
from .mail import MailError
from .seal import Sealer

TABS = ("todo", "focus", "unread", "waiting", "snoozed", "bundle", "finance", "school", "archived_noise", "sent", "spam", "trash", "all")
THREAD_ACTIONS = (
    "archive", "unarchive", "trash", "untrash", "read", "unread",
    "snooze", "unsnooze", "wait_reply", "clear_wait",
    "to_focus", "to_bundle", "to_archive",
)
BATCH_ACTIONS = ("archive", "unarchive", "trash", "untrash", "read", "unread", "snooze", "to_focus", "to_bundle", "to_archive")
THREAD_LIMIT = 80
BATCH_MAX = 200
_SYNC_CACHE_TTL = 25.0
_sync_watermark_cache: dict[str, tuple[float, tuple[Any, ...]]] = {}


def invalidate_sync_cache() -> None:
    _sync_watermark_cache.clear()


async def _db_mail_watermark(conn: asyncpg.Connection, account: str | None) -> tuple[Any, ...]:
    """极轻量单条聚合查询，精确感知任何新信/状态/规则/待办变更，避免无变化时重复全表重算与解密。"""
    if account:
        row = await conn.fetchrow(
            """SELECT
                   (SELECT count(*) FROM mail_messages WHERE account = $1) AS msg_n,
                   (SELECT max(received_at) FROM mail_messages WHERE account = $1) AS msg_max,
                   (SELECT count(*) FILTER (WHERE box = 'inbox' AND unread IS TRUE) FROM mail_messages WHERE account = $1) AS unread_n,
                   (SELECT count(*) FILTER (WHERE box = 'inbox') FROM mail_messages WHERE account = $1) AS inbox_n,
                   (SELECT count(*) FROM mail_threads WHERE account = $1) AS th_n,
                   (SELECT max(updated_at) FROM mail_threads WHERE account = $1) AS th_max,
                   (SELECT count(*) FROM mail_info WHERE account = $1) AS info_n,
                   (SELECT count(*) FILTER (WHERE done_at IS NOT NULL) FROM mail_info WHERE account = $1) AS done_n,
                   (SELECT count(*) FROM mail_sender_routes) AS sr_n,
                   (SELECT max(updated_at) FROM mail_sender_routes) AS sr_max,
                   (SELECT count(*) FROM attention_rules WHERE active) AS ar_n,
                   (SELECT max(id) FROM attention_rules WHERE active) AS ar_max""",
            account,
        )
    else:
        row = await conn.fetchrow(
            """SELECT
                   (SELECT count(*) FROM mail_messages) AS msg_n,
                   (SELECT max(received_at) FROM mail_messages) AS msg_max,
                   (SELECT count(*) FILTER (WHERE box = 'inbox' AND unread IS TRUE) FROM mail_messages) AS unread_n,
                   (SELECT count(*) FILTER (WHERE box = 'inbox') FROM mail_messages) AS inbox_n,
                   (SELECT count(*) FROM mail_threads) AS th_n,
                   (SELECT max(updated_at) FROM mail_threads) AS th_max,
                   (SELECT count(*) FROM mail_info) AS info_n,
                   (SELECT count(*) FILTER (WHERE done_at IS NOT NULL) FROM mail_info) AS done_n,
                   (SELECT count(*) FROM mail_sender_routes) AS sr_n,
                   (SELECT max(updated_at) FROM mail_sender_routes) AS sr_max,
                   (SELECT count(*) FROM attention_rules WHERE active) AS ar_n,
                   (SELECT max(id) FROM attention_rules WHERE active) AS ar_max"""
        )
    if row is None:
        return ()
    return tuple(row.values())


def thread_key_for(msg_id: str, thread_id: str = "") -> str:
    return (thread_id or "").strip() or (msg_id or "").strip()


async def sync_threads(
    conn: asyncpg.Connection,
    *,
    account: str | None = None,
    thread_key: str | None = None,
    sealer: Sealer | None = None,
    allow_watermark_skip: bool = False,
) -> None:
    """用单条 SQL 原子把 mail_messages + mail_info + mail_sender_routes + attention_rules 汇总更新进 mail_threads。
    - 修正 is_important 只计 done_at IS NULL 的未结条目，避免历史已结的煤炉/平台通知反复涌回待处理；
    - 毫秒级在 SQL 内算出每条会话的 lane（focus / bundle / archive）与 has_attachments；
    - 保留 lane_locked=true 的精确发件人/手动分流决定；
    - 当会话出现比 waiting_reply_since 更新的收信时自动清除等回复状态，出现新信时自动解除延后。"""
    if not viewer.writes_allowed():
        return
    cache_key = f"{account or '*'}|{'s' if sealer is not None else 'n'}"
    if allow_watermark_skip and thread_key is None:
        now_m = _monotonic_mod.monotonic()
        wm = await _db_mail_watermark(conn, account)
        prev = _sync_watermark_cache.get(cache_key)
        if prev is not None and (now_m - prev[0]) < _SYNC_CACHE_TTL and prev[1] == wm:
            return
    elif thread_key is None:
        _sync_watermark_cache.pop(cache_key, None)
    auto_exact = sorted(mail_triage.AUTOMATED_EXACT_DOMAINS)
    auto_base = sorted(mail_triage.AUTOMATED_BASE_DOMAINS)
    auto_kinds = sorted(mail_triage.AUTOMATED_KINDS)

    args: list[Any] = [auto_exact, auto_base, auto_kinds]
    where = ["1=1"]
    if account:
        args.append(account)
        where.append(f"m.account = ${len(args)}")
    if thread_key:
        args.append(thread_key)
        where.append(f"COALESCE(NULLIF(m.thread_id, ''), m.id) = ${len(args)}")

    await conn.execute(
        f"""INSERT INTO mail_threads(
                account, thread_key, box, unread_count, message_count,
                latest_msg_id, latest_received_at, has_action, is_important, is_direct,
                sender_domain, primary_kind, has_attachments, lane, route_rule_id, updated_at
            )
            WITH agg AS (
                SELECT
                    m.account,
                    COALESCE(NULLIF(m.thread_id, ''), m.id) AS thread_key,
                    CASE
                        WHEN BOOL_OR(m.box = 'inbox') THEN 'inbox'
                        WHEN BOOL_OR(m.box = 'archived') THEN 'archived'
                        WHEN BOOL_OR(m.box = 'spam') THEN 'spam'
                        WHEN BOOL_OR(m.box = 'sent') THEN 'sent'
                        ELSE 'trash'
                    END AS box,
                    COUNT(*) FILTER (WHERE m.box = 'inbox' AND m.unread IS TRUE)::int AS unread_count,
                    GREATEST(1, COALESCE(NULLIF(COUNT(*) FILTER (WHERE m.box <> 'trash'), 0), COUNT(*)))::int AS message_count,
                    (ARRAY_AGG(m.id ORDER BY (m.box <> 'trash') DESC, m.received_at DESC, m.id DESC))[1] AS latest_msg_id,
                    MAX(m.received_at) AS latest_received_at,
                    BOOL_OR(COALESCE(i.needs_action, false) AND i.done_at IS NULL AND m.box = 'inbox') AS has_action,
                    BOOL_OR(COALESCE(i.important, false) AND i.done_at IS NULL AND m.box = 'inbox') AS is_important,
                    BOOL_OR(
                        COALESCE(i.kind, '') = 'security'
                        AND (COALESCE(i.important, false) OR COALESCE(i.needs_action, false) OR m.unread IS TRUE)
                        AND i.done_at IS NULL AND m.box = 'inbox'
                    ) AS has_security,
                    BOOL_OR(
                        i.due IS NOT NULL
                        AND i.due >= (CURRENT_DATE - 1)
                        AND (COALESCE(i.important, false) OR COALESCE(i.needs_action, false))
                        AND COALESCE(i.kind, '') NOT IN ('promo', 'newsletter')
                        AND i.done_at IS NULL AND m.box = 'inbox'
                    ) AS has_due,
                    BOOL_OR(m.list_id = '' AND m.list_unsubscribe = '' AND m.box = 'inbox') AS is_direct,
                    LOWER(COALESCE((ARRAY_AGG(m.sender_domain ORDER BY (m.box <> 'trash') DESC, m.received_at DESC, m.id DESC))[1], '')) AS sender_domain,
                    LOWER(COALESCE((ARRAY_AGG(COALESCE(i.kind, '') ORDER BY (m.box <> 'trash') DESC, m.received_at DESC, m.id DESC))[1], '')) AS primary_kind,
                    LOWER(COALESCE((ARRAY_AGG(m.list_id ORDER BY (m.box <> 'trash') DESC, m.received_at DESC, m.id DESC))[1], '')) AS latest_list_id,
                    BOOL_OR(COALESCE(m.sealed_attachments, '') <> '' AND m.box <> 'trash') AS has_attachments
                FROM mail_messages m
                LEFT JOIN mail_info i ON i.message_id = m.id
                WHERE {' AND '.join(where)}
                GROUP BY m.account, COALESCE(NULLIF(m.thread_id, ''), m.id)
            ),
            routed AS (
                SELECT
                    a.*,
                    sr.id AS sr_id,
                    sr.route AS sr_route,
                    sr.allow_urgent AS sr_allow_urgent,
                    ar.kind AS ar_kind,
                    ar.shadow AS ar_shadow,
                    (
                        (
                            a.sender_domain LIKE '%mercari%'
                            OR a.sender_domain LIKE '%paypay%'
                            OR a.sender_domain = 'mail.yahoo.co.jp'
                            OR a.sender_domain = 'ebay.com'
                            OR a.sender_domain LIKE '%.ebay.com'
                            OR a.sender_domain LIKE 'ebay.%'
                            OR a.sender_domain LIKE '%.ebay.%'
                            OR a.sender_domain = 'fril.jp'
                            OR a.sender_domain LIKE '%.fril.jp'
                        )
                        AND a.sender_domain NOT LIKE 'members.ebay.%'
                    ) AS is_platform_dom,
                    (
                        a.sender_domain = ANY($1::text[])
                        OR a.sender_domain = ANY($2::text[])
                        OR EXISTS (
                            SELECT 1 FROM unnest($2::text[]) AS bd(d)
                            WHERE a.sender_domain LIKE '%.' || bd.d
                        )
                    ) AS is_auto_dom
                FROM agg a
                LEFT JOIN LATERAL (
                    SELECT r.id, r.route, r.allow_urgent
                    FROM mail_sender_routes r
                    WHERE r.match_type IN ('domain', 'base_domain')
                      AND a.sender_domain <> ''
                      AND (a.sender_domain = r.match_value OR a.sender_domain LIKE '%.' || r.match_value)
                    ORDER BY (r.match_type = 'domain') DESC, length(r.match_value) DESC, r.id DESC
                    LIMIT 1
                ) sr ON true
                LEFT JOIN LATERAL (
                    SELECT r.kind, r.shadow
                    FROM attention_rules r
                    WHERE r.active
                      AND (r.expires_at IS NULL OR r.expires_at > now())
                      AND r.scope IN ('mail', 'all')
                      AND r.sender_email = ''
                      AND r.keyword = ''
                      AND (r.sender_domain <> '' OR r.list_id <> '')
                      AND (
                          r.sender_domain = ''
                          OR (a.sender_domain <> '' AND (a.sender_domain = lower(r.sender_domain) OR a.sender_domain LIKE '%.' || lower(r.sender_domain)))
                      )
                      AND (
                          r.list_id = ''
                          OR (a.latest_list_id <> '' AND position(lower(r.list_id) in a.latest_list_id) > 0)
                      )
                    ORDER BY
                        CASE r.kind WHEN 'allow' THEN 0 WHEN 'mute' THEN 1 ELSE 2 END,
                        r.shadow ASC,
                        r.id ASC
                    LIMIT 1
                ) ar ON true
            )
            , projected AS (SELECT
                account, thread_key, box, unread_count, message_count,
                latest_msg_id, latest_received_at, has_action, is_important, is_direct,
                sender_domain, primary_kind, has_attachments,
                CASE
                    WHEN sr_route = 'focus' THEN 'focus'
                    WHEN sr_route IN ('bundle', 'archive') AND sr_allow_urgent AND (has_action OR has_security OR has_due) THEN 'focus'
                    WHEN sr_route = 'archive' THEN 'archive'
                    WHEN sr_route = 'bundle' THEN 'bundle'
                    WHEN ar_kind = 'allow' AND primary_kind NOT IN ('promo', 'newsletter') THEN 'focus'
                    WHEN ar_kind = 'mute' AND NOT COALESCE(ar_shadow, false) THEN 'archive'
                    WHEN ar_kind = 'quiet' THEN 'bundle'
                    WHEN has_security OR has_due THEN 'focus'
                    WHEN has_action AND primary_kind NOT IN ('promo', 'newsletter') THEN 'focus'
                    WHEN is_platform_dom THEN 'bundle'
                    WHEN primary_kind IN ('promo', 'newsletter') THEN 'bundle'
                    WHEN primary_kind IN ('school', 'deadline', 'appointment') AND NOT is_auto_dom THEN 'focus'
                    WHEN is_auto_dom OR NOT is_direct OR primary_kind = ANY($3::text[]) THEN 'bundle'
                    ELSE 'focus'
                END AS lane,
                sr_id AS route_rule_id,
                now() AS updated_at
            FROM routed)
            SELECT p.* FROM projected p LEFT JOIN mail_threads t USING (account, thread_key)
            WHERE t.thread_key IS NULL OR
                (t.box,t.unread_count,t.message_count,t.latest_msg_id,t.latest_received_at,t.has_action,
                 t.is_important,t.is_direct,t.sender_domain,t.primary_kind,t.has_attachments)
                IS DISTINCT FROM
                (p.box,p.unread_count,p.message_count,p.latest_msg_id,p.latest_received_at,p.has_action,
                 p.is_important,p.is_direct,p.sender_domain,p.primary_kind,p.has_attachments)
                OR (NOT t.lane_locked AND (t.lane,t.route_rule_id) IS DISTINCT FROM (p.lane,p.route_rule_id))
                OR t.waiting_reply_since < p.latest_received_at
            ON CONFLICT (account, thread_key) DO UPDATE SET
                box = EXCLUDED.box,
                unread_count = EXCLUDED.unread_count,
                message_count = EXCLUDED.message_count,
                latest_msg_id = EXCLUDED.latest_msg_id,
                latest_received_at = EXCLUDED.latest_received_at,
                has_action = EXCLUDED.has_action,
                is_important = EXCLUDED.is_important,
                is_direct = EXCLUDED.is_direct,
                sender_domain = EXCLUDED.sender_domain,
                primary_kind = EXCLUDED.primary_kind,
                has_attachments = EXCLUDED.has_attachments,
                lane = CASE WHEN mail_threads.lane_locked THEN mail_threads.lane ELSE EXCLUDED.lane END,
                route_rule_id = CASE WHEN mail_threads.lane_locked THEN mail_threads.route_rule_id ELSE EXCLUDED.route_rule_id END,
                snoozed_until = CASE
                    WHEN EXCLUDED.latest_received_at > mail_threads.latest_received_at
                         AND EXCLUDED.latest_msg_id <> mail_threads.latest_msg_id
                    THEN NULL
                    ELSE mail_threads.snoozed_until
                END,
                waiting_reply_since = CASE
                    WHEN mail_threads.waiting_reply_since IS NOT NULL
                         AND EXCLUDED.latest_received_at > mail_threads.waiting_reply_since
                    THEN NULL
                    ELSE mail_threads.waiting_reply_since
                END,
                waiting_reply_due = CASE
                    WHEN mail_threads.waiting_reply_since IS NOT NULL
                         AND EXCLUDED.latest_received_at > mail_threads.waiting_reply_since
                    THEN NULL
                    ELSE mail_threads.waiting_reply_due
                END,
                waiting_notified_at = CASE
                    WHEN mail_threads.waiting_reply_since IS NOT NULL
                         AND EXCLUDED.latest_received_at > mail_threads.waiting_reply_since
                    THEN NULL
                    ELSE mail_threads.waiting_notified_at
                END,
                updated_at = now()""",
        *args,
    )
    if sealer is not None:
        await _reconcile_sealed_thread_rules(conn, sealer, account=account, thread_key=thread_key)
    if thread_key is None:
        try:
            wm_after = await _db_mail_watermark(conn, account)
            _sync_watermark_cache[cache_key] = (_monotonic_mod.monotonic(), wm_after)
        except Exception:  # noqa: BLE001
            pass


async def _reconcile_sealed_thread_rules(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    account: str | None = None,
    thread_key: str | None = None,
) -> None:
    """补齐需要解封发件人/标题/摘要后才能判定的三类口径：
    1) 精确发件人分流规则（mail_sender_routes.match_type='sender'）与 attention_rules.sender_email；
    2) 值得看窗口内的真实直邮判定（过滤 noreply@）、营销信与 Yahoo!/PayPay フリマ/平台归类；
    3) 混合会话或平台来信中带安全验证/退款纠纷/硬期限/真实待办的突破保底（绝不误藏关键信）。"""
    all_routes = await mail_triage.list_sender_routes(conn)
    sr_rows = [r for r in all_routes if r.get("match_type") == "sender"]
    ar_rows = await conn.fetch(
        """SELECT kind, shadow, lower(sender_email) AS sender_email
           FROM attention_rules
           WHERE active AND (expires_at IS NULL OR expires_at > now())
             AND scope IN ('mail', 'all') AND sender_email <> '' AND keyword = ''
           ORDER BY CASE kind WHEN 'allow' THEN 0 WHEN 'mute' THEN 1 ELSE 2 END, shadow ASC, id ASC"""
    )
    sr_by_addr: dict[str, dict[str, Any]] = {}
    for r in sr_rows:
        mv = str(r["match_value"] or "").strip().lower()
        if mv and mv not in sr_by_addr:
            sr_by_addr[mv] = r
    ar_by_addr: dict[str, asyncpg.Record] = {}
    for r in ar_rows:
        em = str(r["sender_email"] or "").strip().lower()
        if em and em not in ar_by_addr:
            ar_by_addr[em] = r
    rule_domains = sorted({addr.rsplit("@", 1)[1] for addr in (*sr_by_addr, *ar_by_addr) if "@" in addr})

    t_args: list[Any] = [rule_domains]
    t_where = [
        "t.box NOT IN ('trash', 'spam')",
        f"""(
            (NOT t.lane_locked AND COALESCE(array_length($1::text[], 1), 0) > 0 AND t.sender_domain = ANY($1::text[]))
            OR (
                t.box = 'inbox'
                AND t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'
                AND (
                    (t.lane = 'focus' AND (t.is_direct OR NOT t.lane_locked))
                    OR (NOT t.lane_locked AND (t.is_important OR t.has_action))
                )
            )
        )""",
    ]
    if account:
        t_args.append(account)
        t_where.append(f"t.account = ${len(t_args)}")
    if thread_key:
        t_args.append(thread_key)
        t_where.append(f"t.thread_key = ${len(t_args)}")

    cand = await conn.fetch(
        f"""SELECT t.account, t.thread_key, t.lane, t.lane_locked, t.route_rule_id,
                   t.has_action, t.is_important, t.is_direct, t.sender_domain, t.primary_kind,
                   m.sender, m.subject, m.list_id, m.list_unsubscribe
            FROM mail_threads t
            JOIN mail_messages m ON m.id = t.latest_msg_id
            WHERE {' AND '.join(t_where)}""",
        *t_args,
    )
    if not cand:
        return

    # 批量取候选会话的未结收件消息（含混合会话中的历史关键信），避免新营销信覆盖旧安全/待办信
    today_d = clock.today()
    due_floor = today_d - timedelta(days=1)
    msg_rows = await conn.fetch(
        """SELECT m.account, COALESCE(NULLIF(m.thread_id, ''), m.id) AS thread_key,
                  m.sender, m.list_id, m.subject, m.sealed_body, m.unread,
                  i.kind, i.summary, i.action, i.order_ref, i.needs_action, i.important, i.due, i.done_at
           FROM mail_messages m
           LEFT JOIN mail_info i ON i.message_id = m.id
           WHERE m.box = 'inbox'
             AND (m.account, COALESCE(NULLIF(m.thread_id, ''), m.id)) IN (
                 SELECT a, k FROM unnest($1::text[], $2::text[]) AS u(a, k)
             )""",
        [r["account"] for r in cand],
        [r["thread_key"] for r in cand],
    )
    msgs_by_tk: dict[tuple[str, str], list[asyncpg.Record]] = {}
    for mr in msg_rows:
        msgs_by_tk.setdefault((mr["account"], mr["thread_key"]), []).append(mr)

    has_shops_cand = any(
        attention.is_mercari_shops_domain(str(r["sender_domain"] or "")) or not r["sender_domain"]
        for r in cand
    )
    all_attn_rules = await attention.list_rules(conn) if has_shops_cand else []
    hifi_orders = await attention.load_mercari_shops_hifi_orders(conn, sealer) if has_shops_cand else set()

    for row in cand:
        sender_plain = sealer.open(row["sender"]) if row["sender"] else ""
        subject_plain = sealer.open(row["subject"]) if row["subject"] else ""
        addr = parseaddr(sender_plain)[1].strip().lower()
        dom = (row["sender_domain"] or (addr.rsplit("@", 1)[1] if "@" in addr else "")).lower()
        direct_now = mailbox._is_direct_mail(list_id=row["list_id"] or "", sender=sender_plain, domain=dom)  # noqa: SLF001

        t_msgs = msgs_by_tk.get((row["account"], row["thread_key"])) or []
        critical = False
        for mr in t_msgs:
            if mr["done_at"] is not None:
                continue
            mk = str(mr["kind"] or "").strip().lower()
            msub = sealer.open(mr["subject"]) if mr["subject"] else ""
            msum = sealer.open(mr["summary"]) if mr["summary"] else ""
            mact = sealer.open(mr["action"]) if mr["action"] else ""
            m_imp = bool(mr["important"])
            m_act = bool(mr["needs_action"])
            m_unread = bool(mr["unread"])
            m_sender = sealer.open(mr["sender"]) if mr["sender"] else sender_plain
            m_addr = parseaddr(m_sender)[1].strip().lower()
            m_dom = dom or (m_addr.rsplit("@", 1)[1] if "@" in m_addr else "")
            if attention.is_mercari_shops_domain(m_dom, m_sender):
                m_list_id = str(mr["list_id"] or row["list_id"] or "")
                if attention.explicit_mail_allow_rule(
                    all_attn_rules,
                    sender=m_sender,
                    domain=m_dom,
                    list_id=m_list_id,
                    subject=msub,
                    summary=msum,
                ) is None:
                    m_oref = str(mr["order_ref"] or "")
                    m_body = ""
                    if mr["sealed_body"] and (not m_oref or m_oref.lower() not in hifi_orders):
                        try:
                            m_body = sealer.open(mr["sealed_body"])
                        except Exception:
                            m_body = ""
                    if attention.is_mercari_shops_hifi_seller_mail(
                        sender=m_sender,
                        domain=m_dom,
                        subject=msub,
                        summary=msum,
                        action=mact,
                        body=m_body,
                        kind=mk,
                        order_ref=m_oref,
                        known_hifi_orders=hifi_orders,
                    ):
                        continue
            if mail_triage.has_critical_signal(
                kind=mk,
                subject=msub,
                summary=msum,
                action=mact,
                has_action=m_act,
                has_security=(mk == "security" and (m_imp or m_act or m_unread)),
                has_due=(mr["due"] is not None and mr["due"] >= due_floor and (m_imp or m_act) and mk not in ("promo", "newsletter")),
                is_important=m_imp,
                unread=m_unread,
            ):
                critical = True
                break

        plat = mail_triage.is_ecommerce_flea_platform(dom, subject_plain)
        mkt = mail_triage.is_marketing_or_promo(
            sender_plain, dom, subject=subject_plain, primary_kind=str(row["primary_kind"] or ""),
            list_id=row["list_id"] or "", list_unsubscribe=row["list_unsubscribe"] or "",
        )

        new_lane = str(row["lane"] or "focus")
        new_rid = row["route_rule_id"]
        if not row["lane_locked"]:
            sr = sr_by_addr.get(addr) or mail_triage.match_sender_route(all_routes, sender_email=addr, domain=dom)
            ar = ar_by_addr.get(addr)
            if sr is not None:
                new_rid = int(sr["id"])
                if sr["route"] == "focus":
                    new_lane = "focus"
                elif sr.get("allow_urgent") and critical:
                    new_lane = "focus"
                elif sr["route"] == "archive":
                    new_lane = "archive"
                else:
                    new_lane = "bundle"
            elif ar is not None:
                if ar["kind"] == "allow" and (str(row["primary_kind"] or "").lower() not in ("promo", "newsletter") or critical):
                    new_lane = "focus"
                elif ar["kind"] == "mute" and not bool(ar["shadow"]):
                    new_lane = "archive"
                elif ar["kind"] == "quiet":
                    new_lane = "bundle"
            elif critical:
                new_lane = "focus"
            elif new_lane == "focus" and (plat or mkt):
                new_lane = "bundle"

        if new_lane != row["lane"] or new_rid != row["route_rule_id"] or bool(direct_now) != bool(row["is_direct"]):
            await conn.execute(
                """UPDATE mail_threads
                   SET lane = $3, route_rule_id = $4, is_direct = $5, updated_at = now()
                   WHERE account = $1 AND thread_key = $2""",
                row["account"], row["thread_key"], new_lane, new_rid, bool(direct_now),
            )


async def refresh_for_message(conn: asyncpg.Connection, msg_id: str) -> None:
    row = await conn.fetchrow("SELECT account, thread_id FROM mail_messages WHERE id=$1", msg_id)
    if row is None:
        return
    await sync_threads(conn, account=row["account"], thread_key=thread_key_for(msg_id, row["thread_id"] or ""))


async def mark_waiting_reply(
    conn: asyncpg.Connection,
    account: str,
    thread_key: str,
    *,
    days: int = 3,
    due: datetime | None = None,
) -> dict[str, Any]:
    """把指定会话标成「等回复」（发完信或手动标记），到期无新回信时自动唤醒。"""
    now_utc = datetime.now(timezone.utc)
    if due is None:
        d = max(1, min(int(days or 3), 60))
        due = now_utc + timedelta(days=d)
    elif due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    await sync_threads(conn, account=account, thread_key=thread_key)
    row = await conn.fetchrow(
        """INSERT INTO mail_threads(
               account, thread_key, box, unread_count, message_count, latest_msg_id,
               latest_received_at, waiting_reply_since, waiting_reply_due, waiting_notified_at, updated_at
           )
           VALUES ($1, $2, 'archived', 0, 1, '', $3, $3, $4, NULL, now())
           ON CONFLICT (account, thread_key) DO UPDATE SET
               waiting_reply_since = $3,
               waiting_reply_due = $4,
               waiting_notified_at = NULL,
               updated_at = now()
           RETURNING account, thread_key, waiting_reply_since, waiting_reply_due""",
        account, thread_key, now_utc, due,
    )
    return {
        "account": row["account"],
        "thread_key": row["thread_key"],
        "waiting_reply_since": row["waiting_reply_since"].isoformat() if row["waiting_reply_since"] else None,
        "waiting_reply_due": row["waiting_reply_due"].isoformat() if row["waiting_reply_due"] else None,
    }


def resolve_snooze_until(preset: str = "", until_iso: str = "") -> datetime:
    """按用户时区（Asia/Tokyo）解析延后时间：支持今晚/明早9点/下周一或自定义 ISO 时间。"""
    now_local = clock.now()
    if until_iso:
        try:
            dt = datetime.fromisoformat(until_iso.replace("Z", "+00:00"))
        except ValueError as exc:
            raise MailError("延后时间格式不对") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=now_local.tzinfo)
        if dt <= datetime.now(timezone.utc) + timedelta(minutes=1):
            raise MailError("延后时间必须晚于现在")
        return dt.astimezone(timezone.utc)
    p = (preset or "tomorrow").strip().lower()
    if p == "tonight":
        target = datetime.combine(now_local.date(), time(20, 0), tzinfo=now_local.tzinfo)
        if target <= now_local + timedelta(minutes=30):
            target = datetime.combine(now_local.date() + timedelta(days=1), time(9, 0), tzinfo=now_local.tzinfo)
    elif p == "tomorrow":
        target = datetime.combine(now_local.date() + timedelta(days=1), time(9, 0), tzinfo=now_local.tzinfo)
    elif p == "next_week":
        days_ahead = (7 - now_local.weekday()) % 7 or 7
        target = datetime.combine(now_local.date() + timedelta(days=days_ahead), time(9, 0), tzinfo=now_local.tzinfo)
    else:
        raise MailError("不认识的延后预设")
    return target.astimezone(timezone.utc)


def _format_thread_row(
    r: asyncpg.Record,
    sealer: Sealer,
    acct_by_email: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    sender = sealer.open(r["sender"]) if r["sender"] else ""
    subject = sealer.open(r["subject"]) if r["subject"] else "（无主题）"
    summary = sealer.open(r["summary"]) if r["summary"] else ""
    action = sealer.open(r["action"]) if r["action"] else ""
    body_snip = ""
    if not summary and not action and r["sealed_body"]:
        try:
            body_snip = " ".join(sealer.open(r["sealed_body"])[:400].split())[:160]
        except Exception:
            body_snip = ""
    name, addr = parseaddr(sender)
    dom = (r["sender_domain"] or (addr.rsplit("@", 1)[1] if "@" in addr else "")).lower()
    direct = mailbox._is_direct_mail(  # noqa: SLF001
        list_id=r["list_id"] or "",
        sender=sender,
        domain=dom,
    )
    a_meta = acct_by_email.get(r["account"]) or {}
    now_utc = datetime.now(timezone.utc)
    snoozed_until = r["snoozed_until"]
    waiting_since = r["waiting_reply_since"]
    waiting_due = r["waiting_reply_due"]
    lane = str(r["lane"] or "focus")
    # 二次兜底：仅对尚未在 SQL 中按域名识别的 yahoo.co.jp 跳蚤标题做非关键降噪，绝不覆盖混合会话中的安全/待办/重要信号
    if (
        not r["lane_locked"]
        and lane == "focus"
        and not r["has_action"]
        and not r["is_important"]
        and dom.endswith("yahoo.co.jp")
        and dom != "mail.yahoo.co.jp"
        and mail_triage.is_flea_or_paypay(dom, subject)
    ):
        lane = "bundle"
    return {
        "thread_key": r["thread_key"],
        "id": r["latest_msg_id"] or r["thread_key"],
        "latest_msg_id": r["latest_msg_id"] or "",
        "account": r["account"],
        "account_label": a_meta.get("badge_label") or r["account"],
        "account_color": a_meta.get("color_tag") or "amber",
        "can_reply": bool(a_meta.get("can_send")),
        "can_modify": bool(a_meta.get("can_modify")),
        "from": sender,
        "from_name": name or addr or dom or "未知发件人",
        "from_addr": (addr or "").lower(),
        "sender_domain": dom,
        "platform_name": mail_triage.platform_display_name(dom, name or addr),
        "subject": subject or "（无主题）",
        "snippet": summary or action or body_snip,
        "summary": summary,
        "action": action,
        "kind": r["kind"] or r["primary_kind"] or "",
        "date": r["latest_received_at"].isoformat() if r["latest_received_at"] else None,
        "box": r["box"],
        "lane": lane,
        "route_rule_id": int(r["route_rule_id"]) if r["route_rule_id"] is not None else None,
        "reviewed": r["reviewed_at"] is not None,
        "message_count": int(r["message_count"] or 1),
        "unread_count": int(r["unread_count"] or 0),
        "unread": bool(r["unread_count"] > 0) if r["msg_unread"] is not None else None,
        "has_attachments": bool(r["has_attachments"]),
        "has_action": bool(r["has_action"]),
        "is_important": bool(r["is_important"]),
        "direct": direct,
        "has_unsubscribe": bool(r["list_unsubscribe"]),
        "one_click_unsubscribe": bool(r["list_unsubscribe_post"]),
        "snoozed_until": snoozed_until.isoformat() if snoozed_until else None,
        "is_snoozed": bool(snoozed_until and snoozed_until > now_utc),
        "waiting_reply_since": waiting_since.isoformat() if waiting_since else None,
        "waiting_reply_due": waiting_due.isoformat() if waiting_due else None,
        "waiting_overdue": bool(waiting_due and waiting_due <= now_utc),
    }


async def _hydrate_outbound_only_waiting(
    conn: asyncpg.Connection,
    sealer: Sealer,
    r: asyncpg.Record,
    acct_by_email: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """发出去的新信（尚无来信入库）挂在「等回复」列表时的展示行。"""
    tk = str(r["thread_key"])
    outbox_row = None
    if tk.startswith("outbox:") and tk[7:].isdigit():
        outbox_row = await conn.fetchrow("SELECT * FROM mail_outbox WHERE id=$1", int(tk[7:]))
    if outbox_row is None:
        outbox_row = await conn.fetchrow(
            "SELECT * FROM mail_outbox WHERE account=$1 AND thread_id=$2 ORDER BY id DESC LIMIT 1",
            r["account"], tk,
        )
    subject = sealer.open(outbox_row["subject"]) if outbox_row else "（已发邮件）"
    to_list = list(outbox_row["to_addrs"]) if outbox_row else []
    body_snip = " ".join(sealer.open(outbox_row["body"])[:300].split())[:140] if outbox_row else ""
    a_meta = acct_by_email.get(r["account"]) or {}
    now_utc = datetime.now(timezone.utc)
    waiting_since = r["waiting_reply_since"]
    waiting_due = r["waiting_reply_due"]
    return {
        "thread_key": tk,
        "id": tk,
        "latest_msg_id": "",
        "account": r["account"],
        "account_label": a_meta.get("badge_label") or r["account"],
        "account_color": a_meta.get("color_tag") or "amber",
        "can_reply": bool(a_meta.get("can_send")),
        "can_modify": bool(a_meta.get("can_modify")),
        "from": ", ".join(to_list),
        "from_name": f"发给 {to_list[0]}" if to_list else "发出的邮件",
        "from_addr": parseaddr(to_list[0])[1].lower() if to_list else "",
        "sender_domain": "",
        "platform_name": "发出的邮件",
        "subject": subject or "（无主题）",
        "snippet": body_snip or "等待对方回复",
        "summary": "",
        "action": "",
        "kind": "outbound",
        "date": (waiting_since or r["latest_received_at"]).isoformat(),
        "box": r["box"],
        "lane": "focus",
        "route_rule_id": None,
        "reviewed": True,
        "message_count": 1,
        "unread_count": 0,
        "unread": False,
        "has_attachments": False,
        "has_action": False,
        "is_important": False,
        "direct": True,
        "has_unsubscribe": False,
        "one_click_unsubscribe": False,
        "snoozed_until": None,
        "is_snoozed": False,
        "waiting_reply_since": waiting_since.isoformat() if waiting_since else None,
        "waiting_reply_due": waiting_due.isoformat() if waiting_due else None,
        "waiting_overdue": bool(waiting_due and waiting_due <= now_utc),
        "finance_links": {"transactions": [], "subscriptions": []},
    }


async def _list_bundle_clusters(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    account: str | None = None,
    unread_only: bool = False,
    has_attachment: bool = False,
) -> list[dict[str, Any]]:
    """把「自动聚合（bundle）」车道里的会话按发件平台域名折叠成清爽的平台簇。"""
    args: list[Any] = []
    where = [
        "t.box = 'inbox'",
        "(t.snoozed_until IS NULL OR t.snoozed_until <= now())",
        "t.lane = 'bundle'",
    ]
    if account:
        args.append(account)
        where.append(f"t.account = ${len(args)}")
    if unread_only:
        where.append("t.unread_count > 0")
    if has_attachment:
        where.append("t.has_attachments IS TRUE")

    rows = await conn.fetch(
        f"""WITH grouped AS (
                SELECT
                    COALESCE(NULLIF(t.sender_domain, ''), 'unknown') AS grp_domain,
                    COUNT(*)::int AS thread_count,
                    COALESCE(SUM(t.message_count), 0)::int AS message_count,
                    COUNT(*) FILTER (WHERE t.unread_count > 0)::int AS unread_threads,
                    COALESCE(SUM(t.unread_count), 0)::int AS unread_messages,
                    COUNT(*) FILTER (WHERE t.has_action)::int AS action_threads,
                    MAX(t.latest_received_at) AS latest_at,
                    (ARRAY_AGG(t.latest_msg_id ORDER BY t.latest_received_at DESC, t.thread_key DESC))[1] AS sample_msg_id,
                    (ARRAY_AGG(t.primary_kind ORDER BY t.latest_received_at DESC, t.thread_key DESC))[1] AS top_kind
                FROM mail_threads t
                WHERE {' AND '.join(where)}
                GROUP BY COALESCE(NULLIF(t.sender_domain, ''), 'unknown')
            )
            SELECT g.*, m.sender, m.subject, i.summary,
                   sr.id AS route_id, sr.route AS user_route, sr.allow_urgent AS route_allow_urgent, sr.display_name AS route_label
            FROM grouped g
            LEFT JOIN mail_messages m ON m.id = g.sample_msg_id
            LEFT JOIN mail_info i ON i.message_id = g.sample_msg_id
            LEFT JOIN LATERAL (
                SELECT r.id, r.route, r.allow_urgent, r.display_name
                FROM mail_sender_routes r
                WHERE r.match_type IN ('domain', 'base_domain')
                  AND (g.grp_domain = r.match_value OR g.grp_domain LIKE '%.' || r.match_value)
                ORDER BY (r.match_type = 'domain') DESC, length(r.match_value) DESC, r.id DESC
                LIMIT 1
            ) sr ON true
            ORDER BY (g.unread_threads > 0) DESC, g.thread_count DESC, g.latest_at DESC
            LIMIT 80""",
        *args,
    )

    def _fmt() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in rows:
            dom = r["grp_domain"]
            sender_plain = sealer.open(r["sender"]) if r["sender"] else ""
            sname, _ = parseaddr(sender_plain)
            subj = sealer.open(r["subject"]) if r["subject"] else "（无主题）"
            summ = sealer.open(r["summary"]) if r["summary"] else ""
            disp = (r["route_label"] or "").strip() or mail_triage.platform_display_name(dom, sname)
            out.append({
                "domain": dom,
                "display_name": disp,
                "thread_count": int(r["thread_count"] or 0),
                "message_count": int(r["message_count"] or 0),
                "unread_count": int(r["unread_threads"] or 0),
                "unread_messages": int(r["unread_messages"] or 0),
                "action_threads": int(r["action_threads"] or 0),
                "latest_at": r["latest_at"].isoformat() if r["latest_at"] else None,
                "latest_subject": subj,
                "latest_snippet": summ or subj,
                "kind": r["top_kind"] or "",
                "route": r["user_route"] or "bundle",
                "route_id": int(r["route_id"]) if r["route_id"] is not None else None,
                "allow_urgent": bool(r["route_allow_urgent"]) if r["route_id"] is not None else False,
            })
        return out

    return await anyio.to_thread.run_sync(_fmt)


async def list_threads(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    tab: str = "todo",
    account: str | None = None,
    q: str = "",
    limit: int = THREAD_LIMIT,
    offset: int = 0,
    unread_only: bool = False,
    has_attachment: bool = False,
    domain: str = "",
    grouped: bool = False,
) -> dict[str, Any]:
    """按会话列出收件箱：支持重点收件（todo/focus）、未读、等回复、已延后、自动聚合（含平台簇）、
    账单物流、学校日程、已分流存档、全部收件以及跨全历史盲索引搜索与分页。"""
    tab = tab if tab in TABS else "todo"
    canonical_tab = "todo" if tab == "focus" else tab
    lim = max(1, min(int(limit or THREAD_LIMIT), 200))
    off = max(0, int(offset or 0))
    dom_filter = (domain or "").strip().lower()
    account_arg: str | None = None
    if account and account.strip() and account.strip().lower() not in ("all", "聚合"):
        account_arg = account.strip()

    await sync_threads(conn, account=account_arg, sealer=sealer, allow_watermark_skip=True)
    acct_list = await mailbox.accounts(conn)
    acct_by_email = {a["email"]: a for a in acct_list}

    # 1) 全视图角标计数 + 各账号实时未读数（消除逐行相关子查询与多次往返，单次聚合完成）
    school_excluded_domains = sorted(mail_triage.COMMERCE_SHIPPING_BASE_DOMAINS | mail_triage.AUTOMATED_EXACT_DOMAINS)
    c_args: list[Any] = [list(mail_triage.FINANCE_KINDS), list(mail_triage.SCHOOL_KINDS), school_excluded_domains]
    c_where = "1=1"
    m_acct_filter = ""
    if account_arg:
        c_args.append(account_arg)
        c_where = f"t.account = ${len(c_args)}"
        m_acct_filter = f" AND sm.account = ${len(c_args)}"
    school_clean_cond = (
        "t.box NOT IN ('trash', 'spam') AND t.lane <> 'archive' "
        "AND t.primary_kind = ANY($2::text[]) "
        "AND ("
        "  t.primary_kind = 'school' "
        "  OR ("
        "    t.lane = 'focus' "
        "    AND NOT EXISTS ("
        "      SELECT 1 FROM unnest($3::text[]) AS ex(d) "
        "      WHERE lower(t.sender_domain) = ex.d OR lower(t.sender_domain) LIKE '%.' || ex.d"
        "    )"
        "  )"
        ")"
    )
    cnt_row = await conn.fetchrow(
        f"""SELECT
                COUNT(*) FILTER (
                    WHERE t.box = 'inbox' AND (t.snoozed_until IS NULL OR t.snoozed_until <= now())
                      AND t.lane = 'focus'
                      AND (
                          t.has_action OR t.is_important OR (t.unread_count > 0 AND t.is_direct)
                          OR EXISTS (SELECT 1 FROM mail_sender_routes sr WHERE sr.id = t.route_rule_id AND sr.route = 'focus')
                      )
                      AND t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'
                )::int AS todo_cnt,
                COUNT(*) FILTER (
                    WHERE t.box = 'inbox' AND (t.snoozed_until IS NULL OR t.snoozed_until <= now())
                      AND t.lane <> 'archive'
                      AND t.unread_count > 0
                )::int AS unread_cnt,
                COUNT(*) FILTER (WHERE t.waiting_reply_since IS NOT NULL)::int AS waiting_cnt,
                COUNT(*) FILTER (WHERE t.snoozed_until IS NOT NULL AND t.snoozed_until > now())::int AS snoozed_cnt,
                COUNT(*) FILTER (
                    WHERE t.box = 'inbox' AND (t.snoozed_until IS NULL OR t.snoozed_until <= now())
                      AND t.lane = 'bundle'
                )::int AS bundle_cnt,
                COUNT(DISTINCT NULLIF(t.sender_domain, '')) FILTER (
                    WHERE t.box = 'inbox' AND (t.snoozed_until IS NULL OR t.snoozed_until <= now())
                      AND t.lane = 'bundle'
                )::int AS bundle_platforms,
                COUNT(*) FILTER (
                    WHERE t.box NOT IN ('trash', 'spam') AND t.primary_kind = ANY($1::text[])
                )::int AS finance_cnt,
                COUNT(*) FILTER (
                    WHERE {school_clean_cond}
                )::int AS school_cnt,
                COUNT(*) FILTER (
                    WHERE t.box NOT IN ('trash', 'spam') AND t.lane = 'archive'
                )::int AS archived_noise_cnt,
                (
                    SELECT COUNT(DISTINCT (sm.account, COALESCE(NULLIF(sm.thread_id, ''), sm.id)))::int
                    FROM mail_messages sm
                    WHERE sm.box = 'sent'{m_acct_filter}
                ) AS sent_cnt,
                (
                    SELECT COUNT(DISTINCT (sm.account, COALESCE(NULLIF(sm.thread_id, ''), sm.id)))::int
                    FROM mail_messages sm
                    WHERE sm.box = 'spam'{m_acct_filter}
                ) AS spam_cnt,
                (
                    SELECT COUNT(DISTINCT (sm.account, COALESCE(NULLIF(sm.thread_id, ''), sm.id)))::int
                    FROM mail_messages sm
                    WHERE sm.box = 'trash'{m_acct_filter}
                ) AS trash_cnt,
                COUNT(*) FILTER (
                    WHERE t.box = 'inbox' AND (t.snoozed_until IS NULL OR t.snoozed_until <= now())
                      AND t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'
                )::int AS all_cnt,
                (SELECT count(*)::int FROM mail_outbox WHERE status='pending') AS pending_outbox,
                (SELECT count(*)::int FROM mail_outbox WHERE status='draft') AS draft_outbox,
                (
                    (SELECT count(*)::int FROM mail_sender_routes)
                    + (SELECT count(*)::int FROM attention_rules WHERE active AND scope IN ('mail', 'all'))
                ) AS shield_rules
            FROM mail_threads t
            WHERE {c_where}""",
        *c_args,
    )
    pending_outbox = int(cnt_row["pending_outbox"] or 0) if cnt_row else 0
    draft_outbox = int(cnt_row["draft_outbox"] or 0) if cnt_row else 0
    shield_rules = int(cnt_row["shield_rules"] or 0) if cnt_row else 0
    per_acct_rows = await conn.fetch(
        """SELECT account, COUNT(*) FILTER (WHERE box='inbox' AND unread_count > 0 AND lane <> 'archive')::int AS unread_n,
                  COUNT(*) FILTER (WHERE box='inbox' AND unread_count > 0 AND lane = 'focus')::int AS focus_unread_n
           FROM mail_threads
           GROUP BY account"""
    )
    per_account_unread = {r["account"]: int(r["unread_n"] or 0) for r in per_acct_rows}
    for a in acct_list:
        a["unread_count"] = per_account_unread.get(a["email"], 0)

    counts = {
        "todo": int(cnt_row["todo_cnt"] or 0),
        "focus": int(cnt_row["todo_cnt"] or 0),
        "unread": int(cnt_row["unread_cnt"] or 0),
        "waiting": int(cnt_row["waiting_cnt"] or 0),
        "snoozed": int(cnt_row["snoozed_cnt"] or 0),
        "bundle": int(cnt_row["bundle_cnt"] or 0),
        "bundle_platforms": int(cnt_row["bundle_platforms"] or 0),
        "finance": int(cnt_row["finance_cnt"] or 0),
        "school": int(cnt_row["school_cnt"] or 0),
        "archived_noise": int(cnt_row["archived_noise_cnt"] or 0),
        "sent": int(cnt_row["sent_cnt"] or 0),
        "spam": int(cnt_row["spam_cnt"] or 0),
        "trash": int(cnt_row["trash_cnt"] or 0),
        "all": int(cnt_row["all_cnt"] or 0),
        "pending_outbox": pending_outbox,
        "draft_outbox": draft_outbox,
        "shield_rules": shield_rules,
    }

    q_clean = (q or "").strip()[:100]
    search_meta: dict[str, Any] = {}
    threads: list[dict[str, Any]] = []
    clusters: list[dict[str, Any]] = []
    has_more = False

    if q_clean:
        got = await mailbox.aggregate_inbox(conn, sealer, filt="all", account=account_arg, limit=min(200, (off + lim) * 2), q=q_clean)
        search_meta = {
            k: got[k]
            for k in ("q", "search_window_days", "search_scanned", "search_truncated", "search_indexed")
            if k in got
        }
        seen_keys: set[tuple[str, str]] = set()
        key_pairs: list[tuple[str, str]] = []
        for m in got["messages"]:
            tk = thread_key_for(m["id"], m.get("thread_id") or "")
            pair = (m["account"], tk)
            if pair not in seen_keys:
                seen_keys.add(pair)
                key_pairs.append(pair)
        page_pairs = key_pairs[off : off + lim]
        has_more = len(key_pairs) > off + lim
        if page_pairs:
            t_rows = await conn.fetch(
                """SELECT t.*, m.sender_domain, m.subject, m.sender, m.sealed_body, m.list_id,
                          m.unread AS msg_unread, m.list_unsubscribe, m.list_unsubscribe_post,
                          i.summary, CASE WHEN i.done_at IS NULL AND i.needs_action AND m.box = 'inbox' THEN i.action END AS action, i.kind
                   FROM mail_threads t
                   LEFT JOIN mail_messages m ON m.id = t.latest_msg_id
                   LEFT JOIN mail_info i ON i.message_id = t.latest_msg_id
                   WHERE (t.account, t.thread_key) IN (
                       SELECT a, k FROM unnest($1::text[], $2::text[]) AS u(a, k)
                   )""",
                [p[0] for p in page_pairs],
                [p[1] for p in page_pairs],
            )
            by_pair = {(r["account"], r["thread_key"]): r for r in t_rows}

            def _fmt_search() -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                for pair in page_pairs:
                    r = by_pair.get(pair)
                    if r is not None:
                        item = _format_thread_row(r, sealer, acct_by_email)
                        if unread_only and not item["unread"]:
                            continue
                        if has_attachment and not item["has_attachments"]:
                            continue
                        if dom_filter and item["sender_domain"] != dom_filter:
                            continue
                        out.append(item)
                return out

            threads = await anyio.to_thread.run_sync(_fmt_search)
    else:
        if canonical_tab == "bundle" and grouped and not dom_filter:
            clusters = await _list_bundle_clusters(
                conn, sealer, account=account_arg, unread_only=unread_only, has_attachment=has_attachment,
            )

        args: list[Any] = []
        where: list[str] = []
        order_sql = "t.latest_received_at DESC"
        fetch_lim = lim + 1
        if account_arg:
            args.append(account_arg)
            where.append(f"t.account = ${len(args)}")
        if dom_filter:
            args.append(dom_filter)
            where.append(f"t.sender_domain = ${len(args)}")
        if unread_only:
            where.append("t.unread_count > 0")
        if has_attachment:
            where.append("t.has_attachments IS TRUE")

        if canonical_tab == "todo":
            where.append("t.box = 'inbox'")
            where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
            where.append("t.lane = 'focus'")
            where.append(
                "(t.has_action OR t.is_important OR (t.unread_count > 0 AND t.is_direct)"
                " OR EXISTS (SELECT 1 FROM mail_sender_routes sr WHERE sr.id = t.route_rule_id AND sr.route = 'focus'))"
            )
            where.append(f"t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'")
            order_sql = "(t.has_action OR t.is_important) DESC, t.latest_received_at DESC"
            fetch_lim = min(300, lim * 2 + 1)
        elif canonical_tab == "unread":
            where.append("t.box = 'inbox'")
            where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
            where.append("t.lane <> 'archive'")
            where.append("t.unread_count > 0")
            order_sql = "(t.lane = 'focus') DESC, t.latest_received_at DESC"
        elif canonical_tab == "waiting":
            where.append("t.waiting_reply_since IS NOT NULL")
            order_sql = "t.waiting_reply_due ASC NULLS LAST, t.waiting_reply_since DESC"
        elif canonical_tab == "snoozed":
            where.append("t.snoozed_until IS NOT NULL AND t.snoozed_until > now()")
            order_sql = "t.snoozed_until ASC"
        elif canonical_tab == "bundle":
            where.append("t.box = 'inbox'")
            where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
            where.append("t.lane = 'bundle'")
            order_sql = "t.latest_received_at DESC"
        elif canonical_tab == "finance":
            where.append("t.box NOT IN ('trash', 'spam')")
            args.append(list(mail_triage.FINANCE_KINDS))
            where.append(f"t.primary_kind = ANY(${len(args)}::text[])")
            order_sql = "t.latest_received_at DESC"
        elif canonical_tab == "school":
            where.append("t.box NOT IN ('trash', 'spam')")
            where.append("t.lane <> 'archive'")
            args.append(list(mail_triage.SCHOOL_KINDS))
            sk_p = len(args)
            args.append(school_excluded_domains)
            ex_p = len(args)
            where.append(f"t.primary_kind = ANY(${sk_p}::text[])")
            where.append(
                f"(t.primary_kind = 'school' OR (t.lane = 'focus' AND NOT EXISTS ("
                f"SELECT 1 FROM unnest(${ex_p}::text[]) AS ex(d) "
                f"WHERE lower(t.sender_domain) = ex.d OR lower(t.sender_domain) LIKE '%.' || ex.d)))"
            )
            order_sql = "t.latest_received_at DESC"
        elif canonical_tab == "archived_noise":
            where.append("t.box NOT IN ('trash', 'spam')")
            where.append("t.lane = 'archive'")
            order_sql = "t.latest_received_at DESC"
        elif canonical_tab == "sent":
            where.append(
                "EXISTS (SELECT 1 FROM mail_messages sm WHERE sm.account = t.account "
                "AND COALESCE(NULLIF(sm.thread_id, ''), sm.id) = t.thread_key AND sm.box = 'sent')"
            )
            order_sql = "t.latest_received_at DESC"
        elif canonical_tab == "spam":
            where.append(
                "EXISTS (SELECT 1 FROM mail_messages sm WHERE sm.account = t.account "
                "AND COALESCE(NULLIF(sm.thread_id, ''), sm.id) = t.thread_key AND sm.box = 'spam')"
            )
            order_sql = "t.latest_received_at DESC"
        elif canonical_tab == "trash":
            where.append(
                "EXISTS (SELECT 1 FROM mail_messages sm WHERE sm.account = t.account "
                "AND COALESCE(NULLIF(sm.thread_id, ''), sm.id) = t.thread_key AND sm.box = 'trash')"
            )
            order_sql = "t.latest_received_at DESC"
        else:  # all
            where.append("t.box = 'inbox'")
            where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
            where.append(f"t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'")
            order_sql = "t.latest_received_at DESC"

        args.append(fetch_lim)
        lim_p = len(args)
        args.append(off)
        off_p = len(args)
        rows = await conn.fetch(
            f"""SELECT t.*, m.sender_domain AS msg_domain, m.subject, m.sender, m.sealed_body, m.list_id,
                       m.unread AS msg_unread, m.list_unsubscribe, m.list_unsubscribe_post,
                       i.summary, CASE WHEN i.done_at IS NULL AND i.needs_action AND m.box = 'inbox' THEN i.action END AS action, i.kind
                FROM mail_threads t
                LEFT JOIN mail_messages m ON m.id = t.latest_msg_id
                LEFT JOIN mail_info i ON i.message_id = t.latest_msg_id
                WHERE {' AND '.join(where)}
                ORDER BY {order_sql}
                LIMIT ${lim_p} OFFSET ${off_p}""",
            *args,
        )

        msg_rows = [r for r in rows if r["latest_msg_id"]]
        outbound_only_rows = [r for r in rows if not r["latest_msg_id"]]

        def _fmt_rows() -> tuple[list[dict[str, Any]], bool]:
            out: list[dict[str, Any]] = []
            for r in msg_rows:
                item = _format_thread_row(r, sealer, acct_by_email)
                if canonical_tab == "todo":
                    if item["lane"] != "focus":
                        continue
                    if not (item["has_action"] or item["is_important"] or (item["unread_count"] > 0 and item["direct"]) or item["route_rule_id"] is not None):
                        continue
                out.append(item)
            if canonical_tab == "todo":
                out.sort(key=lambda x: x["date"] or "", reverse=True)
            more = len(out) > lim
            return out[:lim], more

        threads, has_more = await anyio.to_thread.run_sync(_fmt_rows)
        if canonical_tab == "waiting" and outbound_only_rows:
            for r in outbound_only_rows:
                if len(threads) >= lim:
                    has_more = True
                    break
                threads.append(await _hydrate_outbound_only_waiting(conn, sealer, r, acct_by_email))
        if canonical_tab == "todo" and off == 0 and not unread_only and not has_attachment and not dom_filter and not has_more:
            counts["todo"] = len(threads)
            counts["focus"] = len(threads)

    with_ids = [t for t in threads if t.get("latest_msg_id")]
    if with_ids:
        await mailbox._attach_finance_links(conn, with_ids)  # noqa: SLF001
    for t in threads:
        t.setdefault("finance_links", {"transactions": [], "subscriptions": []})

    unread_known = any(t["unread"] is not None for t in threads) if threads else True
    return {
        "threads": threads,
        "messages": threads,
        "clusters": clusters,
        "counts": counts,
        "per_account_unread": per_account_unread,
        "tab": tab,
        "offset": off,
        "limit": lim,
        "has_more": has_more,
        "unread_known": unread_known,
        "source": "local",
        "cached": True,
        **search_meta,
    }


async def _build_sender_profile(
    conn: asyncpg.Connection,
    latest_in: dict[str, Any],
    th_row: asyncpg.Record | None,
) -> dict[str, Any]:
    """生成当前会话发件人的门卫画像，供阅读页顶部「读过即筛」分流条使用。"""
    from_addr = str(latest_in.get("from_addr") or "").strip().lower()
    from_str = str(latest_in.get("from") or "")
    from_name = str(latest_in.get("from_name") or from_addr or "发件人")
    dom = (
        (th_row["sender_domain"] if th_row and th_row["sender_domain"] else "")
        or (from_addr.rsplit("@", 1)[1] if "@" in from_addr else "")
    ).lower()
    bd = mail_triage.base_domain(dom) if dom else ""
    routes = await mail_triage.list_sender_routes(conn)
    cur_route = mail_triage.match_sender_route(routes, sender_email=from_addr, domain=dom)

    stats_row = await conn.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE box='inbox')::int AS inbox_n,
                  COUNT(*) FILTER (WHERE box='inbox' AND unread_count > 0)::int AS unread_n,
                  COUNT(*) FILTER (WHERE box='inbox' AND has_action)::int AS action_n,
                  COALESCE(SUM(message_count) FILTER (WHERE box='inbox'), 0)::int AS msg_n
           FROM mail_threads
           WHERE sender_domain = $1 AND $1 <> ''""",
        dom,
    )
    inbox_n = int(stats_row["inbox_n"] or 0) if stats_row else 0
    unread_n = int(stats_row["unread_n"] or 0) if stats_row else 0
    action_n = int(stats_row["action_n"] or 0) if stats_row else 0
    msg_n = int(stats_row["msg_n"] or 0) if stats_row else 0

    rec_route, rec_reason = mail_triage.recommend_sender_route(
        domain=dom,
        sender=from_str,
        inbox_count=max(inbox_n, msg_n),
        has_action_count=action_n,
        list_id=str(latest_in.get("list_id") or ""),
        list_unsubscribe=str(latest_in.get("list_unsubscribe") or ""),
        primary_kind=str(th_row["primary_kind"] if th_row else ""),
    )
    return {
        "domain": dom,
        "base_domain": bd,
        "sender_email": from_addr,
        "sender_name": from_name,
        "platform_name": mail_triage.platform_display_name(dom, from_name),
        "inbox_thread_count": inbox_n,
        "inbox_message_count": msg_n,
        "unread_thread_count": unread_n,
        "action_thread_count": action_n,
        "current_route": cur_route,
        "effective_lane": str(th_row["lane"] if th_row else "focus"),
        "is_automated": mail_triage.is_automated_sender(
            from_str,
            dom,
            list_id=str(latest_in.get("list_id") or ""),
            list_unsubscribe=str(latest_in.get("list_unsubscribe") or ""),
        ),
        "reviewed": bool(th_row and th_row["reviewed_at"] is not None),
        "recommended_route": rec_route,
        "recommended_reason": rec_reason,
    }


async def get_thread_detail(
    http: httpx.AsyncClient,
    conn: asyncpg.Connection,
    sealer: Sealer,
    thread_key: str,
    *,
    account: str | None = None,
    target_msg_id: str | None = None,
    show_images: bool = False,
) -> dict[str, Any]:
    """读一整条会话的时间线：合并同会话内的全部收信（旧→新）与本地发件箱（已发/待发），
    返回发件人门卫画像（sender_profile）并记录首次阅读时间（reviewed_at）。
    支持传入 thread_key 或具体 message_id（及显式 target_msg_id）；指定 account 时严格只在该账号内查找，绝不跨账号误开。"""
    tk = (thread_key or "").strip()
    focus_mid = (target_msg_id or "").strip()
    if not tk and not focus_mid:
        raise MailError("会话编号不能为空")
    want_acct = (account or "").strip()
    if want_acct.lower() in ("", "all", "聚合"):
        want_acct = ""

    rows: list[asyncpg.Record] = []
    outbox_rows: list[asyncpg.Record] = []
    resolved_account = ""
    resolved_tk = tk or focus_mid
    fallback_live_msg: dict[str, Any] | None = None

    if tk.startswith("outbox:") and tk[7:].isdigit():
        ob = await conn.fetchrow("SELECT * FROM mail_outbox WHERE id=$1", int(tk[7:]))
        if ob is not None and (not want_acct or ob["account"].lower() == want_acct.lower()):
            outbox_rows = [ob]
            resolved_account = ob["account"]
    else:
        seed: asyncpg.Record | None = None
        for cand_mid in [x for x in (focus_mid, tk) if x]:
            if want_acct:
                seed = await conn.fetchrow(
                    "SELECT * FROM mail_messages WHERE id=$1 AND lower(account)=lower($2) LIMIT 1",
                    cand_mid, want_acct,
                )
            else:
                seed = await conn.fetchrow("SELECT * FROM mail_messages WHERE id=$1 LIMIT 1", cand_mid)
            if seed is not None:
                focus_mid = seed["id"]
                break

        if seed is not None:
            resolved_account = seed["account"]
            resolved_tk = thread_key_for(seed["id"], seed["thread_id"] or "")
            if seed["box"] == "trash":
                rows = list(await conn.fetch(
                    """SELECT * FROM mail_messages
                       WHERE account=$1 AND COALESCE(NULLIF(thread_id, ''), id) = $2
                       ORDER BY received_at ASC, id ASC""",
                    resolved_account, resolved_tk,
                ))
            else:
                rows = list(await conn.fetch(
                    """SELECT * FROM mail_messages
                       WHERE account=$1 AND COALESCE(NULLIF(thread_id, ''), id) = $2 AND box <> 'trash'
                       ORDER BY received_at ASC, id ASC""",
                    resolved_account, resolved_tk,
                ))
        elif focus_mid:
            # 显式指定了目标原信 message_id 但在本地 mail_messages 未找到：
            # 绝不默默回落到同会话的其他信，直接走严格按账号回源（找不到则明确报错）。
            resolved_account = want_acct
        else:
            lookup_tk = tk
            args: list[Any] = [lookup_tk]
            where = ["COALESCE(NULLIF(thread_id, ''), id) = $1", "box <> 'trash'"]
            if want_acct:
                args.append(want_acct)
                where.append(f"lower(account) = lower(${len(args)})")
            rows = list(await conn.fetch(
                f"SELECT * FROM mail_messages WHERE {' AND '.join(where)} ORDER BY received_at ASC, id ASC",
                *args,
            ))
            if not rows:
                args2: list[Any] = [lookup_tk]
                w2 = ["COALESCE(NULLIF(thread_id, ''), id) = $1"]
                if want_acct:
                    args2.append(want_acct)
                    w2.append(f"lower(account) = lower(${len(args2)})")
                rows = list(await conn.fetch(
                    f"SELECT * FROM mail_messages WHERE {' AND '.join(w2)} ORDER BY received_at ASC, id ASC",
                    *args2,
                ))
            if rows:
                resolved_account = rows[-1]["account"]
                rows = [r for r in rows if r["account"] == resolved_account]
                resolved_tk = thread_key_for(rows[-1]["id"], rows[-1]["thread_id"] or "")
            else:
                resolved_account = want_acct

        if resolved_account:
            await sync_threads(conn, account=resolved_account, thread_key=resolved_tk)

        if rows:
            mids = [r["id"] for r in rows]
            outbox_rows = list(await conn.fetch(
                """SELECT * FROM mail_outbox
                   WHERE account=$1 AND status IN ('sent', 'pending', 'sending', 'unknown', 'failed')
                     AND ((thread_id <> '' AND thread_id = $2) OR reply_to = ANY($3::text[]))
                   ORDER BY coalesce(sent_at, created_at) ASC, id ASC""",
                resolved_account, resolved_tk, mids,
            ))
        elif resolved_account and not focus_mid:
            outbox_rows = list(await conn.fetch(
                """SELECT * FROM mail_outbox
                   WHERE account=$1 AND thread_id=$2 AND status IN ('sent', 'pending', 'sending', 'unknown', 'failed')
                   ORDER BY coalesce(sent_at, created_at) ASC, id ASC""",
                resolved_account, resolved_tk,
            ))

        # 本地 mail_messages 缺失但显式带了目标 message_id（或为 IMAP ID）时，严格按目标账号尝试一次回源读原信；
        # 回源也找不到则明确报错，绝不降级或误开其他信。
        if not rows and not outbox_rows:
            live_mid = focus_mid or (tk if mail.parse_imap_id_full(tk) is not None else "")
            if live_mid:
                fallback_live_msg = await mailbox.read_for_user(
                    http, conn, sealer, live_mid, want_acct or None, show_images=show_images,
                )
                resolved_account = str(fallback_live_msg.get("account") or want_acct or "")
                resolved_tk = thread_key_for(str(fallback_live_msg.get("id") or live_mid), str(fallback_live_msg.get("thread_id") or ""))
                focus_mid = str(fallback_live_msg.get("id") or live_mid)

    if not rows and not outbox_rows and fallback_live_msg is None:
        if want_acct:
            raise MailError(f"在 {want_acct} 里找不到这封原信（可能已删除或尚未同步）")
        raise MailError("找不到这封原信（可能已删除或尚未同步）")

    timeline: list[dict[str, Any]] = []
    owner_acct = await conn.fetchrow("SELECT * FROM mail_accounts WHERE lower(email)=lower($1)", resolved_account) if resolved_account else None
    if owner_acct is not None:
        resolved_account = owner_acct["email"]
    primary_email = await mail.primary_setting(conn)
    acct_label, acct_color = mail.account_badge(owner_acct, primary=(owner_acct["email"] == primary_email)) if owner_acct else (resolved_account, "amber")

    info_by_mid: dict[str, dict[str, Any]] = {}
    if rows:
        info_rows = await conn.fetch(
            """SELECT message_id, kind, summary, action, due, important, needs_action, done_at
               FROM mail_info
               WHERE message_id = ANY($1::text[])""",
            [r["id"] for r in rows],
        )
        for ir in info_rows:
            info_by_mid[ir["message_id"]] = {
                "kind": str(ir["kind"] or ""),
                "summary": sealer.open(ir["summary"]) if ir["summary"] else "",
                "action": sealer.open(ir["action"]) if ir["action"] else "",
                "due": ir["due"].isoformat() if ir["due"] else None,
                "important": bool(ir["important"]) and ir["done_at"] is None,
                "needs_action": bool(ir["needs_action"]) and ir["done_at"] is None,
                "done": ir["done_at"] is not None,
            }

    last_idx = len(rows) - 1
    for idx, r in enumerate(rows):
        if idx == last_idx or (focus_mid and r["id"] == focus_mid):
            m = await mailbox.read_for_user(http, conn, sealer, r["id"], r["account"], show_images=show_images)
        else:
            m = mailbox._local(r, sealer) if r["sealed_body"] else {  # noqa: SLF001
                "id": r["id"], "thread_id": r["thread_id"] or "",
                "from": sealer.open(r["sender"]) or r["sender_domain"],
                "from_name": parseaddr(sealer.open(r["sender"]) or "")[0] or r["sender_domain"],
                "from_addr": parseaddr(sealer.open(r["sender"]) or "")[1].lower(),
                "to": "", "subject": sealer.open(r["subject"]) or "（无主题）",
                "date": r["received_at"].isoformat(), "snippet": "", "unread": r["unread"],
                "body": "", "html": "", "attachments": [], "links": [], "has_remote_images": bool(r["has_remote_images"]),
                "source": "local",
            }
            m["account"] = r["account"]
            m["box"] = r["box"]
            m["can_reply"] = owner_acct is not None and mailbox.can_send(owner_acct)
            m["can_modify"] = owner_acct is not None and mailbox.can_modify(owner_acct)
            trusted = await mail_drivers.is_image_sender_trusted(conn, m.get("from_addr") or "")
            raw_html = m.get("html") or ""
            has_remote = bool(m.get("has_remote_images")) or ("data-remote-src=" in raw_html)
            load_remote = bool(show_images or trusted)
            m["html"] = mail_drivers.rewrite_html_images(raw_html, r["id"], sealer, show_remote=load_remote)
            m["has_remote_images"] = has_remote
            m["images_loaded"] = bool(has_remote and load_remote)
            m["image_sender_trusted"] = trusted
            await mailbox._attach_finance_links(conn, [m])  # noqa: SLF001
        m["direction"] = "outbound" if r["box"] == "sent" else "inbound"
        m["list_id"] = r["list_id"] or ""
        m["account_label"] = acct_label
        m["account_color"] = acct_color
        mi = info_by_mid.get(r["id"])
        if mi:
            m["summary"] = mi["summary"]
            m["action"] = mi["action"] if mi["needs_action"] and r["box"] == "inbox" else ""
            m["info_kind"] = mi["kind"]
            m["due"] = mi["due"] if not mi["done"] else None
            if mi["summary"]:
                m["snippet"] = mi["summary"]
        # 反钓鱼验真（OM-2）与 .ics 日程邀请检测（OM-4）
        r_keys = set(r.keys()) if hasattr(r, "keys") else set()
        raw_auth = sealer.open(r["sealed_auth_headers"]) if ("sealed_auth_headers" in r_keys and r["sealed_auth_headers"]) else ""
        if m["direction"] == "inbound":
            phish = mail_safety.evaluate_phishing(
                sender_name=str(m.get("from_name") or ""),
                sender_email=str(m.get("from_addr") or m.get("from") or ""),
                reply_to_emails=[str(m.get("reply_to"))] if m.get("reply_to") else [],
                raw_headers=raw_auth,
                body_html=str(m.get("html") or ""),
                attachment_names=[str(a.get("name") or "") for a in (m.get("attachments") or [])],
            )
            if phish is None and "security_level" in r_keys and r["security_level"]:
                phish = {
                    "level": r["security_level"],
                    "title": "高危钓鱼或欺诈邮件预警" if r["security_level"] == "danger" else "请注意核实发件人身份与链接安全",
                    "detail": str(r["security_summary"] or ""),
                    "spf": "unknown", "dkim": "unknown", "dmarc": "unknown",
                }
            m["security"] = phish
        if "sealed_ics" in r_keys and r["sealed_ics"]:
            m["ics_invite"] = await mailbox.inspect_message_ics(
                conn, sealer, r["sealed_ics"], account_email=resolved_account, extra_body=str(m.get("body") or ""),
            )
        timeline.append(m)

    if fallback_live_msg is not None:
        m = dict(fallback_live_msg)
        m["direction"] = "inbound"
        m["list_id"] = m.get("list_id") or ""
        m["account"] = resolved_account
        m["account_label"] = acct_label
        m["account_color"] = acct_color
        timeline.append(m)

    for ob in outbox_rows:
        it = mailbox.item(ob, sealer, with_body=True)
        when = it["sent_at"] or it["created_at"]
        timeline.append({
            "id": f"outbox:{it['id']}",
            "outbox_id": it["id"],
            "direction": "outbound",
            "status": it["status"],
            "account": it["account"],
            "account_label": acct_label,
            "account_color": acct_color,
            "from": it["account"],
            "from_name": "我" if str(it["created_by"] or "").startswith("owner:") else "草稿（待发送）",
            "from_addr": it["account"].lower(),
            "to": ", ".join(it["to"]),
            "cc": ", ".join(it["cc"]),
            "subject": it["subject"],
            "body": it["body"],
            "snippet": " ".join((it["body"] or "")[:200].split())[:140],
            "date": when,
            "why": it["why"],
            "created_by": it["created_by"],
            "error": it["error"],
            "attachments": [],
            "links": [],
            "finance_links": {"transactions": [], "subscriptions": []},
        })

    timeline.sort(key=lambda x: x.get("date") or "")
    t_row = await conn.fetchrow("SELECT * FROM mail_threads WHERE account=$1 AND thread_key=$2", resolved_account, resolved_tk)
    latest_in = next((m for m in reversed(timeline) if m["direction"] == "inbound"), timeline[-1])
    sender_profile = await _build_sender_profile(conn, latest_in, t_row) if latest_in.get("direction") == "inbound" else None

    if viewer.writes_allowed() and t_row is not None and t_row["reviewed_at"] is None:
        await conn.execute(
            "UPDATE mail_threads SET reviewed_at = now() WHERE account=$1 AND thread_key=$2 AND reviewed_at IS NULL",
            resolved_account, resolved_tk,
        )

    now_utc = datetime.now(timezone.utc)
    snoozed_until = t_row["snoozed_until"] if t_row else None
    waiting_since = t_row["waiting_reply_since"] if t_row else None
    waiting_due = t_row["waiting_reply_due"] if t_row else None
    # 一次只展示、处理同一封原信。点名时不借另一封的待办；从会话进入则优先最近的未办项。
    inbound = [m for m in reversed(timeline) if m["direction"] == "inbound"]
    requested = (target_msg_id or "").strip()
    if requested:
        source = next((m for m in inbound if m["id"] == requested), {})
    else:
        source = next((m for m in inbound if m.get("action")), None)
        if not source:
            source = next((m for m in inbound if m.get("summary") or m.get("due")), {})
    thread_action = str(source.get("action") or "").strip()

    return {
        "thread": {
            "thread_key": resolved_tk,
            "account": resolved_account,
            "account_label": acct_label,
            "account_color": acct_color,
            "subject": latest_in.get("subject") or "（无主题）",
            "summary": str(source.get("summary") or "").strip(),
            "action": thread_action,
            "action_msg_id": source["id"] if thread_action else "",
            "due": source.get("due"),
            "latest_msg_id": latest_in.get("id") if latest_in.get("direction") == "inbound" else "",
            "target_msg_id": focus_mid or (latest_in.get("id") if latest_in.get("direction") == "inbound" else ""),
            "box": (t_row["box"] if t_row else latest_in.get("box")) or "inbox",
            "lane": (t_row["lane"] if t_row else "focus") or "focus",
            "sender_domain": (t_row["sender_domain"] if t_row else "") or "",
            "primary_kind": (t_row["primary_kind"] if t_row else "") or "",
            "reviewed": True,
            "message_count": len(timeline),
            "unread_count": int(t_row["unread_count"]) if t_row else 0,
            "has_action": bool(t_row["has_action"]) if t_row else False,
            "is_important": bool(t_row["is_important"]) if t_row else False,
            "can_reply": owner_acct is not None and mailbox.can_send(owner_acct),
            "can_modify": owner_acct is not None and mailbox.can_modify(owner_acct),
            "modify_needs_reconnect": owner_acct is not None and owner_acct["kind"] == "gmail" and not mailbox.can_modify(owner_acct),
            "snoozed_until": snoozed_until.isoformat() if snoozed_until else None,
            "is_snoozed": bool(snoozed_until and snoozed_until > now_utc),
            "waiting_reply_since": waiting_since.isoformat() if waiting_since else None,
            "waiting_reply_due": waiting_due.isoformat() if waiting_due else None,
            "waiting_overdue": bool(waiting_due and waiting_due <= now_utc),
            "gmail_url": latest_in.get("gmail_url") or "",
            "has_unsubscribe": bool(latest_in.get("list_unsubscribe")),
            "one_click_unsubscribe": bool(latest_in.get("list_unsubscribe_post")),
        },
        "sender_profile": sender_profile,
        "messages": timeline,
    }


async def thread_action(
    http: httpx.AsyncClient,
    conn: asyncpg.Connection,
    sealer: Sealer,
    thread_key: str,
    action: str,
    *,
    account: str | None = None,
    preset: str = "",
    until: str = "",
    days: int = 3,
) -> dict[str, Any]:
    """对整条会话执行动作：归档/删除/标未读/标已读及撤销、延后、等回复、手动换分流车道（to_focus/to_bundle/to_archive）。"""
    if action not in THREAD_ACTIONS:
        raise MailError(f"不支持的会话动作：{action}")
    tk = (thread_key or "").strip()
    if not tk:
        raise MailError("会话编号不能为空")

    args: list[Any] = [tk]
    where = ["(COALESCE(NULLIF(thread_id, ''), id) = $1 OR id = $1)"]
    if account and account.strip() and account.strip().lower() not in ("all", "聚合"):
        args.append(account.strip())
        where.append(f"account = ${len(args)}")
    rows = await conn.fetch(
        f"SELECT id, account, box, unread, thread_id FROM mail_messages WHERE {' AND '.join(where)} ORDER BY received_at DESC",
        *args,
    )
    resolved_account = (rows[0]["account"] if rows else None) or (account if account and account != "all" else None)
    resolved_tk = thread_key_for(rows[0]["id"], rows[0]["thread_id"] or "") if rows else tk
    if not resolved_account:
        t_hit = await conn.fetchrow("SELECT account FROM mail_threads WHERE thread_key=$1 LIMIT 1", tk)
        resolved_account = t_hit["account"] if t_hit else None
    if not resolved_account:
        raise MailError("找不到这个邮件会话")

    if action in ("to_focus", "to_bundle", "to_archive"):
        target_lane = action.removeprefix("to_")
        await sync_threads(conn, account=resolved_account, thread_key=resolved_tk)
        await conn.execute(
            """UPDATE mail_threads
               SET lane=$3, lane_locked=true, reviewed_at=COALESCE(reviewed_at, now()), updated_at=now()
               WHERE account=$1 AND thread_key=$2""",
            resolved_account, resolved_tk, target_lane,
        )
        if target_lane == "archive" and rows:
            await conn.execute(
                "UPDATE mail_messages SET unread=false WHERE id = ANY($1::text[]) AND unread IS TRUE",
                [r["id"] for r in rows],
            )
            await sync_threads(conn, account=resolved_account, thread_key=resolved_tk)
        return {"ok": True, "thread_key": resolved_tk, "account": resolved_account, "action": action, "lane": target_lane}

    if action == "snooze":
        dt = resolve_snooze_until(preset=preset, until_iso=until)
        await sync_threads(conn, account=resolved_account, thread_key=resolved_tk)
        await conn.execute(
            "UPDATE mail_threads SET snoozed_until=$3, updated_at=now() WHERE account=$1 AND thread_key=$2",
            resolved_account, resolved_tk, dt,
        )
        return {"ok": True, "thread_key": resolved_tk, "account": resolved_account, "action": action, "snoozed_until": dt.isoformat()}

    if action == "unsnooze":
        await conn.execute(
            "UPDATE mail_threads SET snoozed_until=NULL, updated_at=now() WHERE account=$1 AND thread_key=$2",
            resolved_account, resolved_tk,
        )
        return {"ok": True, "thread_key": resolved_tk, "account": resolved_account, "action": action, "snoozed_until": None}

    if action == "wait_reply":
        due_dt = resolve_snooze_until(until_iso=until) if until else None
        out = await mark_waiting_reply(conn, resolved_account, resolved_tk, days=days, due=due_dt)
        return {"ok": True, "action": action, **out}

    if action == "clear_wait":
        await conn.execute(
            """UPDATE mail_threads
               SET waiting_reply_since=NULL, waiting_reply_due=NULL, waiting_notified_at=NULL, updated_at=now()
               WHERE account=$1 AND thread_key=$2""",
            resolved_account, resolved_tk,
        )
        return {"ok": True, "thread_key": resolved_tk, "account": resolved_account, "action": action}

    if not rows:
        raise MailError("这个会话里没有可操作的收信")
    if action == "archive":
        targets = [r for r in rows if r["box"] == "inbox"] or [rows[0]]
    elif action == "unarchive":
        targets = [r for r in rows if r["box"] == "archived"] or [rows[0]]
    elif action == "trash":
        targets = [r for r in rows if r["box"] != "trash"] or [rows[0]]
    elif action == "untrash":
        targets = [r for r in rows if r["box"] == "trash"] or [rows[0]]
    elif action == "read":
        targets = [r for r in rows if r["unread"] is True] or [rows[0]]
    else:  # unread
        targets = [rows[0]]

    notes: list[str] = []
    remote_all = True
    last_box = None
    for r in targets:
        res = await mailbox.change(http, conn, sealer, r["id"], action, r["account"])
        last_box = res.get("box") or last_box
        if not res.get("remote_applied", True):
            remote_all = False
        if res.get("note") and res["note"] not in notes:
            notes.append(res["note"])

    await sync_threads(conn, account=resolved_account, thread_key=resolved_tk)
    if action in ("archive", "trash"):
        await conn.execute(
            "UPDATE mail_threads SET snoozed_until=NULL, updated_at=now() WHERE account=$1 AND thread_key=$2",
            resolved_account, resolved_tk,
        )
    out: dict[str, Any] = {
        "ok": True,
        "thread_key": resolved_tk,
        "account": resolved_account,
        "action": action,
        "box": last_box,
        "affected": len(targets),
        "remote_applied": remote_all,
    }
    if notes:
        out["note"] = "；".join(notes)
    return out


async def batch_thread_action(
    http: httpx.AsyncClient,
    conn: asyncpg.Connection,
    sealer: Sealer,
    items: list[dict[str, str] | str],
    action: str,
    *,
    preset: str = "",
    until: str = "",
) -> dict[str, Any]:
    """批量操作最多 50 条会话（归档 / 删除 / 标已读 / 标未读 / 延后 / 移动车道）。"""
    if action not in BATCH_ACTIONS:
        raise MailError(f"不支持的批量动作：{action}")
    if not items:
        raise MailError("请至少选中一条会话")
    trimmed = items[:BATCH_MAX]
    ok_n = 0
    errors: list[dict[str, str]] = []
    for raw in trimmed:
        if isinstance(raw, str):
            tk, acct = raw.strip(), None
        else:
            tk = str(raw.get("thread_key") or raw.get("id") or "").strip()
            acct = str(raw.get("account") or "").strip() or None
        if not tk:
            continue
        try:
            await thread_action(http, conn, sealer, tk, action, account=acct, preset=preset, until=until)
            ok_n += 1
        except MailError as exc:
            errors.append({"thread_key": tk, "error": str(exc)})
    return {"ok": ok_n > 0 or not errors, "action": action, "succeeded": ok_n, "failed": errors}


async def mark_all_read(
    http: httpx.AsyncClient,
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    tab: str = "all",
    account: str | None = None,
    domain: str = "",
) -> dict[str, Any]:
    """一键将指定视图/账号/平台簇下的全部未读邮件标为已读（无分页上限），并高效批量同步回 Gmail / IMAP 远端。"""
    tab = tab if tab in TABS else "all"
    canonical_tab = "todo" if tab == "focus" else tab
    dom_filter = (domain or "").strip().lower()
    account_arg: str | None = None
    if account and account.strip() and account.strip().lower() not in ("all", "聚合"):
        account_arg = account.strip()

    await sync_threads(conn, account=account_arg, sealer=sealer, allow_watermark_skip=True)

    args: list[Any] = []
    where: list[str] = ["m.unread IS TRUE"]
    if account_arg:
        args.append(account_arg)
        where.append(f"t.account = ${len(args)}")
    if dom_filter:
        args.append(dom_filter)
        where.append(f"t.sender_domain = ${len(args)}")

    if canonical_tab == "todo":
        where.append("t.box = 'inbox'")
        where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
        where.append("t.lane = 'focus'")
        where.append(
            "(t.has_action OR t.is_important OR (t.unread_count > 0 AND t.is_direct)"
            " OR EXISTS (SELECT 1 FROM mail_sender_routes sr WHERE sr.id = t.route_rule_id AND sr.route = 'focus'))"
        )
        where.append(f"t.latest_received_at > now() - interval '{int(mailbox.AGGREGATE_DAYS)} days'")
    elif canonical_tab == "unread":
        where.append("t.box = 'inbox'")
        where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
        where.append("t.lane <> 'archive'")
    elif canonical_tab == "waiting":
        where.append("t.waiting_reply_since IS NOT NULL")
    elif canonical_tab == "snoozed":
        where.append("t.snoozed_until IS NOT NULL AND t.snoozed_until > now()")
    elif canonical_tab == "bundle":
        where.append("t.box = 'inbox'")
        where.append("(t.snoozed_until IS NULL OR t.snoozed_until <= now())")
        where.append("t.lane = 'bundle'")
    elif canonical_tab == "finance":
        where.append("t.box NOT IN ('trash', 'spam')")
        args.append(list(mail_triage.FINANCE_KINDS))
        where.append(f"t.primary_kind = ANY(${len(args)}::text[])")
    elif canonical_tab == "school":
        school_excluded = sorted(mail_triage.COMMERCE_SHIPPING_BASE_DOMAINS | mail_triage.AUTOMATED_EXACT_DOMAINS)
        where.append("t.box NOT IN ('trash', 'spam')")
        where.append("t.lane <> 'archive'")
        args.append(list(mail_triage.SCHOOL_KINDS))
        sk_p = len(args)
        args.append(school_excluded)
        ex_p = len(args)
        where.append(f"t.primary_kind = ANY(${sk_p}::text[])")
        where.append(
            f"(t.primary_kind = 'school' OR (t.lane = 'focus' AND NOT EXISTS ("
            f"SELECT 1 FROM unnest(${ex_p}::text[]) AS ex(d) "
            f"WHERE lower(t.sender_domain) = ex.d OR lower(t.sender_domain) LIKE '%.' || ex.d)))"
        )
    elif canonical_tab == "archived_noise":
        where.append("t.box NOT IN ('trash', 'spam')")
        where.append("t.lane = 'archive'")
    elif canonical_tab == "spam":
        where.append("m.box = 'spam'")
    elif canonical_tab == "trash":
        where.append("m.box = 'trash'")
    elif canonical_tab == "sent":
        where.append("m.box = 'sent'")
    else:  # all：清空整个收件箱及所有非垃圾/非废纸篓未读
        where.append("t.box NOT IN ('trash', 'spam')")

    rows = await conn.fetch(
        f"""SELECT DISTINCT m.id, m.account, t.thread_key
            FROM mail_messages m
            JOIN mail_threads t
              ON t.account = m.account
             AND t.thread_key = COALESCE(NULLIF(m.thread_id, ''), m.id)
            WHERE {' AND '.join(where)}""",
        *args,
    )
    if not rows:
        return {"ok": True, "tab": canonical_tab, "account": account_arg or "all", "affected_messages": 0, "affected_threads": 0, "remote_synced": 0, "remote_errors": []}

    msg_ids = [r["id"] for r in rows]
    thread_pairs = {(r["account"], r["thread_key"]) for r in rows}

    await conn.execute("UPDATE mail_messages SET unread = false WHERE id = ANY($1::text[])", msg_ids)
    await sync_threads(conn, account=account_arg, sealer=sealer)
    invalidate_sync_cache()

    by_acct: dict[str, list[str]] = {}
    for r in rows:
        by_acct.setdefault(r["account"], []).append(r["id"])

    remote_synced = 0
    remote_errors: list[dict[str, str]] = []
    acct_rows = await conn.fetch("SELECT * FROM mail_accounts WHERE email = ANY($1::text[])", list(by_acct.keys()))
    for acct in acct_rows:
        email_addr = acct["email"]
        ids_for_acct = by_acct.get(email_addr) or []
        if not ids_for_acct or not mailbox.can_modify(acct) or acct["needs_reauth"]:
            continue
        try:
            if acct["kind"] == "gmail":
                remote_synced += await mail_drivers.gmail_batch_mark_read(http, conn, sealer, acct, ids_for_acct)
            elif acct["kind"] == "imap":
                uids_by_uv: dict[str, list[int]] = {}
                for mid in ids_for_acct:
                    parsed = mail.parse_imap_id(mid)
                    if parsed and parsed[1] and parsed[1] != "0":
                        uids_by_uv.setdefault(parsed[1], []).append(parsed[2])
                if uids_by_uv:
                    pw = sealer.open(acct["refresh_token"])
                    remote_synced += await anyio.to_thread.run_sync(
                        mail_drivers.imap_mark_uids_seen,
                        acct["imap_host"], int(acct["imap_port"] or 993), email_addr, pw, uids_by_uv,
                    )
        except Exception as exc:  # noqa: BLE001
            remote_errors.append({"account": email_addr, "error": str(exc)[:180]})

    await mail_triage.notify_mail_changed(conn, reason="mark_all_read")
    return {
        "ok": True,
        "tab": canonical_tab,
        "account": account_arg or "all",
        "affected_messages": len(msg_ids),
        "affected_threads": len(thread_pairs),
        "remote_synced": remote_synced,
        "remote_errors": remote_errors,
    }


# ---------- 发件人分流门卫规则应用、平台聚合一键动作、全箱智能筛查与护盾总览（v3） ----------

async def apply_sender_route(
    conn: asyncpg.Connection,
    sealer: Sealer,
    payload: dict[str, Any],
    *,
    apply_existing: bool = True,
) -> dict[str, Any]:
    """保存一条发件人/域名分流规则，并立刻按该规则筛选存量收件（支持「读过一次即帮你筛」与智能保底）。"""
    try:
        rule = await mail_triage.upsert_sender_route(conn, payload)
    except ValueError as exc:
        raise MailError(str(exc)) from exc

    mt = rule["match_type"]
    mv = rule["match_value"]
    route = rule["route"]
    allow_urgent = bool(rule["allow_urgent"])
    rid = int(rule["id"])

    kept_focus = 0
    moved_bundle = 0
    archived_noise = 0

    if apply_existing:
        await sync_threads(conn, sealer=sealer)
        if mt == "sender":
            dom = mv.rsplit("@", 1)[1] if "@" in mv else ""
            cand_rows = await conn.fetch(
                """SELECT t.account, t.thread_key, t.has_action, t.is_important, t.primary_kind, t.sender_domain, t.latest_msg_id,
                          m.sender, m.list_id, m.subject, m.sealed_body, i.summary, i.action, i.order_ref, i.due, i.done_at
                   FROM mail_threads t
                   LEFT JOIN mail_messages m ON m.id = t.latest_msg_id
                   LEFT JOIN mail_info i ON i.message_id = t.latest_msg_id
                   WHERE t.box <> 'trash' AND ($1 = '' OR t.sender_domain = $1)""",
                dom,
            )
            matched_rows = []
            for cr in cand_rows:
                sp = sealer.open(cr["sender"]) if cr["sender"] else ""
                if parseaddr(sp)[1].strip().lower() == mv:
                    matched_rows.append((cr, sp))
            is_shops_sender = attention.is_mercari_shops_domain(dom, mv)
            all_attn_rules = await attention.list_rules(conn) if (matched_rows and is_shops_sender) else []
            hifi_orders = await attention.load_mercari_shops_hifi_orders(conn, sealer) if (matched_rows and is_shops_sender) else set()
            for cr, sp in matched_rows:
                subj = sealer.open(cr["subject"]) if cr["subject"] else ""
                summ = sealer.open(cr["summary"]) if cr["summary"] else ""
                act_txt = sealer.open(cr["action"]) if cr["action"] else ""
                pk = str(cr["primary_kind"] or "").lower()
                c_dom = str(cr["sender_domain"] or dom).lower()
                suppressed_hifi = False
                if attention.is_mercari_shops_domain(c_dom, sp):
                    if attention.explicit_mail_allow_rule(
                        all_attn_rules,
                        sender=sp,
                        domain=c_dom,
                        list_id=str(cr["list_id"] or ""),
                        subject=subj,
                        summary=summ,
                    ) is None:
                        c_oref = str(cr["order_ref"] or "")
                        c_body = ""
                        if cr["sealed_body"] and (not c_oref or c_oref.lower() not in hifi_orders):
                            try:
                                c_body = sealer.open(cr["sealed_body"])
                            except Exception:
                                c_body = ""
                        suppressed_hifi = attention.is_mercari_shops_hifi_seller_mail(
                            sender=sp,
                            domain=c_dom,
                            subject=subj,
                            summary=summ,
                            action=act_txt,
                            body=c_body,
                            kind=pk,
                            order_ref=c_oref,
                            known_hifi_orders=hifi_orders,
                        )
                crit = False if suppressed_hifi else mail_triage.has_critical_signal(
                    kind=pk,
                    subject=subj,
                    summary=summ,
                    action=act_txt,
                    has_action=bool(cr["has_action"]),
                    has_security=(pk == "security" and cr["done_at"] is None),
                    has_due=(cr["due"] is not None and cr["done_at"] is None and pk not in ("promo", "newsletter")),
                    is_important=bool(cr["is_important"]),
                )
                if route == "focus":
                    target_lane = "focus"
                    kept_focus += 1
                elif allow_urgent and crit:
                    target_lane = "focus"
                    kept_focus += 1
                elif route == "archive":
                    target_lane = "archive"
                    archived_noise += 1
                else:
                    target_lane = "bundle"
                    moved_bundle += 1
                await conn.execute(
                    """UPDATE mail_threads
                       SET lane=$3, route_rule_id=$4, lane_locked=true, updated_at=now()
                       WHERE account=$1 AND thread_key=$2""",
                    cr["account"], cr["thread_key"], target_lane, rid,
                )
                if target_lane == "archive":
                    await conn.execute(
                        """UPDATE mail_messages SET unread=false
                           WHERE account=$1 AND COALESCE(NULLIF(thread_id, ''), id) = $2 AND unread IS TRUE""",
                        cr["account"], cr["thread_key"],
                    )
            if matched_rows:
                await sync_threads(conn, sealer=sealer)
        else:
            # domain / base_domain：先解除该域旧的手动锁，交由 sync_threads 用新规则原子重算
            await conn.execute(
                """UPDATE mail_threads
                   SET lane_locked=false, updated_at=now()
                   WHERE box <> 'trash' AND (sender_domain = $1 OR sender_domain LIKE '%.' || $1)""",
                mv,
            )
            await sync_threads(conn, sealer=sealer)
            stat = await conn.fetchrow(
                """SELECT
                       COUNT(*) FILTER (WHERE lane = 'focus')::int AS f_n,
                       COUNT(*) FILTER (WHERE lane = 'bundle')::int AS b_n,
                       COUNT(*) FILTER (WHERE lane = 'archive')::int AS a_n
                   FROM mail_threads
                   WHERE box <> 'trash' AND (sender_domain = $1 OR sender_domain LIKE '%.' || $1)""",
                mv,
            )
            kept_focus = int(stat["f_n"] or 0) if stat else 0
            moved_bundle = int(stat["b_n"] or 0) if stat else 0
            archived_noise = int(stat["a_n"] or 0) if stat else 0
            if route == "archive" and archived_noise > 0:
                await conn.execute(
                    """UPDATE mail_messages m
                       SET unread = false
                       FROM mail_threads t
                       WHERE m.account = t.account
                         AND COALESCE(NULLIF(m.thread_id, ''), m.id) = t.thread_key
                         AND t.lane = 'archive'
                         AND (t.sender_domain = $1 OR t.sender_domain LIKE '%.' || $1)
                         AND m.unread IS TRUE""",
                    mv,
                )
                await sync_threads(conn, sealer=sealer)

        hit_total = kept_focus + moved_bundle + archived_noise
        await conn.execute(
            "UPDATE mail_sender_routes SET hit_count = GREATEST(hit_count, $2), last_hit_at = now() WHERE id = $1",
            rid, hit_total,
        )
        rule["hit_count"] = max(int(rule.get("hit_count") or 0), hit_total)

    return {
        "ok": True,
        "rule": rule,
        "kept_focus": kept_focus,
        "moved_bundle": moved_bundle,
        "archived_noise": archived_noise,
        "affected": kept_focus + moved_bundle + archived_noise,
    }


async def remove_sender_route(conn: asyncpg.Connection, route_id: int, *, sealer: Sealer | None = None) -> dict[str, Any]:
    deleted = await mail_triage.delete_sender_route(conn, route_id)
    if deleted is None:
        raise MailError("找不到这条分流规则")
    await sync_threads(conn, sealer=sealer)
    return {"ok": True, "deleted": deleted}


async def bundle_action(
    conn: asyncpg.Connection,
    sealer: Sealer,
    domain: str,
    action: str,
    *,
    allow_urgent: bool = False,
    http: httpx.AsyncClient | None = None,
    account: str | None = None,
) -> dict[str, Any]:
    """对「自动聚合」里的单个平台簇执行一键操作：全部标已读 / 全部归类存档 / 智能筛留要紧其余存档 / 移回值得看。"""
    dom = (domain or "").strip().lower()
    if not dom:
        raise MailError("平台域名不能为空")
    act = (action or "").strip().lower()
    acct_arg = (account or "").strip() or None
    if act == "read_all":
        if http is not None:
            q_args: list[Any] = [dom]
            q_where = "box = 'inbox' AND lower(sender_domain) = $1 AND unread IS TRUE"
            if acct_arg:
                q_args.append(acct_arg)
                q_where += f" AND account = ${len(q_args)}"
            msg_rows = await conn.fetch(
                f"SELECT id, account FROM mail_messages WHERE {q_where} ORDER BY received_at DESC LIMIT 200",
                *q_args,
            )
            updated = 0
            remote_failed = 0
            for mr in msg_rows:
                try:
                    res_m = await mailbox.change(http, conn, sealer, mr["id"], "read", mr["account"])
                    updated += 1
                    if not res_m.get("remote_applied", True):
                        remote_failed += 1
                except MailError:
                    await conn.execute(
                        "UPDATE mail_messages SET unread = false WHERE id = $1 AND account = $2",
                        mr["id"], mr["account"],
                    )
                    updated += 1
                    remote_failed += 1
            await sync_threads(conn, account=acct_arg, sealer=sealer)
            return {
                "ok": True,
                "domain": dom,
                "action": act,
                "updated": updated,
                "remote_applied": remote_failed == 0,
                "remote_failed": remote_failed,
            }
        u_args: list[Any] = [dom]
        u_where = "box = 'inbox' AND lower(sender_domain) = $1 AND unread IS TRUE"
        if acct_arg:
            u_args.append(acct_arg)
            u_where += f" AND account = ${len(u_args)}"
        res = await conn.execute(
            f"UPDATE mail_messages SET unread = false WHERE {u_where}",
            *u_args,
        )
        await sync_threads(conn, account=acct_arg, sealer=sealer)
        n = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
        return {"ok": True, "domain": dom, "action": act, "updated": n, "remote_applied": False, "remote_failed": 0}
    if act == "archive_all":
        out = await apply_sender_route(
            conn, sealer,
            {"match_type": "domain", "match_value": dom, "route": "archive", "category": "archive", "allow_urgent": allow_urgent, "source": "user"},
            apply_existing=True,
        )
        return {**out, "domain": dom, "action": act}
    if act == "screen_smart":
        out = await apply_sender_route(
            conn, sealer,
            {"match_type": "domain", "match_value": dom, "route": "archive", "category": "archive", "allow_urgent": True, "source": "read_once"},
            apply_existing=True,
        )
        return {**out, "domain": dom, "action": act}
    if act == "to_focus":
        out = await apply_sender_route(
            conn, sealer,
            {"match_type": "domain", "match_value": dom, "route": "focus", "category": "auto", "allow_urgent": True, "source": "user"},
            apply_existing=True,
        )
        return {**out, "domain": dom, "action": act}
    raise MailError(f"不支持的平台聚合动作：{act}")


async def triage_sweep(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    mode: str = "read_noise",
    dry_run: bool = True,
) -> dict[str, Any]:
    """一键智能清理：
    - read_noise：把「已读且无待办的自动通知」从自动聚合归入「已分流存档」；
    - smart：扫描尚未建规则的高频自动平台（如煤炉/佩佩/推送），预览或一键写入智能分流规则（留要紧、存档常规）。"""
    await sync_threads(conn)
    m = (mode or "read_noise").strip().lower()
    if m == "read_noise":
        rows = await conn.fetch(
            """SELECT account, thread_key, sender_domain
               FROM mail_threads
               WHERE box = 'inbox' AND lane = 'bundle' AND unread_count = 0 AND NOT has_action AND NOT is_important
               ORDER BY latest_received_at DESC
               LIMIT 1000"""
        )
        by_dom: dict[str, int] = {}
        for r in rows:
            d = r["sender_domain"] or "unknown"
            by_dom[d] = by_dom.get(d, 0) + 1
        preview = [
            {"domain": d, "display_name": mail_triage.platform_display_name(d), "count": n}
            for d, n in sorted(by_dom.items(), key=lambda x: -x[1])[:12]
        ]
        if not dry_run and rows:
            await conn.execute(
                """UPDATE mail_threads
                   SET lane = 'archive', lane_locked = true, reviewed_at = COALESCE(reviewed_at, now()), updated_at = now()
                   WHERE (account, thread_key) IN (
                       SELECT a, k FROM unnest($1::text[], $2::text[]) AS u(a, k)
                   )""",
                [r["account"] for r in rows],
                [r["thread_key"] for r in rows],
            )
        return {"ok": True, "mode": m, "dry_run": dry_run, "affected": len(rows), "platforms": preview}

    if m == "smart":
        cands = await conn.fetch(
            """SELECT t.sender_domain,
                      COUNT(*)::int AS thread_n,
                      COUNT(*) FILTER (WHERE t.has_action)::int AS action_n,
                      COUNT(*) FILTER (WHERE t.unread_count > 0)::int AS unread_n
               FROM mail_threads t
               WHERE t.box = 'inbox' AND t.lane = 'bundle' AND t.sender_domain <> ''
                 AND NOT EXISTS (
                     SELECT 1 FROM mail_sender_routes r
                     WHERE r.match_type IN ('domain', 'base_domain')
                       AND (t.sender_domain = r.match_value OR t.sender_domain LIKE '%.' || r.match_value)
                 )
               GROUP BY t.sender_domain
               HAVING COUNT(*) >= 3
               ORDER BY COUNT(*) DESC
               LIMIT 25"""
        )
        items: list[dict[str, Any]] = []
        archived_total = 0
        kept_total = 0
        for c in cands:
            dom = c["sender_domain"]
            allow_urg = True
            item = {
                "domain": dom,
                "display_name": mail_triage.platform_display_name(dom),
                "thread_count": int(c["thread_n"]),
                "action_count": int(c["action_n"]),
                "unread_count": int(c["unread_n"]),
                "target_route": "archive",
                "allow_urgent": allow_urg,
            }
            items.append(item)
            if not dry_run:
                res = await apply_sender_route(
                    conn, sealer,
                    {
                        "match_type": "domain",
                        "match_value": dom,
                        "route": "archive",
                        "category": "archive",
                        "allow_urgent": allow_urg,
                        "source": "sweep",
                    },
                    apply_existing=True,
                )
                archived_total += res["archived_noise"]
                kept_total += res["kept_focus"]
            else:
                archived_total += int(c["thread_n"]) - (int(c["action_n"]) if allow_urg else 0)
                kept_total += int(c["action_n"]) if allow_urg else 0
        return {
            "ok": True,
            "mode": m,
            "dry_run": dry_run,
            "platforms": items,
            "rules_count": len(items),
            "archived_noise": archived_total,
            "kept_focus": kept_total,
        }
    raise MailError(f"不支持的筛查模式：{m}")


async def shield_overview(conn: asyncpg.Connection) -> dict[str, Any]:
    """邮件降噪护盾总览：发件人分流规则、注意力规则、图片信任白名单、各车道实时计数。"""
    sender_routes = await mail_triage.list_sender_routes(conn)
    attn_all = await attention.list_rules(conn)
    attn_mail = [r for r in attn_all if r.get("active", True) and r.get("scope") in ("mail", "all")]
    trusted_imgs = await mail_drivers.list_trusted_image_senders(conn)
    stat = await conn.fetchrow(
        """SELECT
               COUNT(*) FILTER (WHERE box='inbox' AND lane='focus')::int AS focus_n,
               COUNT(*) FILTER (WHERE box='inbox' AND lane='bundle')::int AS bundle_n,
               COUNT(*) FILTER (WHERE box<>'trash' AND lane='archive')::int AS archive_n
           FROM mail_threads"""
    )
    return {
        "sender_routes": sender_routes,
        "attention_rules": attn_mail,
        "trusted_image_senders": trusted_imgs,
        "stats": {
            "focus_threads": int(stat["focus_n"] or 0) if stat else 0,
            "bundle_threads": int(stat["bundle_n"] or 0) if stat else 0,
            "archived_noise_threads": int(stat["archive_n"] or 0) if stat else 0,
            "sender_routes_count": len(sender_routes),
            "attention_rules_count": len(attn_mail),
            "trusted_images_count": len(trusted_imgs),
        },
    }
