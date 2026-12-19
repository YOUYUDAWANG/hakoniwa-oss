"""把上层业务模块的写入钩子、变更广播与汇总 provider 统一挂到最底层 hakoniwa.domains（2026-11-22 阶段 5.3）。

服务启动（server.build_app）、命令行入口（cli.main）与测试底座共调同一个 install_domain_hooks()，
确保不同进程里 domains 的联动行为与钩子数量完全一致，同时底层 domains.py 零向上引用。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import asyncpg

from . import domain_action, domain_registry, domains, finance, finance_mail_ingest, gcal, machine_metrics, mail_projection, shop, subscriptions, wechat_archive
from .seal import Sealer


def _on_resource_changed(c: domains.C) -> None:
    domain_action.emit_space_event("resource_changed", {"collection": c.name})


async def _tx_prepare_create(conn: asyncpg.Connection, data: dict[str, Any], source: str) -> None:
    raw_cur = data.get("currency")
    raw_amt = data.get("amount")
    if raw_cur is None or raw_amt is None:
        return
    cur = str(raw_cur).strip().upper()
    if not cur or cur == "JPY":
        return
    try:
        amt = Decimal(str(raw_amt).replace(",", "").strip())
    except InvalidOperation:
        return
    acct_id: int | None = None
    raw_acct = data.get("account_id")
    if raw_acct not in (None, ""):
        try:
            acct_id = int(str(raw_acct).strip())
        except ValueError:
            acct_id = None
    tx_amt, tx_cur, tx_note = await finance.normalize_ledger_money(
        conn,
        amt,
        cur,
        note=str(data.get("note") or ""),
        account_id=acct_id,
        source=source,
        book=str(data.get("book") or ""),
    )
    data["amount"] = tx_amt
    data["currency"] = tx_cur
    if tx_note != str(data.get("note") or ""):
        data["note"] = tx_note


def _tx_before_create(vals: dict[str, Any], data: dict[str, Any]) -> None:
    finance.book_fields(vals, data)


async def _tx_prepare_update(
    conn: asyncpg.Connection,
    data: dict[str, Any],
    before: asyncpg.Record,
    sealer: Sealer,
) -> None:
    if "currency" not in data and "amount" not in data:
        return
    cur = str(data.get("currency") if data.get("currency") is not None else (before["currency"] or "JPY")).strip().upper()
    if not cur or cur == "JPY":
        return
    raw_amt = data.get("amount") if data.get("amount") is not None else before["amount"]
    if raw_amt is None:
        return
    try:
        amt = Decimal(str(raw_amt).replace(",", "").strip())
    except InvalidOperation:
        return
    acct_id: int | None = None
    raw_acct = data.get("account_id") if "account_id" in data else before["account_id"]
    if raw_acct not in (None, ""):
        try:
            acct_id = int(str(raw_acct).strip())
        except ValueError:
            acct_id = None
    if "note" in data and data["note"] is not None:
        raw_note = str(data["note"])
    else:
        raw_note = sealer.open(before["note"]) if before["note"] else ""
    book = str(data.get("book") if data.get("book") is not None else (before["book"] or ""))
    source = str(before["source"] or "")
    tx_amt, tx_cur, tx_note = await finance.normalize_ledger_money(
        conn,
        amt,
        cur,
        note=raw_note,
        account_id=acct_id,
        source=source,
        book=book,
    )
    data["amount"] = tx_amt
    data["currency"] = tx_cur
    if tx_note != raw_note:
        data["note"] = tx_note


async def _sub_prepare_update(
    conn: asyncpg.Connection, work: dict[str, Any], before: asyncpg.Record, sealer: Sealer
) -> None:
    del conn, sealer
    if "anchor_day" in work and work["anchor_day"] not in (None, ""):
        ad = finance.normalize_anchor_day(work["anchor_day"])
        if ad is None:
            raise domains.Invalid("原始扣款日必须在 1–31 之间")
        work["anchor_day"] = ad
        return
    if "next_renewal" in work and "anchor_day" not in work:
        raw_nxt = work.get("next_renewal")
        if raw_nxt in (None, ""):
            work["anchor_day"] = None
            return
        try:
            nxt_d = raw_nxt if isinstance(raw_nxt, date) else date.fromisoformat(str(raw_nxt).strip()[:10])
        except ValueError:
            return
        if nxt_d != before["next_renewal"]:
            work["anchor_day"] = nxt_d.day
        elif before["anchor_day"] is not None:
            work["anchor_day"] = int(before["anchor_day"])
        else:
            work["anchor_day"] = nxt_d.day


def _sub_before_write(vals: dict[str, Any], data: dict[str, Any]) -> None:
    bk = vals.get("book")
    if bk in finance.BOOK_OWNER:
        vals["owner"] = finance.BOOK_OWNER[bk]
    elif "owner" in vals and "book" not in vals:
        vals["book"] = "合伙卡牌" if vals["owner"] == "公司" else "个人收支"
    if "mail_billed" not in data and ("kind" in vals or "category" in vals):
        if vals.get("kind") == "installment" or vals.get("category") == "住房":
            vals["mail_billed"] = False
    if "anchor_day" in vals and vals["anchor_day"] is not None:
        ad = finance.normalize_anchor_day(vals["anchor_day"])
        if ad is None:
            raise domains.Invalid("原始扣款日必须在 1–31 之间")
        vals["anchor_day"] = ad
    elif "anchor_day" not in vals and isinstance(vals.get("next_renewal"), date):
        vals["anchor_day"] = vals["next_renewal"].day


async def _tx_after_create(
    conn: asyncpg.Connection, row: asyncpg.Record, data: dict[str, Any], sealer: Sealer
) -> None:
    await finance.mark_dups(conn)


async def _tx_after_update(
    conn: asyncpg.Connection,
    row: asyncpg.Record,
    vals: dict[str, Any],
    data: dict[str, Any],
    sealer: Sealer,
) -> bool:
    if not vals.get("book") and row["book_by"] == "pending":
        await finance.reconcile_books(conn, sealer, ids=[row["id"]])
        return True
    return False


async def _people_after_create(
    conn: asyncpg.Connection, row: asyncpg.Record, data: dict[str, Any], sealer: Sealer
) -> None:
    raw_contact = data.get("contact") if isinstance(data.get("contact"), str) else ""
    await domains.sync_person_contacts(conn, int(row["id"]), raw_contact)


async def _people_after_update(
    conn: asyncpg.Connection,
    row: asyncpg.Record,
    vals: dict[str, Any],
    data: dict[str, Any],
    sealer: Sealer,
) -> bool:
    if "contact" in data:
        raw_contact = data.get("contact") if isinstance(data.get("contact"), str) else ""
        await domains.sync_person_contacts(conn, int(row["id"]), raw_contact)
    return False


async def _people_after_restore(
    conn: asyncpg.Connection, row: asyncpg.Record, sealer: Sealer
) -> None:
    if row["contact"]:
        await domains.sync_person_contacts(conn, int(row["id"]), sealer.open(row["contact"]) or "")


def install_mail_domain_hooks() -> None:
    """幂等挂上邮箱域所需的财务入账、日历 ICS 与人脉联系人钩子（供 Core 与独立 mail_app 共用）。"""
    domains.on_write("transactions", "prepare_create", _tx_prepare_create, name="finance.normalize_ledger_money")
    domains.on_write("transactions", "prepare_update", _tx_prepare_update, name="finance.normalize_ledger_money_update")
    domains.on_write("transactions", "before_create", _tx_before_create, name="finance.book_fields")
    domains.on_write("transactions", "after_create", _tx_after_create, name="finance.mark_dups")
    domains.on_write("transactions", "after_update", _tx_after_update, name="finance.reconcile_books")

    domains.on_write("manual_subscriptions", "prepare_update", _sub_prepare_update, name="finance.sub_anchor_update")
    domains.on_write("manual_subscriptions", "before_create", _sub_before_write, name="finance.sub_book_owner")
    domains.on_write("manual_subscriptions", "before_update", _sub_before_write, name="finance.sub_book_owner_update")

    finance_mail_ingest.register_mail_finance_hooks()
    gcal.register_mail_calendar_hooks()
    domain_registry.register_mail_contacts_hooks(
        domain_registry.MailContactsHooks(
            list_people_contact_emails_fn=domains.list_people_contact_emails,
            known_person_emails_fn=domains.known_person_emails,
        )
    )


def install_domain_hooks() -> dict[str, Any]:
    """幂等挂上全部上层联动钩子与汇总 provider；返回当前登记摘要。"""
    domains.on_changed(_on_resource_changed, name="streams.publish_space_event")

    install_mail_domain_hooks()

    domains.on_write("people", "after_create", _people_after_create, name="domains.sync_person_contacts")
    domains.on_write("people", "after_update", _people_after_update, name="domains.sync_person_contacts")
    domains.on_write("people", "after_restore", _people_after_restore, name="domains.sync_person_contacts")

    domains.register_provider("mail.subscriptions", subscriptions.subscriptions)
    domains.register_provider("shop.digest", shop.digest)
    domains.register_provider("machine_metrics.latest_by_node", machine_metrics.latest_by_node)
    domains.register_provider("wechat_archive.two_way_sql", lambda: wechat_archive.TWO_WAY_BY_PERSON_SQL)
    domains.register_provider("wechat_archive.person_wechat", wechat_archive.person_wechat)

    mail_projection.register_mail_projection_probes()
    return domains.hook_summary()
