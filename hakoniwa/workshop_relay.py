"""Resolve an owner → background → native launch without granting a new action."""
from __future__ import annotations

import json
from typing import Any

from . import dispatch_delivery


OWNER_DISPATCH_SQL = """
    FROM nijika_inbox o
    JOIN butler_runs r ON r.id=o.run_id AND r.id=o.origin_run_id
        AND r.origin_thread_id=o.origin_thread_id AND r.origin_message_id=o.origin_message_id
    JOIN chat_messages u ON u.id=o.origin_message_id AND u.thread_id=o.origin_thread_id AND u.role='user'
    WHERE o.origin_thread_id=$1 AND r.trigger='owner' AND r.persona_id='nijika'
      AND o.sender='owner' AND o.task_kind='user_chat' AND o.persona_id='nijika'
      AND o.bridge_status IN ('claimed','done') AND r.status<>'cancelled' AND NOT coalesce(r.cancel_requested,false)
      AND o.payload #>> '{context,wake,trusted_input}'='true'
      AND coalesce(o.payload #>> '{context,no_observe}','false') <> 'true'
      AND coalesce(o.payload #>> '{context,wake,no_observe}','false') <> 'true'
      AND NOT EXISTS (SELECT 1 FROM persona_cards p WHERE p.thread_id=$1)
"""


async def origins(conn, sealer, thread_id, relays):
    """Check the original turn and each actual handoff, including after a watch has retired."""
    ids = {n for r in relays if isinstance(r, dict) for n in (r.get("task"), r.get("edit_task"))
           if type(n) is int and 0 < n < 2**63}
    if not ids or not sealer:
        return {}
    rows = await conn.fetch("""
        WITH owners AS (SELECT o.id AS owner_id,o.run_id,o.origin_message_id,r.request_context,o.timing->'t3_amends' AS edits
    """ + OWNER_DISPATCH_SQL + """
            AND u.status='done' AND u.author='' AND o.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
            AND o.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
        )
        SELECT b.id,b.timing->'t3_starts' AS starts,r.*,b.bridge_status,
               b.bridge_status='done' AND NOT EXISTS (
                   SELECT 1 FROM her_reach_log l WHERE l.delivery_key=b.delivery_key
               ) AS only_relay
        FROM nijika_inbox b JOIN owners r ON r.run_id=b.origin_run_id AND r.origin_message_id=b.origin_message_id
        WHERE b.id=ANY($2::bigint[]) AND b.origin_thread_id=$1 AND b.run_id IS NULL
          AND b.persona_id='nijika' AND b.sender='subconscious' AND b.job='subconscious' AND b.task_kind='agent_note'
          AND b.bridge_status IN ('claimed','done') AND b.delivery_key<>'' AND b.payload->'context' @>
              jsonb_build_object('user_origin',true,'tell',true,'tell_thread',$1::bigint,'origin_run_id',r.run_id,
                                 'origin_message_id',r.origin_message_id,'delivery_key',b.delivery_key,
                                 'wake',jsonb_build_object('trusted_input',true))
          AND b.payload #>> '{context,no_observe}' IS DISTINCT FROM 'true'
          AND b.payload #>> '{context,wake,no_observe}' IS DISTINCT FROM 'true'
          AND b.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
          AND b.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
          AND b.payload #>> '{control,cancel_requested}' IS DISTINCT FROM 'true'
          AND b.payload #>> '{control,receipt,stale}' IS DISTINCT FROM 'true'
    """, thread_id, list(ids))
    return {r["id"]: r for r in rows if dispatch_delivery._observable(sealer, r)}


def match(sources, relay, env, thread, latest=None):
    if not isinstance(relay, dict) or type(relay.get("task")) is not int or not isinstance(relay.get("launch"), str):
        return None
    source = sources.get(relay["task"])
    starts = source and source["starts"]
    issued = starts.get(relay["launch"]) if isinstance(starts, dict) else None
    if (env and thread and isinstance(issued, dict) and issued.get("environment") == env and issued.get("thread_id") == thread
            and issued.get("outcome") not in ("cancelled", "failed")):
        if "edit_task" in relay:
            edit = sources.get(relay["edit_task"]) if type(relay["edit_task"]) is int else None
            if (not edit or edit["origin_message_id"] != latest or not relay.get("echo")
                    or edit_link(source["origin_message_id"], env, thread, relay) not in (edit["edits"] or [])):
                return None
        return source
    return None


def edit_link(root, env, thread, relay):
    target = dict(root=root, env=env, thread=thread)
    if relay and "edit_task" in relay:
        target.update(edit_task=relay["edit_task"], echo=relay["echo"])
    return target


def retained(relay, sent):
    if relay and sent:
        return {k: v for k, v in relay.items() if k not in ("edit_task", "echo")}
    return relay


async def issuer(conn, sealer, tid, task, echo, env, thread, sent, confirmed):
    direct = await conn.fetchrow("SELECT o.id AS owner_id,o.origin_message_id,o.run_id " + OWNER_DISPATCH_SQL +
                                 " AND o.id=$2 FOR UPDATE OF o", tid, task)
    if direct or not echo or (sent and not (sent == "steered" and confirmed)):
        return direct, None, None
    relay = {"task": task, "launch": echo}
    sources = await origins(conn, sealer, tid, [relay])
    if not sent:
        return (sources[task], relay, None) if match(sources, relay, env, thread) else (None, None, None)
    # Lock the original turn before its watch, as for a direct update.
    source = sources.get(task)
    if source and source["bridge_status"] == "claimed" and await conn.fetchval(
            "SELECT 1 " + OWNER_DISPATCH_SQL + " AND o.id=$2 FOR UPDATE OF o", tid, source["owner_id"]):
        return None, None, source
    return None, None, None


async def bind_steer(conn, sealer, tid, prev, edit, echo):
    """Only continue a proven, still-live launch in this chat. A selected thread isn't a grant."""
    original = prev.get("owner_relay")
    if (not original or prev.get("tell_thread") != tid or prev.get("stop_requested")
            or not prev.get("commission_message_id") or edit["origin_message_id"] <= prev["commission_message_id"]):
        return None, None
    sources = await origins(conn, sealer, tid, [original, {"task": edit["id"]}])
    root = match(sources, original, prev["env_id"], prev["thread_id"], prev.get("origin_message_id"))
    if not root or root["origin_message_id"] != prev["commission_message_id"] or sources.get(edit["id"]) != edit:
        return None, None
    return edit, dict(original, edit_task=edit["id"], echo=echo)


async def resolve_origin_chat_thread(st: Any, turn_meta: dict[str, Any] | None) -> int | None:
    """解析触发本次开单的箱庭聊天线程 ID，供后续工坊跑完/等待确认时把结果追发回原对话。"""
    meta = turn_meta or {}
    pool = getattr(st, "pool", None)
    if pool is None:
        return None
    task_id = meta.get("task_id")
    run_id = meta.get("run_id")
    try:
        async with pool.acquire() as conn:
            if isinstance(task_id, int):
                source = await conn.fetchrow(
                    "SELECT payload,origin_thread_id,task_kind,sender FROM nijika_inbox WHERE id = $1", task_id)
                if source and source["task_kind"] == "user_chat" and source["sender"] == "owner" and source["origin_thread_id"]:
                    return int(source["origin_thread_id"])
                payload_d = source["payload"] if source else {}
                if isinstance(payload_d, str):
                    payload_d = json.loads(payload_d)
                ctx_d = payload_d.get("context") if isinstance(payload_d.get("context"), dict) else {}
                for k in ("tell_thread", "chat_thread_id"):
                    val = ctx_d.get(k)
                    if isinstance(val, int) or (isinstance(val, str) and val.isdigit()):
                        return int(val)
            if isinstance(run_id, int) and run_id > 0:
                tid_val = await conn.fetchval(
                    "SELECT thread_id FROM chat_messages WHERE run_id = $1 ORDER BY id LIMIT 1",
                    run_id,
                )
                if tid_val is not None:
                    return int(tid_val)
    except Exception:  # noqa: BLE001
        return None
    return None
