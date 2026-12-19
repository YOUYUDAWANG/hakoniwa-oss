"""邮件抽取财务入库与高优财务提醒卡核心承接模块（Step 5.5 PR 2 所有权反转）。

职责：
1. 独占承接邮件抽取后的核心表写入：`charges`、`transactions`（撤单清理）、`subscription_mail_links`、`butler_items`；
2. 严守「财务风险/重要来信绝不静默吞掉」红线：`remind_muted_blocks` 对 `bill`/`deadline`/`school`/`renewal`/`charge` 永不静音；
3. 通过 `domain_registry.register_mail_finance_hooks` 向 Mail 域注册入库回调，确保 `mail.py` 零核心财务/拍板卡写 SQL，
   且本模块零导入 `mail*`。
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import logging
import re
from typing import Any

import asyncpg

from . import clock, confirm_cards as butler_items, domain_registry, finance, subscriptions, task_events
from .seal import Sealer

log = logging.getLogger(__name__)

FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "qq.com", "163.com", "126.com", "icloud.com", "me.com",
    "outlook.com", "hotmail.com", "live.com", "yahoo.com", "yahoo.co.jp", "foxmail.com", "sina.com",
})

_CARD_CHOICES = [
    {"label": "记下了，到时再看", "does": "accept"},
    {"label": "晚点再提醒", "does": "later"},
    {"label": "这类不用提醒", "does": "reject"},
]
_UNMUTEABLE_REMIND_KINDS = frozenset({"bill", "deadline", "school", "renewal", "charge"})


def _num(x: Any) -> str:
    if x is None:
        return ""
    s = f"{Decimal(str(x)):f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _base_domain(d: str) -> str:
    parts = (d or "").lower().strip(".").split(".")
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-1]) == 2 and parts[-2] in ("co", "ne", "or", "ac", "go", "ed", "com", "net", "org", "edu", "gov"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _clip(text: Any, n: int) -> str:
    """卡片上的一小段字：去掉问号、反引号和多余空白，超长截断加省略号。"""
    t = re.sub(r"[?？`]+", "", re.sub(r"\s+", " ", str(text or ""))).strip()
    return t if len(t) <= n else t[: max(0, n - 1)].rstrip() + "…"


def _remind_card(
    title: str,
    did: str,
    why: str,
    evidence: list[tuple[str, Any]],
    fallback_title: str,
) -> dict[str, Any]:
    """邮件提醒按定事卡规范出（W3-2）：直接保留真实商家名与金额，不再经 plain.card_problems 洗成通用废话。"""
    evid = [{"label": lab, "text": _clip(txt, 400)} for lab, txt in evidence if _clip(txt, 1)]
    clean_title = (title or "").strip() or fallback_title
    return {
        "title": clean_title,
        "did": did,
        "why": (why or "").strip(),
        "evidence": evid,
        "choices": [dict(c) for c in _CARD_CHOICES],
    }


def remind_muted_blocks(kind: str, muted: bool) -> bool:
    """历史「提醒」静音不能一刀切。账单、截止日、学校、续费、大额扣费照样出。"""
    if kind in _UNMUTEABLE_REMIND_KINDS:
        return False
    return bool(muted)


async def _told(conn: asyncpg.Connection, key: str) -> bool:
    """这件事提醒过了（不管点了「知道了」还是别的）：同一笔扣费、同一次续费只提醒一次。"""
    return bool(await conn.fetchval("SELECT 1 FROM butler_items WHERE key=$1 LIMIT 1", key))


async def _close_big(conn: asyncpg.Connection, charge_id: int, why: str) -> None:
    """原来那笔的「大额扣费」提醒不用再看了。"""
    await conn.execute(
        """UPDATE butler_items SET status='accepted', result=$2, decided_at=now(), decided_by='mail'
           WHERE key=$1 AND mode='suggested' AND status IN ('open', 'later')""",
        f"charge-big:{charge_id}",
        why,
    )


async def close_todo_group_cards(conn: asyncpg.Connection, todo_keys: list[str]) -> None:
    """这一组信都处理完了，把管家从它生成的「重要邮件待办」提醒卡与对应 mail:todo:* 挂念一并关掉。"""
    clean_keys = [str(k).strip() for k in todo_keys if str(k).strip()]
    if not clean_keys:
        return
    await conn.execute(
        """UPDATE butler_items SET status='accepted', result='这组信已标成处理了', decided_at=now(), decided_by='mail'
           WHERE key = ANY($1::text[]) AND mode='suggested' AND status IN ('open', 'later')""",
        clean_keys,
    )
    concern_keys = [f"mail:todo:{k}" for k in clean_keys]
    await conn.execute(
        """UPDATE concerns SET status='closed', next_look=NULL, updated_at=now()
           WHERE key = ANY($1::text[]) AND status IN ('open', 'waiting')""",
        concern_keys,
    )


async def count_active_charges(conn: asyncpg.Connection) -> int:
    return int(await conn.fetchval("SELECT count(*) FROM charges WHERE voided_by = ''") or 0)


async def fetch_related_context(
    conn: asyncpg.Connection,
    rows: list[asyncpg.Record],
) -> tuple[dict[int, list[str]], dict[int, dict[str, tuple[str, Any]]]]:
    """为邮件抽取批准备当前活跃固定消费（S…）与同发件方 90 天内扣费（C…）上下文。"""
    active_subs = await conn.fetch(
        """SELECT id, service, plan, kind, amount, currency, period, next_renewal, owner
           FROM manual_subscriptions WHERE active ORDER BY id LIMIT 30"""
    )
    sub_lines: list[str] = []
    sub_lab: dict[str, tuple[str, Any]] = {}
    for idx_s, s in enumerate(active_subs, 1):
        sk = f"S{idx_s}"
        sub_lab[sk] = ("sub", int(s["id"]))
        nxt_txt = f"，下次 {s['next_renewal'].isoformat()}" if s["next_renewal"] else ""
        sub_lines.append(
            f"[{sk}] {s['service']}{(' · ' + s['plan']) if s['plan'] else ''} {_num(s['amount'])} {s['currency']}/{s['period']}（{s['owner']}{nxt_txt}）"
        )

    lines_by_idx: dict[int, list[str]] = {}
    labels_by_idx: dict[int, dict[str, tuple[str, Any]]] = {}
    for i, r in enumerate(rows):
        dom = _base_domain(r["sender_domain"])
        charge_lines: list[str] = []
        lab: dict[str, tuple[str, Any]] = dict(sub_lab)
        if dom and dom not in FREE_MAIL_DOMAINS:
            like = "%." + dom
            charges = await conn.fetch(
                """SELECT c.id, c.charged_on, c.merchant, c.product, c.amount, c.currency, c.order_ref, c.auth_stage
                   FROM charges c JOIN mail_messages m ON m.id = c.message_id
                   WHERE (m.sender_domain = $1 OR m.sender_domain LIKE $2) AND c.voided_by = '' AND c.kind IN ('one_time', 'subscription')
                     AND c.charged_on > $3::date - 90 ORDER BY c.charged_on DESC, c.id DESC LIMIT 15""",
                dom, like, clock.local_date(r["received_at"]),
            )
            for k, c in enumerate(charges, 1):
                lab[f"C{k}"] = ("charge", c["id"])
                amt = _num(c["amount"]) if c["amount"] is not None else "金额不明"
                st_tag = " [预授权]" if c.get("auth_stage") == "preauth" else ""
                charge_lines.append(
                    f"[C{k}] {c['charged_on'].isoformat()} 扣费{st_tag}：{c['merchant']} {c['product'][:160]} {amt} {c['currency']}"
                    + (f"，订单 {c['order_ref']}" if c["order_ref"] else "")
                )
        ctx_blocks: list[str] = []
        if charge_lines:
            ctx_blocks.extend(charge_lines)
        if sub_lines:
            ctx_blocks.append("__SUB_HEADER__\n" + "\n".join(sub_lines))
        if ctx_blocks:
            lines_by_idx[i] = ctx_blocks
        if lab:
            labels_by_idx[i] = lab
    return lines_by_idx, labels_by_idx


async def _original(
    conn: asyncpg.Connection,
    merchant: str,
    order_ref: str,
    amount: Decimal | None,
    on: date,
) -> asyncpg.Record | None:
    """取消、退款或预授权转正式对应的原来那笔：优先订单号，其次同金额且商家/商品名相容。"""
    return await conn.fetchrow(
        """SELECT * FROM charges
           WHERE kind IN ('one_time', 'subscription') AND amount IS NOT NULL AND voided_by = ''
             AND (
               ($2 <> '' AND order_ref = $2)
               OR (
                 order_ref = '' AND $3::numeric IS NOT NULL AND amount = $3
                 AND charged_on BETWEEN $4::date - 60 AND $4::date
                 AND (lower(merchant) = lower($1) OR lower(coalesce(product, '')) LIKE '%' || lower($1) || '%')
               )
             )
           ORDER BY ($2 <> '' AND order_ref = $2) DESC, (auth_stage = 'preauth') DESC, charged_on DESC, id DESC LIMIT 1""",
        merchant, order_ref, amount, on,
    )


async def save_charge(
    conn: asyncpg.Connection,
    r: asyncpg.Record | dict[str, Any],
    c: dict[str, Any],
    of: int | None = None,
    sub_id: int | None = None,
) -> str:
    """把一封信抽出的一笔记下来。支持预授权取消撤回、预授权转正式差额修正（3A）以及关联固定消费。"""
    on = c["charged_on"] or clock.local_date(r["received_at"])
    auth_stage = c.get("auth_stage") or "final"

    async def original() -> asyncpg.Record | None:
        if of is not None:
            hit = await conn.fetchrow("SELECT * FROM charges WHERE id=$1 AND voided_by = ''", of)
            if hit is not None:
                return hit
        return await _original(conn, c["merchant"], c.get("order_ref", ""), c["amount"], on)

    if c["kind"] == "cancel":
        orig = await original()
        if orig is None or (orig["kind"] != "one_time" and orig.get("auth_stage") != "preauth"):
            return "unmatched"
        tx = await conn.fetchrow(
            "SELECT id, created_at, updated_at, dup_of FROM transactions WHERE source='mail' AND ext_id=$1",
            f"charge:{orig['id']}",
        )
        if tx and (tx["updated_at"] > tx["created_at"] + timedelta(seconds=5) or tx["dup_of"] is not None):
            c = {**c, "kind": "refund", "amount": orig["amount"], "currency": orig["currency"], "note": "订单取消；流水你改过，记一笔退款抵掉"}
        else:
            await conn.execute("UPDATE charges SET voided_by=$2 WHERE id=$1", orig["id"], r["id"])
            if tx:
                await conn.execute("DELETE FROM transactions WHERE id=$1", tx["id"])
            await _close_big(conn, orig["id"], "订单或预授权已取消，不会扣款，已从扣费和流水里撤掉")
            return "voided"

    if of is not None and c["kind"] in ("one_time", "subscription"):
        prev = await conn.fetchrow("SELECT * FROM charges WHERE id=$1 AND voided_by = ''", of)
        if prev is not None:
            if prev.get("auth_stage") == "preauth" and auth_stage == "final":
                await conn.execute("UPDATE charges SET voided_by=$2 WHERE id=$1", prev["id"], f"settled:{r['id']}")
            else:
                return "same_order"

    if c.get("order_ref") and c["kind"] in ("one_time", "subscription"):
        prev_ord = await conn.fetchrow(
            """SELECT * FROM charges WHERE lower(merchant) = lower($1) AND order_ref = $2
               AND kind IN ('one_time', 'subscription') AND voided_by = '' ORDER BY id DESC LIMIT 1""",
            c["merchant"], c["order_ref"],
        )
        if prev_ord is not None:
            if prev_ord.get("auth_stage") == "preauth" and auth_stage == "final":
                await conn.execute("UPDATE charges SET voided_by=$2 WHERE id=$1", prev_ord["id"], f"settled:{r['id']}")
            else:
                return "same_order"

    if c["kind"] == "refund":
        orig = await original()
        if orig is not None and c["amount"] is None:
            c = {
                **c,
                "amount": orig["amount"],
                "currency": orig["currency"] or c["currency"],
                "note": (c["note"] + "；" if c["note"] else "") + "金额按订单对上原来那笔",
            }
        if orig is not None and c["amount"] == orig["amount"]:
            await _close_big(conn, orig["id"], "这笔已经全额退款")
    await conn.execute(
        """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note, order_ref,
                               auth_stage, category, book, subscription_id)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)""",
        r["id"], r["account"], c["merchant"], c["product"], c["kind"], c["amount"], c["currency"], c["period"], on,
        c["next_renewal"], c["note"], c.get("order_ref", ""), auth_stage, c.get("category", ""), c.get("book", ""), sub_id,
    )
    return "saved"


async def link_subscription_notice(
    conn: asyncpg.Connection,
    message_id: str,
    subscription_id: int,
    scheduled_on: date | None,
    amount: Decimal | float | None,
    currency: str,
) -> None:
    await conn.execute(
        """INSERT INTO subscription_mail_links(message_id, subscription_id, link_kind, scheduled_on, amount, currency)
           VALUES ($1, $2, 'notice', $3, $4, $5)
           ON CONFLICT (message_id, subscription_id) DO UPDATE
             SET scheduled_on = COALESCE(EXCLUDED.scheduled_on, subscription_mail_links.scheduled_on),
                 amount = COALESCE(EXCLUDED.amount, subscription_mail_links.amount)""",
        message_id, subscription_id, scheduled_on, amount, currency or "JPY",
    )


async def post_extract_events(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, int]:
    """抽取后：扣费同步进收支流水，邮件待办留在 mail_info。不再把待办双写成 mail-todo: 提醒卡。
    7 天内即将续费的订阅和大额扣费仍生成提醒；用户静音过「提醒」也不吞账单、截止日、学校、续费和大额扣费。"""
    tx_res = await finance.sync_charges(conn, sealer, "mail", today=today_)
    subs_data = await subscriptions.subscriptions(conn, today_)
    suggested = 0
    remind_muted = bool(await butler_items.muted_kind(conn, "提醒"))

    for s in subs_data["subscriptions"]:
        if remind_muted_blocks("renewal", remind_muted):
            break
        if s["lapsed"] or s["days_left"] is None or not (0 <= s["days_left"] <= 7):
            continue
        slug = re.sub(r"[^a-z0-9_\-\u4e00-\u9fff\u3040-\u30ff]+", "-", f"{s['merchant']}-{s['next_renewal']}".lower()).strip("-")[:60]
        key = f"renew:{slug}"
        if len(key) < 3 or await _told(conn, key) or await butler_items.blocked(conn, key, "suggested", today_):
            continue
        amt_txt = f"{s['amount']} {s['currency']}" if s.get("amount") else ""
        card = _remind_card(
            f"{_clip(s['merchant'], 12)} {s['next_renewal']} 续费",
            f"翻了邮箱收据：上次 {s['last_charged']} 扣过款，推算 {s['next_renewal']} 续费{(' ' + amt_txt) if amt_txt else ''}。",
            "从邮箱收据识别到的周期订阅，7 天内就到续费日。",
            [
                ("来信", f"{s['merchant']}{(' · ' + s['product']) if s.get('product') else ''}，上次扣费 {s['last_charged']}{('，' + amt_txt) if amt_txt else ''}"),
                ("推算", f"下次续费日 {s['next_renewal']}（还有 {s['days_left']} 天）"),
            ],
            "有一笔订阅快续费了",
        )
        await butler_items.create(
            conn, sealer, run_id=None, key=key, mode="suggested", kind="提醒",
            title=card["title"], why=card["why"], action={"type": "none"}, status="open",
            did=card["did"], evidence=card["evidence"], choices=card["choices"], recommend=1,
        )
        suggested += 1

    # 只提醒近两日的个人、非重复大额。历史补拉、公司进货、疑似重复在 sync_charges 收尾时已把存量 open 收成 dismissed。
    big_rows = await finance.eligible_big_charges(conn, today_)
    for r in big_rows:
        if remind_muted_blocks("charge", remind_muted):
            break
        key = f"charge-big:{r['id']}"
        if await _told(conn, key) or await butler_items.blocked(conn, key, "suggested", today_):
            continue
        amt = float(r["amount"])
        card = _remind_card(
            f"{_clip(r['merchant'], 10)} 大额扣费 {amt:g} {r['currency']}，已记账",
            f"读了邮件收据，已把这笔 {r['charged_on'].isoformat()} 的扣费记进收支流水。",
            "金额超过大额提醒线，记账分类和归属可以回头再改。",
            [
                ("来信", f"收据 #{r['id']}：{r['product'] or r['merchant']}，{amt:g} {r['currency']}，{r['charged_on'].isoformat()}"),
                ("对比", "没有找到同商家同金额的退款"),
            ],
            "有一笔大额扣费已记账",
        )
        await butler_items.create(
            conn, sealer, run_id=None, key=key, mode="suggested", kind="提醒",
            title=card["title"], why=card["why"], action={"type": "none"}, status="open",
            did=card["did"], evidence=card["evidence"], choices=card["choices"], recommend=1,
        )
        # Phase B (B4b · P0-01 / P1-05): 同事务写入大额账务异常事件候选，严格保留原币 amount + currency
        try:
            async with conn.transaction():
                await task_events.maybe_enqueue_finance_anomaly_trigger(
                    conn,
                    sealer,
                    ref_id=key,
                    merchant=str(r["merchant"] or ""),
                    amount=amt,
                    currency=str(r["currency"] or "JPY"),
                    detail=f"{r['product'] or r['merchant']} {amt:g} {r['currency']} ({r['charged_on'].isoformat()})",
                )
        except Exception:  # noqa: BLE001
            task_events.ENQUEUE_ERROR_COUNT += 1
            log.warning("task_events: enqueue finance candidate failed for %s", key, exc_info=True)
        suggested += 1

    return {"tx_synced": tx_res["imported"], "suggestions": suggested}


def register_mail_finance_hooks() -> None:
    domain_registry.register_mail_finance_hooks(
        domain_registry.MailFinanceHooks(
            fetch_related_context_fn=fetch_related_context,
            save_charge_fn=save_charge,
            link_subscription_notice_fn=link_subscription_notice,
            post_extract_events_fn=post_extract_events,
            close_todo_group_cards_fn=close_todo_group_cards,
            count_active_charges_fn=count_active_charges,
            remind_muted_blocks_fn=remind_muted_blocks,
        )
    )


def unregister_mail_finance_hooks() -> None:
    domain_registry.unregister_mail_finance_hooks()


register_mail_finance_hooks()
