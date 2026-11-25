"""把上层业务模块的写入钩子、变更广播与汇总 provider 统一挂到最底层 hakoniwa.domains（2026-11-22 阶段 5.3）。

服务启动（server.build_app）、命令行入口（cli.main）与测试底座共调同一个 install_domain_hooks()，
确保不同进程里 domains 的联动行为与钩子数量完全一致，同时底层 domains.py 零向上引用。
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

import asyncpg

from . import domains, finance, machine_metrics, mail, streams, wechat_archive
from .seal import Sealer


def _on_resource_changed(c: domains.C) -> None:
    streams.publish_space_event("resource_changed", {"collection": c.name})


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
    await mail.sync_person_contacts(conn, int(row["id"]), raw_contact)


async def _people_after_update(
    conn: asyncpg.Connection,
    row: asyncpg.Record,
    vals: dict[str, Any],
    data: dict[str, Any],
    sealer: Sealer,
) -> bool:
    if "contact" in data:
        raw_contact = data.get("contact") if isinstance(data.get("contact"), str) else ""
        await mail.sync_person_contacts(conn, int(row["id"]), raw_contact)
    return False


async def _people_after_restore(
    conn: asyncpg.Connection, row: asyncpg.Record, sealer: Sealer
) -> None:
    if row["contact"]:
        await mail.sync_person_contacts(conn, int(row["id"]), sealer.open(row["contact"]) or "")


def install_domain_hooks() -> dict[str, Any]:
    """幂等挂上全部上层联动钩子与汇总 provider；返回当前登记摘要。"""
    domains.on_changed(_on_resource_changed, name="streams.publish_space_event")

    domains.on_write("transactions", "prepare_create", _tx_prepare_create, name="finance.normalize_ledger_money")
    domains.on_write("transactions", "before_create", _tx_before_create, name="finance.book_fields")
    domains.on_write("transactions", "after_create", _tx_after_create, name="finance.mark_dups")
    domains.on_write("transactions", "after_update", _tx_after_update, name="finance.reconcile_books")

    domains.on_write("people", "after_create", _people_after_create, name="mail.sync_person_contacts")
    domains.on_write("people", "after_update", _people_after_update, name="mail.sync_person_contacts")
    domains.on_write("people", "after_restore", _people_after_restore, name="mail.sync_person_contacts")

    domains.register_provider("mail.subscriptions", mail.subscriptions)
    domains.register_provider("machine_metrics.latest_by_node", machine_metrics.latest_by_node)
    domains.register_provider("wechat_archive.two_way_sql", lambda: wechat_archive.TWO_WAY_BY_PERSON_SQL)
    domains.register_provider("wechat_archive.person_wechat", wechat_archive.person_wechat)
    return domains.hook_summary()
