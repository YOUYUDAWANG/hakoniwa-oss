"""One read-only lookup across commissioned-work sources; each source owns its evidence."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from . import bg_recall, chat_workshop_steps, dispatch_delivery, dispatch_recall, plain_chat, workshop_recall, workshop_relay
from .seal import SealError
from .serial_refs import serial_refs as _serial_refs

_PROVIDERS = {"background": bg_recall, "dispatch": dispatch_recall, "workshop": workshop_recall}


def _date_key(choice: dict) -> float:
    try:
        return datetime.fromisoformat(str(choice.get("when") or "")).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0.0


_PRIOR = """
    WITH prior AS (
        SELECT a.run_id, a.parent_id FROM chat_messages m JOIN chat_messages a ON a.id=m.parent_id
        WHERE m.id=$2 AND m.thread_id=$1 AND a.thread_id=$1 AND a.id<m.id AND a.parent_id<a.id
          AND a.role='assistant' AND a.speaker='nijika' AND a.status='done')
"""


async def previous_owner(conn, sealer, thread_id, current, run_id, task_id):
    """Resolve an explicitly requested adjacent turn, never a guessed latest user."""
    rows = await conn.fetch(
        _PRIOR + """, failed AS (
            SELECT a.run_id,a.parent_id,a.parts FROM chat_messages m JOIN chat_messages a ON a.id=m.parent_id
            WHERE m.id=$2 AND m.thread_id=$1 AND a.thread_id=$1 AND a.id<m.id AND a.parent_id<a.id
              AND a.role='assistant' AND a.speaker='nijika' AND a.status='failed'
              AND NOT EXISTS (SELECT FROM chat_messages s WHERE s.thread_id=$1 AND s.parent_id=a.parent_id
                              AND s.role='assistant' AND s.id<>a.id))
           SELECT u.id,u.parts,r.request_context,
                  (SELECT parts FROM failed WHERE run_id=r.id) AS failed_parts,
                  CASE WHEN r.id IN (SELECT run_id FROM failed) THEN o.timing->'t3_starts' END AS starts """ + workshop_relay.OWNER_DISPATCH_SQL + """
           AND u.author='' AND u.status='done' AND o.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
           AND o.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
           AND o.payload #>> '{context,sensitive}' IS DISTINCT FROM 'true'
           AND ((u.id=$2 AND r.id=$3 AND r.status='running' AND o.bridge_status='claimed'
                 AND ($4::bigint IS NULL OR o.id=$4))
             OR ((u.id,r.id) IN (SELECT parent_id,run_id FROM prior UNION ALL SELECT parent_id,run_id FROM failed)
                 AND r.status='done' AND o.bridge_status='done'))
           ORDER BY u.id LIMIT 3""", thread_id, current, run_id, task_id)
    if len(rows) != 2 or rows[1]["id"] != current or rows[0]["id"] == current:
        return None
    for row in rows:
        if not dispatch_delivery._observable(sealer, row):
            return None
        if row["request_context"] and json.loads(sealer.open(row["request_context"])).get("sensitive"):
            return None
        try:
            parts = plain_chat._parts(sealer, row["parts"])
            if not parts or any(p.get("type") == "secret_sent" for p in parts):
                return None
            # The reply can be empty even though a launch attempt has a terminal receipt.
            # Only use that edge for the explicit previous-message read, never as an action.
            if row["failed_parts"] is not None:
                reply = plain_chat._parts(sealer, row["failed_parts"])
                if any(p.get("type") == "secret_sent" for p in reply):
                    return None
                if not any(p.get("type") == "tool" and p.get("ok") is False
                           and isinstance(p.get("workshop_receipt"), str) and p["workshop_receipt"].strip() for p in reply):
                    return None
                launches = chat_workshop_steps._launches(row["starts"], sealer, thread_id)
                if not launches.get("workshop_launches", {}).get("failed"):
                    return None
        except SealError:
            return None
    return rows[0]["id"]


async def _other_target(conn, sealer, thread_id, current, choice, query):
    """A matching record need not be the intended one. Return no extra transcript."""
    target = _serial_refs(choice.get("latest_goal") or choice["commission"])
    if not any(target.values()):
        target = _serial_refs(choice.get("title") or "")
    title = (choice.get("title") or "").strip().casefold()
    # Only a complete recorded name, also in the original request. No keyword
    # guessing, no treating an ordinary question as a new commission.
    named = (choice["source"] == "background" and 0 < len(title) < 100
             and title != "后台查办" and title in choice["commission"].casefold())
    if not named and not any(target.values()):
        return None
    rows = await conn.fetch(
        _PRIOR + """, earlier AS (
           SELECT a.run_id,a.parent_id FROM prior p JOIN chat_messages m ON m.id=p.parent_id
           JOIN chat_messages a ON a.id=m.parent_id
           WHERE $3::boolean AND m.thread_id=$1 AND a.thread_id=$1 AND a.id<m.id AND a.parent_id<a.id
             AND a.role='assistant' AND a.speaker='nijika' AND a.status='done')
           SELECT u.id,u.parts,r.request_context,
                  CASE WHEN u.id=$2 THEN 0 WHEN u.id=(SELECT parent_id FROM prior) THEN 1 ELSE 2 END AS depth
           """ + workshop_relay.OWNER_DISPATCH_SQL + """
           AND u.author='' AND u.status='done' AND o.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
           AND o.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
           AND o.payload #>> '{context,sensitive}' IS DISTINCT FROM 'true'
           AND u.id IN ($2, (SELECT parent_id FROM prior), (SELECT parent_id FROM earlier))
           AND ((u.id=$2 AND r.status='running' AND o.bridge_status='claimed')
             OR ((u.id,r.id) IN (SELECT parent_id,run_id FROM prior UNION ALL SELECT parent_id,run_id FROM earlier)
                 AND r.status='done' AND o.bridge_status='done'))
           ORDER BY depth LIMIT 4""", thread_id, current, named)
    requested = _serial_refs((query or "")[:180])
    terms = (query or "").strip().casefold()[:180].split()
    for depth, row in enumerate(rows):
        if row["depth"] != depth or not dispatch_delivery._observable(sealer, row):
            break  # Never skip over an inaccessible or incomplete turn.
        if row["request_context"] and json.loads(sealer.open(row["request_context"])).get("sensitive"):
            break
        if row["id"] in (choice["origin_message_id"], choice.get("latest_message_id")):
            break
        try:
            parts = plain_chat._parts(sealer, row["parts"])
        except SealError:
            break
        if not parts or any(p.get("type") == "secret_sent" for p in parts):
            break
        text = plain_chat._plain([p for p in parts if p.get("type") == "text"])
        if named and depth and row["id"] > choice["origin_message_id"]:
            folded = text.casefold()
            if title in folded and all(term in folded for term in terms):
                return {"ok": True, "match": "ambiguous", "choices": [choice], "more": False,
                        "conflicting_message_id": row["id"],
                        "guidance": "只有一条登记，但后来另有同名原话，不确定指哪句。对照原话和当时回复，"
                                    "不要把旧单结果套到后来那句，也不能据此说另有派单。指向明确时按对应原话复查；"
                                    "仍不清楚只问一句目标差别，不索要编号、不重派。"}
        if depth > 1:
            break
        refs = _serial_refs(text)
        if row["id"] != current and any((requested[k] & target[k]) - refs[k] for k in refs):
            continue  # The query specifically distinguishes the older episode.
        if any(target[k] and refs[k] and target[k] != refs[k] for k in refs):
            return {"ok": True, "match": "ambiguous", "choices": [choice], "more": False,
                    "conflicting_message_id": row["id"],
                    "guidance": "只查到一条候选委托，但对话中另有不同季或集的原话，不能据此认定另有委托。核对所指的季集和原话，"
                                "不要套用旧单进度。用明确原话或更具体的目标复查；仍不清楚时只问区别，不索要编号、不重派。"}
    return None


async def read(conn, sealer, *, thread_id: int, current_message_id: int, origin_message_id: int = 0,
               task_id: int = 0, query: str = "", source: str = "", blob_dir=None,
               providers: dict | None = None, selected_item: int = 0) -> dict[str, Any]:
    if task_id:
        if source and source != "background":
            raise ValueError("task_id 是后台查办的编号；其他来源用原话或关键词查")
        return await bg_recall.read(conn, sealer, thread_id=thread_id, current_message_id=current_message_id,
                                    origin_message_id=origin_message_id, task_id=task_id, blob_dir=blob_dir)
    providers = _PROVIDERS if providers is None else providers
    if source and source not in providers:
        raise ValueError("source 只能是 background、dispatch、workshop，或留空查全部")
    opts = dict(thread_id=thread_id, current_message_id=current_message_id,
                origin_message_id=origin_message_id, query=query)
    # A desk item narrows existing commissions, never the reverse. Text
    # alone cannot release the selection; another explicit anchor can.
    choices: list[dict] = []
    incomplete = False
    focused = selected_item and (source in ("", "dispatch") or (source == "background" and not origin_message_id))
    if selected_item and not focused and not origin_message_id:
        return {"ok": True, "match": "not_found",
                "guidance": "当前选中的卡片不能证明另一个来源的委托。若另有所指，请结合对应原消息核对或切换事项。"}
    if focused and origin_message_id:
        # An unrelated selection (including a proposal with no dispatch)
        # cannot obscure a separately identified message.
        focused = await dispatch_delivery.same_origin(conn, thread_id, selected_item, origin_message_id)
    if focused:
        if source != "background":
            choices, incomplete = await dispatch_recall.find_candidates(conn, sealer, **opts, item_id=selected_item)
        if not choices and not incomplete and not origin_message_id and source != "dispatch":
            choices, incomplete = await bg_recall.find_candidates(conn, sealer, **opts, question_item_id=selected_item)
        if not choices and not incomplete:
            return {"ok": True, "match": "not_found",
                    "guidance": "还不能核实选中事项的派单关联。不要套用同名结果、断言已派或重派。若另有所指，请确认原话或切换事项。"}
    else:
        relayed = set()
        # Count distinct jobs, not steers. A relay must be excluded before
        # limiting background candidates or it can hide a different commission.
        for name, provider in sorted(providers.items(), key=lambda pair: pair[1] is bg_recall):
            if not source or name == source:
                if provider is workshop_recall or provider is bg_recall:
                    found, partial = await provider.find_candidates(conn, sealer, **opts, relayed=relayed)
                else:
                    found, partial = await provider.find_candidates(conn, sealer, **opts)
                choices.extend({**c, "source": name} for c in found)
                incomplete |= partial
    choices.sort(key=lambda c: (_date_key(c), c.get("origin_message_id", 0), c["source"]), reverse=True)
    if reply := bg_recall.disambiguate(choices, incomplete):
        if focused and reply["match"] == "ambiguous":
            reply["guidance"] = "只问一句能区分的差别，如两件事的目标或时间。不要索要编号、要求重说原话、自行选定或重派。"
        return reply
    chosen = choices[0]
    if current_message_id and not (focused or origin_message_id):
        if conflict := await _other_target(conn, sealer, thread_id, current_message_id, chosen, query):
            return conflict
    result = await providers[chosen["source"]].read_candidate(conn, sealer, chosen, thread_id=thread_id, blob_dir=blob_dir)
    if not result.get("ok") or result.get("match", "unique") != "unique":
        return result
    # Reading a posted attachment can yield to removal or revocation.
    if selected_item and (chosen["source"] == "dispatch" or focused):
        if chosen["source"] == "dispatch":
            latest, partial = await dispatch_recall.find_candidates(conn, sealer, **opts, item_id=chosen["item_id"])
        else:
            latest, partial = await bg_recall.find_candidates(conn, sealer, **opts, question_item_id=selected_item)
        if partial or latest != choices:
            return {"ok": True, "match": "not_found", "guidance": "原委托的关联已无法核实，不能沿用旧结果。"}
    guidance = "只读进展。先说后来有什么变化，再给能打开的成果与仍缺的依据。区分执行者报告和可核实结果。不重派、不改状态。"
    if not (focused or origin_message_id):
        guidance += "仅对应列出的原委托，不证明另一句同名请求已接手。明确问上一句时用 previous_message=true 单独核对。"
    if focused and result.get("receipt", {}).get("state") == "open":
        guidance += "这件提案仍待决定，不要说已经派出或完成。"
    if chosen["source"] == "workshop" and result.get("launch_scope") == "attempt":
        guidance += "启动通知写回原对话不等于用户已读、推送已收到或委托已完成。只有确认静默时才说这次通知未写回原对话；无法核实写回时，不要断言没有发过。"
    return {**result, "match": "unique", "source": chosen["source"], "origin": chosen, "guidance": guidance}
