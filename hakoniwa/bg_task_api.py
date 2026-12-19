"""本人对话内对后台查办任务（subconscious）的直接停止接口。

复用既有 bg_recall.lock_control_target 归属核对与 bg_control.stop 诚实回执语义，
不绕过同对话/原委托/可观察性边界，不在未收到执行端回执前伪造已停止，
且只在释放数据库连接与事务锁之后再写审计日志，响应仅返回白名单公开字段。
"""

from __future__ import annotations

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import bg_control, bg_recall, http_core, persona_cards, persona_runtime, viewer


async def _parse_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("请求体需为有效 JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("请求体需为 JSON 对象")
    return data


def _public_receipt(rec: Any) -> dict[str, Any] | None:
    """只暴露对外安全的状态白名单，不透出 done_tools、内部路径或未消费改写原文。"""
    if not isinstance(rec, dict):
        return None
    out: dict[str, Any] = {}
    for key in ("state", "outcome", "meaning", "finished_at"):
        if rec.get(key) is not None:
            out[key] = rec[key]
    return out or None


async def api_stop_background_task(request: Request, who: Any) -> Response:
    """POST /api/chat/background-tasks/{task_id}/stop {thread_id} → 200 | 202 | 403 | 404 | 409。"""
    if getattr(who, "via", None) == "viewer" or not viewer.writes_allowed() or not persona_cards.owner_can_read(who):
        return http_core._json(403, {"ok": False, "stopped": False, "error": "仅本人会话可停止后台任务"})
    try:
        task_id = int(request.path_params["task_id"])
    except (KeyError, TypeError, ValueError):
        return http_core._json(400, {"ok": False, "stopped": False, "error": "任务编号无效"})
    if task_id <= 0:
        return http_core._json(400, {"ok": False, "stopped": False, "error": "任务编号无效"})

    body = await _parse_json_body(request)
    raw_tid = body.get("thread_id")
    if isinstance(raw_tid, bool) or raw_tid in (None, ""):
        return http_core._json(400, {"ok": False, "stopped": False, "error": "缺少当前对话编号 thread_id"})
    try:
        thread_id = int(raw_tid)
    except (TypeError, ValueError):
        return http_core._json(400, {"ok": False, "stopped": False, "error": "thread_id 无效"})
    if thread_id <= 0:
        return http_core._json(400, {"ok": False, "stopped": False, "error": "thread_id 无效"})

    st = http_core.state
    reject_code = 0
    reject_reason = ""
    reject_msg = ""
    res: dict[str, Any] | None = None

    async with st.pool.acquire() as conn:
        if not await persona_cards.can_read_thread(conn, who, thread_id):
            reject_code, reject_reason, reject_msg = 404, "thread_forbidden", "没有这段对话"
        else:
            async with conn.transaction():
                allowed = await bg_recall.lock_control_target(conn, st.sealer, thread_id, task_id)
                if not allowed:
                    reject_code, reject_reason, reject_msg = 404, "origin_unverified", "没能核对本对话里的原委托，未做改动"
                else:
                    res = await bg_control.stop(conn, task_id, persona=persona_runtime.PRIMARY_PERSONA_ID)

    # 释放连接与事务锁后再写审计日志，避免高并发拒绝时二次取连接池造成死锁/耗尽。
    if reject_code:
        await http_core.audit(who, "bg_task_stop", {"task_id": task_id, "thread_id": thread_id}, {"ok": False, "error": reject_reason}, ok=False)
        return http_core._json(reject_code, {"ok": False, "stopped": False, "error": reject_msg})

    assert res is not None
    pub_receipt = _public_receipt(res.get("receipt"))
    if res.get("ok"):
        if pub_receipt and pub_receipt.get("state") == "not_started":
            await http_core.audit(who, "bg_task_stop", {"task_id": task_id, "thread_id": thread_id}, {"ok": True, "state": "not_started"}, ok=True)
            return http_core._json(200, {
                "ok": True,
                "task_id": task_id,
                "stopped": True,
                "state": "not_started",
                "detail": str(pub_receipt.get("meaning") or "已取消，未执行"),
                "receipt": pub_receipt,
            })
        await http_core.audit(who, "bg_task_stop", {"task_id": task_id, "thread_id": thread_id}, {"ok": True, "state": "stopping"}, ok=True)
        return http_core._json(202, {
            "ok": True,
            "task_id": task_id,
            "stopped": False,
            "state": "stopping",
            "cancel_requested": True,
            "detail": "已记录停止请求，等待后台回执",
        })

    err = str(res.get("error") or "任务已结束或无法停止")
    await http_core.audit(who, "bg_task_stop", {"task_id": task_id, "thread_id": thread_id}, {"ok": False, "error": err}, ok=False)
    return http_core._json(409, {
        "ok": False,
        "task_id": task_id,
        "stopped": False,
        "error": err,
        **({"receipt": pub_receipt} if pub_receipt else {}),
    })


def routes() -> list[Route]:
    guard = http_core.api("sealed", owner_only=True)
    return [
        Route("/api/chat/background-tasks/{task_id:int}/stop", guard(api_stop_background_task), methods=["POST"]),
    ]
