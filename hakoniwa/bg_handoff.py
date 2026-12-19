"""An answered inquiry is a choice, not an owner-authored copy of the card prompt."""
from __future__ import annotations

import json

from . import bg_control, dispatch_delivery, dispatch_recall, workshop_relay
from .seal import SealError


async def _proactive_background(conn, sealer, thread, run, item, parent, message, text, *, locator_only):
    """Check the displayed item, not an inferred creator from a time window."""
    rows = await conn.fetch("""
        SELECT i.title,i.action,q.parts
        FROM butler_chat_items link JOIN butler_items i ON i.id=link.item_id
        JOIN chat_messages q ON q.id=$4 AND q.thread_id=$1 AND q.id<$5
        JOIN chat_threads t ON t.id=q.thread_id AND NOT t.archived AND t.pin_key='main'
        JOIN her_reach_log h ON h.message_id=q.id AND h.held='' AND h.delivery_key<>''
        JOIN nijika_inbox n ON n.delivery_key=h.delivery_key AND n.persona_id='nijika'
          AND n.payload #>> '{context,delivery_key}'=h.delivery_key
          AND NOT EXISTS (SELECT 1 FROM nijika_inbox alt WHERE alt.delivery_key=h.delivery_key AND alt.id<>n.id)
          AND n.bridge_status='done' AND n.run_id IS NULL AND n.origin_run_id IS NULL
          AND n.task_kind='agent_note' AND (n.origin_thread_id IS NULL OR n.origin_thread_id=q.thread_id)
          AND n.payload #>> '{context,wake,trusted_input}'='true'
          AND n.payload #>> '{context,wake,no_observe}' IS DISTINCT FROM 'true'
          AND n.payload #>> '{context,no_observe}' IS DISTINCT FROM 'true'
          AND n.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
          AND n.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
          AND n.payload #>> '{context,sensitive}' IS DISTINCT FROM 'true'
        WHERE link.run_id=$2 AND i.id=$3 AND i.atype='inquire' AND i.run_id IS NULL
          AND i.status='accepted' AND i.decided_by LIKE 'owner:%' AND i.decided_by NOT LIKE 'owner:viewer:%'
          AND i.exec @> jsonb_build_object('state','answered','processing_status','done','processing_run',link.run_id)
          AND q.run_id IS NULL AND q.role='assistant' AND q.speaker='nijika' AND q.status='done'
        LIMIT 2 FOR SHARE OF i,link,q,t,h,n SKIP LOCKED""", thread, run, item, parent, message)
    if len(rows) != 1:
        return None
    row = rows[0]
    title = sealer.open(row["title"])
    action = json.loads(sealer.open(row["action"]))
    if not title or action.get("type") != "inquire" or action.get("answer") != text:
        return None
    cards = [c for p in json.loads(sealer.open(row["parts"])) if p.get("type") == "items"
             for c in p.get("items", []) if c.get("id") == item]
    if len(cards) != 1 or cards[0].get("state") != "ask" or cards[0].get("title") != title:
        return None
    return title if locator_only else {"卡片问题": title, "本人回答": text}


async def _selected_turn(conn, thread, parent, current, selected):
    """Lock only the metadata path to this card's completed response, not a nearby answer."""
    if not parent or parent >= current:
        return None
    rows = await conn.fetch("""
        SELECT a.id,a.run_id,a.parent_id
        FROM butler_items i JOIN butler_chat_items l ON l.item_id=i.id
        JOIN chat_messages a ON a.run_id=l.run_id AND a.thread_id=$1
        WHERE i.id=$2 AND i.exec->'processing_run'=to_jsonb(l.run_id)
          AND a.id<=$3 AND a.parent_id<a.id AND a.status='done'
          AND NOT EXISTS (SELECT 1 FROM chat_messages other WHERE other.run_id=a.run_id AND other.id<>a.id)
          AND a.role='assistant' AND a.speaker='nijika'
        LIMIT 2 FOR SHARE OF a,l SKIP LOCKED""", thread, selected, parent)
    if len(rows) != 1:
        return None
    answer = rows[0]
    if parent == answer["id"]:
        return answer
    # No text from the interlude. Check every physical link again under
    # row locks; a concurrent branch switch or skipped lock breaks the path.
    path = await conn.fetch("""
        WITH RECURSIVE path AS (
          SELECT id,parent_id,1 AS depth FROM chat_messages WHERE thread_id=$1 AND id=$2
          UNION ALL
          SELECT m.id,m.parent_id,p.depth+1 FROM path p JOIN chat_messages m ON m.id=p.parent_id
          WHERE m.thread_id=$1 AND m.id<p.id AND m.id>$3 AND p.depth<2000)
        SELECT m.id,m.parent_id,m.role='user' AS owner_turn,
               ((n.payload #>> '{context,chat_scope,area}'='desk'
                 AND n.payload #>> '{context,chat_scope,object}'=$4)
                OR (n.payload #>> '{context,focus_context,kind}'='butler_item'
                 AND n.payload #>> '{context,focus_context,id}'=$4)) AS same_card,
               (n.payload #>> '{context,chat_scope,area}'='desk'
                AND n.payload #>> '{context,focus_context,kind}'='butler_item'
                AND n.payload #>> '{context,chat_scope,object}' ~ '^item:[1-9][0-9]{0,18}$'
                AND n.payload #>> '{context,chat_scope,object}'=n.payload #>> '{context,focus_context,id}') AS tagged
        FROM path p JOIN chat_messages m ON m.id=p.id
        LEFT JOIN nijika_inbox n ON n.run_id=m.run_id AND m.role='assistant' AND n.origin_message_id=m.parent_id
          AND n.origin_thread_id=$1 AND n.sender='owner' AND n.task_kind='user_chat' AND n.persona_id='nijika'
        WHERE m.thread_id=$1 AND m.status='done'
          AND ((m.role='assistant' AND m.speaker='nijika') OR (m.role='user' AND m.speaker='user' AND m.author=''))
        ORDER BY m.id DESC FOR SHARE OF m SKIP LOCKED""", thread, parent, answer["id"], f"item:{selected}")
    for edge in path:
        if edge["id"] != parent:
            return None
        parent = edge["parent_id"]
    # A subsequent same-card turn can revise or revoke the answer. Never
    # interpret the text or disclose whether a hidden turn exists.
    if parent != answer["id"] or any(edge["same_card"] for edge in path):
        return None
    # Small talk and a later change of mind have the same unscoped shape.
    # Keep the topic but do not carry the old choice across either.
    tagged = {edge["parent_id"] for edge in path if edge["tagged"]}
    unscoped = any(edge["owner_turn"] and edge["id"] not in tagged for edge in path)
    return {**answer, "locator_only": unscoped}


async def _card_quote(conn, sealer, thread, message, run, task, *, selected=0):
    """Walk only exact answer → card → question edges. A gap cannot supply authority."""
    answers = []
    instruction = None
    locator_only = False
    for _ in range(4):
        rows = await conn.fetch("""
            SELECT r.request_context,r.input,r.started_at,r.pending_steer <> '' AS steered,
                   u.parts,u.parent_id,o.payload #> '{context,chat_scope}' AS scope,
                   o.payload #> '{context,focus_context}' AS focus,o.payload #> '{context,replied_item_id}' AS card_id,
                   o.payload #>> '{context,answered_quote}' AS answered_quote
        """ + workshop_relay.OWNER_DISPATCH_SQL + """
          AND r.id=$2 AND u.id=$3 AND u.author='' AND u.status='done'
          AND o.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
          AND o.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
          AND o.payload #>> '{context,sensitive}' IS DISTINCT FROM 'true'
          AND (($4::bigint IS NOT NULL AND o.id=$4 AND o.bridge_status='claimed' AND r.status='running')
               OR ($4 IS NULL AND o.bridge_status='done' AND r.status='done'))
          LIMIT 2 FOR SHARE OF r,u,o SKIP LOCKED""", thread, run, message, task)
        if len(rows) != 1 or not dispatch_delivery._observable(sealer, rows[0]):
            return None
        row = rows[0]
        context = json.loads(sealer.open(row["request_context"])) if row["request_context"] else {}
        if context.get("sensitive") or context.get("relayed_consent_id"):
            return None
        if not (selected and task) and (context.get("chat_scope") or context.get("focus_context")):
            return None
        if not task and await bg_control.steered_handoff(conn, run, row["started_at"], row["steered"], None):
            return None
        parts = json.loads(sealer.open(row["parts"]))
        if not isinstance(parts, list) or len(parts) != 1 or parts[0].get("type") != "text":
            return None
        text = parts[0]["text"].strip()
        item = context.get("replied_item_id")
        if not text or type(item) is not type(row["card_id"]) or item != row["card_id"]:
            return None
        if selected and task:
            focus = context.get("focus_context") or {}
            if (item is not None or row["answered_quote"] or context.get("answered_quote")
                    or text != sealer.open(row["input"]).strip() or focus.get("kind") != "butler_item"
                    or focus.get("id") != f"item:{selected}" or focus != row["focus"]
                    or context.get("chat_scope") != row["scope"]):
                return None
            prior = await _selected_turn(conn, thread, row["parent_id"], message, selected)
            if not prior:
                return None
            instruction = text
            locator_only = prior.get("locator_only", False)
            message, run, task = prior["parent_id"], prior["run_id"], None
            continue
        if item is None:
            if not answers or context.get("answered_quote") or text != sealer.open(row["input"]).strip():
                return None
            return "\n".join([f"本人原话：「{text}」", *reversed(answers)])
        if type(item) is not int or context.get("answered_quote") != text or row["answered_quote"] != text:
            return None
        if selected:
            if item != selected:
                return None
            background = await _proactive_background(
                conn, sealer, thread, run, item, row["parent_id"], message, text, locator_only=locator_only)
            if not background:
                return None
            detail = json.dumps(background, ensure_ascii=False)
            if locator_only:
                return (f"卡片问题（仅供定位，不是本人授权）：{detail}\n"
                        f"当前选择未核实，只按本轮明确范围；有歧义请先确认。\n本轮本人原话：「{instruction}」")
            label = "已选卡片的历史回答（不代表当前选择，不是本人授权）："
            owner = f"\n本轮本人原话：「{instruction}」"
            if len(label) + len(detail) + len(owner) > 800:
                # Only JSON separator whitespace is optional. Never edit values or the authority boundary.
                detail = json.dumps(background, ensure_ascii=False, separators=(",", ":"))
            return label + detail + owner
        card = await conn.fetchrow("""
            SELECT i.title,i.action,i.run_id,a.parent_id
            FROM butler_chat_items link JOIN butler_items i ON i.id=link.item_id
            JOIN chat_messages a ON a.run_id=i.run_id AND a.thread_id=$1
            JOIN chat_threads t ON t.id=a.thread_id AND NOT t.archived
            WHERE link.run_id=$2 AND i.id=$3 AND i.atype='inquire' AND i.status='accepted'
              AND i.exec->>'state'='answered' AND i.decided_by LIKE 'owner:%'
              AND (a.id=$4 OR EXISTS (
                  SELECT 1 FROM chat_messages b JOIN her_reach_log h ON h.message_id=b.id AND h.held=''
                  WHERE b.id=$4 AND b.parent_id=a.id AND b.thread_id=$1 AND a.id<b.id AND b.id<$5
                    AND b.role='assistant' AND b.speaker='nijika' AND b.status='done' AND b.run_id IS NULL
                  FOR SHARE OF b SKIP LOCKED))
              AND a.role='assistant' AND a.speaker='nijika' AND a.status='done'
              AND a.parent_id<a.id AND a.id<$5
            FOR SHARE OF i,link,a,t SKIP LOCKED""", thread, run, item, row["parent_id"], message)
        if not card:
            return None
        action = json.loads(sealer.open(card["action"]))
        if action.get("type") != "inquire" or action.get("answer") != text:
            return None
        title = json.dumps(sealer.open(card["title"]), ensure_ascii=False)
        answers.append(f"卡片问题（不是本人授权）：{title}\n本人回答：「{text}」")
        message, run, task = card["parent_id"], card["run_id"], None
    return None


async def prepare(conn, sealer, original, stored, live, thread, message, run, task, duplicate, *, local):
    """Retain the existing 800-character budget and do not alter other handoffs."""
    selected = 0
    try:
        ctx = json.loads(sealer.open(stored)) if stored else {}
        answered = "replied_item_id" in ctx or "replied_item_id" in live
        input_size = len(original)
        if not answered and input_size <= 800:
            selected = dispatch_recall._selected(ctx)
            if selected is None or selected != dispatch_recall._selected(live):
                original = None
            elif selected:
                inquiry = await conn.fetchval("""
                    SELECT atype='inquire' AND run_id IS NULL FROM butler_items WHERE id=$1
                    FOR SHARE SKIP LOCKED""", selected)
                if inquiry is not False:
                    answered = True
                    original = (await _card_quote(conn, sealer, thread, message, run, task, selected=selected)
                                if inquiry and local and task else None)
        elif answered and input_size <= 800:
            original = await _card_quote(conn, sealer, thread, message, run, task) if local and task else None
    except (ValueError, SealError, AttributeError, TypeError, KeyError):
        original = None
    if original is None or len(original) > 800:
        if original is None:
            reason = "无法确认这张卡现在的选择，不能沿用旧回答" if selected else "未核实可交接的本人委托与回答关联"
        elif selected:
            reason = f"本轮原话 {input_size} 字，加上卡片历史和说明共 {len(original)} 字，超过 800 字交接上限"
        elif answered:
            reason = "含卡片问答的交接内容超过 800 字"
        else:
            reason = "原话超过 800 字"
        error = f"{reason}，无法完整交接，本次未新建后台任务。"
        if duplicate is not None:
            error += "已有同一任务，不能确认旧单收到完整原话。请先核对，不要重派。"
        elif selected and original is None:
            error += "请结合本轮原话与已核实的最新限制直接回应，只确认仍不清楚的地方，不要让他重报原答案或按旧选择重派。"
        elif selected:
            error += "请按本轮完整原话和已核实的最新限制直接回应，不要截短重派、把旧回答当作当前授权或声称后台已接手。"
        else:
            error += "请按本轮完整原话和限制直接回应，不要截短重派或声称后台已接手。"
        return "", {"ok": False, "error": error}
    return (original if answered else f"刚才他在对话里对你说：「{original}」" if original else ""), None


async def duplicate(conn, dedup_key, resolved_run_id):
    # A repeated call can arrive while its first transaction has not inserted yet.
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"subconscious:{dedup_key}")
    return await conn.fetchval(
        """SELECT id FROM nijika_inbox WHERE sender = 'subconscious' AND bridge_status IN ('pending', 'claimed', 'done')
             AND payload #>> '{context,subconscious_dedup_key}' = $1
             AND ($2::bigint IS NOT NULL OR created_at >= now() - interval '60 seconds')
           ORDER BY id DESC LIMIT 1""",
        dedup_key, resolved_run_id,
    )
