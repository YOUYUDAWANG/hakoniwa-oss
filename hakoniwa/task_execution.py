"""Phase B（B2b）：任务执行器持久化绑定、统一状态结算与诚实双端停止协调器。

R2 红队加固硬不变量（P0-02/03/04/05/06、P1-04、P2-02）：
1. 固定全局锁序：所有跨表路径严格按 chat_threads (FOR UPDATE) -> task_executions (ORDER BY id ASC FOR UPDATE) -> task_receipts 加锁，杜绝死锁；
2. 正向证据才允许 done：必须同时满足 聊天终态=='done' AND 全部必要执行器=='done' AND 无开放审批 AND 无 resume_pending AND 无停止意图 AND 无 reconciling/active 执行器；聊天失败后即使工坊成功也绝不可结算 done；
3. 同代终态不可逆 + 回执冲突强一致：同 generation 一旦进入 done/failed/stopped，任何迟到回调（含 running/waiting_user/异终态）一律锁定不覆盖；唯一约束冲突时必须核对胜出回执与线程终态一致，否则回滚；
4. 自动交付真实阶段单源映射：develop/review/fix/recheck/second/accept 全部映射 running（或 waiting_user）；仅根委托最终 done 才结算 done；未识别阶段进入 reconciling；
5. 诚实停止与启动对账：无 ID 的 starting 执行器停止时转 reconciling 待原生账本对账；发完 interrupt RPC 后进入 stopping 返回 202，仅权威终态确认后结算 stopped。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

import asyncpg

from . import streams, task_artifacts, task_reliability, workshop_state
from .seal import Sealer

log = logging.getLogger("hakoniwa.task_execution")

ACTIVE_EXEC_STATUSES: frozenset[str] = frozenset({"starting", "running", "stopping"})
RECONCILING_EXEC_STATUSES: frozenset[str] = frozenset({"reconciling"})
WAITING_EXEC_STATUSES: frozenset[str] = frozenset({"waiting_user"})
TERMINAL_EXEC_STATUSES: frozenset[str] = frozenset({"done", "failed", "stopped"})
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"done", "failed", "stopped"})

# 自动交付真实阶段集合（严格对齐 hakoniwa/workshop_delivery.py）
_DELIVERY_RUNNING_PHASES: frozenset[str] = frozenset({
    "queued", "running", "develop", "developing", "review", "reviewing",
    "fix", "fixing", "recheck", "rechecking", "second", "accept", "verifying",
})
_DELIVERY_WAITING_PHASES: frozenset[str] = frozenset({"waiting", "waiting_user"})
_DELIVERY_DONE_PHASES: frozenset[str] = frozenset({"done"})
_DELIVERY_FAILED_PHASES: frozenset[str] = frozenset({"failed", "rejected", "verify_failed", "error"})
_DELIVERY_STOPPED_PHASES: frozenset[str] = frozenset({"stopped", "cancelled", "canceled", "aborted", "interrupted"})

_EVENT_SEQ_LOCK = threading.Lock()
_EVENT_SEQ = 0
_KETTU_HOOKS: dict[str, Any] = {}


def register_kettu_hooks(
    *,
    revoke_queued_start_rpcs_fn: Any = None,
    find_delivery_session_in_snapshot_fn: Any = None,
) -> None:
    if callable(revoke_queued_start_rpcs_fn):
        _KETTU_HOOKS["revoke_queued_start_rpcs"] = revoke_queued_start_rpcs_fn
    if callable(find_delivery_session_in_snapshot_fn):
        _KETTU_HOOKS["find_delivery_session_in_snapshot"] = find_delivery_session_in_snapshot_fn


def next_tasks_event_version() -> int:
    """带毫秒时间戳底板的单调递增版本序号：跨服务重启绝不归零，同毫秒严格递增（P2-02）。"""
    global _EVENT_SEQ
    with _EVENT_SEQ_LOCK:
        now_ms = int(time.time() * 1000)
        _EVENT_SEQ = max(_EVENT_SEQ + 1, now_ms)
        return _EVENT_SEQ


def publish_tasks_changed_after_commit(reason: str = "update", thread_id: int | None = None) -> None:
    """在最外层事务提交后发布内容无关的失效信号，仅带单调版本序号防前端倒序覆盖（P2-02，零敏感信息）。"""
    del reason, thread_id
    streams.publish_space_event("tasks_changed", {
        "type": "tasks_changed",
        "version": next_tasks_event_version(),
    })


def _map_workshop_status(raw_status: str, *, delivery_phase: str = "", waiting: bool = False) -> str:
    """将直连工坊或自动交付真实阶段映射为执行器权威状态；未知阶段一律进 reconciling，绝不误判 done。"""
    st = str(raw_status or "").strip().lower()
    dp = str(delivery_phase or "").strip().lower()

    if dp:
        if waiting and dp not in _DELIVERY_DONE_PHASES and dp not in _DELIVERY_FAILED_PHASES and dp not in _DELIVERY_STOPPED_PHASES:
            return "waiting_user"
        if dp in _DELIVERY_RUNNING_PHASES:
            return "running"
        if dp in _DELIVERY_WAITING_PHASES:
            return "waiting_user"
        if dp == "blocked":
            return "waiting_user" if waiting else "failed"
        if dp in _DELIVERY_DONE_PHASES:
            return "done"
        if dp in _DELIVERY_FAILED_PHASES:
            return "failed"
        if dp in _DELIVERY_STOPPED_PHASES:
            return "stopped"
        return "reconciling"

    if waiting and st not in ("done", "completed", "failed", "error", "stopped", "cancelled", "interrupted"):
        return "waiting_user"
    if st in ("queued", "running", "starting", "in_progress", "active", "develop", "review", "fix", "recheck", "second", "accept"):
        return "running"
    if st in ("waiting", "waiting_user", "needs_approval", "blocked", "input_required"):
        return "waiting_user"
    if st in ("done", "completed", "accepted", "verified", "finished"):
        return "done"
    if st in ("failed", "error", "rejected", "crashed", "verify_failed"):
        return "failed"
    if st in ("stopped", "cancelled", "canceled", "aborted", "interrupted"):
        return "stopped"
    if st in ("unknown", "quarantined", "reconciling", "uncertain", "timeout"):
        return "reconciling"
    return "reconciling"


async def resolve_task_for_inbox(
    conn: asyncpg.Connection,
    inbox_id: int,
    *,
    lock_thread: bool = False,
) -> dict[str, Any] | None:
    """根据 nijika_inbox.id 查找其所属任务次对话与当前代际（R7 P0-04：支持按全局锁序先锁 chat_threads FOR UPDATE）。"""
    raw = await conn.fetchrow(
        "SELECT id, run_id, payload #>> '{context,chat_thread_id}' AS tid FROM nijika_inbox WHERE id = $1",
        int(inbox_id),
    )
    if raw is None or not raw["tid"] or not str(raw["tid"]).isdigit():
        return None
    tid = int(raw["tid"])
    lock_sql = " FOR UPDATE" if lock_thread else ""
    trow = await conn.fetchrow(
        f"""SELECT id, thread_kind, archived, task_generation, task_status,
                   task_stop_requested_at, task_active_message_id
              FROM chat_threads WHERE id = $1{lock_sql}""",
        tid,
    )
    if trow is None or str(trow["thread_kind"] or "") != "task":
        return None
    active_mid = int(trow["task_active_message_id"]) if trow["task_active_message_id"] is not None else None
    active_run_id: int | None = None
    active_turn_gen: int | None = None
    active_turn_run_id: int | None = None
    if active_mid is not None:
        ar = await conn.fetchval("SELECT run_id FROM chat_messages WHERE id = $1", active_mid)
        active_run_id = int(ar) if ar is not None else None
        at_row = await conn.fetchrow(
            "SELECT task_generation, run_id FROM task_turns WHERE task_thread_id = $1 AND assistant_message_id = $2",
            tid, active_mid,
        )
        if at_row is not None:
            active_turn_gen = int(at_row["task_generation"])
            active_turn_run_id = int(at_row["run_id"]) if at_row["run_id"] is not None else None
    src_run_id = int(raw["run_id"]) if raw["run_id"] is not None else None
    src_turn_asst_id: int | None = None
    src_turn_gen: int | None = None
    if src_run_id is not None:
        st_row = await conn.fetchrow(
            """SELECT assistant_message_id, task_generation
                 FROM task_turns
                WHERE task_thread_id = $1 AND run_id = $2
                ORDER BY id DESC LIMIT 1""",
            tid, src_run_id,
        )
        if st_row is not None:
            src_turn_asst_id = int(st_row["assistant_message_id"])
            src_turn_gen = int(st_row["task_generation"])
    return {
        "task_thread_id": int(trow["id"]),
        "archived": bool(trow["archived"]),
        "task_generation": int(trow["task_generation"] or 0),
        "task_status": str(trow["task_status"] or ""),
        "task_stop_requested_at": trow["task_stop_requested_at"],
        "task_active_message_id": active_mid,
        "active_run_id": active_run_id,
        "active_turn_generation": active_turn_gen,
        "active_turn_run_id": active_turn_run_id,
        "source_inbox_id": int(raw["id"]),
        "source_run_id": src_run_id,
        "source_turn_assistant_id": src_turn_asst_id,
        "source_turn_generation": src_turn_gen,
    }


def _check_launch_row_authorized(row: Any) -> tuple[bool, bool, str]:
    """统一核验 task_executions + chat_threads + chat_messages + nijika_inbox 的持久化开工许可。
    返回 (authorized, stopped_flag, reason)。"""
    if (
        row["stop_requested_at"] is not None
        or str(row["execution_status"] or "") in ("stopping", "stopped")
        or row["task_stop_requested_at"] is not None
        or str(row["task_status"] or "") == "stopped"
    ):
        return False, True, "stopped_by_user"
    if (
        str(row["execution_status"] or "") == "failed"
        or bool(row["archived"])
        or str(row["task_status"] or "") in TERMINAL_TASK_STATUSES
    ):
        return False, False, "thread_terminal_or_archived"
    t_gen = int(row["thread_gen"] or 0)
    e_gen = int(row["exec_gen"] or 0)
    e_eff_gen = int(row["exec_eff_gen"] or e_gen)
    if e_gen != t_gen or e_eff_gen != t_gen:
        return False, False, "stale_generation"
    # R8 P1-02 / R9 P1-04：活动 assistant 尚未绑定 run、task_turns 缺失或代际不符、或来源 run/inbox 与当前活动回合不一致 -> 一律拒发！
    if row["task_active_message_id"] is None or row["active_run_id"] is None:
        return False, False, "active_run_unbound"
    if row["active_turn_gen"] is None or int(row["active_turn_gen"]) != t_gen:
        return False, False, "active_turn_mismatch"
    if row["active_turn_run_id"] is not None and int(row["active_turn_run_id"]) != int(row["active_run_id"]):
        return False, False, "active_turn_run_mismatch"
    if row["source_run_id"] is None or int(row["source_run_id"]) != int(row["active_run_id"]):
        return False, False, "stale_source_run"
    if row["source_inbox_id"] is not None:
        if (
            row["inbox_status"] is None
            or str(row["inbox_status"]) != "claimed"
            or row["inbox_run_id"] is None
            or int(row["inbox_run_id"]) != int(row["active_run_id"])
        ):
            return False, False, "stale_source_inbox"
    return True, False, ""


async def is_launch_authorized(conn: asyncpg.Connection, *, launch_request_id: str) -> bool:
    """R7 P0-04 / R8 P1-02 / R9 P1-04：发送外部工坊 RPC 或登记 watch 前再次核验持久化启动许可、task_turns 归属、活动 run 与代际一致性。"""
    req = str(launch_request_id or "").strip()
    if not req:
        return True
    row = await conn.fetchrow(
        """SELECT e.execution_status, e.stop_requested_at,
                  e.task_generation AS exec_gen, e.effective_generation AS exec_eff_gen,
                  e.source_run_id, e.source_inbox_id,
                  t.archived, t.task_status, t.task_stop_requested_at,
                  t.task_generation AS thread_gen, t.task_active_message_id,
                  m.run_id AS active_run_id,
                  tt.task_generation AS active_turn_gen, tt.run_id AS active_turn_run_id,
                  i.bridge_status AS inbox_status, i.run_id AS inbox_run_id
           FROM task_executions e
           JOIN chat_threads t ON t.id = e.task_thread_id
           LEFT JOIN chat_messages m ON m.id = t.task_active_message_id
           LEFT JOIN task_turns tt ON tt.task_thread_id = t.id AND tt.assistant_message_id = t.task_active_message_id
           LEFT JOIN nijika_inbox i ON i.id = e.source_inbox_id
           WHERE e.launch_request_id = $1""",
        req,
    )
    if row is None:
        return True
    ok, _stopped, _reason = _check_launch_row_authorized(row)
    return ok


async def authorize_delivery_store(
    conn: asyncpg.Connection,
    *,
    launch_request_id: str,
    workshop_root_id: str = "",
    lock_inbox: bool = False,
    is_claim: bool = False,
) -> dict[str, Any]:
    """R9 P0-03：自动交付领取（op='claim'）及阶段推进（_store）前，按固定全局锁序
    chat_threads (FOR UPDATE) -> nijika_inbox (可选 FOR UPDATE) -> task_executions (FOR UPDATE)
    核验任务停止/归档/终态及执行器责任归属（允许合法后台交付跨聊天回合运行，不强求 inbox='claimed'）。"""
    lreq = str(launch_request_id or "").strip()
    wroot = str(workshop_root_id or "").strip()
    if not lreq and not wroot:
        return {"authorized": True, "task_linked": False}
    meta = await conn.fetchrow(
        """SELECT id, task_thread_id, source_inbox_id
             FROM task_executions
            WHERE ($1 <> '' AND launch_request_id = $1)
               OR ($2 <> '' AND (workshop_root_id = $2 OR workshop_thread_id = $2))
            ORDER BY id DESC LIMIT 1""",
        lreq,
        wroot,
    )
    if meta is None:
        return {"authorized": True, "task_linked": False}
    tid = int(meta["task_thread_id"])
    eid = int(meta["id"])
    src_inbox = meta["source_inbox_id"]
    await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
    if lock_inbox and src_inbox is not None:
        await conn.fetchrow("SELECT id FROM nijika_inbox WHERE id = $1 FOR UPDATE", int(src_inbox))
    row = await conn.fetchrow(
        """SELECT e.id, e.execution_status, e.stop_requested_at, e.superseded_by_execution_id,
                  t.archived, t.task_status, t.task_stop_requested_at
             FROM task_executions e
             JOIN chat_threads t ON t.id = e.task_thread_id
            WHERE e.id = $1
            FOR UPDATE OF e""",
        eid,
    )
    if row is None:
        return {"authorized": False, "task_linked": True, "stopped": False, "reason": "execution_missing"}
    is_stopped = (
        row["stop_requested_at"] is not None
        or str(row["execution_status"] or "") in ("stopping", "stopped")
        or row["task_stop_requested_at"] is not None
        or str(row["task_status"] or "") == "stopped"
    )
    if is_stopped:
        # R10 P0-03：仅做授权判定，绝不在未锁最新 watch 前直接把执行器标 stopped！
        # 需由调用方在同一事务锁定最新 nijika_watches 并确认未认领/无 session/无 start_unconfirmed 后，
        # 再调用 confirm_unclaimed_delivery_stopped()！
        return {
            "authorized": False,
            "task_linked": True,
            "stopped": True,
            "reason": "stopped_by_user",
            "execution_id": eid,
            "task_thread_id": tid,
        }
    if (
        bool(row["archived"])
        or str(row["task_status"] or "") in TERMINAL_TASK_STATUSES
        or row["superseded_by_execution_id"] is not None
        or str(row["execution_status"] or "") in ("done", "failed", "stopped")
    ):
        return {
            "authorized": False,
            "task_linked": True,
            "stopped": False,
            "reason": "execution_inactive",
            "execution_id": eid,
            "task_thread_id": tid,
        }
    return {"authorized": True, "task_linked": True, "execution_id": eid, "task_thread_id": tid}


async def confirm_unclaimed_delivery_stopped(
    conn: asyncpg.Connection,
    *,
    execution_id: int,
) -> bool:
    """R10 P0-03：仅在已持锁确认最新 watch 尚未认领、无 session 且无 start_unconfirmed 后调用，安全收敛执行器为 stopped。"""
    res = await conn.execute(
        """UPDATE task_executions
              SET execution_status = 'stopped',
                  last_observed_at = now(),
                  revision = revision + 1,
                  updated_at = now()
            WHERE id = $1 AND execution_status NOT IN ('done', 'failed', 'stopped')""",
        int(execution_id),
    )
    return res == "UPDATE 1"


async def is_delivery_claim_authorized_readonly(
    conn: asyncpg.Connection,
    *,
    launch_request_id: str,
    workshop_root_id: str = "",
) -> bool:
    """供 _claim(peek=True) 过滤已停止/已终态任务关联的自动交付委托（无锁只读快筛）。"""
    lreq = str(launch_request_id or "").strip()
    wroot = str(workshop_root_id or "").strip()
    if not lreq and not wroot:
        return True
    row = await conn.fetchrow(
        """SELECT e.execution_status, e.stop_requested_at, e.superseded_by_execution_id,
                  t.archived, t.task_status, t.task_stop_requested_at
             FROM task_executions e
             JOIN chat_threads t ON t.id = e.task_thread_id
            WHERE ($1 <> '' AND e.launch_request_id = $1)
               OR ($2 <> '' AND (e.workshop_root_id = $2 OR e.workshop_thread_id = $2))
            ORDER BY e.id DESC LIMIT 1""",
        lreq,
        wroot,
    )
    if row is None:
        return True
    return not (
        row["stop_requested_at"] is not None
        or row["task_stop_requested_at"] is not None
        or bool(row["archived"])
        or row["superseded_by_execution_id"] is not None
        or str(row["task_status"] or "") in TERMINAL_TASK_STATUSES
        or str(row["execution_status"] or "") in ("stopping", "stopped", "failed", "done")
    )


RETRYABLE_FAILED_LIMIT = 20
_RETRYABLE_ENVIRONMENTS: frozenset[str] = frozenset({"kettu-studio"})
_RETRYABLE_EXECUTION_KINDS: frozenset[str] = frozenset({"kettu_delivery", "kettu_direct"})


def _serialize_retryable_failed_execution(r: Any, sealer: Sealer) -> dict[str, Any]:
    """R10 P2-01：统一失败执行器可重试资格判定与序列化（单线程、批量、工坊概览与单工坊详情共用）。"""
    tk = str(r["target_key"] or "").strip()
    env_id = str(r["environment_id"] or "").strip()
    exec_kind = str(r["execution_kind"] or "").strip()
    blocked_reason = ""
    if not tk:
        blocked_reason = "missing_target_key"
    elif env_id not in _RETRYABLE_ENVIRONMENTS:
        blocked_reason = "unsupported_environment"
    elif exec_kind not in _RETRYABLE_EXECUTION_KINDS:
        blocked_reason = "unsupported_execution_kind"
    summary = ""
    if r["summary_sealed"]:
        try:
            summary = sealer.open(r["summary_sealed"])
        except Exception:  # noqa: BLE001
            summary = ""
    return {
        "execution_id": int(r["id"]),
        "workshop_thread_id": str(r["workshop_thread_id"] or r["workshop_root_id"] or ""),
        "workshop_root_id": str(r["workshop_root_id"] or ""),
        "launch_request_id": str(r["launch_request_id"] or ""),
        "environment_id": env_id,
        "execution_kind": exec_kind,
        "target_key": tk,
        "summary": summary,
        "task_generation": int(r["task_generation"] or 0),
        "can_retry": blocked_reason == "",
        "retry_blocked_reason": blocked_reason,
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] is not None else None,
    }


async def list_retryable_failed_executions(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
) -> list[dict[str, Any]]:
    """R9 P1-02 / R10 P2-01：向任务/工坊业务层返回当前任务内可显式重试的失败工坊执行器列表，供调用方直接取得 supersedes_execution_id。"""
    rows = await conn.fetch(
        """SELECT id, task_generation, environment_id, execution_kind, launch_request_id,
                  workshop_thread_id, workshop_root_id, target_key, summary_sealed, updated_at
             FROM task_executions
            WHERE task_thread_id = $1
              AND execution_status = 'failed'
              AND superseded_by_execution_id IS NULL
            ORDER BY id DESC
            LIMIT $2""",
        int(task_thread_id),
        RETRYABLE_FAILED_LIMIT,
    )
    return [_serialize_retryable_failed_execution(r, sealer) for r in rows]


async def list_retryable_failed_executions_batch(
    conn: asyncpg.Connection,
    sealer: Sealer,
    task_thread_ids: list[int],
) -> dict[int, list[dict[str, Any]]]:
    if not task_thread_ids:
        return {}
    rows = await conn.fetch(
        """SELECT id, task_thread_id, task_generation, environment_id, execution_kind, launch_request_id,
                  workshop_thread_id, workshop_root_id, target_key, summary_sealed, updated_at
             FROM (
                 SELECT id, task_thread_id, task_generation, environment_id, execution_kind, launch_request_id,
                        workshop_thread_id, workshop_root_id, target_key, summary_sealed, updated_at,
                        ROW_NUMBER() OVER (PARTITION BY task_thread_id ORDER BY id DESC) AS rn
                   FROM task_executions
                  WHERE task_thread_id = ANY($1::bigint[])
                    AND execution_status = 'failed'
                    AND superseded_by_execution_id IS NULL
             ) sub
            WHERE rn <= $2
            ORDER BY task_thread_id ASC, id DESC""",
        [int(x) for x in task_thread_ids],
        RETRYABLE_FAILED_LIMIT,
    )
    grouped: dict[int, list[dict[str, Any]]] = {int(tid): [] for tid in task_thread_ids}
    for r in rows:
        tid = int(r["task_thread_id"])
        grouped.setdefault(tid, []).append(_serialize_retryable_failed_execution(r, sealer))
    return grouped


async def authorize_and_mark_rpc_claimed(
    conn: asyncpg.Connection,
    *,
    launch_request_id: str,
    rpc_id: str = "",
) -> dict[str, Any]:
    """R8 P0-03 / R9 P1-04：设备调用 _rpc_poll 领取开工指令时，在短事务内严格按全局锁序
    chat_threads (FOR UPDATE) -> nijika_inbox (FOR UPDATE) -> task_executions (FOR UPDATE)
    原子核验持久化启动许可、task_turns 归属与代际一致；若任务已停止/换代/活动 run 未绑定，直接撤回未领取指令并将执行器安全落终态。"""
    del rpc_id
    req = str(launch_request_id or "").strip()
    if not req:
        return {"authorized": True, "task_linked": False}
    meta = await conn.fetchrow(
        "SELECT id, task_thread_id, source_inbox_id FROM task_executions WHERE launch_request_id = $1",
        req,
    )
    if meta is None:
        return {"authorized": True, "task_linked": False}
    tid = int(meta["task_thread_id"])
    eid = int(meta["id"])
    src_inbox = meta["source_inbox_id"]
    await conn.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
    if src_inbox is not None:
        await conn.fetchrow("SELECT id FROM nijika_inbox WHERE id = $1 FOR UPDATE", int(src_inbox))
    row = await conn.fetchrow(
        """SELECT e.id, e.execution_status, e.stop_requested_at,
                  e.task_generation AS exec_gen, e.effective_generation AS exec_eff_gen,
                  e.source_run_id, e.source_inbox_id,
                  t.archived, t.task_status, t.task_stop_requested_at,
                  t.task_generation AS thread_gen, t.task_active_message_id,
                  m.run_id AS active_run_id,
                  tt.task_generation AS active_turn_gen, tt.run_id AS active_turn_run_id,
                  i.bridge_status AS inbox_status, i.run_id AS inbox_run_id
           FROM task_executions e
           JOIN chat_threads t ON t.id = e.task_thread_id
           LEFT JOIN chat_messages m ON m.id = t.task_active_message_id
           LEFT JOIN task_turns tt ON tt.task_thread_id = t.id AND tt.assistant_message_id = t.task_active_message_id
           LEFT JOIN nijika_inbox i ON i.id = e.source_inbox_id
           WHERE e.id = $1
           FOR UPDATE OF e""",
        eid,
    )
    if row is None:
        return {"authorized": False, "task_linked": True, "stopped": False, "reason": "execution_missing"}
    ok, is_stopped, reason = _check_launch_row_authorized(row)
    if not ok:
        if str(row["execution_status"] or "") not in TERMINAL_EXEC_STATUSES:
            term_st = "stopped" if is_stopped else "failed"
            await conn.execute(
                """UPDATE task_executions
                      SET execution_status = $2,
                          last_observed_at = now(),
                          revision = revision + 1,
                          updated_at = now()
                    WHERE id = $1 AND execution_status NOT IN ('done', 'failed', 'stopped')""",
                eid,
                term_st,
            )
        return {
            "authorized": False,
            "task_linked": True,
            "stopped": is_stopped,
            "reason": reason,
            "execution_id": eid,
            "task_thread_id": tid,
        }
    await conn.execute(
        """UPDATE task_executions
              SET last_observed_at = now(),
                  revision = revision + 1,
                  updated_at = now()
            WHERE id = $1""",
        eid,
    )
    return {"authorized": True, "task_linked": True, "execution_id": eid, "task_thread_id": tid}


async def validate_supersede_candidate(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    failed_execution_id: int,
    environment_id: str,
    execution_kind: str,
    target_key: str,
    task_generation: int,
) -> bool:
    """R8 P1-01：在写入 t3_starts / 新建执行器前，持锁校验显式重试目标执行器全部资格（同任务、失败态未替代、同环境、同执行类型、非空同目标、代际不倒退）。"""
    clean_tk = str(target_key or "").strip()
    if not clean_tk or int(failed_execution_id) <= 0:
        return False
    old_r = await conn.fetchrow(
        """SELECT id, task_thread_id, task_generation, environment_id, execution_kind,
                  execution_status, target_key, superseded_by_execution_id
             FROM task_executions
            WHERE id = $1
            FOR UPDATE""",
        int(failed_execution_id),
    )
    if old_r is None:
        return False
    if int(old_r["task_thread_id"]) != int(task_thread_id):
        return False
    if str(old_r["execution_status"] or "") != "failed" or old_r["superseded_by_execution_id"] is not None:
        return False
    if str(old_r["environment_id"] or "") != str(environment_id or ""):
        return False
    if str(old_r["execution_kind"] or "") != str(execution_kind or ""):
        return False
    if int(task_generation) < int(old_r["task_generation"] or 0):
        return False
    old_tk = str(old_r["target_key"] or "").strip()
    if not old_tk or old_tk != clean_tk:
        return False
    return True


async def supersede_failed_execution(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    failed_execution_id: int,
    replacement_execution_id: int,
) -> bool:
    """R7 P0-01：仅在明确指定重试/替代关系时原子登记旧失败执行器被新执行器替代，严禁仅凭项目名自动替代；
    同时校验线程、执行环境、代际、目标作用域与新执行器资格，并完整保留旧执行器失败历史。"""
    if int(failed_execution_id) == int(replacement_execution_id):
        return False
    lo, hi = sorted((int(failed_execution_id), int(replacement_execution_id)))
    rows = await conn.fetch(
        """SELECT id, task_thread_id, task_generation, environment_id, execution_kind,
                  execution_status, target_key, superseded_by_execution_id
           FROM task_executions
           WHERE id IN ($1, $2)
           ORDER BY id ASC
           FOR UPDATE""",
        lo, hi,
    )
    by_id = {int(r["id"]): r for r in rows}
    old_r = by_id.get(int(failed_execution_id))
    new_r = by_id.get(int(replacement_execution_id))
    if old_r is None or new_r is None:
        return False
    if int(old_r["task_thread_id"]) != int(task_thread_id) or int(new_r["task_thread_id"]) != int(task_thread_id):
        return False
    if str(old_r["execution_status"] or "") != "failed" or old_r["superseded_by_execution_id"] is not None:
        return False
    if new_r["superseded_by_execution_id"] is not None or str(new_r["execution_status"] or "") in ("stopped", "failed"):
        return False
    if str(old_r["environment_id"] or "") != str(new_r["environment_id"] or ""):
        return False
    if str(old_r["execution_kind"] or "") != str(new_r["execution_kind"] or ""):
        return False
    if int(new_r["task_generation"] or 0) < int(old_r["task_generation"] or 0):
        return False
    old_tk = str(old_r["target_key"] or "").strip()
    new_tk = str(new_r["target_key"] or "").strip()
    # R8 P1-01：任一侧 target_key 为空或不一致一律拒绝替代！
    if not old_tk or not new_tk or old_tk != new_tk:
        return False
    res = await conn.execute(
        """UPDATE task_executions
              SET superseded_by_execution_id = $2,
                  revision = revision + 1,
                  updated_at = now()
            WHERE id = $1 AND task_thread_id = $3
              AND execution_status = 'failed' AND superseded_by_execution_id IS NULL""",
        int(failed_execution_id),
        int(replacement_execution_id),
        int(task_thread_id),
    )
    return res == "UPDATE 1"


async def record_workshop_launch_intent(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    task_generation: int,
    launch_request_id: str,
    launch_source: str = "mcp_t3_starts",
    source_inbox_id: int | None = None,
    source_run_id: int | None = None,
    environment_id: str = "kettu-studio",
    execution_kind: str = "kettu_direct",
    summary: str = "",
    target_key: str = "",
    supersedes_execution_id: int | None = None,
) -> int:
    """在真正派发工坊前落盘绑定意图（与原生 t3_starts 共享同一 UUID5 launch_request_id，幂等防重开）。
    R7 P0-01：仅当显式传入 supersedes_execution_id 时才登记旧失败执行器替代关系，严禁仅凭项目名自动替代独立工单！"""
    clean_env = str(environment_id or "kettu-studio")[:64]
    clean_kind = str(execution_kind or "kettu_direct")[:40]
    clean_target = str(target_key or "").strip()[:120]
    row = await conn.fetchrow(
        """INSERT INTO task_executions(
               task_thread_id, task_generation, effective_generation, environment_id, launch_source, source_inbox_id, source_run_id,
               launch_request_id, execution_kind, execution_status, required_for_completion, summary_sealed, target_key
           )
           VALUES ($1, $2, $2, $3, $4, $5, $6, $7, $8, 'starting', TRUE, $9, $10)
           ON CONFLICT (launch_request_id) DO UPDATE SET
               target_key = CASE WHEN EXCLUDED.target_key <> '' THEN EXCLUDED.target_key ELSE task_executions.target_key END,
               last_observed_at = now(),
               updated_at = now()
           RETURNING id""",
        task_thread_id,
        task_generation,
        clean_env,
        str(launch_source or "mcp_t3_starts")[:40],
        source_inbox_id,
        source_run_id,
        str(launch_request_id)[:120],
        clean_kind,
        sealer.seal(summary[:200]) if summary else "",
        clean_target,
    )
    new_eid = int(row["id"])
    if supersedes_execution_id is not None:
        if not isinstance(supersedes_execution_id, int) or isinstance(supersedes_execution_id, bool) or supersedes_execution_id <= 0:
            raise ValueError("invalid_supersedes_execution_id")
        ok_sup = await supersede_failed_execution(
            conn,
            task_thread_id=int(task_thread_id),
            failed_execution_id=int(supersedes_execution_id),
            replacement_execution_id=new_eid,
        )
        if not ok_sup:
            raise ValueError("invalid_supersedes_execution_id")
    return new_eid


async def inherit_active_executions_on_new_gen(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    new_generation: int,
) -> int:
    """Phase B (P0-03 / R5 P0-06): 任务进入新一轮代际（如审批恢复）时，持久化继承上一代尚未解除的必要履约执行器
    （含仍在运行、对账、等待以及审批前刚失败且未被替代的执行器），确保换代绝不会把刚失败的必要工坊静默洗掉。"""
    rows = await conn.fetch(
        """SELECT id FROM task_executions
           WHERE task_thread_id = $1
             AND required_for_completion = TRUE
             AND superseded_by_execution_id IS NULL
             AND (
                 execution_status NOT IN ('done', 'failed', 'stopped')
                 OR (execution_status = 'failed' AND COALESCE(effective_generation, task_generation) = $2 - 1)
             )
           ORDER BY id ASC
           FOR UPDATE""",
        int(task_thread_id),
        int(new_generation),
    )
    if not rows:
        return 0
    ids = [int(r["id"]) for r in rows]
    await conn.execute(
        """UPDATE task_executions
              SET effective_generation = $2,
                  updated_at = now()
            WHERE id = ANY($1::bigint[])""",
        ids,
        int(new_generation),
    )
    return len(ids)


async def mark_stop_requested_by_workshop(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    environment_id: str,
    workshop_thread_id: str,
) -> list[int]:
    """Phase B (R5 P0-04): 供工坊侧 interrupt 入口调用——只标 stopping 与 stop_requested_at，绝不伪造 stopped 终态。"""
    wid = str(workshop_thread_id or "").strip()
    env = str(environment_id or "").strip()
    if not wid:
        return []
    tids = await conn.fetch(
        """SELECT DISTINCT task_thread_id FROM task_executions
           WHERE ($1 = '' OR environment_id = $1)
             AND (workshop_thread_id = $2 OR workshop_root_id = $2)
             AND execution_status NOT IN ('done', 'failed', 'stopped')
           ORDER BY task_thread_id ASC""",
        env,
        wid,
    )
    touched_tids: list[int] = []
    for tr in tids:
        tid = int(tr["task_thread_id"])
        await conn.execute("SELECT 1 FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
        res = await conn.execute(
            """UPDATE task_executions
                  SET stop_requested_at = COALESCE(stop_requested_at, now()),
                      execution_status = CASE
                          WHEN execution_status IN ('done', 'failed', 'stopped') THEN execution_status
                          ELSE 'stopping'
                      END,
                      last_observed_at = now(),
                      revision = revision + 1,
                      updated_at = now()
                WHERE task_thread_id = $1
                  AND ($2 = '' OR environment_id = $2)
                  AND (workshop_thread_id = $3 OR workshop_root_id = $3)
                  AND execution_status NOT IN ('done', 'failed', 'stopped')""",
            tid, env, wid,
        )
        if not res.endswith(" 0"):
            await conn.execute(
                """UPDATE chat_threads
                      SET task_stop_requested_at = COALESCE(task_stop_requested_at, now()),
                          task_progress_label = $2,
                          updated_at = now()
                    WHERE id = $1 AND thread_kind = 'task' AND task_status NOT IN ('done', 'failed', 'stopped')""",
                tid,
                sealer.seal("已发出停止指令，等待工坊确认停下…"),
            )
            touched_tids.append(tid)
    return touched_tids


async def confirm_workshop_launch(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    launch_request_id: str,
    outcome: str,
    workshop_root_id: str = "",
    workshop_thread_id: str = "",
    workshop_run_id: str = "",
    execution_kind: str = "",
    summary: str = "",
) -> dict[str, Any] | None:
    """开工回执落盘（严格先锁 chat_threads 再锁 task_executions）：queued/started->running，unknown/quarantined->reconciling。"""
    low = str(outcome or "").strip().lower()
    if low in ("queued", "started", "running", "ok"):
        next_st = "running"
    elif low in ("unknown", "quarantined", "uncertain", "timeout", "reconciling"):
        next_st = "reconciling"
    elif low in ("stopped", "cancelled", "canceled", "interrupted"):
        next_st = "stopped"
    elif low in ("failed", "error", "rejected"):
        next_st = "failed"
    else:
        next_st = "reconciling"

    tid = await conn.fetchval(
        "SELECT task_thread_id FROM task_executions WHERE launch_request_id = $1",
        str(launch_request_id)[:120],
    )
    if tid is None:
        return None
    # 固定锁序：先锁 chat_threads，再锁 task_executions
    await conn.execute("SELECT 1 FROM chat_threads WHERE id = $1 FOR UPDATE", int(tid))
    cur = await conn.fetchrow(
        "SELECT * FROM task_executions WHERE launch_request_id = $1 FOR UPDATE",
        str(launch_request_id)[:120],
    )
    if cur is None:
        return None
    cur_st = str(cur["execution_status"] or "starting")
    if cur_st in TERMINAL_EXEC_STATUSES:
        return dict(cur)
    # 若已被请求停止且刚拿到工坊 ID，保持 stopping（绝不被 started 冲回 running）；
    # 若已被请求停止且在未拿到任何工坊 ID 前已撤回/失败，收敛为 stopped（绝不误标 failed）
    has_wid_now = bool(str(workshop_thread_id or workshop_root_id or cur["workshop_thread_id"] or cur["workshop_root_id"] or "").strip())
    if cur["stop_requested_at"] is not None and next_st == "running":
        eff_st = "stopping"
    elif cur["stop_requested_at"] is not None and next_st == "failed" and not has_wid_now:
        eff_st = "stopped"
    else:
        eff_st = next_st
    row = await conn.fetchrow(
        """UPDATE task_executions
              SET execution_status = $2,
                  workshop_root_id = COALESCE(NULLIF($3, ''), workshop_root_id),
                  workshop_thread_id = COALESCE(NULLIF($4, ''), workshop_thread_id),
                  workshop_run_id = COALESCE(NULLIF($5, ''), workshop_run_id),
                  execution_kind = COALESCE(NULLIF($6, ''), execution_kind),
                  summary_sealed = CASE WHEN $7 <> '' THEN $7 ELSE summary_sealed END,
                  last_observed_at = now(),
                  revision = revision + 1,
                  updated_at = now()
            WHERE id = $1 AND revision = $8
            RETURNING *""",
        int(cur["id"]),
        eff_st,
        str(workshop_root_id or workshop_thread_id or "")[:120],
        str(workshop_thread_id or "")[:120],
        str(workshop_run_id or "")[:120],
        str(execution_kind or "")[:40],
        sealer.seal(summary[:200]) if summary else "",
        int(cur["revision"] or 1),
    )
    if row is None:
        return dict(cur)
    wid = str(row["workshop_thread_id"] or row["workshop_root_id"] or "")
    eff_gen = int(row["effective_generation"] if row.get("effective_generation") is not None else (row["task_generation"] or 0))
    if wid:
        await conn.execute(
            """UPDATE chat_threads
                  SET task_workshop_id = $2, updated_at = now()
                WHERE id = $1 AND task_generation = $3 AND thread_kind = 'task'""",
            int(row["task_thread_id"]),
            wid,
            eff_gen,
        )
    return dict(row)


async def summarize_required_executions(
    conn: asyncpg.Connection,
    *,
    task_thread_id: int,
    task_generation: int,
) -> dict[str, Any]:
    """汇总当前任务代际仍承担结算责任的全部必要执行器（排除已被明确替代的旧失败执行器，保留历史，按 id ASC 加锁，P0-03 / R6 P1-E）。"""
    rows = await conn.fetch(
        """SELECT id, task_generation, effective_generation, execution_kind, execution_status, workshop_thread_id,
                  workshop_root_id, stop_requested_at, last_observed_at, revision
           FROM task_executions
           WHERE task_thread_id = $1
             AND required_for_completion = TRUE
             AND superseded_by_execution_id IS NULL
             AND COALESCE(effective_generation, task_generation) = $2
           ORDER BY id ASC
           FOR UPDATE""",
        task_thread_id,
        task_generation,
    )
    total = len(rows)
    active = 0
    reconciling = 0
    waiting = 0
    done = 0
    failed = 0
    stopped = 0
    stopping = 0
    workshop_ids: list[str] = []
    for r in rows:
        st = str(r["execution_status"] or "starting")
        wid = str(r["workshop_thread_id"] or r["workshop_root_id"] or "")
        if wid and wid not in workshop_ids:
            workshop_ids.append(wid)
        if st == "stopping":
            stopping += 1
            active += 1
        elif st in ACTIVE_EXEC_STATUSES:
            active += 1
        elif st in RECONCILING_EXEC_STATUSES:
            reconciling += 1
        elif st in WAITING_EXEC_STATUSES:
            waiting += 1
        elif st == "done":
            done += 1
        elif st == "failed":
            failed += 1
        elif st == "stopped":
            stopped += 1
        else:
            reconciling += 1
    return {
        "total": total,
        "active": active,
        "stopping": stopping,
        "reconciling": reconciling,
        "waiting": waiting,
        "done": done,
        "failed": failed,
        "stopped": stopped,
        "has_active": active > 0,
        "has_reconciling": reconciling > 0,
        "has_waiting": waiting > 0,
        "has_failed": failed > 0,
        "has_stopped": stopped > 0,
        "all_terminal": total == 0 or (active == 0 and reconciling == 0 and waiting == 0),
        "all_succeeded": total == 0 or (done == total and failed == 0 and stopped == 0 and active == 0 and reconciling == 0 and waiting == 0),
        "workshop_ids": workshop_ids,
    }


async def settle_task_state(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    expected_generation: int,
    chat_settled_status: str | None = None,
    chat_error: str = "",
    chat_summary: str = "",
    chat_final_text: str = "",
    chat_parts: list[dict[str, Any]] | None = None,
    run_id: int | None = None,
    has_open_approval: bool | None = None,
    live_chat_streaming: bool | None = None,
) -> dict[str, Any]:
    """唯一任务状态结算器（P0-04 / P0-06 / P1-04）：
    严格锁序：chat_threads (FOR UPDATE) -> task_executions (id ASC FOR UPDATE) -> task_receipts。
    仅正向证据全部满足时才允许结算 done；同代终态严格不可逆；回执唯一冲突强制校验终态一致。
    """
    trow = await conn.fetchrow(
        """SELECT id, title, parent_thread_id, parent_message_id, thread_kind,
                  task_status, task_generation, task_active_message_id,
                  task_summary, task_progress_label, task_plan_steps, task_steps_revision,
                  task_source, task_stop_requested_at, task_chat_outcome, task_resume_pending
           FROM chat_threads
           WHERE id = $1 AND thread_kind = 'task'
           FOR UPDATE""",
        task_thread_id,
    )
    if trow is None:
        return {"ok": False, "changed": False, "reason": "not_found"}

    cur_gen = int(trow["task_generation"] or 0)
    if cur_gen != int(expected_generation):
        return {"ok": True, "changed": False, "reason": "stale_generation", "current_generation": cur_gen}

    cur_status = str(trow["task_status"] or "running")
    # P0-06：同代一旦落定终态（done/failed/stopped），严格不可逆（迟到 running/waiting_user/异终态一律拒绝）
    if cur_status in TERMINAL_TASK_STATUSES:
        return {"ok": True, "changed": False, "status": cur_status, "reason": "terminal_locked"}

    # 持久化本代聊天结果（P0-04 / R6）：同代一旦已落定聊天终态（done/failed/stopped），绝不允许迟到重复回调随意覆盖（除非用户显式请求了停止）
    persisted_chat_outcome = str(trow["task_chat_outcome"] or "").strip().lower()
    if chat_settled_status is not None:
        norm_cs = str(chat_settled_status).strip().lower()
        if norm_cs in ("error", "failed"):
            norm_cs = "failed"
        if norm_cs in ("done", "failed", "stopped"):
            if persisted_chat_outcome not in ("done", "failed", "stopped"):
                persisted_chat_outcome = norm_cs
            elif norm_cs == "stopped" and trow["task_stop_requested_at"] is not None:
                persisted_chat_outcome = "stopped"

    # 若未显式传入 chat_settled_status，从 chat_messages 读取权威状态补齐
    amid = trow["task_active_message_id"]
    if live_chat_streaming is None:
        if amid is not None:
            msg_st = await conn.fetchval("SELECT status FROM chat_messages WHERE id = $1", int(amid))
            msg_st_low = str(msg_st or "").strip().lower()
            chat_streaming = msg_st_low == "streaming"
            if not persisted_chat_outcome and msg_st_low in ("done", "failed", "error", "stopped"):
                persisted_chat_outcome = "failed" if msg_st_low == "error" else msg_st_low
        else:
            chat_streaming = False
    else:
        chat_streaming = bool(live_chat_streaming)

    stop_requested = trow["task_stop_requested_at"] is not None or persisted_chat_outcome == "stopped"
    resume_pending = bool(trow["task_resume_pending"])
    exec_sum = await summarize_required_executions(conn, task_thread_id=task_thread_id, task_generation=cur_gen)

    # R9 P0-04：任何结算路径都必须从数据库重查当前 run 的真实审批阻断状态（区分等待用户决策 vs 等待外部回执）；
    # 调用方传入 has_open_approval=False 绝不得覆盖数据库中真实存在的 open/later/running/unknown/uncertain 审批证据！
    user_approval_pending, ext_approval_pending = await task_reliability.count_approval_blockers_for_message(
        conn,
        int(amid) if amid is not None else None,
    )
    if has_open_approval is True:
        user_approval_pending = max(user_approval_pending, 1)

    # 聊天先结束但工坊仍在跑时，提前持久化本轮聊天成品证据（P1-06：避免工坊 10 分钟后结算时遗漏聊天终稿）
    task_title = sealer.open(trow["title"]) if trow["title"] else "后台任务"
    if persisted_chat_outcome == "done" and (chat_final_text or chat_parts):
        await task_artifacts.extract_verified_evidence_on_settle(
            conn,
            sealer,
            task_thread_id=task_thread_id,
            task_generation=cur_gen,
            settled_status="done",
            final_text=chat_final_text,
            parts=chat_parts,
            run_id=run_id,
            task_title=task_title,
        )

    # 统一判定目标状态（严格正向证据链；保留显式停止优先级）
    next_status = cur_status
    progress_label: str | None = None
    blocked_reason = ""

    if stop_requested and not chat_streaming and exec_sum["all_terminal"]:
        next_status = "stopped"
        progress_label = ""
        blocked_reason = "任务已停止"
    elif user_approval_pending > 0 or exec_sum["has_waiting"]:
        next_status = "waiting_user"
        progress_label = "等你确认后继续…"
        blocked_reason = "工坊或审批卡等你确认" if exec_sum["has_waiting"] else "等你确认后继续"
    elif ext_approval_pending > 0:
        # 外部审批动作运行中或回执未知：严禁提前结算 done 或发完成回执，也不要催促用户重复批准；保持 waiting_user 待外部事实查明后唯一续跑！
        next_status = "waiting_user"
        progress_label = "外部审批回执核对中，确认后自动继续…"
        blocked_reason = "审批外部回执待核对"
    elif resume_pending or chat_streaming or exec_sum["has_active"] or exec_sum["has_reconciling"]:
        next_status = "running"
        if stop_requested:
            progress_label = "正在安全停下所有执行器…"
        elif resume_pending:
            progress_label = "审批通过，正在续跑下一轮…"
        elif exec_sum["has_reconciling"]:
            progress_label = "正在对账工坊执行状态…"
        elif exec_sum["has_active"] and not chat_streaming:
            progress_label = "工坊后台执行中…"
    elif persisted_chat_outcome == "failed" or exec_sum["has_failed"]:
        next_status = "failed"
        progress_label = ""
        blocked_reason = chat_error or "对话或执行器未通过验收"
    elif persisted_chat_outcome == "stopped" or exec_sum["has_stopped"]:
        next_status = "stopped"
        progress_label = ""
        blocked_reason = "任务已停止"
    elif persisted_chat_outcome == "done" and exec_sum["all_succeeded"]:
        next_status = "done"
        progress_label = ""
    else:
        # 任何未知/缺失聊天终态结果，绝不通过兜底推导 done
        next_status = "running"
        progress_label = "正在核对任务执行结果…"

    # 同步推进步骤蓝图
    steps, rev = task_artifacts.open_plan_steps(sealer, trow["task_plan_steps"], int(trow["task_steps_revision"] or 0))
    next_steps = task_artifacts.advance_plan_steps_for_status(steps, task_status=next_status, blocked_reason=blocked_reason) if steps else []
    sealed_steps = task_artifacts.seal_plan_steps(sealer, next_steps, rev + 1) if next_steps else trow["task_plan_steps"]
    next_rev = (rev + 1) if next_steps else int(trow["task_steps_revision"] or 0)

    existing_summary = sealer.open(trow["task_summary"]) if trow["task_summary"] else ""
    if next_status == "failed":
        final_summary = (chat_error or chat_summary or existing_summary or "执行过程中未通过验收")[:240]
    elif next_status == "stopped":
        final_summary = (chat_summary or "已按你的指令安全停下")[:240]
    elif next_status == "done":
        final_summary = (existing_summary or chat_summary or "已完成")[:240]
    else:
        final_summary = (chat_summary or existing_summary)[:240]

    is_terminal = next_status in TERMINAL_TASK_STATUSES
    eff_progress = "" if is_terminal else (progress_label if progress_label is not None else (sealer.open(trow["task_progress_label"]) if trow["task_progress_label"] else ""))

    await conn.execute(
        """UPDATE chat_threads
              SET task_status = $2,
                  task_chat_outcome = CASE WHEN $9 <> '' THEN $9 ELSE task_chat_outcome END,
                  task_summary = CASE WHEN $3 <> '' THEN $3 ELSE task_summary END,
                  task_progress_label = $4,
                  task_plan_steps = $5,
                  task_steps_revision = $6,
                  task_finished_at = CASE WHEN $7 THEN COALESCE(task_finished_at, now()) ELSE NULL END,
                  updated_at = now()
            WHERE id = $1 AND task_generation = $8""",
        task_thread_id,
        next_status,
        sealer.seal(final_summary) if final_summary else "",
        sealer.seal(eff_progress) if eff_progress else "",
        sealed_steps,
        next_rev,
        is_terminal,
        cur_gen,
        persisted_chat_outcome,
    )

    receipt_emitted = False
    if is_terminal or (next_status == "waiting_user" and cur_status != "waiting_user"):
        deliv_counts = await task_artifacts.count_deliverables(conn, task_thread_id=task_thread_id, task_generation=cur_gen)
        receipt_obj = await task_reliability.emit_task_receipt(
            conn,
            sealer,
            task_thread_id=task_thread_id,
            task_generation=cur_gen,
            receipt_kind=next_status,
            main_thread_id=trow["parent_thread_id"],
            parent_message_id=trow["parent_message_id"],
            summary=final_summary or (blocked_reason if next_status == "waiting_user" else ""),
            deliverables_count=deliv_counts["delivered"],
            publish=False,
        )
        # P0-06：若终态回执因 idx_task_receipts_terminal_once 发生并发冲突，必须核对胜出回执与线程终态一致！
        if is_terminal and receipt_obj is None:
            winner = await conn.fetchval(
                """SELECT receipt_kind FROM task_receipts
                   WHERE task_thread_id = $1 AND task_generation = $2
                     AND receipt_kind IN ('done', 'failed', 'stopped')
                   LIMIT 1""",
                task_thread_id,
                cur_gen,
            )
            if winner is not None and str(winner) != next_status:
                raise RuntimeError(
                    f"terminal_receipt_divergence: thread={task_thread_id} gen={cur_gen} winner={winner} next={next_status}"
                )
        receipt_emitted = receipt_obj is not None

    return {
        "ok": True,
        "changed": next_status != cur_status or receipt_emitted,
        "status": next_status,
        "generation": cur_gen,
        "receipt_emitted": receipt_emitted,
        "executions": exec_sum,
    }


async def sync_workshop_progress(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    workshop_thread_id: str = "",
    workshop_root_id: str = "",
    launch_request_id: str = "",
    raw_status: str = "",
    delivery_phase: str = "",
    waiting: bool = False,
    milestone_summary: str = "",
    diff_excerpt: str = "",
    diff_truncated: bool = False,
    branch: str = "",
    commit_sha: str = "",
    files_changed: int = 0,
    project: str = "",
    acceptance_verified: bool = False,
    review_report: str = "",
    expected_revision: int | None = None,
) -> list[dict[str, Any]]:
    """工坊直连巡检或自动交付推进时同步执行器并重算任务状态。
    严格遵守全局锁序（P0-06）：先查归属 task_thread_id -> 升序锁 chat_threads -> 升序锁 task_executions -> 结算。
    """
    wid = str(workshop_thread_id or "").strip()
    wroot = str(workshop_root_id or "").strip()
    lreq = str(launch_request_id or "").strip()
    if not wid and not wroot and not lreq:
        return []

    mapped = _map_workshop_status(raw_status, delivery_phase=delivery_phase, waiting=waiting)

    # 先无锁定位涉及的 task_thread_id，再按 chat_threads(id ASC) -> task_executions(id ASC) 严格加锁
    tids = await conn.fetch(
        """SELECT DISTINCT task_thread_id
           FROM task_executions
           WHERE ($1 <> '' AND launch_request_id = $1)
              OR ($2 <> '' AND workshop_thread_id = $2)
              OR ($3 <> '' AND workshop_root_id = $3)
           ORDER BY task_thread_id ASC""",
        lreq, wid, wroot,
    )
    if not tids:
        return []

    results: list[dict[str, Any]] = []
    for tid_row in tids:
        tid = int(tid_row["task_thread_id"])
        # 锁序 1：先锁 chat_threads
        trow = await conn.fetchrow(
            "SELECT id, task_generation, task_status FROM chat_threads WHERE id = $1 AND thread_kind = 'task' FOR UPDATE",
            tid,
        )
        if trow is None:
            continue
        cur_thread_gen = int(trow["task_generation"] or 0)

        # 锁序 2：再按 id ASC 锁该任务下匹配的 task_executions
        rows = await conn.fetch(
            """SELECT * FROM task_executions
               WHERE task_thread_id = $1
                 AND (
                     ($2 <> '' AND launch_request_id = $2)
                     OR ($3 <> '' AND workshop_thread_id = $3)
                     OR ($4 <> '' AND workshop_root_id = $4)
                 )
               ORDER BY id ASC
               FOR UPDATE""",
            tid, lreq, wid, wroot,
        )
        if not rows:
            continue

        touched = False
        target_gen = cur_thread_gen
        for r in rows:
            cur_exec_st = str(r["execution_status"] or "starting")
            cur_rev = int(r["revision"] or 1)
            row_eff_gen = int(r["effective_generation"] if r.get("effective_generation") is not None else (r["task_generation"] or 0))
            target_gen = cur_thread_gen if row_eff_gen == cur_thread_gen else row_eff_gen

            # 1) 状态转移（严格遵守同实例终态不可逆）
            eff_st = cur_exec_st
            if cur_exec_st not in TERMINAL_EXEC_STATUSES:
                if expected_revision is not None and cur_rev != int(expected_revision):
                    continue
                eff_st = cur_exec_st if ((cur_exec_st == "stopping" or r["stop_requested_at"] is not None) and mapped == "running") else mapped
                res_upd = await conn.execute(
                    """UPDATE task_executions
                          SET execution_status = $2,
                              workshop_thread_id = COALESCE(NULLIF($3, ''), workshop_thread_id),
                              workshop_root_id = COALESCE(NULLIF($4, ''), workshop_root_id),
                              summary_sealed = CASE WHEN $5 <> '' THEN $5 ELSE summary_sealed END,
                              last_observed_at = now(),
                              revision = revision + 1,
                              updated_at = now()
                        WHERE id = $1 AND revision = $6""",
                    int(r["id"]),
                    eff_st,
                    wid,
                    wroot,
                    sealer.seal(milestone_summary[:240]) if milestone_summary else "",
                    cur_rev,
                )
                if res_upd == "UPDATE 1":
                    touched = True

            # 2) R5 P1-03：产物证据登记独立于执行状态终态检查——即使 t3_threads 对账先结算了 done，迟到的真实 Git Diff 仍幂等补齐！
            vlevel = "acceptance_verified" if acceptance_verified else "source_verified"
            dstate = "delivered" if eff_st == "done" else "candidate"
            evidence_added = False
            if diff_excerpt.strip():
                diff_title = f"代码改动 · {project or '工坊'}" + (f" ({commit_sha[:8]})" if commit_sha else "")
                ev_diff = await task_artifacts.record_evidence(
                    conn,
                    sealer,
                    task_thread_id=tid,
                    task_generation=target_gen,
                    kind="diff",
                    title=diff_title,
                    summary=milestone_summary or f"改动 {files_changed} 个文件",
                    content=diff_excerpt,
                    meta={
                        "branch": branch,
                        "commit": commit_sha,
                        "files_changed": int(files_changed or 0),
                        "workshop_id": wid or wroot,
                        "project": project,
                    },
                    provenance="verified_server",
                    verification_level=vlevel,
                    delivery_state=dstate,
                    source_ref=f"kettu_exec:{int(r['id'])}",
                    truncated=bool(diff_truncated),
                )
                if ev_diff is not None:
                    evidence_added = True
            if review_report.strip() or (commit_sha.strip() and not diff_excerpt.strip()):
                rep_title = f"工坊审查与验收报告 · {project or '工坊'}" + (f" ({commit_sha[:8]})" if commit_sha else "")
                rep_body = review_report.strip() or (
                    f"提交版本：`{commit_sha}`\n"
                    + (f"分支：`{branch}`\n" if branch else "")
                    + f"进展说明：{milestone_summary or '已完成工坊执行'}"
                )
                ev_rep = await task_artifacts.record_evidence(
                    conn,
                    sealer,
                    task_thread_id=tid,
                    task_generation=target_gen,
                    kind="markdown",
                    title=rep_title,
                    summary=milestone_summary or "工坊阶段审查与验收说明",
                    content=rep_body,
                    meta={
                        "artifact_role": "review_report",
                        "branch": branch,
                        "commit": commit_sha,
                        "files_changed": int(files_changed or 0),
                        "workshop_id": wid or wroot,
                        "project": project,
                    },
                    provenance="verified_server",
                    verification_level=vlevel,
                    delivery_state=dstate,
                    source_ref=f"kettu_review:{int(r['id'])}",
                )
                if ev_rep is not None:
                    evidence_added = True
            if evidence_added and cur_exec_st in TERMINAL_EXEC_STATUSES:
                # 迟到 Diff 补齐后同步刷新既有回执的正式成品计数与线程摘要
                deliv_counts = await task_artifacts.count_deliverables(conn, task_thread_id=tid, task_generation=target_gen)
                await conn.execute(
                    """UPDATE task_receipts
                          SET deliverables_count = $3
                        WHERE task_thread_id = $1 AND task_generation = $2
                          AND receipt_kind IN ('done', 'failed', 'stopped')""",
                    tid, target_gen, deliv_counts["delivered"],
                )
                results.append({"ok": True, "changed": True, "status": str(trow["task_status"] or ""), "evidence_backfilled": True})

        if touched:
            res = await settle_task_state(
                conn,
                sealer,
                task_thread_id=tid,
                expected_generation=target_gen,
                chat_summary=milestone_summary if mapped in TERMINAL_EXEC_STATUSES else "",
                chat_error=milestone_summary if mapped == "failed" else "",
            )
            results.append(res)
    return results


async def confirm_stopped_from_observation(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    task_thread_id: int,
    execution_id: int,
    observed_status: str,
    summary: str = "",
) -> dict[str, Any] | None:
    """Phase B (P0-02): 仅凭设备权威状态或可核验终态回执确认执行器停止/终态，绝不自造已停止证据。"""
    mapped = _map_workshop_status(observed_status)
    if mapped not in TERMINAL_EXEC_STATUSES:
        return None
    trow = await conn.fetchrow(
        "SELECT id, task_generation FROM chat_threads WHERE id = $1 AND thread_kind = 'task' FOR UPDATE",
        int(task_thread_id),
    )
    if trow is None:
        return None
    erow = await conn.fetchrow(
        "SELECT * FROM task_executions WHERE id = $1 AND task_thread_id = $2 FOR UPDATE",
        int(execution_id),
        int(task_thread_id),
    )
    if erow is None or str(erow["execution_status"] or "") in TERMINAL_EXEC_STATUSES:
        return None
    await conn.execute(
        """UPDATE task_executions
              SET execution_status = $2,
                  summary_sealed = CASE WHEN $3 <> '' THEN $3 ELSE summary_sealed END,
                  last_observed_at = now(),
                  revision = revision + 1,
                  updated_at = now()
            WHERE id = $1""",
        int(execution_id),
        mapped,
        sealer.seal(summary[:200]) if summary else "",
    )
    eff_gen = int(erow["effective_generation"] if erow.get("effective_generation") is not None else (erow["task_generation"] or 0))
    cur_gen = int(trow["task_generation"] or 0)
    return await settle_task_state(
        conn,
        sealer,
        task_thread_id=int(task_thread_id),
        expected_generation=cur_gen if eff_gen == cur_gen else eff_gen,
        chat_summary=summary or ("已确认后台工坊停下" if mapped == "stopped" else ""),
        chat_error=summary if mapped == "failed" else "",
    )


async def reconcile_pending_executions(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    stop_workshop_fn: Any = None,
    snapshot_status_fn: Any = None,
    min_age_seconds: int = 10,
) -> dict[str, int]:
    """独立持久化对账扫描（P0-02/P0-03/P0-05/P1-01/R5 P0-03）：
    1. 扫描全部长期未观察的非终态必要执行器（含 running 与 waiting_user，补偿同步丢消息）；
    2. 自动交付读取 nijika_watches 权威阶段 + 真实 Git Diff + 审查报告；直连读取原生 t3_starts、t3_threads 与实时快照；
    3. 带原 revision 乐观锁防旧观察覆盖新状态；
    4. 对 stopping 执行器持久化 stop_attempts / last_stop_attempt_at / next_stop_retry_at 退避重试，离线后上线可无人值守收敛；
    5. 按 last_observed_at ASC 公平轮转，未收敛项刷新 last_observed_at 防止前 25 条饿死后续批次。
    """
    stats = {"checked": 0, "updated": 0, "settled": 0, "stop_retried": 0}
    async with pool.acquire() as conn:
        pending = await conn.fetch(
            """SELECT id, task_thread_id, task_generation, effective_generation, source_inbox_id, launch_request_id,
                      environment_id, execution_kind, workshop_thread_id, workshop_root_id, execution_status,
                      created_at, stop_requested_at, stop_attempts, last_stop_attempt_at, next_stop_retry_at, revision
               FROM task_executions
               WHERE required_for_completion = TRUE
                 AND superseded_by_execution_id IS NULL
                 AND execution_status IN ('starting', 'running', 'waiting_user', 'reconciling', 'stopping')
                 AND (
                     last_observed_at < now() - make_interval(secs => $1)
                     OR (execution_status = 'stopping' AND (next_stop_retry_at IS NULL OR next_stop_retry_at <= now()))
                 )
               ORDER BY last_observed_at ASC, id ASC
               LIMIT 25""",
            int(max(0, min_age_seconds)),
        )
        if not pending:
            return stats
        has_t3 = bool(await conn.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"))
        watches = await workshop_state._load_nijika_watches(conn)

        def _parse_obs_dt(raw: Any) -> datetime | None:
            if isinstance(raw, datetime):
                return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
            if isinstance(raw, str) and raw.strip():
                try:
                    dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
                    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    return None
            return None

        async def _observe_device_status(
            env: str,
            sid: str,
            *,
            require_after: datetime | None = None,
            for_stop: bool = False,
        ) -> str | None:
            """R6 P0-E：仅采信在线且采样时间晚于本次启动/停止请求的真实设备观测，绝不把本地乐观 interrupted 或旧快照当终态证明。"""
            if not sid:
                return None
            req_after_dt = _parse_obs_dt(require_after)
            if callable(snapshot_status_fn):
                try:
                    snap_obs = snapshot_status_fn(env, sid)
                    if isinstance(snap_obs, dict):
                        obs_st = str(snap_obs.get("status") or "").strip().lower()
                        obs_online = bool(snap_obs.get("online"))
                        obs_dt = _parse_obs_dt(snap_obs.get("sampled_at"))
                        if obs_st and obs_online and obs_dt is not None:
                            if req_after_dt is None or obs_dt >= req_after_dt:
                                return obs_st
                except Exception:  # noqa: BLE001
                    pass
            if has_t3:
                t3_row = await conn.fetchrow(
                    """SELECT status, local_optimistic, device_observed_at, synced_at
                       FROM t3_threads WHERE environment_id = $1 AND thread_id = $2""",
                    env, sid,
                )
                if t3_row is not None and not bool(t3_row["local_optimistic"]):
                    t3_st = str(t3_row["status"] or "").strip().lower()
                    obs_dt = _parse_obs_dt(t3_row["device_observed_at"])
                    if t3_st and obs_dt is not None and (req_after_dt is None or obs_dt >= req_after_dt):
                        return t3_st
                    if not for_stop and t3_st and _map_workshop_status(t3_st) not in TERMINAL_EXEC_STATUSES:
                        sync_dt = _parse_obs_dt(t3_row["synced_at"])
                        if sync_dt is not None and (req_after_dt is None or sync_dt >= req_after_dt):
                            return t3_st
            return None

        async def _retry_stop(eid_v: int, exp_rev_v: int, cur_attempts_v: int, target_wid_v: str, env_v: str, kind_v: str) -> dict[str, Any]:
            res_d: dict[str, Any] = {"accepted": False, "confirmed_stopped": False}
            if not callable(stop_workshop_fn):
                return res_d
            try:
                raw_r = await stop_workshop_fn(
                    workshop_thread_id=target_wid_v,
                    environment_id=env_v,
                    execution_kind=kind_v,
                )
                if isinstance(raw_r, dict):
                    res_d = raw_r
                elif raw_r is True:
                    res_d = {"accepted": True, "confirmed_stopped": True}
            except Exception:  # noqa: BLE001
                log.debug("reconcile: stop_workshop_fn failed for eid=%s", eid_v, exc_info=True)
            next_att = cur_attempts_v + 1
            backoff_s = min(60, 10 * (2 ** min(next_att - 1, 3)))
            await conn.execute(
                """UPDATE task_executions
                      SET stop_attempts = $2,
                          last_stop_attempt_at = now(),
                          next_stop_retry_at = now() + make_interval(secs => $3),
                          last_observed_at = now(),
                          updated_at = now()
                    WHERE id = $1 AND revision = $4""",
                eid_v, next_att, backoff_s, exp_rev_v,
            )
            stats["stop_retried"] += 1
            return res_d

        for r in pending:
            stats["checked"] += 1
            tid = int(r["task_thread_id"])
            eid = int(r["id"])
            exp_rev = int(r["revision"] or 1)
            stop_att = int(r["stop_attempts"] or 0)
            stop_retry_due = r["next_stop_retry_at"] is None or r["next_stop_retry_at"] <= r["last_stop_attempt_at"] if (r["last_stop_attempt_at"] and r["next_stop_retry_at"]) else True
            if r["next_stop_retry_at"] is not None:
                stop_retry_due = bool(await conn.fetchval("SELECT $1 <= now()", r["next_stop_retry_at"]))
            lreq = str(r["launch_request_id"] or "")
            wid = str(r["workshop_thread_id"] or r["workshop_root_id"] or "")
            env_id = str(r["environment_id"] or "kettu-studio")
            exec_kind = str(r["execution_kind"] or "kettu_direct")
            cur_st = str(r["execution_status"] or "")
            next_st: str | None = None
            new_wid = wid
            summary = ""
            delivery_sync_payload: dict[str, Any] | None = None

            # 1) 核对原生 t3_starts 账本（解决无 ID 的 starting/reconciling）
            if not wid and r["source_inbox_id"] is not None:
                timing_raw = await conn.fetchval(
                    "SELECT timing FROM nijika_inbox WHERE id = $1",
                    int(r["source_inbox_id"]),
                )
                timing = json.loads(timing_raw) if isinstance(timing_raw, str) else (timing_raw if isinstance(timing_raw, dict) else {})
                entry = (timing.get("t3_starts") or {}).get(lreq)
                if isinstance(entry, dict):
                    outc = str(entry.get("outcome") or "").lower()
                    found_tid = str(entry.get("thread_id") or "")
                    if found_tid:
                        new_wid = found_tid
                        next_st = "stopping" if r["stop_requested_at"] is not None else "running"
                    elif outc == "failed":
                        next_st = "failed"
                        summary = str(entry.get("error") or "设备确认开工失败")
                    elif outc in ("quarantined", "unknown"):
                        next_st = "reconciling"
                elif r["stop_requested_at"] is not None:
                    next_st = "stopped"
                    summary = "开工未发出，已确认停止"

            # 2) 自动交付执行器：读取 nijika_watches 根委托权威状态（补偿 _store 同步失败，P1-01/R5 P0-03/R8 P0-02）
            watch = watches.get(f"{env_id}:{new_wid}") if new_wid else None
            d = ((watch.get("review_policy") or {}).get("delivery") if isinstance(watch, dict) else None)
            if isinstance(d, dict) and d.get("phase"):
                d_phase = str(d.get("phase") or "")
                d_waiting = bool(d.get("waiting"))
                is_unconfirmed = bool(d.get("start_unconfirmed"))
                mapped_d = (
                    "reconciling"
                    if is_unconfirmed
                    else _map_workshop_status(
                        "waiting_user" if d_waiting else d_phase,
                        delivery_phase=d_phase,
                        waiting=d_waiting,
                    )
                )
                active_sid = str(d.get("session") or "").strip() if d.get("engine") == "kettu" else str(d.get("thread") or new_wid).strip()
                # R8 P0-02 / R9 P0-02：设备开工回执丢失（start_unconfirmed / 已认领无 session）->
                # 仅按完整工作树路径段 + 项目 + 模型 + 设备归属 + 历史 session 排除反查；回写前持锁核验 d_cur['session'] 仍为空！
                if not active_sid and d.get("engine") == "kettu" and (is_unconfirmed or d.get("claimed_at")):
                    find_snap_fn = _KETTU_HOOKS.get("find_delivery_session_in_snapshot")
                    if callable(find_snap_fn):
                        excluded_sids = {
                            str(s.get("thread") or "").strip()
                            for s in (d.get("steps") or [])
                            if isinstance(s, dict) and str(s.get("thread") or "").strip()
                        }
                        found_sid = find_snap_fn(
                            root=new_wid,
                            request=str(d.get("request") or ""),
                            phase=d_phase,
                            project=str((watch or {}).get("project") or ""),
                            assigned_model=str(d.get("assigned_model") or ""),
                            excluded_sessions=excluded_sids,
                            require_after=d.get("start_unconfirmed_at") or d.get("claimed_at") or r["created_at"],
                        )
                        if isinstance(found_sid, str) and found_sid.strip():
                            cand_sid = found_sid.strip()
                            async with conn.transaction():
                                await workshop_state._lock_nijika_watches(conn)
                                w_all = await workshop_state._load_nijika_watches(conn)
                                w_cur = w_all.get(f"{env_id}:{new_wid}")
                                d_cur = ((w_cur.get("review_policy") or {}).get("delivery") if isinstance(w_cur, dict) else None)
                                if isinstance(w_cur, dict) and isinstance(d_cur, dict) and str(d_cur.get("request") or "") == str(d.get("request") or ""):
                                    existing_sid = str(d_cur.get("session") or "").strip()
                                    if existing_sid:
                                        # Worker 刚已并发登记了新鲜 session，绝不覆盖，直接采纳！
                                        active_sid = existing_sid
                                        is_unconfirmed = False
                                        watch = w_cur
                                        d = d_cur
                                    else:
                                        d_cur["session"] = cand_sid
                                        d_cur.pop("start_unconfirmed", None)
                                        d_cur.pop("start_unconfirmed_at", None)
                                        w_cur["updated_at"] = datetime.now(timezone.utc).isoformat()
                                        await workshop_state._save_nijika_watches(conn, w_all)
                                        active_sid = cand_sid
                                        is_unconfirmed = False
                                        watch = w_cur
                                        d = d_cur
                            if active_sid:
                                mapped_d = _map_workshop_status(
                                    "waiting_user" if d_waiting else d_phase,
                                    delivery_phase=d_phase,
                                    waiting=d_waiting,
                                )
                if r["stop_requested_at"] is not None or cur_st == "stopping":
                    if mapped_d in TERMINAL_EXEC_STATUSES and not is_unconfirmed:
                        next_st = mapped_d
                        summary = str(d.get("reason") or d.get("label") or "")
                    elif watch.get("stop_requested") and not active_sid and not d.get("claimed_at") and not is_unconfirmed:
                        next_st = "stopped"
                        summary = "委托尚未接单且已禁止续派，已确认停下"
                    else:
                        dev_st = await _observe_device_status(
                            env_id, active_sid,
                            require_after=r["stop_requested_at"] or r["created_at"],
                            for_stop=True,
                        ) if active_sid else None
                        if dev_st and _map_workshop_status(dev_st) in TERMINAL_EXEC_STATUSES:
                            next_st = _map_workshop_status(dev_st)
                            summary = "设备权威观测确认工坊活动会话已停下"
                        elif active_sid and stop_retry_due and callable(stop_workshop_fn):
                            res_st = await _retry_stop(eid, exp_rev, stop_att, new_wid, env_id, "kettu_delivery")
                            if res_st.get("confirmed_stopped"):
                                next_st = "stopped"
                                summary = "自动交付尚未接单并已确认禁止续派"
                        elif not active_sid and (is_unconfirmed or d.get("claimed_at")):
                            next_st = "reconciling"
                            summary = (
                                "无法自动核实设备启动状态，请前往 Kettu 人工核对原会话"
                                if stop_att >= 3
                                else "启动回执未知（start_unconfirmed），等待设备重连核实真实会话"
                            )
                            if stop_retry_due:
                                await _retry_stop(eid, exp_rev, stop_att, new_wid, env_id, "kettu_delivery")
                elif mapped_d != cur_st:
                    real_diff = ""
                    if d.get("git_diff_sealed"):
                        try:
                            real_diff = sealer.open(d["git_diff_sealed"])
                        except Exception:  # noqa: BLE001
                            real_diff = ""
                    rep_lines = []
                    for srow in (d.get("steps") or [])[-6:]:
                        try:
                            ev_txt = sealer.open(srow["evidence"]) if srow.get("evidence") else ""
                        except Exception:  # noqa: BLE001
                            ev_txt = ""
                        if ev_txt:
                            rep_lines.append(f"### {srow.get('role', '')}（{str(srow.get('head', ''))[:12]} · {srow.get('result', '')}）\n{ev_txt[:800]}")
                    delivery_sync_payload = {
                        "workshop_thread_id": new_wid,
                        "workshop_root_id": new_wid,
                        "launch_request_id": lreq,
                        "raw_status": "waiting_user" if d_waiting else d_phase,
                        "delivery_phase": d_phase,
                        "waiting": d_waiting,
                        "milestone_summary": str(d.get("reason") or d.get("label") or ""),
                        "diff_excerpt": real_diff,
                        "diff_truncated": bool(d.get("git_diff_truncated")),
                        "branch": str(d.get("git_branch") or ""),
                        "files_changed": int(d.get("git_files_changed") or 0),
                        "commit_sha": str(d.get("head") or ""),
                        "project": str((watch or {}).get("project") or ""),
                        "acceptance_verified": (d_phase == "done"),
                        "review_report": "\n\n".join(rep_lines),
                        "expected_revision": exp_rev,
                    }
            elif new_wid:
                # 3) 直连工坊：核对带在线/新鲜时间窗校验的真实设备观测（绝不采信本地乐观 interrupted 或旧快照）
                is_stopping = cur_st == "stopping" or r["stop_requested_at"] is not None
                dev_st = await _observe_device_status(
                    env_id,
                    new_wid,
                    require_after=(r["stop_requested_at"] or r["created_at"]) if is_stopping else r["created_at"],
                    for_stop=is_stopping,
                )
                if dev_st:
                    mapped = _map_workshop_status(dev_st)
                    if is_stopping and mapped in TERMINAL_EXEC_STATUSES:
                        next_st = mapped
                        summary = "设备权威观测确认工坊已结束"
                    elif is_stopping and stop_retry_due and callable(stop_workshop_fn):
                        await _retry_stop(eid, exp_rev, stop_att, new_wid, env_id, exec_kind)
                    elif not is_stopping and mapped != cur_st and mapped in ("running", "waiting_user", "done", "failed", "stopped"):
                        next_st = mapped
                elif is_stopping and stop_retry_due and callable(stop_workshop_fn):
                    await _retry_stop(eid, exp_rev, stop_att, new_wid, env_id, exec_kind)

            # 迟到拿到工坊 ID 且早已被请求停止 -> 重试发送停止指令
            if not wid and new_wid and r["stop_requested_at"] is not None and callable(stop_workshop_fn):
                await _retry_stop(eid, exp_rev, stop_att, new_wid, env_id, exec_kind)

            if delivery_sync_payload is not None:
                async with conn.transaction():
                    synced = await sync_workshop_progress(conn, sealer, **delivery_sync_payload)
                if synced:
                    stats["updated"] += 1
                    if any(x.get("changed") for x in synced):
                        stats["settled"] += 1
                continue

            if next_st is None and new_wid == wid:
                await conn.execute(
                    "UPDATE task_executions SET last_observed_at = now() WHERE id = $1 AND revision = $2",
                    eid, exp_rev,
                )
                continue

            async with conn.transaction():
                trow = await conn.fetchrow(
                    "SELECT id, task_generation FROM chat_threads WHERE id = $1 FOR UPDATE", tid
                )
                if trow is None:
                    continue
                erow = await conn.fetchrow("SELECT * FROM task_executions WHERE id = $1 FOR UPDATE", eid)
                if erow is None or str(erow["execution_status"] or "") in TERMINAL_EXEC_STATUSES:
                    continue
                if int(erow["revision"] or 1) != exp_rev:
                    continue
                eff_st = next_st or str(erow["execution_status"])
                await conn.execute(
                    """UPDATE task_executions
                          SET execution_status = $2,
                              workshop_thread_id = COALESCE(NULLIF($3, ''), workshop_thread_id),
                              workshop_root_id = COALESCE(NULLIF($3, ''), workshop_root_id),
                              summary_sealed = CASE WHEN $4 <> '' THEN $4 ELSE summary_sealed END,
                              last_observed_at = now(),
                              revision = revision + 1,
                              updated_at = now()
                        WHERE id = $1 AND revision = $5""",
                    eid, eff_st, new_wid, sealer.seal(summary[:200]) if summary else "", exp_rev,
                )
                stats["updated"] += 1
                eff_gen = int(erow["effective_generation"] if erow.get("effective_generation") is not None else (erow["task_generation"] or 0))
                cur_gen = int(trow["task_generation"] or 0)
                res = await settle_task_state(
                    conn, sealer, task_thread_id=tid,
                    expected_generation=cur_gen if eff_gen == cur_gen else eff_gen,
                    chat_summary=summary if eff_st in TERMINAL_EXEC_STATUSES else "",
                    chat_error=summary if eff_st == "failed" else "",
                )
                if res.get("changed"):
                    stats["settled"] += 1
    if stats["settled"] > 0:
        publish_tasks_changed_after_commit("reconcile_executions")
    return stats


async def request_stop(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    task_thread_id: int,
    expected_message_id: int | None = None,
    stop_message_fn: Any = None,
    stop_workshop_fn: Any = None,
) -> tuple[int, dict[str, Any]]:
    """唯一诚实任务停止协调器（P0-05 / P0-06）：
    1. 固定锁序（chat_threads -> task_executions ASC）持久化停止意图；
    2. 无 ID 的 starting 执行器绝不伪造 stopped，转 reconciling 待原生账本对账；
    3. 有 ID 的活跃执行器置 stopping 并发送停止指令；RPC 成功仅代表指令已受理，返回 202 等待权威确认，
       仅在聊天与全部必要执行器均已权威确认终态时才结算 stopped 并返回 200。
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            trow = await conn.fetchrow(
                """SELECT id, task_status, task_generation, task_active_message_id
                   FROM chat_threads
                   WHERE id = $1 AND thread_kind = 'task'
                   FOR UPDATE""",
                task_thread_id,
            )
            if trow is None:
                return 404, {"ok": False, "error": "not_found", "detail": "未找到该任务次对话"}
            status = str(trow["task_status"] or "")
            gen = int(trow["task_generation"] or 0)
            amid = int(trow["task_active_message_id"]) if trow["task_active_message_id"] is not None else None

            if expected_message_id is not None and amid is not None and int(expected_message_id) != amid:
                return 409, {"ok": False, "error": "generation_changed", "detail": "任务已进入新回合，请刷新后确认"}
            if status in TERMINAL_TASK_STATUSES:
                return 200, {"ok": True, "stopped": False, "status": status, "detail": "该任务已结束"}

            await conn.execute(
                """UPDATE chat_threads
                      SET task_stop_requested_at = COALESCE(task_stop_requested_at, now()),
                          task_resume_pending = FALSE,
                          task_resume_pending_id = NULL,
                          task_progress_label = $2,
                          updated_at = now()
                    WHERE id = $1 AND task_generation = $3""",
                task_thread_id,
                sealer.seal("正在安全停下…"),
                gen,
            )
            # R6 P0-D：停止事务原子取消含 message_created 在内的全部未完成事件预留与审批续跑意图，撤销认领权并推进 fencing revision，
            # 同时终结尚未绑定 run 的 streaming 占位消息，彻底杜绝旧消费者迟到回写或恢复复活！
            await conn.execute(
                """UPDATE task_event_triggers
                      SET status = 'cancelled_by_user',
                          reservation_id = '',
                          claimed_by = '',
                          lease_until = NULL,
                          revision = revision + 1,
                          last_error = 'stopped_by_user',
                          updated_at = now()
                    WHERE task_thread_id = $1
                      AND status IN ('pending', 'claimed', 'starting', 'message_created', 'retry_wait')""",
                task_thread_id,
            )
            await conn.execute(
                """UPDATE task_approval_resumes
                      SET status = 'cancelled',
                          claim_owner = '',
                          lease_until = NULL,
                          revision = revision + 1,
                          last_error = 'stopped_by_user',
                          updated_at = now()
                    WHERE task_thread_id = $1
                      AND status IN ('pending', 'claimed', 'message_created')""",
                task_thread_id,
            )
            await conn.execute(
                """UPDATE chat_messages
                      SET status = 'stopped',
                          finished_at = COALESCE(finished_at, now())
                    WHERE thread_id = $1
                      AND role = 'assistant'
                      AND status = 'streaming'
                      AND run_id IS NULL""",
                task_thread_id,
            )
            exec_rows = await conn.fetch(
                """SELECT * FROM task_executions
                   WHERE task_thread_id = $1
                     AND required_for_completion = TRUE
                     AND execution_status NOT IN ('done', 'failed', 'stopped')
                   ORDER BY id ASC
                   FOR UPDATE""",
                task_thread_id,
            )
            active_execs: list[dict[str, Any]] = []
            for er in exec_rows:
                has_wid = bool(str(er["workshop_thread_id"] or er["workshop_root_id"] or "").strip())
                # P0-05：尚无工坊 ID 的 starting/reconciling 绝不可直接标 stopped，必须进 reconciling 核对原生账本
                next_exec_st = "stopping" if has_wid else "reconciling"
                await conn.execute(
                    """UPDATE task_executions
                          SET stop_requested_at = COALESCE(stop_requested_at, now()),
                              execution_status = $2,
                              revision = revision + 1,
                              updated_at = now()
                        WHERE id = $1""",
                    int(er["id"]),
                    next_exec_st,
                )
                active_execs.append({**dict(er), "execution_status": next_exec_st})

    # 事务外执行停聊天 + 停工坊指令（均视为受理，绝不凭 RPC 返回值盲判已停止）
    chat_still_live = False
    stop_detail = "已发出停止指令"
    if amid is not None and callable(stop_message_fn):
        code, body = await stop_message_fn(amid)
        if code == 202 or (isinstance(body, dict) and body.get("status") == "stopping"):
            chat_still_live = True
            stop_detail = str(body.get("detail") or "已发出停止指令，等待后台停下")
        elif code not in (200, 202):
            chat_still_live = True
            stop_detail = str((body or {}).get("detail") or "停止对话尚未确认")
    elif amid is not None:
        async with pool.acquire() as conn:
            msg_st = await conn.fetchval("SELECT status FROM chat_messages WHERE id = $1", amid)
            chat_still_live = str(msg_st or "") == "streaming"

    # R8 P0-03：停止事务提交后立即撤销尚在内存队列中未被设备领取的开工 RPC
    retracted_lreqs: set[str] = set()
    revoke_fn = _KETTU_HOOKS.get("revoke_queued_start_rpcs")
    if callable(revoke_fn) and active_execs:
        lreqs = [str(er.get("launch_request_id") or "") for er in active_execs if str(er.get("launch_request_id") or "").strip()]
        if lreqs:
            try:
                res_rev = await revoke_fn(lreqs)
                if isinstance(res_rev, (set, list, tuple)):
                    retracted_lreqs = {str(x) for x in res_rev if x}
            except Exception:  # noqa: BLE001
                log.warning("task_execution: revoke_queued_start_rpcs failed for task=%s", task_thread_id, exc_info=True)

    any_exec_pending = False
    for er in active_execs:
        target_wid = str(er["workshop_thread_id"] or er["workshop_root_id"] or "").strip()
        er_lreq = str(er.get("launch_request_id") or "").strip()
        if not target_wid and er_lreq and er_lreq in retracted_lreqs:
            # RPC 在被设备领取前已明确撤回 -> 100% 证明未外发，可直接安全落 stopped
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute("SELECT 1 FROM chat_threads WHERE id = $1 FOR UPDATE", task_thread_id)
                await conn.execute(
                    """UPDATE task_executions
                          SET execution_status = 'stopped', last_observed_at = now(),
                              revision = revision + 1, updated_at = now()
                        WHERE id = $1 AND execution_status NOT IN ('done', 'failed', 'stopped')""",
                    int(er["id"]),
                )
            continue
        if not target_wid:
            # 无工坊 ID：仍处于 reconciling，必须等对账确认未发出或拿到 ID 后再停
            any_exec_pending = True
            continue
        ws_confirmed_terminal = False
        if callable(stop_workshop_fn):
            try:
                res_ws = await stop_workshop_fn(
                    workshop_thread_id=target_wid,
                    environment_id=str(er["environment_id"] or "kettu-studio"),
                    execution_kind=str(er["execution_kind"] or "kettu_direct"),
                )
                # 仅当回调明确返回权威终态确认（True 或 {"confirmed_stopped": True}）才标 stopped
                if isinstance(res_ws, dict):
                    ws_confirmed_terminal = bool(res_ws.get("confirmed_stopped"))
                else:
                    ws_confirmed_terminal = bool(res_ws is True)
            except Exception:  # noqa: BLE001
                log.warning("task_execution: stop_workshop_fn failed for exec=%s wid=%s", er["id"], target_wid, exc_info=True)
                ws_confirmed_terminal = False
        if ws_confirmed_terminal:
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute("SELECT 1 FROM chat_threads WHERE id = $1 FOR UPDATE", task_thread_id)
                await conn.execute(
                    """UPDATE task_executions
                          SET execution_status = 'stopped', last_observed_at = now(),
                              revision = revision + 1, updated_at = now()
                        WHERE id = $1 AND execution_status NOT IN ('done', 'failed', 'stopped')""",
                    int(er["id"]),
                )
        else:
            any_exec_pending = True

    # 统一结算对账
    async with pool.acquire() as conn, conn.transaction():
        settled = await settle_task_state(
            conn,
            sealer,
            task_thread_id=task_thread_id,
            expected_generation=gen,
            chat_settled_status="stopped" if not chat_still_live else None,
            live_chat_streaming=chat_still_live,
            chat_summary="已按你的指令安全停下" if (not chat_still_live and not any_exec_pending) else "",
        )
    publish_tasks_changed_after_commit("stop", thread_id=task_thread_id)

    if settled.get("status") == "stopped" and not chat_still_live and not any_exec_pending:
        return 200, {"ok": True, "stopped": True, "status": "stopped", "detail": "已安全停下"}
    return 202, {
        "ok": True,
        "stopped": False,
        "status": "stopping",
        "detail": stop_detail if chat_still_live else "已通知后台工坊停下，等待权威确认…",
    }


workshop_state.register_task_execution_hooks(
    resolve_task_for_inbox_fn=resolve_task_for_inbox,
    record_intent_fn=record_workshop_launch_intent,
    confirm_launch_fn=confirm_workshop_launch,
    sync_progress_fn=sync_workshop_progress,
    mark_stop_requested_fn=mark_stop_requested_by_workshop,
    validate_supersede_fn=validate_supersede_candidate,
)
