"""原件地窖（The Cellar）：按需解密钻取抽屉（Sheet）与跨源审计检索。

设计铁律：
1. 平时沉入地下，仅在用户点击书桌证据角标、观测台图表节点或底栏静音低语时按需唤醒；
2. 全程使用 `Sealer` 按需解密邮件原信、个人账本、煤炉在途单、人脉档案与静音护盾拦截日志；
3. 严守 `ref` 物理分轨：`personal_finance` 钻取硬编码 `owner = '个人'`，绝不泄漏或混入任何公司/煤炉流水；
   `mercari` 钻取硬编码只读 `escrow_orders` 与 `owner = '公司'` 流水。
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import json
import logging
import re
from typing import Any, Callable

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock, domain_registry, event_coalescer, finance, fx, growth, inventory, living_desk, mail_projection, observatory, project_pulse, screen_time, shop, subscriptions, t3_dispatch
from .auth import Principal
from .seal import Sealer, open_if_sealed as _open_if_sealed

log = logging.getLogger("hakoniwa.cellar")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HOUR_RANGE_TAIL_RE = re.compile(r"\d{2}:\d{2}\s*[-–]\s*\d{2}:\d{2}\s*$")


def _iso(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


# ---------- 各类原件钻取构建器 ----------


async def _sheet_mail(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    if not ident:
        rows = await mail_projection.fetch_recent_messages(conn, limit=20)
        return {
            "kind": "mail",
            "id": "recent",
            "kind_label": "信件原件匣",
            "title": "近期收件原件",
            "subtitle": f"共展示最近 {len(rows)} 封来信",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": "点选任意一封可展开解密原信正文。",
            "fields": [],
            "body_text": "",
            "items": [
                {
                    "id": str(r["id"]),
                    "kind": "mail",
                    "title": _open_if_sealed(sealer, r["subject"]) or "（无主题）",
                    "subtitle": _open_if_sealed(sealer, r["sender"]),
                    "amount": None,
                    "at": _iso(r["received_at"]),
                }
                for r in rows
            ],
        }

    r, info = await mail_projection.fetch_message_detail(conn, ident)
    if r is None:
        return None
    subject = _open_if_sealed(sealer, r["subject"]) or "（无主题）"
    sender = _open_if_sealed(sealer, r["sender"]) or "未知发件人"
    body_txt = (
        _open_if_sealed(sealer, r["sealed_body"])
        if r["sealed_body"]
        else _open_if_sealed(sealer, r["body"])
    )
    summary = _open_if_sealed(sealer, info["summary"]) if info and info["summary"] else ""
    action_txt = _open_if_sealed(sealer, info["action"]) if info and info["action"] else ""

    fields = [
        {"label": "发件人", "value": sender},
        {"label": "收信时间", "value": _iso(r["received_at"])[:19].replace("T", " ")},
    ]
    if info and info["kind"]:
        fields.append({"label": "信件归类", "value": str(info["kind"])})
    if info and info["due"]:
        fields.append({"label": "截止日期", "value": _iso(info["due"])})
    if action_txt:
        fields.append({"label": "待办提示", "value": action_txt})

    return {
        "kind": "mail",
        "id": str(r["id"]),
        "kind_label": "来信原件",
        "title": subject,
        "subtitle": sender,
        "verified_at": _iso(r["received_at"]),
        "summary": summary or "原信已按需解密，正文仅供本人查阅。",
        "fields": fields,
        "body_text": body_txt.strip()[:20000],
        "items": [],
    }


async def _sheet_mail_outbox(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    if not ident.isdigit():
        return None
    r = await mail_projection.fetch_outbox_item(conn, int(ident))
    if r is None:
        return None
    subj = _open_if_sealed(sealer, r["subject"]) or "（未命名回信草稿）"
    raw_tos = r["to_addrs"] or []
    to_addr = ", ".join(_open_if_sealed(sealer, x) for x in raw_tos)
    body_txt = _open_if_sealed(sealer, r["body"])
    return {
        "kind": "mail_outbox",
        "id": str(r["id"]),
        "kind_label": "拟好的回信草稿",
        "title": subj,
        "subtitle": f"收件人：{to_addr}" if to_addr else "待发送草稿",
        "verified_at": _iso(r["created_at"]),
        "summary": f"当前状态：{r['status']}（仅在本人确认后才会发出）",
        "fields": [
            {"label": "收件人", "value": to_addr},
            {"label": "发件状态", "value": str(r["status"])},
        ],
        "body_text": body_txt,
        "items": [],
    }


# 明细弹窗按账本取：个人生活账只看「个人收支」，公司账看合伙卡牌 + 自营生意，另有代购、合伙、自营三本单看（2026-11-15 四本账）
_SHEET_BOOKS: dict[str, tuple[tuple[str, ...], str, str, str]] = {
    "personal_finance": (("个人收支",), "个人生活账", "个人", "个人"),
    "company_finance": (("合伙卡牌", "自营生意"), "公司经营账", "公司", "公司"),
    "book_daigou": (("代购",), "代购账", "代购", "个人"),
    "book_partner": (("合伙卡牌",), "合伙卡牌账", "合伙卡牌", "公司"),
    "book_own": (("自营生意",), "自营生意账", "自营", "公司"),
}
_BOOK_BY_TEXT = {"manual": "明确定的", "rule": "按规则分的", "guess": "拿不准，等你确认", "pending": "还没细分"}


def _tx_record(r: Any, sealer: Sealer, charge_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    d = r if isinstance(r, dict) else dict(r)
    amt = d.get("amount")
    cm = charge_meta or {}
    return {
        "collection": "transactions",
        "id": int(d["id"]),
        "on_date": _iso(d.get("on_date"))[:10],
        "direction": str(d.get("direction") or "支出"),
        "amount": float(amt) if amt is not None else 0.0,
        "currency": observatory.currency_code(d.get("currency")),
        "category": str(d.get("category") or "其他"),
        "merchant": str(d.get("merchant") or ""),
        "owner": str(d.get("owner") or "个人"),
        "book": str(d.get("book") or "个人收支"),
        "book_by": str(d.get("book_by") or ""),
        "source": str(d.get("source") or ""),
        "ext_id": str(d.get("ext_id") or ""),
        "mail_message_id": str(cm.get("message_id") or ""),
        "mail_account": str(cm.get("account") or ""),
        "auth_stage": str(cm.get("auth_stage") or "final"),
        "void_reason": str(d.get("void_reason") or ""),
        "dup_of": d.get("dup_of"),
        "note": _open_if_sealed(sealer, d.get("note")),
        "updated_at": _iso(d.get("updated_at")),
    }


async def _charge_meta_for_tx_rows(conn: asyncpg.Connection, rows: list[Any]) -> dict[int, dict[str, Any]]:
    charge_ids: list[int] = []
    tx_to_cid: dict[int, int] = {}
    for r in rows:
        ext = str(r["ext_id"] or "")
        if r["source"] == "mail" and ext.startswith("charge:") and ext[7:].isdigit():
            cid = int(ext[7:])
            charge_ids.append(cid)
            tx_to_cid[int(r["id"])] = cid
    if not charge_ids:
        return {}
    c_rows = await conn.fetch(
        "SELECT id, message_id, account, auth_stage FROM charges WHERE id = ANY($1::bigint[])",
        charge_ids,
    )
    by_cid = {
        int(cr["id"]): {
            "message_id": str(cr["message_id"] or ""),
            "account": str(cr["account"] or ""),
            "auth_stage": str(cr["auth_stage"] or "final"),
        }
        for cr in c_rows
    }
    return {tx_id: by_cid[cid] for tx_id, cid in tx_to_cid.items() if cid in by_cid}


def _budget_record(r: Any, sealer: Sealer) -> dict[str, Any]:
    d = r if isinstance(r, dict) else dict(r)
    return {
        "collection": "budgets",
        "id": int(d["id"]),
        "category": str(d.get("category") or "其他"),
        "owner": str(d.get("owner") or "个人"),
        "currency": observatory.currency_code(d.get("currency")),
        "monthly_limit": float(d.get("monthly_limit") or 0.0),
        "note": _open_if_sealed(sealer, d.get("note")),
        "updated_at": _iso(d.get("updated_at")),
    }


def _sub_record(r: Any, sealer: Sealer, *, latest_mail_id: str = "", bank_notice: dict[str, Any] | None = None) -> dict[str, Any]:
    del sealer  # manual_subscriptions.note 不是封存列
    d = r if isinstance(r, dict) else dict(r)
    ow = str(d.get("owner") or "个人")
    return {
        "collection": "manual_subscriptions",
        "id": int(d["id"]),
        "service": str(d.get("service") or ""),
        "plan": str(d.get("plan") or ""),
        "kind": str(d.get("kind") or "fixed"),
        "category": str(d.get("category") or ("公司经营" if ow == "公司" else "通讯订阅")),
        "book": str(d.get("book") or ("合伙卡牌" if ow == "公司" else "个人收支")),
        "installment_current": d.get("installment_current"),
        "installment_total": d.get("installment_total"),
        "mail_billed": bool(d.get("mail_billed", False)),
        "latest_mail_id": latest_mail_id,
        "bank_notice": bank_notice,
        "amount": float(d.get("amount") or 0.0),
        "currency": observatory.currency_code(d.get("currency")),
        "period": str(d.get("period") or "month"),
        "next_renewal": _iso(d.get("next_renewal"))[:10],
        "owner": ow,
        "replaces_key": str(d.get("replaces_key") or ""),
        "note": str(d.get("note") or ""),
        "active": bool(d.get("active", True)),
        "updated_at": _iso(d.get("updated_at")),
    }


def _shop_order_item(r: Any, kind: str) -> dict[str, Any]:
    mkt = str(r["marketplace"] or "").strip()
    raw_title = str(r["title"] or r["ext_id"] or "成交订单").strip()
    title = f"{mkt}：{raw_title}" if mkt and not raw_title.startswith(mkt) else raw_title
    net_val = r["net_jpy"]
    gross_val = float(r["gross_jpy"] or 0.0)
    amt = float(net_val) if net_val is not None else gross_val
    sub_parts: list[str] = []
    if net_val is not None:
        net_f = float(net_val)
        sub_parts.append(
            f"实收 ¥{net_f:,.0f}" + (f"（售价 ¥{gross_val:,.0f}）" if gross_val and round(gross_val, 2) != round(net_f, 2) else "")
        )
    else:
        sub_parts.append(f"暂按售价 ¥{gross_val:,.0f}（待刷新结算明细）")
    if r["cost_fen"] is not None:
        sub_parts.append(f"成本 CN¥{float(r['cost_fen']) / 100:,.2f}")
    else:
        sub_parts.append("成本未登记")
    if r["item_id"]:
        sub_parts.append(f"单号 {r['item_id']}")
    return {
        "id": f"order:{r['id']}",
        "kind": kind,
        "title": title,
        "subtitle": " · ".join(sub_parts),
        "amount": amt,
        "signed": True,
        "currency": "JPY",
        "at": _iso(r["sold_on"]),
    }


def _tx_list_item(
    r: Any,
    sealer: Sealer,
    kind: str,
    books: tuple[str, ...],
    who: str,
    cm: dict[str, Any] | None,
) -> dict[str, Any]:
    meta = cm or {}
    return {
        "id": str(r["id"]),
        "kind": kind,
        "mail_message_id": str(meta.get("message_id") or ""),
        "auth_stage": str(meta.get("auth_stage") or "final"),
        "title": r["merchant"] or r["category"] or f"{who}流水",
        "subtitle": " · ".join(
            x for x in (
                r["book"] if len(books) > 1 else "",
                r["category"] or "其他",
                "预授权" if meta.get("auth_stage") == "preauth" else "",
                f"不计入：{r['void_reason']}" if r["void_reason"] else "",
                "拿不准，等你确认" if r["book_by"] == "guess" else "",
                _open_if_sealed(sealer, r["note"])[:48],
            ) if x
        ),
        "amount": float(r["amount"] or 0.0) * (-1 if r["direction"] == "支出" else 1),
        "signed": True,
        "currency": observatory.currency_code(r["currency"]),
        "at": _iso(r["on_date"]),
        "record": _tx_record(r, sealer, meta),
    }


async def _sheet_business_orders(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    key: str,
    books: tuple[str, ...],
    track_label: str,
    who: str,
    owner_scope: str,
    today_d: date,
) -> dict[str, Any]:
    """合伙卡牌 / 自营生意实收钻取：与 observatory._build_business_book 共用 shop_orders 单一口径，
    按日钻取时一并附上当日该账本支出流水，避免图表与明细打架。"""
    membership = "shared" if kind == "book_partner" else "own"
    books_l = list(books)
    end_d = today_d if key == "orders-30d" else date.fromisoformat(key)
    start_d = end_d - timedelta(days=29) if key == "orders-30d" else end_d
    receipts = await shop.receipts_by_day(conn, membership, start_d, end_d)
    order_count = sum(r["cnt"] for r in receipts)
    rev_total = sum(r["rev"] for r in receipts)
    order_rows = await conn.fetch(
        """SELECT * FROM shop_orders
           WHERE membership = $1 AND sold_on BETWEEN $2 AND $3
           ORDER BY sold_on DESC, id DESC LIMIT 100""",
        membership, start_d, end_d,
    )
    order_label = f"展示最近 {len(order_rows)} 单，共 {order_count} 单" if order_count > len(order_rows) else f"共 {order_count} 单"
    if key == "orders-30d":
        items = [_shop_order_item(r, kind) for r in order_rows]
        return {
            "kind": kind,
            "id": key,
            "kind_label": f"{track_label}实收订单",
            "sheet_mode": "",
            "default_book": books[0],
            "owner": owner_scope,
            "title": f"{track_label}近 30 日实收",
            "subtitle": f"{start_d.isoformat()} 至 {end_d.isoformat()} （{order_label}）",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": f"近 30 日实收合计 ¥{rev_total:,.0f}（{order_count} 单，与经济页同口径）。",
            "fields": [
                {"label": "账本", "value": "、".join(books)},
                {"label": "成交单数", "value": f"{order_count} 单"},
                {"label": "实收合计", "value": f"¥{rev_total:,.0f}"},
            ],
            "body_text": "",
            "items": items,
        }

    expense_filter = "book = ANY($1::text[]) AND dup_of IS NULL AND direction = '支出' AND on_date = $2"
    expenses = await conn.fetch(
        f"""SELECT currency, count(*) AS cnt, SUM(amount) FILTER (WHERE void_reason = '') AS total
            FROM transactions WHERE {expense_filter} GROUP BY currency""", books_l, end_d,
    )
    exp_rows = await conn.fetch(
        f"SELECT * FROM transactions WHERE {expense_filter} ORDER BY id DESC LIMIT 50", books_l, end_d,
    )
    spent_bag: dict[str, float] = {}
    for r in expenses:
        if r["total"] is not None:
            observatory.add_money(spent_bag, r["currency"], float(r["total"]))
    cm_map = await _charge_meta_for_tx_rows(conn, list(exp_rows))
    items = [_shop_order_item(r, kind) for r in order_rows] + [
        _tx_list_item(r, sealer, kind, books, who, cm_map.get(int(r["id"])))
        for r in exp_rows
    ]
    fields = [
        {"label": "账本", "value": "、".join(books)},
        {"label": "成交单数", "value": f"{order_count} 单"},
        {"label": "实收合计", "value": f"¥{rev_total:,.0f}"},
    ]
    subtitle = f"{key} 当日{who}实收（{order_label}）"
    summary = f"当日实收合计 ¥{rev_total:,.0f}（{order_count} 单，与每日实收图同口径）。"
    exp_count = sum(r["cnt"] for r in expenses)
    if exp_count:
        subtitle += f" · 支出 {exp_count} 笔"
        if exp_count > len(exp_rows):
            subtitle += f"（展示最近 {len(exp_rows)} 笔）"
    if spent_bag:
        exp_phrase = observatory.format_money_phrase(spent_bag)
        fields.append({"label": "当日支出", "value": exp_phrase})
        summary = f"当日实收合计 ¥{rev_total:,.0f}（{order_count} 单）；当日另记支出 {exp_phrase}。"
    elif exp_count:
        subtitle += "（已标不计入）"
    return {
        "kind": kind,
        "id": key,
        "kind_label": f"{track_label}明细",
        "sheet_mode": "tx_list",
        "default_book": books[0],
        "owner": owner_scope,
        "title": f"{track_label}核验单",
        "subtitle": subtitle,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "fields": fields,
        "body_text": "",
        "items": items,
    }


async def _sheet_owner_finance(
    conn: asyncpg.Connection,
    sealer: Sealer,
    ident: str,
    *,
    kind: str = "personal_finance",
    today_d: date | None = None,
) -> dict[str, Any] | None:
    """按账本钻取流水：只取这张单该看的那几本账，别的账混不进来；退货、重复的不算进合计。"""
    books, track_label, who, owner_scope = _SHEET_BOOKS.get(kind, _SHEET_BOOKS["personal_finance"])
    books_l = list(books)
    key = (ident or "").strip()
    if key.isdigit():
        r = await conn.fetchrow(
            "SELECT * FROM transactions WHERE id = $1 AND book = ANY($2::text[])",
            int(key),
            books_l,
        )
        if r is None:
            return None
        cm_map = await _charge_meta_for_tx_rows(conn, [r])
        cm = cm_map.get(int(r["id"])) or {}
        note = _open_if_sealed(sealer, r["note"])
        fields = [
            {"label": "账本", "value": f"{r['book']}（{_BOOK_BY_TEXT.get(r['book_by'], r['book_by'])}）"},
            {"label": "发生日期", "value": _iso(r["on_date"])},
            {"label": "分类", "value": r["category"] or "其他"},
            {"label": "金额", "value": f"{float(r['amount']):,.2f} {r['currency']}"},
            {"label": "商家/对方", "value": r["merchant"] or "—"},
        ]
        if cm.get("auth_stage") == "preauth":
            fields.append({"label": "结算状态", "value": "信用卡预授权（待最终清算）"})
        if cm.get("account"):
            fields.append({"label": "来源邮箱", "value": str(cm["account"])})
        if r["void_reason"]:
            fields.append({"label": "不计入", "value": r["void_reason"]})
        return {
            "kind": kind,
            "id": str(r["id"]),
            "kind_label": f"{track_label}原件",
            "sheet_mode": "tx_edit",
            "default_book": r["book"] or books[0],
            "owner": owner_scope,
            "record": _tx_record(r, sealer, cm),
            "mail_message_id": str(cm.get("message_id") or ""),
            "title": r["merchant"] or r["category"] or f"{who}收支记录",
            "subtitle": f"{_iso(r['on_date'])} · {r['direction']} · {r['book']}",
            "verified_at": _iso(r["updated_at"]),
            "summary": f"{r['direction']} {float(r['amount']):,.2f} {r['currency']}" + ("（不计入）" if r["void_reason"] else ""),
            "fields": fields,
            "body_text": note,
            "items": [],
        }

    today_d = today_d or clock.today()
    month_start = today_d.replace(day=1)

    if key == "subscriptions":
        # 统一走全站单一真源 subscriptions.subscriptions()（手记 + 邮箱识别，已处理覆盖/静音/停订），
        # 并补齐同归属手记表中的已停订记录，供用户核对与恢复。
        sub_pack = await subscriptions.subscriptions(conn, today_d)
        manual_rows = await conn.fetch(
            """SELECT * FROM manual_subscriptions
               WHERE owner = $1
               ORDER BY active DESC, next_renewal NULLS LAST, id DESC
               LIMIT 100""",
            owner_scope,
        )
        manual_by_id = {int(sr["id"]): sr for sr in manual_rows}
        items: list[dict[str, Any]] = []
        active_manual_n = 0
        active_mail_n = 0
        undated_n = 0
        for s in sub_pack.get("subscriptions") or []:
            if s.get("lapsed"):
                continue
            s_owner = "公司" if str(s.get("owner") or "").strip() == "公司" else "个人"
            if s_owner != owner_scope:
                continue
            if not s.get("next_renewal"):
                undated_n += 1
            if s.get("manual") and s.get("manual_id") is not None:
                sr = manual_by_id.get(int(s["manual_id"]))
                if sr is None:
                    continue
                active_manual_n += 1
                l_mid = str(s.get("latest_mail_id") or "")
                b_notice = s.get("bank_notice")
                items.append({
                    "id": str(sr["id"]),
                    "kind": "subscription",
                    "source": "manual",
                    "source_label": "手记",
                    "sub_key": f"manual:{sr['id']}",
                    "active": True,
                    "mail_message_id": l_mid,
                    "bank_notice": b_notice,
                    "title": sr["service"] or "未命名订阅",
                    "subtitle": _sub_subtitle(sr, source_label="手记", bank_notice=b_notice),
                    "amount": float(sr["amount"] or 0.0),
                    "currency": observatory.currency_code(sr["currency"]),
                    "at": _iso(sr["next_renewal"]),
                    "record": _sub_record(sr, sealer, latest_mail_id=l_mid, bank_notice=b_notice),
                })
            else:
                active_mail_n += 1
                sub_key = str(s.get("sub_key") or "")
                cur = observatory.currency_code(s.get("currency"))
                amt = float(s.get("amount") or 0.0)
                period_val = str(s.get("period") or "")
                nxt_iso = str(s.get("next_renewal") or "")
                l_mid = str(s.get("latest_mail_id") or "")
                items.append({
                    "id": sub_key,
                    "kind": "subscription",
                    "source": "mail",
                    "source_label": "邮箱识别",
                    "sub_key": sub_key,
                    "active": True,
                    "estimated": bool(s.get("estimated")),
                    "mail_message_id": l_mid,
                    "title": str(s.get("merchant") or "未命名订阅"),
                    "subtitle": _mail_sub_subtitle(s),
                    "amount": amt,
                    "currency": cur,
                    "at": nxt_iso,
                    "record": None,
                    "override_draft": {
                        "collection": "manual_subscriptions",
                        "service": str(s.get("merchant") or ""),
                        "plan": str(s.get("product") or ""),
                        "kind": "fixed",
                        "category": str(s.get("category") or ("公司经营" if owner_scope == "公司" else "通讯订阅")),
                        "book": str(s.get("book") or books[0]),
                        "mail_billed": True,
                        "amount": amt,
                        "currency": cur,
                        "period": period_val if period_val in _SUB_PERIOD_WORDS else "month",
                        "next_renewal": nxt_iso[:10],
                        "owner": owner_scope,
                        "replaces_key": sub_key,
                        "note": "",
                        "active": True,
                    },
                })
        stopped_rows = [sr for sr in manual_rows if not sr["active"]]
        for sr in stopped_rows:
            items.append({
                "id": str(sr["id"]),
                "kind": "subscription",
                "source": "manual",
                "source_label": "手记",
                "sub_key": f"manual:{sr['id']}",
                "active": False,
                "title": sr["service"] or "未命名订阅",
                "subtitle": _sub_subtitle(sr, source_label="手记"),
                "amount": float(sr["amount"] or 0.0),
                "currency": observatory.currency_code(sr["currency"]),
                "at": _iso(sr["next_renewal"]),
                "record": _sub_record(sr, sealer),
            })
        active_n = active_manual_n + active_mail_n
        sub_detail = f"在订 {active_n} 项（手记 {active_manual_n} · 邮箱识别 {active_mail_n}）"
        if stopped_rows:
            sub_detail += f" · 已停 {len(stopped_rows)} 项"
        fields = [
            {"label": "归属", "value": owner_scope},
            {"label": "在订项数", "value": f"{active_n} 项（手记 {active_manual_n} · 邮箱识别 {active_mail_n}）"},
        ]
        if undated_n:
            fields.append({"label": "没写下次扣款", "value": f"{undated_n} 项"})
        return {
            "kind": kind,
            "id": "subscriptions",
            "kind_label": f"{who}固定订阅",
            "sheet_mode": "subscriptions",
            "default_book": books[0],
            "owner": owner_scope,
            "title": f"{who}固定订阅明细",
            "subtitle": f"{who}自动续费项目 · {sub_detail}",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": "手记与邮箱自动识别的在订项目都在这里。手记项点开可改；邮箱识别项可转成手记修正归属与续费日，或静音不再计入。",
            "fields": fields,
            "body_text": "",
            "active_count": active_n,
            "undated_count": undated_n,
            "items": items,
        }

    if key == "budget":
        b_rows = await conn.fetch(
            "SELECT * FROM budgets WHERE owner = $1 ORDER BY currency, category LIMIT 50",
            owner_scope,
        )
        spent_rows = await conn.fetch(
            """SELECT currency, COALESCE(NULLIF(category, ''), '其他') AS cat, COALESCE(sum(amount), 0) AS total
               FROM transactions
               WHERE book = ANY($1::text[]) AND dup_of IS NULL AND void_reason = '' AND direction = '支出'
                 AND on_date >= $2 AND on_date <= $3
               GROUP BY currency, cat""",
            books_l,
            month_start,
            today_d,
        )
        spent_map = {
            (observatory.currency_code(sr["currency"]), str(sr["cat"])): float(sr["total"] or 0.0)
            for sr in spent_rows
        }
        return {
            "kind": kind,
            "id": "budget",
            "kind_label": f"{who}月度预算",
            "sheet_mode": "budgets",
            "default_book": books[0],
            "owner": owner_scope,
            "title": f"{who}月度预算设定",
            "subtitle": f"{who}各分类月度支出上限（已设 {len(b_rows)} 项）",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": "点按已有预算可修改月度上限，或点击新增为某分类设定预算。",
            "fields": [
                {"label": "归属", "value": owner_scope},
                {"label": "已设预算", "value": f"{len(b_rows)} 项"},
            ],
            "body_text": "",
            "items": [
                {
                    "id": str(br["id"]),
                    "kind": "budget",
                    "title": str(br["category"] or "其他"),
                    "subtitle": (
                        f"本月已花 {spent_map.get((observatory.currency_code(br['currency']), str(br['category'] or '其他')), 0.0):,.0f} "
                        f"{observatory.currency_code(br['currency'])}"
                        + (f" · {_open_if_sealed(sealer, br['note'])[:30]}" if _open_if_sealed(sealer, br["note"]) else "")
                    ),
                    "amount": float(br["monthly_limit"] or 0.0),
                    "currency": observatory.currency_code(br["currency"]),
                    "at": "",
                    "record": _budget_record(br, sealer),
                }
                for br in b_rows
            ],
        }

    # 合伙卡牌 / 自营生意的按日实收与近 30 日实收统一走 shop_orders，与经济页图表及大数字保持同一口径
    if kind in ("book_partner", "book_own") and (_DATE_RE.match(key) or key == "orders-30d"):
        return await _sheet_business_orders(
            conn,
            sealer,
            kind=kind,
            key=key,
            books=books,
            track_label=track_label,
            who=who,
            owner_scope=owner_scope,
            today_d=today_d,
        )

    # 按日期、本月、近30天支出、分类、待确认或近期列表钻取（先全量统计笔数与合计，明细列表再做 LIMIT，避免截断假合计）
    where_sql = ""
    where_params: list[Any] = [books_l]
    row_limit = 50
    label_prefix = ""
    if _DATE_RE.match(key):
        d_val = date.fromisoformat(key)
        where_sql = "book = ANY($1::text[]) AND dup_of IS NULL AND on_date = $2"
        where_params.append(d_val)
        label_prefix = f"{key} 当日{who}流水"
    elif key == "month":
        where_sql = (
            "book = ANY($1::text[]) AND dup_of IS NULL AND void_reason = '' AND direction = '支出'"
            " AND on_date >= $2 AND on_date <= $3"
        )
        where_params.extend([month_start, today_d])
        row_limit = 100
        label_prefix = f"本月{who}支出流水（{month_start.isoformat()} 起）"
    elif key == "expense30d":
        start_30d = today_d - timedelta(days=29)
        where_sql = (
            "book = ANY($1::text[]) AND dup_of IS NULL AND void_reason = '' AND direction = '支出'"
            " AND on_date >= $2 AND on_date <= $3"
        )
        where_params.extend([start_30d, today_d])
        row_limit = 100
        label_prefix = f"近 30 天{who}支出流水（{start_30d.isoformat()} 起）"
    elif key.startswith(("category:", "cat:")):
        cat_name = key.split(":", 1)[1].strip()
        period_start = month_start if kind == "personal_finance" else (today_d - timedelta(days=29))
        period_label = "本月" if kind == "personal_finance" else "近 30 天"
        p_where = (
            "book = ANY($1::text[]) AND dup_of IS NULL AND void_reason = '' AND direction = '支出'"
            " AND COALESCE(NULLIF(category, ''), '其他') = $2"
            " AND on_date >= $3 AND on_date <= $4"
        )
        p_params = [books_l, cat_name, period_start, today_d]
        hit_cnt = int(await conn.fetchval(f"SELECT count(*) FROM transactions WHERE {p_where}", *p_params) or 0)
        if hit_cnt > 0:
            where_sql, where_params = p_where, p_params
            label_prefix = f"分类「{cat_name}」{period_label}{who}支出"
        else:
            where_sql = (
                "book = ANY($1::text[]) AND dup_of IS NULL"
                " AND COALESCE(NULLIF(category, ''), '其他') = $2"
            )
            where_params = [books_l, cat_name]
            label_prefix = f"分类「{cat_name}」{who}流水（{period_label}暂无支出）"
    elif key == "guess":
        where_sql = "book = ANY($1::text[]) AND dup_of IS NULL AND void_reason = '' AND book_by = 'guess'"
        label_prefix = "拿不准归哪本账、先放在这里的"
    else:
        where_sql = "book = ANY($1::text[]) AND dup_of IS NULL"
        row_limit = 40
        label_prefix = f"近期{track_label}流水"

    total_cnt = int(await conn.fetchval(f"SELECT count(*) FROM transactions WHERE {where_sql}", *where_params) or 0)
    agg_rows = await conn.fetch(
        f"""SELECT direction, currency, COALESCE(SUM(amount), 0) AS total
            FROM transactions
            WHERE {where_sql} AND void_reason = ''
            GROUP BY direction, currency""",
        *where_params,
    )
    rows = await conn.fetch(
        f"""SELECT * FROM transactions
            WHERE {where_sql}
            ORDER BY on_date DESC, id DESC LIMIT ${len(where_params) + 1}""",
        *where_params,
        row_limit,
    )
    trunc_note = f"，下示最近 {len(rows)} 笔" if total_cnt > len(rows) else ""
    subtitle = f"{label_prefix}（共 {total_cnt} 笔{trunc_note}）"

    spent_bag: dict[str, float] = {}
    income_bag: dict[str, float] = {}
    for ar in agg_rows:
        if ar["direction"] == "支出":
            observatory.add_money(spent_bag, ar["currency"], float(ar["total"] or 0.0))
        elif ar["direction"] == "收入":
            observatory.add_money(income_bag, ar["currency"], float(ar["total"] or 0.0))
    fields = [
        {"label": "账本", "value": "、".join(books)},
        {"label": "笔数", "value": f"{total_cnt} 笔" + (f"（下示 {len(rows)} 笔）" if total_cnt > len(rows) else "")},
    ]
    if income_bag and spent_bag:
        income_phrase = observatory.format_money_phrase(income_bag)
        spent_phrase = observatory.format_money_phrase(spent_bag)
        summary = f"本组收入合计 {income_phrase}，支出合计 {spent_phrase}（只算{'、'.join(books)}；重复的收据和退货了的不算）。"
        fields.append({"label": "收入合计", "value": income_phrase})
        fields.append({"label": "支出合计", "value": spent_phrase})
    elif income_bag:
        income_phrase = observatory.format_money_phrase(income_bag)
        summary = f"本组收入合计 {income_phrase}（只算{'、'.join(books)}；重复的收据和退货了的不算）。"
        fields.append({"label": "收入合计", "value": income_phrase})
    else:
        spent_phrase = observatory.format_money_phrase(spent_bag)
        summary = f"本组支出合计 {spent_phrase}（只算{'、'.join(books)}；重复的收据和退货了的不算）。"
        fields.append({"label": "支出合计", "value": spent_phrase})
    cm_map = await _charge_meta_for_tx_rows(conn, list(rows))
    return {
        "kind": kind,
        "id": key or "recent",
        "kind_label": f"{track_label}明细",
        "sheet_mode": "tx_list",
        "default_book": books[0],
        "owner": owner_scope,
        "title": f"{track_label}核验单",
        "subtitle": subtitle,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "fields": fields,
        "body_text": "",
        "items": [
            _tx_list_item(r, sealer, kind, books, who, cm_map.get(int(r["id"])))
            for r in rows
        ],
    }


async def _sheet_personal_finance(
    conn: asyncpg.Connection,
    sealer: Sealer,
    ident: str,
    *,
    today_d: date | None = None,
) -> dict[str, Any] | None:
    """只看「个人收支」这本账：煤炉生意和代购都混不进来。"""
    return await _sheet_owner_finance(conn, sealer, ident, kind="personal_finance", today_d=today_d)


async def _sheet_company_finance(
    conn: asyncpg.Connection,
    sealer: Sealer,
    ident: str,
    *,
    today_d: date | None = None,
) -> dict[str, Any] | None:
    """合伙卡牌 + 自营生意；煤炉在途单仍走 mercari 原件。"""
    return await _sheet_owner_finance(conn, sealer, ident, kind="company_finance", today_d=today_d)


async def _sheet_mercari(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    """独立钻取煤炉在途单（`escrow_orders`）与公司经营流水（`owner = '公司'`）。"""
    key = (ident or "").strip()

    if key.startswith("company_tx:"):
        tx_raw = key.split(":", 1)[1].strip()
        if tx_raw.isdigit():
            r = await conn.fetchrow("SELECT * FROM transactions WHERE id = $1 AND owner = '公司'", int(tx_raw))
            if r is not None:
                note = _open_if_sealed(sealer, r["note"])
                fields = [
                    {"label": "账本", "value": f"{r['book']}（{_BOOK_BY_TEXT.get(r['book_by'], r['book_by'])}）"},
                    {"label": "发生日期", "value": _iso(r["on_date"])},
                    {"label": "分类", "value": r["category"] or "其他"},
                    {"label": "金额", "value": f"{float(r['amount']):,.2f} {r['currency']}"},
                    {"label": "商家/对方", "value": r["merchant"] or "—"},
                ]
                if r["void_reason"]:
                    fields.append({"label": "不计入", "value": r["void_reason"]})
                return {
                    "kind": "company_finance",
                    "id": str(r["id"]),
                    "kind_label": "公司经营账原件",
                    "sheet_mode": "tx_edit",
                    "default_book": r["book"] or "合伙卡牌",
                    "owner": "公司",
                    "record": _tx_record(r, sealer),
                    "title": r["merchant"] or r["category"] or "公司经营流水",
                    "subtitle": f"{_iso(r['on_date'])} · {r['direction']} · {r['book']}",
                    "verified_at": _iso(r["updated_at"]),
                    "summary": f"{r['direction']} {float(r['amount']):,.2f} {r['currency']}" + ("（不计入）" if r["void_reason"] else ""),
                    "fields": fields,
                    "body_text": note,
                    "items": [],
                }
        return None

    if key.isdigit():
        es = await conn.fetchrow("SELECT * FROM escrow_orders WHERE id = $1", int(key))
        if es is not None:
            return {
                "kind": "mercari",
                "id": str(es["id"]),
                "kind_label": "煤炉经营在途单",
                "title": es["title"] or es["ext_id"],
                "subtitle": f"单号 {es['ext_id']} · 阶段：{es['stage']}",
                "verified_at": _iso(es["updated_at"]),
                "summary": f"成交总价 ¥{float(es['gross_amount']):,.0f}，预计到手 ¥{float(es['est_net_amount'] or es['gross_amount']):,.0f}",
                "fields": [
                    {"label": "平台来源", "value": es["marketplace"] or es["source"]},
                    {"label": "外部单号", "value": es["ext_id"]},
                    {"label": "下单日期", "value": _iso(es["ordered_on"])},
                    {"label": "当前阶段", "value": es["stage"]},
                    {"label": "成交总价", "value": f"¥{float(es['gross_amount']):,.0f}"},
                    {"label": "预计净额", "value": f"¥{float(es['est_net_amount'] or es['gross_amount']):,.0f}"},
                ],
                "body_text": es["note"] or "",
                "items": [],
            }

    if key.startswith("stage:"):
        st_name = key.split(":", 1)[1].strip()
        agg = await conn.fetchrow(
            "SELECT count(*) AS cnt, COALESCE(SUM(COALESCE(est_net_amount, gross_amount, 0)), 0) AS net_sum FROM escrow_orders WHERE stage = $1",
            st_name,
        )
        total_orders = int(agg["cnt"] or 0) if agg else 0
        net_sum = round(float(agg["net_sum"] or 0.0), 2) if agg else 0.0
        es_rows = await conn.fetch(
            "SELECT * FROM escrow_orders WHERE stage = $1 ORDER BY ordered_on DESC, id DESC LIMIT 50",
            st_name,
        )
        trunc_s = f"（下示最近 {len(es_rows)} 单）" if total_orders > len(es_rows) else ""
        return {
            "kind": "mercari",
            "id": key,
            "kind_label": "煤炉订单漏斗明细",
            "title": f"煤炉订单 · {st_name}",
            "subtitle": f"共 {total_orders} 单{trunc_s}，预计净额合计 ¥{net_sum:,.0f}",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": "在途订单独立核算，结算回款前不混入已结算现金流。",
            "fields": [
                {"label": "漏斗阶段", "value": st_name},
                {"label": "订单数", "value": f"{total_orders} 单{trunc_s}"},
                {"label": "预计净额", "value": f"¥{net_sum:,.0f}"},
            ],
            "body_text": "",
            "items": [
                {
                    "id": str(r["id"]),
                    "kind": "mercari",
                    "title": r["title"] or r["ext_id"],
                    "subtitle": f"{r['marketplace'] or r['source']} · {r['stage']}",
                    "amount": float(r["est_net_amount"] or r["gross_amount"] or 0.0),
                    "at": _iso(r["ordered_on"]),
                }
                for r in es_rows
            ],
        }

    if _DATE_RE.match(key):
        d_val = date.fromisoformat(key)
        tx_rows = await conn.fetch(
            """SELECT * FROM transactions
               WHERE owner = '公司' AND dup_of IS NULL AND void_reason = '' AND on_date = $1
               ORDER BY id DESC LIMIT 40""",
            d_val,
        )
        es_rows = await conn.fetch(
            "SELECT * FROM escrow_orders WHERE ordered_on = $1 ORDER BY id DESC LIMIT 40",
            d_val,
        )
    else:
        tx_rows = await conn.fetch(
            """SELECT * FROM transactions
               WHERE owner = '公司' AND dup_of IS NULL AND void_reason = ''
               ORDER BY on_date DESC, id DESC LIMIT 25"""
        )
        es_rows = await conn.fetch(
            "SELECT * FROM escrow_orders WHERE stage <> 'cancelled' ORDER BY ordered_on DESC, id DESC LIMIT 25"
        )

    items: list[dict[str, Any]] = []
    for r in es_rows:
        items.append({
            "id": str(r["id"]),
            "kind": "mercari",
            "title": f"[在途/{r['stage']}] {r['title'] or r['ext_id']}",
            "subtitle": f"单号 {r['ext_id']}",
            "amount": float(r["est_net_amount"] or r["gross_amount"] or 0.0),
            "at": _iso(r["ordered_on"]),
        })
    for r in tx_rows:
        items.append({
            "id": f"company_tx:{r['id']}",
            "kind": "mercari_tx",
            "title": r["merchant"] or r["category"] or "公司经营流水",
            "subtitle": f"{r['direction']} · {_open_if_sealed(sealer, r['note'])[:36]}".strip(" ·"),
            "amount": float(r["amount"] or 0.0) * (1 if r["direction"] == "收入" else -1),
            "at": _iso(r["on_date"]),
        })

    return {
        "kind": "mercari",
        "id": key or "overview",
        "kind_label": "煤炉与公司经营台账",
        "title": "煤炉工作室与公司流水单",
        "subtitle": f"在途订单 {len(es_rows)} 笔 · 公司流水 {len(tx_rows)} 笔",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "summary": "公司经营与煤炉在途单独立成账，与个人生活开销完全物理隔离。",
        "fields": [
            {"label": "核算轨道", "value": "公司 / 煤炉工作室"},
            {"label": "在途订单", "value": f"{len(es_rows)} 单"},
            {"label": "已结算流水", "value": f"{len(tx_rows)} 笔"},
        ],
        "body_text": "",
        "items": items,
    }


async def _sheet_person(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    if not ident:
        total_people = int(await conn.fetchval("SELECT count(*) FROM people") or 0)
        rows = await conn.fetch("SELECT id, name, aka, relation, how_met, updated_at FROM people ORDER BY updated_at DESC LIMIT 30")
        trunc_p = f"（下示最近 {len(rows)} 位）" if total_people > len(rows) else ""
        return {
            "kind": "person",
            "id": "list",
            "kind_label": "人脉档案册",
            "title": "人脉与往来原件",
            "subtitle": f"共 {total_people} 位联系人{trunc_p}",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": "点选联系人可解密查看联络方式、历史往来与承诺事项。",
            "fields": [],
            "body_text": "",
            "items": [
                {
                    "id": str(r["id"]),
                    "kind": "person",
                    "title": r["name"],
                    "subtitle": " · ".join(x for x in (r["relation"], _open_if_sealed(sealer, r["how_met"])[:32]) if x),
                    "amount": None,
                    "at": _iso(r["updated_at"]),
                }
                for r in rows
            ],
        }

    row = (
        await conn.fetchrow("SELECT * FROM people WHERE id = $1", int(ident))
        if ident.isdigit()
        else await conn.fetchrow("SELECT * FROM people WHERE name ILIKE '%' || $1 || '%' LIMIT 1", ident)
    )
    if row is None:
        return None
    pid = int(row["id"])
    contact = _open_if_sealed(sealer, row.get("contact"))
    how_met = _open_if_sealed(sealer, row.get("how_met"))
    note = _open_if_sealed(sealer, row.get("note"))
    inters = await conn.fetch(
        "SELECT id, on_date, kind, summary FROM interactions WHERE person_id = $1 ORDER BY on_date DESC, id DESC LIMIT 15",
        pid,
    )
    return {
        "kind": "person",
        "id": str(pid),
        "kind_label": "人物往来档案",
        "title": row["name"],
        "subtitle": " · ".join(x for x in (row.get("relation"), how_met[:40]) if x) or "联系人",
        "verified_at": _iso(row.get("updated_at")),
        "summary": note[:200] if note else "人物备注与近期往来已按需解密。",
        "fields": [
            {"label": "姓名", "value": row["name"]},
            {"label": "别名", "value": row.get("aka") or "—"},
            {"label": "关系", "value": row.get("relation") or "—"},
            {"label": "相识背景", "value": how_met or "—"},
            {"label": "联络方式", "value": contact or "—"},
        ],
        "body_text": note,
        "items": [
            {
                "id": str(ir["id"]),
                "kind": "interaction",
                "title": ir["kind"] or "往来记录",
                "subtitle": _open_if_sealed(sealer, ir["summary"])[:120],
                "amount": None,
                "at": _iso(ir["on_date"]),
            }
            for ir in inters
        ],
    }


_SHIELD_DISPOSITION_LABELS: dict[str, str] = {
    "shielded": "已按静音规则收起",
    "auto_ledger": "已自动记入账本",
    "auto_fixed": "已自动恢复",
    "queued": "暂存待整理",
    "coalesced": "已转交虹夏汇总",
    "dispatched": "已即时提醒处理",
}

_SHIELD_SOURCE_LABELS: dict[str, str] = {
    "mail": "邮件",
    "email": "邮件",
    "gmail": "邮件",
    "github": "代码仓库",
    "calendar": "日程",
    "watch": "后台盯梢",
    "ops": "系统运行",
    "system": "系统运行",
    "hakoniwa": "系统运行",
    "nenrin": "年轮同步",
    "nenrin_reconcile": "年轮同步",
    "mercari": "煤炉与交易",
    "shop": "煤炉与交易",
    "finance": "账本",
    "health": "健康记录",
    "music": "音乐",
    "dev": "编码工坊",
    "hand": "编码工坊",
    "wechat": "微信",
    "fanear": "位置与记录",
    "overland": "位置与记录",
    "webhook": "外部通知",
    "external_webhook": "外部通知",
    "inbound": "外部通知",
    "external": "外部通知",
}

_SHIELD_KIND_LABELS: dict[str, str] = {
    "promo": "推广促销",
    "promotion": "推广促销",
    "marketing": "推广促销",
    "ad": "推广促销",
    "newsletter": "订阅简报",
    "digest": "订阅简报",
    "bill": "账单与收据",
    "charge": "账单与收据",
    "receipt": "账单与收据",
    "invoice": "账单与收据",
    "order": "订单物流",
    "shipping": "订单物流",
    "delivery": "订单物流",
    "notice": "一般通知",
    "notification": "一般通知",
    "info": "一般通知",
    "mail.notice": "一般通知",
    "school": "学校通知",
    "deadline": "截止提醒",
    "security": "安全提醒",
    "ci": "构建与检查",
    "workflow": "构建与检查",
    "build": "构建与检查",
    "health.fail": "运行告警",
    "service.fail": "运行告警",
    "fault": "运行告警",
    "alert": "运行告警",
    "calendar.sync": "日程同步",
}

_SHIELD_RULE_LABELS: dict[str, str] = {
    "flea-platform": "二手交易平台通知静音",
    "mercari-shops-hifi": "煤炉 Shops HiFi 卖家侧来信静音",
    "ci-notification": "代码仓库构建通知静音",
    "promo": "推广促销自动静音",
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _shield_disposition_label(disp: Any) -> str:
    return _SHIELD_DISPOSITION_LABELS.get(str(disp or "").strip().lower(), "已处理")


def _shield_source_label(source: Any) -> str:
    raw = str(source or "").strip()
    if not raw:
        return "通知"
    hit = _SHIELD_SOURCE_LABELS.get(raw.lower())
    if hit:
        return hit
    return raw if _CJK_RE.search(raw) else "其他通知"


def _shield_kind_label(kind: Any) -> str:
    raw = str(kind or "").strip()
    if not raw or raw.lower() in ("other", "event"):
        return ""
    hit = _SHIELD_KIND_LABELS.get(raw.lower())
    if hit:
        return hit
    return raw if _CJK_RE.search(raw) else ""


def _shield_fallback_title(source: Any, kind: Any) -> str:
    src = _shield_source_label(source)
    knd = _shield_kind_label(kind)
    return f"{src} · {knd}" if knd else f"{src}提醒"


def _shield_rule_label(rule_key: Any, rule_notes: dict[str, str] | None = None) -> str:
    raw = str(rule_key or "").strip()
    if not raw:
        return ""
    if rule_notes and raw in rule_notes:
        return rule_notes[raw]
    hit = _SHIELD_RULE_LABELS.get(raw.lower())
    if hit:
        return hit
    low = raw.lower()
    if low.startswith("user:mute:"):
        return "自定义静音规则"
    if low.startswith("user:quiet:"):
        return "自定义降噪规则"
    if low.startswith("user:allow:"):
        return "自定义放行规则"
    if low.startswith("auto:"):
        return "自动收起规则"
    return raw if _CJK_RE.search(raw) else "静音规则"


async def _load_shield_rule_notes(conn: asyncpg.Connection, rule_keys: list[str]) -> dict[str, str]:
    unknown = sorted({k.strip() for k in rule_keys if k and k.strip() and k.strip().lower() not in _SHIELD_RULE_LABELS})
    if not unknown:
        return {}
    rows = await conn.fetch(
        """SELECT rule_key, note, sender_domain, sender_email, keyword
           FROM attention_rules
           WHERE rule_key = ANY($1::text[])""",
        unknown,
    )
    out: dict[str, str] = {}
    for r in rows:
        rk = str(r["rule_key"] or "").strip()
        if not rk:
            continue
        note = str(r["note"] or "").strip()
        if note:
            out[rk] = note[:48]
            continue
        clue = str(r["sender_domain"] or r["sender_email"] or r["keyword"] or "").strip()
        if clue:
            out[rk] = f"静音规则（{clue[:32]}）"
    return out


def _format_shield_local_time(val: Any) -> str:
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(clock.zone()).strftime("%Y-%m-%d %H:%M")
    return _iso(val)[:16].replace("T", " ")


def _shield_payload_note(payload_txt: str) -> str:
    s = (payload_txt or "").strip()
    if not s:
        return ""
    if s.startswith("{") and s.endswith("}"):
        try:
            obj = json.loads(s)
        except ValueError:
            return s
        if isinstance(obj, dict):
            sender = str(obj.get("sender") or "").strip()
            return f"发件人：{sender}" if sender else ""
    return s


async def _sheet_shield(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    key = (ident or "").strip()
    if key.isdigit():
        r = await conn.fetchrow(
            """SELECT id, source, kind, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, occurred_at
               FROM shield_events WHERE id = $1""",
            int(key),
        )
        if r is None:
            return None
        rule_notes = await _load_shield_rule_notes(conn, [str(r["rule_key"] or "")])
        src_label = _shield_source_label(r["source"])
        kind_label = _shield_kind_label(r["kind"])
        disp_label = _shield_disposition_label(r["disposition"])
        rule_label = _shield_rule_label(r["rule_key"], rule_notes)
        title_txt = _open_if_sealed(sealer, r["title_sealed"]) or _shield_fallback_title(r["source"], r["kind"])
        summ_txt = _open_if_sealed(sealer, r["summary_sealed"])
        payload_note = _shield_payload_note(_open_if_sealed(sealer, r["payload_sealed"]))
        body_parts = [p for p in (summ_txt, payload_note) if p]
        fields: list[dict[str, str]] = [{"label": "来源", "value": src_label}]
        if kind_label:
            fields.append({"label": "分类", "value": kind_label})
        fields.append({"label": "处理方式", "value": disp_label})
        if rule_label:
            fields.append({"label": "匹配规则", "value": rule_label})
        fields.append({"label": "时间", "value": _format_shield_local_time(r["occurred_at"])})
        is_quiet = str(r["disposition"] or "") in event_coalescer.QUIET_DISPOSITIONS
        fallback_summary = f"{disp_label}（{rule_label}）" if rule_label else disp_label
        return {
            "kind": "shield",
            "id": str(r["id"]),
            "kind_label": "静音记录" if is_quiet else "提醒记录",
            "title": title_txt,
            "subtitle": " · ".join(p for p in (src_label, disp_label) if p),
            "verified_at": _iso(r["occurred_at"]),
            "summary": summ_txt or fallback_summary,
            "fields": fields,
            "body_text": "\n\n".join(body_parts)[:10000],
            "items": [],
        }

    is_today = key.lower() == "today"
    today_d = clock.today()
    quiet_disps = list(event_coalescer.QUIET_DISPOSITIONS)
    if is_today:
        rows = await conn.fetch(
            """SELECT id, source, kind, tier, disposition, rule_key, title_sealed, summary_sealed, occurred_at
               FROM shield_events
               WHERE disposition = ANY($1::text[])
                 AND (occurred_at AT TIME ZONE 'Asia/Tokyo')::date = $2::date
               ORDER BY occurred_at DESC, id DESC""",
            quiet_disps,
            today_d,
        )
    else:
        rows = await conn.fetch(
            """SELECT id, source, kind, tier, disposition, rule_key, title_sealed, summary_sealed, occurred_at
               FROM shield_events
               WHERE disposition = ANY($1::text[])
               ORDER BY occurred_at DESC, id DESC
               LIMIT 40""",
            quiet_disps,
        )

    rule_notes = await _load_shield_rule_notes(conn, [str(r["rule_key"] or "") for r in rows])
    muted_cnt = sum(1 for r in rows if r["disposition"] == "shielded")
    auto_ledger_cnt = sum(1 for r in rows if r["disposition"] == "auto_ledger")
    auto_fixed_cnt = sum(1 for r in rows if r["disposition"] == "auto_fixed")

    stat_parts: list[str] = []
    if muted_cnt > 0:
        stat_parts.append(f"按静音规则收起 {muted_cnt} 条")
    if auto_ledger_cnt > 0:
        stat_parts.append(f"自动记入账本 {auto_ledger_cnt} 条")
    if auto_fixed_cnt > 0:
        stat_parts.append(f"已自动恢复 {auto_fixed_cnt} 条")

    fields = []
    if rows:
        scope_text = f"今天（{today_d.month}月{today_d.day}日）" if is_today else f"最近 {len(rows)} 条"
        fields.append({"label": "统计范围", "value": scope_text})
        if muted_cnt > 0:
            fields.append({"label": "静音收起", "value": f"{muted_cnt} 条"})
        if auto_ledger_cnt > 0:
            fields.append({"label": "自动入账", "value": f"{auto_ledger_cnt} 条"})
        if auto_fixed_cnt > 0:
            fields.append({"label": "自动恢复", "value": f"{auto_fixed_cnt} 条"})

    if is_today:
        subtitle = " · ".join(stat_parts) if stat_parts else "今天还没有按静音规则收起的提醒"
    else:
        subtitle = f"最近 {len(rows)} 条（{' · '.join(stat_parts)}）" if stat_parts else "近期没有按静音规则收起的提醒"

    items: list[dict[str, Any]] = []
    for r in rows:
        src_label = _shield_source_label(r["source"])
        disp_label = _shield_disposition_label(r["disposition"])
        summ_txt = _open_if_sealed(sealer, r["summary_sealed"])[:80]
        detail = summ_txt or _shield_rule_label(r["rule_key"], rule_notes)
        items.append({
            "id": str(r["id"]),
            "kind": "shield",
            "title": _open_if_sealed(sealer, r["title_sealed"]) or _shield_fallback_title(r["source"], r["kind"]),
            "subtitle": " · ".join(p for p in (src_label, disp_label, detail) if p),
            "amount": None,
            "at": _iso(r["occurred_at"]),
        })

    return {
        "kind": "shield",
        "id": "today" if is_today else "recent",
        "kind_label": "静音记录",
        "title": "今天收起的提醒" if is_today else "近期收起的提醒",
        "subtitle": subtitle,
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "summary": "",
        "fields": fields,
        "body_text": "",
        "items": items,
    }


async def _sheet_dossier(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    d = await living_desk.get_dossier(conn, sealer, ident)
    if d is None:
        return None
    return {
        "kind": "dossier",
        "id": d["slug"],
        "kind_label": "跨源策展卷宗",
        "title": d["title"],
        "subtitle": f"状态：{d['status']} · 优先级 {d['priority']}",
        "verified_at": d["updated_at"] or "",
        "summary": d["narrative"] or "跨源上下文已整合。",
        "fields": [
            {"label": "关联主线", "value": d["project"] or "综合日常"},
            {"label": "截止日期", "value": d["due_date"] or "弹性推进"},
            {"label": "已备半步", "value": d["half_step"] or "待拆解"},
        ],
        "body_text": f"{d['narrative']}\n\n【已替你备好的半步】\n{d['half_step']}".strip(),
        "items": [
            {
                "id": ref["id"],
                "kind": ref["kind"],
                "title": ref["label"],
                "subtitle": f"点击可钻取 {ref['kind']} 原件",
                "amount": None,
                "at": d["updated_at"] or "",
            }
            for ref in d["evidence_refs"]
        ],
    }


async def _sheet_generic(
    conn: asyncpg.Connection,
    sealer: Sealer,
    kind: str,
    ident: str,
    *,
    mark_seen: bool = False,
    nenrin: Any = None,
) -> dict[str, Any] | None:
    if kind in ("brief", "briefs", "making"):
        row = None
        if ident.isdigit():
            row = await conn.fetchrow(
                "SELECT id, kind, slug, on_date, title, body, created_at, seen_at FROM briefs WHERE id = $1",
                int(ident),
            )
        elif ident:
            row = await conn.fetchrow(
                "SELECT id, kind, slug, on_date, title, body, created_at, seen_at FROM briefs WHERE slug = $1 ORDER BY id DESC LIMIT 1",
                ident,
            )
        else:
            row = await conn.fetchrow(
                "SELECT id, kind, slug, on_date, title, body, created_at, seen_at FROM briefs ORDER BY on_date DESC, id DESC LIMIT 1"
            )
        if row is None:
            return None
        from . import viewer
        if mark_seen and row["seen_at"] is None and viewer.writes_allowed():   # 只读旁观打开不算本人看过
            await conn.execute("UPDATE briefs SET seen_at = coalesce(seen_at, now()) WHERE id = $1", row["id"])
        base_kind = str(row["kind"] or "简报").split("·", 1)[0]
        title_txt = _open_if_sealed(sealer, row["title"]) or base_kind
        body_txt = _open_if_sealed(sealer, row["body"])
        return {
            "kind": "brief",
            "id": str(row["id"]),
            "kind_label": base_kind,
            "title": title_txt,
            "subtitle": f"{base_kind} · {row['on_date'].isoformat()}",
            "verified_at": _iso(row["created_at"]),
            "summary": "",
            "fields": [
                {"label": "类型", "value": base_kind},
                {"label": "日期", "value": row["on_date"].isoformat()},
            ],
            "body_text": body_txt,
            "items": [],
        }
    if kind in ("note", "notes", "butler_note"):
        row_n = None
        if ident:
            row_n = await conn.fetchrow(
                "SELECT key, body, by_user, updated_at FROM butler_notes WHERE key = $1",
                ident,
            )
        if row_n is None:
            return None
        return {
            "kind": "note",
            "id": row_n["key"],
            "kind_label": "随身备忘",
            "title": row_n["key"],
            "subtitle": "你记下的偏好" if row_n["by_user"] else "虹夏整理的随身笔记",
            "verified_at": _iso(row_n["updated_at"]),
            "summary": "",
            "fields": [{"label": "标识", "value": row_n["key"]}],
            "body_text": _open_if_sealed(sealer, row_n["body"]),
            "items": [],
        }
    if kind == "wish":
        w = await living_desk.get_wish(conn, sealer, ident)
        if not w:
            return None
        return {
            "kind": "wish",
            "id": w["slug"],
            "kind_label": "心愿与文化雷达",
            "title": w["title"],
            "subtitle": f"状态：{w['status']} · 类型：{w['kind']}",
            "verified_at": w["updated_at"] or "",
            "summary": w["hit_summary"] or w["note"] or "正在持续替你留意外部动向。",
            "fields": [
                {"label": "追踪线索", "value": w["query_hint"] or "—"},
                {"label": "目标价位", "value": f"{w['target_price']} {w['currency']}" if w["target_price"] is not None else "不限"},
            ],
            "body_text": w["note"],
            "items": [],
        }
    provider = domain_registry.get_cellar_provider_for_kind(kind)
    if provider is not None:
        return await provider.sheet_fn(conn, ident)
    if kind in ("goal", "project"):
        if ident.isdigit():
            g = await conn.fetchrow("SELECT * FROM goals WHERE id = $1", int(ident))
            if g:
                logs = await conn.fetch(
                    "SELECT id, on_date, note FROM goal_logs WHERE goal_id = $1 ORDER BY on_date DESC, id DESC LIMIT 15",
                    int(ident),
                )
                return {
                    "kind": "goal",
                    "id": str(g["id"]),
                    "kind_label": "主线目标卷宗",
                    "title": g["title"],
                    "subtitle": f"{g['area'] or '主线'} · 进度 {g['progress']}%",
                    "verified_at": _iso(g["updated_at"]),
                    "summary": _open_if_sealed(sealer, g["why"]) or "稳步推进中。",
                    "fields": [
                        {"label": "状态", "value": g["status"]},
                        {"label": "当前进度", "value": f"{g['progress']}%"},
                        {"label": "目标期限", "value": _iso(g["target_date"]) or "长期"},
                    ],
                    "body_text": _open_if_sealed(sealer, g["why"]),
                    "items": [
                        {
                            "id": str(lg["id"]),
                            "kind": "goal_log",
                            "title": _open_if_sealed(sealer, lg["note"])[:80] or "进展记录",
                            "subtitle": "主线推进足迹",
                            "amount": None,
                            "at": _iso(lg["on_date"]),
                        }
                        for lg in logs
                    ],
                }
        aliases_low = [a.lower() for a in observatory.project_aliases_for(ident)]
        canon_title = observatory.canonical_project_key(ident) or ident
        p_rows = await conn.fetch(
            "SELECT * FROM project_digests WHERE lower(project) = ANY($1::text[]) ORDER BY updated_at DESC NULLS LAST",
            aliases_low,
        )
        repo_rows = await conn.fetch(
            "SELECT * FROM project_repos WHERE lower(project) = ANY($1::text[]) ORDER BY updated_at DESC NULLS LAST",
            aliases_low,
        )
        deliv_rows = await conn.fetch(
            """SELECT d.*, i.title AS item_title
               FROM dev_deliverables d LEFT JOIN butler_items i ON i.id = d.item_id
               WHERE lower(d.project) = ANY($1::text[])
               ORDER BY d.updated_at DESC, d.id DESC LIMIT 10""",
            aliases_low,
        )
        p = p_rows[0] if p_rows else None
        rp = repo_rows[0] if repo_rows else None
        pulse_raw = await project_pulse.fetch(nenrin, days=14, limit=30)
        pulse_entry = project_pulse.match_project(pulse_raw, canon_title, observatory.project_aliases_for(ident))
        if p or rp or deliv_rows or pulse_entry:
            deliverables = [living_desk.format_deliverable_for_space(dict(dr), sealer) for dr in deliv_rows]
            # 等他点头的按全量数（和项目看板、顶栏「等你定」同一个数），不是只在上面取的最近 10 份里数
            awaiting_cnt = sum(n for proj, n in (await t3_dispatch.awaiting_by_project(conn)).items() if proj.lower() in aliases_low)
            fields: list[dict[str, str]] = [{"label": "项目名", "value": canon_title}]
            st_raw = str((p["status"] if p and p["status"] else "") or (pulse_entry.get("status") if pulse_entry else "")).strip()
            if st_raw:
                fields.append({"label": "阶段状态", "value": {"active": "在推进", "maintenance": "维护中", "paused": "暂缓", "done": "已收官"}.get(st_raw.lower(), st_raw)})
            if pulse_entry:
                n_fail = len(pulse_entry.get("open_failures") or [])
                n_next = len(pulse_entry.get("open_next") or [])
                n_arc = len(pulse_entry.get("recent_arcs") or [])
                parts_m = []
                if n_next:
                    parts_m.append(f"{n_next} 项待推进")
                if n_arc:
                    parts_m.append(f"{n_arc} 轮近期对话")
                if n_fail:
                    parts_m.append(f"{n_fail} 条近期经验")
                if parts_m:
                    fields.append({"label": "近两周脉络", "value": " · ".join(parts_m)})
            # 本机仓库路径是内部细节，对他没用，不放进给他看的详情（docs/ux-ledger.md U29）
            if deliverables:
                fields.append({
                    "label": "近期工坊改动",
                    "value": f"最近 {len(deliverables)} 份" + (f"（这个项目共 {awaiting_cnt} 份等你点头）" if awaiting_cnt else ""),
                })
            ver_at = (
                (pulse_entry.get("last_activity_at") or "") if pulse_entry else ""
            ) or (_iso(p["updated_at"]) if p else (_iso(deliv_rows[0]["updated_at"]) if deliv_rows else (_iso(rp["updated_at"]) if rp else "")))
            stage_text = (p["stage_summary"] if p and p["stage_summary"] else "") or (pulse_entry.get("summary") if pulse_entry else "") or ""
            pulse_items = project_pulse.format_sheet_items(pulse_entry)
            sub_parts = []
            if awaiting_cnt:
                sub_parts.append(f"{awaiting_cnt} 份改动等你点头")
            elif pulse_entry and (pulse_entry.get("open_next") or []):
                sub_parts.append(f"{len(pulse_entry['open_next'])} 项待推进")
            elif deliverables:
                sub_parts.append(f"最近 {len(deliverables)} 份改动可点开核验")
            if pulse_entry:
                sub_parts.append("含外部对话与年轮脉络")
            elif ver_at:
                sub_parts.append("底册与工坊实时关联")
            return {
                "kind": "project",
                "id": canon_title,
                "kind_label": "项目脉络与改动单",
                "title": canon_title,
                "subtitle": " · ".join(sub_parts) or "项目脉络记录",
                "verified_at": ver_at,
                "summary": stage_text,
                "fields": fields,
                "body_text": "",
                "items": pulse_items,
                "deliverables": deliverables,
            }
    if kind in ("machine", "node"):
        raw_node = (ident or "oci").strip().lower()
        # home 始终是 Windows 主机。wsl-nijika / wsl 跟着桥的 host 走，和观测台同一张映射。
        if raw_node in ("wsl-nijika", "wsl"):
            bridge_host = await conn.fetchval("SELECT host FROM nijika_bridge_state WHERE id = 1")
            sample_key = observatory.nijika_host_sample_key(bridge_host)
            title = observatory.nijika_room_name(sample_key)
            sheet_id = sample_key or raw_node
        else:
            sample_key = raw_node
            meta = observatory.FLEET_MACHINES.get(raw_node)
            title = meta[0] if meta else f"机器 · {raw_node}"
            sheet_id = sample_key
        if sample_key is None:
            return {
                "kind": "machine",
                "id": sheet_id,
                "kind_label": "机器清单与采样记录",
                "title": title,
                "subtitle": "硬件规格与服务盘点",
                "verified_at": "",
                "summary": "",
                "fields": [],
                "body_text": "",
                "items": [],
            }
        inv = await inventory.snapshot(conn)
        run_info = (inv.get("runs") or {}).get(sample_key)
        inv_items = inv.get("items")
        src_kinds = inv_items.get(sample_key) if isinstance(inv_items, dict) else None
        src_kinds = src_kinds if isinstance(src_kinds, dict) else {}
        mach_rows = src_kinds.get("machine") or []
        mach = mach_rows[0]["detail"] if mach_rows and isinstance(mach_rows[0].get("detail"), dict) else {}
        cnt_by_kind: dict[str, int] = {
            str(k_name): len(rows_k)
            for k_name, rows_k in src_kinds.items()
            if isinstance(rows_k, list)
        }

        s_rows = await conn.fetch(
            """SELECT sampled_at, cpu_pct, mem_pct, mem_used_gb, mem_total_gb,
                      gpu_pct, vram_pct, vram_used_gb, vram_total_gb, gpu_temp_c, disk_pct, load_1m
               FROM machine_samples
               WHERE node_id = $1
               ORDER BY sampled_at DESC LIMIT 12""",
            sample_key,
        )
        if not mach and not run_info and not s_rows and sample_key not in observatory.FLEET_MACHINES:
            return None

        fields_m: list[dict[str, str]] = []
        if mach.get("hostname"):
            fields_m.append({"label": "主机名", "value": str(mach["hostname"])})
        os_str = " ".join(x for x in (str(mach.get("os") or ""), str(mach.get("arch") or "")) if x).strip()
        if os_str:
            fields_m.append({"label": "操作系统", "value": os_str})
        chip_str = str(mach.get("chip") or "").strip()
        cpus_val = mach.get("cpus")
        if chip_str or cpus_val:
            fields_m.append({"label": "处理器", "value": f"{chip_str}（{cpus_val} 线程）" if (chip_str and cpus_val) else (chip_str or f"{cpus_val} 核")})
        if mach.get("mem_gb"):
            fields_m.append({"label": "物理内存", "value": f"{mach['mem_gb']} GB"})
        gpus_list = [str(g) for g in (mach.get("gpus") or []) if g]
        if gpus_list:
            fields_m.append({"label": "显卡", "value": " / ".join(gpus_list)})
        if mach.get("disk_used_gb") is not None and mach.get("disk_total_gb"):
            fields_m.append({"label": "主分区磁盘", "value": f"{mach['disk_used_gb']} / {mach['disk_total_gb']} GB"})
        inv_parts = []
        if cnt_by_kind.get("service"):
            inv_parts.append(f"常驻服务 {cnt_by_kind['service']} 项")
        if cnt_by_kind.get("container"):
            inv_parts.append(f"容器 {cnt_by_kind['container']} 个")
        if cnt_by_kind.get("port"):
            inv_parts.append(f"监听端口 {cnt_by_kind['port']} 个")
        if inv_parts:
            fields_m.append({"label": "在跑清单", "value": " · ".join(inv_parts)})

        sample_items: list[dict[str, Any]] = []
        for sr in s_rows:
            t_parts = []
            if sr["cpu_pct"] is not None:
                t_parts.append(f"CPU {float(sr['cpu_pct']):.0f}%")
            if sr["mem_pct"] is not None:
                mem_detail = (
                    f"内存 {float(sr['mem_pct']):.0f}%（{float(sr['mem_used_gb']):.1f}/{float(sr['mem_total_gb']):.0f}G）"
                    if sr["mem_used_gb"] is not None and sr["mem_total_gb"] is not None
                    else f"内存 {float(sr['mem_pct']):.0f}%"
                )
                t_parts.append(mem_detail)
            sub_s = []
            if sr["vram_pct"] is not None:
                vram_s = (
                    f"显存 {float(sr['vram_pct']):.0f}%（{float(sr['vram_used_gb']):.1f}/{float(sr['vram_total_gb']):.0f}G）"
                    if sr["vram_used_gb"] is not None and sr["vram_total_gb"] is not None
                    else f"显存 {float(sr['vram_pct']):.0f}%"
                )
                sub_s.append(vram_s)
            if sr["gpu_pct"] is not None:
                sub_s.append(f"GPU {float(sr['gpu_pct']):.0f}%")
            if sr["gpu_temp_c"] is not None:
                sub_s.append(f"{float(sr['gpu_temp_c']):.0f}°C")
            if sr["load_1m"] is not None:
                sub_s.append(f"1m负载 {float(sr['load_1m']):.2f}")
            if sr["disk_pct"] is not None:
                sub_s.append(f"磁盘 {float(sr['disk_pct']):.0f}%")
            sample_items.append({
                "id": _iso(sr["sampled_at"]),
                "kind": "machine_sample",
                "title": " · ".join(t_parts) or "资源采样",
                "subtitle": " · ".join(sub_s),
                "amount": None,
                "at": _iso(sr["sampled_at"]),
            })

        return {
            "kind": "machine",
            "id": sheet_id,
            "kind_label": "机器清单与采样记录",
            "title": title,
            "subtitle": f"最近 {len(sample_items)} 次真实资源采样" if sample_items else "硬件规格与服务盘点",
            "verified_at": _iso(s_rows[0]["sampled_at"]) if s_rows else (str(run_info.get("collected_at") or "") if run_info else ""),
            "summary": "",
            "fields": fields_m,
            "body_text": "",
            "items": sample_items,
        }
    if kind in ("deliverable", "workshop") and ident.isdigit():
        dv = await conn.fetchrow("SELECT * FROM dev_deliverables WHERE id = $1", int(ident))
        if dv:
            dv_d = dict(dv)
            risk_txt = dv_d.get("risk_notes") or dv_d.get("sensitivity_reason") or ""
            return {
                "kind": "deliverable",
                "id": str(dv_d["id"]),
                "kind_label": "工坊交付核验单",
                "title": dv_d["title"] or f"交付单 #{dv_d['id']}",
                "subtitle": f"{dv_d['project']} · 状态：{dv_d['state']}",
                "verified_at": _iso(dv_d["updated_at"]),
                "summary": dv_d["summary"] or "",
                "fields": [
                    {"label": "所属项目", "value": dv_d["project"]},
                    {"label": "执行状态", "value": dv_d["state"]},
                    {"label": "测试通过", "value": f"{dv_d['test_passed']} 项通过 / {dv_d['test_failed']} 项失败"},
                    {"label": "预览地址", "value": dv_d.get("preview_url") or "未分配"},
                ],
                "body_text": (dv_d["diff_stat"] or "") + ("\n\n" + risk_txt if risk_txt else ""),
                "items": [],
            }
    if kind == "rhythm":
        tz = observatory.JST
        m_hr = re.match(r"^(?:(\d{4}-\d{2}-\d{2})@)?(?:hour:)?(\d{1,2})$", ident or "")
        m_day = _DATE_RE.match(ident or "")
        target_d: date | None = None
        target_h: int | None = None
        if m_hr and 0 <= int(m_hr.group(2)) <= 23:
            target_h = int(m_hr.group(2))
            try:
                target_d = date.fromisoformat(m_hr.group(1)) if m_hr.group(1) else datetime.now(tz).date()
            except ValueError:
                target_d = datetime.now(tz).date()
        elif m_day:
            try:
                target_d = date.fromisoformat(ident)
            except ValueError:
                target_d = None

        if target_d is not None:
            day_lo = datetime(target_d.year, target_d.month, target_d.day, 0, 0, tzinfo=tz)
            day_hi = day_lo + timedelta(days=1)
        else:
            day_hi = datetime.now(tz)
            day_lo = day_hi - timedelta(days=1)

        st = await screen_time.load(conn, sealer, day_lo, day_hi, now=datetime.now(tz), tz=tz)
        mac_hrs = st.mac_hours(day_lo, day_hi)
        items_out: list[dict[str, Any]] = []
        total_mins = 0.0
        app_totals: dict[str, float] = {}
        for h in mac_hrs:
            ws_loc = h.start.astimezone(tz)
            if target_d is not None and ws_loc.date() != target_d:
                continue
            if target_h is not None and ws_loc.hour != target_h:
                continue
            mins = round(float(h.minutes or 0.0), 1)
            total_mins += mins
            app_parts: list[str] = []
            for aname, amin in sorted((h.apps or {}).items(), key=lambda kv: kv[1], reverse=True):
                if aname and not aname.startswith("enc:v1:") and amin > 0:
                    app_totals[aname] = app_totals.get(aname, 0.0) + amin
                    if len(app_parts) < 3:
                        app_parts.append(f"{aname} {int(round(amin))}m")
            sub_txt = " · ".join(app_parts) if app_parts else "本机窗口节律采集"
            slot_lbl = f"{ws_loc:%H:%M}-{(ws_loc + timedelta(hours=1)):%H:%M}"
            title_txt = (
                f"{slot_lbl} 窗口活跃 {int(round(mins))} 分钟" if mins > 0 else f"{slot_lbl} 专注片段"
            )
            items_out.append({
                "id": f"mac-{ws_loc:%Y%m%d%H}",
                "kind": "rhythm_sample",
                "title": title_txt,
                "subtitle": sub_txt,
                "amount": f"{int(round(mins))}m" if mins > 0 else None,
                "at": _iso(ws_loc),
            })

        scope_lbl = (
            f"{target_d.isoformat()} {target_h:02d}:00–{(target_h + 1) % 24:02d}:00"
            if (target_d is not None and target_h is not None)
            else (target_d.isoformat() if target_d is not None else (ident or "近24小时"))
        )
        top_summary = " · ".join(
            f"{k} {int(round(v))}m" for k, v in sorted(app_totals.items(), key=lambda kv: kv[1], reverse=True)[:4]
        )
        fields = [{"label": "采样条数", "value": f"{len(items_out)} 条"}]
        if total_mins > 0:
            fields.append({"label": "活跃合计", "value": f"{int(round(total_mins))} 分钟"})
        if top_summary:
            fields.append({"label": "主要窗口", "value": top_summary})

        return {
            "kind": "rhythm",
            "id": ident or "today",
            "kind_label": "屏幕专注采样原件",
            "title": f"桌面专注节律采样（{scope_lbl}）",
            "subtitle": f"共 {len(items_out)} 条解密窗口快照",
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "summary": top_summary or "来自本机 ActivityWatch 的窗口驻留统计，仅用于描绘作息节律。",
            "fields": fields,
            "body_text": "",
            "items": items_out,
        }
    return None


_SUB_PERIOD_WORDS = {"week": "每周", "month": "每月", "quarter": "每季", "year": "每年"}


def _sub_subtitle(r: Any, *, source_label: str = "手记", bank_notice: dict[str, Any] | None = None) -> str:
    d = r if isinstance(r, dict) else dict(r)
    kind = str(d.get("kind") or "fixed")
    if kind == "variable":
        mode_word = "浮动月账单"
    elif kind == "installment" and d.get("installment_total"):
        mode_word = f"第 {int(d.get('installment_current') or 1)}/{int(d['installment_total'])} 期"
    else:
        mode_word = _SUB_PERIOD_WORDS.get(str(d.get("period") or "month"), "每月")
    parts = [source_label, mode_word]
    nxt = d.get("next_renewal")
    if nxt:
        parts.append(f"下次 {nxt.month}/{nxt.day}")
    elif d.get("active"):
        parts.append("没写下次扣款")
    if bank_notice and bank_notice.get("scheduled_on"):
        so = str(bank_notice["scheduled_on"])
        parts.append(f"银行预告已核对（{so[5:].replace('-', '/')}）")
    if not d.get("active", True):
        parts.append("已停")
    return " · ".join(parts)


def _mail_sub_subtitle(s: dict[str, Any]) -> str:
    parts = ["邮箱识别"]
    prod = str(s.get("product") or "").strip()
    merch = str(s.get("merchant") or "").strip()
    if prod and prod.lower() != merch.lower():
        parts.append(prod[:48])
    period_word = _SUB_PERIOD_WORDS.get(str(s.get("period") or ""))
    if period_word:
        parts.append(period_word)
    nxt = str(s.get("next_renewal") or "").strip()
    if nxt:
        try:
            d = date.fromisoformat(nxt[:10])
            parts.append(f"下次 {d.month}/{d.day}" + ("（推算）" if s.get("estimated") else ""))
        except ValueError:
            parts.append(f"下次 {nxt[:10]}")
    else:
        parts.append("没写下次扣款")
    if s.get("via_store"):
        parts.append(f"经 {s['via_store']} 代扣")
    return " · ".join(parts)


async def _sheet_subscription(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    """固定订阅（manual_subscriptions）：速查里搜「订阅」要搜得到（2026-11-15 体验审查：搜不到 Google One）。"""
    if not ident.isdigit():
        return None
    r = await conn.fetchrow("SELECT * FROM manual_subscriptions WHERE id = $1", int(ident))
    if r is None:
        return None
    cur = observatory.currency_code(r["currency"])
    fields = [
        {"label": "每期金额", "value": f"{r['amount']} {cur}"},
        {"label": "周期", "value": _SUB_PERIOD_WORDS.get(str(r["period"] or "month"), "每月")},
        {"label": "下次扣费", "value": (
            r["next_renewal"].isoformat() if r["next_renewal"]
            else ("没写下次扣款" if r["active"] else "没记")
        )},
        {"label": "归属", "value": r["owner"] or "个人"},
        {"label": "状态", "value": "还在订" if r["active"] else "已停"},
    ]
    if r["plan"]:
        fields.insert(0, {"label": "方案", "value": r["plan"]})
    return {
        "kind": "subscription",
        "id": str(r["id"]),
        "kind_label": "固定订阅",
        "sheet_mode": "subscription_edit",
        "owner": str(r["owner"] or "个人"),
        "record": _sub_record(r, sealer),
        "title": r["service"],
        "subtitle": _sub_subtitle(r),
        "verified_at": _iso(r["updated_at"]),
        "summary": "",
        "fields": fields,
        "body_text": r["note"] or "",
    }


async def get_cellar_sheet(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    ident: str = "",
    mark_seen: bool = False,
    nenrin: Any = None,
    today_d: date | None = None,
) -> dict[str, Any] | None:
    k = (kind or "").strip().lower()
    raw_id = (ident or "").strip()

    if k in ("mail", "email", "message"):
        out = await _sheet_mail(conn, sealer, raw_id)
    elif k in ("mail_outbox", "outbox", "mail_draft"):
        out = await _sheet_mail_outbox(conn, sealer, raw_id)
    elif k in ("personal_finance", "finance_personal", "tx_personal", "finance"):
        out = await _sheet_personal_finance(conn, sealer, raw_id, today_d=today_d)
    elif k in ("company_finance", "finance_company", "tx_company"):
        out = await _sheet_company_finance(conn, sealer, raw_id, today_d=today_d)
    elif k in ("daigou", "book_daigou", "book_partner", "book_own"):
        out = await _sheet_owner_finance(
            conn, sealer, raw_id, kind="book_daigou" if k == "daigou" else k, today_d=today_d,
        )
    elif k in ("mercari", "mercari_studio", "escrow", "mercari_tx"):
        out = await _sheet_mercari(conn, sealer, raw_id)
    elif k in ("subscription", "subscriptions", "manual_subscriptions"):
        out = await _sheet_subscription(conn, sealer, raw_id)
    elif k in ("person", "people", "contact"):
        out = await _sheet_person(conn, sealer, raw_id)
    elif k in ("shield", "shield_whisper", "muted", "shield_event"):
        out = await _sheet_shield(conn, sealer, raw_id)
    elif k == "dossier":
        out = await _sheet_dossier(conn, sealer, raw_id)
    elif k in ("butler_item", "butler_items"):
        out = await _sheet_butler_item(conn, sealer, raw_id)
    elif k in ("journal", "diary"):
        out = await _sheet_journal(conn, sealer, raw_id)
    elif k in ("life_event", "life_events"):
        out = await _sheet_life_event(conn, sealer, raw_id)
    elif k == "decision":
        out = await _sheet_decision(nenrin, raw_id)
    else:
        out = await _sheet_generic(conn, sealer, k, raw_id, mark_seen=mark_seen, nenrin=nenrin)

    if out is None:
        return None
    return {"ok": True, **out}


# ---------- 日记、经历、年轮里的决定、待拍板事项（全局搜索/台面点进来看原文） ----------


async def _sheet_butler_item(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    if not ident.isdigit():
        return None
    r = await conn.fetchrow("SELECT * FROM butler_items WHERE id = $1", int(ident))
    if r is None:
        return None
    title = _open_if_sealed(sealer, r["title"]) or f"待拍板事项 #{r['id']}"
    why = _open_if_sealed(sealer, r["why"])
    result_text = _open_if_sealed(sealer, r["result"]) if r["result"] else ""
    status_map = {"open": "待定夺", "accepted": "已采纳", "rejected": "已拒绝", "done": "已完成", "later": "稍后再看", "undone": "已撤销", "failed": "未成功"}
    st_label = status_map.get(str(r["status"] or ""), str(r["status"] or "待定"))
    fields = [
        {"label": "类别", "value": str(r["kind"] or "事项")},
        {"label": "状态", "value": st_label},
    ]
    if r["snooze_until"]:
        fields.append({"label": "延后至", "value": _iso(r["snooze_until"])})
    body_parts = [p for p in (why, f"【处理结果】\n{result_text}" if result_text else "") if p]
    return {
        "kind": "butler_item",
        "id": str(r["id"]),
        "kind_label": "待拍板事项",
        "title": title,
        "subtitle": f"{r['kind'] or '事项'} · {st_label}",
        "verified_at": _iso(r["decided_at"] or r["created_at"]),
        "summary": why or result_text,
        "fields": fields,
        "body_text": "\n\n".join(body_parts),
        "items": [],
    }


async def _sheet_journal(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    if not ident.isdigit():
        return None
    r = await conn.fetchrow("SELECT id, on_date, mood, body, tags, source, created_at FROM journal WHERE id = $1", int(ident))
    if r is None:
        return None
    fields = [{"label": "日期", "value": r["on_date"].isoformat()}]
    if r["mood"]:
        fields.append({"label": "心情", "value": f"{r['mood']} / 5"})
    if r["tags"]:
        fields.append({"label": "标签", "value": r["tags"]})
    return {"kind": "journal", "id": str(r["id"]), "kind_label": "日记", "title": f"{r['on_date'].isoformat()} 的日记",
            "subtitle": "日记", "verified_at": _iso(r["created_at"]), "summary": "", "fields": fields,
            "body_text": _open_if_sealed(sealer, r["body"]), "items": []}


async def _sheet_life_event(conn: asyncpg.Connection, sealer: Sealer, ident: str) -> dict[str, Any] | None:
    if not ident.isdigit():
        return None
    r = await conn.fetchrow("SELECT id, on_date, end_date, title, kind, place, detail, people, created_at FROM life_events WHERE id = $1", int(ident))
    if r is None:
        return None
    when = r["on_date"].isoformat() + (f" – {r['end_date'].isoformat()}" if r["end_date"] and r["end_date"] != r["on_date"] else "")
    fields = [{"label": "日期", "value": when}, {"label": "类别", "value": r["kind"] or "生活"}]
    if r["place"]:
        fields.append({"label": "地点", "value": r["place"]})
    if r["people"]:
        fields.append({"label": "一起的人", "value": r["people"]})
    return {"kind": "life_event", "id": str(r["id"]), "kind_label": "经历", "title": r["title"],
            "subtitle": f"经历 · {when}", "verified_at": _iso(r["created_at"]), "summary": "", "fields": fields,
            "body_text": _open_if_sealed(sealer, r["detail"]), "items": []}


async def _sheet_decision(nenrin: Any, ident: str) -> dict[str, Any] | None:
    """年轮里的一条决定：优先按编号直接查（不限前 500 条且一步拿到 source_quote），查不到再兜底扫描列表。"""
    if nenrin is None or not ident.isdigit():
        return None
    f: dict[str, Any] | None = None
    try:
        res = await asyncio.wait_for(
            nenrin.call_tool("search_facts", query=f"#{ident}", categories=["decision"], limit=10),
            timeout=4.0,
        )
        f = next((x for x in (res.get("facts") or []) if str(x.get("id")) == ident), None)
        if f is None:
            facts = await nenrin.facts(categories=["decision"], limit=2000)
            f = next((x for x in facts if str(x.get("id")) == ident), None)
    except Exception as exc:  # noqa: BLE001 — 年轮故障如实标 unavailable，不再装成 404 没找到
        return {
            "kind": "decision",
            "id": ident,
            "kind_label": "决定",
            "title": f"决定 #{ident}",
            "subtitle": "年轮暂时读不到",
            "verified_at": "",
            "summary": f"年轮暂时连不上：{str(exc)[:140] or type(exc).__name__}",
            "fields": [],
            "body_text": "",
            "items": [],
            "unavailable": True,
        }
    if f is None:
        return None
    quote = str(f.get("source_quote") or "")
    if not quote:
        # 列表接口不带出处原句：按这条的原文再搜一次，取同一条的 source_quote（慢或连不上就不给）
        try:
            res = await asyncio.wait_for(nenrin.call_tool("search_facts", query=str(f.get("text") or "")[:60], categories=["decision"], limit=5), timeout=4.0)
            quote = next((str(x.get("source_quote") or "") for x in (res.get("facts") or []) if str(x.get("id")) == ident), "")
        except Exception:  # noqa: BLE001
            quote = ""
    fields = [{"label": "日期", "value": str(f.get("evidence_date") or "")}, {"label": "项目", "value": str(f.get("project") or "")}]
    if quote:
        fields.append({"label": "原话", "value": quote})
    return {"kind": "decision", "id": ident, "kind_label": "决定", "title": _one_line_cut(str(f.get("text") or ""), 40),
            "subtitle": f"决定 · {f.get('project') or ''} · {f.get('evidence_date') or ''}", "verified_at": str(f.get("created_at") or ""),
            "summary": "", "fields": fields, "body_text": str(f.get("text") or ""), "items": []}


def _one_line_cut(text: str, n: int) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    return flat if len(flat) <= n else flat[: n - 1] + "…"


def _query_terms(q: str) -> list[str]:
    return [t for t in re.split(r"\s+", (q or "").strip().casefold()) if t]


def _matches_terms(blob: str, terms: list[str]) -> bool:
    if not terms:
        return True
    low = (blob or "").casefold()
    return all(t in low for t in terms)


def _snippet(text: str, q: str, width: int = 40) -> str:
    """命中处前后的一小段，给搜索结果第二行用（多词检索时定位首个命中词）。"""
    flat = re.sub(r"\s+", " ", text or "").strip()
    low = flat.casefold()
    at = low.find(q.casefold()) if q else -1
    if at < 0:
        for term in _query_terms(q):
            at = low.find(term)
            if at >= 0:
                break
    if at < 0:
        return _one_line_cut(flat, width)
    lo = max(0, at - 12)
    return ("…" if lo > 0 else "") + flat[lo:lo + width] + ("…" if lo + width < len(flat) else "")


async def _search_more(
    conn: asyncpg.Connection,
    sealer: Sealer,
    q: str,
    want_kind: str,
    per: int,
    nenrin: Any,
    unavailable: list[str] | None = None,
) -> list[dict[str, Any]]:
    """有搜索词时再多找几处：对话、日程、日记、经历、录音复盘、随身备忘、项目和年轮里的决定。
    支持空格分词 AND 匹配，并将密集同步解密卸载到工作线程避免阻塞单进程事件循环。"""
    out: list[dict[str, Any]] = []
    everything = want_kind in ("all", "")
    terms = _query_terms(q)

    if everything or want_kind == "chat":
        from . import plain_chat
        got = 0
        for archived in (False, True):
            for t in await plain_chat.search_threads(conn, sealer, q, archived=archived, limit=per):
                if got >= per:
                    break
                out.append({"id": str(t["id"]), "kind": "chat_thread", "kind_label": "对话",
                            "title": t["title"] or "（还没起名的对话）",
                            "subtitle": ("已归档 · " if archived else "") + (t.get("hit") or t.get("preview") or ""),
                            "amount": None, "at": t.get("updated_at") or ""})
                got += 1

    if everything or want_kind == "calendar":
        tz = clock.zone()
        cal_rows = await conn.fetch("""SELECT id, summary, location, description, start_at, all_day FROM calendar_events
                                       WHERE status <> 'cancelled' ORDER BY start_at DESC NULLS LAST LIMIT 1500""")

        def _scan_cal() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            for r in cal_rows:
                summ = _open_if_sealed(sealer, r["summary"])
                loc = _open_if_sealed(sealer, r["location"])
                desc = _open_if_sealed(sealer, r["description"])
                if not _matches_terms(f"{summ} {loc} {desc}", terms):
                    continue
                day = ""
                if r["start_at"] is not None:
                    local = r["start_at"].astimezone(tz)
                    day = local.date().isoformat()
                    when = day if r["all_day"] else local.strftime("%Y-%m-%d %H:%M")
                else:
                    when = ""
                found.append({"id": str(r["id"]), "kind": "calendar_event", "kind_label": "日程", "title": summ or "（没写标题的日程）",
                              "subtitle": " · ".join(x for x in ("日程", when, loc) if x), "amount": None,
                              "at": _iso(r["start_at"]), "date": day})
                if len(found) >= per:
                    break
            return found

        out.extend(await asyncio.to_thread(_scan_cal))

    if everything or want_kind in ("life", "recording"):
        j_rows = await conn.fetch("SELECT id, on_date, body FROM journal ORDER BY on_date DESC, id DESC LIMIT 600")
        e_rows = await conn.fetch("SELECT id, on_date, title, kind, place, detail, people FROM life_events ORDER BY on_date DESC, id DESC LIMIT 800")
        has_rec = await conn.fetchval("SELECT to_regclass('public.recording_sessions') IS NOT NULL")
        rec_rows = (
            await conn.fetch(
                """SELECT id, on_date, title, place_label, clean_sealed, analysis_sealed, started_at
                   FROM recording_sessions WHERE session_kind <> 'noise'
                   ORDER BY on_date DESC NULLS LAST, started_at DESC NULLS LAST LIMIT 200"""
            )
            if has_rec
            else []
        )

        def _scan_life() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            if everything or want_kind == "life":
                got_j = 0
                for r in j_rows:
                    body = _open_if_sealed(sealer, r["body"])
                    if _matches_terms(body, terms):
                        found.append({"id": str(r["id"]), "kind": "journal", "kind_label": "日记", "title": f"{r['on_date'].isoformat()} 的日记",
                                      "subtitle": _snippet(body, q), "amount": None, "at": r["on_date"].isoformat(), "date": r["on_date"].isoformat()})
                        got_j += 1
                        if got_j >= per:
                            break
                got_e = 0
                for r in e_rows:
                    detail = _open_if_sealed(sealer, r["detail"])
                    blob = f"{r['title']} {r['place']} {r['people']} {detail}"
                    if _matches_terms(blob, terms):
                        sub = _snippet(detail, q) if _matches_terms(detail, terms) else " · ".join(x for x in (r["kind"], r["place"]) if x)
                        found.append({"id": str(r["id"]), "kind": "life_event", "kind_label": "经历", "title": r["title"],
                                      "subtitle": f"经历 · {r['on_date'].isoformat()}" + (f" · {sub}" if sub else ""), "amount": None,
                                      "at": r["on_date"].isoformat(), "date": r["on_date"].isoformat()})
                        got_e += 1
                        if got_e >= per:
                            break
            got_r = 0
            for r in rec_rows:
                ttl = _open_if_sealed(sealer, r["title"])
                plc = _open_if_sealed(sealer, r["place_label"])
                clean_raw = _open_if_sealed(sealer, r["clean_sealed"])
                ana_raw = _open_if_sealed(sealer, r["analysis_sealed"])
                blob = f"{ttl} {plc} {clean_raw} {ana_raw}"
                if not _matches_terms(blob, terms):
                    continue
                d_iso = r["on_date"].isoformat() if r["on_date"] else ""
                found.append({"id": str(r["id"]), "kind": "recording_session", "kind_label": "录音复盘",
                              "title": ttl or (f"{d_iso} 录音" if d_iso else "录音复盘"),
                              "subtitle": " · ".join(x for x in ("录音", d_iso, plc, _snippet(clean_raw or ana_raw, q, 32)) if x),
                              "amount": None, "at": _iso(r["started_at"] or r["on_date"]), "date": d_iso})
                got_r += 1
                if got_r >= per:
                    break
            return found

        out.extend(await asyncio.to_thread(_scan_life))

    if everything or want_kind in ("note", "notes", "decision"):
        note_rows = await conn.fetch("SELECT key, body, by_user, updated_at FROM butler_notes ORDER BY updated_at DESC LIMIT 200")

        def _scan_notes() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            for r in note_rows:
                body = _open_if_sealed(sealer, r["body"])
                if not _matches_terms(f"{r['key']} {body}", terms):
                    continue
                found.append({"id": r["key"], "kind": "note", "kind_label": "随身备忘",
                              "title": _one_line_cut(body or r["key"], 44),
                              "subtitle": f"{'你写的偏好' if r['by_user'] else '观察笔记'} · {r['key']}",
                              "amount": None, "at": _iso(r["updated_at"])})
                if len(found) >= per:
                    break
            return found

        out.extend(await asyncio.to_thread(_scan_notes))

    if everything or want_kind == "decision":
        got = 0
        for r in await conn.fetch("SELECT project, stage_summary, recent_progress, pending_decisions, updated_at FROM project_digests ORDER BY updated_at DESC LIMIT 80"):
            pend = [str(x) for x in (r["pending_decisions"] if isinstance(r["pending_decisions"], list) else json.loads(r["pending_decisions"] or "[]"))]
            prog = [str(x) for x in (r["recent_progress"] if isinstance(r["recent_progress"], list) else json.loads(r["recent_progress"] or "[]"))]
            blob = " ".join([r["project"], r["stage_summary"], *pend, *prog])
            if _matches_terms(blob, terms):
                hit = next((x for x in [*pend, *prog, r["stage_summary"]] if _matches_terms(x, terms)), r["stage_summary"])
                out.append({"id": r["project"], "kind": "project", "kind_label": "项目", "title": r["project"],
                            "subtitle": "项目 · " + _snippet(hit, q), "amount": None, "at": _iso(r["updated_at"])})
                got += 1
                if got >= per:
                    break
        if nenrin is not None and (len(q) >= 2 or (not q and want_kind == "decision")):
            try:
                if q:
                    res = await asyncio.wait_for(nenrin.call_tool("search_facts", query=q, categories=["decision"], limit=per), timeout=4.0)
                    facts = res.get("facts") or []
                else:
                    facts = await asyncio.wait_for(nenrin.facts(categories=["decision"], limit=per), timeout=4.0)
            except Exception as exc:  # noqa: BLE001  年轮慢或连不上：透出 unavailable 标记而非静默装成没找到（规范 1）
                log.warning("cellar: nenrin search unavailable: %s", str(exc)[:160])
                if unavailable is not None and "nenrin" not in unavailable:
                    unavailable.append("nenrin")
                facts = []
            for f in facts[:per]:
                text = str(f.get("text") or "")
                out.append({"id": str(f.get("id")), "kind": "decision", "kind_label": "决定", "title": _one_line_cut(text, 40),
                            "subtitle": f"决定 · {f.get('project') or ''} · {f.get('evidence_date') or ''}",
                            "amount": None, "at": str(f.get("evidence_date") or "")})

    if everything or want_kind in ("atelier", "art", "drawing"):
        has_atl = await conn.fetchval("SELECT to_regclass('public.atelier_works') IS NOT NULL")
        if has_atl:
            atl_rows = await conn.fetch(
                """SELECT w.id, w.title, w.updated_at,
                          (SELECT v.segments FROM atelier_versions v WHERE v.work_id = w.id ORDER BY v.id DESC LIMIT 1) AS segs
                   FROM atelier_works w
                   WHERE w.archived_at IS NULL
                   ORDER BY w.updated_at DESC NULLS LAST LIMIT 150"""
            )

            def _scan_atelier() -> list[dict[str, Any]]:
                found: list[dict[str, Any]] = []
                for r in atl_rows:
                    ttl = _open_if_sealed(sealer, r["title"]) or f"画桌作品 #{r['id']}"
                    segs_raw = _open_if_sealed(sealer, r["segs"])
                    if not _matches_terms(f"画桌 {ttl} {segs_raw}", terms):
                        continue
                    found.append({
                        "id": str(r["id"]),
                        "work_id": int(r["id"]),
                        "kind": "atelier_work",
                        "kind_label": "画桌",
                        "title": ttl,
                        "subtitle": "画桌作品" + (f" · {_snippet(segs_raw, q, 30)}" if segs_raw else ""),
                        "amount": None,
                        "at": _iso(r["updated_at"]),
                    })
                    if len(found) >= per:
                        break
                return found

            out.extend(await asyncio.to_thread(_scan_atelier))

    if everything or want_kind in ("sanctuary", "creation", "tool"):
        has_sanc = await conn.fetchval("SELECT to_regclass('public.sanctuary_creations') IS NOT NULL")
        if has_sanc:
            sanc_rows = await conn.fetch(
                """SELECT slug, kind, title, nijika_words, updated_at
                   FROM sanctuary_creations
                   ORDER BY updated_at DESC NULLS LAST LIMIT 100"""
            )

            def _scan_sanc() -> list[dict[str, Any]]:
                found: list[dict[str, Any]] = []
                for r in sanc_rows:
                    words = _open_if_sealed(sealer, r["nijika_words"])
                    blob = f"自留地 小工具 {r['slug']} {r['kind']} {r['title']} {words}"
                    if not _matches_terms(blob, terms):
                        continue
                    found.append({
                        "id": str(r["slug"]),
                        "slug": str(r["slug"]),
                        "kind": "sanctuary_creation",
                        "kind_label": "自留地",
                        "title": r["title"] or r["slug"],
                        "subtitle": " · ".join(x for x in ("自留地", r["kind"], _one_line_cut(words, 28)) if x),
                        "amount": None,
                        "at": _iso(r["updated_at"]),
                    })
                    if len(found) >= per:
                        break
                return found

            out.extend(await asyncio.to_thread(_scan_sanc))

    if everything or want_kind in ("goal", "goals", "project"):
        g_rows = await conn.fetch(
            "SELECT id, title, area, status, progress, why, created_at FROM goals ORDER BY id DESC LIMIT 80"
        )
        got_g = 0
        for r in g_rows:
            why_txt = _open_if_sealed(sealer, r["why"])
            if _matches_terms(f"目标 {r['title'] or ''} {r['area'] or ''} {r['status'] or ''} {why_txt}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "goal",
                    "kind_label": "目标",
                    "title": r["title"] or f"目标 #{r['id']}",
                    "subtitle": f"{r['area'] or '主线'} · {r['status'] or '进行中'} · {int(r['progress'] or 0)}%",
                    "amount": None,
                    "at": _iso(r["created_at"]),
                })
                got_g += 1
                if got_g >= per:
                    break

    if everything or want_kind in ("wish", "wishes"):
        has_w = await conn.fetchval("SELECT to_regclass('public.wishes') IS NOT NULL")
        if has_w:
            w_rows = await conn.fetch(
                "SELECT slug, title, kind, status, note_sealed, updated_at FROM wishes ORDER BY updated_at DESC NULLS LAST LIMIT 80"
            )
            got_w = 0
            for r in w_rows:
                note_txt = _open_if_sealed(sealer, r["note_sealed"])
                if _matches_terms(f"心愿 {r['title'] or ''} {r['kind'] or ''} {r['status'] or ''} {note_txt}", terms):
                    out.append({
                        "id": str(r["slug"]),
                        "kind": "wish",
                        "kind_label": "心愿",
                        "title": r["title"] or r["slug"],
                        "subtitle": f"心愿 · {r['status'] or '留意中'}",
                        "amount": None,
                        "at": _iso(r["updated_at"]),
                    })
                    got_w += 1
                    if got_w >= per:
                        break

    for provider in domain_registry.iter_cellar_providers():
        if everything or want_kind in provider.kinds:
            out.extend(await provider.search_fn(conn, terms, per, _matches_terms))
    return out


# ---------- 跨地窖解密检索 ----------


async def search_cellar(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    query: str = "",
    kind: str = "",
    limit: int = 30,
    nenrin: Any = None,
) -> dict[str, Any]:
    q = (query or "").strip().lower()
    terms = _query_terms(q)
    want_kind = (kind or "all").strip().lower()
    cap = max(1, min(int(limit or 30), 80))
    # 有搜索词又是「全部」：每一处各自找满，下面再每处留几条；不然前一处（信件）找满 30 条，后面几处根本轮不到
    scan_cap = 400 if (q and want_kind in ("all", "")) else cap

    # 先批量取 SQL 原行：有搜索词的邮件优先复用 mail_search 已有 GIN 盲索引（含 spam/trash 全箱全历史），
    # 纯 CJK(>=2 字)查询可跳过 400 封密文全扫（仅补扫未索引或触顶截断信）；含 ASCII/单字查词则并入近 400 封确保子串与域名 100% 零漏召回
    m_rows: list[asyncpg.Record] = []
    if want_kind in ("all", "", "mail", "email"):
        m_rows = await mail_projection.fetch_cellar_mail_candidates(conn, sealer, q, terms)
    p_rows = (
        await conn.fetch(
            "SELECT id, on_date, direction, amount, currency, category, merchant, book, note FROM transactions WHERE owner = '个人' AND dup_of IS NULL ORDER BY on_date DESC, id DESC LIMIT $1",
            400 if q else 100,
        )
        if want_kind in ("all", "", "personal_finance", "finance", "daigou")
        else []
    )
    c_rows = (
        await conn.fetch(
            "SELECT id, on_date, direction, amount, currency, category, merchant, book, note FROM transactions WHERE owner = '公司' AND dup_of IS NULL ORDER BY on_date DESC, id DESC LIMIT $1",
            300 if q else 40,
        )
        if want_kind in ("all", "", "company_finance", "mercari", "finance") and (q or want_kind in ("company_finance", "mercari"))
        else []
    )
    sub_rows = (
        await conn.fetch(
            "SELECT * FROM manual_subscriptions WHERE ($1::boolean OR COALESCE(owner, '个人') = '个人') ORDER BY active DESC, next_renewal NULLS LAST, id DESC LIMIT 120",
            want_kind != "personal_finance",
        )
        if want_kind in ("all", "", "personal_finance", "finance", "subscription")
        else []
    )
    e_rows = (
        await conn.fetch(
            "SELECT id, ext_id, title, stage, ordered_on, gross_amount, est_net_amount FROM escrow_orders ORDER BY ordered_on DESC, id DESC LIMIT $1",
            200 if q else 80,
        )
        if want_kind in ("all", "", "mercari", "escrow")
        else []
    )
    pe_rows = (
        await conn.fetch("SELECT id, name, aka, relation, how_met, note, updated_at FROM people ORDER BY updated_at DESC LIMIT $1", 200 if q else 60)
        if want_kind in ("all", "", "person", "people")
        else []
    )
    sh_rows = (
        await conn.fetch(
            """SELECT id, source, kind, disposition, title_sealed, summary_sealed, occurred_at
               FROM shield_events
               WHERE disposition = ANY($1::text[])
               ORDER BY occurred_at DESC
               LIMIT $2""",
            list(event_coalescer.QUIET_DISPOSITIONS),
            120 if q else 60,
        )
        if want_kind in ("all", "", "shield", "muted")
        else []
    )

    def _filter_base() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        # 1. 信件原信（含摘要、待办与正文开头）
        for r in m_rows:
            subj = _open_if_sealed(sealer, r["subject"]) or "（无主题）"
            snd = _open_if_sealed(sealer, r["sender"])
            summ = _open_if_sealed(sealer, r["summary"]) if q else ""
            act = _open_if_sealed(sealer, r["action"]) if q else ""
            body_head = _open_if_sealed(sealer, r["sealed_body"])[:800] if (q and r["sealed_body"]) else ""
            if _matches_terms(f"{subj} {snd} {summ} {act} {body_head}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "mail",
                    "title": subj,
                    "subtitle": f"来信 · {snd}" + (f" · {_snippet(summ or body_head, q, 30)}" if (q and not _matches_terms(f"{subj} {snd}", terms)) else ""),
                    "amount": None,
                    "at": _iso(r["received_at"]),
                })
                if len(out) >= scan_cap:
                    return out
        # 2. 个人账本（区分个人收支与代购账本，避免点开代购流水 404）
        for r in p_rows:
            note = _open_if_sealed(sealer, r["note"])
            book_name = str(r.get("book") or "个人收支")
            is_daigou = book_name == "代购"
            if _matches_terms(f"{r['merchant'] or ''} {r['category'] or ''} {book_name} {note}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "daigou" if is_daigou else "personal_finance",
                    "kind_label": "代购" if is_daigou else "个人账本",
                    "title": r["merchant"] or r["category"] or ("代购垫付" if is_daigou else "个人收支"),
                    "subtitle": f"{'代购账本' if is_daigou else '个人账本'} · {r['category'] or '其他'}",
                    "amount": float(r["amount"] or 0.0) * (-1 if r["direction"] == "支出" else 1),
                    "currency": observatory.currency_code(r["currency"]),
                    "at": _iso(r["on_date"]),
                })
                if len(out) >= scan_cap:
                    return out
        # 2a. 公司经营账（独立标注轨道，绝不混入 personal_finance）
        for r in c_rows:
            note = _open_if_sealed(sealer, r["note"])
            if _matches_terms(f"{r['merchant'] or ''} {r['category'] or ''} {r['book'] or ''} {note}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "company_finance",
                    "title": r["merchant"] or r["category"] or "公司收支",
                    "subtitle": f"公司账本 · {r['book'] or '公司'} · {r['category'] or '其他'}",
                    "amount": float(r["amount"] or 0.0) * (-1 if r["direction"] == "支出" else 1),
                    "currency": observatory.currency_code(r["currency"]),
                    "at": _iso(r["on_date"]),
                })
                if len(out) >= scan_cap:
                    return out
        # 2b. 固定订阅
        for r in sub_rows:
            if _matches_terms(f"订阅 subscription {r['service']} {r['plan']} {r['note']}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "subscription",
                    "kind_label": "固定订阅",
                    "title": r["service"] + (f"（{r['plan']}）" if r["plan"] else ""),
                    "subtitle": _sub_subtitle(r),
                    "amount": -float(r["amount"] or 0.0),
                    "currency": observatory.currency_code(r["currency"]),
                    "at": _iso(r["next_renewal"] or r["updated_at"]),
                })
                if len(out) >= scan_cap:
                    return out
        # 3. 煤炉在途单（独立轨道）
        for r in e_rows:
            if _matches_terms(f"{r['title']} {r['ext_id']} {r['stage']}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "mercari",
                    "title": r["title"] or r["ext_id"],
                    "subtitle": f"煤炉订单 · {r['stage']}",
                    "amount": float(r["est_net_amount"] or r["gross_amount"] or 0.0),
                    "at": _iso(r["ordered_on"]),
                })
                if len(out) >= scan_cap:
                    return out
        # 4. 人脉档案
        for r in pe_rows:
            how_met = _open_if_sealed(sealer, r["how_met"])
            note = _open_if_sealed(sealer, r["note"])
            if _matches_terms(f"{r['name']} {r['aka'] or ''} {r['relation'] or ''} {how_met} {note}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "person",
                    "title": r["name"],
                    "subtitle": " · ".join(x for x in ("人脉", r["relation"], how_met[:28]) if x),
                    "amount": None,
                    "at": _iso(r["updated_at"]),
                })
                if len(out) >= scan_cap:
                    return out
        # 5. 静音收起记录
        for r in sh_rows:
            ttl = _open_if_sealed(sealer, r["title_sealed"])
            summ = _open_if_sealed(sealer, r["summary_sealed"])
            src_label = _shield_source_label(r["source"])
            disp_label = _shield_disposition_label(r["disposition"])
            if _matches_terms(f"{src_label} {r['source']} {r['kind']} {ttl} {summ}", terms):
                out.append({
                    "id": str(r["id"]),
                    "kind": "shield",
                    "title": ttl or _shield_fallback_title(r["source"], r["kind"]),
                    "subtitle": " · ".join(p for p in (src_label, disp_label) if p),
                    "amount": None,
                    "at": _iso(r["occurred_at"]),
                })
                if len(out) >= scan_cap:
                    return out
        return out

    items = await asyncio.to_thread(_filter_base)

    unavailable: list[str] = []
    _MORE_KINDS = ("chat", "calendar", "life", "recording", "note", "notes", "decision", "atelier", "art", "drawing", "sanctuary", "creation", "tool", "cinema", "movie", "anime")
    if q or want_kind in _MORE_KINDS:
        # 有搜索词或显式切到对话/日程/日记/项目决定等页签：每一处最多给几条，再按时间新的在前排
        per = 6 if want_kind in ("all", "") else cap
        if q and want_kind in ("all", ""):
            counted: dict[str, int] = {}
            trimmed: list[dict[str, Any]] = []
            for it in items:
                k_ = it["kind"]
                counted[k_] = counted.get(k_, 0) + 1
                if counted[k_] <= per:
                    trimmed.append(it)
            items = trimmed
        items = items + await _search_more(conn, sealer, q, want_kind, per, nenrin, unavailable=unavailable)
        items.sort(key=lambda it: str(it.get("at") or ""), reverse=True)

    total_hits = len(items)
    shown_items = items[:cap]
    trunc_search = f"（展示前 {len(shown_items)} 条）" if total_hits > len(shown_items) else ""
    return {
        "ok": True,
        "kind": want_kind or "all",
        "kind_label": "原件地窖检索",
        "title": f"地窖检索：「{query}」" if query else "原件地窖总览",
        "subtitle": f"命中 {total_hits} 条可核验原件{trunc_search}" + ("（年轮暂不可用）" if "nenrin" in unavailable else ""),
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "summary": "个人生活账与煤炉经营账已按独立轨道标注，点选条目可展开完整原件。",
        "fields": [{"label": "检索词", "value": query or "全部"}, {"label": "结果数", "value": f"{total_hits} 条{trunc_search}"}],
        "body_text": "",
        "unavailable": unavailable,
        "items": shown_items,
    }


def build_routes(
    *,
    api_wrap: Callable[..., Any],
    state: Any,
    json_fn: Callable[[int, Any], Response],
) -> list[Route]:
    @api_wrap("sealed")
    async def api_cellar_sheet(request: Request, who: Principal) -> Response:
        kind = request.query_params.get("kind") or "mail"
        ident = request.query_params.get("id") or ""
        async with state.pool.acquire() as conn:
            out = await get_cellar_sheet(conn, state.sealer, kind=kind, ident=ident, mark_seen=(who.kind == "owner"),
                                         nenrin=getattr(state, "nenrin", None))
        if out is None:
            return json_fn(404, {"ok": False, "detail": "未找到对应的地窖原件或无权跨账本访问"})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_cellar_search(request: Request, who: Principal) -> Response:
        q = request.query_params.get("q") or ""
        kind = request.query_params.get("kind") or ""
        lim_raw = request.query_params.get("limit") or "30"
        limit = int(lim_raw) if lim_raw.isdigit() else 30
        async with state.pool.acquire() as conn:
            out = await search_cellar(conn, state.sealer, query=q, kind=kind, limit=limit, nenrin=getattr(state, "nenrin", None))
            clean_q = q.strip()
            if (
                who.kind == "owner"
                and len(clean_q) >= 2
                and not clean_q.startswith("【验收】")
                and not out.get("items")
                and not out.get("unavailable")
            ):
                try:
                    async with conn.transaction():
                        await growth.record_friction_signal(
                            conn,
                            state.sealer,
                            kind="zero_search",
                            module="cellar",
                            dedupe_key=f"zero:{kind or 'all'}:{clean_q[:40]}",
                            summary=f"底册搜索「{clean_q[:60]}」（分类：{kind or 'all'}）未命中任何记录",
                        )
                except Exception:  # noqa: BLE001
                    pass
        return json_fn(200, out)

    return [
        Route("/api/cellar/sheet", api_cellar_sheet, methods=["GET"]),
        Route("/api/cellar/search", api_cellar_search, methods=["GET"]),
    ]
