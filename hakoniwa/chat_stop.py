"""Honest stop/cancel coordination for plain_chat runs.

Never fabricates a `stopped` / `cancelled` terminal state when `brain.cancel` fails,
returns False while still running, or while the backend run is still executing.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from starlette.responses import Response

from . import chat_tasks, http_core

log = logging.getLogger("hakoniwa.chat_stop")

CANCEL_SEND_FAILED_TEXT = "停止请求未能送达，后台可能仍在运行"
CANCEL_NOT_ACCEPTED_TEXT = "后台未确认接受停止请求，可能仍在运行"
RUN_MISSING_TEXT = "后台记录缺失，无法确认是否已停止"
STOPPING_DETAIL_TEXT = "已发出停止指令，正在等待后台安全收尾"


def resolve_cancel_inflight(job: Any, result: tuple[bool, str]) -> None:
    fut = getattr(job, "cancel_inflight", None)
    if fut is not None and not fut.done():
        fut.set_result(result)
    job.cancel_inflight = None


async def detach_if_started(job: Any) -> bool:
    """If a backend run is already bound (in memory or in DB), keep message streaming and close observer only."""
    if job.run_id is None and getattr(job, "pool", None) is not None:
        try:
            async with job.pool.acquire() as c:
                db_rid = await c.fetchval("SELECT run_id FROM chat_messages WHERE id=$1", job.message_id)
            if db_rid is not None:
                job.run_id = int(db_rid)
        except Exception:  # noqa: BLE001 — DB unreadable: cannot prove run never started, detach conservatively
            log.warning("chat: could not verify run_id on observer exit (message %s), detaching", job.message_id, exc_info=True)
            resolve_cancel_inflight(job, (False, CANCEL_SEND_FAILED_TEXT))
            job.close()
            return True
    if job.run_id is not None:
        resolve_cancel_inflight(job, (False, CANCEL_SEND_FAILED_TEXT))
        job.close()
        return True
    return False


async def attempt_live_cancel(brain: Any, job: Any) -> bool:
    """Invoke `brain.cancel(job.run_id)` once; verify boolean return and never fabricate stop."""
    try:
        accepted = await brain.cancel(job.run_id)
    except Exception:  # noqa: BLE001 — 取消没发出去绝不能伪造已停止
        log.exception("chat: could not cancel run %s (message %s)", job.run_id, job.message_id)
        job.cancel_error = CANCEL_SEND_FAILED_TEXT
        job.stop_requested = False
        resolve_cancel_inflight(job, (False, CANCEL_SEND_FAILED_TEXT))
        return False
    if accepted:
        job.cancel_sent = True
        job.cancel_error = ""
        resolve_cancel_inflight(job, (True, ""))
        return True
    # brain.cancel returned False: inspect real run status before deciding.
    try:
        run = await brain.result(job.run_id)
    except Exception:  # noqa: BLE001
        run = None
    if run is not None and run.get("status") != "running":
        job.cancel_error = ""
        resolve_cancel_inflight(job, (True, ""))
        return True
    job.cancel_error = CANCEL_NOT_ACCEPTED_TEXT
    job.stop_requested = False
    resolve_cancel_inflight(job, (False, CANCEL_NOT_ACCEPTED_TEXT))
    return False


def cancel_status_override(job: Any) -> str | None:
    if job.cancel_error:
        return "停止请求未确认，她可能仍在运行…"
    if job.stop_requested and job.cancel_sent:
        return "正在等待她停下…"
    return None


async def stop_message(
    st: Any,
    who: Any,
    mid: int,
    *,
    job: Any,
    known_run_id: int | None = None,
    stop_wait: float,
    stop_grace: float,
    not_found_fn: Any,
    reconcile_run_fn: Any,
) -> Response:
    prior_cancel_sent = False
    eff_known_run_id = known_run_id if known_run_id is not None else (getattr(job, "run_id", None) if job is not None else None)
    if job is not None and not job.finished and not getattr(job, "closed", False):
        obs_closed = getattr(job, "observer_closed", None)
        if not job.cancel_sent:
            fut = job.cancel_inflight
            if fut is None or fut.done():
                fut = asyncio.get_running_loop().create_future()
                job.cancel_inflight = fut
                job.cancel_error = ""
                job.request_stop()
            wait_settled = asyncio.create_task(job.settled.wait())
            wait_closed = asyncio.create_task(obs_closed.wait()) if obs_closed is not None else None
            waiters: set[Any] = {wait_settled, fut}
            if wait_closed is not None:
                waiters.add(wait_closed)
            try:
                await asyncio.wait(waiters, timeout=stop_wait, return_when=asyncio.FIRST_COMPLETED)
            finally:
                wait_settled.cancel()
                if wait_closed is not None:
                    wait_closed.cancel()
            if not job.settled.is_set() and (job.closed or (obs_closed is not None and obs_closed.is_set())):
                # Observer exited without finalizing: fall through to detached DB/brain reconciliation
                prior_cancel_sent = bool(job.cancel_sent)
            elif fut.done():
                ok, err = fut.result()
                if not ok and not job.settled.is_set():
                    await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": False, "error": err}, ok=False)
                    return http_core._json(502, {"ok": False, "stopped": False, "error": "cancel_failed", "detail": err})
            elif not job.settled.is_set() and not job.cancel_sent:
                await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": False, "error": CANCEL_SEND_FAILED_TEXT}, ok=False)
                return http_core._json(502, {"ok": False, "stopped": False, "error": "cancel_failed", "detail": CANCEL_SEND_FAILED_TEXT})

        if not (not job.settled.is_set() and (job.closed or (obs_closed is not None and obs_closed.is_set()))):
            if not job.settled.is_set():
                wait_settled2 = asyncio.create_task(job.settled.wait())
                wait_closed2 = asyncio.create_task(obs_closed.wait()) if obs_closed is not None else None
                waiters2: set[Any] = {wait_settled2}
                if wait_closed2 is not None:
                    waiters2.add(wait_closed2)
                try:
                    await asyncio.wait(waiters2, timeout=min(stop_wait, stop_grace), return_when=asyncio.FIRST_COMPLETED)
                finally:
                    wait_settled2.cancel()
                    if wait_closed2 is not None:
                        wait_closed2.cancel()
            if job.settled.is_set() and getattr(job, "final_status", ""):
                final_st = str(job.final_status)
                if final_st == "stopped":
                    await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True})
                    return http_core._json(200, {"ok": True})
                await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True, "stopped": False, "status": final_st})
                return http_core._json(200, {"ok": True, "stopped": False, "status": final_st})
            if not (job.closed or (obs_closed is not None and obs_closed.is_set())):
                log.warning("chat: stop acknowledged, awaiting backend exit (message %s)", mid)
                await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True, "stopped": False, "status": "stopping"})
                return http_core._json(
                    202,
                    {"ok": True, "stopped": False, "status": "stopping", "cancel_requested": True, "detail": STOPPING_DETAIL_TEXT},
                )
            prior_cancel_sent = bool(job.cancel_sent)
        if eff_known_run_id is None and getattr(job, "run_id", None) is not None:
            eff_known_run_id = job.run_id

    async with st.pool.acquire() as c, c.transaction():
        # 严守 thread → message 锁序，彻底消除与 start_turn 的交叉死锁（红队 P0-4）
        tid_lock = await c.fetchval("SELECT thread_id FROM chat_messages WHERE id=$1", mid)
        if tid_lock is not None:
            await c.execute("SELECT id FROM chat_threads WHERE id=$1 FOR UPDATE", tid_lock)
        row = await c.fetchrow(
            "SELECT id, thread_id, parent_id, role, status, run_id, parts FROM chat_messages WHERE id=$1 FOR UPDATE",
            mid,
        )
        if row is None or row["role"] != "assistant":
            return not_found_fn("没有这条回答")
        status_now = row["status"]
        run_id = row["run_id"]
        if run_id is None and eff_known_run_id is not None:
            run_id = int(eff_known_run_id)
            await c.execute("UPDATE chat_messages SET run_id=$2 WHERE id=$1 AND run_id IS NULL", mid, run_id)
        if status_now == "streaming" and run_id is None:
            await c.execute("UPDATE chat_messages SET status='stopped', finished_at=now() WHERE id=$1 AND status='streaming'", mid)
            await chat_tasks.on_turn_settled(c, st.sealer, thread_id=row["thread_id"], message_id=mid, final_status="stopped")
            status_now = "stopped"
    if status_now != "streaming":
        if status_now == "stopped":
            await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True})
            return http_core._json(200, {"ok": True})
        await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True, "stopped": False, "status": status_now})
        return http_core._json(200, {"ok": True, "stopped": False, "status": status_now})

    try:
        accepted = await st.brain.cancel(run_id)
    except Exception:  # noqa: BLE001
        log.exception("chat: api_stop could not cancel detached run %s (message %s)", run_id, mid)
        await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": False, "error": "cancel_failed"}, ok=False)
        return http_core._json(502, {"ok": False, "stopped": False, "error": "cancel_failed", "detail": CANCEL_SEND_FAILED_TEXT})

    run = await st.brain.result(run_id)
    if run is None:
        await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": False, "error": "run_missing"}, ok=False)
        return http_core._json(502, {"ok": False, "stopped": False, "error": "run_missing", "detail": RUN_MISSING_TEXT})
    if run.get("status") == "running":
        if not accepted and not prior_cancel_sent:
            await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": False, "error": "cancel_not_accepted"}, ok=False)
            return http_core._json(
                502,
                {"ok": False, "stopped": False, "error": "cancel_not_accepted", "detail": CANCEL_NOT_ACCEPTED_TEXT},
            )
        await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True, "stopped": False, "status": "stopping"})
        return http_core._json(
            202,
            {"ok": True, "stopped": False, "status": "stopping", "cancel_requested": True, "detail": STOPPING_DETAIL_TEXT},
        )

    final_status = await reconcile_run_fn(st, row, run)
    if final_status == "stopped":
        await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True, "status": "stopped"})
        return http_core._json(200, {"ok": True})
    detail = "该轮已完成，已保留完整回答" if final_status == "done" else "该轮已结束，已保留原始执行状态"
    await http_core.audit(who, "chat_stop", {"message": mid}, {"ok": True, "stopped": False, "status": final_status})
    return http_core._json(200, {"ok": True, "stopped": False, "status": final_status, "detail": detail})
