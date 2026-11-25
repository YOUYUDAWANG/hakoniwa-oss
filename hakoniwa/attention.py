"""阶段 M1 注意力防火墙：可审计、可撤回的静音 / 放行 / 安静规则，以及今天页的 Top 3。

规则正文不进抽取提示词。账单、截止日、学校且写了日期，或是已经认识的人，任何静音都压不住。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Any

import asyncpg

from .seal import Sealer

NOTICE_KEY = "attention.first_muted_notice"
_KINDS = ("mute", "allow", "quiet")
_SCOPES = ("mail", "event", "push", "all")
_ACTIVE_ESCROW = ("awaiting_payment", "awaiting_shipment", "awaiting_settlement")
_DEV_STATES = ("ready", "ready_unreviewed", "conflict_blocked", "failed")


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _public_rule(row: asyncpg.Record | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    for key in ("first_hit_at", "expires_at", "created_at", "updated_at"):
        d[key] = _iso(d.get(key))
    if d.get("source_fact_id") is not None:
        d["source_fact_id"] = int(d["source_fact_id"])
    d["id"] = int(d["id"])
    return d


async def list_rules(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM attention_rules ORDER BY id")
    return [_public_rule(r) for r in rows]


def _clean(value: Any, n: int = 200) -> str:
    return str(value or "").strip()[:n]


async def upsert_rule(conn: asyncpg.Connection, data: dict[str, Any]) -> dict[str, Any]:
    kind = _clean(data.get("kind"), 20)
    if kind not in _KINDS:
        raise ValueError("kind 只能是 mute、allow、quiet")
    scope = _clean(data.get("scope") or "all", 20)
    if scope not in _SCOPES:
        raise ValueError("scope 只能是 mail、event、push、all")
    fields = {
        "sender_domain": _clean(data.get("sender_domain")).lower(),
        "sender_email": _clean(data.get("sender_email")).lower(),
        "list_id": _clean(data.get("list_id")).lower(),
        "source": _clean(data.get("source")).lower(),
        "event_kind": _clean(data.get("event_kind")).lower(),
        "keyword": _clean(data.get("keyword"), 400),
        "note": _clean(data.get("note"), 400),
    }
    if not any(fields[k] for k in ("sender_domain", "sender_email", "list_id", "source", "event_kind", "keyword")):
        raise ValueError("至少写一个匹配条件")
    shadow = bool(data.get("shadow"))
    rule_key = _clean(data.get("rule_key"), 120)
    rule_id = data.get("id")
    async with conn.transaction():
        if rule_id not in (None, "", 0):
            row = await conn.fetchrow(
                """UPDATE attention_rules
                   SET kind=$2, scope=$3, sender_domain=$4, sender_email=$5, list_id=$6, source=$7,
                       event_kind=$8, keyword=$9, shadow=$10, note=$11, active=true, updated_at=now()
                   WHERE id=$1 RETURNING *""",
                int(rule_id), kind, scope, fields["sender_domain"], fields["sender_email"], fields["list_id"],
                fields["source"], fields["event_kind"], fields["keyword"], shadow, fields["note"])
            if row is None:
                raise ValueError("没有这条规则")
        else:
            if not rule_key:
                digest = hashlib.sha1(
                    "|".join([kind, scope, *fields.values()]).encode()
                ).hexdigest()[:12]
                rule_key = f"user:{kind}:{digest}"
            row = await conn.fetchrow(
                """INSERT INTO attention_rules(
                       rule_key, kind, scope, sender_domain, sender_email, list_id, source, event_kind, keyword, shadow, note
                   ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                   ON CONFLICT (rule_key) DO UPDATE SET
                       kind=EXCLUDED.kind, scope=EXCLUDED.scope, sender_domain=EXCLUDED.sender_domain,
                       sender_email=EXCLUDED.sender_email, list_id=EXCLUDED.list_id, source=EXCLUDED.source,
                       event_kind=EXCLUDED.event_kind, keyword=EXCLUDED.keyword, shadow=EXCLUDED.shadow,
                       note=EXCLUDED.note, active=true, updated_at=now()
                   RETURNING *""",
                rule_key, kind, scope, fields["sender_domain"], fields["sender_email"], fields["list_id"],
                fields["source"], fields["event_kind"], fields["keyword"], shadow, fields["note"])
    return _public_rule(row)


async def delete_rule(conn: asyncpg.Connection, rule_id: int) -> bool:
    async with conn.transaction():
        row = await conn.fetchrow(
            "UPDATE attention_rules SET active=false, updated_at=now() WHERE id=$1 RETURNING id", int(rule_id))
    return row is not None


def _as_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _usable(rule: dict[str, Any], now: datetime) -> bool:
    if not rule.get("active", True):
        return False
    exp = _as_dt(rule.get("expires_at"))
    return exp is None or exp > now


def _kw_match(keyword: str, blob: str) -> bool:
    parts = [p.strip().lower() for p in (keyword or "").split("|") if p.strip()]
    if not parts:
        return True
    hay = (blob or "").lower()
    return any(p in hay for p in parts)


def _domain_ok(rule_domain: str, domain: str, sender: str) -> bool:
    rd = (rule_domain or "").strip().lower()
    if not rd:
        return True
    d = (domain or "").strip().lower()
    s = (sender or "").strip().lower()
    return d == rd or d.endswith("." + rd) or s.endswith("@" + rd) or ("@" + rd) in s


def _eq_ok(rule_value: str, actual: str) -> bool:
    rv = (rule_value or "").strip().lower()
    if not rv:
        return True
    return (actual or "").strip().lower() == rv


def _contains_ok(rule_value: str, actual: str) -> bool:
    rv = (rule_value or "").strip().lower()
    if not rv:
        return True
    return rv in (actual or "").strip().lower()


def _scope_ok(rule: dict[str, Any], scopes: set[str]) -> bool:
    scope = (rule.get("scope") or "all").strip() or "all"
    return scope == "all" or scope in scopes


def _matches(rule: dict[str, Any], *, sender: str, domain: str, list_id: str, source: str, event_kind: str, blob: str) -> bool:
    return (
        _domain_ok(str(rule.get("sender_domain") or ""), domain, sender)
        and _contains_ok(str(rule.get("sender_email") or ""), sender)
        and _contains_ok(str(rule.get("list_id") or ""), list_id)
        and _eq_ok(str(rule.get("source") or ""), source)
        and _eq_ok(str(rule.get("event_kind") or ""), event_kind)
        and _kw_match(str(rule.get("keyword") or ""), blob)
    )


def _collect(rules: list[dict[str, Any]], scopes: set[str], **kwargs: str) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    return [r for r in rules if _usable(r, now) and _scope_ok(r, scopes) and _matches(r, **kwargs)]


def _pick(matches: list[dict[str, Any]]) -> tuple[str, dict | None]:
    allows = [r for r in matches if r.get("kind") == "allow"]
    if allows:
        return "allow", allows[0]
    mutes = [r for r in matches if r.get("kind") == "mute"]
    real = [r for r in mutes if not r.get("shadow")]
    if real:
        return "mute", real[0]
    if mutes:
        return "normal", mutes[0]
    quiets = [r for r in matches if r.get("kind") == "quiet"]
    if quiets:
        return "quiet", quiets[0]
    return "normal", None


_EVENT_FLOOR_RE = re.compile(r"(?:^|[\s:._-])(bill|charge|deadline|payment|deliverable|butler)(?:$|[\s:._-])", re.I)


def evaluate_mail(
    rules: list[dict[str, Any]], *, sender: str, domain: str, list_id: str, subject: str, summary: str,
    kind: str, due: date | None, known_person: bool = False,
) -> tuple[str, dict | None]:
    del due
    blob = f"{subject}\n{summary}"
    matches = _collect(rules, {"mail"}, sender=sender, domain=domain, list_id=list_id, source="", event_kind="", blob=blob)
    allow = next((r for r in matches if r.get("kind") == "allow"), None)
    if allow is not None:
        return "allow", allow
    real_mute = next((r for r in matches if r.get("kind") == "mute" and not r.get("shadow")), None)
    if real_mute is not None:
        return "mute", real_mute
    floor = known_person or kind in ("bill", "deadline", "school")
    if floor:
        return "allow", None
    return _pick(matches)


def evaluate_event(rules: list[dict[str, Any]], *, source: str, kind: str, title: str, urgency: str) -> tuple[str, dict | None]:
    matches = _collect(
        rules, {"event", "push"}, sender="", domain="", list_id="", source=source, event_kind=kind,
        blob=f"{title}\n{urgency}",
    )
    allow = next((r for r in matches if r.get("kind") == "allow"), None)
    if allow is not None:
        return "allow", allow
    real_mute = next((r for r in matches if r.get("kind") == "mute" and not r.get("shadow")), None)
    if real_mute is not None:
        return "mute", real_mute
    if source == "hakoniwa" or _EVENT_FLOOR_RE.search(f"{source} {kind}"):
        return "allow", None
    return _pick(matches)


async def record_first_hit_and_pop_notice(conn: asyncpg.Connection, rule_id: int | None) -> dict | None:
    if not rule_id:
        return None
    async with conn.transaction():
        row = await conn.fetchrow(
            """UPDATE attention_rules
               SET first_hit_at = coalesce(first_hit_at, now()), first_hit_notified = true, updated_at = now()
               WHERE id=$1 AND active AND NOT shadow AND kind IN ('mute', 'quiet') AND NOT first_hit_notified
               RETURNING id, note, rule_key""",
            int(rule_id))
    if row is None:
        return None
    note = (row["note"] or row["rule_key"] or "").strip()
    return {"rule_id": int(row["id"]), "note": note or row["rule_key"]}


async def stash_first_notice(conn: asyncpg.Connection, notice: dict | None) -> None:
    if not notice:
        return
    async with conn.transaction():
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'attention')
               ON CONFLICT (key) DO NOTHING""",
            NOTICE_KEY, json.dumps(notice, ensure_ascii=False))


async def take_first_muted_notice(conn: asyncpg.Connection) -> dict | None:
    from . import viewer
    if not viewer.writes_allowed():   # 这条提示取一次就删，只读旁观不能替本人取走
        return None
    async with conn.transaction():
        raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1 FOR UPDATE", NOTICE_KEY)
        if not raw:
            return None
        await conn.execute("DELETE FROM settings WHERE key=$1", NOTICE_KEY)
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _in_days(value: Any, today: date) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, date) and not isinstance(value, datetime):
        return (value - today).days
    try:
        return (date.fromisoformat(str(value)[:10]) - today).days
    except ValueError:
        return None


def _open_text(sealer: Sealer, raw: str) -> str:
    try:
        return sealer.open(raw) if raw else ""
    except Exception:  # noqa: BLE001 — 坏密文不该让今天页打不开
        return raw or ""


def _parse_dt(value: Any) -> datetime | None:
    return _as_dt(value)


def _agenda_conflict(agenda: list[dict[str, Any]]) -> dict[str, Any] | None:
    spans = []
    for item in agenda or []:
        start, end = _parse_dt(item.get("start_at")), _parse_dt(item.get("end_at"))
        if start and end and end > start:
            spans.append((start, end, item))
    spans.sort(key=lambda x: (x[0], str(x[2].get("id") or "")))
    for i, (s1, e1, a) in enumerate(spans):
        for s2, e2, b in spans[i + 1:]:
            if s2 >= e1:
                break
            if s1 < e2 and s2 < e1:
                left = a.get("summary") or "日程"
                right = b.get("summary") or "另一件"
                return {
                    "kind": "calendar_conflict", "tier": 0, "in_days": 0, "urgent": True, "hot": True,
                    "badge": "冲突", "title": "两件日程撞在一起", "sub": f"{left} · {right}",
                    "id": a.get("id"), "ref": f"agenda:{a.get('id')}:{b.get('id')}",
                    "order_ref": "", "thread_id": "",
                }
    return None


async def build_attention_top3(
    conn: asyncpg.Connection, sealer: Sealer, today_data: dict[str, Any], today: date,
) -> list[dict[str, Any]]:
    """服务器算好的三件最该看的事。开发交付单最多占一格；同一订单号或同一邮件线程只留优先级最高的那条。"""
    from .mail import extract_order_ref
    cands: list[dict[str, Any]] = []
    conflict = _agenda_conflict(list(today_data.get("agenda") or []))
    if conflict:
        cands.append(conflict)

    for card in today_data.get("cards") or []:
        if (card.get("state") or "open") != "open":
            continue
        kind = "ask" if card.get("kind") in ("ask", "inquire") else "card"
        cands.append({
            "kind": kind, "tier": 2, "in_days": None, "badge": "要回",
            "title": str(card.get("title") or "有一件要你看"), "sub": str(card.get("text") or "")[:80],
            "id": card.get("id"), "ref": f"card:{card.get('id')}", "order_ref": "", "thread_id": "",
        })

    for prom in today_data.get("promises") or []:
        if prom.get("done") or (prom.get("direction") and prom.get("direction") != "我答应的"):
            continue
        left = _in_days(prom.get("in_days") if prom.get("in_days") is not None else prom.get("due"), today)
        tier = 0 if left is not None and left <= 1 else 2
        cands.append({
            "kind": "promise", "tier": tier, "in_days": left, "badge": "截止" if tier == 0 else "要回",
            "title": str(prom.get("what") or "我答应的事"), "sub": str(prom.get("person") or ""),
            "id": prom.get("id"), "ref": f"promise:{prom.get('id')}", "order_ref": "", "thread_id": "",
        })

    for bill in today_data.get("soon") or []:
        left = _in_days(bill.get("days_left"), today)
        if left is None or left > 7:
            continue
        tier = 0 if left <= 1 else 1
        name = str(bill.get("name") or "快续费")
        cands.append({
            "kind": "bill", "tier": tier, "in_days": left, "badge": "截止" if tier == 0 else "账单",
            "title": name, "sub": str(bill.get("plan") or bill.get("renews_on") or ""),
            "id": bill.get("name"), "ref": f"soon:{name}", "order_ref": "", "thread_id": "",
        })

    todos = list((today_data.get("mail") or {}).get("todo") or [])
    ids = [str(t.get("id")) for t in todos if t.get("id")]
    refs: dict[str, asyncpg.Record] = {}
    if ids:
        for row in await conn.fetch(
            """SELECT i.message_id, i.order_ref, coalesce(m.thread_id, '') AS thread_id
               FROM mail_info i LEFT JOIN mail_messages m ON m.id = i.message_id
               WHERE i.message_id = ANY($1::text[])""",
            ids,
        ):
            refs[row["message_id"]] = row
    for todo in todos:
        if (todo.get("action_kind") or "") == "none":
            continue
        extra = refs.get(str(todo.get("id") or ""))
        order_ref = str(todo.get("order_ref") or (extra["order_ref"] if extra else "") or "")
        thread_id = str(todo.get("thread_id") or (extra["thread_id"] if extra else "") or "")
        left = _in_days(todo.get("in_days") if todo.get("in_days") is not None else todo.get("due"), today)
        if left is not None and left <= 1:
            tier, kind, badge = 0, "deadline", "截止"
        else:
            tier, kind, badge = 2, "mail", "要回"
        cands.append({
            "kind": kind, "tier": tier, "in_days": left, "badge": badge,
            "title": str(todo.get("action") or todo.get("summary") or "有封信等你"),
            "sub": str(todo.get("summary") or todo.get("from") or "")[:80],
            "id": todo.get("id"), "ref": order_ref or thread_id or f"mail:{todo.get('id')}",
            "order_ref": order_ref, "thread_id": thread_id,
        })

    for draft in await conn.fetch("SELECT id, subject, thread_id FROM mail_outbox WHERE status='pending' ORDER BY id LIMIT 20"):
        cands.append({
            "kind": "draft", "tier": 2, "in_days": None, "badge": "要回",
            "title": _open_text(sealer, draft["subject"]) or "有一封信等你点发送",
            "sub": "还在发件箱里", "id": draft["id"], "ref": f"draft:{draft['id']}",
            "order_ref": "", "thread_id": draft["thread_id"] or "",
        })

    for item in await conn.fetch(
        """SELECT id, key, kind, title, due FROM butler_items
           WHERE status='open' AND mode='suggested' ORDER BY due NULLS LAST, id LIMIT 40"""
    ):
        title = _open_text(sealer, item["title"])
        left = _in_days(item["due"], today)
        key = item["key"] or ""
        blob = f"{key} {title}"
        if key.startswith(("renew:", "charge-big:")):
            tier, kind, badge = (0, "deadline", "截止") if left is not None and left <= 1 else (1, "bill", "账单")
        elif item["kind"] == "决断":
            tier, kind, badge = (0, "decision", "截止") if left is not None and left <= 1 else (2, "decision", "要回")
        elif item["kind"] == "叩问":
            tier, kind, badge = 2, "say", "要回"
        elif left is not None and left <= 1:
            tier, kind, badge = 0, "deadline", "截止"
        else:
            tier, kind, badge = 2, "decision", "要回"
        cands.append({
            "kind": kind, "tier": tier, "in_days": left, "badge": badge, "title": title or "有一件要你定",
            "sub": f"截止 {item['due'].isoformat()}" if item["due"] else "", "id": item["id"], "ref": key or f"item:{item['id']}",
            "order_ref": extract_order_ref(blob), "thread_id": "",
        })

    for dev in await conn.fetch(
        """SELECT id, project, title, state FROM dev_deliverables
           WHERE state = ANY($1::text[]) ORDER BY updated_at DESC, id DESC LIMIT 20""",
        list(_DEV_STATES),
    ):
        cands.append({
            "kind": "dev", "tier": 3, "in_days": None, "badge": "待合并",
            "title": dev["title"] or dev["project"] or "有一份改动等你看",
            "sub": f"{dev['project']} · {dev['state']}", "id": dev["id"], "ref": f"dev:{dev['id']}",
            "order_ref": "", "thread_id": "",
        })

    cands.sort(key=lambda c: (c["tier"], c["in_days"] if isinstance(c.get("in_days"), int) else 99, str(c["kind"]), str(c.get("id"))))
    seen_order: set[str] = set()
    seen_thread: set[str] = set()
    dev_n = 0
    picked: list[dict[str, Any]] = []
    for cand in cands:
        order_ref = (cand.get("order_ref") or "").strip()
        thread_id = (cand.get("thread_id") or "").strip()
        if order_ref and order_ref in seen_order:
            continue
        if thread_id and thread_id in seen_thread:
            continue
        if cand["kind"] == "dev":
            if dev_n >= 1:
                continue
            dev_n += 1
        if order_ref:
            seen_order.add(order_ref)
        if thread_id:
            seen_thread.add(thread_id)
        tier = cand["tier"]
        left = cand.get("in_days")
        picked.append({
            "kind": cand["kind"],
            "rank": len(picked) + 1,
            "urgent": tier <= 1,
            "hot": tier == 0 or (tier == 1 and isinstance(left, int) and left <= 1),
            "badge": cand["badge"],
            "title": str(cand["title"])[:80],
            "sub": str(cand.get("sub") or "")[:80],
            "id": cand.get("id"),
            "ref": cand.get("ref") or "",
        })
        if len(picked) >= 3:
            break
    return picked
