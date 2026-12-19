"""Wave 1：跨机桥接进程代际隔离（worker_boot_id）、租约回收（Reaper）、尾声 steer 续接与发送防重。

统一替代分散在 `nijika_bridge.watch_task` 与 `ChatBridgeRuntime._watch_bridge_task` 中的
多套超时猜测逻辑：
- 仅按 `lease_expires_at` 判定在途 Worker 是否失联，活跃续租的长任务永不被总时长上限误杀；
- Worker 重启握手 `/hello(worker_boot_id)` 毫秒级接管旧代际遗留任务；同 `boot_id` 重入完全幂等；
- 旧僵尸 `boot_id` 晚归发 `/progress` 或 `/complete` 时以 HTTP 409 原子拦截；
- 任何已启动工具调用的任务崩溃后进入显式 `error/unknown`，严禁自动重试；无副作用连续撞崩 3 次熔断。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
from typing import Any

import asyncpg
from starlette.responses import Response

from . import bg_control, http_core, workshop_kettu, workshop_state
from .auth import agent_chat_notice
from .seal import Sealer, SealError

log = logging.getLogger("hakoniwa.bridge_lease")

LEASE_TTL_SEC = max(15.0, float(os.environ.get("HAKONIWA_BRIDGE_LEASE_TTL_SEC", "90") or 90))
LEASE_CHECKPOINT_SEC = min(15.0, max(5.0, LEASE_TTL_SEC / 6.0))
STATE_TOUCH_INTERVAL_SEC = 3.0
MAX_CRASH_RETRIES = max(1, int(os.environ.get("HAKONIWA_BRIDGE_MAX_CRASH_RETRIES", "3") or 3))
LEGACY_HELLO_GRACE_SEC = 90.0

SIDE_EFFECT_UNKNOWN_ERROR = "执行过程中与小夏书房失联，部分操作可能已经开始，不会自动重跑；请先核对后再决定要不要重来"
POISON_CRASH_ERROR = "虹夏书房接连重启超过 3 次仍未跑通，已自动停下；请检查任务内容或环境后再重发"
QUEUE_TIMEOUT_ERROR = "等待虹夏书房响应超时：排了 15 分钟还没轮到"
STALLED_LEGACY_ERROR = "等待虹夏书房响应超时：她那边 10 分钟没有任何进展"

_RECOVERED_TERMINAL_STATES = frozenset({"side_effect_unknown", "poison_circuit_broken"})
_STOP_CMD_RE = re.compile(r"^/(?:stop|cancel)\b", re.I)

_HOOKS: dict[str, Any] = {}


def bind_bridge_hooks(
    *,
    ensure_state_row: Any,
    notify_inbox_wakeup: Any,
    notify_task_done: Any,
    nudge_chat: Any,
    done_waiters: dict[int, set[Any]],
    online_window_sec: float = 25.0,
    stall_sec: float = 600.0,
    queue_wait_sec: float = 900.0,
    offline_hold_sec: float = 2 * 86400.0,
) -> None:
    """由上层 nijika_bridge 注册状态行确保、唤醒广播与超限常量，避免底层反向导入。"""
    _HOOKS.update(
        ensure_state_row=ensure_state_row,
        notify_inbox_wakeup=notify_inbox_wakeup,
        notify_task_done=notify_task_done,
        nudge_chat=nudge_chat,
        done_waiters=done_waiters,
        online_window_sec=float(online_window_sec),
        stall_sec=float(stall_sec),
        queue_wait_sec=float(queue_wait_sec),
        offline_hold_sec=float(offline_hold_sec),
    )


def bind_t3_reaper(fn: Any) -> None:
    """注册孤儿工坊观察任务清理回调（来自上层 t3_chat_bridge）。"""
    _HOOKS["reap_t3"] = fn


async def _ensure_state(conn: asyncpg.Connection) -> None:
    fn = _HOOKS.get("ensure_state_row")
    if callable(fn):
        await fn(conn)
    else:
        await conn.execute("INSERT INTO nijika_bridge_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")


def _notify_wakeup() -> None:
    if callable(fn := _HOOKS.get("notify_inbox_wakeup")):
        fn()


def _notify_done(task_id: int) -> None:
    if callable(fn := _HOOKS.get("notify_task_done")):
        fn(task_id)


def _nudge_chat_cb(run_id: int | None) -> None:
    if callable(fn := _HOOKS.get("nudge_chat")):
        fn(run_id)


def boot_lease_enabled() -> bool:
    return os.environ.get("HAKONIWA_BRIDGE_BOOT_LEASE", "1") != "0"


def steer_auto_followup_enabled() -> bool:
    return os.environ.get("HAKONIWA_STEER_AUTO_FOLLOWUP", "1") != "0"


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


async def start_thread_active(conn, env: str, thread: str) -> bool:
    """检查待补挂盯梢的工坊会话是否仍处于活跃未归档状态（兼容 Kettu 快照与旧 T3 表）。"""
    if env == workshop_kettu.ENV_ID:
        bare = workshop_kettu.bare_id(thread)
        live = next((t for t in (workshop_kettu.get_snapshot().get("threads") or [])
                     if isinstance(t, dict) and workshop_kettu.bare_id(str(t.get("thread_id") or "")) == bare), None)
        return live is not None and not (live.get("archived") or str(live.get("status") or "").lower() == "interrupted")
    row = await conn.fetchrow("SELECT status,settled,archived FROM t3_threads WHERE environment_id=$1 AND thread_id=$2", env, thread)
    return bool(row and not (row["settled"] or row["archived"] or row["status"] == "interrupted"))


def format_start_receipt_prompt(*, task_id: int, condition_text: str, env: str, thread: str, project: str, title: str, raw_content: str) -> str:
    """构造后台巡检回执提示词：剥离聊天路由尾巴并显式标明非用户新消息，杜绝误把原话当新提问重答。"""
    excerpt = re.split(r"\n+【(?:主对话|常驻频道|话题)】", str(raw_content or ""), maxsplit=1)[0].strip()[:180]
    return (
        f"【系统后台巡检 · 非用户新消息】已有任务 {task_id} 的巡检回执：{condition_text}。"
        f"\n工坊位置：{env} {thread}\n原单标题：{project} {title}\n原任务摘录（仅供识别对应哪件事，严禁当新提问重答或重复排班/重提已关卡片）：{excerpt}"
        "\n要求：只核对这一条工坊会话是否真的未开工或失败；若已正常开工、已收尾或暂无需打扰，只回「（不打扰）」。"
    )


async def native_start_condition(conn, entry, now):
    if not entry or entry.get("observed") or entry.get("outcome") == "cancelled":
        return ""
    env, thread = entry.get("environment"), entry.get("thread_id")
    if not thread:
        if entry.get("registered"):
            return ""
        return "failed" if entry.get("outcome") == "failed" else "unknown"
    watches = await workshop_state._load_nijika_watches(conn)
    watch = watches.get(f"{env}:{thread}")
    if watch and watch.get("stop_requested"):
        return "cancelled"
    watched = bool(watch)
    if entry.get("registered") and not watched:
        return "cancelled"
    if env == workshop_kettu.ENV_ID:
        bare = workshop_kettu.bare_id(thread)
        if not workshop_kettu.is_online():
            return "unknown"
        live = next((t for t in (workshop_kettu.get_snapshot().get("threads") or [])
                     if isinstance(t, dict) and workshop_kettu.bare_id(str(t.get("thread_id") or "")) == bare), None)
        if live is not None:
            st = str(live.get("status") or "").strip().lower()
            if live.get("archived") or st == "interrupted":
                return "cancelled"
            if st in ("failed", "error"):
                return "observed" if watched else "failed"
            if st in ("running", "idle", "completed", "waiting") or live.get("settled") or live.get("active_run_id") or live.get("latest_run_id"):
                return "observed" if watched else "unknown"
            return "not_started"
        # Kettu sessions live in Kettu's runtime snapshot rather than legacy t3_threads; once Kettu returned a real
        # session ID (outcome='started' or workshop_start_receipts.state='started') and watch is active, count observed.
        if watched and (entry.get("outcome") == "started" or await conn.fetchval(
            "SELECT 1 FROM workshop_start_receipts WHERE environment=$1 AND thread_id=$2 AND state='started' LIMIT 1",
            env, bare,
        )):
            return "observed"
        return "unknown"
    native = await conn.fetchrow("""SELECT status,settled,archived,latest_run_id,active_run_id,synced_at
        FROM t3_threads WHERE environment_id=$1 AND thread_id=$2""", env, thread)
    if not native or native["synced_at"] < workshop_state._parse_dt(entry["requested"]):
        return "unknown"
    if native["archived"] or native["settled"] or native["status"] == "interrupted":
        return "cancelled"
    if native["status"] == "failed":
        return "observed" if watched else "failed"
    if native["active_run_id"] or native["latest_run_id"]:
        return "observed" if watched else "unknown"
    if (not workshop_state.get_env_health().get(env, {}).get("reachable") or now-native["synced_at"] >= workshop_state.WATCH_STALL_AFTER):
        return "unknown"
    return "not_started"


def background_condition(row, now):
    status = row["bridge_status"]
    timing = _json_dict(row["timing"])
    first = timing.get("first_progress_ms")
    started = row["created_at"] + timedelta(milliseconds=first) if isinstance(first, (float, int)) else None
    if status == "error":
        return "failed", started
    if status not in ("pending", "claimed"):
        return "", started
    if not started:
        return ("not_started" if (now-row["created_at"]).total_seconds() >= _HOOKS["queue_wait_sec"] else ""), None
    last = max(started, row["updated_at"] or started)
    if (now-last).total_seconds() < _HOOKS["stall_sec"]:
        return "", started
    heartbeat = workshop_state._parse_dt(timing.get("last_heartbeat_at")) or last
    return ("unknown" if (now-heartbeat).total_seconds() >= _HOOKS["stall_sec"] else "stalled"), started


async def start_receipt_anchor(conn, source, tid, *, delivery=False):
    """Only an exact run→user edge may label the notice. Never use the latest chat turn."""
    anchor = await conn.fetchrow("""SELECT o.origin_run_id,o.origin_message_id
        FROM nijika_inbox o JOIN butler_runs r ON r.id=o.origin_run_id
        JOIN chat_messages u ON u.id=r.origin_message_id AND u.role='user'
        WHERE o.id=$1 AND o.origin_thread_id=$2 AND r.origin_thread_id=$2 AND u.thread_id=$2
          AND o.origin_message_id=u.id AND r.trigger='owner' AND r.persona_id='nijika'
          AND NOT r.cancel_requested AND r.status<>'cancelled'"""
        + (" FOR SHARE OF r,u" if delivery else ""), source, tid) if tid else None
    return dict(anchor) if anchor else {"origin_run_id": None, "origin_message_id": None}


def start_receipt_key(attempt_ref: str, condition: str) -> str:
    return f"t3:start:{attempt_ref}:{condition}"


def launch_notice_key(sealer: Sealer, source: int, key: str, condition: str) -> str:
    return start_receipt_key(sealer.hmac_hex(f"{source}:{key}", context=b"workshop-launch"), condition)


async def current_start_receipt(conn, sealer, row, ctx, *, delivery=False):
    """Check the same attempt at claim and commit. A notification is not its origin."""
    source, key, condition = ctx.get("origin_task_id"), ctx.get("receipt_key"), ctx.get("condition")
    tid = ctx.get("tell_thread")
    if (type(source) is not int or not isinstance(key, str) or not key or not condition
            or ctx.get("no_observe") or row["origin_thread_id"] != tid or (ctx.get("tell") and not tid)):
        return False
    if tid is not None and (type(tid) is not int or not await conn.fetchval(
            "SELECT 1 FROM chat_threads WHERE id=$1" + (" FOR UPDATE" if delivery else ""), tid)):
        return False
    # Chat cancellation takes the run first and only touches pending front
    # tasks or background children. Never hold a pending front row waiting for it.
    origin = await conn.fetchrow("""SELECT sender,origin_run_id FROM nijika_inbox WHERE id=$1""", source)
    if not origin:
        return False
    if origin["sender"] == "owner":
        origin = await conn.fetchrow("SELECT o.timing,o.payload " + workshop_state.OWNER_DISPATCH_SQL +
            " AND o.id=$2" + (" FOR SHARE OF o,r,u" if delivery else ""), tid, source)
    else:
        rid = origin["origin_run_id"]
        if rid and not await conn.fetchval(
                "SELECT 1 FROM butler_runs WHERE id=$1 AND NOT cancel_requested AND status<>'cancelled'"
                + (" FOR SHARE" if delivery else ""), rid):
            return False
        origin = await conn.fetchrow("""SELECT timing,payload,created_at,updated_at,bridge_status FROM nijika_inbox
            WHERE id=$1 AND sender<>'owner' AND bridge_status<>'cancelled'
            AND origin_run_id IS NOT DISTINCT FROM $2::bigint AND origin_thread_id IS NOT DISTINCT FROM $3::bigint"""
            + (" FOR SHARE" if delivery else ""), source, rid, tid)
    if not origin:
        return False
    state, payload = _json_dict(origin["timing"]), _json_dict(origin["payload"])
    parent = _json_dict(payload.get("context"))
    if (state.get("start_notices", {}).get(key) != condition or parent.get("no_observe")
            or _json_dict(parent.get("wake")).get("no_observe") or bg_control.control_of(payload).get("cancel_requested")):
        return False
    anchor = await start_receipt_anchor(conn, source, tid, delivery=delivery)
    if any(ctx.get(k) is not None and ctx[k] != value for k, value in anchor.items()):
        return False
    if key == "background":
        if not (parent.get("observe_start") and parent.get("tell_thread") == tid
                and background_condition(origin, datetime.now(timezone.utc))[0] == condition):
            return False
        return anchor
    entry = state.get("t3_starts", {}).get(key)
    if not isinstance(entry, dict) or (entry.get("watch") and not getattr(sealer, "ready", False)):
        return False
    if any((entry.get(a) or "") != (ctx.get(b) or "") for a,b in (
            ("environment","environment_id"), ("thread_id","thread_id"))):
        return False
    try:
        watch = json.loads(sealer.open(entry["watch"])) if isinstance(entry.get("watch"), str) else {}
    except (ValueError, SealError, TypeError):
        return False
    if not isinstance(watch, dict) or (watch.get("tell_thread") or parent.get("tell_thread")) != tid:
        return False
    if ctx.get("tell") and not (watch.get("origin") == "chat" or parent.get("tell")):
        return False
    # Keyless legacy notices can still complete but never prove a delivery.
    if row.get("delivery_key") or ctx.get("delivery_key"):
        if (entry.get("thread_id") or watch.get("origin") != "chat"
                or row.get("delivery_key") != ctx.get("delivery_key")
                or row.get("delivery_key") != launch_notice_key(sealer, source, key, condition)):
            return False
    if delivery and entry.get("thread_id"):
        await workshop_state._lock_nijika_watches(conn)
        if entry.get("environment") != workshop_kettu.ENV_ID:
            await conn.fetchval("SELECT 1 FROM t3_threads WHERE environment_id=$1 AND thread_id=$2 FOR SHARE",
                                entry.get("environment"), entry["thread_id"])
    return anchor if await native_start_condition(conn, entry, datetime.now(timezone.utc)) == condition else False


def _open_text(sealer: Sealer | None, stored: str | None) -> str:
    if not stored:
        return ""
    if sealer is not None and sealer.ready and str(stored).startswith("enc:v1:"):
        try:
            return sealer.open(stored)
        except ValueError:
            return ""
    return str(stored)


def _seal_text(sealer: Sealer | None, text: str) -> str:
    if sealer is not None and sealer.ready:
        return sealer.seal(text)
    return text


def has_started_side_effects(row: Any, live_runs: dict[int, dict[str, Any]] | None = None) -> bool:
    """只要任一真源记录已启动过工具调用，即视为可能已产生不可逆副作用，严禁自动退回 pending。"""
    ctrl = bg_control.control_of(row["payload"])
    if (
        int(ctrl.get("tools_started") or 0) > 0
        or int(ctrl.get("tools_done") or 0) > 0
        or bool(str(ctrl.get("in_flight") or "").strip())
        or bool(ctrl.get("done_tools"))
    ):
        return True
    timing = _json_dict(row["timing"] if "timing" in row.keys() else None)
    if (
        int(timing.get("tools_started") or 0) > 0
        or int(timing.get("tools_done") or 0) > 0
        or bool(str(timing.get("in_flight_tool") or "").strip())
    ):
        return True
    rid = row["run_id"]
    if live_runs is not None and rid is not None:
        live = live_runs.get(int(rid))
        if isinstance(live, dict) and (
            live.get("active_tool") is not None
            or bool(live.get("tool_log"))
            or int(live.get("steps") or 0) > 0
        ):
            return True
    return False


def is_stale_progress_boot(
    row_status: str | None,
    row_boot: str | None,
    req_boot: str,
    *,
    crash_count: int = 0,
    state_boot: str = "",
) -> bool:
    """progress 租约代际围栏：拒绝旧僵尸 boot_id 或已被回收/接管行改写活跃运行态。"""
    if not boot_lease_enabled() or row_status is None:
        return False
    rb = str(row_boot or "").strip()
    qb = str(req_boot or "").strip()
    sb = str(state_boot or "").strip()
    if qb:
        if row_status == "pending":
            return int(crash_count or 0) > 0 or bool(rb) or (bool(sb) and sb != qb)
        return row_status != "claimed" or (bool(rb) and rb != qb)
    # 滚动升级兼容：老客户端未传 worker_boot_id，只拦截已由新客户端持锁的 claimed 行
    return bool(rb) and row_status == "claimed"


def is_stale_complete_boot(inbox_row: Any, req_boot: str, *, state_boot: str = "") -> bool:
    """complete 租约代际围栏：允许同 boot 幂等重放，拦截已被旧代接管/回收后的晚归覆写。"""
    if not boot_lease_enabled() or inbox_row is None:
        return False
    prior = str(inbox_row["bridge_status"] or "")
    rb = str((inbox_row["claimed_by_boot"] if "claimed_by_boot" in inbox_row.keys() else "") or "").strip()
    qb = str(req_boot or "").strip()
    sb = str(state_boot or "").strip()
    crashes = int((inbox_row["crash_count"] if "crash_count" in inbox_row.keys() else 0) or 0)
    rec_state = str(_json_dict(inbox_row["timing"] if "timing" in inbox_row.keys() else None).get("recovery_state") or "")

    if not qb:
        # 兼容老客户端：只有任务已被带 boot_id 的新实例认领/回收或进入熔断 unknown 时才拒绝空 boot
        if bool(rb) or rec_state in _RECOVERED_TERMINAL_STATES:
            return True
        return False

    if prior == "pending":
        return crashes > 0 or bool(rb) or (bool(sb) and sb != qb)
    if prior == "claimed":
        return bool(rb) and rb != qb
    if prior in ("done", "error", "cancelled"):
        if rec_state in _RECOVERED_TERMINAL_STATES:
            return True
        if bool(rb) and rb != qb:
            return True
    return False


async def _clear_busy_if_matching(conn: asyncpg.Connection, task_id: int, run_id: int | None) -> None:
    await conn.execute(
        """UPDATE nijika_bridge_state
           SET busy_task_id = CASE WHEN busy_task_id = $1 THEN NULL ELSE busy_task_id END,
               busy_run_id = CASE WHEN $2::bigint IS NOT NULL AND busy_run_id = $2::bigint THEN NULL ELSE busy_run_id END,
               updated_at = now()
           WHERE id = 1 AND (busy_task_id = $1 OR ($2::bigint IS NOT NULL AND busy_run_id = $2::bigint))""",
        int(task_id),
        int(run_id) if run_id is not None else None,
    )


async def _refund_schedule_budget(conn: asyncpg.Connection, job: str, error_text: str) -> None:
    cnt = await conn.fetchval(
        "SELECT count(*) FROM butler_runs WHERE job=$1 AND trigger='schedule' AND error=$2 AND started_at > now() - interval '6 hours'",
        job,
        error_text,
    )
    if int(cnt or 0) <= 3:
        await conn.execute(
            "UPDATE butler_schedule SET attempts=greatest(attempts-1, 0), next_try=NULL WHERE job=$1 AND try_slot<>last_slot",
            job,
        )


async def _save_bg_unknown_receipt(conn: asyncpg.Connection, row: Any, final_status: str) -> None:
    if row["task_kind"] == "user_chat" or row["run_id"] is not None:
        return
    ctrl = bg_control.control_of(row["payload"])
    timing = _json_dict(row["timing"] if "timing" in row.keys() else None)
    if not ctrl.get("tools_started") and timing.get("tools_started"):
        ctrl["tools_started"] = int(timing.get("tools_started") or 0)
    if not ctrl.get("tools_done") and timing.get("tools_done"):
        ctrl["tools_done"] = int(timing.get("tools_done") or 0)
    if not ctrl.get("in_flight") and timing.get("in_flight_tool"):
        ctrl["in_flight"] = str(timing.get("in_flight_tool") or "")
    rec = bg_control.make_receipt(ctrl, final_status, "")
    ctrl["in_flight"] = ""
    ctrl["pending_steer"] = ""
    ctrl["receipt"] = rec
    await bg_control._save(conn, int(row["id"]), ctrl)


async def _recover_dead_row(
    conn: asyncpg.Connection,
    brain: Any,
    row: Any,
    *,
    reason: str,
) -> tuple[str, int, int | None]:
    """在已持有 `nijika_inbox` 行锁的事务内恢复失联任务。返回 (结果态, task_id, run_id)。"""
    tid = int(row["id"])
    rid = int(row["run_id"]) if row["run_id"] is not None else None
    live_runs = getattr(brain, "live_runs", None) if brain is not None else None
    ctrl = bg_control.control_of(row["payload"])

    run_cancelled = False
    if rid is not None:
        run_cancelled = bool(await conn.fetchval(
            "SELECT coalesce(cancel_requested, false) OR status = 'cancelled' FROM butler_runs WHERE id = $1",
            rid,
        ))
    if run_cancelled:
        await conn.execute(
            """UPDATE nijika_inbox
               SET bridge_status='cancelled', error=$2, replied_at=now(), lease_expires_at=NULL
               WHERE id=$1""",
            tid,
            "用户停下了这一轮",
        )
        await conn.execute(
            """UPDATE butler_runs SET status='cancelled', error=coalesce(nullif(error,''), '用户停下了这一轮'),
               finished_at=coalesce(finished_at, now()) WHERE id=$1 AND status='running'""",
            rid,
        )
        await _clear_busy_if_matching(conn, tid, rid)
        return "cancelled", tid, rid

    if ctrl.get("cancel_requested"):
        # 已认领的后台任务在失联时没有执行端停妥证明：绝不能落成 cancelled/not_started 谎称“未执行”。
        # 保留 error + unknown 语义，禁止自动重试，明确提示核对可能已发生的副作用。
        await conn.execute(
            """UPDATE nijika_inbox
               SET bridge_status='error', error=$2, replied_at=now(), lease_expires_at=NULL,
                   timing = COALESCE(timing, '{}'::jsonb) || jsonb_build_object('recovery_state', 'cancel_unknown', 'recovery_reason', $3::text)
               WHERE id=$1""",
            tid,
            "已要求停止但执行端失联，状态无法确认，不会自动重试，请核对是否有未撤回操作",
            reason[:60],
        )
        await _save_bg_unknown_receipt(conn, row, "error")
        await _clear_busy_if_matching(conn, tid, rid)
        return "error", tid, rid

    if has_started_side_effects(row, live_runs):
        await conn.execute(
            """UPDATE nijika_inbox
               SET bridge_status='error', error=$2, replied_at=now(), lease_expires_at=NULL,
                   timing = COALESCE(timing, '{}'::jsonb) || jsonb_build_object('recovery_state', 'side_effect_unknown', 'recovery_reason', $3::text)
               WHERE id=$1""",
            tid,
            SIDE_EFFECT_UNKNOWN_ERROR,
            reason[:60],
        )
        if rid is not None:
            r_upd = await conn.fetchrow(
                """UPDATE butler_runs SET status='failed', error=$2, finished_at=now()
                   WHERE id=$1 AND status='running' RETURNING job, trigger""",
                rid,
                SIDE_EFFECT_UNKNOWN_ERROR,
            )
            if r_upd and r_upd["trigger"] == "schedule":
                await _refund_schedule_budget(conn, str(r_upd["job"]), SIDE_EFFECT_UNKNOWN_ERROR)
        else:
            await _save_bg_unknown_receipt(conn, row, "error")
        await _clear_busy_if_matching(conn, tid, rid)
        return "side_effect_unknown", tid, rid

    next_crash = int((row["crash_count"] if "crash_count" in row.keys() else 0) or 0) + 1
    if next_crash < MAX_CRASH_RETRIES:
        await conn.execute(
            """UPDATE nijika_inbox
               SET bridge_status='pending', claimed_at=NULL, claimed_by_boot=NULL,
                   lease_expires_at=NULL, crash_count=$2, updated_at=now()
               WHERE id=$1""",
            tid,
            next_crash,
        )
        await _clear_busy_if_matching(conn, tid, rid)
        return "requeued", tid, rid

    await conn.execute(
        """UPDATE nijika_inbox
           SET bridge_status='error', error=$2, replied_at=now(), lease_expires_at=NULL, crash_count=$3,
               timing = COALESCE(timing, '{}'::jsonb) || jsonb_build_object('recovery_state', 'poison_circuit_broken', 'recovery_reason', $4::text)
           WHERE id=$1""",
        tid,
        POISON_CRASH_ERROR,
        next_crash,
        reason[:60],
    )
    if rid is not None:
        r_upd = await conn.fetchrow(
            """UPDATE butler_runs SET status='failed', error=$2, finished_at=now()
               WHERE id=$1 AND status='running' RETURNING job, trigger""",
            rid,
            POISON_CRASH_ERROR,
        )
        if r_upd and r_upd["trigger"] == "schedule":
            await _refund_schedule_budget(conn, str(r_upd["job"]), POISON_CRASH_ERROR)
    else:
        await _save_bg_unknown_receipt(conn, row, "error")
    await _clear_busy_if_matching(conn, tid, rid)
    return "poison_broken", tid, rid


async def _finalize_pending_timeout_row(
    conn: asyncpg.Connection,
    task_id: int,
    run_id: int | None,
    error_msg: str,
) -> None:
    await conn.execute(
        "UPDATE nijika_inbox SET bridge_status='error', error=$2, replied_at=now(), lease_expires_at=NULL WHERE id=$1",
        task_id,
        error_msg,
    )
    if run_id is not None:
        r_upd = await conn.fetchrow(
            """UPDATE butler_runs SET status='failed', error=$2, finished_at=now()
               WHERE id=$1 AND status='running' RETURNING job, trigger""",
            run_id,
            error_msg,
        )
        if r_upd and r_upd["trigger"] == "schedule":
            await _refund_schedule_budget(conn, str(r_upd["job"]), error_msg)
    await _clear_busy_if_matching(conn, task_id, run_id)


async def on_worker_hello(
    pool: asyncpg.Pool,
    sealer: Sealer | None,
    brain: Any,
    *,
    boot_id: str,
    host: str = "wsl-nijika",
    session_id: str = "",
) -> dict[str, Any]:
    """WSL 桥接启动或断网重连握手：登记新 boot_id，并立刻回收旧代际 Worker 遗留的 claimed 任务。"""
    del sealer
    clean_boot = str(boot_id or "").strip()[:64]
    if not clean_boot:
        raise ValueError("缺少 worker_boot_id")

    recovered: dict[str, int] = {"requeued": 0, "side_effect_unknown": 0, "poison_broken": 0, "cancelled": 0}
    requeued_ids: list[tuple[int, int | None]] = []
    terminal_ids: list[tuple[int, int | None]] = []

    async with pool.acquire() as conn, conn.transaction():
        await _ensure_state(conn)
        prev_boot = str(await conn.fetchval("SELECT coalesce(worker_boot_id, '') FROM nijika_bridge_state WHERE id=1") or "")
        online_win = float(_HOOKS.get("online_window_sec", 25.0))
        await conn.execute(
            """UPDATE nijika_bridge_state
               SET host = $1,
                   session_id = CASE WHEN $2 <> '' THEN $2 ELSE session_id END,
                   worker_boot_id = $3,
                   boot_seen_at = CASE WHEN boot_seen_at IS NULL OR last_seen_at < now() - make_interval(secs => $4) THEN now() ELSE boot_seen_at END,
                   last_seen_at = now(),
                   updated_at = now()
               WHERE id = 1""",
            str(host or "wsl-nijika").strip()[:120],
            str(session_id or "").strip()[:160],
            clean_boot,
            online_win,
        )
        if boot_lease_enabled():
            dead_rows = await conn.fetch(
                """SELECT i.* FROM nijika_inbox i
                   WHERE i.bridge_status = 'claimed'
                     AND i.task_kind <> 'legacy'
                     AND i.sender <> 't3_workshop'
                     AND (
                         (i.claimed_by_boot IS NOT NULL AND i.claimed_by_boot <> $1)
                         OR (
                             i.claimed_by_boot IS NULL
                             AND greatest(
                                 i.claimed_at,
                                 i.updated_at,
                                 CASE WHEN COALESCE(i.timing->>'last_heartbeat_at', '') <> ''
                                      THEN (i.timing->>'last_heartbeat_at')::timestamptz
                                      ELSE i.claimed_at END
                             ) < now() - make_interval(secs => $2)
                         )
                     )
                   FOR UPDATE OF i SKIP LOCKED""",
                clean_boot,
                LEGACY_HELLO_GRACE_SEC,
            )
            for row in dead_rows:
                outcome, tid, rid = await _recover_dead_row(conn, brain, row, reason=f"worker_hello:{prev_boot or 'legacy'}->{clean_boot}")
                recovered[outcome] = recovered.get(outcome, 0) + 1
                if outcome == "requeued":
                    requeued_ids.append((tid, rid))
                else:
                    terminal_ids.append((tid, rid))

    if brain is not None:
        live_runs = getattr(brain, "live_runs", None)
        if isinstance(live_runs, dict):
            for _tid, rid in requeued_ids:
                if rid is not None and rid in live_runs:
                    live_runs[rid] = {"phase": "thinking", "steps": 0, "active_tool": None, "tool_log": [], "partial_text": ""}
            for _tid, rid in terminal_ids:
                if rid is not None:
                    live_runs.pop(rid, None)

    if requeued_ids:
        _notify_wakeup()
    for tid, rid in terminal_ids:
        _notify_done(tid)
        _nudge_chat_cb(rid)

    return {"ok": True, "worker_boot_id": clean_boot, "recovered": recovered}


async def reap_expired_tasks(
    pool: asyncpg.Pool,
    sealer: Sealer | None,
    brain: Any = None,
    *,
    startup_orphan_cleanup: bool = False,
) -> dict[str, int]:
    """统一租约与队列 Reaper：回收租约真正过期的任务、排队超时任务与失效忙碌标记，绝不误杀持续续租的长任务。"""
    reap_t3 = _HOOKS.get("reap_t3")
    t3_reaped = await reap_t3(pool, sealer, idle_sec=120) if callable(reap_t3) else 0
    counts: dict[str, int] = {"t3_reaped": int(t3_reaped), "requeued": 0, "side_effect_unknown": 0, "poison_broken": 0, "cancelled": 0, "queue_timed_out": 0, "orphan_runs": 0}
    requeued_ids: list[tuple[int, int | None]] = []
    terminal_ids: list[tuple[int, int | None]] = []
    online_win = float(_HOOKS.get("online_window_sec", 25.0))
    stall_sec = float(_HOOKS.get("stall_sec", 600.0))
    offline_hold = float(_HOOKS.get("offline_hold_sec", 2 * 86400.0))
    queue_wait = float(_HOOKS.get("queue_wait_sec", 900.0))

    async with pool.acquire() as conn, conn.transaction():
        await _ensure_state(conn)
        st_row = await conn.fetchrow(
            "SELECT last_seen_at >= now() - make_interval(secs => $1) AS online, boot_seen_at FROM nijika_bridge_state WHERE id = 1",
            online_win,
        )
        online = bool(st_row and st_row["online"])
        boot_seen_at = st_row["boot_seen_at"] if st_row else None

        # 1) 仅回收租约过期的 claimed 任务（以及兼容无租约老客户端的超 10 分钟失声任务）；持续续租的长任务永不进入此集
        expired_claimed = await conn.fetch(
            """SELECT i.* FROM nijika_inbox i
               WHERE i.bridge_status = 'claimed'
                 AND i.task_kind <> 'legacy'
                 AND i.sender <> 't3_workshop'
                 AND (
                     (i.lease_expires_at IS NOT NULL AND i.lease_expires_at < now())
                     OR (
                         i.lease_expires_at IS NULL AND i.claimed_by_boot IS NULL
                         AND greatest(
                             i.claimed_at,
                             i.updated_at,
                             CASE WHEN COALESCE(i.timing->>'last_heartbeat_at', '') <> ''
                                  THEN (i.timing->>'last_heartbeat_at')::timestamptz
                                  ELSE i.claimed_at END
                         ) < now() - make_interval(secs => $1)
                     )
                 )
               FOR UPDATE OF i SKIP LOCKED""",
            stall_sec,
        )
        for row in expired_claimed:
            outcome, tid, rid = await _recover_dead_row(conn, brain, row, reason="lease_expired")
            counts[outcome] = counts.get(outcome, 0) + 1
            if outcome == "requeued":
                requeued_ids.append((tid, rid))
            else:
                terminal_ids.append((tid, rid))

        # 2) pending 队列超时（离线时间不计入排队超限，离线 48h 才过期）
        expired_pending = await conn.fetch(
            """SELECT i.id, i.run_id FROM nijika_inbox i
               WHERE i.bridge_status = 'pending'
                 AND i.task_kind = 'user_chat'
                 AND (
                     (NOT $1::boolean AND i.created_at < now() - make_interval(secs => $2))
                     OR (
                         $1::boolean
                         AND greatest(i.created_at, COALESCE($4::timestamptz, i.created_at)) < now() - make_interval(secs => $3)
                         AND i.updated_at < now() - make_interval(secs => $3)
                     )
                 )
               FOR UPDATE OF i SKIP LOCKED""",
            online,
            offline_hold,
            queue_wait,
            boot_seen_at,
        )
        for prow in expired_pending:
            tid, rid = int(prow["id"]), (int(prow["run_id"]) if prow["run_id"] is not None else None)
            await _finalize_pending_timeout_row(conn, tid, rid, QUEUE_TIMEOUT_ERROR)
            counts["queue_timed_out"] += 1
            terminal_ids.append((tid, rid))

        # 3) 孤儿 running butler_runs（启动全清；运行期仅收尾其 inbox 已进入终态的断链行，不误伤非桥接直连 LLM）
        if startup_orphan_cleanup:
            orphan_err = "服务重启，这一轮没跑完"
            orphan_rows = await conn.fetch(
                """UPDATE butler_runs r SET status='failed', error=$1, finished_at=now()
                   WHERE status='running' AND NOT EXISTS (
                       SELECT 1 FROM nijika_inbox i WHERE i.run_id=r.id
                       AND i.task_kind <> 'legacy' AND i.bridge_status IN ('pending','claimed')
                   ) RETURNING job, trigger""",
                orphan_err,
            )
        else:
            orphan_err = "执行过程中与小夏书房失联，没有完成"
            orphan_rows = await conn.fetch(
                """UPDATE butler_runs r SET status='failed', error=$1, finished_at=now()
                   WHERE status='running'
                     AND EXISTS (SELECT 1 FROM nijika_inbox i WHERE i.run_id=r.id AND i.task_kind <> 'legacy')
                     AND NOT EXISTS (
                         SELECT 1 FROM nijika_inbox i WHERE i.run_id=r.id
                         AND i.task_kind <> 'legacy' AND i.bridge_status IN ('pending','claimed')
                     )
                   RETURNING job, trigger""",
                orphan_err,
            )
        counts["orphan_runs"] = len(orphan_rows)
        for job_name in sorted({str(r["job"]) for r in orphan_rows if r["trigger"] == "schedule"}):
            await _refund_schedule_budget(conn, job_name, orphan_err)

        # 4) 清理失效忙碌指针
        await conn.execute(
            """UPDATE nijika_bridge_state b SET busy_task_id=NULL WHERE busy_task_id IS NOT NULL AND EXISTS (
                   SELECT 1 FROM nijika_inbox i WHERE i.id=b.busy_task_id AND i.bridge_status IN ('done','cancelled','error'))"""
        )
        await conn.execute(
            """UPDATE nijika_bridge_state b SET busy_run_id=NULL WHERE busy_run_id IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM butler_runs r WHERE r.id=b.busy_run_id AND r.status='running')"""
        )

    if brain is not None and isinstance(getattr(brain, "live_runs", None), dict):
        for _tid, rid in requeued_ids:
            if rid is not None and rid in brain.live_runs:
                brain.live_runs[rid] = {"phase": "thinking", "steps": 0, "active_tool": None, "tool_log": [], "partial_text": ""}
        for _tid, rid in terminal_ids:
            if rid is not None:
                brain.live_runs.pop(rid, None)

    if requeued_ids:
        _notify_wakeup()
    for tid, rid in terminal_ids:
        _notify_done(tid)
        _nudge_chat_cb(rid)

    return counts


async def enqueue_steer_followup(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    parent_task_id: int,
    parent_run_id: int,
    raw_steer_text: str,
    parent_ctx: dict[str, Any],
    end_turn_reason: str = "",
) -> tuple[int, int] | None:
    """将活跃未取消回合尾声未消费的 user steer 自动续排成同线程下一轮（按 steer_followup_of 严格去重）。"""
    if not steer_auto_followup_enabled() or end_turn_reason == "awaiting_user_selection":
        return None
    lines = [ln.strip() for ln in str(raw_steer_text or "").splitlines() if ln.strip() and not _STOP_CMD_RE.match(ln.strip())]
    steer_text = "\n".join(lines).strip()[:4000]
    if not steer_text:
        return None

    parent = await conn.fetchrow(
        """SELECT id, job, trigger, status, cancel_requested, request_context,
                  persona_id, origin_thread_id, origin_message_id
           FROM butler_runs WHERE id=$1 FOR UPDATE""",
        int(parent_run_id),
    )
    if parent is None or parent["cancel_requested"] or parent["status"] != "done":
        return None
    if await conn.fetchval("SELECT 1 FROM nijika_inbox WHERE steer_followup_of=$1", int(parent_task_id)):
        return None

    parent_rc = _json_dict(_open_text(sealer, parent["request_context"]))
    # 任务次对话严禁静默脱离消息树自动续排（红队 P0-3）：任务续聊必须经新消息 + on_turn_started 绑定代际
    if parent_ctx.get("task_thread") is True or parent_rc.get("task_thread") is True:
        return None
    raw_tid = parent_ctx.get("chat_thread_id") or parent_rc.get("chat_thread_id") or parent["origin_thread_id"]
    chat_tid = int(raw_tid) if raw_tid is not None and str(raw_tid).isdigit() else None
    conv_root = parent_ctx.get("conversation_root") or parent_rc.get("conversation_root") or int(parent_run_id)

    fu_ctx: dict[str, Any] = {}
    for k in (
        "conversation_root", "main_thread", "reply_form",
        "scope", "chat_scope", "scope_same_thread", "focus_context", "pinned_topic",
        "agent_chat", "actor", "agent_speaker", "_caller_scopes", "caller_scopes", "relayed_consent_id",
        "no_observe", "sensitive", "persona_id", "origin_thread_id", "origin_message_id",
        "effort", "depth", "use_deep", "job", "trigger", "client_surface",
    ):
        val = parent_ctx[k] if k in parent_ctx else parent_rc.get(k)
        if val is not None:
            fu_ctx[k] = val
    fu_ctx["conversation_root"] = conv_root
    if chat_tid is not None:
        fu_ctx["chat_thread_id"] = chat_tid
        fu_ctx["tell"] = True
        fu_ctx["tell_thread"] = chat_tid
    fu_ctx["steer_followup_of_task"] = int(parent_task_id)
    fu_ctx["steer_followup_of_run"] = int(parent_run_id)
    trig = str(parent["trigger"] or "owner")
    w_ctx = parent_ctx.get("wake") if isinstance(parent_ctx.get("wake"), dict) else {}
    w_rc = parent_rc.get("wake") if isinstance(parent_rc.get("wake"), dict) else {}
    trusted = (w_ctx.get("trusted_input") is not False) and (w_rc.get("trusted_input") is not False)
    actor_str = str(fu_ctx.get("actor") or trig or "").strip()
    if (trig.startswith("key:") or actor_str.startswith("key:") or fu_ctx.get("agent_chat") is True) and trig != "subconscious":
        trusted = False
    fu_ctx["wake"] = {"trusted_input": trusted, "allow_silence": False}

    fu_run_id = await conn.fetchval(
        """INSERT INTO butler_runs(job, trigger, model, input, thread_id, request_context, persona_id, origin_thread_id, origin_message_id, status)
           VALUES ($1, $2, 'hermes-nijika', $3, $4, $5, $6, $7, $8, 'running') RETURNING id""",
        str(parent["job"] or "ask"),
        trig,
        _seal_text(sealer, steer_text),
        int(parent_run_id),
        _seal_text(sealer, json.dumps(fu_ctx, ensure_ascii=False, default=str)),
        str(parent["persona_id"] or "nijika"),
        parent["origin_thread_id"],
        parent["origin_message_id"],
    )
    if fu_ctx.get("agent_chat") is True:
        prompt = agent_chat_notice(str(fu_ctx.get("agent_speaker") or trig)) + (
            f"{steer_text}\n\n（注：这是同一外部代理对话中紧接着发来的补充内容，身份与权限边界保持不变。）"
        )
    else:
        prompt = f"{steer_text}\n\n（注：这是你上一轮收尾时他紧接着发来的补充插话，请顺着刚才同一段对话的上下文直接接着回复或处理。）"
    fu_task_id = await conn.fetchval(
        """INSERT INTO nijika_inbox(
               sender, project, content, priority, task_kind, run_id, job, payload,
               persist_history, persona_id, origin_thread_id, origin_run_id, origin_message_id, steer_followup_of
           ) VALUES ($1, '', $2, 'urgent', 'user_chat', $3, $4, $5::jsonb, TRUE, $6, $7, $8, $9, $10)
           ON CONFLICT (steer_followup_of) WHERE steer_followup_of IS NOT NULL DO NOTHING
           RETURNING id""",
        str(parent["trigger"] or "owner"),
        _seal_text(sealer, prompt),
        int(fu_run_id),
        str(parent["job"] or "ask"),
        {"context": fu_ctx},
        str(parent["persona_id"] or "nijika"),
        parent["origin_thread_id"],
        int(parent_run_id),
        parent["origin_message_id"],
        int(parent_task_id),
    )
    if fu_task_id is None:
        await conn.execute("DELETE FROM butler_runs WHERE id=$1", int(fu_run_id))
        return None
    await conn.execute("UPDATE butler_runs SET pending_steer='' WHERE id=$1", int(parent_run_id))
    return int(fu_task_id), int(fu_run_id)


async def lookup_client_nonce_replay(
    conn: asyncpg.Connection,
    sealer: Sealer,
    thread_id: int,
    client_nonce: str | None,
    *,
    parent_id: int | None = None,
    text: str = "",
    file_ids: list[str] | tuple[str, ...] = (),
    live_job_fn: Any,
    msg_fn: Any,
    thread_full_fn: Any,
    has_followup_fn: Any,
    frame_fn: Any,
    sse_fn: Any,
) -> Any | None:
    """弱网重试相同 client_nonce 时核对负载一致后复用活任务或 SSE 回放；同 nonce 不同内容报 409 拒绝。"""
    if not client_nonce:
        return None
    user_row = await conn.fetchrow(
        "SELECT * FROM chat_messages WHERE thread_id=$1 AND client_nonce=$2 AND role='user' ORDER BY id LIMIT 1",
        int(thread_id),
        client_nonce,
    )
    if user_row is None:
        return None
    try:
        raw_parts = json.loads(_open_text(sealer, user_row["parts"]) or "[]")
    except Exception:  # noqa: BLE001
        raw_parts = []
    stored_parts = [p for p in raw_parts if isinstance(p, dict)] if isinstance(raw_parts, list) else []
    stored_text = "\n".join(str(p.get("text") or "") for p in stored_parts if p.get("type") == "text")
    stored_fids = [str(p.get("file_id") or "") for p in stored_parts if p.get("file_id")]
    req_text = text if str(text or "").strip() else ""
    req_fids = [str(fid) for fid in (file_ids or ())]
    parent_match = (user_row["parent_id"] == parent_id)
    if not parent_match and parent_id is not None and user_row["parent_id"] is not None:
        cur_pid = user_row["parent_id"]
        for _ in range(8):
            pr = await conn.fetchrow("SELECT role, parent_id FROM chat_messages WHERE id=$1", cur_pid)
            if pr is None or pr["role"] != "assistant":
                break
            cur_pid = pr["parent_id"]
            if cur_pid == parent_id:
                parent_match = True
                break
    if not parent_match or stored_text != req_text or stored_fids != req_fids:
        return http_core._json(409, {"error": "nonce_mismatch", "detail": "该发送标识已被另一条不同内容占用，请刷新后重试"})

    asst_row = await conn.fetchrow(
        "SELECT * FROM chat_messages WHERE parent_id=$1 AND role='assistant' ORDER BY id DESC LIMIT 1",
        user_row["id"],
    )
    if asst_row is None:
        return http_core._json(409, {"error": "nonce_in_flight", "detail": "上一条同标识消息正在处理中，请稍候"})
    live = live_job_fn(asst_row["id"])
    if live is None and str(asst_row["status"] or "") == "streaming":
        await asyncio.sleep(0.05)
        live = live_job_fn(asst_row["id"])
    if live is not None:
        return live

    thread_obj = await thread_full_fn(conn, sealer, int(thread_id))
    user_obj = msg_fn(sealer, user_row)
    asst_obj = msg_fn(sealer, asst_row)
    pending_fu = await has_followup_fn(conn, int(thread_id))
    status = str(asst_row["status"] or "done")
    tin = int(asst_row["tokens_in"] or 0)
    tout = int(asst_row["tokens_out"] or 0)

    async def _replay():
        yield frame_fn(1, "start", {"thread": thread_obj, "user": user_obj, "assistant": asst_obj})
        if status == "failed":
            yield frame_fn(2, "error", {"message": asst_obj})
        else:
            yield frame_fn(2, "done", {"message": asst_obj, "usage": {"in": tin, "out": tout}, "pending_followup": pending_fu})

    return sse_fn(_replay())


async def inspect_progress_fast_path(
    conn: asyncpg.Connection,
    task_id: int,
    run_id: int | None,
    *,
    worker_boot_id: str,
    session_id: str,
    moved: bool,
    has_visible: bool,
    body: dict[str, Any],
) -> dict[str, Any]:
    """流式进度热路径无锁单次只读检查：严格保持 boot 租约围栏、cancel 与 steer 线性一致，
    仅在工具副作用、首次 TTFT 里程碑或租约检查点到期时才触发写事务。"""
    has_tool = isinstance(body.get("tool_start"), dict) or isinstance(body.get("tool_done"), dict)
    row = await conn.fetchrow(
        """SELECT i.bridge_status, i.claimed_by_boot, i.crash_count, i.task_kind, i.created_at, i.run_id,
                  coalesce(s.worker_boot_id, '') AS state_boot,
                  (s.id IS NULL OR s.last_seen_at IS NULL
                   OR s.last_seen_at < now() - make_interval(secs => $4)
                   OR ($3 <> '' AND s.session_id IS DISTINCT FROM $3)) AS needs_state_touch,
                  (
                      NOT (COALESCE(i.timing, '{}'::jsonb) ? 'first_progress_ms')
                      OR ($5::boolean AND NOT (COALESCE(i.timing, '{}'::jsonb) ? 'first_visible_ms'))
                      OR i.updated_at IS NULL
                      OR i.updated_at < now() - make_interval(secs => $6)
                      OR (
                          i.bridge_status = 'claimed' AND $7::boolean
                          AND (i.lease_expires_at IS NULL OR i.lease_expires_at < now() + make_interval(secs => $8))
                      )
                  ) AS needs_moved_checkpoint,
                  (
                      i.bridge_status = 'claimed' AND (
                          ($7::boolean AND (i.lease_expires_at IS NULL OR i.lease_expires_at < now() + make_interval(secs => $8)))
                          OR COALESCE(i.timing->>'last_heartbeat_at', '') = ''
                          OR (i.timing->>'last_heartbeat_at')::timestamptz < now() - make_interval(secs => $6)
                      )
                  ) AS needs_hb_checkpoint,
                  (r.cancel_requested OR r.status <> 'running') AS run_cancelled,
                  coalesce(r.pending_steer, '') AS pending_steer
           FROM nijika_inbox i
           LEFT JOIN nijika_bridge_state s ON s.id = 1
           LEFT JOIN butler_runs r ON r.id = COALESCE($2::bigint, i.run_id)
           WHERE i.id = $1""",
        int(task_id),
        int(run_id) if run_id is not None else None,
        session_id,
        STATE_TOUCH_INTERVAL_SEC,
        bool(has_visible),
        LEASE_CHECKPOINT_SEC,
        bool(worker_boot_id),
        max(5.0, LEASE_TTL_SEC - LEASE_CHECKPOINT_SEC),
    )
    if row is None:
        return {"found": False, "stale_boot": False, "needs_inbox_write": False, "needs_state_touch": True}
    stale = is_stale_progress_boot(
        row["bridge_status"],
        row["claimed_by_boot"],
        worker_boot_id,
        crash_count=int(row["crash_count"] or 0),
        state_boot=str(row["state_boot"] or ""),
    )
    if stale:
        return {"found": True, "stale_boot": True, "bridge_status": str(row["bridge_status"] or "")}
    needs_inbox_write = bool(
        has_tool
        or (moved and row["needs_moved_checkpoint"])
        or ((not moved) and row["needs_hb_checkpoint"])
    )
    resolved_run_id = int(run_id) if run_id is not None else (int(row["run_id"]) if row["run_id"] is not None else None)
    return {
        "found": True,
        "stale_boot": False,
        "bridge_status": str(row["bridge_status"] or ""),
        "task_kind": str(row["task_kind"] or ""),
        "created_at": row["created_at"],
        "run_id": resolved_run_id,
        "run_cancelled": bool(row["run_cancelled"]),
        "pending_steer": str(row["pending_steer"] or ""),
        "needs_inbox_write": needs_inbox_write,
        "needs_state_touch": bool(row["needs_state_touch"]),
    }


async def apply_progress_db_step(
    conn: asyncpg.Connection,
    *,
    task_id: int | None,
    run_id: int | None,
    session_id: str,
    worker_boot_id: str,
    moved: bool,
    has_visible: bool,
    body: dict[str, Any],
    subtract_steer_fn: Any,
    notify_progress_fn: Any,
) -> dict[str, Any]:
    """路线 A 进度上报 DB 协调层：
    - cancel_probe 严格走锁内原子读（杜绝后台浏览器门禁读到过期 cancel/boot 快照）；
    - 普通续字帧在 15s 租约与 3s 状态窗口内走单次无锁只读 SELECT（0 写锁 / 0 WAL）；
    - 若任一写步骤（租约续期 / 工具副作用 / 状态行触摸）执行过，则在写后重新核对 butler_runs，绝不复用写前快照。
    """
    strict_probe = bool(body.get("cancel_probe"))
    cancel_requested = False
    steer_text = ""
    wrote_db = False
    fast: dict[str, Any] | None = None
    needs_state_touch = True
    prog_row: Any = None

    if task_id is not None:
        if not strict_probe:
            fast = await inspect_progress_fast_path(
                conn, task_id, run_id,
                worker_boot_id=worker_boot_id, session_id=session_id,
                moved=moved, has_visible=has_visible, body=body,
            )
            if fast.get("stale_boot"):
                return {"stale_boot": True, "cancel_requested": True, "run_id": run_id, "steer_text": ""}
            needs_state_touch = bool(fast.get("needs_state_touch", True))
            st: str | None = fast.get("bridge_status")
            if fast.get("needs_inbox_write"):
                async with conn.transaction():
                    stale_boot, prog_row, st = await record_progress_and_renew_lease(
                        conn, task_id, worker_boot_id=worker_boot_id, moved=moved, has_visible=has_visible, body=body,
                    )
                    if stale_boot:
                        return {"stale_boot": True, "cancel_requested": True, "run_id": run_id, "steer_text": ""}
                wrote_db = True
            elif moved and fast.get("found"):
                prog_row = fast
            cancel_requested = cancel_requested or st == "cancelled"
            if run_id is None and fast.get("found"):
                run_id = fast.get("run_id")
        else:
            # 放行前 cancel_probe：在同一事务内锁住收件与回合，确保换代租约与取消状态强线性一致
            async with conn.transaction():
                row = await conn.fetchrow(
                    """SELECT id, bridge_status, claimed_by_boot, crash_count, run_id, task_kind,
                              payload->'control' AS ctrl
                       FROM nijika_inbox WHERE id = $1 FOR UPDATE""",
                    int(task_id),
                )
                if row is not None:
                    state_boot = str(await conn.fetchval("SELECT coalesce(worker_boot_id, '') FROM nijika_bridge_state WHERE id=1") or "")
                    if is_stale_progress_boot(
                        row["bridge_status"], row["claimed_by_boot"], worker_boot_id,
                        crash_count=int(row["crash_count"] or 0), state_boot=state_boot,
                    ):
                        return {"stale_boot": True, "cancel_requested": True, "run_id": run_id, "steer_text": ""}
                    cancel_requested = cancel_requested or str(row["bridge_status"] or "") == "cancelled"
                    if run_id is None and row["run_id"] is not None:
                        run_id = int(row["run_id"])
                    if run_id is None and str(row["task_kind"] or "") != "user_chat":
                        raw_ctrl = row["ctrl"]
                        if isinstance(raw_ctrl, str):
                            try:
                                raw_ctrl = json.loads(raw_ctrl)
                            except ValueError:
                                raw_ctrl = None
                        ctrl = bg_control.control_of({"control": raw_ctrl})
                        if ctrl.get("cancel_requested"):
                            cancel_requested = True
                        elif not cancel_requested and body.get("steer_ack_mode"):
                            cur_bg_ps = str(ctrl.get("pending_steer") or "").strip()
                            if cur_bg_ps:
                                steer_text = bg_control._subtract(cur_bg_ps, str(body.get("acked_steer") or ""))
                if run_id is not None:
                    rrow = await conn.fetchrow(
                        "SELECT cancel_requested OR status <> 'running' AS cancelled, coalesce(pending_steer, '') AS pending_steer FROM butler_runs WHERE id = $1 FOR UPDATE",
                        int(run_id),
                    )
                    if rrow and rrow["cancelled"]:
                        cancel_requested = True
                    elif rrow:
                        cur_ps = str(rrow["pending_steer"] or "").strip()
                        if cur_ps and body.get("steer_ack_mode"):
                            steer_text = subtract_steer_fn(cur_ps, str(body.get("acked_steer") or ""))
            return {"stale_boot": False, "cancel_requested": cancel_requested, "run_id": run_id, "steer_text": steer_text}

    if prog_row is not None:
        await notify_progress_fn(conn, task_id=task_id, prog_row=prog_row, body=body)

    if needs_state_touch:
        await _ensure_state(conn)
        await conn.execute(
            """UPDATE nijika_bridge_state
               SET last_seen_at = now(), updated_at = now(),
                   session_id = CASE WHEN $1 <> '' THEN $1 ELSE session_id END
               WHERE id = 1
                 AND (last_seen_at < now() - make_interval(secs => $2)
                      OR ($1 <> '' AND session_id IS DISTINCT FROM $1))""",
            session_id,
            float(STATE_TOUCH_INTERVAL_SEC),
        )
        wrote_db = True

    if task_id is not None and run_id is None:
        bg_cancel, steer_text = await bg_control.on_progress(conn, task_id, body)
        cancel_requested = cancel_requested or bg_cancel
    if run_id is not None:
        if not wrote_db and fast is not None and fast.get("found") and (body.get("steer_ack_mode") or not fast.get("pending_steer")):
            if fast.get("run_cancelled"):
                cancel_requested = True
            if not cancel_requested:
                cur_ps = str(fast.get("pending_steer") or "").strip()
                if cur_ps and body.get("steer_ack_mode"):
                    steer_text = subtract_steer_fn(cur_ps, str(body.get("acked_steer") or ""))
        else:
            # 只要前面发生过任意写等待，必须现读最新 butler_runs，绝不复用写前快照
            if body.get("steer_ack_mode"):
                rrow = await conn.fetchrow(
                    "SELECT cancel_requested OR status <> 'running' AS cancelled, coalesce(pending_steer, '') AS pending_steer FROM butler_runs WHERE id = $1",
                    int(run_id),
                )
                if rrow and rrow["cancelled"]:
                    cancel_requested = True
                elif rrow:
                    cur_ps = str(rrow["pending_steer"] or "").strip()
                    if cur_ps:
                        steer_text = subtract_steer_fn(cur_ps, str(body.get("acked_steer") or ""))
            else:
                async with conn.transaction():
                    rrow = await conn.fetchrow(
                        "SELECT cancel_requested OR status <> 'running' AS cancelled, coalesce(pending_steer, '') AS pending_steer FROM butler_runs WHERE id = $1 FOR UPDATE",
                        int(run_id),
                    )
                    if rrow and rrow["cancelled"]:
                        cancel_requested = True
                    elif rrow:
                        cur_ps = str(rrow["pending_steer"] or "").strip()
                        if cur_ps:
                            steer_text = cur_ps
                            await conn.execute("UPDATE butler_runs SET pending_steer='' WHERE id=$1", int(run_id))

    return {"stale_boot": False, "cancel_requested": cancel_requested, "run_id": run_id, "steer_text": steer_text}


async def record_progress_and_renew_lease(
    conn: asyncpg.Connection,
    task_id: int,
    *,
    worker_boot_id: str,
    moved: bool,
    has_visible: bool,
    body: dict[str, Any],
) -> tuple[bool, Any, str | None]:
    """核验 boot 租约代际并原子更新 progress 活跃水位、工具副作用计数与 90s 租约。

    返回 `(stale_boot, prog_row, bridge_status)`。非 claimed 或 boot 不匹配直接返回 `(True, None, None)`。
    """
    row = await conn.fetchrow(
        "SELECT id, bridge_status, claimed_by_boot, crash_count, task_kind, timing, created_at FROM nijika_inbox WHERE id = $1 FOR UPDATE",
        int(task_id),
    )
    if row is None:
        return False, None, None
    state_boot = str(await conn.fetchval("SELECT coalesce(worker_boot_id, '') FROM nijika_bridge_state WHERE id=1") or "")
    if is_stale_progress_boot(
        row["bridge_status"], row["claimed_by_boot"], worker_boot_id,
        crash_count=int(row["crash_count"] or 0), state_boot=state_boot,
    ):
        return True, None, str(row["bridge_status"] or "")

    timing = _json_dict(row["timing"])
    patch: dict[str, Any] = {}
    ts, td = body.get("tool_start"), body.get("tool_done")
    if isinstance(ts, dict):
        patch["tools_started"] = int(timing.get("tools_started") or 0) + 1
        patch["in_flight_tool"] = str(ts.get("tool") or ts.get("name") or "tool")[:120]
    if isinstance(td, dict):
        patch["in_flight_tool"] = ""
        if not str(td.get("id") or "").startswith("blocked-"):
            patch["tools_done"] = int(timing.get("tools_done") or 0) + 1

    if not moved and row["bridge_status"] == "claimed":
        prog_row = await conn.fetchrow(
            """UPDATE nijika_inbox
               SET lease_expires_at = CASE WHEN $2::boolean THEN now() + make_interval(secs => $3) ELSE lease_expires_at END,
                   timing = COALESCE(timing, '{}'::jsonb)
                     || jsonb_build_object('last_heartbeat_at', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'))
                     || $4::jsonb
               WHERE id = $1
               RETURNING bridge_status, task_kind, created_at""",
            int(task_id),
            bool(worker_boot_id),
            LEASE_TTL_SEC,
            patch,
        )
        return False, None, str(prog_row["bridge_status"]) if prog_row else None

    if moved:
        prog_row = await conn.fetchrow(
            """UPDATE nijika_inbox
               SET updated_at = now(),
                   lease_expires_at = CASE WHEN bridge_status = 'claimed' AND $3::boolean
                                           THEN now() + make_interval(secs => $4) ELSE lease_expires_at END,
                   timing = COALESCE(timing, '{}'::jsonb)
                     || CASE WHEN NOT (COALESCE(timing, '{}'::jsonb) ? 'first_progress_ms')
                             THEN jsonb_build_object('first_progress_ms', GREATEST(0, round(extract(epoch FROM now() - created_at) * 1000)::bigint))
                             ELSE '{}'::jsonb END
                     || CASE WHEN $2::boolean AND NOT (COALESCE(timing, '{}'::jsonb) ? 'first_visible_ms')
                             THEN jsonb_build_object('first_visible_ms', GREATEST(0, round(extract(epoch FROM now() - created_at) * 1000)::bigint))
                             ELSE '{}'::jsonb END
                     || $5::jsonb
               WHERE id = $1
               RETURNING bridge_status, task_kind, created_at""",
            int(task_id),
            bool(has_visible),
            bool(worker_boot_id),
            LEASE_TTL_SEC,
            patch,
        )
        return False, prog_row, str(prog_row["bridge_status"]) if prog_row else None

    return False, None, str(row["bridge_status"] or "")


async def watch_task_impl(
    pool: asyncpg.Pool,
    task_id: int,
    *,
    stall: float,
    queue_wait: float,
    poll: float = 2.0,
    offline_hold: float,
) -> str:
    """等待桥接任务进入终态（不因长耗时强杀活跃续租任务，仅检测无租约旧桥接僵死或排队超时）。"""
    loop = asyncio.get_running_loop()
    ev = asyncio.Event()
    pair = (loop, ev)
    waiters: dict[int, set[Any]] = _HOOKS.setdefault("done_waiters", {})
    bucket = waiters.setdefault(int(task_id), set())
    bucket.add(pair)
    online_since: float | None = None
    saw_offline = False
    online_win = float(_HOOKS.get("online_window_sec", 25.0))
    try:
        while True:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """SELECT bridge_status, lease_expires_at,
                              extract(epoch FROM now() - created_at) AS age,
                              extract(epoch FROM now() - greatest(claimed_at, updated_at)) AS quiet,
                              (SELECT last_seen_at >= now() - make_interval(secs => $2) FROM nijika_bridge_state WHERE id = 1) AS online
                       FROM nijika_inbox WHERE id = $1""",
                    int(task_id),
                    online_win,
                )
            if row is None:
                return "error"
            st = str(row["bridge_status"] or "")
            if st in ("done", "error", "cancelled"):
                return st
            if st == "claimed":
                if row["lease_expires_at"] is None and row["quiet"] is not None and float(row["quiet"]) > stall:
                    return "stalled"
            elif row["age"] is not None:
                age = float(row["age"])
                if not row["online"]:
                    online_since, saw_offline = None, True
                    if age > offline_hold:
                        return "queue_timeout"
                else:
                    now_l = loop.time()
                    if online_since is None:
                        online_since = now_l if saw_offline else now_l - age
                    if now_l - online_since > queue_wait:
                        return "queue_timeout"
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=poll)
            except TimeoutError:
                continue
    finally:
        bucket.discard(pair)
        if not bucket:
            waiters.pop(int(task_id), None)
