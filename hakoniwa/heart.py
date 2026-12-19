"""虹夏挂念（concerns）存取与 WSL 双端容灾状态（Wave I 极简化）。

旧版 OCI 心跳 v1 调度器（salience / glance / think / seed / run_loop）已随双脑合一退役；
本模块仅保留：
- 挂念表（concerns）的增删改查、暂停/恢复、用户标记（pin/mute/clear/correct）与 pursuing 视图；
- WSL 主脑健康检测（wsl_status）与离线零幻觉保底早报（ensure_fallback_morning_brief）。
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable

import asyncpg

from . import confirm_cards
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
_BRIDGE_ONLINE_WINDOW_SEC = 25
_BRIDGE_ENABLED_KEY = "nijika.bridge_enabled"
_bridge_is_online_cb: Callable[[asyncpg.Connection], Awaitable[bool]] | None = None
_bridge_ever_connected_cb: Callable[[asyncpg.Connection], Awaitable[bool]] | None = None


def bind_bridge_status(
    is_online: Callable[[asyncpg.Connection], Awaitable[bool]],
    ever_connected: Callable[[asyncpg.Connection], Awaitable[bool]],
) -> None:
    """由上层（butler_http / server）注入 nijika_bridge 状态探针，遵循规范 10 避免下层反向导入路由层。"""
    global _bridge_is_online_cb, _bridge_ever_connected_cb
    _bridge_is_online_cb = is_online
    _bridge_ever_connected_cb = ever_connected


async def _default_bridge_is_online(conn: asyncpg.Connection) -> bool:
    return bool(
        await conn.fetchval(
            f"SELECT last_seen_at > 'epoch'::timestamptz AND last_seen_at >= now() - interval '{_BRIDGE_ONLINE_WINDOW_SEC} seconds' "
            "FROM nijika_bridge_state WHERE id = 1"
        )
    )


async def _default_bridge_ever_connected(conn: asyncpg.Connection) -> bool:
    if await conn.fetchval("SELECT last_seen_at > 'epoch'::timestamptz FROM nijika_bridge_state WHERE id = 1"):
        return True
    return (await _get(conn, _BRIDGE_ENABLED_KEY)) == "true"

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
    """检查 WSL 虹夏书房主脑在线健康度与 OCI 容灾门禁状态（统一认 nijika_bridge 唯一心跳真源）。"""
    del stale_window
    explicit = await fallback_oci_enabled(conn)
    probe_online = _bridge_is_online_cb or _default_bridge_is_online
    probe_ever = _bridge_ever_connected_cb or _default_bridge_ever_connected
    online = await probe_online(conn)
    ever = online or await probe_ever(conn)
    last_wsl_at = await conn.fetchval(
        "SELECT last_seen_at FROM nijika_bridge_state WHERE id = 1 AND last_seen_at > 'epoch'::timestamptz"
    )
    pending_unclaimed = int(
        await conn.fetchval(
            "SELECT count(*) FROM events WHERE source='hakoniwa-reply' AND routed_to='nijika_inbox' AND note='pending' AND received_at <= $1",
            now - WSL_UNCLAIMED_WINDOW,
        )
    )
    stale = bool((ever and not online) or pending_unclaimed >= WSL_UNCLAIMED_THRESHOLD)
    active = explicit or stale
    reason = "explicit_flag" if explicit else ("wsl_unreachable" if stale else "standby")
    return {
        "explicit": explicit,
        "online": online,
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
    """当且仅当 heart.fallback_oci 显式开启或 WSL 连续失联超阈值时，生成零幻觉最小事实保底早报。"""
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
    lines = ["虹夏书房（WSL 主脑）当前暂未连线，由箱庭容灾保底门禁提供今日已核实事项摘要（未调用模型、不做任何推测）："]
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


def _clip(val: Any, cap: int) -> str:
    s = str(val or "").strip()
    return s if len(s) <= cap else (s[: cap - 1].rstrip() + "…")


def compact_item(item: dict[str, Any]) -> dict[str, Any]:
    """list 默认紧凑视图：保留识别与决策关键字段，剥离全量历史 log 防止把对话上下文冲爆。"""
    logs = item.get("log") if isinstance(item.get("log"), list) else []
    out: dict[str, Any] = {
        "id": item["id"], "key": item["key"], "origin": item["origin"],
        "origin_label": item["origin_label"], "title": item["title"],
        "status": item["status"], "weight": item["weight"], "updated_at": item["updated_at"],
    }
    for field, cap in (("why", 180), ("view", 180), ("waiting_for", 240), ("to_say", 200), ("question", 180), ("correction", 180)):
        if val := _clip(item.get(field), cap):
            out[field] = val
    for field in ("watch_kind", "watch_anchor", "next_look", "user_mark", "confidence"):
        if val := item.get(field):
            out[field] = val
    if logs:
        last = logs[-1] if isinstance(logs[-1], dict) else {}
        out["log_count"] = len(logs)
        out["last_log"] = {"at": last.get("at", ""), "kind": last.get("kind", ""), "text": _clip(last.get("text"), 160)}
    return out


def _matches_query(item: dict[str, Any], q_low: str) -> bool:
    if any(q_low in str(item.get(f) or "").lower() for f in ("title", "key", "why", "view", "waiting_for", "watch_anchor", "to_say", "question", "correction")):
        return True
    return any(isinstance(e, dict) and q_low in str(e.get("text") or "").lower() for e in (item.get("log") or [])[-3:])


async def get_one(conn: asyncpg.Connection, sealer: Sealer, concern_id: int | None = None, key: str = "") -> dict[str, Any] | None:
    row = (
        await conn.fetchrow("SELECT * FROM concerns WHERE id = $1", int(concern_id))
        if concern_id is not None
        else (await conn.fetchrow("SELECT * FROM concerns WHERE key = $1", key.strip()[:120]) if key.strip() else None)
    )
    return _open(sealer, row) if row is not None else None


async def listing_view(
    conn: asyncpg.Connection,
    sealer: Sealer,
    statuses: tuple[str, ...],
    *,
    concern_id: int | None = None,
    key: str = "",
    query: str = "",
    limit: int = 20,
    detail: bool = False,
) -> dict[str, Any]:
    if concern_id is not None or key.strip():
        one = await get_one(conn, sealer, concern_id=concern_id, key=key)
        if one is None:
            return {"ok": True, "concerns": [], "total": 0, "shown": 0}
        return {"ok": True, "concerns": [one], "concern": one, "total": 1, "shown": 1}
    items = await listing(conn, sealer, statuses)
    q_low = (query or "").strip().lower()
    if q_low:
        items = [it for it in items if _matches_query(it, q_low)]
    total = len(items)
    sliced = items[: max(1, min(int(limit or 20), 50))]
    out_items = sliced if detail else [compact_item(it) for it in sliced]
    return {
        "ok": True, "concerns": out_items, "total": total, "shown": len(out_items),
        "how_to_read": "默认返回紧凑摘要（含最近一条动态）；查单条完整经过请用 op='get' 传 concern_id/key，或传 query 筛选。挂念只记真实承诺/未完跟进与明确委托盯事。",
    }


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


async def follow_up_writer(
    conn: asyncpg.Connection, concern_id: int, task_id: int | None, run_id: int | None,
) -> tuple[int | None, bool]:
    """Resolve the exact scheduled caller only while holding the concern row lock."""
    task_id = task_id if type(task_id) is int and task_id > 0 else None
    run_id = run_id if type(run_id) is int and run_id > 0 else None
    if not task_id and not run_id:
        return None, False
    row = await conn.fetchrow(
        """SELECT id, payload->>'follow_up_superseded' AS obsolete FROM nijika_inbox
           WHERE task_kind='scheduled_job' AND job='follow_up' AND sender='schedule'
             AND payload #>> '{context,concern_id}'=$1
             AND ($2::bigint IS NULL OR id=$2) AND ($3::bigint IS NULL OR run_id=$3)
           ORDER BY id DESC LIMIT 1""",
        str(concern_id), task_id, run_id,
    )
    return (int(row["id"]), row["obsolete"] == "true") if row else (None, False)


async def invalidate_follow_ups(conn: asyncpg.Connection, concern_id: int, *, except_task_id: int | None = None) -> None:
    """Retire older delivery rights without erasing already collected evidence."""
    await conn.execute(
        """WITH changed AS (
               UPDATE nijika_inbox
               SET payload=payload || '{"follow_up_superseded":true}'::jsonb,
                   bridge_status=CASE WHEN bridge_status='pending' THEN 'cancelled' ELSE bridge_status END,
                   replied_at=CASE WHEN bridge_status='pending' THEN now() ELSE replied_at END,
                   error=CASE WHEN bridge_status='pending' THEN '挂念已改期或停止' ELSE error END
               WHERE task_kind='scheduled_job' AND job='follow_up' AND sender='schedule'
                 AND payload #>> '{context,concern_id}'=$1
                 AND bridge_status IN ('pending','claimed','error')
                 AND payload->>'follow_up_superseded' IS DISTINCT FROM 'true'
                 AND ($2::bigint IS NULL OR id<>$2)
               RETURNING run_id, bridge_status
           )
           UPDATE butler_runs b SET status='cancelled', error='挂念已改期或停止', finished_at=now()
           FROM changed WHERE changed.bridge_status='cancelled' AND b.id=changed.run_id AND b.status='running'""",
        str(concern_id), except_task_id,
    )


async def user_mark(conn: asyncpg.Connection, sealer: Sealer, concern_id: int, mark: str, text: str, now: datetime) -> dict[str, Any]:
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM concerns WHERE id=$1 FOR UPDATE", concern_id)
        if r is None:
            raise HeartError("没有这条心事")
        if mark == "pin":
            await conn.execute("""UPDATE concerns SET user_mark='pin', status='open', weight=greatest(weight, $2),
                               next_look=CASE WHEN watch_kind<>'' THEN next_look END, updated_at=now() WHERE id=$1""", concern_id, THINK_AT + 1)
        elif mark == "mute":
            await conn.execute("UPDATE concerns SET user_mark='mute', status='dropped', log=$2, updated_at=now() WHERE id=$1",
                               concern_id, _log_add(sealer, r["log"], "user", "预期别管这个", now))
            await invalidate_follow_ups(conn, concern_id)
            await confirm_cards.withdraw_for_concern(conn, sealer, str(r["key"] or ""), "预期别管这条挂念", now.date())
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


async def set_paused(conn: asyncpg.Connection, sealer: Sealer, concern_id: int | None, key: str, paused: bool, now: datetime, note: str = "", *, follow_up_origin: tuple[int | None, int | None] = (None, None)) -> dict[str, Any]:
    if concern_id is not None:
        r = await conn.fetchrow("SELECT * FROM concerns WHERE id=$1 FOR UPDATE", int(concern_id))
    elif key.strip():
        r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1 FOR UPDATE", key.strip()[:120])
    else:
        raise HeartError("要指定 concern_id 或 key")
    if r is None:
        raise HeartError("没有这条心事")
    cid = int(r["id"])
    origin, obsolete = await follow_up_writer(conn, cid, *follow_up_origin)
    if obsolete:
        raise HeartError("这轮跟进已经被改期或停止，不能修改当前挂念")
    if paused:
        if r["status"] in ("closed", "dropped"):
            raise HeartError("这条挂念已结案或停止，无需再暂停")
        await invalidate_follow_ups(conn, cid, except_task_id=origin)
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
