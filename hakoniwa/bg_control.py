"""主聊对后台查办（subconscious / bg 车道、没有前台回合的收件任务）的改写与停止，以及执行层回执。

顾问 1028 轮把隔离实验里的方案 C 转成工程（实验报告 docs/research/host_rewrite_experiment.md）：
- 不改默认 steer，不动 T3 工坊已有的 steer/interrupt，不新增调度或表。状态全记在 nijika_inbox.payload.control。
- 改写：任务还在排队时，开工那一刻并进提示；已开工时挂成 pending_steer，经 progress → 桥客户端 send_steer →
  常驻进程 queue_agent_steer，在下一个工具边界注入（与前台插话同一条链）。目标版本 goal_rev 每次 +1。
- 停止：排队中直接撤销；已开工时置 cancel_requested，仅表示已记录请求，不证明执行端已停。
  是否停下看执行回执，已开工的副作用不回滚。
- 回执：按桥客户端如实上报的工具起止计数，分 not_started / partial / started / completed / unknown。
  工具不按名字猜是否有副作用：凡是开了头没收尾的调用都按「可能无法撤回」报。
- 停下以后保留合法的回复摘要与产物引用（inbox.reply 本来就加密存着），只供主人本人的前台回合用 op='status' 读回；
  这不授予任何继续执行的权限，也不绕过删除、隐私与保存期限规则。状态未知的任务从不自动重派。
- 改写没赶上（最后一个工具边界之后才到）时，结果标 stale，带回没生效的那句，不当作新目标的答案。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import asyncpg

from .persona_runtime import PRIMARY_PERSONA_ID
from .seal import Sealer

CONTROL_PATH = "{control}"
MAX_STEER = 4000
MAX_TOOLS_KEPT = 20
COMPLETED_STOP_NOTICE = "没能停下，这次执行已经结束，成果待核实。"

MEANINGS = {
    "not_started": "已取消，未执行",
    "partial": "已停止，保留已完成的成果",
    "started": "停止请求已收到；当时正在执行的一步可能无法撤回",
    "completed": "已完成，如实报告结果",
    "unknown": "状态无法确认，不会自动重试；要不要重来请先问主人",
}
_ARTIFACT_RE = re.compile(r"/api/(?:chat/files|nijika/artifacts)/[\w-]+|\]\((/(?:home|tmp|data)/[^)\s]+)\)")


def control_of(payload: Any) -> dict[str, Any]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    ctrl = payload.get("control") if isinstance(payload, dict) else None
    return dict(ctrl) if isinstance(ctrl, dict) else {}


def _subtract(current: str, acked: str) -> str:
    if current == acked:
        return ""
    return current.removeprefix(acked + "\n") if acked else current


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _save(conn: asyncpg.Connection, task_id: int, ctrl: dict[str, Any]) -> None:
    await conn.execute(
        "UPDATE nijika_inbox SET payload = jsonb_set(COALESCE(payload, '{}'::jsonb), '{control}', $2::jsonb, true) WHERE id = $1",
        task_id, ctrl,
    )


async def _lock(conn: asyncpg.Connection, task_id: int) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "SELECT id, task_kind, run_id, bridge_status, payload, reply, persona_id FROM nijika_inbox WHERE id = $1 FOR UPDATE", int(task_id))


def eligibility_error(row: asyncpg.Record | None, persona: str = "") -> str:
    if row is None:
        return "没有这个后台任务"
    if str(row["task_kind"]) == "user_chat":
        return "这是前台对话回合，不归后台改写管；前台插话照旧走 steer"
    if row["run_id"] is not None:
        return "这个任务挂在一个前台回合上，请用原有的停止按钮或工坊入口"
    if str(row["persona_id"] or PRIMARY_PERSONA_ID) != (persona or PRIMARY_PERSONA_ID):
        return "不能改写或停止别的角色的任务"
    return ""


def _artifact_refs(text: str) -> list[str]:
    refs: list[str] = []
    for m in _ARTIFACT_RE.finditer(text or ""):
        ref = m.group(1) or m.group(0)
        if ref not in refs:
            refs.append(ref)
    return refs[:10]


def make_receipt(ctrl: dict[str, Any], final_status: str, reply_text: str = "", leftover: str = "") -> dict[str, Any]:
    """执行层回执：只依据桥客户端上报的工具起止与收尾状态，不按工具名猜。"""
    started = int(ctrl.get("tools_started") or 0)
    done = int(ctrl.get("tools_done") or 0)
    in_flight = str(ctrl.get("in_flight") or "")
    if final_status == "done":
        state = "completed"
    elif final_status == "cancelled":
        state = "started" if in_flight else ("partial" if done else "not_started")
    else:
        state = "unknown"
    rec: dict[str, Any] = {
        "state": state, "meaning": MEANINGS[state], "bridge_status": final_status,
        "stop_requested": bool(ctrl.get("cancel_requested")), "tools_started": started, "tools_done": done,
        "in_flight": in_flight, "blocked_calls": int(ctrl.get("blocked") or 0), "done_tools": list(ctrl.get("done_tools") or [])[:MAX_TOOLS_KEPT],
        "kept_summary": bool(reply_text), "artifact_refs": _artifact_refs(reply_text),
        "goal_rev": int(ctrl.get("goal_rev") or 1), "finished_at": _now(),
    }
    if leftover:
        rec["stale"] = True
        rec["unconsumed_amend"] = leftover[:MAX_STEER]
    return interpret_receipt(rec)


def stale_stop_notice(rec: dict[str, Any]) -> str:
    """A stale completion is neither a cancellation receipt nor proof of when work finished."""
    if rec.get("state") == "completed" and rec.get("stale") is True and rec.get("stop_requested") is True:
        return "已记录叫停，但这不是停止确认。"
    return ""


def interpret_receipt(rec: dict[str, Any]) -> dict[str, Any]:
    """Read rules apply to stored receipts as well as newly created ones."""
    state = rec.get("state")
    if rec.get("stale") is True:
        rec.update(outcome="previous_goal", latest_goal="not_met_by_this_run",
                   meaning=stale_stop_notice(rec) + "执行已结束，但这是旧目标的回执；最新改口未生效，不能算新目标完成")
    elif state == "completed" and rec.get("stop_requested") is True:
        rec.update(outcome="completed_before_stop", latest_goal="unverified",
                   meaning="停止请求没有赶在执行结束前生效；回执只说明执行已结束，成果是否达标仍待核实")
    elif state == "completed":
        rec.update(outcome="completed", latest_goal="unverified",
                   meaning="执行已结束并返回回执；是否达成委托以交付成果为准")
    else:
        rec.update(outcome=state, latest_goal="not_met_by_this_run" if state == "not_started" else "unverified")
    return rec


async def steered_handoff(conn, run_id: int, started_at: datetime, steered: bool, duplicate: int | None) -> dict | None:
    """The caller holds the run FOR SHARE. Frontend delivery or ACK does not revise its original input."""
    # Legacy clients can clear pending_steer on delivery. An already committed owner receipt
    # is positive evidence only; not all inputs have one. Never copy the steer body.
    if not steered and not await conn.fetchval(
        """SELECT EXISTS (
               SELECT 1 FROM audit_log WHERE at >= $2 AND action IN ('chat_steer','butler_steer')
                 AND actor LIKE 'owner:%' AND actor NOT LIKE 'owner:viewer:%'
                 AND ok AND result @> '{"ok":true}' AND params->'run'=to_jsonb($1::bigint))""",
        run_id, started_at,
    ):
        return None
    error = "本轮另有插话，无法确认完整交接，本次未新建后台任务。"
    result = {"ok": False, "created": False, "reason": "turn_steered"}
    if duplicate is not None:
        result["existing_task_id"] = int(duplicate)
        error += "已有同一任务，不能确认已采纳插话。请核对原任务，不要重派。"
    else:
        error += "请结合原话和插话直接回应，不要重派或据此声称旧任务已改或已停。"
    return {**result, "error": error}


async def amend(conn: asyncpg.Connection, task_id: int, note: str, *, persona: str = "") -> dict[str, Any]:
    clean = (note or "").strip()
    if not clean:
        return {"ok": False, "error": "note 不能为空：写清楚要补充或修正什么"}
    row = await _lock(conn, task_id)
    if err := eligibility_error(row, persona):
        return {"ok": False, "error": err}
    ctrl = control_of(row["payload"])
    status = str(row["bridge_status"])
    if status not in ("pending", "claimed"):
        return {"ok": False, "error": "任务已经结束，改写没送到", "receipt": ctrl.get("receipt") or {"state": "unknown", "meaning": MEANINGS["unknown"]}}
    if ctrl.get("cancel_requested"):
        return {"ok": False, "error": "这个任务已经要求停止，不再接受改写"}
    joined = "\n".join(x for x in (str(ctrl.get("pending_steer") or ""), clean) if x)
    if len(joined) > MAX_STEER:
        return {"ok": False, "error": f"待送达的改写合计超过 {MAX_STEER} 字"}
    rev = int(ctrl.get("goal_rev") or 1) + 1
    ctrl.update(pending_steer=joined, goal_rev=rev)
    ctrl["amends"] = [*list(ctrl.get("amends") or [])[-9:], {"rev": rev, "note": clean[:300], "at": _now()}]
    await _save(conn, int(task_id), ctrl)
    when = "任务还没开工，开工时一并带上" if status == "pending" else "任务在跑，会在它下一个工具边界读到；已完成的部分保留"
    return {"ok": True, "task_id": int(task_id), "goal_rev": rev, "delivery": when,
            "note": "改写不保证追得上：如果它已经在写最终结果，结果会标成旧版并带回这句改写。"}


async def stop(conn: asyncpg.Connection, task_id: int, *, persona: str = "") -> dict[str, Any]:
    row = await _lock(conn, task_id)
    if err := eligibility_error(row, persona):
        return {"ok": False, "error": err}
    ctrl = control_of(row["payload"])
    status = str(row["bridge_status"])
    if status == "pending":
        ctrl.update(cancel_requested=True, cancel_at=_now())
        ctrl["receipt"] = make_receipt(ctrl, "cancelled")
        await _save(conn, int(task_id), ctrl)
        await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled', error='主人撤回了这件事', replied_at=now() WHERE id=$1", int(task_id))
        return {"ok": True, "task_id": int(task_id), "receipt": ctrl["receipt"]}
    if status != "claimed":
        return {"ok": False, "error": "任务已经结束，没有可停的", "receipt": ctrl.get("receipt") or {"state": "unknown", "meaning": MEANINGS["unknown"]}}
    if not ctrl.get("cancel_requested"):
        ctrl.update(cancel_requested=True, cancel_at=_now())
        await _save(conn, int(task_id), ctrl)
    in_flight = str(ctrl.get("in_flight") or "")
    return {"ok": True, "task_id": int(task_id), "state": "stopping",
            "meaning": "已记录停止请求，还不能确认执行已停。回执用 op='status' 查。"
                       + (f"「{in_flight}」已开始，尚未收到结束回执，这一步可能无法撤回。" if in_flight else "")}


async def status(conn: asyncpg.Connection, sealer: Sealer | None, task_id: int, *, persona: str = "") -> dict[str, Any]:
    row = await conn.fetchrow("SELECT id, task_kind, run_id, bridge_status, payload, reply, persona_id, replied_at FROM nijika_inbox WHERE id = $1", int(task_id))
    if err := eligibility_error(row, persona):
        return {"ok": False, "error": err}
    ctrl = control_of(row["payload"])
    st = str(row["bridge_status"])
    out: dict[str, Any] = {"ok": True, "task_id": int(task_id), "bridge_status": st, "goal_rev": int(ctrl.get("goal_rev") or 1),
                           "amends": list(ctrl.get("amends") or [])}
    if st in ("pending", "claimed"):
        out.update(state="queued" if st == "pending" else "running", stop_requested=bool(ctrl.get("cancel_requested")),
                   tools_done=int(ctrl.get("tools_done") or 0), in_flight=str(ctrl.get("in_flight") or ""))
        return out
    stored = ctrl.get("receipt")
    if isinstance(stored, dict) and stored:
        rec = dict(stored)
        out["receipt_stored"] = True
    else:
        rec = make_receipt(ctrl, st if st in ("done", "cancelled") else "error")
        # An older row may only contain an execution result. A read must not turn
        # that row into a newly finished task or imply a structured receipt exists.
        rec["finished_at"] = row["replied_at"].isoformat(timespec="seconds") if row["replied_at"] else None
        out["receipt_stored"] = False
    out["receipt"] = interpret_receipt(rec)
    raw = row["reply"]
    text = sealer.open(raw) if (raw and sealer is not None and sealer.ready) else (raw or "")
    if text:
        out["kept_summary"] = text[:2000]
        out["summary_note"] = "这是停下或完成时留下的合法摘要与产物引用，只供参考复用；不代表可以继续执行，也不改变任何删除或保存期限规则。"
    return out


def merge_on_claim(payload: Any, prompt: str) -> tuple[str, dict[str, Any] | None]:
    """排队时收到的改写：开工那一刻并进提示。返回新提示与要写回的 control（没有改写时 None）。"""
    ctrl = control_of(payload)
    pending = str(ctrl.get("pending_steer") or "").strip()
    if not pending:
        return prompt, None
    ctrl["pending_steer"] = ""
    ctrl["merged_on_claim_rev"] = int(ctrl.get("goal_rev") or 1)
    return f"{prompt}\n\n【主人在你开工前补充或修正了目标（第 {ctrl['merged_on_claim_rev']} 版，以此为准）】\n{pending}", ctrl


async def on_progress(conn: asyncpg.Connection, task_id: int, body: dict[str, Any]) -> tuple[bool, str]:
    """普通 progress：记工具起止，读停止与待送达的改写。只管没有前台回合的后台任务。"""
    async with conn.transaction():
        row = await conn.fetchrow(
            "SELECT payload->'control' AS c, bridge_status FROM nijika_inbox WHERE id = $1 AND task_kind <> 'user_chat' AND run_id IS NULL FOR UPDATE",
            int(task_id))
        if row is None:
            return False, ""
        ctrl = control_of({"control": row["c"] if not isinstance(row["c"], str) else json.loads(row["c"])})
        changed = False
        ts, td = body.get("tool_start"), body.get("tool_done")
        if isinstance(ts, dict):
            ctrl["tools_started"] = int(ctrl.get("tools_started") or 0) + 1
            ctrl["in_flight"] = str(ts.get("tool") or ts.get("name") or "tool")[:120]
            changed = True
        if isinstance(td, dict):
            name = str(td.get("tool") or td.get("name") or ctrl.get("in_flight") or "tool")[:120]
            ctrl["in_flight"] = ""
            if str(td.get("id") or "").startswith("blocked-"):   # 出口门禁拦下的调用（含撤回后被拦的）：没执行，不算完成
                ctrl["blocked"] = int(ctrl.get("blocked") or 0) + 1
            else:
                ctrl["tools_done"] = int(ctrl.get("tools_done") or 0) + 1
                ctrl["done_tools"] = [*list(ctrl.get("done_tools") or [])[-(MAX_TOOLS_KEPT - 1):], {"tool": name, "ok": bool(td.get("ok", True))}]
            changed = True
        cancel = bool(ctrl.get("cancel_requested"))
        steer = ""
        pending = str(ctrl.get("pending_steer") or "")
        if not cancel and pending and str(row["bridge_status"]) == "claimed":
            if body.get("steer_ack_mode"):
                steer = _subtract(pending, str(body.get("acked_steer") or ""))
            else:
                steer, ctrl["pending_steer"], changed = pending, "", True
        if changed:
            await _save(conn, int(task_id), ctrl)
    return cancel, steer


async def finish(conn: asyncpg.Connection, row: asyncpg.Record, raw_status: str, reply_text: str, body: dict[str, Any]) -> dict[str, Any] | None:
    """complete_task 里、同一事务内调用：写回执，算出没赶上的改写。返回回执（不归这里管的任务返回 None）。"""
    if str(row["task_kind"]) == "user_chat" or row["run_id"] is not None:
        return None
    ctrl = control_of(row["payload"])
    pending = str(ctrl.get("pending_steer") or "")
    parts = (str(body.get("unconsumed_steer") or "").strip(), _subtract(pending, str(body.get("acked_steer") or "").strip()) if pending else "")
    leftover = "\n".join(dict.fromkeys(line for part in parts for line in part.splitlines() if line.strip()))
    if not ctrl and not leftover and raw_status == "done":
        return None
    rec = make_receipt(ctrl, raw_status, reply_text, leftover if raw_status == "done" else "")
    ctrl.update(receipt=rec, pending_steer="")
    await _save(conn, int(row["id"]), ctrl)
    return rec


def stale_label(rec: dict[str, Any] | None) -> str:
    if not rec or not rec.get("stale"):
        return ""
    amend = " ".join(str(rec.get("unconsumed_amend") or "").split())[:80]
    return f"〔这是改目标之前那版的结果；{stale_stop_notice(rec)}后来补充的「{amend}」没赶上，还没生效〕\n"


async def merge_on_claim_db(conn: asyncpg.Connection, task_id: int, payload: Any, prompt: str) -> str:
    new_prompt, ctrl = merge_on_claim(payload, prompt)
    if ctrl is not None:
        await _save(conn, task_id, ctrl)
    return new_prompt
