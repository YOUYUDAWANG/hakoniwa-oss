"""Read a traditional hand dispatch from its issuing turn; never start a worker."""
from __future__ import annotations

import json
import re

from . import bg_recall, confirm_cards, plain_chat
from .dispatch_delivery import _LINK, _observable
from .seal import SealError


def _selected(ctx):
    scope, focus = ctx.get("chat_scope") or {}, ctx.get("focus_context") or {}
    if not isinstance(scope, dict) or not isinstance(focus, dict):
        return None
    if focus.get("kind") == "desk_overview":
        return 0
    obj = scope.get("object")
    if scope.get("area") != "desk" or not isinstance(obj, str) or not obj.startswith("item:"):
        return None if focus.get("kind") == "butler_item" else 0
    if focus.get("kind") not in (None, "", "butler_item") or focus.get("id", obj) != obj:
        return None
    if not re.fullmatch(r"item:[1-9][0-9]{0,18}", obj):
        return None
    iid = int(obj[5:])
    return iid if iid < 2**63 else None


async def claimed_item(conn, sealer, run_id, task_id):
    """A selector, never authority. 0 = ordinary chat; None = unverified scope."""
    rows = await conn.fetch(
        """SELECT r.request_context,
                  jsonb_build_object('chat_scope',n.payload#>'{context,chat_scope}',
                                     'focus_context',n.payload#>'{context,focus_context}') AS ctx,
                  n.sender='owner' AND n.task_kind='user_chat' AND n.persona_id='nijika'
                  AND n.origin_thread_id=r.origin_thread_id AND n.origin_message_id=r.origin_message_id
                  AND n.origin_run_id=r.id AS bound
           FROM butler_runs r LEFT JOIN nijika_inbox n ON n.run_id=r.id AND n.bridge_status='claimed'
               AND ($2::bigint IS NULL OR n.id=$2)
           WHERE r.id=$1 LIMIT 2""", run_id, task_id)
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        saved = json.loads(sealer.open(row["request_context"])) if row["request_context"] else {}
        ctx = row["ctx"] or {}
        if isinstance(ctx, str):
            ctx = json.loads(ctx)
    except (ValueError, SealError):
        return None
    if not isinstance(saved, dict) or not isinstance(ctx, dict):
        return None
    item = _selected(ctx)
    if row["request_context"] and item != _selected(saved):
        return None
    return item if not item or row["bound"] else None


async def find_candidates(conn, sealer, *, thread_id, current_message_id, origin_message_id=0, query="", item_id=0):
    terms = [] if origin_message_id else (query or "").strip().casefold()[:180].split()
    rows = await conn.fetch(
        """WITH RECURSIVE path AS (
             SELECT id,parent_id FROM chat_messages WHERE thread_id=$1 AND id=$2
             UNION ALL
             SELECT m.id,m.parent_id FROM chat_messages m JOIN path p ON p.parent_id=m.id WHERE m.thread_id=$1)
           SELECT i.id,i.title,i.created_at,u.id AS mid,u.parts,r.request_context""" + _LINK + """
           AND u.id<>$2 AND CASE WHEN $3::bigint<>0 THEN u.id=$3 ELSE u.id IN (SELECT id FROM path) END
           AND ($5::bigint=0 OR i.id=$5)
           ORDER BY u.id DESC,i.id DESC LIMIT $4""",
        thread_id, current_message_id, origin_message_id, bg_recall._SCAN_BUDGET + 1, item_id)
    choices = []
    for row in rows[:bg_recall._SCAN_BUDGET]:
        if not _observable(sealer, row):
            continue
        try:
            quote = plain_chat._plain(plain_chat._parts(sealer, row["parts"]))
        except SealError:
            continue
        title = bg_recall._open(sealer, row["title"])
        if not quote.strip() or not all(t in f"{title}\n{quote}".casefold() for t in terms):
            continue
        if len(choices) == 4:
            return choices, True
        choices.append({"source": "dispatch", "item_id": row["id"], "origin_message_id": row["mid"],
                        "commission": bg_recall._line(quote, 130), "title": bg_recall._line(title, 100) or "派活",
                        "when": row["created_at"].isoformat(timespec="minutes")})
    return choices, len(rows) > bg_recall._SCAN_BUDGET


async def read_candidate(conn, sealer, candidate, *, thread_id, blob_dir=None):
    iid, mid = candidate["item_id"], candidate["origin_message_id"]
    # Same statement snapshot for the decision and its latest hand report.
    # Reading an attachment can take time; never hold a writer lock over I/O.
    async def snapshot():
        return await conn.fetchrow(
            """SELECT item.*, report.id AS report_id, report.created_at AS reported_at
               FROM (SELECT i.run_id,i.action,i.status,i.exec,r.request_context""" + _LINK + """
                     AND i.id=$2 AND u.id=$3) item
               LEFT JOIN (SELECT id,created_at FROM hand_reports WHERE item_id=$2 ORDER BY id DESC LIMIT 1)
                   report ON true""", thread_id, iid, mid)

    row = await snapshot()
    if not row or not _observable(sealer, row):
        return {"ok": True, "match": "not_found"}
    try:
        action = json.loads(sealer.open(row["action"]))
    except (ValueError, SealError):
        action = {}
    if not isinstance(action, dict) or action.get("type") != "dispatch":
        return {"ok": True, "match": "not_found"}
    ex = confirm_cards.dispatch_state(action, row["status"], row["exec"])
    state = ex.get("state") or row["status"]
    evidence = confirm_cards.dispatch_evidence(iid, action, ex, state)
    # A saved report, a verification and a published result are three separate facts.
    receipt = {"state": state, **evidence,
               "report_id": row["report_id"],
               "reported_at": row["reported_at"].isoformat() if row["reported_at"] else None,
               "latest_goal": "not_met_by_this_run" if state in ("failed", "cancelled", "rejected") else "unverified"}
    # A previous callback must not become the delivery of a newer, pending report.
    callback = await conn.fetchrow(
        """SELECT delivery_key,origin_thread_id AS thread_id FROM nijika_inbox
           WHERE task_kind='hand_callback' AND job='hands' AND persona_id='nijika' AND bridge_status='done'
             AND origin_thread_id=$1 AND origin_run_id=$2 AND origin_message_id=$3
             AND payload #>> '{context,item_id}'=$4 AND payload #>> '{context,user_origin}'='true'
             AND coalesce(payload #>> '{context,no_observe}','false')<>'true'
             AND delivery_key=payload #>> '{context,dedup_key}'
             AND delivery_key LIKE ('single:' || $4 || ':r' || $6 || ':%')
             AND CASE WHEN $5::text IS NULL THEN delivery_key NOT LIKE '%:report:%'
                      ELSE delivery_key LIKE '%:report:' || $5 END
           ORDER BY id DESC LIMIT 1""", thread_id, row["run_id"], mid, str(iid), str(row["report_id"]) if row["report_id"] else None,
        str(ex.get("revise_count") or 0))
    files, unavailable, unverified, message_id = [], 0, 0, None
    summary = ""
    if callback:
        files, unavailable, unverified, message_id = await bg_recall._verified_artifacts(conn, sealer, callback, {}, blob_dir)
        if message_id:
            parts = await conn.fetchval("SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2", message_id, thread_id)
            try:
                summary = bg_recall.sanitize_summary(plain_chat._plain(plain_chat._parts(sealer, parts)))[:900]
            except SealError:
                pass
    current = await snapshot()
    if not current or not _observable(sealer, current):
        return {"ok": True, "match": "not_found"}
    if any(row[k] != current[k] for k in ("run_id", "status", "action", "exec", "report_id")):
        return {"ok": True, "match": "incomplete", "source": "dispatch", "thread_id": thread_id,
                "item_id": iid, "origin": candidate,
                "guidance": "查到原委托，但查询期间这笔派单有了变化。旧回执不能证明当前结果，请重新核对，不要重派。"}
    return {"ok": True, "match": "unique", "source": "dispatch", "thread_id": thread_id, "origin": candidate,
            "item_id": iid, "receipt": receipt, "summary": summary, "delivery_message_id": message_id,
            "artifacts": files, "unavailable_artifacts": unavailable, "unverified_artifacts": unverified,
            "guidance": "只读派单。交回报告、验收、原对话已交付分开说明。旧单缺核验依据就说未核实，不能据此认定目标达成或重派。"}
