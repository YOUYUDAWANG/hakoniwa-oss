"""Status for a just-answered question, never an instruction to execute it."""
from __future__ import annotations

import json
import logging
from contextlib import aclosing

from . import bg_control, chat_main, chat_progress, chat_tasks, dispatch_delivery, persona_cards

log = logging.getLogger(__name__)


async def present(state, who, run):
    if not run or not persona_cards.owner_can_read(who) or run.get("trigger") != "owner" or run.get("status") == "running":
        return run
    answers = {i["id"] for i in run.get("items") or [] if i.get("status") == "accepted"
               and (i.get("action") or {}).get("type") == "inquire" and (i.get("exec") or {}).get("state") == "answered"}
    if not answers:
        return run
    row = (await _read(state.pool, state.sealer, [run["id"]])).get(run["id"])
    if row and row["item_id"] in answers:
        return {**run, "card_followup": {"item_id": row["item_id"], "line": _line(row)}}
    return run


async def history(conn, sealer, who, thread_id, rows, messages):
    """Project onto the original answer only. Never persist in parts or use adjacent text as evidence."""
    if not persona_cards.owner_can_read(who):
        return
    await _failed(conn, sealer, thread_id, [(r["run_id"], m) for r, m in zip(rows, messages)
                                           if r.get("run_id") and m["status"] == "failed" and m["role"] == "assistant"])
    candidates = [(r["run_id"], m) for r, m in zip(rows, messages)
                  if r.get("run_id") and m["role"] == "assistant" and m["speaker"] == "nijika" and m["status"] == "done"]
    if not candidates:
        return
    verified = await _read(conn, sealer, list({rid for rid, _ in candidates}), thread_id)
    for rid, m in candidates:
        row = verified.get(rid)
        if row and m["parent_id"] == row["origin_message_id"]:
            m["card_followup"] = _line(row)


async def live(job, who, events, frame, *, errors_only=False):
    """Only decorate an owner's terminal frame. Never put the result in the shared SSE buffer."""
    async with aclosing(events):
        async for raw in events:
            failed = "\nevent: error\n" in raw
            if not job.run_id or not persona_cards.owner_can_read(who) or (not failed and (errors_only or "\nevent: done\n" not in raw)):
                yield raw
                continue
            seq, _, body = raw.split("\n", 2)
            data = json.loads(body.removeprefix("data: "))
            message = data["message"]
            if failed and message.get("id") == job.message_id and message.get("status") == "failed":
                await _failed(job.pool, job.sealer, job.thread_id, [(job.run_id, message)])
                if message.get("card_followup"):
                    raw = frame(int(seq.removeprefix("id: ")), "error", data)
            elif message.get("status") == "done" and message.get("id") == job.message_id:
                changed = False
                row = (await _read(job.pool, job.sealer, [job.run_id], job.thread_id, job.message_id)).get(job.run_id)
                if row and message.get("parent_id") == row["origin_message_id"]:
                    message["card_followup"] = _line(row)
                    changed = True
                # 仅本人订阅流在终帧动态水合 TaskCard，绝不把任务卡片写进共享 SSE 缓冲（红队 P0-1）
                async with job.pool.acquire() as c:
                    before_len = len(message.get("parts") or [])
                    await chat_tasks.attach_task_cards(c, job.sealer, [message], who=who)
                    if len(message.get("parts") or []) != before_len:
                        changed = True
                if changed:
                    raw = frame(int(seq.removeprefix("id: ")), "done", data)
            yield raw


# Shared binding for a background job, never a neighboring task or a tool label.
_BOUND_BACKGROUND = """
                AND b.job='subconscious' AND b.sender='subconscious' AND b.task_kind='agent_note'
                AND b.persona_id='nijika' AND b.run_id IS NULL AND b.delivery_key<>''
                AND b.payload->'context' @> jsonb_build_object('user_origin',true,'tell',true,
                    'tell_thread',u.thread_id,'origin_run_id',r.id,'origin_message_id',u.id,
                    'delivery_key',b.delivery_key,'wake',jsonb_build_object('trusted_input',true))
                AND b.payload #>> '{context,no_observe}' IS DISTINCT FROM 'true'
                AND b.payload #>> '{context,wake,no_observe}' IS DISTINCT FROM 'true'
                AND b.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
                AND b.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
                AND NOT EXISTS (SELECT 1 FROM nijika_inbox n WHERE n.run_id=r.id AND n.task_kind='user_chat'
                    AND (n.payload #>> '{context,no_observe}'='true' OR n.payload #>> '{context,wake,no_observe}'='true'
                         OR n.payload #>> '{context,wake,trusted_input}'='false'))
                AND NOT EXISTS (SELECT 1 FROM persona_cards p WHERE p.thread_id=u.thread_id)
"""


async def _failed(conn, sealer, thread_id, candidates):
    """An interrupted front reply is separate from a verified job started on that exact turn."""
    if not candidates:
        return
    try:
        rows = await conn.fetch("""
            SELECT a.id, a.parent_id, r.id AS run_id, r.request_context, b.bridge_status, b.payload->'control' AS ctrl
            FROM chat_messages a JOIN chat_messages u ON u.id=a.parent_id AND u.thread_id=a.thread_id
            JOIN chat_threads t ON t.id=u.thread_id AND t.pin_key=$3 AND NOT t.archived
            JOIN butler_runs r ON r.id=a.run_id AND r.origin_message_id=u.id AND r.origin_thread_id=u.thread_id
            JOIN nijika_inbox o ON o.run_id=r.id AND o.origin_run_id=r.id AND o.origin_message_id=u.id
                AND o.origin_thread_id=u.thread_id AND o.task_kind='user_chat' AND o.sender='owner'
                AND o.persona_id='nijika' AND o.bridge_status IN ('done','error')
                AND o.payload #>> '{context,wake,trusted_input}'='true'
                AND o.payload #>> '{context,main_thread}'='true'
            JOIN nijika_inbox b ON b.origin_run_id=r.id AND b.origin_thread_id=u.thread_id AND b.origin_message_id=u.id
            WHERE a.thread_id=$1 AND a.id=ANY($2::bigint[]) AND a.role='assistant' AND a.speaker='nijika'
                AND a.status='failed' AND u.author='' AND u.role='user' AND u.status='done'
                AND r.trigger='owner' AND r.persona_id='nijika' AND r.status IN ('failed','done')
                AND NOT coalesce(r.cancel_requested,false)
                AND NOT EXISTS (SELECT 1 FROM chat_messages other WHERE other.thread_id=u.thread_id
                                AND other.parent_id=u.id AND other.role='assistant' AND other.id<>a.id)
            """ + _BOUND_BACKGROUND, thread_id, [m["id"] for _, m in candidates], chat_main.MAIN_PIN_KEY)
        linked = {}
        for row in rows:
            key = (row["run_id"], row["id"], row["parent_id"])
            linked[key] = None if key in linked else row
        for run, message in candidates:
            row = linked.get((run, message["id"], message.get("parent_id")))
            if not row or not dispatch_delivery._observable(sealer, row):
                continue
            ctx = json.loads(sealer.open(row["request_context"]))
            if any(ctx.get(k) for k in ("replied_item_id", "chat_scope", "scope", "sensitive")):
                continue
            message["card_followup"] = _line(row)
            # Old rows contain the former generated retry hint. Keep the failure reason and original text.
            message["error"] = (message.get("error") or "").removesuffix("可以再问一遍。").removesuffix("你的话已经收到，可以再说一遍。")
    except Exception:  # noqa: BLE001 — never suppress the original failure
        log.warning("failed chat handoff unavailable", exc_info=True)


async def _read(conn, sealer, ids, thread_id=None, message_id=None, *, by_task=False):
    try:
        # Require the answer's owner, exact origin and stored card link. A task
        # on the question's old run or another answer in this chat isn't ours.
        rows = await conn.fetch("""
            SELECT r.id, r.origin_message_id, r.request_context, link.item_id, b.bridge_status,
                   CASE WHEN NOT $4::boolean THEN b.payload->'control' END AS ctrl,
                   b.id AS task_id, CASE WHEN $4::boolean THEN i.title END AS question_title
            FROM butler_runs r JOIN butler_chat_items link ON link.run_id=r.id
            JOIN butler_items i ON i.id=link.item_id AND i.atype='inquire'
                AND i.status='accepted' AND i.exec->>'state'='answered'
            JOIN chat_messages u ON u.id=r.origin_message_id AND u.thread_id=r.origin_thread_id
                AND u.author='' AND u.role='user' AND u.status='done'
            JOIN nijika_inbox b ON b.origin_run_id=r.id AND b.origin_thread_id=u.thread_id AND b.origin_message_id=u.id
            WHERE (($4 AND b.id=ANY($1::bigint[])) OR (NOT $4 AND r.id=ANY($1)))
                AND ($2::bigint IS NULL OR u.thread_id=$2)
                AND (($3::bigint IS NULL AND NOT $4) OR EXISTS (SELECT 1 FROM chat_messages a WHERE ($3 IS NULL OR a.id=$3)
                    AND a.thread_id=u.thread_id AND a.run_id=r.id AND a.parent_id=u.id
                    AND a.role='assistant' AND a.speaker='nijika' AND a.status='done'))
                AND r.trigger='owner' AND r.persona_id='nijika'
            """ + _BOUND_BACKGROUND, ids, thread_id, message_id, by_task)
        verified, seen = {}, set()
        for row in rows:
            # History shows at most one receipt per answer. An explicit lookup
            # needs each linked task so a shared question stays ambiguous.
            rid = row["task_id"] if by_task else row["id"]
            if rid in seen:
                verified.pop(rid, None)  # never pick among multiple receipts
                continue
            seen.add(rid)
            if not dispatch_delivery._observable(sealer, row):
                continue
            ctx = json.loads(sealer.open(row["request_context"]))
            if ctx.get("replied_item_id") == row["item_id"]:
                verified[rid] = row
        return verified
    except Exception:  # noqa: BLE001 — a missing receipt must not suppress the reply
        log.warning("card follow-up unavailable", exc_info=True)
        # A partial title lookup must not turn one remaining task into a unique match.
        return None if by_task else {}


def _line(row):
    ctrl = bg_control.control_of({"control": row["ctrl"]})
    status = row["bridge_status"]
    result = {"source": "background", "bridge_status": status}
    if status in ("pending", "claimed"):
        rev = ctrl.get("goal_rev")
        result.update(state="queued" if status == "pending" else "running",
                      stop_requested=bool(ctrl.get("cancel_requested")), goal_rev=rev if type(rev) is int else 1)
    elif isinstance(ctrl.get("receipt"), dict) and ctrl["receipt"]:
        result["receipt"] = bg_control.interpret_receipt(dict(ctrl["receipt"]))
    return chat_progress._progress_line(result)
