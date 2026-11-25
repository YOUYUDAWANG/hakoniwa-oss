"""持续意图闭环（箱庭第四阶段 4C，2026-11-14）。

复用 concerns + butler_items + goals，不另造待办系统。
行动核验成功 ≠ 用户目标达成；只有 evidence_class=user_goal 才进入「可考虑放下」。
反复失败进入重评，不无限自动重试。尊重 paused / 用户拒绝。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import clock
from .seal import Sealer

STUCK_FAIL_THRESHOLD = 3
STUCK_LOOKBACK_DAYS = 14


def goal_progress_after_verify(*, outcome: str, evidence_class: str, concern_status: str) -> dict[str, str]:
    """根据核验结果给出意图层下一步（不自动结案目标）。"""
    if concern_status == "paused":
        return {
            "intent_status": "paused",
            "goal_progress": "blocked",
            "next": "关注已暂停，只记结果不推进",
            "ask_user": "0",
        }
    if outcome == "done":
        return {
            "intent_status": concern_status or "open",
            "goal_progress": "likely_achieved" if evidence_class == "user_goal" else "action_done",
            "next": "关联派活已核验完成，可由助手视情况决定是否收尾或推进下一步",
            "ask_user": "0",
        }
    if outcome == "failed":
        return {
            "intent_status": "open",
            "goal_progress": "blocked",
            "next": "行动失败：先核对真实状态，再决定重试/换方法/问用户",
            "ask_user": "0",
        }
    if outcome == "unclear":
        return {
            "intent_status": "open",
            "goal_progress": "unknown",
            "next": "证据不足，保持待核验，不可伪造成功",
            "ask_user": "0",
        }
    if outcome == "cancelled":
        return {
            "intent_status": "waiting",
            "goal_progress": "cancelled",
            "next": "已取消，确认是否改关注",
            "ask_user": "1",
        }
    return {
        "intent_status": concern_status or "open",
        "goal_progress": "unknown",
        "next": "继续观察",
        "ask_user": "0",
    }


def _concern_log_entries(sealer: Sealer, sealed: str) -> list[dict[str, Any]]:
    import json

    try:
        entries = json.loads(sealer.open(sealed)) if sealed else []
    except ValueError:
        return []
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


async def count_recent_verify_outcomes(
    conn: asyncpg.Connection,
    sealer: Sealer,
    concern_key: str,
    *,
    outcome: str = "failed",
    days: int = STUCK_LOOKBACK_DAYS,
) -> int:
    """统计挂念日志里近期同型核验结果次数（用于卡住重评）。"""
    key = (concern_key or "").strip()
    if not key:
        return 0
    r = await conn.fetchrow("SELECT log FROM concerns WHERE key=$1", key[:120])
    if r is None:
        return 0
    entries = _concern_log_entries(sealer, r["log"])
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    n = 0
    for e in entries:
        if e.get("kind") != "verify":
            continue
        text = str(e.get("text") or "")
        if f"核验 {outcome}" not in text and f"结果 {outcome}" not in text:
            continue
        at = e.get("at") or e.get("ts") or ""
        try:
            when = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        except ValueError:
            when = cutoff
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when >= cutoff:
            n += 1
    return n


async def mark_stuck_reassess(
    conn: asyncpg.Connection,
    sealer: Sealer,
    concern_key: str,
    *,
    now: datetime | None = None,
    fail_count: int | None = None,
) -> dict[str, Any] | None:
    """只记重评日志提示，不再强行把挂念锁死进 waiting + 6h 冷却。"""
    from . import heart

    key = (concern_key or "").strip()
    if not key:
        return None
    now = now or datetime.now(timezone.utc)
    fails = fail_count if fail_count is not None else await count_recent_verify_outcomes(conn, sealer, key)
    if fails < STUCK_FAIL_THRESHOLD:
        return None
    r = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1 FOR UPDATE", key[:120])
    if r is None or r["status"] == "paused":
        return None
    note = f"近 {STUCK_LOOKBACK_DAYS} 天核验失败 {fails} 次，建议重新评估目标或换方法"
    new_log = heart._log_add(sealer, r["log"], "reassess", note, now)  # noqa: SLF001
    updated = await conn.fetchrow(
        """UPDATE concerns SET log=$2, updated_at=now() WHERE id=$1 RETURNING *""",
        int(r["id"]),
        new_log,
    )
    return heart._open(sealer, updated)  # noqa: SLF001


async def snapshot_intent(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    concern_key: str = "",
    item_id: int | None = None,
    today=None,
) -> dict[str, Any]:
    """给 Hermes 的意图快照：目标/状态/下一步/阻碍/最近证据——集中呈现，避免刷卡。"""
    from . import heart
    from . import confirm_cards as butler_items

    ck = (concern_key or "").strip()
    item = None
    if item_id is not None:
        item = await butler_items.get(conn, sealer, int(item_id), today or clock.today())
        if item and not ck:
            ck = str(item.get("concern_key") or "")
    concern = None
    if ck:
        row = await conn.fetchrow("SELECT * FROM concerns WHERE key=$1", ck[:120])
        if row:
            concern = heart._open(sealer, row)  # noqa: SLF001
    verification = ((item or {}).get("action") or {}).get("verification") or {}
    progress = goal_progress_after_verify(
        outcome=str(verification.get("outcome") or ""),
        evidence_class=str(verification.get("evidence_class") or ""),
        concern_status="paused" if await heart.is_concern_paused(conn, ck) else str((concern or {}).get("status") or "open"),
    )
    fails = await count_recent_verify_outcomes(conn, sealer, ck) if ck else 0
    return {
        "concern_key": ck,
        "concern": {
            "title": (concern or {}).get("title"),
            "status": (concern or {}).get("status"),
            "waiting_for": (concern or {}).get("waiting_for"),
            "view": (concern or {}).get("view"),
        } if concern else None,
        "item_id": item_id,
        "item_state": ((item or {}).get("exec") or {}).get("state"),
        "verify_phase": ((item or {}).get("exec") or {}).get("verify_phase"),
        "effect_state": ((item or {}).get("exec") or {}).get("effect_state"),
        "last_verification": {
            "outcome": verification.get("outcome"),
            "evidence_class": verification.get("evidence_class"),
            "summary": verification.get("summary"),
        } if verification else None,
        "goal_progress": progress,
        "recent_fail_count": fails,
        "stuck": fails >= STUCK_FAIL_THRESHOLD,
        "note": "行动成功不等于目标达成；paused/拒绝须尊重；卡住则重评而非无限重试。",
    }
