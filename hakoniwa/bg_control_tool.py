"""hakoniwa_subconscious 的 op='amend' / 'stop' / 'status'：只给本人当面的前台回合，权限条件与派后台查办完全相同。"""

from __future__ import annotations

from typing import Any

from . import bg_control, bg_recall, commission_recall, dispatch_recall, nijika_bridge, persona_runtime
from .auth import Principal
from .nijika_mcp import check_nijika_scope

OPS = ("amend", "stop", "status")


async def control_op(st: Any, who: Principal, *, op: str, task_id: int, note: str = "",
                     origin_message_id: int = 0, query: str = "", source: str = "", previous_message: bool = False) -> dict[str, Any]:
    check_nijika_scope(who)
    if previous_message and (op != "status" or task_id or origin_message_id or query or note):
        raise ValueError("只读上一句不能与其他委托选择或操作混用")
    if op not in OPS:
        raise ValueError("op 只能是 dispatch、amend、stop 或 status")
    if op != "status" and (source or origin_message_id or query):
        raise ValueError("来源、原消息和查找词只用于只读 status")
    if op != "status" and (not task_id or int(task_id) <= 0):
        raise ValueError("task_id 要写派后台时拿到的那个任务号")
    turn_meta = nijika_bridge.current_mcp_turn_meta() or {}
    lane = str(turn_meta.get("lane") or "").strip().lower()
    if lane in ("bg", "subconscious"):
        return {"ok": False, "error": "后台回合不能改写、停止或查看别的后台任务"}
    meta_run_id, meta_task_id = turn_meta.get("run_id"), turn_meta.get("task_id")
    async with st.pool.acquire() as conn, conn.transaction():
        async def active_turn(run_id=meta_run_id):
            return await nijika_bridge.active_turn_context(
                conn, st.sealer, explicit_run_id=run_id, explicit_task_id=meta_task_id,
                lane=lane or None, who=who)

        def turn_error(tctx):
            if tctx.get("_invalid_turn"):
                return "当前回合已结束或上下文无效"
            if (tctx.get("scope") == "work" or tctx.get("caller_scopes") is not None
                    or str(tctx.get("actor") or "").startswith("key:") or tctx.get("trusted_input") is False):
                return "外部、工作分舱或非本人受限回合不能改写或停止后台任务"
            return None

        status_run_id = meta_run_id if isinstance(meta_run_id, int) else (
            await conn.fetchval("SELECT run_id FROM nijika_inbox WHERE id=$1 AND bridge_status='claimed'", meta_task_id)
            if isinstance(meta_task_id, int) else None)
        tctx = await active_turn()
        if error := turn_error(tctx):
            return {"ok": False, "error": error}
        persona = persona_runtime.PRIMARY_PERSONA_ID
        if isinstance(meta_run_id, int):
            persona = str(await conn.fetchval("SELECT persona_id FROM butler_runs WHERE id = $1", meta_run_id) or persona)
        if op != "status" and isinstance(status_run_id, int) and await conn.fetchval(
                """SELECT trigger='owner' AND persona_id='nijika'
                          AND (origin_thread_id IS NOT NULL OR origin_message_id IS NOT NULL)
                   FROM butler_runs WHERE id=$1""", status_run_id) is not False:
            # A task number from another conversation is not a selector here.
            # Direct management and older unbound runs retain their original controls.
            denied = {"ok": False, "error": "没能核对本对话里的原委托，没有改动。请回原对话核对，不要重派。"}
            origin = await bg_recall.owner_origin(conn, status_run_id)
            item = await dispatch_recall.claimed_item(conn, st.sealer, status_run_id, meta_task_id)
            if (not origin or item is None or tctx.get("no_observe")
                    or not await bg_recall.lock_control_target(conn, st.sealer, origin[0], int(task_id))):
                return denied
            if not await conn.fetchval(
                    """SELECT true FROM nijika_inbox n JOIN butler_runs r ON n.run_id=r.id
                       WHERE r.id=$1 AND ($2::bigint IS NULL OR n.id=$2) AND n.bridge_status='claimed'
                         AND n.task_kind='user_chat' AND n.sender='owner' FOR SHARE OF n,r SKIP LOCKED""",
                    status_run_id, meta_task_id):
                return denied
            latest = await active_turn(status_run_id)
            if (turn_error(latest) or latest.get("no_observe")
                    or origin != await bg_recall.owner_origin(conn, status_run_id)
                    or item != await dispatch_recall.claimed_item(conn, st.sealer, status_run_id, meta_task_id)):
                return denied
        if op == "amend":
            return await bg_control.amend(conn, int(task_id), note, persona=persona)
        if op == "stop":
            return await bg_control.stop(conn, int(task_id), persona=persona)
        if tctx.get("no_observe") or getattr(who, "via", None) == "viewer":
            return {"ok": False, "error": "当前回合不读取历史委托"}
        if isinstance(status_run_id, int):
            if origin := await bg_recall.owner_origin(conn, status_run_id):
                item = await dispatch_recall.claimed_item(conn, st.sealer, status_run_id, meta_task_id)
                if item is None:
                    return {"ok": False, "error": "当前页面对象无法核对，请重新打开对应事项。"}
                if previous_message:
                    origin_message_id = await commission_recall.previous_owner(
                        conn, st.sealer, *origin, status_run_id, meta_task_id)
                    if not origin_message_id:
                        return {"ok": False, "error": "不能核实紧邻上一句的原话关联，不要套用旧单。"}
                result = await commission_recall.read(
                    conn, st.sealer, thread_id=origin[0], current_message_id=origin[1],
                    task_id=int(task_id), origin_message_id=int(origin_message_id), query=query, source=source, selected_item=item,
                    blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None))
                # The requesting turn can also withdraw its read authority while
                # a provider is looking up an older commission.
                if await bg_recall.owner_origin(conn, status_run_id) != origin:
                    return {"ok": False, "error": "只在已确认的本人原对话中查找委托"}
                latest = await active_turn(status_run_id)
                if error := turn_error(latest):
                    return {"ok": False, "error": error}
                if latest.get("no_observe"):
                    return {"ok": False, "error": "当前回合不读取历史委托"}
                if item != await dispatch_recall.claimed_item(conn, st.sealer, status_run_id, meta_task_id):
                    return {"ok": False, "error": "当前页面对象已变化，不能沿用此前的查办结果。"}
                if previous_message and origin_message_id != await commission_recall.previous_owner(
                        conn, st.sealer, *origin, status_run_id, meta_task_id):
                    return {"ok": False, "error": "上一句的原话关联已无法核实，不能沿用查办结果。"}
                return result
        # Never turn a cancelled or unverifiable chat into a direct management read.
        if turn_meta or not task_id or origin_message_id or query or source:
            return {"ok": False, "error": "只在已确认的本人原对话中查找委托"}
        return await bg_control.status(conn, st.sealer, int(task_id), persona=persona)
