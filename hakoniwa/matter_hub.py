"""跨领域事项中枢（Matter Hub）：基于真实外键与精确实体标识聚合事项脉络。

铁律：
1. 严格区分「已确认关联（verified_links）」与「同词提及（text_mentions）」，绝不把关键词巧合或推测包装成事实关联；
2. 严守财务物理分轨：每条财务记录标明独立账本轨道（个人收支 / 代购 / 合伙卡牌 / 自营生意）与归属（个人 / 公司），
   跨轨按 ID 钻取直接拒绝，支持按 finance_track 严格过滤；
3. 严守权限边界：接口需 sealed 权限（且尊重 mail 等细分 scope），响应带 Cache-Control: no-store。
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import logging
import re
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import cellar, clock, domains, http_core, mail_projection, observatory
from .auth import Principal
from .seal import Sealer, normalize_search_terms, open_if_sealed as _open

log = logging.getLogger("hakoniwa.matter_hub")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

_DOMAIN_LABEL = {
    "goal": "目标",
    "goal_log": "目标打卡",
    "person": "人脉",
    "interaction": "往来记录",
    "mail": "邮件",
    "calendar_event": "日程",
    "personal_finance": "个人账本",
    "daigou": "代购账本",
    "company_finance": "公司账本",
    "subscription": "固定订阅",
    "concern": "虹夏挂念",
    "butler_item": "待定/执行",
    "chat_thread": "虹夏对话",
    "deliverable": "工坊交付",
    "recording_session": "录音复盘",
    "life_event": "日记/经历",
}


def _iso(val: Any) -> str:
    if val is None:
        return ""
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def _emails_in(text: str) -> set[str]:
    if not text:
        return set()
    return {m.group(0).lower() for m in _EMAIL_RE.finditer(text)}


def _tx_track(owner: Any, book: Any) -> tuple[str, str, str]:
    ow = str(owner or "个人")
    bk = str(book or ("合伙卡牌" if ow == "公司" else "个人收支"))
    if ow == "公司":
        return "company_finance", bk, "公司"
    if bk == "代购":
        return "daigou", "代购", "个人"
    return "personal_finance", "个人收支", "个人"


def _tx_allowed(finance_track: str, tx_kind: str) -> bool:
    ft = (finance_track or "all").strip().lower()
    if ft in ("", "all"):
        return True
    if ft == "personal":
        return tx_kind == "personal_finance"
    if ft == "daigou":
        return tx_kind == "daigou"
    if ft in ("business", "company", "mercari"):
        return tx_kind == "company_finance"
    return True


def _item(
    *,
    kind: str,
    ident: Any,
    title: str,
    subtitle: str = "",
    at: Any = "",
    tier: str = "verified",
    basis_code: str,
    basis_label: str,
    amount: float | None = None,
    currency: str | None = None,
    finance_track: str | None = None,
    finance_owner: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": kind,
        "kind_label": _DOMAIN_LABEL.get(kind, kind),
        "id": str(ident),
        "title": title or f"{_DOMAIN_LABEL.get(kind, kind)} #{ident}",
        "subtitle": subtitle,
        "at": _iso(at),
        "relation_tier": tier,
        "basis_code": basis_code,
        "basis_label": basis_label,
    }
    if amount is not None:
        out["amount"] = amount
    if currency:
        out["currency"] = currency
    if finance_track:
        out["finance_track"] = finance_track
    if finance_owner:
        out["finance_owner"] = finance_owner
    if extra:
        out.update(extra)
    return out


def _tx_item(r: Any, sealer: Sealer, *, basis_code: str, basis_label: str, tier: str = "verified") -> dict[str, Any]:
    kind, track, ow = _tx_track(r["owner"], r.get("book") if isinstance(r, dict) else r["book"])
    note = _open(sealer, r["note"])
    amt = float(r["amount"] or 0.0) * (-1 if r["direction"] == "支出" else 1)
    cur = observatory.currency_code(r["currency"])
    sub = " · ".join(x for x in (track, r["category"] or "其他", note[:42]) if x)
    return _item(
        kind=kind,
        ident=r["id"],
        title=r["merchant"] or r["category"] or track,
        subtitle=sub,
        at=r["on_date"],
        tier=tier,
        basis_code=basis_code,
        basis_label=basis_label,
        amount=amt,
        currency=cur,
        finance_track=track,
        finance_owner=ow,
    )


async def _people_by_email(conn: asyncpg.Connection, sealer: Sealer, target_emails: set[str]) -> list[dict[str, Any]]:
    if not target_emails:
        return []
    rows = await conn.fetch("SELECT id, name, relation, contact, updated_at FROM people WHERE archived = false ORDER BY updated_at DESC LIMIT 300")
    hits: list[dict[str, Any]] = []
    for r in rows:
        contact = _open(sealer, r["contact"])
        if _emails_in(contact) & target_emails:
            hits.append(dict(r))
    return hits


async def _expand_person(
    conn: asyncpg.Connection,
    sealer: Sealer,
    pid: int,
    *,
    finance_track: str,
    can_mail: bool,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    p = await conn.fetchrow("SELECT id, name, aka, relation, contact, how_met, updated_at FROM people WHERE id = $1", pid)
    if p is None:
        return None, []
    contact = _open(sealer, p["contact"])
    emails = _emails_in(contact)
    anchor = _item(
        kind="person",
        ident=p["id"],
        title=p["name"],
        subtitle=" · ".join(x for x in (p["relation"], p["aka"]) if x),
        at=p["updated_at"],
        basis_code="anchor",
        basis_label="当前事项锚点",
    )
    links: list[dict[str, Any]] = []
    i_rows = await conn.fetch(
        "SELECT id, on_date, kind, summary FROM interactions WHERE person_id = $1 ORDER BY on_date DESC, id DESC LIMIT 12",
        pid,
    )
    for r in i_rows:
        summ = _open(sealer, r["summary"])
        links.append(_item(
            kind="interaction",
            ident=r["id"],
            title=summ[:60] or (r["kind"] or "往来记录"),
            subtitle=r["kind"] or "人脉往来",
            at=r["on_date"],
            basis_code="person_fk",
            basis_label="同人脉往来记录",
        ))
    tx_rows = await conn.fetch(
        "SELECT id, on_date, direction, amount, currency, category, merchant, owner, book, note FROM transactions WHERE person_id = $1 AND dup_of IS NULL ORDER BY on_date DESC, id DESC LIMIT 15",
        pid,
    )
    for r in tx_rows:
        tk, _, _ = _tx_track(r["owner"], r["book"])
        if _tx_allowed(finance_track, tk):
            links.append(_tx_item(r, sealer, basis_code="person_fk", basis_label="同人脉关联账单"))
    if emails and can_mail:
        m_rows = await mail_projection.fetch_recent_messages(conn, limit=250)
        added_m = 0
        for r in m_rows:
            snd = _open(sealer, r["sender"])
            if _emails_in(snd) & emails:
                links.append(_item(
                    kind="mail",
                    ident=r["id"],
                    title=_open(sealer, r["subject"]) or "（无主题）",
                    subtitle=f"来信 · {snd}",
                    at=r["received_at"],
                    basis_code="exact_email",
                    basis_label="同邮箱地址来信",
                ))
                added_m += 1
                if added_m >= 8:
                    break
    if emails:
        cal_rows = await conn.fetch(
            "SELECT id, summary, attendees, start_at FROM calendar_events WHERE status IS DISTINCT FROM 'cancelled' ORDER BY start_at DESC NULLS LAST LIMIT 150"
        )
        added_c = 0
        for r in cal_rows:
            att = _open(sealer, r["attendees"])
            if _emails_in(att) & emails:
                d_str = _iso(r["start_at"])[:10]
                links.append(_item(
                    kind="calendar_event",
                    ident=r["id"],
                    title=_open(sealer, r["summary"]) or "日程",
                    subtitle="同邮箱参与者日程",
                    at=r["start_at"],
                    basis_code="exact_email",
                    basis_label="同邮箱日程参与者",
                    extra={"date": d_str} if _DATE_RE.match(d_str) else None,
                ))
                added_c += 1
                if added_c >= 6:
                    break
    return anchor, links


async def _expand_goal(conn: asyncpg.Connection, sealer: Sealer, gid: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    g = await conn.fetchrow("SELECT id, title, area, status, progress, target_date, why, created_at FROM goals WHERE id = $1", gid)
    if g is None:
        return None, []
    anchor = _item(
        kind="goal",
        ident=g["id"],
        title=g["title"] or f"目标 #{gid}",
        subtitle=f"{g['area'] or '主线'} · {g['status'] or '进行中'} · {int(g['progress'] or 0)}%",
        at=g["created_at"],
        basis_code="anchor",
        basis_label="当前事项锚点",
    )
    links: list[dict[str, Any]] = []
    logs = await conn.fetch(
        "SELECT id, on_date, amount, unit, note FROM goal_logs WHERE goal_id = $1 ORDER BY on_date DESC, id DESC LIMIT 12",
        gid,
    )
    for r in logs:
        note = _open(sealer, r["note"])
        qty = f"{r['amount']}{r['unit'] or ''}" if r["amount"] is not None else ""
        links.append(_item(
            kind="goal_log",
            ident=r["id"],
            title=note[:60] or (f"打卡 {qty}".strip() or "目标进展"),
            subtitle=qty or "目标打卡",
            at=r["on_date"],
            basis_code="goal_fk",
            basis_label="该目标打卡记录",
        ))
    if g["target_date"]:
        td = g["target_date"]
        cal_rows = await conn.fetch(
            "SELECT id, summary, start_at FROM calendar_events WHERE status IS DISTINCT FROM 'cancelled' AND (start_at AT TIME ZONE 'Asia/Tokyo')::date = $1 ORDER BY start_at ASC LIMIT 6",
            td,
        )
        for r in cal_rows:
            links.append(_item(
                kind="calendar_event",
                ident=r["id"],
                title=_open(sealer, r["summary"]) or "日程",
                subtitle=f"截止日 {td.isoformat()}",
                at=r["start_at"],
                basis_code="target_date",
                basis_label=f"目标截止日日程（{td.isoformat()}）",
                extra={"date": td.isoformat()},
            ))
    return anchor, links


async def _expand_mail(
    conn: asyncpg.Connection,
    sealer: Sealer,
    mid: str,
    *,
    finance_track: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    m, info = await mail_projection.fetch_message_detail(conn, mid)
    if m is None:
        return None, []
    subj = _open(sealer, m["subject"]) or "（无主题）"
    snd = _open(sealer, m["sender"])
    anchor = _item(
        kind="mail",
        ident=m["id"],
        title=subj,
        subtitle=f"来信 · {snd}",
        at=m["received_at"],
        basis_code="anchor",
        basis_label="当前事项锚点",
    )
    links: list[dict[str, Any]] = []
    if m["thread_id"]:
        peers = await mail_projection.fetch_thread_peers(conn, m["thread_id"], mid, limit=8)
        for r in peers:
            links.append(_item(
                kind="mail",
                ident=r["id"],
                title=_open(sealer, r["subject"]) or "（无主题）",
                subtitle=f"同会话 · {_open(sealer, r['sender'])}",
                at=r["received_at"],
                basis_code="mail_thread",
                basis_label="同一邮件会话",
            ))
    order_ref = str(info["order_ref"] or "").strip() if info else ""
    charges = await conn.fetch(
        "SELECT id, merchant, amount, currency, charged_on, order_ref, subscription_id FROM charges WHERE message_id = $1 OR ($2 <> '' AND order_ref = $2) ORDER BY id DESC LIMIT 10",
        mid, order_ref,
    )
    cids = [int(c["id"]) for c in charges]
    if cids:
        ext_ids = [f"charge:{cid}" for cid in cids]
        tx_rows = await conn.fetch(
            "SELECT id, on_date, direction, amount, currency, category, merchant, owner, book, note, ext_id FROM transactions WHERE source = 'mail' AND ext_id = ANY($1::text[]) AND dup_of IS NULL",
            ext_ids,
        )
        for r in tx_rows:
            tk, _, _ = _tx_track(r["owner"], r["book"])
            if _tx_allowed(finance_track, tk):
                links.append(_tx_item(r, sealer, basis_code="mail_charge", basis_label="原邮件对应账单"))
    for p in await _people_by_email(conn, sealer, _emails_in(snd)):
        links.append(_item(
            kind="person",
            ident=p["id"],
            title=p["name"],
            subtitle=p.get("relation") or "人脉",
            at=p.get("updated_at"),
            basis_code="exact_email",
            basis_label="发件人对应人脉",
        ))
    return anchor, links


async def _expand_transaction(
    conn: asyncpg.Connection,
    sealer: Sealer,
    tx_id: int,
    *,
    expected_kind: str,
    can_mail: bool,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    r = await conn.fetchrow(
        "SELECT id, on_date, direction, amount, currency, category, merchant, owner, book, source, ext_id, person_id, note FROM transactions WHERE id = $1 AND dup_of IS NULL",
        tx_id,
    )
    if r is None:
        return None, []
    actual_kind, _, _ = _tx_track(r["owner"], r["book"])
    if expected_kind in ("personal_finance", "daigou", "company_finance") and expected_kind != actual_kind:
        return None, []
    anchor = _tx_item(r, sealer, basis_code="anchor", basis_label="当前事项锚点")
    links: list[dict[str, Any]] = []
    if r["person_id"]:
        p = await conn.fetchrow("SELECT id, name, relation, updated_at FROM people WHERE id = $1", r["person_id"])
        if p:
            links.append(_item(
                kind="person",
                ident=p["id"],
                title=p["name"],
                subtitle=p["relation"] or "人脉",
                at=p["updated_at"],
                basis_code="person_fk",
                basis_label="账单关联人脉",
            ))
    ext = str(r["ext_id"] or "")
    if r["source"] == "mail" and ext.startswith("charge:") and ext[7:].isdigit():
        ch = await conn.fetchrow("SELECT id, message_id, subscription_id FROM charges WHERE id = $1", int(ext[7:]))
        if ch:
            if ch["message_id"] and can_mail:
                m = await mail_projection.fetch_message_brief(conn, ch["message_id"])
                if m:
                    links.append(_item(
                        kind="mail",
                        ident=m["id"],
                        title=_open(sealer, m["subject"]) or "（无主题）",
                        subtitle=f"账单原信 · {_open(sealer, m['sender'])}",
                        at=m["received_at"],
                        basis_code="mail_charge",
                        basis_label="原邮件账单凭证",
                    ))
            if ch["subscription_id"]:
                sub = await conn.fetchrow("SELECT id, service, plan, amount, currency, next_renewal FROM manual_subscriptions WHERE id = $1", ch["subscription_id"])
                if sub:
                    links.append(_item(
                        kind="subscription",
                        ident=sub["id"],
                        title=sub["service"] + (f"（{sub['plan']}）" if sub["plan"] else ""),
                        subtitle="对应固定订阅",
                        at=sub["next_renewal"],
                        basis_code="subscription_fk",
                        basis_label="对应固定订阅",
                        amount=-float(sub["amount"] or 0.0),
                        currency=observatory.currency_code(sub["currency"]),
                    ))
    return anchor, links


async def _expand_concern_or_thread(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    ident: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    links: list[dict[str, Any]] = []
    if kind == "concern":
        row = (
            await conn.fetchrow("SELECT id, key, title, status, tell_thread, updated_at FROM concerns WHERE id = $1", int(ident))
            if ident.isdigit()
            else await conn.fetchrow("SELECT id, key, title, status, tell_thread, updated_at FROM concerns WHERE key = $1", ident)
        )
        if row is None:
            return None, []
        anchor = _item(
            kind="concern",
            ident=row["id"],
            title=_open(sealer, row["title"]) or row["key"],
            subtitle=f"虹夏挂念 · {row['status'] or '跟踪中'}",
            at=row["updated_at"],
            basis_code="anchor",
            basis_label="当前事项锚点",
        )
        if row["tell_thread"]:
            th = await conn.fetchrow("SELECT id, title, updated_at FROM chat_threads WHERE id = $1", row["tell_thread"])
            if th:
                links.append(_item(
                    kind="chat_thread",
                    ident=th["id"],
                    title=_open(sealer, th["title"]) or f"对话 #{th['id']}",
                    subtitle="虹夏发起/跟进对话",
                    at=th["updated_at"],
                    basis_code="tell_thread",
                    basis_label="虹夏跟进原对话",
                ))
        b_rows = await conn.fetch(
            "SELECT id, title, kind, status, created_at FROM butler_items WHERE concern_key = $1 ORDER BY id DESC LIMIT 10",
            row["key"],
        )
        item_ids = [int(b["id"]) for b in b_rows]
        for b in b_rows:
            links.append(_item(
                kind="butler_item",
                ident=b["id"],
                title=_open(sealer, b["title"]) or f"事项 #{b['id']}",
                subtitle=f"{b['kind'] or '提案'} · {b['status']}",
                at=b["created_at"],
                basis_code="concern_key",
                basis_label="同挂念待定/执行项",
            ))
        if item_ids:
            d_rows = await conn.fetch(
                "SELECT id, project, title, state, updated_at FROM dev_deliverables WHERE item_id = ANY($1::bigint[]) ORDER BY id DESC LIMIT 6",
                item_ids,
            )
            for d in d_rows:
                links.append(_item(
                    kind="deliverable",
                    ident=d["id"],
                    title=d["title"] or f"交付 #{d['id']}",
                    subtitle=f"{d['project']} · {d['state']}",
                    at=d["updated_at"],
                    basis_code="deliverable_item",
                    basis_label="关联工坊交付",
                ))
        return anchor, links

    if not ident.isdigit():
        return None, []
    th = await conn.fetchrow("SELECT id, title, updated_at FROM chat_threads WHERE id = $1", int(ident))
    if th is None:
        return None, []
    anchor = _item(
        kind="chat_thread",
        ident=th["id"],
        title=_open(sealer, th["title"]) or f"对话 #{th['id']}",
        subtitle="与小夏的对话",
        at=th["updated_at"],
        basis_code="anchor",
        basis_label="当前事项锚点",
    )
    c_rows = await conn.fetch(
        "SELECT id, key, title, status, updated_at FROM concerns WHERE tell_thread = $1 ORDER BY updated_at DESC LIMIT 8",
        int(ident),
    )
    for c in c_rows:
        links.append(_item(
            kind="concern",
            ident=c["id"],
            title=_open(sealer, c["title"]) or c["key"],
            subtitle=f"虹夏挂念 · {c['status'] or '跟踪中'}",
            at=c["updated_at"],
            basis_code="tell_thread",
            basis_label="该对话触发的虹夏挂念",
        ))
    return anchor, links


async def _expand_calendar_or_date(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    ident: str,
    finance_track: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    links: list[dict[str, Any]] = []
    if kind == "calendar_event":
        ev = await conn.fetchrow("SELECT id, summary, attendees, start_at FROM calendar_events WHERE id = $1", ident)
        if ev is None:
            return None, []
        d_str = _iso(ev["start_at"])[:10]
        anchor = _item(
            kind="calendar_event",
            ident=ev["id"],
            title=_open(sealer, ev["summary"]) or "日程",
            subtitle=d_str,
            at=ev["start_at"],
            basis_code="anchor",
            basis_label="当前事项锚点",
            extra={"date": d_str} if _DATE_RE.match(d_str) else None,
        )
        att_emails = _emails_in(_open(sealer, ev["attendees"]))
        for p in await _people_by_email(conn, sealer, att_emails):
            links.append(_item(
                kind="person",
                ident=p["id"],
                title=p["name"],
                subtitle=p.get("relation") or "人脉",
                at=p.get("updated_at"),
                basis_code="exact_email",
                basis_label="日程参与人对应人脉",
            ))
        return anchor, links

    if not _DATE_RE.match(ident):
        return None, []
    target_d = date.fromisoformat(ident)
    anchor = _item(
        kind="date",
        ident=ident,
        title=f"{ident} 当日事项脉络",
        subtitle="按同一东京日期聚合",
        at=ident,
        basis_code="anchor",
        basis_label="日期锚点",
    )
    cal_rows = await conn.fetch(
        "SELECT id, summary, start_at FROM calendar_events WHERE status IS DISTINCT FROM 'cancelled' AND (start_at AT TIME ZONE 'Asia/Tokyo')::date = $1 ORDER BY start_at ASC LIMIT 8",
        target_d,
    )
    for r in cal_rows:
        links.append(_item(
            kind="calendar_event", ident=r["id"], title=_open(sealer, r["summary"]) or "日程",
            subtitle=ident, at=r["start_at"], basis_code="on_date", basis_label=f"同日日程（{ident}）", extra={"date": ident},
        ))
    tx_rows = await conn.fetch(
        "SELECT id, on_date, direction, amount, currency, category, merchant, owner, book, note FROM transactions WHERE on_date = $1 AND dup_of IS NULL ORDER BY id DESC LIMIT 10",
        target_d,
    )
    for r in tx_rows:
        tk, _, _ = _tx_track(r["owner"], r["book"])
        if _tx_allowed(finance_track, tk):
            links.append(_tx_item(r, sealer, basis_code="on_date", basis_label=f"同日账单（{ident}）"))
    gl_rows = await conn.fetch(
        "SELECT gl.id, gl.on_date, gl.amount, gl.unit, gl.note, g.title AS goal_title FROM goal_logs gl JOIN goals g ON g.id = gl.goal_id WHERE gl.on_date = $1 ORDER BY gl.id DESC LIMIT 6",
        target_d,
    )
    for r in gl_rows:
        links.append(_item(
            kind="goal_log", ident=r["id"], title=f"{r['goal_title']}：{_open(sealer, r['note'])[:40] or '已打卡'}",
            subtitle=ident, at=r["on_date"], basis_code="on_date", basis_label=f"同日目标打卡（{ident}）",
        ))
    return anchor, links


async def _find_amber_echoes(conn: asyncpg.Connection, sealer: Sealer, search_q: str) -> list[dict[str, Any]]:
    """检索与当前事项产生词项共鸣的「灵感琥珀（未验证旧念头）」，严格物理分轨，绝不混入事实关联。"""
    q = (search_q or "").strip().lower()
    if len(q) < 2:
        return []
    c = domains.COLLECTIONS.get("excerpts")
    if c is None or c.sealed:
        return []
    q_terms = set(normalize_search_terms(q, max_tokens=32))
    raw_toks = [t for t in re.split(r"[\s,，、·/|]+", q) if len(t) >= 2]
    rows = await domains.list_items(conn, c, sealer, limit=60, include_sealed=False)
    out: list[dict[str, Any]] = []
    for r in rows:
        tags = str(r.get("tags") or "")
        if "灵感琥珀" not in tags:
            continue
        body = str(r.get("text") or "").strip()
        src_ref = str(r.get("source_ref") or "").strip()
        hay = f"{body} {src_ref} {tags}".lower()
        exact_hit = any(t in hay for t in raw_toks)
        if not exact_hit:
            hay_terms = set(normalize_search_terms(hay, max_tokens=96))
            overlap = q_terms & hay_terms
            # 至少命中 2 个双字/词片，或单个 >=3 字符英文词，避免中文长标题无空格漏检同时杜绝单字巧合
            if len(overlap) < 2 and not any(len(t) >= 3 and t.isascii() for t in overlap):
                continue
        title = body.splitlines()[0][:64]
        out.append(_item(
            kind="amber_seed",
            ident=r.get("id") or "",
            title=title,
            subtitle=src_ref or "灵感琥珀 · 尚未验证",
            at=r.get("on_date") or r.get("created_at") or "",
            tier="unverified_amber",
            basis_code="amber_seed",
            basis_label="灵感琥珀 · 未验证旧念头",
            extra={"tags": tags, "body": body[:240], "date": str(r.get("on_date") or "")[:10]},
        ))
        if len(out) >= 4:
            break
    return out


async def resolve_matter(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str = "",
    ident: str = "",
    query: str = "",
    finance_track: str = "all",
    can_mail: bool = True,
    nenrin: Any = None,
) -> dict[str, Any]:
    k = (kind or "").strip().lower()
    i = (ident or "").strip()
    q = (query or "").strip()
    anchor: dict[str, Any] | None = None
    verified: list[dict[str, Any]] = []
    omitted_scopes: list[str] = [] if can_mail else ["mail"]

    if k == "person" and i.isdigit():
        anchor, verified = await _expand_person(conn, sealer, int(i), finance_track=finance_track, can_mail=can_mail)
    elif k == "goal" and i.isdigit():
        anchor, verified = await _expand_goal(conn, sealer, int(i))
    elif k == "mail" and i and can_mail:
        anchor, verified = await _expand_mail(conn, sealer, i, finance_track=finance_track)
    elif k in ("personal_finance", "daigou", "company_finance", "transaction") and i.isdigit():
        anchor, verified = await _expand_transaction(conn, sealer, int(i), expected_kind=k, can_mail=can_mail)
    elif k in ("concern", "chat_thread") and i:
        anchor, verified = await _expand_concern_or_thread(conn, sealer, kind=k, ident=i)
    elif k in ("calendar_event", "date") and i:
        anchor, verified = await _expand_calendar_or_date(conn, sealer, kind=k, ident=i, finance_track=finance_track)

    search_q = q or (str(anchor.get("title") or "").strip() if anchor and k != "date" else "")
    text_mentions: list[dict[str, Any]] = []
    if len(search_q) >= 2:
        raw_search = await cellar.search_cellar(conn, sealer, query=search_q, kind="all", limit=24, nenrin=nenrin)
        hits = list(raw_search.get("items") or [])
        # 查询模式未显式指定锚点时，如首位命中可展开的实体，先顺带展开其真实数据库关联
        if anchor is None:
            for h in hits:
                hk, hi = str(h.get("kind") or ""), str(h.get("id") or "")
                if hk in ("goal", "person", "mail", "personal_finance", "daigou", "company_finance", "chat_thread", "calendar_event"):
                    if hk == "mail" and not can_mail:
                        continue
                    sub = await resolve_matter(
                        conn, sealer, kind=hk, ident=hi, query="", finance_track=finance_track, can_mail=can_mail, nenrin=None
                    )
                    if sub.get("anchor"):
                        anchor = sub["anchor"]
                        verified = sub["verified_links"]
                        break
        seen_keys: set[tuple[str, str]] = set()
        if anchor:
            seen_keys.add((str(anchor["kind"]), str(anchor["id"])))
        for v in verified:
            seen_keys.add((str(v["kind"]), str(v["id"])))
        for h in hits:
            hk, hi = str(h.get("kind") or ""), str(h.get("id") or "")
            if (hk, hi) in seen_keys:
                continue
            if hk == "mail" and not can_mail:
                continue
            if hk in ("personal_finance", "daigou", "company_finance") and not _tx_allowed(finance_track, hk):
                continue
            extra_f: dict[str, Any] = {}
            if hk == "personal_finance":
                extra_f = {"finance_track": "个人收支", "finance_owner": "个人"}
            elif hk == "daigou":
                extra_f = {"finance_track": "代购", "finance_owner": "个人"}
            elif hk == "company_finance":
                extra_f = {"finance_track": "公司经营", "finance_owner": "公司"}
            text_mentions.append(_item(
                kind=hk,
                ident=hi,
                title=str(h.get("title") or ""),
                subtitle=str(h.get("subtitle") or ""),
                at=h.get("at") or "",
                tier="keyword_mention",
                basis_code="keyword_match",
                basis_label="同词提及（非正式关联）",
                amount=h.get("amount"),
                currency=h.get("currency"),
                extra={k_: h[k_] for k_ in ("date", "slug", "work_id") if k_ in h} | extra_f,
            ))
            if len(text_mentions) >= 12:
                break

    amber_echoes = await _find_amber_echoes(conn, sealer, search_q) if len(search_q) >= 2 else []
    amber_ids = {str(a.get("id") or "") for a in amber_echoes if a.get("id")}
    if amber_ids and text_mentions:
        text_mentions = [
            m for m in text_mentions
            if not (m.get("kind") in ("excerpt", "excerpts") and str(m.get("id") or "") in amber_ids)
        ]

    return {
        "ok": True,
        "anchor": anchor,
        "verified_links": verified,
        "text_mentions": text_mentions,
        "amber_echoes": amber_echoes,
        "finance_track": finance_track or "all",
        "omitted_scopes": omitted_scopes,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def routes() -> list[Route]:
    @http_core.api("sealed")
    async def api_space_matter(request: Request, who: Principal) -> Response:
        kind = request.query_params.get("kind") or ""
        ident = request.query_params.get("id") or ""
        q = request.query_params.get("q") or ""
        finance_track = request.query_params.get("finance_track") or "all"
        if not q.strip() and not (kind.strip() and ident.strip()):
            return http_core._json(400, {"ok": False, "detail": "需要提供 kind+id 或 q"})
        async with http_core.state.pool.acquire() as conn:
            out = await resolve_matter(
                conn,
                http_core.state.sealer,
                kind=kind,
                ident=ident,
                query=q,
                finance_track=finance_track,
                can_mail=who.can("mail"),
                nenrin=getattr(http_core.state, "nenrin", None),
            )
        if kind.strip() and ident.strip() and out["anchor"] is None:
            return http_core._json(404, {"ok": False, "detail": "未找到对应的事项锚点或无权跨账本访问"})
        resp = http_core._json(200, out)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return [Route("/api/space/matter", api_space_matter, methods=["GET"])]
