"""Owner-requested progress and authoritative receipt replay in the original chat."""
from __future__ import annotations

import json
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

from . import bg_control, bg_recall, commission_recall, confirm_cards, dispatch_delivery, growth, http_core, persona_cards, plain_chat
from .seal import SealError


def _progress_line(result: dict) -> str:
    """Describe evidence from the same status lookup, not the executor's private notes."""
    receipt = result.get("receipt") or {}
    if result["source"] == "background":
        if receipt.get("outcome") == "previous_goal":
            return bg_control.stale_stop_notice(receipt) + "改口没赶上，这次交回的还是旧版。"
        if result.get("stop_requested"):
            return "已要求停止，还没收到停止回执。"
        if receipt.get("outcome") == "completed_before_stop":
            return bg_control.COMPLETED_STOP_NOTICE
        if result.get("state") in ("queued", "running"):
            # 同一笔的步骤记录不区分改口版本，也不证明成功；只在原目标下说明已收到哪种回执。
            if result["state"] == "running" and result.get("goal_rev") == 1:
                if result.get("in_flight"):
                    return "已收到步骤开始记录，还没收到这一步的结束回执。"
                if result.get("tools_done", 0) > 0:
                    return "已有步骤返回，最终结果还没收到。"
            update = "已记录改口。" if result.get("goal_rev", 1) > 1 else ""
            return update + ("还在排队。" if result["state"] == "queued" else "已接手，还没收到结果。")
        if receipt.get("state") == "completed" or (not receipt and result.get("bridge_status") == "done"):
            # The card/history projection has no file evidence. Only the
            # explicit progress lookup verifies the originals posted here.
            line = "执行已结束，成果待核实。"
            return line if "artifacts" in result else line + "原件尚未核对。"
        return {"not_started": "已取消，没有执行。", "partial": "中途停下了，已做的部分保留。",
                "started": "已要求停止，最后一步可能已执行。"
                }.get(receipt.get("state"), "暂时无法确认结果。")
    if result.get("launch_scope") == "attempt":
        return result["summary"]  # Fixed text about this single launch, never a worker report.
    state = receipt.get("state") or result.get("status")
    if result["source"] == "dispatch":
        if state == "needs_review" and receipt.get("prior_check_not_passed"):
            return "这笔委托此前程序核验未通过，仍需复核。"
        if state == "done":
            # A self-report or an item reference alone isn't independent verification.
            if receipt.get("verify_phase") == "success":
                label = {"program_checks": "这笔委托有程序核验通过的记录。", "owner_verdict": "本人已确认完成。",
                         "stored_receipt": "这笔委托有核验回执记录。"}.get(receipt.get("evidence_source"))
                if label:
                    return label
            return "执行方已交回报告，结果待核验。" if receipt.get("report_id") else "执行已结束，结果待核验。"
    return {"open": "还在等你决定，没有派出。", "sent": "已交给执行方，还没收到结果。",
            "queued": "还在排队。", "running": "已接手，还没收到最终回执。",
            "needs_review": "执行方交回了报告，结果还待核实。" if receipt.get("report_id") else "结果还待核实。",
            "cancelled": "已取消。", "rejected": "已拒绝。", "failed": "这次执行未成功。",
            "stop_requested": "已要求停止，不再沿用之前的结果。", "interrupted": "执行中断了。",
            "completed": "工坊已结束这轮执行。", "done": "执行方已交回报告。" if receipt.get("report_id") else "这次执行已结束。"
            }.get(state, "暂时无法确认进展。")


async def history_marks(conn, sealer, who, tid, rows, messages):
    """Keep the original message intact. Read exact hand receipts alongside existing marks."""
    ids = [m["id"] for m in messages if m["role"] == "assistant"]
    # post_from_her leaves model empty. This only narrows the batch; provenance is proven below.
    targets = {m["id"]: m for r, m in zip(rows, messages)
               if (r["run_id"] is None or not m.get("model")) and m["role"] == "assistant" and m["speaker"] == "nijika"
               and m["status"] == "done" and not m.get("card_followup")}
    if not targets or not persona_cards.owner_can_read(who):
        return await growth.marks_for(conn, ids)
    records = await conn.fetch("""
        WITH marked AS (SELECT message_id, verdict FROM chat_message_marks WHERE message_id=ANY($2::bigint[])),
        posted AS (
            SELECT message_id, min(delivery_key) AS key, min(subject_key) AS subject FROM her_reach_log
            WHERE message_id=ANY($3::bigint[]) AND held=''
            GROUP BY message_id HAVING count(*)=1 AND min(tell_class)='reply_back'
                AND (min(delivery_key) LIKE 'single:%:r0:needs_review:report:%'
                     OR min(delivery_key) LIKE 'sched:follow_up:concern-%')
        ), receipts AS (
            SELECT p.message_id, item.*, h.report_id, count(*) OVER (PARTITION BY p.message_id) AS matches
            FROM posted p JOIN chat_messages m ON m.id=p.message_id AND m.thread_id=$1 AND m.run_id IS NULL
                AND m.role='assistant' AND m.speaker='nijika' AND m.status='done'
            JOIN nijika_inbox n ON n.delivery_key=p.key AND n.task_kind='hand_callback' AND n.job='hands'
                AND n.sender='hand:hands' AND n.persona_id='nijika' AND n.bridge_status='done' AND n.run_id IS NULL
                AND n.origin_thread_id=$1
            JOIN LATERAL (
                SELECT i.id, i.status, i.exec, i.action, r.request_context, u.parts""" + dispatch_delivery._LINK + """
                AND r.id=n.origin_run_id AND r.origin_thread_id=$1 AND r.origin_message_id=u.id
                AND r.status='done' AND NOT r.cancel_requested AND u.id=n.origin_message_id AND u.author='' AND u.status='done'
                AND n.payload->'context' @> jsonb_build_object('user_origin',true,'tell',true,'tell_thread',u.thread_id,
                    'item_id',i.id,'origin_run_id',r.id,'origin_message_id',u.id,'fanin',false,
                    'dedup_key',p.key,'wake',jsonb_build_object('trusted_input',true))
                AND n.payload #>> '{context,no_observe}' IS DISTINCT FROM 'true'
                AND n.payload #>> '{context,wake,no_observe}' IS DISTINCT FROM 'true'
                AND n.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
                AND n.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
                AND coalesce(i.exec->>'revise_count','0')='0'
            ) item ON true
            JOIN LATERAL (SELECT min(id) AS report_id FROM hand_reports WHERE item_id=item.id HAVING count(*)=1) h
                ON p.key='single:'||item.id::text||':r0:needs_review:report:'||h.report_id::text
        ), followups AS (
            SELECT p.message_id, i.id, i.status, i.exec, i.action, r.request_context, NULL::text AS parts,
                   h.id AS report_id,
                   CASE WHEN h.id IS NULL OR (h.hand=i.exec->>'hand' AND h.mode=i.exec->>'mode')
                        THEN count(*) OVER (PARTITION BY p.message_id) ELSE 0 END AS matches,
                   jsonb_build_object('key', c.key, 'slot', n.payload #>> '{context,slot}', 'concern_id', c.id,
                                      'tell_thread', m.thread_id, 'tell', true) AS follow
            FROM posted p JOIN chat_messages m ON m.id=p.message_id AND m.thread_id=$1
                AND m.role='assistant' AND m.speaker='nijika' AND m.status='done'
            JOIN butler_runs r ON r.id=m.run_id AND r.trigger='schedule' AND r.job='follow_up'
                AND r.persona_id='nijika' AND r.status='done' AND NOT r.cancel_requested
            JOIN nijika_inbox n ON n.run_id=r.id AND n.sender='schedule' AND n.task_kind='scheduled_job'
                AND n.job='follow_up' AND n.persona_id='nijika' AND n.bridge_status='done'
            JOIN butler_items i ON i.run_id=r.id AND i.atype='dispatch'
            JOIN concerns c ON c.key=i.concern_key AND c.origin='user' AND c.tell_thread=m.thread_id
            LEFT JOIN hand_reports h ON h.item_id=i.id
            WHERE p.key='sched:follow_up:'||(n.payload #>> '{context,slot}') AND p.subject='concern:'||c.id::text
                AND (n.payload #>> '{context,slot}') ~ ('^concern-'||c.id::text||'-[0-9]+$')
                AND n.payload->'context' @> jsonb_build_object('job','follow_up','tell',true,'tell_thread',m.thread_id,
                    'concern_id',c.id,'wake',jsonb_build_object('source','schedule','trusted_input',true))
                AND n.payload->>'follow_up_superseded' IS DISTINCT FROM 'true'
                AND n.payload #>> '{context,no_observe}' IS DISTINCT FROM 'true'
                AND n.payload #>> '{context,wake,no_observe}' IS DISTINCT FROM 'true'
                AND n.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
                AND n.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
                AND c.watch_kind='' AND c.status IN ('open','waiting') AND c.user_mark<>'mute' AND c.next_look IS NULL
                AND c.updated_at<=r.started_at AND NOT EXISTS (SELECT 1 FROM persona_cards WHERE thread_id=$1)
                AND i.mode='done' AND i.parent_item_id IS NULL AND i.created_at<=m.created_at
                AND i.concern_key<>'' AND coalesce(i.exec->>'revise_count','0')='0'
                AND i.exec->>'event_id'<>'' AND i.exec->>'event_id'=i.exec->>'effect_key'
                AND i.exec->>'effect_class'='hub_dispatch' AND i.exec->>'effect_state'='applied'
                AND NOT EXISTS (SELECT 1 FROM butler_items d WHERE d.id<>i.id AND
                    ((d.run_id=i.run_id AND d.atype='dispatch') OR d.exec->>'event_id'=i.exec->>'event_id'))
        ), proof AS (
            SELECT receipts.*, NULL::jsonb AS follow FROM receipts UNION ALL SELECT * FROM followups
        )
        SELECT * FROM marked FULL JOIN proof USING (message_id)""", tid, ids, list(targets))
    for row in records:
        if row["matches"] != 1 or not dispatch_delivery._observable(sealer, row):
            continue
        try:
            follow = row["follow"]
            if follow:
                # A concern can recur. Match the original slot too, not just the current key.
                expected = {k: v for k, v in follow.items() if k != "key"}
                if not row["request_context"] or json.loads(sealer.open(row["request_context"])) != expected:
                    continue
            else:
                parts = plain_chat._parts(sealer, row["parts"])
                if not parts or any(p.get("type") == "secret_sent" for p in parts):
                    continue
            action = json.loads(sealer.open(row["action"]))
        except (ValueError, SealError):
            continue
        ex = row["exec"]
        if not isinstance(action, dict) or action.get("type") != "dispatch" or not isinstance(ex, dict) or ex.get("run_failure"):
            continue
        state = ex.get("state")
        if follow and action.get("concern_key") != follow["key"]:
            continue
        message = targets[row["message_id"]]
        if follow and row["report_id"] is None:
            if row["status"] == "accepted" and state == "sent" and ex.get("receipt_id") and not ex.get("verified_by"):
                message["dispatch_check"] = "这次跟进已派单，还没收到执行报告。"
            continue
        ex = confirm_cards.dispatch_state(action, row["status"], ex)
        evidence = confirm_cards.dispatch_evidence(row["id"], action, ex, state)
        pending = row["status"] == "accepted" and state == "needs_review" and not ex.get("verified_by")
        checked = row["status"] == "done" and state == "done" and evidence["evidence_source"] == "program_checks"
        if not (pending or checked):
            continue
        receipt = {"state": state, "report_id": row["report_id"], **evidence}
        if follow:
            if checked:
                line = "这次跟进派出的任务已有程序核验通过的记录。"
            elif evidence.get("prior_check_not_passed"):
                line = "这次跟进派出的任务此前程序核验未通过，仍需复核。"
            else:
                line = "这次跟进已收到执行报告，结果待核实。"
        else:
            line = _progress_line({"source": "dispatch", "receipt": receipt})
        message["dispatch_check"] = line
    return {row["message_id"]: row["verdict"] for row in records if row["verdict"] is not None}


async def api_message_progress(request: Request, who: Any) -> Response:
    """Explicit owner action only. A page focus or a recent task is never a substitute."""
    st = http_core.state
    tid, mid = request.path_params["thread_id"], request.path_params["message_id"]
    if not persona_cards.owner_can_read(who) or not (0 < tid < 2**63 and 0 < mid < 2**63):
        return plain_chat._not_found("看不到这句原话")
    async with st.pool.acquire() as c:
        async def visible():
            row = await c.fetchrow(
                """SELECT u.parts FROM chat_messages u
                   WHERE u.id=$2 AND u.thread_id=$1 AND u.role='user' AND u.author='' AND u.status='done'
                     AND NOT EXISTS (SELECT 1 FROM persona_cards p WHERE p.thread_id=$1)""", tid, mid)
            return row and not any(p.get("type") == "secret_sent" for p in plain_chat._parts(st.sealer, row["parts"]))

        if not await visible():
            return plain_chat._not_found("看不到这句原话")
        result = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=0,
                                              origin_message_id=mid, blob_dir=st.settings.blob_dir)
        if result.get("match") != "unique":
            line = {"ambiguous": "这句话关联的不止一件事，请在对话里说明想查哪一件。",
                    "incomplete": "记录还没核对完整，稍后可以再查一次。"
                    }.get(result.get("match"), "没找到与这句话明确关联的委托。")
            return http_core._json(200, {"line": line, "files": []})

        line = _progress_line(result)
        reply = ""
        if result.get("delivery_message_id"):
            parts = await c.fetchval(
                """SELECT parts FROM chat_messages WHERE thread_id=$1 AND id=$2
                   AND role='assistant' AND status='done' AND speaker='nijika'""", tid, result["delivery_message_id"])
            if parts is None:
                return plain_chat._not_found("这条回执已不可见")
            text = plain_chat._plain([p for p in plain_chat._parts(st.sealer, parts) if p.get("type") == "text"])
            reply = re.sub(r"!?\[[^]\n]*\]\(\[(附件|成图)\]\)", r"[\1]", bg_recall.sanitize_summary(text))
            if result["source"] == "background" and (result.get("receipt") or {}).get("state") == "completed":
                if result["artifacts"]:
                    line += f"有 {len(result['artifacts'])} 份原件可打开。"
                elif not (result.get("unavailable_artifacts") or result.get("unverified_artifacts")):
                    line += "回复已发回，未查到随附原件。"
        elif result.get("status") == "completed" or (result.get("receipt") or {}).get("state") in ("completed", "done", "needs_review"):
            line += "还不能确认有结果发回这段对话。"
        if result["source"] == "dispatch" and result.get("delivery_message_id"):
            # These are the originals on the archived reply, not evidence of the current verdict.
            counts = ((len(result["artifacts"]), "可打开"), (result.get("unavailable_artifacts"), "暂时打不开"),
                      (result.get("unverified_artifacts"), "未核实"))
            details = "，".join(f"{n} 份{label}" for n, label in counts if type(n) is int and n > 0)
            if details:
                line += f"当时的附件：{details}。"
        else:
            if result.get("unavailable_artifacts"):
                line += "有原件暂时打不开。"
            if result.get("unverified_artifacts"):
                line += "还有原件未核实。"
        if not await visible():
            return plain_chat._not_found("看不到这句原话")
        return http_core._json(200, {"line": line, "reply": reply,
            "files": [{"name": f["name"], "url": f["url"]} for f in result["artifacts"]]})


async def refresh_receipts(job: Any, backlog: list[tuple[int, str]]) -> None:
    """只刷新本次重接的事项，不改共享缓存。进度和终帧按原 ID 一次取最新值，不回放已撤销的旧判断。"""
    frames, edits = [], []
    for i, (seq, frame) in enumerate(backlog):
        if '"items"' not in frame:
            continue
        # 仅解析 plain_chat._frame 自己生成的单行 JSON，绝不把部分工具输出当事项。
        _, event, raw = frame.split("\n", 2)
        name = event.removeprefix("event: ")
        if name not in ("nijika", "done", "error"):
            continue
        data = json.loads(raw.removeprefix("data: "))
        parts = data.get("ops") if name == "nijika" else (data.get("message") or {}).get("parts")
        if not parts:
            continue
        for j in reversed(range(len(parts))):
            if parts[j].get("type") == "items":
                edits.append((parts, j, {"parts": [parts[j]]}))
        frames.append((i, seq, name, data))
    if not edits:
        return
    async with job.pool.acquire() as conn:
        await plain_chat._fresh_items(conn, job.sealer, [batch for _, _, batch in edits])
    for parts, j, batch in edits:
        parts[j:j + 1] = batch["parts"]
    for i, seq, name, data in frames:
        backlog[i] = seq, plain_chat._frame(seq, name, data)
