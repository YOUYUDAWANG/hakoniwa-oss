"""助手挂念（concerns）存取与 agent_host_15 双端容灾状态（Wave I 极简化）。

旧版 cloud_server 心跳 v1 调度器（salience / glance / think / seed / run_loop）已随双脑合一退役；
本模块仅保留：
- 挂念表（concerns）的增删改查、暂停/恢复、用户标记（pin/mute/clear/correct）与 pursuing 视图；
- agent_host_15 主脑健康检测（wsl_status）与离线零幻觉保底早报（ensure_fallback_morning_brief）。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any

import asyncpg

from .seal import Sealer

log = logging.getLogger("hakoniwa.heart")

MAX_OPEN = 50
MAX_OPEN_SELF = 80
MAX_OPEN_WITH_USER = 120
THINK_AT = 3.0
LOG_KEEP = 20

ENABLED_KEY = "heart.enabled"
FALLBACK_OCI_KEY = "heart.fallback_oci"
WSL_STALE_WINDOW = timedelta(hours=18)
WSL_UNCLAIMED_WINDOW = timedelta(minutes=30)
WSL_UNCLAIMED_THRESHOLD = 2

START_WEIGHT = {"user": 4.0, "next": 3.0, "portrait": 2.0, "item": 2.0, "inventory": 1.5, "self": 2.0, "life": 2.2, "mail": 2.5}
ORIGIN_CAP = {"next": 4, "portrait": 4, "tension": 3, "item": 2, "inventory": 2, "life": 4, "mail": 3}
ORIGIN_LABEL = {
    "portrait": "她对你的理解",
    "next": "年轮里等你的事",
    "tension": "几件事对不上",
    "item": "你还没回的事",
    "inventory": "机器清单里的异常",
    "user": "你让她留意的",
    "self": "她自己注意到的",
    "life": "生活感知里的信号",
    "mail": "邮件待办",
}


class HeartError(Exception):
    pass


async def _get(conn: asyncpg.Connection, key: str) -> str:
    return await conn.fetchval("SELECT value FROM settings WHERE key=$1", key) or ""


async def _set(conn: asyncpg.Connection, key: str, value: str, who: str = "heart") -> None:
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        key, value, who,
    )


async def enabled(conn: asyncpg.Connection) -> bool:
    return await _get(conn, ENABLED_KEY) == "true"


async def set_enabled(conn: asyncpg.Connection, on: bool, who: str) -> None:
    await _set(conn, ENABLED_KEY, "true" if on else "false", who)


async def fallback_oci_enabled(conn: asyncpg.Connection) -> bool:
    return await _get(conn, FALLBACK_OCI_KEY) == "true"


async def set_fallback_oci(conn: asyncpg.Connection, on: bool, who: str = "owner") -> None:
    await _set(conn, FALLBACK_OCI_KEY, "true" if on else "false", who)


async def wsl_status(
    conn: asyncpg.Connection,
    now: datetime,
    *,
    stale_window: timedelta = WSL_STALE_WINDOW,
) -> dict[str, Any]:
    """检查 agent_host_15 助手书房主脑在线健康度与 cloud_server 容灾门禁状态（默认关闭，遵守单主脑原则）。"""
    explicit = await fallback_oci_enabled(conn)
    t_home = await conn.fetchval("SELECT max(received_at) FROM events WHERE source='nijika-home'")
    t_inbox = await conn.fetchval("SELECT max(routed_at) FROM events WHERE source='hakoniwa-reply' AND routed_to='nijika_inbox' AND note='done'")
    t_run = await conn.fetchval("SELECT max(coalesce(finished_at, started_at)) FROM butler_runs WHERE model='hermes-nijika' AND status='done'")
    candidates = [t for t in (t_home, t_inbox, t_run) if t is not None]
    last_wsl_at = max(candidates) if candidates else None
    pending_unclaimed = int(
        await conn.fetchval(
            "SELECT count(*) FROM events WHERE source='hakoniwa-reply' AND routed_to='nijika_inbox' AND note='pending' AND received_at <= $1",
            now - WSL_UNCLAIMED_WINDOW,
        )
    )
    stale = bool(
        (last_wsl_at is not None and (now - last_wsl_at) > stale_window)
        or pending_unclaimed >= WSL_UNCLAIMED_THRESHOLD
    )
    active = explicit or stale
    reason = "explicit_flag" if explicit else ("wsl_unreachable" if stale else "standby")
    return {
        "explicit": explicit,
        "stale": stale,
        "active": active,
        "reason": reason,
        "last_wsl_at": last_wsl_at.isoformat() if last_wsl_at else None,
        "pending_unclaimed": pending_unclaimed,
    }


async def ensure_fallback_morning_brief(
    conn: asyncpg.Connection,
    sealer: Sealer,
    on_date: date,
    now: datetime,
) -> dict[str, Any]:
    """当且仅当 heart.fallback_oci 显式开启或 agent_host_15 连续失联超阈值时，生成零幻觉最小事实保底早报。"""
    st = await wsl_status(conn, now)
    if not st["active"]:
        return {"created": False, "reason": "fallback_inactive", **st}
    existing = await conn.fetchval("SELECT id FROM briefs WHERE kind='早报' AND on_date=$1 LIMIT 1", on_date)
    if existing is not None:
        return {"created": False, "reason": "already_exists", "brief_id": int(existing), **st}

    open_rows = await conn.fetch(
        "SELECT id, title FROM butler_items WHERE status='open' AND mode='suggested' ORDER BY created_at DESC, id DESC LIMIT 5"
    )
    active_goals = int(await conn.fetchval("SELECT count(*) FROM goals WHERE status='进行中'"))
    lines = ["助手书房（agent_host_15 主脑）当前暂未连线，由箱庭容灾保底门禁提供今日已核实事项摘要（未调用模型、不做任何推测）："]
    waiting_payload: list[dict[str, Any]] = []
    if open_rows:
        lines.append(f"- 当前有 {len(open_rows)} 件事等你拍板：")
        for r in open_rows[:3]:
            t_plain = sealer.open(r["title"]).strip()
            lines.append(f"  · {t_plain}")
            waiting_payload.append({"item_id": r["id"], "title": t_plain[:40], "did": "容灾保底读取已存待办", "ask": "在箱庭查看并拍板", "kind": "decide"})
    else:
        lines.append("- 当前没有挂着等你的紧急定事卡。")
    lines.append(f"- 进行中的长期目标共 {active_goals} 项。")
    title = f"{on_date.month}月{on_date.day}日 保底早报（书房暂未连线）"
    body = "\n".join(lines)
    bid = await conn.fetchval(
        "INSERT INTO briefs(kind, on_date, title, body, waiting) VALUES ('早报', $1, $2, $3, $4::jsonb) RETURNING id",
        on_date, sealer.seal(title), sealer.seal(body), json.dumps(waiting_payload, ensure_ascii=False),
    )
    return {"created": True, "brief_id": int(bid), "title": title, "body": body, **st}


def _log_add(sealer: Sealer, sealed: str, kind: str, text: str, now: datetime) -> str:
    try:
        entries = json.loads(sealer.open(sealed)) if sealed else []
    except ValueError:
        entries = []
    entries.append({"at": now.isoformat(timespec="minutes"), "kind": kind, "text": text[:600]})
    return sealer.seal(json.dumps(entries[-LOG_KEEP:], ensure_ascii=False))


def _open(sealer: Sealer, r: asyncpg.Record) -> dict[str, Any]:
    try:
        entries = json.loads(sealer.open(r["log"])) if r["log"] else []
    except ValueError:
        entries = []
    return {
        "id": r["id"], "key": r["key"], "origin": r["origin"],
        "origin_label": ORIGIN_LABEL.get(r["origin"], r["origin"]),
        "title": sealer.open(r["title"]), "why": sealer.open(r["why"]) if r["why"] else "",
        "view": sealer.open(r["view"]) if r["view"] else "",
        "confidence": r["confidence"], "question": sealer.open(r["question"]) if r["question"] else "",
        "log": entries, "to_say": sealer.open(r["to_say"]) if r["to_say"] else "",
        "weight": round(float(r["weight"]), 2), "status": r["status"],
        "waiting_for": sealer.open(r["waiting_for"]) if r["waiting_for"] else "",
        "watch_kind": r.get("watch_kind", ""),
        "watch_anchor": sealer.open(r["watch_anchor"]) if r.get("watch_anchor") else "",
        "next_look": r["next_look"].isoformat() if r["next_look"] else None,
        "user_mark": r["user_mark"], "correction": sealer.open(r["correction"]) if r["correction"] else "",
        "thoughts": r["thoughts"],
        "last_thought_at": r["last_thought_at"].isoformat() if r["last_thought_at"] else None,
        "created_at": r["created_at"].isoformat(), "updated_at": r["updated_at"].isoformat(),
    }


async def listing(conn: asyncpg.Connection, sealer: Sealer, statuses: tuple[str, ...] = ("open", "waiting")) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT * FROM concerns WHERE status = ANY($1::text[]) AND NOT goal_on_hold(key) ORDER BY (user_mark='pin') DESC, weight DESC, id",
        list(statuses),
    )
    return [_open(sealer, r) for r in rows]


async def add(conn: asyncpg.Connection, sealer: Sealer, origin: str, key: str, title: str, why: str = "", weight: float | None = None) -> int | None:
    title = " ".join((title or "").split())[:200]
    if not title:
        raise HeartError("要写清是什么事")
    if await conn.fetchval("SELECT 1 FROM concerns WHERE key=$1", key):
        return None
    n = await conn.fetchval("SELECT count(*) FROM concerns WHERE status IN ('open', 'waiting')")
    cap = MAX_OPEN_WITH_USER if origin == "user" else (MAX_OPEN_SELF if origin == "self" else MAX_OPEN)
    if n >= cap:
        if origin == "user":
            raise HeartError(f"她心里已经挂着 {n} 件事了，先让她放下几件再加")
        return None
    w = weight if weight is not None else START_WEIGHT.get(origin, 1.0)
    return await conn.fetchval(
        "INSERT INTO concerns(key, origin, title, why, weight) VALUES ($1, $2, $3, $4, $5) ON CONFLICT (key) DO NOTHING RETURNING id",
        key, origin, sealer.seal(title), sealer.seal((why or "").strip()[:1500]), w,
    )


async def user_mark(conn: asyncpg.Connection, sealer: Sealer, concern_id: int, mark: str, text: str, now: datetime) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT * FROM concerns WHERE id=$1", concern_id)
    if r is None:
        raise HeartError("没有这条心事")
    if mark == "pin":
        await conn.execute("""UPDATE concerns SET user_mark='pin', status='open', weight=greatest(weight, $2),
                           next_look=CASE WHEN watch_kind<>'' THEN next_look END, updated_at=now() WHERE id=$1""", concern_id, THINK_AT + 1)
    elif mark == "mute":
        await conn.execute("UPDATE concerns SET user_mark='mute', status='dropped', log=$2, updated_at=now() WHERE id=$1",
                           concern_id, _log_add(sealer, r["log"], "user", "需求说明别管这个", now))
    elif mark == "clear":
        await conn.execute("UPDATE concerns SET user_mark='', status=CASE WHEN status='dropped' THEN 'open' ELSE status END, updated_at=now() WHERE id=$1", concern_id)
    elif mark == "correct":
        text = (text or "").strip()
        if not text or len(text) > 600:
            raise HeartError("写清她哪里想错了，不超过 600 字")
        await conn.execute(
            """UPDATE concerns SET correction=$2, log=$3, weight=greatest(weight, $4), next_look=CASE WHEN watch_kind<>'' THEN next_look END,
                 status=CASE WHEN status IN ('dropped', 'closed') THEN status ELSE 'open' END, updated_at=now() WHERE id=$1""",
            concern_id, sealer.seal(text), _log_add(sealer, r["log"], "user", f"用户纠正：{text}", now), THINK_AT + 1,
        )
    else:
        raise HeartError("mark 只能是 pin、mute、clear 或 correct")
    return _open(sealer, await conn.fetchrow("SELECT * FROM concerns WHERE id=$1", concern_id))


async def set_paused(conn: asyncpg.Connection, sealer: Sealer, concern_id: int | None, key: str, paused: bool, now: datetime, note: str = "") -> dict[str, Any]:
    if concern_id is not None:
        r = await conn.fetchrow("SELECT * FROM concerns WHERE id=$1 FOR UPDATE", int(concern_id))
    elif key.strip():
        r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1 FOR UPDATE", key.strip()[:120])
    else:
        raise HeartError("要指定 concern_id 或 key")
    if r is None:
        raise HeartError("没有这条心事")
    if paused:
        if r["status"] == "paused":
            return _open(sealer, r)
        updated = await conn.fetchrow(
            "UPDATE concerns SET status='paused', log=$2, updated_at=now() WHERE id=$1 RETURNING *",
            int(r["id"]), _log_add(sealer, r["log"], "user", note.strip() or "用户暂停这条关注", now),
        )
    else:
        if r["status"] != "paused":
            return _open(sealer, r)
        updated = await conn.fetchrow(
            """UPDATE concerns SET status='open', log=$2, next_look=CASE WHEN watch_kind<>'' THEN next_look END,
               updated_at=now() WHERE id=$1 RETURNING *""",
            int(r["id"]), _log_add(sealer, r["log"], "user", note.strip() or "用户恢复这条关注", now),
        )
    return _open(sealer, updated)


async def is_concern_paused(conn: asyncpg.Connection, concern_key: str) -> bool:
    key = (concern_key or "").strip()
    if not key:
        return False
    return await conn.fetchval("SELECT goal_on_hold($1) OR EXISTS(SELECT 1 FROM concerns WHERE key=$1 AND status='paused')", key[:120])


async def pursuing(conn: asyncpg.Connection, sealer: Sealer, *, limit: int = 12) -> list[dict[str, Any]]:
    rows = await listing(conn, sealer, ("open", "waiting"))
    out: list[dict[str, Any]] = []
    for c in rows[: max(1, min(limit, 20))]:
        item = {
            "id": c["id"], "key": c["key"], "title": c["title"], "status": c["status"],
            "origin": c["origin"], "view": (c.get("view") or "")[:240],
            "waiting_for": c.get("waiting_for") or "", "next_look": c.get("next_look"),
            "weight": c.get("weight"), "question": (c.get("question") or "")[:160],
        }
        linked = await conn.fetch(
            """SELECT id, status, exec, title FROM butler_items
               WHERE concern_key=$1 AND status IN ('accepted', 'running', 'open', 'later')
               ORDER BY id DESC LIMIT 4""",
            c["key"],
        )
        item["linked_items"] = [
            {
                "id": int(r["id"]),
                "status": r["status"],
                "state": (r["exec"] or {}).get("state") if isinstance(r["exec"], dict) else None,
                "title": sealer.open(r["title"]) if r["title"] else "",
            }
            for r in linked
        ]
        out.append(item)
    return out


async def overview(conn: asyncpg.Connection, sealer: Sealer, now: datetime) -> dict[str, Any]:
    return {
        "enabled": await enabled(conn),
        "mode": "single_brain",
        "fallback_oci": await wsl_status(conn, now),
        "limits": {"open": MAX_OPEN},
        "concerns": await listing(conn, sealer),
        "settled": (await listing(conn, sealer, ("closed", "dropped")))[:12],
    }
