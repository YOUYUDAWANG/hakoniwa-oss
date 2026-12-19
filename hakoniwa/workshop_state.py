"""箱庭 · 工坊共享委托状态、盯梢账本与本地投影只读查询（Step 2D）。

设计边界：
- 零依赖旧 T3 传输层（严禁导入 `t3_rpc` / `t3_peers` / `t3_native` / `t3_chat_bridge` / `t3_routing` / `t3_turns` / `t3_workspace`）；
- 纯规则与解析函数由零内部依赖的 `workshop_rules.py` 提供；本模块专注 PG 盯梢账本、启动回执与本地投影只读查询。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import apns, clock as _clk, desk_workshop_target, streams, workshop_relay, workshop_review
from .seal import Sealer, open_if_sealed as _open
from .workshop_rules import (  # noqa: F401 — 统一向调用方再导出工坊纯规则
    BLUE_PROVIDER,
    PROJECT_ALIASES,
    WorkshopError,
    WorkshopRequestChanged,
    WorkshopUncertainDeliveryError,
    _canonical_watch_sig,
    _clip_final_excerpt,
    _format_respond_chosen,
    _iso,
    _json_dict,
    _parse_dt,
    _short_env_label,
    _stable_digest,
    _watch_sig_same,
    _watch_state_sig,
    canon_project,
    canon_project_name,
    extract_turn_verify_facts,
    infer_project_from_thread,
    is_approval_request,
    is_subagent_thread,
    merge_overview_threads,
    parent_thread_id,
    parse_thread_ref,
    run_ordinal,
    thread_status_urgency,
)

log = logging.getLogger("hakoniwa.workshop_state")

# ---------- 共享常量 ----------

NIJIKA_WATCHES_KEY = "t3.nijika_watches"
NIJIKA_WATCH_TTL = timedelta(hours=72)
NIJIKA_WATCH_CAP = 40
WATCH_STALL_AFTER = timedelta(minutes=20)
WATCH_SEND_GRACE = timedelta(seconds=120)
OWNER_DISPATCH_SQL = workshop_relay.OWNER_DISPATCH_SQL
watch_needs_review = workshop_review.watch_needs_review

_ENV_HEALTH: dict[str, dict[str, Any]] = {}
_ENV_HEALTH_PROVIDER: Any = None
_CHAT_WIDGET_SETTLER: Any = None
_TASK_EXEC_HOOKS: dict[str, Any] = {}


def register_task_execution_hooks(
    *,
    resolve_task_for_inbox_fn: Any = None,
    record_intent_fn: Any = None,
    confirm_launch_fn: Any = None,
    sync_progress_fn: Any = None,
    mark_stop_requested_fn: Any = None,
    validate_supersede_fn: Any = None,
) -> None:
    """供上层 task_execution 注册工坊账本联动钩子（保持单向依赖、零函数内懒导入）。"""
    if resolve_task_for_inbox_fn is not None:
        _TASK_EXEC_HOOKS["resolve_task_for_inbox"] = resolve_task_for_inbox_fn
    if record_intent_fn is not None:
        _TASK_EXEC_HOOKS["record_intent"] = record_intent_fn
    if confirm_launch_fn is not None:
        _TASK_EXEC_HOOKS["confirm_launch"] = confirm_launch_fn
    if sync_progress_fn is not None:
        _TASK_EXEC_HOOKS["sync_progress"] = sync_progress_fn
    if mark_stop_requested_fn is not None:
        _TASK_EXEC_HOOKS["mark_stop_requested"] = mark_stop_requested_fn
    if validate_supersede_fn is not None:
        _TASK_EXEC_HOOKS["validate_supersede"] = validate_supersede_fn


def bind_env_health_provider(fn: Any) -> None:
    """注册环境健康表读取回调（让上层/旧 T3 同步层替换字典时也能被实时读到，且不反向导入）。"""
    global _ENV_HEALTH_PROVIDER
    _ENV_HEALTH_PROVIDER = fn


def get_env_health() -> dict[str, dict[str, Any]]:
    if callable(_ENV_HEALTH_PROVIDER):
        res = _ENV_HEALTH_PROVIDER()
        if isinstance(res, dict):
            return res
    return _ENV_HEALTH


def bind_chat_widget_settler(fn: Any) -> None:
    """注册中断会话时同步收起未决聊天提问卡的回调（避免反向导入上层聊天桥）。"""
    global _CHAT_WIDGET_SETTLER
    _CHAT_WIDGET_SETTLER = fn


# ---------- PG 盯梢账本与启动回执原语 ----------

async def _has_projection_table(conn: asyncpg.Connection) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"))


async def _lock_nijika_watches(conn: asyncpg.Connection) -> None:
    """用事务级 advisory lock 串行化 `t3.nijika_watches` 读改写，避免并发登记/治理互相覆盖。"""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", NIJIKA_WATCHES_KEY)


async def _load_nijika_watches(conn: asyncpg.Connection, now_utc: datetime | None = None) -> dict[str, dict[str, Any]]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", NIJIKA_WATCHES_KEY)
    data: dict[str, Any] = {}
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            data = {}
    elif isinstance(raw, dict):
        data = dict(raw)
    cutoff = (now_utc or datetime.now(timezone.utc)) - NIJIKA_WATCH_TTL
    cleaned: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        cdt = _parse_dt(v.get("updated_at") or v.get("created_at"))
        if cdt is not None and cdt < cutoff and not watch_needs_review(v):
            continue
        cleaned[str(k)] = dict(v)
    return cleaned


async def _save_nijika_watches(conn: asyncpg.Connection, watches: dict[str, dict[str, Any]]) -> None:
    items = sorted(watches.items(), key=workshop_review.watch_keep_priority, reverse=True)[:NIJIKA_WATCH_CAP]
    trimmed = dict(items)
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by, updated_at) VALUES ($1, $2, 't3_native', now())
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        NIJIKA_WATCHES_KEY,
        json.dumps(trimmed, ensure_ascii=False),
    )


async def obsolete_owner_watch(conn, ctx, *, delivery=False, sealer=None):
    """A queued callback belongs to one owner revision, not to the device thread forever."""
    relay = ctx.get("owner_relay")
    if not ctx.get("commission_message_id") or not ctx.get("watch_rev"):
        return relay is not None
    if delivery:
        await conn.fetchval("SELECT id FROM chat_threads WHERE id=$1 FOR UPDATE", ctx.get("tell_thread"))
        await _lock_nijika_watches(conn)
    key = f"{ctx.get('environment_id')}:{ctx.get('thread_id')}"
    w = (await _load_nijika_watches(conn)).get(key)
    if relay is not None:
        sources = await workshop_relay.origins(conn, sealer, ctx.get("tell_thread"), [relay])
        source = workshop_relay.match(sources, relay, ctx.get("environment_id"), ctx.get("thread_id"), ctx.get("origin_message_id"))
        if not source or source["origin_message_id"] != ctx["commission_message_id"]:
            return True
    return bool(not w or w.get("stop_requested") or w.get("rev") != ctx["watch_rev"]
                or w.get("owner_relay") != relay
                or w.get("origin_run_id") != ctx.get("origin_run_id")
                or w.get("tell_thread") != ctx.get("tell_thread"))


async def register_nijika_watch(
    st: Any,
    *,
    env_id: str,
    env_label: str = "",
    thread_id: str,
    project: str = "",
    title: str = "",
    tell_thread: int | None = None,
    origin: str = "chat",
    keep_notified_sig: bool = False,
    sent: str = "",
    seed_notified_sig: str = "",
    owner_task_id: int | None = None,
    dispatch_message_id: str = "",
    confirmed_steer: bool = False,
    review_policy: dict[str, Any] | None = None,
    relayed_consent_id: str = "",
    qa_rework: bool = False,
    conn: asyncpg.Connection | None = None,
    _save_fn: Any = None,
) -> str | None:
    """登记或续盯虹夏经工坊跟进的委托/会话，支持传入外部事务连接保证原子性。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if (conn is None and pool is None) or not env_id or not thread_id:
        return None
    now_utc = datetime.now(timezone.utc)
    now_iso = _iso(now_utc)
    key = f"{env_id}:{thread_id}"
    save_fn = _save_fn if callable(_save_fn) else _save_nijika_watches

    async def _apply(c: asyncpg.Connection) -> str | None:
        source, relay, steer = None, None, None
        if owner_task_id is not None and origin == "chat" and tell_thread is not None:
            source, relay, steer = await workshop_relay.issuer(
                c, sealer, tell_thread, owner_task_id, dispatch_message_id, env_id, thread_id, sent, confirmed_steer)
        await _lock_nijika_watches(c)
        watches = await _load_nijika_watches(c, now_utc)
        prev = watches.get(key) or {}
        if steer and prev.get("owner_relay"):
            source, relay = await workshop_relay.bind_steer(c, sealer, tell_thread, prev, steer, dispatch_message_id)
            if not source:
                return "stop_requested" if prev.get("stop_requested") else "superseded"
        eff_title = (title or "").strip() or str(prev.get("title") or "")
        eff_proj = (project or "").strip() or str(prev.get("project") or "")
        eff_label = (env_label or "").strip() or str(prev.get("env_label") or "")
        seed_sig = (seed_notified_sig or "").strip() or (str(prev.get("notified_sig") or "") if keep_notified_sig else "")
        if (not eff_title or not eff_proj or (keep_notified_sig and not seed_sig)) and await _has_projection_table(c):
            row = await c.fetchrow(
                """SELECT environment_label, project, title_sealed, status, pending_request_sealed,
                          latest_message_sealed, last_error_sealed, last_run_completed_at, updated_at
                   FROM t3_threads WHERE environment_id=$1 AND thread_id=$2""",
                env_id, thread_id,
            )
            if row is not None:
                eff_label = eff_label or str(row["environment_label"] or "")
                eff_proj = eff_proj or str(row["project"] or "")
                eff_title = eff_title or _open(sealer, row["title_sealed"])
                if keep_notified_sig and not seed_sig:
                    rst = str(row["status"] or "")
                    if rst in ("completed", "failed", "waiting"):
                        pr_raw = _open(sealer, row["pending_request_sealed"])
                        try:
                            pr_obj = json.loads(pr_raw) if pr_raw else None
                        except ValueError:
                            pr_obj = None
                        seed_sig = _watch_state_sig({
                            "status": rst,
                            "pending_request": pr_obj if isinstance(pr_obj, dict) else {},
                            "last_run_completed_at": _iso(row["last_run_completed_at"]) if row["last_run_completed_at"] else "",
                            "latest_message": _open(sealer, row["latest_message_sealed"]),
                            "last_error": _open(sealer, row["last_error_sealed"]),
                            "updated_at": _iso(row["updated_at"]) if row["updated_at"] else "",
                        })
        sent_run_id = ""
        if sent and await _has_projection_table(c):
            sent_run_id = str(await c.fetchval(
                "SELECT latest_run_id FROM t3_threads WHERE environment_id=$1 AND thread_id=$2", env_id, thread_id) or "")
        next_rev = int(prev.get("rev") or 0) + 1
        eff_tell = int(tell_thread) if tell_thread is not None else prev.get("tell_thread")
        eff_persona = str(prev.get("persona_id") or "")
        eff_orig_mid = prev.get("origin_message_id")
        eff_orig_rid = prev.get("origin_run_id")
        same_chat = prev.get("tell_thread") == eff_tell and origin == "chat"
        commission_mid = prev.get("commission_message_id") if same_chat else None
        if owner_task_id is None and same_chat and not dispatch_message_id:
            previous_echo = prev.get("dispatch_message_id")
        else:
            previous_echo = None
        if isinstance(eff_tell, int):
            mapped_pid = await c.fetchval("SELECT id FROM persona_cards WHERE thread_id=$1", eff_tell)
            if mapped_pid:
                eff_persona = str(mapped_pid)
                last_u = await c.fetchrow(
                    """SELECT u.id AS uid, a.run_id AS rid FROM chat_messages u
                       LEFT JOIN chat_messages a ON a.parent_id=u.id AND a.role='assistant'
                       WHERE u.thread_id=$1 AND u.role='user' ORDER BY u.id DESC LIMIT 1""",
                    eff_tell,
                )
                if last_u is not None:
                    eff_orig_mid = int(last_u["uid"])
                    if last_u["rid"] is not None:
                        eff_orig_rid = int(last_u["rid"])
            else:
                eff_persona = ""
                if owner_task_id is not None and origin == "chat":
                    eff_orig_mid = source["origin_message_id"] if source else None
                    eff_orig_rid = source["run_id"] if source else None
                    stopped = same_chat and bool(prev.get("stop_requested"))
                    if commission_mid and not source:
                        return "stop_requested" if stopped else "superseded"
                    if source and commission_mid and eff_orig_mid < commission_mid:
                        return "superseded"
                    cutoff = prev.get("stop_through_mid") or prev.get("origin_message_id") or 0
                    before_stop = stopped and eff_orig_mid <= cutoff
                    if not source or not sent or not same_chat or (stopped and not before_stop):
                        commission_mid = eff_orig_mid
                    else:
                        commission_mid = commission_mid or eff_orig_mid
                        if commission_mid != eff_orig_mid and sent in ("steered", "started", "queued", "responded"):
                            await c.execute("""
                                UPDATE nijika_inbox SET timing=jsonb_set(coalesce(timing,'{}'),
                                    '{t3_amends}', coalesce(timing->'t3_amends','[]') || $2::jsonb)
                                WHERE id=$1 AND NOT coalesce(timing->'t3_amends','[]') @> $2::jsonb
                            """, source["owner_id"], [workshop_relay.edit_link(commission_mid, env_id, thread_id, relay)])
                    if before_stop:
                        return "stop_requested"
                    if source and same_chat and prev.get("origin_message_id"):
                        if eff_orig_mid < prev["origin_message_id"]:
                            return "superseded"
                        if (dispatch_message_id and dispatch_message_id == prev.get("dispatch_message_id")
                                and eff_orig_mid == prev["origin_message_id"]):
                            return "registered"
                elif tell_thread is not None and not same_chat:
                    eff_orig_mid = None
                    eff_orig_rid = None
        eff_rp = dict(review_policy) if isinstance(review_policy, dict) else (
            dict(prev["review_policy"]) if isinstance(prev.get("review_policy"), dict) else None
        )
        if eff_rp and eff_rp.get("delivery") and prev and not review_policy:
            eff_rp.pop("delivery", None)
        resumed_after_id = (
            str(prev.get("last_stuck_activity_id") or prev.get("resumed_after_id") or "")
            if sent
            else str(prev.get("resumed_after_id") or "")
        )
        if same_chat and commission_mid and commission_mid == prev.get("commission_message_id"):
            relay = relay or workshop_relay.retained(prev.get("owner_relay"), sent)
        next_qa_round = (int(prev.get("qa_rework_round") or 0) + 1) if qa_rework else 0
        watches[key] = {
            **({"owner_relay": relay} if relay and commission_mid else {}),
            "env_id": env_id,
            "env_label": eff_label,
            "thread_id": thread_id,
            "project": eff_proj or "随手对话",
            "title": eff_title[:120],
            "tell_thread": eff_tell,
            "origin": (origin or str(prev.get("origin") or "chat")),
            **({"persona_id": eff_persona} if eff_persona else {}),
            **({"origin_message_id": eff_orig_mid} if eff_orig_mid is not None else {}),
            **({"origin_run_id": eff_orig_rid} if eff_orig_rid is not None else {}),
            **({"commission_message_id": commission_mid} if commission_mid is not None else {}),
            **({"dispatch_message_id": dispatch_message_id or previous_echo} if (dispatch_message_id or previous_echo) and commission_mid else {}),
            "created_at": str(prev.get("created_at") or now_iso),
            "updated_at": now_iso,
            **({"sent_kind": sent, "sent_at": now_iso, "sent_run_id": sent_run_id} if sent else {}),
            "rev": next_rev,
            **({"qa_rework_round": next_qa_round} if next_qa_round else {}),
            "last_status": "running",
            "last_summary": str(prev.get("last_summary") or "")[:220],
            "notified_sig": seed_sig,
            "stall_notified_sig": "",
            **({"resumed_after_id": resumed_after_id} if resumed_after_id else {}),
            **({"review_policy": eff_rp} if eff_rp is not None else {}),
            **({"relayed_consent_id": (relayed_consent_id or "").strip() or str(prev.get("relayed_consent_id") or "")} if ((relayed_consent_id or "").strip() or prev.get("relayed_consent_id")) else {}),
        }
        await save_fn(c, watches)
        return "registered"

    if conn is not None:
        return await _apply(conn)
    try:
        async with pool.acquire() as c, c.transaction():
            return await _apply(c)
    except Exception:  # noqa: BLE001 — 登记回传失败不阻断开单主链路
        log.debug("register_nijika_watch failed for %s", key, exc_info=True)
        return None


async def find_active_watch(
    st: Any,
    *,
    thread_id: str,
    env_id: str = "",
) -> dict[str, Any] | None:
    """查找小夏当前仍在盯梢中的活跃工坊委托（支持按 env_id:thread_id 或 bare thread_id 匹配）。"""
    pool = getattr(st, "pool", None)
    clean_tid = str(thread_id or "").strip()
    if pool is None or not clean_tid:
        return None
    if ":" in clean_tid:
        pfx, rest = clean_tid.split(":", 1)
        if not env_id:
            env_id, clean_tid = pfx, rest
        elif pfx == env_id:
            clean_tid = rest
    try:
        async with pool.acquire() as conn:
            watches = await _load_nijika_watches(conn, datetime.now(timezone.utc))
    except Exception:  # noqa: BLE001
        return None
    if env_id:
        rec = watches.get(f"{env_id}:{clean_tid}")
        if isinstance(rec, dict) and not rec.get("stop_requested"):
            return dict(rec)
    for rec in watches.values():
        if isinstance(rec, dict) and str(rec.get("thread_id") or "") == clean_tid and not rec.get("stop_requested"):
            return dict(rec)
    return None


async def mark_watch_discussed(
    st: Any,
    *,
    env_id: str,
    env_label: str = "",
    thread_id: str,
    project: str = "",
    title: str = "",
    request_id: str = "",
    tell_thread: int | None = None,
    conn: asyncpg.Connection | None = None,
) -> None:
    """用户点「先聊聊」收起提问卡时，确保该会话挂入在盯任务条并标为 discussed。"""
    pool = getattr(st, "pool", None)
    if (conn is None and pool is None) or not env_id or not thread_id:
        return
    now_utc = datetime.now(timezone.utc)
    now_iso = _iso(now_utc)
    key = f"{env_id}:{thread_id}"

    async def _apply(c: asyncpg.Connection) -> None:
        await _lock_nijika_watches(c)
        watches = await _load_nijika_watches(c, now_utc)
        cur = dict(watches.get(key) or {})
        cur.setdefault("env_id", env_id)
        cur["env_label"] = cur.get("env_label") or env_label
        cur["thread_id"] = thread_id
        cur["project"] = cur.get("project") or project or "工坊"
        cur["title"] = (cur.get("title") or title or "工坊待确认提问")[:120]
        if tell_thread is not None:
            cur["tell_thread"] = int(tell_thread)
            mapped_disc = await c.fetchval("SELECT id FROM persona_cards WHERE thread_id=$1", int(tell_thread))
            if mapped_disc:
                cur["persona_id"] = str(mapped_disc)
            else:
                cur.pop("persona_id", None)
        cur.setdefault("origin", "chat")
        cur.setdefault("created_at", now_iso)
        cur["updated_at"] = now_iso
        cur["last_status"] = "waiting"
        cur["discussed"] = True
        if request_id and not cur.get("notified_sig"):
            cur["notified_sig"] = f"waiting:{request_id}"
        watches[key] = cur
        await _save_nijika_watches(c, watches)

    if conn is not None:
        await _apply(conn)
        return
    try:
        async with pool.acquire() as c, c.transaction():
            await _apply(c)
    except Exception:  # noqa: BLE001
        log.debug("mark_watch_discussed failed for %s", key, exc_info=True)


async def unregister_nijika_watch(st: Any, *, env_id: str, thread_id: str) -> None:
    """会话已收尾或归档时从虹夏盯梢账本移除。"""
    pool = getattr(st, "pool", None)
    if pool is None or not env_id or not thread_id:
        return
    key = f"{env_id}:{thread_id}"
    try:
        async with pool.acquire() as conn, conn.transaction():
            await _lock_nijika_watches(conn)
            watches = await _load_nijika_watches(conn)
            if key in watches:
                watches.pop(key, None)
                await _save_nijika_watches(conn, watches)
    except Exception:  # noqa: BLE001
        log.debug("unregister_nijika_watch failed for %s", key, exc_info=True)


async def reset_watch_notified_sig(
    pool: Any,
    *,
    env_id: str,
    thread_id: str,
    expected_sig: str,
    is_stall: bool = False,
    delivered: bool = False,
    retire: bool = False,
    expected_rev: int | None = None,
    conn: asyncpg.Connection | None = None,
) -> None:
    """更新本次回传的盯梢回执：失败复位，交付后续盯，收尾后交付才销账。"""
    key = f"{env_id}:{thread_id}"
    field = "stall_notified_sig" if is_stall else "notified_sig"

    async def _apply(c: asyncpg.Connection) -> None:
        await _lock_nijika_watches(c)
        watches = await _load_nijika_watches(c)
        rec = watches.get(key)
        if rec is None or not _watch_sig_same(str(rec.get(field) or ""), expected_sig) or (expected_rev is not None and rec.get("rev") != expected_rev):
            return
        if not delivered:
            rec[field] = ""
        elif retire:
            del watches[key]
        else:
            rec["delivered_sig"] = _canonical_watch_sig(expected_sig)
        await _save_nijika_watches(c, watches)

    if conn is not None:
        await _apply(conn)
    else:
        async with pool.acquire() as c, c.transaction():
            await _apply(c)


async def mark_watch_stop_requested(
    st: Any,
    *,
    env_id: str,
    thread_id: str,
) -> dict[str, Any]:
    """Phase B (P0-02): 只记录停止意图并阻止自动交付续派；绝不篡改 t3_threads 本地投影，也绝不自造已停止终态。"""
    pool = getattr(st, "pool", None)
    out: dict[str, Any] = {
        "found": False,
        "is_delivery": False,
        "active_session_id": str(thread_id or "").strip(),
        "claimed": False,
        "delivery_phase": "",
    }
    if pool is None or not env_id or not thread_id:
        return out
    key = f"{env_id}:{thread_id}"
    async with pool.acquire() as conn, conn.transaction():
        await _lock_nijika_watches(conn)
        watches = await _load_nijika_watches(conn)
        watch = watches.get(key)
        if not isinstance(watch, dict):
            return out
        out["found"] = True
        d = (watch.get("review_policy") or {}).get("delivery")
        if isinstance(d, dict) and d.get("phase"):
            out["is_delivery"] = True
            out["delivery_phase"] = str(d.get("phase") or "")
            out["claimed"] = bool(d.get("claimed_at"))
            if d.get("engine") == "kettu":
                out["active_session_id"] = str(d.get("session") or "").strip()
            else:
                out["active_session_id"] = str(d.get("thread") or watch.get("thread_id") or "").strip()
        stop_through = None
        if watch.get("tell_thread"):
            stop_through = await conn.fetchval(
                "SELECT max(id) FROM chat_messages WHERE thread_id=$1 AND role='user'",
                watch["tell_thread"],
            )
        if not watch.get("stop_requested") or (stop_through or 0) > (watch.get("stop_through_mid") or 0):
            watch.update(
                stop_requested=True,
                stop_through_mid=stop_through,
                rev=int(watch.get("rev") or 0) + 1,
            )
            await _save_nijika_watches(conn, watches)
    return out


async def sync_after_t3_interrupt(
    st: Any,
    *,
    env_id: str,
    thread_id: str,
    active_run_id: str = "",
    _chat_widget_settler: Any = None,
) -> int:
    """工坊或虹夏主动中断会话后，同步收起未决聊天选择卡并更新本地投影，杜绝旧 open/discussed 卡悬空。"""
    settled_count = 0
    pool = getattr(st, "pool", None)
    settler = _chat_widget_settler if _chat_widget_settler is not None else _CHAT_WIDGET_SETTLER
    if pool is not None:
        try:
            async with pool.acquire() as conn, conn.transaction():
                if active_run_id:
                    await conn.execute(
                        """UPDATE t3_threads
                              SET status='interrupted', has_pending_request=FALSE, pending_request_sealed='',
                                  waiting_since=NULL, active_run_id='', local_optimistic=TRUE, updated_at=now()
                            WHERE environment_id=$1 AND thread_id=$2 AND active_run_id=$3""",
                        env_id, thread_id, active_run_id,
                    )
                    return 0
                if settler is not None:
                    settled_count = int(
                        await settler(
                            conn,
                            getattr(st, "sealer", None),
                            env_id=env_id,
                            thread_id=thread_id,
                            new_state="dismissed",
                        )
                        or 0
                    )
                await _lock_nijika_watches(conn)
                watches = await _load_nijika_watches(conn)
                watch = watches.get(f"{env_id}:{thread_id}")
                if watch and watch.get("commission_message_id"):
                    stop_through = await conn.fetchval(
                        "SELECT max(id) FROM chat_messages WHERE thread_id=$1 AND role='user'", watch["tell_thread"])
                    if not watch.get("stop_requested") or (stop_through or 0) > (watch.get("stop_through_mid") or 0):
                        watch.update(stop_requested=True, stop_through_mid=stop_through,
                                     rev=int(watch.get("rev") or 0) + 1)
                        await _save_nijika_watches(conn, watches)
                if await _has_projection_table(conn):
                    await conn.execute(
                        """UPDATE t3_threads
                              SET status='interrupted', has_pending_request=FALSE, pending_request_sealed='',
                                  waiting_since=NULL, active_run_id='', local_optimistic=TRUE, updated_at=now()
                            WHERE environment_id=$1 AND thread_id=$2""",
                        env_id, thread_id,
                    )
            # Phase B (R5 P0-04): 统一全部停止入口语义——工坊侧 interrupt RPC 受理后只标 stopping，绝不自造 stopped 终态！
            stop_req_fn = _TASK_EXEC_HOOKS.get("mark_stop_requested")
            if getattr(st, "sealer", None) is not None and callable(stop_req_fn):
                async with pool.acquire() as conn, conn.transaction():
                    await stop_req_fn(
                        conn, st.sealer,
                        environment_id=env_id,
                        workshop_thread_id=thread_id,
                    )
        except Exception:  # noqa: BLE001
            log.warning("sync after t3_interrupt failed for %s/%s", env_id, thread_id, exc_info=True)
    if settled_count > 0:
        streams.publish_space_event(
            "resource_changed",
            {"collection": "chat", "reason": "t3_widget_settled", "thread_id": thread_id, "env_id": env_id, "settled": settled_count},
        )
    return settled_count


async def reserve_start_receipt(
    st,
    task_id,
    request_id,
    environment,
    project,
    title,
    *,
    watch=None,
    fingerprint: str = "",
):
    """Reserve the native launch message on the existing inbox row before any device call.
    R7 P0-04：统一全局锁序 chat_threads (FOR UPDATE) -> nijika_inbox (FOR UPDATE) -> task_executions，
    与 task_execution.request_stop() 形成严格线程级互斥；已停止/归档/终态/已换代的任务绝不允许新开工坊！"""
    async with st.pool.acquire() as conn, conn.transaction():
        res_fn = _TASK_EXEC_HOOKS.get("resolve_task_for_inbox")
        rec_fn = _TASK_EXEC_HOOKS.get("record_intent")
        task_info: dict[str, Any] | None = None
        if callable(res_fn):
            # 先按全局锁序锁定所属 task 线程（chat_threads FOR UPDATE），再锁 nijika_inbox，彻底消除与 request_stop() 的竞争窗口与死锁
            task_info = await res_fn(conn, int(task_id), lock_thread=True)
        row = await conn.fetchrow(
            "SELECT bridge_status, timing, run_id FROM nijika_inbox WHERE id=$1 FOR UPDATE", task_id)
        if not row or row["bridge_status"] != "claimed":
            return {"ok": False, "error": "原回合已结束"}
        if task_info is not None:
            if (
                bool(task_info.get("archived"))
                or task_info.get("task_stop_requested_at") is not None
                or str(task_info.get("task_status") or "") in ("done", "failed", "stopped")
            ):
                return {"ok": False, "stopped": True, "error": "任务已停止、归档或已结束，已阻止新开工坊"}
            # R8 P1-02 / R9 P1-04 / R10 P1-04：任务关联开单必须证明活动 assistant、task_turns 归属（含 run_id 一致）、来源 inbox、run 与当前代际全部一致；
            # 若新活动消息尚未绑定 run（active_rid is None），或 task_turns 缺失/代际不符/run 不符，绝不可写入任何原生预留、执行器或替代关系！
            active_mid = task_info.get("task_active_message_id")
            active_rid = task_info.get("active_run_id")
            active_turn_gen = task_info.get("active_turn_generation")
            active_turn_rid = task_info.get("active_turn_run_id")
            inbox_rid = int(row["run_id"]) if row["run_id"] is not None else None
            if (
                active_mid is None
                or active_rid is None
                or inbox_rid is None
                or int(active_rid) != int(inbox_rid)
                or active_turn_gen is None
                or int(active_turn_gen) != int(task_info.get("task_generation") or 0)
                or (active_turn_rid is not None and int(active_turn_rid) != int(active_rid))
            ):
                return {"ok": False, "stale_turn": True, "error": "任务已进入新回合、轮次映射不符或活动回合尚未绑定运行，已阻止旧回合新开工坊"}
            src_turn_gen = task_info.get("source_turn_generation")
            if src_turn_gen is not None and int(src_turn_gen) != int(task_info.get("task_generation") or 0):
                return {"ok": False, "stale_turn": True, "error": "来源回合代际已过期，已阻止旧回合新开工坊"}
            src_turn_asst = task_info.get("source_turn_assistant_id")
            if src_turn_asst is not None and int(src_turn_asst) != int(active_mid):
                return {"ok": False, "stale_turn": True, "error": "来源消息不是当前活动回复，已阻止旧回合新开工坊"}
        starts = (_json_dict(row["timing"])).get("t3_starts", {})
        if request_id in starts:
            existing = starts[request_id]
            stored_fp = str(existing.get("fingerprint") or "")
            if fingerprint and stored_fp and stored_fp != fingerprint:
                return {"ok": False, "conflict": True, "error": "开单编号冲突：相同单号携带了不同参数，已拒绝执行"}
            if existing.get("outcome") == "quarantined":
                return {
                    "ok": False,
                    "uncertain_delivery": True,
                    "quarantined": True,
                    "initial_message_id": request_id,
                    **({"thread_id": existing["thread_id"]} if existing.get("thread_id") else {}),
                    "error": str(existing.get("error") or "上次开工结果待隔离核对，已阻止重复开工"),
                }
            if thread := existing.get("thread_id"):
                return {"ok": True, "deduplicated": True, "thread_id": thread, "environment_id": existing["environment"]}
            if existing.get("outcome") == "failed":
                return {"ok": False, "deduplicated": True, "error": "设备已确认开工失败"}
            return {"ok": False, "uncertain_delivery": True, "initial_message_id": request_id}
        # R8 P1-01：若显式传入 supersedes_execution_id，写入 t3_starts 与 task_executions 前先持锁原子校验全部替代资格！
        is_delivery = bool((watch or {}).get("review_policy", {}).get("delivery"))
        exec_kind = "kettu_delivery" if is_delivery else "kettu_direct"
        has_sup_arg = isinstance(watch, dict) and "supersedes_execution_id" in watch and watch.get("supersedes_execution_id") is not None
        sup_eid: int | None = None
        if has_sup_arg:
            raw_sup = watch.get("supersedes_execution_id")
            if not isinstance(raw_sup, int) or isinstance(raw_sup, bool) or raw_sup <= 0:
                return {"ok": False, "invalid_supersede": True, "error": "无效的待替代工坊执行器编号"}
            if task_info is None:
                return {"ok": False, "invalid_supersede": True, "error": "非任务对话不支持指定待替代执行器"}
            val_sup_fn = _TASK_EXEC_HOOKS.get("validate_supersede")
            if callable(val_sup_fn):
                ok_sup = await val_sup_fn(
                    conn,
                    task_thread_id=task_info["task_thread_id"],
                    failed_execution_id=int(raw_sup),
                    environment_id=str(environment or "kettu-studio"),
                    execution_kind=exec_kind,
                    target_key=str(project or "").strip()[:120],
                    task_generation=task_info["task_generation"],
                )
                if not ok_sup:
                    return {
                        "ok": False,
                        "invalid_supersede": True,
                        "error": "指定的待替代失败工坊执行器无效（不存在、非本任务、非失败态、已被替代、类型/环境/目标不匹配或缺少目标）",
                    }
            sup_eid = int(raw_sup)
        entry = {
            "requested": datetime.now(timezone.utc).isoformat(),
            "environment": environment,
            "description": st.sealer.seal(json.dumps([project, title], ensure_ascii=False)),
            "watch": st.sealer.seal(json.dumps(watch or {}, ensure_ascii=False)),
        }
        if fingerprint:
            entry["fingerprint"] = fingerprint
        starts[request_id] = entry
        await conn.execute("UPDATE nijika_inbox SET timing=COALESCE(timing,'{}'::jsonb) || jsonb_build_object('t3_starts',$2::jsonb) WHERE id=$1",
                           task_id, starts)
        # Phase B (P0-03 / R7 P0-04 / R8 P1-01): 已持有 chat_threads FOR UPDATE 与 nijika_inbox FOR UPDATE，原子登记执行意图
        if task_info is not None and callable(rec_fn):
            await rec_fn(
                conn,
                st.sealer,
                task_thread_id=task_info["task_thread_id"],
                task_generation=task_info["task_generation"],
                launch_request_id=str(request_id),
                launch_source="mcp_t3_starts",
                source_inbox_id=task_info["source_inbox_id"],
                source_run_id=task_info["source_run_id"],
                environment_id=str(environment or "kettu-studio"),
                execution_kind=exec_kind,
                summary=str(title or project or "")[:180],
                target_key=str(project or "")[:120],
                supersedes_execution_id=sup_eid,
            )
        return None


async def record_start_receipt(st, task_id, request_id, fields):
    """Conditionally persist receipt updates; strictly enforce terminal monotonicity (quarantined & started)."""
    incoming = dict(fields or {})
    async with st.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow("SELECT timing FROM nijika_inbox WHERE id=$1 FOR UPDATE", task_id)
        if not row:
            return False
        starts = (_json_dict(row["timing"])).get("t3_starts", {})
        existing = starts.get(request_id)
        if not isinstance(existing, dict):
            return False
        cur_outcome = str(existing.get("outcome") or "")
        new_outcome = str(incoming.get("outcome") or "")
        cur_tid = str(existing.get("thread_id") or "")
        new_tid = str(incoming.get("thread_id") or "")
        if cur_outcome == "quarantined":
            # Quarantine is strictly terminal: never lift or overwrite with started/unknown/failed or different SID.
            if new_outcome == "quarantined" and new_tid == cur_tid:
                return True
            return False
        if cur_tid:
            # Confirmed start is strictly terminal: never overwrite with another SID or non-started state.
            if new_outcome in ("unknown", "failed", "quarantined"):
                return False
            if new_tid and new_tid != cur_tid:
                return False
        await conn.execute(
            """UPDATE nijika_inbox SET timing=jsonb_set(timing, ARRAY['t3_starts',$2],
                (timing->'t3_starts'->$2) || $3::jsonb) WHERE id=$1 AND (timing->'t3_starts') ? $2""",
            task_id,
            request_id,
            incoming,
        )
    # Phase B (P0-03): 释放 nijika_inbox 锁后独立同步原生开工回执到 task_executions（严格遵守 chat_threads -> task_executions 锁序）
    conf_fn = _TASK_EXEC_HOOKS.get("confirm_launch")
    if getattr(st, "sealer", None) is not None and callable(conf_fn) and (new_outcome or new_tid):
        try:
            async with st.pool.acquire() as conn, conn.transaction():
                await conf_fn(
                    conn,
                    st.sealer,
                    launch_request_id=str(request_id),
                    outcome=new_outcome or ("started" if new_tid else "reconciling"),
                    workshop_root_id=str(incoming.get("root") or new_tid or ""),
                    workshop_thread_id=new_tid,
                    workshop_run_id=str(incoming.get("run_id") or ""),
                    summary=str(incoming.get("error") or "")[:200],
                )
        except Exception:  # noqa: BLE001
            log.warning("task_execution confirm_workshop_launch failed for req=%s", request_id, exc_info=True)
    return True


def _http_receipt_result_dict(row: Any) -> dict[str, Any]:
    raw = row["result_json"]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {}
    elif isinstance(raw, dict):
        parsed = dict(raw)
    else:
        parsed = {}
    if not parsed.get("thread_id") and row["thread_id"]:
        parsed = {
            "ok": True,
            "thread_id": row["thread_id"],
            "environment_id": row["environment"],
            "project": row["project"],
            "title": row["title"],
            "status": "running",
        }
    return parsed


async def reserve_http_start_receipt(
    st,
    request_id: str,
    fingerprint: str,
    *,
    environment: str,
    project: str,
    title: str,
    rpc_id: str = "",
) -> dict[str, Any] | None:
    """Durable PostgreSQL table ledger for HTTP starts: atomic under concurrent first inserts, generation-bound via rpc_id, never evicts."""
    if getattr(st, "pool", None) is None:
        raise RuntimeError("数据库不可用，无法保障开单幂等性")
    async with st.pool.acquire() as conn, conn.transaction():
        inserted = await conn.fetchval(
            """INSERT INTO workshop_start_receipts(request_id, fingerprint, state, environment, project, title, rpc_id)
               VALUES ($1, $2, 'in_flight', $3, $4, $5, $6)
               ON CONFLICT (request_id) DO NOTHING
               RETURNING request_id""",
            request_id, fingerprint, environment, project, title, rpc_id,
        )
        if inserted is not None:
            return None
        row = await conn.fetchrow(
            "SELECT * FROM workshop_start_receipts WHERE request_id=$1 FOR UPDATE",
            request_id,
        )
        if row is None:
            await conn.execute(
                """INSERT INTO workshop_start_receipts(request_id, fingerprint, state, environment, project, title, rpc_id)
                   VALUES ($1, $2, 'in_flight', $3, $4, $5, $6)""",
                request_id, fingerprint, environment, project, title, rpc_id,
            )
            return None
        stored_fp = str(row["fingerprint"] or "")
        if stored_fp and stored_fp != fingerprint:
            return {
                "ok": False,
                "conflict": True,
                "error": "idempotency_conflict",
                "detail": "相同开单编号携带了不同的目标参数，已拒绝执行",
            }
        state = str(row["state"] or "")
        if state == "started":
            return {"ok": True, "deduplicated": True, "result": _http_receipt_result_dict(row)}
        if state in ("in_flight", "unknown", "quarantined"):
            return {
                "ok": False,
                "uncertain_delivery": True,
                "state": state,
                **({"quarantined": True} if state == "quarantined" else {}),
                **({"thread_id": row["thread_id"]} if row["thread_id"] else {}),
                **({"returned_project": row["returned_project"]} if row["returned_project"] else {}),
                "detail": str(row["error"] or "同一开工请求仍在进行或状态待核对，已阻止重复开工"),
            }
        # state == "rejected": explicitly rejected before side effects -> allow safe retry with a fresh rpc_id generation
        await conn.execute(
            """UPDATE workshop_start_receipts
               SET state='in_flight', fingerprint=$2, environment=$3, project=$4, title=$5,
                   rpc_id=$6, error='', updated_at=now()
               WHERE request_id=$1""",
            request_id, fingerprint, environment, project, title, rpc_id,
        )
        return None


async def bind_http_start_rpc(st, request_id: str, rpc_id: str) -> bool:
    """Persist rpc_id before dispatching RPC so server restart can still reconcile late rpc_result."""
    if getattr(st, "pool", None) is None:
        raise RuntimeError("数据库不可用，无法绑定开单 RPC 编号")
    async with st.pool.acquire() as conn:
        res = await conn.execute(
            """UPDATE workshop_start_receipts SET rpc_id=$2, updated_at=now()
               WHERE request_id=$1 AND state='in_flight'""",
            request_id, rpc_id,
        )
    return res.endswith(" 1")


async def update_http_start_receipt(
    st,
    request_id: str,
    *,
    state: str,
    result: dict[str, Any] | None = None,
    error: str = "",
    thread_id: str = "",
    returned_project: str = "",
    expected_rpc_id: str = "",
) -> str:
    """Conditionally update durable HTTP start receipt with strict generation & terminal guards.
    Returns one of: 'updated' | 'already_matched' | 'ignored_terminal' | 'conflict_terminal' | 'stale_rpc' | 'not_found'.
    """
    if getattr(st, "pool", None) is None:
        raise RuntimeError("数据库不可用，无法持久化开单回执")
    eff_tid = thread_id or (str(result.get("thread_id") or "").strip() if isinstance(result, dict) else "")
    async with st.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT * FROM workshop_start_receipts WHERE request_id=$1 FOR UPDATE",
            request_id,
        )
        if row is None:
            return "not_found"
        cur_rpc_id = str(row["rpc_id"] or "")
        if expected_rpc_id and cur_rpc_id and cur_rpc_id != expected_rpc_id:
            log.warning(
                "workshop_start_receipts stale rpc_id ignored (request_id=%s expected=%s actual=%s incoming_state=%s)",
                request_id, expected_rpc_id, cur_rpc_id, state,
            )
            return "stale_rpc"
        cur_state = str(row["state"] or "")
        cur_tid = str(row["thread_id"] or "")
        if cur_state == "quarantined":
            if state == "quarantined" and cur_tid == eff_tid:
                return "already_matched"
            log.warning(
                "workshop_start_receipts blocked attempt to overwrite quarantined receipt (request_id=%s cur_tid=%s incoming_state=%s incoming_tid=%s)",
                request_id, cur_tid, state, eff_tid,
            )
            return "conflict_terminal"
        if cur_state == "started":
            if state == "started" and eff_tid and cur_tid == eff_tid:
                return "already_matched"
            if state in ("unknown", "rejected", "in_flight"):
                return "ignored_terminal"
            log.warning(
                "workshop_start_receipts blocked conflicting update to started receipt (request_id=%s cur_tid=%s incoming_state=%s incoming_tid=%s)",
                request_id, cur_tid, state, eff_tid,
            )
            return "conflict_terminal"
        if cur_state == state and state in ("rejected", "unknown"):
            return "already_matched"
        existing_res = row["result_json"]
        if isinstance(existing_res, str):
            try:
                existing_res = json.loads(existing_res)
            except ValueError:
                existing_res = None
        res_payload = dict(result) if isinstance(result, dict) else existing_res
        new_tid = eff_tid or cur_tid
        new_ret_proj = returned_project or str(row["returned_project"] or "")
        new_err = "" if state == "started" else (error or str(row["error"] or ""))
        await conn.execute(
            """UPDATE workshop_start_receipts
               SET state=$2, thread_id=$3, returned_project=$4, result_json=$5::jsonb, error=$6, updated_at=now()
               WHERE request_id=$1""",
            request_id, state, new_tid, new_ret_proj, res_payload, new_err,
        )
        return "updated"


async def reconcile_rpc_result_by_id(st, rpc_id: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Reconcile a late rpc_result purely from PG after server restart or in-memory callback eviction.
    Returns (outcome, meta) where outcome in ('updated', 'already_matched', 'ignored_terminal', 'conflict_terminal', 'stale_rpc', 'not_found').
    """
    if getattr(st, "pool", None) is None or not rpc_id:
        return "not_found", None
    async with st.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM workshop_start_receipts WHERE rpc_id=$1", rpc_id)
    if row is not None:
        res_obj = payload.get("result") if isinstance(payload.get("result"), dict) else None
        if payload.get("ok") and res_obj and str(res_obj.get("thread_id") or "").strip():
            outcome = await update_http_start_receipt(
                st, row["request_id"], state="started", result=res_obj, expected_rpc_id=rpc_id
            )
            return outcome, {"kind": "http", "request_id": row["request_id"], "thread_id": str(res_obj["thread_id"]).strip()}
        if payload.get("quarantined"):
            outcome = await update_http_start_receipt(
                st,
                row["request_id"],
                state="quarantined",
                error=str(payload.get("error") or ""),
                thread_id=str(payload.get("thread_id") or ""),
                returned_project=str(payload.get("returned_project") or ""),
                expected_rpc_id=rpc_id,
            )
            return outcome, {"kind": "http", "request_id": row["request_id"]}
        if payload.get("uncertain"):
            outcome = await update_http_start_receipt(
                st, row["request_id"], state="unknown", error=str(payload.get("error") or ""), expected_rpc_id=rpc_id
            )
            return outcome, {"kind": "http", "request_id": row["request_id"]}
        outcome = await update_http_start_receipt(
            st, row["request_id"], state="rejected", error=str(payload.get("error") or ""), expected_rpc_id=rpc_id
        )
        return outcome, {"kind": "http", "request_id": row["request_id"]}

    # Also check Nijika t3_starts rows persisted with this rpc_id
    async with st.pool.acquire() as conn:
        inbox_rows = await conn.fetch(
            """SELECT id, timing FROM nijika_inbox
               WHERE timing ? 't3_starts' AND timing::text LIKE '%' || $1 || '%'
               ORDER BY id DESC LIMIT 10""",
            rpc_id,
        )
    for ir in inbox_rows:
        starts = (_json_dict(ir["timing"])).get("t3_starts", {})
        for req_id, entry in starts.items():
            if not isinstance(entry, dict) or str(entry.get("rpc_id") or "") != rpc_id:
                continue
            cur_outcome = str(entry.get("outcome") or "")
            cur_tid = str(entry.get("thread_id") or "")
            res_obj = payload.get("result") if isinstance(payload.get("result"), dict) else None
            res_tid = str(res_obj.get("thread_id") or "").strip() if (payload.get("ok") and res_obj) else ""
            if res_tid:
                if cur_outcome == "quarantined":
                    log.warning("nijika t3_starts blocked started overwriting quarantined (task=%s req=%s)", ir["id"], req_id)
                    return "conflict_terminal", {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
                if cur_tid and cur_tid != res_tid:
                    log.warning("nijika t3_starts blocked conflicting SID (task=%s req=%s cur=%s new=%s)", ir["id"], req_id, cur_tid, res_tid)
                    return "conflict_terminal", {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
                if cur_tid == res_tid and cur_outcome == "started":
                    return "already_matched", {
                        "kind": "nijika", "task_id": ir["id"], "request_id": req_id,
                        "thread_id": res_tid, "entry": entry, "registered": bool(entry.get("registered")),
                    }
                ok = await record_start_receipt(
                    st, ir["id"], req_id, {"environment": entry.get("environment") or "kettu-studio", "thread_id": res_tid, "outcome": "started"}
                )
                return ("updated" if ok else "conflict_terminal"), {
                    "kind": "nijika", "task_id": ir["id"], "request_id": req_id,
                    "thread_id": res_tid, "entry": entry, "registered": bool(entry.get("registered")),
                }
            if payload.get("quarantined"):
                inc_tid = str(payload.get("thread_id") or "")
                if cur_outcome == "quarantined" and cur_tid == inc_tid:
                    return "already_matched", {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
                if cur_tid and cur_outcome != "quarantined":
                    return "conflict_terminal", {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
                ok = await record_start_receipt(
                    st, ir["id"], req_id, {
                        "outcome": "quarantined",
                        "thread_id": inc_tid,
                        "returned_project": str(payload.get("returned_project") or ""),
                        "error": str(payload.get("error") or ""),
                    },
                )
                return ("updated" if ok else "conflict_terminal"), {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
            if payload.get("uncertain"):
                if cur_outcome == "quarantined":
                    return "conflict_terminal", {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
                ok = await record_start_receipt(
                    st, ir["id"], req_id, {"outcome": "unknown", "error": str(payload.get("error") or "")}
                )
                return ("updated" if ok else "ignored_terminal"), {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
            if cur_outcome == "quarantined":
                return "conflict_terminal", {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
            ok = await record_start_receipt(
                st, ir["id"], req_id, {"outcome": "failed", "error": str(payload.get("error") or "")}
            )
            return ("updated" if ok else "ignored_terminal"), {"kind": "nijika", "task_id": ir["id"], "request_id": req_id}
    return "not_found", None


class WatchCapacityError(RuntimeError):
    """Raised when the watch ledger is full of active entries and registering would fail or evict an active watch."""


def _is_active_watch_entry(entry: dict[str, Any]) -> bool:
    if not isinstance(entry, dict) or entry.get("stop_requested"):
        return False
    return str(entry.get("last_status") or "") in ("running", "waiting", "starting", "queued") or watch_needs_review(entry)


async def register_start_watch(st, task_id, request_id, **watch):
    if getattr(st, "pool", None) is None:
        return False
    watch = {k: v for k, v in watch.items() if k != "supersedes_execution_id"}
    key = f"{watch['env_id']}:{watch['thread_id']}"
    async with st.pool.acquire() as conn, conn.transaction():
        if task_id:
            row = await conn.fetchrow("SELECT bridge_status,timing FROM nijika_inbox WHERE id=$1 FOR UPDATE", task_id)
            entry = _json_dict(row["timing"]).get("t3_starts", {}).get(request_id, {}) if row else {}
            if not entry or row["bridge_status"] == "cancelled" or entry.get("outcome") == "cancelled":
                return False
            if entry.get("registered"):
                if key in await _load_nijika_watches(conn):
                    return True
        await _lock_nijika_watches(conn)
        before_watches = await _load_nijika_watches(conn)
        active_before = {k for k, v in before_watches.items() if k != key and _is_active_watch_entry(v)}
        if len(active_before) >= NIJIKA_WATCH_CAP:
            raise WatchCapacityError(
                f"在盯账本已有 {len(active_before)} 条活跃任务达到上限 {NIJIKA_WATCH_CAP}，拒绝淘汰既有活跃任务，请稍后重试"
            )
        reg_status = await register_nijika_watch(st, **watch, conn=conn, owner_task_id=task_id, dispatch_message_id=request_id)
        if reg_status in ("stop_requested", "superseded"):
            return False
        after_watches = await _load_nijika_watches(conn)
        if key not in after_watches or not active_before.issubset(after_watches.keys()):
            raise WatchCapacityError(f"在盯账本已满（上限 {NIJIKA_WATCH_CAP} 条），新会话 {key} 未能安全落盘登记")
        if task_id:
            await conn.execute("""UPDATE nijika_inbox SET timing=jsonb_set(timing,
                ARRAY['t3_starts',$2,'registered'],'true') WHERE id=$1""", task_id, request_id)
        return True


# ---------- 本地投影只读查询原语（零外部网络/RPC依赖） ----------

_SQL_THREAD_URGENCY_ORDER = """
    CASE
        WHEN archived = TRUE OR settled = TRUE THEN 5
        WHEN status = 'waiting' AND (has_pending_request = TRUE OR is_dispatch = FALSE) THEN 0
        WHEN status IN ('failed', 'stalled') THEN 1
        WHEN status IN ('running', 'starting', 'queued', 'preparing') THEN 2
        WHEN status = 'waiting' THEN 3
        ELSE 4
    END ASC,
    updated_at DESC NULLS LAST
"""


def _row_to_thread(r: asyncpg.Record, sealer: Sealer | None) -> dict[str, Any]:
    pending_raw = _open(sealer, r["pending_request_sealed"])
    pending_req: dict[str, Any] | None = None
    if pending_raw:
        try:
            loaded = json.loads(pending_raw)
            if isinstance(loaded, dict):
                pending_req = loaded
        except ValueError:
            pending_req = None
    prs = r["pull_requests_json"]
    if isinstance(prs, str):
        try:
            prs = json.loads(prs)
        except ValueError:
            prs = []
    if not isinstance(prs, list):
        prs = []
    title = _open(sealer, r["title_sealed"]) or "未命名会话"
    branch = str(r["branch"] or "")
    worktree_path = str(r["worktree_path"] or "")
    eff_proj = infer_project_from_thread(str(r["project"] or ""), title, branch, worktree_path)
    raw_ptitle = str(r["project_title"] or "").strip()
    eff_ptitle = eff_proj if (not raw_ptitle or raw_ptitle.lower() in ("no project", "随手对话", "其他")) else raw_ptitle
    return {
        "thread_id": str(r["thread_id"]),
        "environment_id": str(r["environment_id"]),
        "environment_label": str(r["environment_label"] or ""),
        "project_id": str(r["project_id"] or ""),
        "project": eff_proj,
        "project_title": eff_ptitle,
        "title": title,
        "status": str(r["status"] or "idle"),
        "settled": bool(r["settled"]),
        "archived": bool(r["archived"]),
        "pinned": bool(r["pinned"]),
        "snoozed_until": _iso(r["snoozed_until"]),
        "branch": branch,
        "worktree_path": worktree_path,
        "provider": str(r["provider"] or ""),
        "provider_label": str(r["provider_label"] or r["provider"] or "T3"),
        "model": str(r["model"] or ""),
        "is_dispatch": bool(r["is_dispatch"]),
        "has_pending_request": bool(r["has_pending_request"]),
        "has_actionable_plan": bool(r["has_actionable_plan"]),
        "pending_request": pending_req,
        "latest_message": _open(sealer, r["latest_message_sealed"]),
        "last_error": _open(sealer, r["last_error_sealed"]),
        "pull_requests": prs,
        "created_at": _iso(r["created_at"]),
        "updated_at": _iso(r["updated_at"]),
        "last_run_completed_at": _iso(r["last_run_completed_at"]),
        "waiting_since": _iso(r["waiting_since"]),
        "synced_at": _iso(r["synced_at"]),
        "latest_run_id": str(r["latest_run_id"] or ""),
        "active_run_id": str(r["active_run_id"] or ""),
    }


async def list_projected_threads(st: Any, *, limit: int = 48) -> list[dict[str, Any]]:
    """毫秒级读取本地投影会话列表（供工坊总览兜底合并）。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None:
        return []
    try:
        async with pool.acquire() as conn:
            if not await _has_projection_table(conn):
                return []
            rows = await conn.fetch(
                f"""SELECT * FROM t3_threads
                   WHERE archived = FALSE
                   ORDER BY {_SQL_THREAD_URGENCY_ORDER}
                   LIMIT $1""",
                max(1, min(int(limit), 100)),
            )
    except Exception:  # noqa: BLE001
        return []
    return [_row_to_thread(r, sealer) for r in rows]


async def build_life_now_summary(conn: asyncpg.Connection, sealer: Sealer | None, now_dt: datetime) -> dict[str, Any] | None:
    """供 `life_state.py` `now.t3_active` 挂载：此刻你在哪些设备/项目上开发。"""
    if not await _has_projection_table(conn):
        return None
    since = now_dt.astimezone(timezone.utc) - timedelta(hours=3)
    rows = await conn.fetch(
        f"""SELECT * FROM t3_threads
           WHERE archived = FALSE
             AND (status IN ('running', 'waiting', 'starting', 'queued') OR (status = 'failed' AND settled = FALSE) OR updated_at >= $1)
           ORDER BY {_SQL_THREAD_URGENCY_ORDER}
           LIMIT 12""",
        since,
    )
    if not rows:
        return None
    threads = [_row_to_thread(r, sealer) for r in rows]
    running_n = sum(1 for t in threads if t["status"] in ("running", "starting", "queued"))
    waiting_n = sum(1 for t in threads if t["status"] == "waiting" and not t["settled"])
    recent = [
        {
            "env": t["environment_label"],
            "project": t["project"],
            "title": t["title"][:48],
            "branch": t["branch"][:40],
            "status": t["status"],
        }
        for t in threads[:5]
    ]
    return {
        "running_count": running_n,
        "waiting_count": waiting_n,
        "recent_threads": recent,
    }


async def build_pulse_summary(conn: asyncpg.Connection, sealer: Sealer | None, jst_now: datetime) -> str:
    """毫秒级汇总工坊在线/离线与正在跑 / 待答复 / 近 6 小时手动会话，挂进 `[实时脉搏]`。"""
    if not await _has_projection_table(conn):
        return ""
    offline: list[str] = []
    for h in get_env_health().values():
        if h.get("reachable") is False:
            lbl = _short_env_label(str(h.get("label") or h.get("environment_id") or ""))
            if lbl and lbl not in offline:
                offline.append(lbl)
    since_utc = jst_now.astimezone(timezone.utc) - timedelta(hours=6)
    rows = await conn.fetch(
        """SELECT environment_label, title_sealed, status, is_dispatch, settled
           FROM t3_threads
           WHERE archived = FALSE
             AND (
               status IN ('running', 'starting', 'queued', 'waiting')
               OR (status = 'failed' AND settled = FALSE)
               OR (is_dispatch = FALSE AND updated_at >= $1)
             )
           ORDER BY
             CASE
               WHEN status = 'waiting' AND settled = FALSE THEN 0
               WHEN status = 'failed' AND settled = FALSE THEN 1
               WHEN status IN ('running', 'starting', 'queued') AND is_dispatch = FALSE THEN 2
               WHEN status IN ('running', 'starting', 'queued') THEN 3
               ELSE 4
             END ASC,
             updated_at DESC NULLS LAST
           LIMIT 10""",
        since_utc,
    )
    if not rows and not offline:
        return ""
    waiting: list[str] = []
    failed_tags: list[str] = []
    running: list[str] = []
    recent: list[str] = []
    for r in rows:
        st = str(r["status"] or "").lower()
        short_env = _short_env_label(str(r["environment_label"] or ""))
        title = " ".join(_open(sealer, r["title_sealed"]).split()).strip()
        if not title or title.startswith(("gAAAAA", "enc:v1:")):
            continue
        tag = f"{short_env} {title[:22]}".strip()
        if st == "waiting" and not bool(r["settled"]):
            waiting.append(tag)
        elif st == "failed" and not bool(r["settled"]):
            failed_tags.append(tag)
        elif st in ("running", "starting", "queued"):
            running.append(tag)
        elif not bool(r["is_dispatch"]):
            recent.append(tag)
    parts: list[str] = []
    if offline:
        parts.append(f"{'、'.join(offline)}离线")
    if waiting:
        parts.append(f"待答复 {len(waiting)}（{'；'.join(waiting[:2])}）")
    if failed_tags:
        parts.append(f"出错 {len(failed_tags)}（{'；'.join(failed_tags[:2])}）")
    if running:
        parts.append(f"运行中 {len(running)}（{'；'.join(running[:3])}）")
    if not waiting and not failed_tags and not running and recent:
        parts.append("近6h " + "；".join(recent[:3]))
    return ("工坊：" + " · ".join(parts))[:260] if parts else ""


async def build_day_activity(conn: asyncpg.Connection, sealer: Sealer | None, lo: datetime, hi: datetime) -> list[dict[str, Any]]:
    """供 `day_page.py` / `day_techo.py` 今日复盘：返回当天在工坊设备上真实推进过的开发主题。"""
    if not await _has_projection_table(conn):
        return []
    rows = await conn.fetch(
        """SELECT * FROM t3_threads
           WHERE archived = FALSE AND updated_at >= $1 AND updated_at < $2
           ORDER BY updated_at DESC
           LIMIT 30""",
        lo, hi,
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        t = _row_to_thread(r, sealer)
        out.append({
            "environment": t["environment_label"],
            "project": t["project"],
            "title": t["title"][:80],
            "branch": t["branch"][:60],
            "status": "settled" if t["settled"] else t["status"],
            "is_dispatch": t["is_dispatch"],
        })
    return out


async def build_desk_live_threads(conn: asyncpg.Connection, sealer: Sealer | None, *, limit: int = 4) -> list[dict[str, Any]]:
    """供 `living_desk.py` 台面工坊条：仅展示真正卡在「等你答复」的未收尾手动工坊会话。"""
    if not await _has_projection_table(conn):
        return []
    rows = await conn.fetch(
        """SELECT * FROM t3_threads
           WHERE archived = FALSE AND settled = FALSE
             AND is_dispatch = FALSE
             AND status = 'waiting'
           ORDER BY updated_at DESC NULLS LAST
           LIMIT $1""",
        max(1, min(int(limit), 10)),
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        t = _row_to_thread(r, sealer)
        state_lbl = "等你答复"
        hint = (
            str((t.get("pending_request") or {}).get("prompt") or "")
            or (t.get("latest_message") or "")
        )[:90]
        cid = f"t3:{t['environment_id'][:8]}:{t['thread_id']}"
        out.append({
            "id": cid,
            "mark_token": desk_workshop_target.token(cid, t, sealer),
            "kind": "t3_thread",
            "project": t["project"],
            "title": t["title"][:72],
            "environment_id": t["environment_id"],
            "environment_label": t["environment_label"],
            "branch": t["branch"],
            "state": t["status"],
            "state_short": state_lbl,
            "state_words": state_lbl,
            "status_label": state_lbl,
            "t3_thread_id": t["thread_id"],
            "summary": hint,
            "is_dispatch": t["is_dispatch"],
            "updated_at": t["updated_at"],
        })
    return out


async def find_active_manual_conflicts(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    project: str,
    *,
    include_dispatch: bool = False,
    exclude_thread_id: str = "",
) -> list[dict[str, Any]]:
    """防撞车：检查各设备上正在进行的同项目会话（含开在随手对话但标题命中该项目的会话）。"""
    if not await _has_projection_table(conn):
        return []
    canon = canon_project(project)
    if not canon or canon == "随手对话":
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=20)
    disp_clause = "" if include_dispatch else "AND is_dispatch = FALSE"
    rows = await conn.fetch(
        f"""SELECT * FROM t3_threads
            WHERE archived = FALSE AND settled = FALSE {disp_clause}
              AND (status IN ('running', 'waiting', 'starting', 'queued') OR updated_at >= $1)
            ORDER BY
              CASE WHEN status IN ('running', 'waiting', 'starting', 'queued') THEN 0 ELSE 1 END,
              updated_at DESC NULLS LAST
            LIMIT 80""",
        cutoff,
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        tid_s = str(r["thread_id"])
        if exclude_thread_id and tid_s == exclude_thread_id:
            continue
        raw_proj = str(r["project"] or "")
        title = _open(sealer, r["title_sealed"]) or "未命名会话"
        branch = str(r["branch"] or "")
        worktree_path = str(r["worktree_path"] or "")
        inferred = infer_project_from_thread(raw_proj, title, branch, worktree_path)
        if raw_proj != canon and inferred != canon:
            continue
        out.append({
            "thread_id": tid_s,
            "environment_id": str(r["environment_id"]),
            "environment_label": str(r["environment_label"] or ""),
            "project": inferred or canon,
            "title": title,
            "branch": branch,
            "status": str(r["status"] or "idle"),
            "is_dispatch": bool(r["is_dispatch"]),
        })
        if len(out) >= 6:
            break
    return out


async def clear_answered_projection(
    conn: Any,
    sealer: Any,
    *,
    env_id: str,
    thread_id: str,
    request_id: str,
    request_version: str | None = None,
) -> bool:
    """在调用方事务内安全清理本地投影里已被答复的提问，旧回执绝不覆盖更新后的新提问。"""
    if not request_id or not await _has_projection_table(conn):
        return False
    sealed = await conn.fetchval(
        "SELECT pending_request_sealed FROM t3_threads WHERE environment_id=$1 AND thread_id=$2 FOR UPDATE",
        env_id, thread_id,
    )
    pending = json.loads(_open(sealer, sealed) or "{}") if sealed else {}
    if not isinstance(pending, dict) or pending.get("request_id") != request_id:
        return False
    if request_version and pending.get("request_version") != request_version:
        return False
    await conn.execute(
        """UPDATE t3_threads SET status='running', has_pending_request=FALSE, pending_request_sealed='',
                  waiting_since=NULL, updated_at=now(), synced_at=now() WHERE environment_id=$1 AND thread_id=$2""",
        env_id, thread_id,
    )
    if request_version:
        await apns.retire_answered_t3_alerts(
            conn, env_id=env_id, thread_id=thread_id, request_id=request_id, request_version=request_version,
        )
    return True


async def sync_after_t3_respond(
    st: Any,
    *,
    env_id: str,
    thread_id: str,
    request_id: str = "",
    request_version: str = "",
    decision: str = "",
    answers: dict[str, Any] | None = None,
    feedback: str = "",
    default_chosen: str = "已在台面处理",
    _chat_widget_settler: Any = None,
) -> int:
    """跨平面即时结算入口：同事务销账聊天卡 + 清理投影挂起提问 + 广播热刷新。"""
    settler = _chat_widget_settler if _chat_widget_settler is not None else _CHAT_WIDGET_SETTLER
    settled_count = 0
    pool = getattr(st, "pool", None)
    if pool is not None:
        chosen_lbl = _format_respond_chosen(decision=decision, answers=answers, feedback=feedback, default=default_chosen)
        try:
            async with pool.acquire() as conn, conn.transaction():
                if settler is not None:
                    settled_count = int(
                        await settler(
                            conn,
                            getattr(st, "sealer", None),
                            env_id=env_id,
                            thread_id=thread_id,
                            request_version=request_version,
                            request_id=request_id,
                            new_state="answered",
                            chosen=chosen_lbl,
                        )
                        or 0
                    )
                await clear_answered_projection(
                    conn, getattr(st, "sealer", None), env_id=env_id, thread_id=thread_id,
                    request_id=request_id, request_version=request_version,
                )
        except Exception:  # noqa: BLE001
            log.warning("sync local projection/chat widget after t3_respond failed for %s/%s", env_id, thread_id, exc_info=True)
    workshop_ev: dict[str, Any] = {"collection": "workshop", "thread_id": thread_id, "env_id": env_id}
    if settled_count > 0:
        workshop_ev["chat_widgets_settled"] = settled_count
    streams.publish_space_event("resource_changed", workshop_ev)
    if settled_count > 0:
        streams.publish_space_event(
            "resource_changed",
            {
                "collection": "chat",
                "reason": "t3_widget_settled",
                "thread_id": thread_id,
                "env_id": env_id,
                "request_id": request_id,
                "settled": settled_count,
            },
        )
    return settled_count


async def build_context_digest(
    st: Any,
    *,
    focused_thread: dict[str, Any] | None = None,
    kettu_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """供 `hakoniwa_nijika_context` 挂载的工坊实况摘要（融合 Mac Studio Kettu 实时快照、本地投影与在盯事项）。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None and not kettu_snapshot:
        return None
    today_d = _clk.today()
    now_dt = _clk.now()
    day_start = datetime(today_d.year, today_d.month, today_d.day, tzinfo=now_dt.tzinfo)
    rows: list[Any] = []
    active_watches: dict[str, dict[str, Any]] = {}
    extra_watch_rows: list[Any] = []
    if pool is not None:
        try:
            async with pool.acquire() as conn:
                if await _has_projection_table(conn):
                    rows = await conn.fetch(
                        f"""SELECT * FROM t3_threads
                           WHERE archived = FALSE
                             AND (settled = FALSE OR updated_at >= $1)
                           ORDER BY {_SQL_THREAD_URGENCY_ORDER}
                           LIMIT 80""",
                        day_start,
                    )
                active_watches = await _load_nijika_watches(conn)
                if rows or active_watches:
                    loaded_keys = {f"{r['environment_id']}:{r['thread_id']}" for r in rows}
                    missing_tids = [
                        str(wv.get("thread_id") or "")
                        for wk, wv in active_watches.items()
                        if wk not in loaded_keys and wv.get("thread_id")
                    ]
                    if missing_tids and await _has_projection_table(conn):
                        extra_watch_rows = await conn.fetch(
                            "SELECT * FROM t3_threads WHERE thread_id = ANY($1::text[])", missing_tids
                        )
        except Exception:  # noqa: BLE001
            if not kettu_snapshot:
                return None

    kettu_threads = [t for t in ((kettu_snapshot or {}).get("threads") or []) if isinstance(t, dict) and not t.get("archived")]
    proj_threads = [_row_to_thread(r, sealer) for r in rows]
    threads = merge_overview_threads(kettu_threads, [], proj_threads, limit=80)
    env_health = get_env_health()
    kettu_online = bool((kettu_snapshot or {}).get("online"))
    if not threads and not env_health and not active_watches and not kettu_online:
        return None

    running = [t for t in threads if t.get("status") in ("running", "starting", "queued")]
    waiting = [t for t in threads if t.get("status") == "waiting" and not t.get("settled")]
    failed = [t for t in threads if t.get("status") == "failed" and not t.get("settled")]

    env_summary: dict[str, dict[str, Any]] = {}
    if kettu_snapshot is not None:
        kenv = kettu_snapshot.get("environment") if isinstance(kettu_snapshot.get("environment"), dict) else {}
        keid = str(kenv.get("id") or "kettu-studio")
        env_summary[keid] = {
            "environment_id": keid,
            "label": str(kenv.get("label") or "Mac Studio · Kettu"),
            "reachable": kettu_online,
            "running": 0,
            "waiting": 0,
            "unsettled": 0,
        }
    for eid, h in env_health.items():
        env_summary.setdefault(eid, {
            "environment_id": eid,
            "label": h.get("label") or eid,
            "reachable": bool(h.get("reachable")),
            "running": 0,
            "waiting": 0,
            "unsettled": 0,
        })
    for t in threads:
        eid = str(t.get("environment_id") or "")
        es = env_summary.setdefault(eid, {
            "environment_id": eid,
            "label": str(t.get("environment_label") or eid[:8]),
            "reachable": True,
            "running": 0,
            "waiting": 0,
            "unsettled": 0,
        })
        if t.get("status") in ("running", "starting", "queued"):
            es["running"] += 1
        elif t.get("status") == "waiting" and not t.get("settled"):
            es["waiting"] += 1
        if not t.get("settled"):
            es["unsettled"] += 1

    today_by_proj: dict[str, list[dict[str, str]]] = {}
    for t in threads:
        udt = _parse_dt(t.get("updated_at"))
        if udt is None or udt < day_start:
            continue
        proj = infer_project_from_thread(
            str(t.get("project") or ""), str(t.get("title") or ""),
            str(t.get("branch") or ""), str(t.get("worktree_path") or ""),
        )
        arr = today_by_proj.setdefault(proj, [])
        per_cap = 8 if proj == "随手对话" else 6
        if len(arr) < per_cap:
            arr.append({
                "thread_id": str(t.get("thread_id") or ""),
                "env": str(t.get("environment_label") or ""),
                "title": str(t.get("title") or "")[:48],
                "status": "settled" if t.get("settled") else str(t.get("status") or ""),
                "branch": str(t.get("branch") or "")[:40],
            })
    today_summary = [
        {"project": proj, "count": len(items), "threads": items}
        for proj, items in sorted(today_by_proj.items(), key=lambda kv: -len(kv[1]))[:8]
    ]

    def _slim(t: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "thread_id": t.get("thread_id") or "",
            "environment_id": t.get("environment_id") or "",
            "environment_label": t.get("environment_label") or "",
            "project": infer_project_from_thread(
                str(t.get("project") or ""), str(t.get("title") or ""),
                str(t.get("branch") or ""), str(t.get("worktree_path") or ""),
            ),
            "title": str(t.get("title") or "")[:60],
            "status": t.get("status") or "",
            "branch": str(t.get("branch") or "")[:48],
            "is_dispatch": bool(t.get("is_dispatch")),
            "updated_at": t.get("updated_at") or "",
        }
        if isinstance(t.get("pending_request"), dict) and t["pending_request"]:
            pr_obj = t["pending_request"]
            if pr_obj.get("request_id"):
                out["request_id"] = str(pr_obj["request_id"])
            out["waiting_prompt"] = str(pr_obj.get("prompt") or "")[:140]
            if pr_obj.get("options"):
                out["waiting_options"] = list(pr_obj["options"])[:4]
            if isinstance(pr_obj.get("option_items"), list) and pr_obj["option_items"]:
                out["waiting_option_items"] = pr_obj["option_items"][:6]
        return out

    newest_sync = str((kettu_snapshot or {}).get("sampled_at") or "") if kettu_online else ""
    if not newest_sync:
        newest_sync = max((str(t.get("synced_at") or t.get("updated_at") or "") for t in threads), default="")
    any_reachable = kettu_online or (any(e["reachable"] for e in env_summary.values()) if env_summary else bool(threads))
    thread_by_key = {f"{t.get('environment_id')}:{t.get('thread_id')}": t for t in threads}
    for er in extra_watch_rows:
        et = _row_to_thread(er, sealer)
        thread_by_key.setdefault(f"{et['environment_id']}:{et['thread_id']}", et)
    ranked_watched: list[tuple[tuple[int, str], dict[str, Any]]] = []
    for wk, wv in active_watches.items():
        live_t = thread_by_key.get(wk)
        if live_t is not None and (live_t.get("archived") or live_t.get("settled")):
            continue
        eff_st = str((live_t or {}).get("status") or wv.get("last_status") or "running")
        eff_upd = str((live_t or {}).get("updated_at") or wv.get("updated_at") or wv.get("created_at") or "")
        urg = thread_status_urgency({
            "status": eff_st,
            "has_pending_request": bool((live_t or {}).get("has_pending_request")) or bool(wv.get("discussed")),
            "is_dispatch": bool((live_t or {}).get("is_dispatch")),
            "settled": False,
            "archived": False,
        })
        ranked_watched.append(((urg, eff_upd), {
            "thread_id": str(wv.get("thread_id") or ""),
            "environment_id": str(wv.get("env_id") or ""),
            "environment_label": str((live_t or {}).get("environment_label") or wv.get("env_label") or ""),
            "project": str((live_t or {}).get("project") or wv.get("project") or "随手对话"),
            "title": str((live_t or {}).get("title") or wv.get("title") or "")[:60],
            "status": eff_st,
            "run_no": run_ordinal((live_t or {}).get("latest_run_id")),
            "updated_at": eff_upd,
            **({"discussed": True} if wv.get("discussed") and eff_st == "waiting" else {}),
            "last_summary": str(wv.get("last_summary") or "")[:120]
            if (not (live_t or {}).get("latest_run_id") or str(wv.get("last_run_id") or "") == (live_t or {}).get("latest_run_id")) else "",
        }))
    ranked_watched.sort(key=lambda pair: pair[0], reverse=True)
    watched_matters = [item for _, item in ranked_watched[:15]]
    return {
        "reachable": any_reachable,
        "sampled_at": newest_sync or _iso(datetime.now(timezone.utc)),
        "environments": list(env_summary.values()),
        "running_count": len(running),
        "waiting_count": len(waiting),
        "failed_count": len(failed),
        "running": [_slim(t) for t in running[:10]],
        "attention": [_slim(t) for t in (waiting + failed)[:8]],
        "watched_matters": watched_matters,
        "today_summary": today_summary,
        "focused_thread": focused_thread or None,
    }
