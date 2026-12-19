"""全站固定订阅与自动续费汇总单一真源（Step 5.5 PR 2 从 mail.py 迁回核心）。

职责：
1. 聚合邮箱收据提取的 `charges`（过滤退款取消、账单汇总、免费额度、门店重复与过期套餐）、
   `subscription_mutes` 静音表、手工纳管的 `manual_subscriptions` 与 `subscription_mail_links` 扣费预告；
2. 提供手工订阅增改（`save_manual_subscription`）与静音/停订（`mute_subscription`）；
3. 严守核心单向依赖边界：零导入 `mail*` 模块。
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re
from typing import Any

import asyncpg

from . import clock, domains, finance

MONTHLY = {
    "week": Decimal("4.33"),
    "month": Decimal("1"),
    "quarter": Decimal("1") / Decimal("3"),
    "year": Decimal("1") / Decimal("12"),
}
_MAX_SPAN = {"week": 14, "month": 45, "quarter": 110, "year": 380}
_STORE_MERCHANTS = {"apple", "app store", "itunes", "google play"}
_STATEMENT_RE = re.compile(r"請求清算|利用分請求|カード消費|メルカード|燃气费|ガス|東京電力|水道")
_GOOGLE_ONE_RE = re.compile(r"google\s*one|ai\s*pro|ai\s*plus|gemini.{0,16}tb|\b\d+\s*(?:gb|tb)\b", re.I)
_MANUAL_PERIODS = ("week", "month", "quarter", "year")

_FREE_CREDIT_RE = re.compile(r"free\s*trial|welcome\s*credit|免费额度|免费试用|赠金", re.I)
_FAILED_RENEWAL_RE = re.compile(
    r"扣款失败|お支払いに問題|支払いに問題|payment\s*failed|未能完成|unable\s*to\s*process|付款方式有问题",
    re.I,
)
_IMPLIED_MONTHLY_RE = re.compile(r"subscr|订阅|月額|monthly|basic\s*store|店铺订阅|月付", re.I)
_IMPLIED_YEARLY_RE = re.compile(r"1\s*年間|年付|annual|yearly", re.I)


def _amt_token(amount: Any) -> str:
    if amount is None:
        return "0"
    try:
        quant = Decimal(str(amount)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return "0"
    text = format(quant, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _sub_family(merchant: str, product: str, account: str = "") -> str:
    blob = f"{merchant} {product}"
    low = blob.lower()
    if "workspace" in low or "cloud" in low or "google" not in low:
        return ""
    if not _GOOGLE_ONE_RE.search(blob):
        return ""
    return f"google_one:{account}"


def _is_store(merchant: str) -> bool:
    return (merchant or "").strip().lower() in _STORE_MERCHANTS


def _same_money(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return False


def _merchant_matches_refund(paid_row: asyncpg.Record, ref_row: asyncpg.Record) -> bool:
    acct = paid_row["account"] or ""
    pm = (paid_row["merchant"] or "").strip().lower()
    rm = (ref_row["merchant"] or "").strip().lower()
    if pm and rm and (pm in rm or rm in pm):
        return True
    fp = _sub_family(paid_row["merchant"] or "", paid_row["product"] or "", acct)
    fr = _sub_family(ref_row["merchant"] or "", ref_row["product"] or "", ref_row["account"] or "")
    if fp and fp == fr:
        return True
    return _is_store(pm) and _is_store(rm)


def _refund_cancels(last: asyncpg.Record, paid: list[asyncpg.Record], refunds: list[asyncpg.Record]) -> bool:
    """最近一次扣费之后 10 天内的同账户同商家同金额退款，取消这整个订阅。
    同一天的中英两封确认信算同一笔，不挡住退款；退款日之后又扣过才算还在订。"""
    if last["amount"] is None or last["charged_on"] is None:
        return False
    d_paid = last["charged_on"]
    acct = last["account"] or ""
    cur = (last["currency"] or "").upper()
    hits = [
        r for r in refunds
        if (r["account"] or "") == acct and (r["currency"] or "").upper() == cur and r["charged_on"] is not None
        and _same_money(r["amount"], last["amount"]) and d_paid <= r["charged_on"] <= d_paid + timedelta(days=10)
        and _merchant_matches_refund(last, r)
    ]
    if not hits:
        return False
    latest_refund = max(r["charged_on"] for r in hits)
    return not any(p["charged_on"] and p["charged_on"] > latest_refund for p in paid)


def _sub_key(merchant: str, currency: str, amount: Any, period: str, account: str = "") -> str:
    acct_part = f"{account.strip().lower()}:" if (account or "").strip() else ""
    return f"auto:{acct_part}{(merchant or '').lower()}:{currency}:{_amt_token(amount)}:{period}"


def _dates_close(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a.get("next_renewal") and a.get("next_renewal") == b.get("next_renewal"):
        return True
    if not a.get("last_charged") or not b.get("last_charged"):
        return False
    return abs((date.fromisoformat(a["last_charged"]) - date.fromisoformat(b["last_charged"])).days) <= 3


def _infer_sub_period(raw_period: str, blob: str) -> str:
    if raw_period and raw_period != "none":
        return raw_period
    if _IMPLIED_YEARLY_RE.search(blob or ""):
        return "year"
    if _IMPLIED_MONTHLY_RE.search(blob or ""):
        return "month"
    return "none"


def _sub_key_prefix(sub_key: str) -> str:
    """auto:<account>:<merchant>:<currency>:<amt>:<period> -> auto:<account>:<merchant>:<currency>:（忽略涨价/汇率微调）"""
    if not (sub_key or "").startswith("auto:"):
        return ""
    parts = sub_key.split(":")
    if len(parts) >= 5:
        return ":".join(parts[:-2]) + ":"
    return ""


async def subscriptions(conn: asyncpg.Connection, today: date) -> dict[str, Any]:
    rows = await conn.fetch(
        """SELECT id, message_id, merchant, product, kind, amount, currency, period, charged_on, next_renewal, account, note, book
           FROM charges
           WHERE voided_by = '' AND kind <> 'refund'
             AND (kind IN ('subscription', 'renewal_notice', 'trial') OR period <> 'none')
           ORDER BY charged_on, id"""
    )
    refunds = list(await conn.fetch(
        """SELECT account, merchant, product, amount, currency, charged_on FROM charges
           WHERE voided_by = '' AND kind = 'refund' AND amount IS NOT NULL AND amount > 0"""
    ))
    groups: dict[tuple[str, str, str], list[asyncpg.Record]] = {}
    for r in rows:
        blob_r = f"{r['merchant'] or ''} {r['product'] or ''} {r['note'] or ''}"
        if r["kind"] == "trial" and (_FREE_CREDIT_RE.search(blob_r) or not r["next_renewal"]):
            continue
        if r["kind"] == "renewal_notice" and _FAILED_RENEWAL_RE.search(blob_r):
            continue
        groups.setdefault(
            ((r["account"] or "").lower(), (r["merchant"] or "").strip().lower(), (r["product"] or "").strip().lower()),
            [],
        ).append(r)
    # 模型每次写的套餐名不完全一样（「Google One 30 GB」「Google 30 GB (Monthly)」），同账户、同一家、同样金额和周期的并成一个订阅
    merged: dict[tuple[Any, ...], list[asyncpg.Record]] = {}
    for key, rs in groups.items():
        paid = [r for r in rs if r["amount"] is not None]
        last = paid[-1] if paid else rs[-1]
        raw_p = next((r["period"] for r in reversed(rs) if r["period"] != "none"), "none")
        period = _infer_sub_period(raw_p, f"{last['merchant']} {last['product']}")
        sig = (key[0], key[1], last["amount"], last["currency"], period) if last["amount"] is not None and period != "none" else key
        merged.setdefault(sig, []).extend(rs)
    subs: list[dict[str, Any]] = []
    for rs in merged.values():
        rs.sort(key=lambda r: (r["charged_on"] or date.min, r["id"]))
        paid = [r for r in rs if r["kind"] == "subscription" and r["amount"] is not None]
        last = paid[-1] if paid else rs[-1]
        blob = " ".join(f"{r['merchant']} {r['product']}" for r in rs)
        full_blob = f"{blob} {last['note'] or ''}"
        if last["amount"] is None or last["amount"] <= 0 or _STATEMENT_RE.search(blob) or _FREE_CREDIT_RE.search(full_blob):
            continue
        if not paid and last["kind"] == "renewal_notice" and _FAILED_RENEWAL_RE.search(full_blob):
            continue
        if _refund_cancels(last, paid, refunds):
            continue
        raw_p = next((r["period"] for r in reversed(rs) if r["period"] != "none"), "none")
        period = _infer_sub_period(raw_p, blob)
        told = max((r["next_renewal"] for r in rs if r["next_renewal"]), default=None)
        if told and last["charged_on"] and period in _MAX_SPAN and (told - last["charged_on"]).days > _MAX_SPAN[period]:
            told = None
        charge_dates = [r["charged_on"] for r in (paid or rs) if r["charged_on"]]
        anchor_day = finance.infer_charge_anchor_day(charge_dates, period)
        nxt = (
            told
            if told and told >= (last["charged_on"] or today)
            else (
                finance.advance_period_date(last["charged_on"], period, anchor_day=anchor_day)
                if last["charged_on"] and period in domains.SUB_PERIODS
                else told
            )
        )
        lapsed = bool(nxt and nxt < today - timedelta(days=10) and period != "none")
        if nxt is None and last["charged_on"] and last["charged_on"] < today - timedelta(days=45):
            lapsed = True
        eff_amt_dec = finance.effective_charge_amount(Decimal(str(last["amount"])), last["product"] or "", last["note"] or "")
        monthly = (eff_amt_dec * MONTHLY[period]).quantize(Decimal("0.01")) if period in MONTHLY else None
        amount = float(eff_amt_dec)
        cur_code = finance.infer_missing_currency(last["currency"], full_blob)
        model_bk = (last["book"] or "").strip() if "book" in last else ""
        if model_bk in domains.TX_BOOKS:
            bk = model_bk
            ow = finance.BOOK_OWNER[bk]
        else:
            ow = finance.money_owner(source="mail", blob=full_blob, category="通讯订阅", default="个人")
            bk, _ = finance.money_book(owner=ow, direction="支出", category="通讯订阅", blob=full_blob, source="mail")
            ow = finance.BOOK_OWNER[bk]
        subs.append({
            "merchant": last["merchant"], "product": last["product"], "period": period, "amount": amount,
            "currency": cur_code, "last_charged": last["charged_on"].isoformat() if last["charged_on"] else None,
            "next_renewal": nxt.isoformat() if nxt else None, "anchor_day": anchor_day,
            "days_left": (nxt - today).days if nxt else None, "estimated": told is None and nxt is not None,
            "monthly": float(monthly) if monthly is not None else None, "lapsed": lapsed, "charges": len(paid),
            "account": last["account"], "owner": ow, "book": bk, "kind": "fixed",
            "category": "公司经营" if ow == "公司" else "通讯订阅",
            "latest_mail_id": last["message_id"] or "",
            "superseded": False, "sub_key": _sub_key(last["merchant"], cur_code, last["amount"], period, last["account"] or ""),
        })
    families: dict[str, list[dict[str, Any]]] = {}
    for s in subs:
        fam = _sub_family(s["merchant"], s.get("product") or "", s.get("account") or "")
        if not fam and not _is_store(s["merchant"]) and s.get("period") == "month":
            fam = f"saas:{(s.get('account') or '').lower()}:{(s['merchant'] or '').strip().lower()}:{s.get('currency') or ''}"
        if fam:
            families.setdefault(fam, []).append(s)
    for members in families.values():
        members.sort(key=lambda s: (s.get("last_charged") or "", s.get("charges") or 0))
        newest_dt = date.fromisoformat(members[-1]["last_charged"]) if members[-1].get("last_charged") else None
        for old in members[:-1]:
            old_dt = date.fromisoformat(old["last_charged"]) if old.get("last_charged") else None
            if _sub_family(old["merchant"], old.get("product") or "", old.get("account") or ""):
                old["lapsed"] = True
                old["superseded"] = True
            elif newest_dt and old_dt and (newest_dt - old_dt).days >= 14:
                old["lapsed"] = True
                old["superseded"] = True
    drop: set[int] = set()
    for i, store in enumerate(subs):
        if store["lapsed"] or not _is_store(store["merchant"]):
            continue
        for other in subs:
            if other is store or other["lapsed"] or _is_store(other["merchant"]):
                continue
            if (other.get("account"), other.get("currency"), other.get("period")) != (
                store.get("account"), store.get("currency"), store.get("period")
            ):
                continue
            if not _same_money(other.get("amount"), store.get("amount")):
                continue
            if _dates_close(store, other):
                other["via_store"] = store["merchant"]
                drop.add(i)
                break
    subs = [s for i, s in enumerate(subs) if i not in drop]
    mute_rows = await conn.fetch("SELECT sub_key, created_at FROM subscription_mutes")
    muted_since = {r["sub_key"]: clock.local_date(r["created_at"]) if r["created_at"] else date.min for r in mute_rows}
    subs = [
        s for s in subs
        if s["sub_key"] not in muted_since
        or (s.get("last_charged") and date.fromisoformat(s["last_charged"]) > muted_since[s["sub_key"]])
    ]
    # 停订或已纳管进 manual_subscriptions 仍算「这条自动续费已被接管」：不仅匹配精确 replaces_key，
    # 同账户同商家同币种的涨价/催款通知（前缀一致）及已纳管同名同币种服务也不再重复冒出第二条。
    manuals = await conn.fetch("SELECT * FROM manual_subscriptions ORDER BY id")
    drop_keys = {r["replaces_key"] for r in manuals if r["replaces_key"]}
    drop_prefixes = {_sub_key_prefix(r["replaces_key"]) for r in manuals if r["replaces_key"] and _sub_key_prefix(r["replaces_key"])}
    managed_sigs = {
        ((r["service"] or "").strip().lower(), (r["currency"] or "").upper(), r["owner"] or "个人")
        for r in manuals
    }
    subs = [
        s for s in subs
        if s["sub_key"] not in drop_keys
        and not any(s["sub_key"].startswith(px) for px in drop_prefixes)
        and ((s["merchant"] or "").strip().lower(), (s["currency"] or "").upper(), s.get("owner") or "个人") not in managed_sigs
    ]

    link_rows = await conn.fetch(
        """SELECT DISTINCT ON (subscription_id) subscription_id, message_id, link_kind, scheduled_on, amount, currency
           FROM subscription_mail_links
           ORDER BY subscription_id, (link_kind = 'notice' AND scheduled_on >= $1) DESC, created_at DESC""",
        today - timedelta(days=2),
    )
    links_by_sub = {int(lr["subscription_id"]): lr for lr in link_rows}

    for r in manuals:
        if not r["active"]:
            continue
        nxt = r["next_renewal"]
        monthly = (r["amount"] * MONTHLY[r["period"]]).quantize(Decimal("0.01")) if r["period"] in MONTHLY else None
        bk = r["book"] if ("book" in r and r["book"] in domains.TX_BOOKS) else ("合伙卡牌" if r["owner"] == "公司" else "个人收支")
        lr = links_by_sub.get(int(r["id"]))
        bank_notice = None
        if lr and lr["link_kind"] == "notice" and lr["scheduled_on"] and lr["scheduled_on"] >= today - timedelta(days=2):
            bank_notice = {
                "message_id": lr["message_id"],
                "scheduled_on": lr["scheduled_on"].isoformat(),
                "amount": float(lr["amount"]) if lr["amount"] is not None else None,
                "currency": lr["currency"] or r["currency"],
            }
        subs.append({
            "merchant": r["service"], "product": r["plan"] or "", "period": r["period"], "amount": float(r["amount"]),
            "currency": r["currency"],
            "last_charged": r["last_settled_on"].isoformat() if r.get("last_settled_on") else None,
            "next_renewal": nxt.isoformat() if nxt else None, "anchor_day": finance.subscription_anchor_day(r),
            "days_left": (nxt - today).days if nxt else None, "estimated": (r.get("kind") == "variable"),
            "monthly": float(monthly) if monthly is not None else None, "lapsed": False, "charges": 0, "account": "",
            "superseded": False, "manual": True, "manual_id": r["id"], "owner": r["owner"], "book": bk,
            "kind": r.get("kind") or "fixed", "category": r.get("category") or "通讯订阅",
            "installment_current": r.get("installment_current"), "installment_total": r.get("installment_total"),
            "mail_billed": bool(r.get("mail_billed")),
            "latest_mail_id": lr["message_id"] if lr else "",
            "bank_notice": bank_notice,
            "note": r["note"] or "",
            "sub_key": f"manual:{r['id']}", "replaces_key": r["replaces_key"] or "",
        })
    subs.sort(key=lambda s: (s["lapsed"], s["days_left"] is None, s["days_left"] if s["days_left"] is not None else 0, s["merchant"]))
    recent = [
        {
            "merchant": r["merchant"], "product": r["product"], "kind": r["kind"],
            "amount": float(r["amount"]) if r["amount"] is not None else None,
            "currency": r["currency"], "charged_on": r["charged_on"].isoformat() if r["charged_on"] else None,
        }
        for r in await conn.fetch(
            "SELECT * FROM charges WHERE charged_on > $1::date - 60 AND voided_by = '' ORDER BY charged_on DESC, id DESC LIMIT 40",
            today,
        )
    ]
    total: dict[str, float] = {}
    total_by_owner: dict[str, dict[str, float]] = {"个人": {}, "公司": {}}
    for s in subs:
        if s["monthly"] is not None and not s["lapsed"]:
            cur = s["currency"] or "?"
            total[cur] = round(total.get(cur, 0) + s["monthly"], 2)
            ow = s.get("owner") if s.get("owner") in total_by_owner else "个人"
            total_by_owner[ow][cur] = round(total_by_owner[ow].get(cur, 0) + s["monthly"], 2)
    return {
        "subscriptions": subs,
        "lapsed_subscriptions": [s for s in subs if s["lapsed"]],
        "recent": recent,
        "monthly_total": total,
        "monthly_total_by_owner": total_by_owner,
    }


async def save_manual_subscription(conn: asyncpg.Connection, data: dict[str, Any]) -> dict[str, Any]:
    service = str(data.get("service") or "").strip()[:120]
    if not service:
        raise ValueError("要写服务名")
    try:
        amount = Decimal(str(data.get("amount")))
    except (InvalidOperation, TypeError):
        raise ValueError("金额不对") from None
    if amount < 0:
        raise ValueError("金额不能是负数")
    period = str(data.get("period") or "month").strip()
    if period not in _MANUAL_PERIODS:
        raise ValueError("周期只能是 week、month、quarter、year")
    kind = str(data.get("kind") or "fixed").strip()
    if kind not in domains.SUB_KINDS:
        kind = "fixed"
    raw_book = str(data.get("book") or "").strip()
    owner = str(data.get("owner") or "个人").strip()
    if raw_book in domains.TX_BOOKS:
        book = raw_book
        owner = finance.BOOK_OWNER[book]
    else:
        if owner not in ("个人", "公司"):
            raise ValueError("归属只能是个人或公司")
        book = "合伙卡牌" if owner == "公司" else "个人收支"
    raw_cat = str(data.get("category") or "").strip()
    category = raw_cat if raw_cat in domains.TX_CATEGORIES else ("公司经营" if owner == "公司" else "通讯订阅")
    inst_cur = int(data["installment_current"]) if data.get("installment_current") not in (None, "") else None
    inst_tot = int(data["installment_total"]) if data.get("installment_total") not in (None, "") else None
    mail_billed = (
        bool(data.get("mail_billed"))
        if data.get("mail_billed") is not None
        else not (kind == "installment" or category == "住房")
    )
    nxt = date.fromisoformat(str(data["next_renewal"])[:10]) if data.get("next_renewal") else None
    explicit_anchor = finance.normalize_anchor_day(data.get("anchor_day"))
    if data.get("anchor_day") not in (None, "") and explicit_anchor is None:
        raise ValueError("原始扣款日必须在 1–31 之间")
    active = True if data.get("active") is None else bool(data.get("active"))
    plan = str(data.get("plan") or "").strip()[:160]
    currency = (str(data.get("currency") or "USD").strip().upper() or "USD")[:8]
    has_replaces = "replaces_key" in data
    replaces_key = str(data.get("replaces_key") or "").strip()[:160]
    has_note = "note" in data
    note = str(data.get("note") or "").strip()[:400]
    async with conn.transaction():
        if data.get("id") not in (None, "", 0):
            sub_id = int(data["id"])
            old = await conn.fetchrow("SELECT next_renewal, anchor_day FROM manual_subscriptions WHERE id=$1 FOR UPDATE", sub_id)
            if old is None:
                raise ValueError("没有这条手工订阅")
            if explicit_anchor is not None:
                anchor_day = explicit_anchor
            elif nxt is None:
                anchor_day = None
            elif nxt == old["next_renewal"] and old["anchor_day"] is not None:
                anchor_day = int(old["anchor_day"])
            else:
                anchor_day = nxt.day
            row = await conn.fetchrow(
                """UPDATE manual_subscriptions
                   SET service=$2, plan=$3, amount=$4, currency=$5, period=$6, next_renewal=$7, owner=$8,
                       replaces_key=CASE WHEN $12 THEN $9 ELSE replaces_key END,
                       note=CASE WHEN $13 THEN $10 ELSE note END,
                       active=$11, kind=$14, category=$15, book=$16,
                       installment_current=$17, installment_total=$18, mail_billed=$19, anchor_day=$20,
                       updated_at=now()
                   WHERE id=$1 RETURNING *""",
                sub_id, service, plan, amount, currency, period, nxt, owner, replaces_key, note, active,
                has_replaces, has_note, kind, category, book, inst_cur, inst_tot, mail_billed, anchor_day,
            )
        else:
            anchor_day = explicit_anchor if explicit_anchor is not None else (nxt.day if nxt else None)
            row = await conn.fetchrow(
                """INSERT INTO manual_subscriptions(service, plan, amount, currency, period, next_renewal, owner, replaces_key, note, active,
                                                    kind, category, book, installment_current, installment_total, mail_billed, anchor_day)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17) RETURNING *""",
                service, plan, amount, currency, period, nxt, owner, replaces_key, note, active,
                kind, category, book, inst_cur, inst_tot, mail_billed, anchor_day,
            )
    return {
        "id": row["id"], "service": row["service"], "plan": row["plan"], "amount": float(row["amount"]),
        "currency": row["currency"], "period": row["period"],
        "next_renewal": row["next_renewal"].isoformat() if row["next_renewal"] else None,
        "anchor_day": row["anchor_day"],
        "owner": row["owner"], "book": row["book"], "kind": row["kind"], "category": row["category"],
        "installment_current": row["installment_current"], "installment_total": row["installment_total"],
        "mail_billed": row["mail_billed"],
        "replaces_key": row["replaces_key"], "note": row["note"], "active": row["active"],
        "sub_key": f"manual:{row['id']}",
    }


async def mute_subscription(conn: asyncpg.Connection, data: dict[str, Any]) -> dict[str, Any]:
    sub_key = str(data.get("sub_key") or "").strip()
    if not sub_key:
        raise ValueError("要给 sub_key")
    unmute = bool(data.get("unmute"))
    async with conn.transaction():
        if sub_key.startswith("manual:"):
            try:
                mid = int(sub_key.split(":", 1)[1])
            except ValueError:
                raise ValueError("手工订阅编号不对") from None
            row = await conn.fetchrow(
                "UPDATE manual_subscriptions SET active=$2, updated_at=now() WHERE id=$1 RETURNING id", mid, unmute
            )
            if row is None:
                raise ValueError("没有这条手工订阅")
            return {"ok": True, "sub_key": sub_key, "active": unmute}
        if unmute:
            await conn.execute("DELETE FROM subscription_mutes WHERE sub_key=$1", sub_key)
            return {"ok": True, "sub_key": sub_key, "muted": False}
        await conn.execute(
            """INSERT INTO subscription_mutes(sub_key, label, reason) VALUES ($1, $2, $3)
               ON CONFLICT (sub_key) DO UPDATE SET label = EXCLUDED.label, reason = EXCLUDED.reason, created_at = now()""",
            sub_key, str(data.get("label") or "")[:200], str(data.get("reason") or "")[:400],
        )
    return {"ok": True, "sub_key": sub_key, "muted": True}
