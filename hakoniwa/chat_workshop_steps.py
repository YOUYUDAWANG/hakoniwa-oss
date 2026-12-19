"""Chat presentation of a workshop call and its separate native launch evidence.

A bridge call can have returned normally even when a launch failed. Calls and
launches have different identities (including retries). Never zip them by order.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter

from . import agent_ui, workshop_relay
from .seal import SealError

_TOOL = re.compile(r"(?:(?:mcp__(?:alife|hakoniwa)__|mcp_(?:alife|hakoniwa)_))?(?:hakoniwa_|alife_)?nijika_t3")
log = logging.getLogger(__name__)


def is_workshop(entry):
    return isinstance(entry, dict) and bool(_TOOL.fullmatch(str(entry.get("name") or "")))


def unbound_action(entry):
    # Read-only overview/search/read have no action reference. An unbound
    # navigation hint, inferred from arguments, is NOT proof of a launch.
    ref = agent_ui.validated_reference(entry.get("ui")) if is_workshop(entry) else None
    return bool(ref and ref.get("page") == "workshop" and not ref.get("thread_id"))


def _launches(starts, sealer, thread_id):
    counts = Counter()
    target_ref = None
    if not isinstance(starts, dict):
        return {}
    for key, item in starts.items():
        if not key or not isinstance(item, dict) or item.get("outcome") == "cancelled":
            continue
        try:
            target = json.loads(sealer.open(item["watch"]))
        except (KeyError, ValueError, TypeError, SealError):
            continue
        if not isinstance(target, dict) or target.get("origin") != "chat" or target.get("tell_thread") != thread_id:
            continue
        # A later bound thread supersedes an old failed flag on this exact launch.
        if item.get("thread_id") and item.get("environment"):
            counts["bound"] += 1
            env, tid = item["environment"], item["thread_id"]
            if isinstance(env, str) and isinstance(tid, str):
                target_ref = agent_ui.validated_reference(
                    {"kind": "page", "page": "workshop", "env_id": env, "thread_id": tid})
        elif not (item.get("thread_id") or item.get("registered") or item.get("observed")):
            counts["failed" if item.get("outcome") == "failed" else "unknown"] += 1
    out = {"workshop_launches": dict(counts)} if counts else {}
    if counts["bound"] == 1 and target_ref and target_ref.get("thread_id") and target_ref.get("env_id"):
        out["workshop_target"] = target_ref
    return out


async def for_turn(pool, sealer, thread_id, message_id, run):
    """One terminal read only, never a per-frame query. No launch, lookup by title or external call."""
    if not run.get("id") or not message_id or run.get("status") == "cancelled" or not any(
        is_workshop(e) for e in run.get("tool_log") or []
    ):
        return run
    try:
        rows = await pool.fetch("SELECT o.timing->'t3_starts' AS starts " + workshop_relay.OWNER_DISPATCH_SQL + """
            AND o.run_id=$2 AND u.id=$3 AND u.status='done' AND u.author=''
            AND o.timing ? 't3_starts' LIMIT 2""", thread_id, run["id"], message_id)
        projection = _launches(rows[0]["starts"], sealer, thread_id) if len(rows) == 1 else {}
    except Exception:  # noqa: BLE001 — unavailable receipts must not lose the original reply
        log.warning("workshop launch receipt unavailable for chat turn", exc_info=True)
        return run
    return {**run, **projection} if projection else run


def receipt(run):
    """Only say what was known at reply time. A new thread is not finished work."""
    counts = run.get("workshop_launches") or {}
    words = []
    failed = sum(e.get("ok") is False for e in run.get("tool_log") or [] if is_workshop(e))
    if n := counts.get("failed"):
        words.append(f"工坊启动失败 {n} 次")
    elif failed:
        words.append(f"工坊有 {failed} 步没办成")
    if n := counts.get("unknown"):
        words.append(f"工坊有 {n} 次启动待核实")
    if n := counts.get("bound"):
        words.append(f"工坊已建 {n} 个会话")
    if not words and run.get("status") != "cancelled" and any(unbound_action(e) for e in run.get("tool_log") or []):
        words.append("工坊结果未确认")
    return " · ".join(words), bool(failed or counts.get("failed"))


def resolve_link(run, entry, ref):
    if ref and ref.get("page") == "workshop" and not ref.get("thread_id") and is_workshop(entry):
        return run.get("workshop_target")  # only the single verified owner-bound destination
    return ref


def project_summary(run, tools, limit):
    line, failed = receipt(run)
    if tools and line:
        counts = run.get("workshop_launches") or {}
        confirmed = bool(counts.get("bound") and not counts.get("unknown"))
        ok = False if failed else tools["ok"] if confirmed else None
        tools.update(workshop_receipt=line, label=line, ok=ok)
        # Show the native result even when all calls returned normally. It is
        # not an extra tool invocation, nor attributed to a guessed call index.
        if n := counts.get("failed"):
            step = {"label": f"工坊启动 {n} 次", "ok": False}
            tools["steps"] = [*tools["steps"][-(limit - 1):], step]
    return line
