"""Mac Studio Kettu bridge & autonomous delivery handoff over the owner workshop watch."""
from __future__ import annotations

import asyncio
from collections import deque
import copy
import hashlib
import inspect
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from . import coordinator_protocol, http_core, kettu_desktop, streams, task_execution, workshop_rules, workshop_state
from . import workshop_delivery as flow
from .seal import SealError

log = logging.getLogger("hakoniwa.workshop_kettu")


class RpcNotDispatchedError(RuntimeError):
    """RPC failed before the remote Kettu bridge ever claimed or executed it."""


class RpcRejectedError(RuntimeError):
    """Remote Kettu bridge explicitly rejected the RPC before starting side effects."""

    def __init__(self, message: str, *, bad_request: bool = False) -> None:
        super().__init__(message)
        self.bad_request = bad_request


class RpcUncertainError(RuntimeError):
    """RPC was claimed by the remote Kettu bridge, but its outcome is unconfirmed."""

    def __init__(self, message: str, *, quarantined: bool = False, thread_id: str = "", returned_project: str = "") -> None:
        super().__init__(message)
        self.quarantined = quarantined
        self.thread_id = thread_id
        self.returned_project = returned_project


class _ReceiptPersistReject(RuntimeError):
    """Permanent non-retryable rejection of a stale or conflicting start receipt."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

ENV_ID = "kettu-studio"
ENV_LABEL = "Mac Studio · Kettu"
MODEL = "gemini-4-hydrogen"
WAIT_REASON = "请在 Kettu 原会话查看请求并处理"
_FAIL_REASONS: dict[str, str] = {
    "project_missing": "委托缺少明确目标项目，已停止自动跟进",
    "project_unmapped": "本机未配置目标项目仓库路径，已停止自动跟进",
    "model_mismatch": "Kettu 阶段模型与委托要求不一致，已停止自动跟进",
    "prepare_failed": "Kettu 准备工作区失败，已停止自动跟进",
    "start_failed": "Kettu 启动会话失败，已停止自动跟进",
    "start_unconfirmed": "Kettu 启动回执未确认，已停止自动跟进",
    "git_or_reply_invalid": "Kettu 未交回合法的提交或 JSON 回执，已停止自动跟进",
    "revision_mismatch": "Kettu 汇报的提交号与实际工作区不一致，已停止自动跟进",
    "verify_failed": "Kettu 验收测试未通过，已停止自动跟进",
    "verify_config_missing": "该项目缺少可执行的本地验收配置，已停止自动跟进",
    "not_started": "设备核实原请求尚未启动会话，已停止自动跟进",
    "agent_not_ready": "Kettu 执行代理暂未就绪，未发出启动调用",
    "model_unavailable": "Kettu 目标阶段模型暂不可用，未发出启动调用",
    "pre_start_check_failed": "Kettu 启动前检查未通过，未发出启动调用",
}
# R8 P0-02 / R10 P0-02：统一 Worker 与服务端的启动前失败协议（均确定发生于 start_session 调用之前，零外部启动）
PRE_START_FAILURE_HINTS: frozenset[str] = frozenset({
    "not_started",
    "rejected_before_start",
    "cancelled_before_start",
    "project_missing",
    "model_mismatch",
    "project_unmapped",
    "prepare_failed",
    "agent_not_ready",
    "model_unavailable",
    "pre_start_check_failed",
})
DELIVERY_PROJECTS = frozenset({"箱庭", "年轮", "抽卡工坊", "日谷自拼盒"})
_ONLINE_TTL = 60.0
_RPC_MAX_QUEUE = 32


class _BridgeHub:
    """In-memory live projection & fast long-poll RPC relay for Mac Studio Kettu."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.last_seen: float = 0.0
        self.sampled_at: str = ""
        self.snapshot: dict[str, Any] = {
            "environment": {"id": ENV_ID, "label": ENV_LABEL, "engine": "kettu", "online": False},
            "agents": [],
            "capabilities": {"ok": True, "environment_id": ENV_ID, "environment_label": ENV_LABEL, "providers": []},
            "projects": [],
            "threads": [],
        }
        self.last_sig: str = ""
        self.queue: deque[dict[str, Any]] = deque()
        self.rpc_meta: dict[str, dict[str, Any]] = {}
        self.waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.in_flight: dict[str, dict[str, Any]] = {}
        self.persist_callbacks: dict[str, Any] = {}
        self.wake_event: asyncio.Event | None = None
        self.wake_loop: asyncio.AbstractEventLoop | None = None
        self.stream_notifier: Any = None

    def prune_stale(self, max_age: float = 1800.0) -> None:
        cutoff = time.monotonic() - max_age
        for req_id in [k for k, v in self.in_flight.items() if float(v.get("dispatched_at") or 0.0) < cutoff]:
            self.in_flight.pop(req_id, None)
            self.persist_callbacks.pop(req_id, None)

    def _event(self) -> asyncio.Event:
        loop = asyncio.get_running_loop()
        if self.wake_event is None or self.wake_loop is not loop:
            self.wake_event = asyncio.Event()
            self.wake_loop = loop
        return self.wake_event

    def touch(self) -> None:
        self.last_seen = time.monotonic()

    def online(self, max_age: float = _ONLINE_TTL) -> bool:
        return self.last_seen > 0.0 and (time.monotonic() - self.last_seen) <= max_age


_HUB = _BridgeHub()


def bind_stream_notifier(fn: Any) -> None:
    _HUB.stream_notifier = fn


def reset_bridge_state() -> None:
    _HUB.reset()


def is_online(max_age: float = _ONLINE_TTL) -> bool:
    return _HUB.online(max_age=max_age)


def get_snapshot() -> dict[str, Any]:
    online = _HUB.online()
    snap = copy.deepcopy(_HUB.snapshot)
    env = dict(snap.get("environment") or {})
    env.update(id=ENV_ID, label=ENV_LABEL, engine="kettu", online=online)
    snap["environment"] = env
    snap["online"] = online
    snap["sampled_at"] = _HUB.sampled_at
    return snap


def has_thread(thread_id: str) -> bool:
    tid = str(thread_id or "").strip()
    if not tid:
        return False
    if tid.startswith(f"{ENV_ID}:"):
        return True
    bare = tid.split(":", 1)[-1] if ":" in tid else tid
    for t in (_HUB.snapshot.get("threads") or []):
        if isinstance(t, dict) and str(t.get("thread_id") or "") in (tid, bare):
            return True
    return False


def _sync_snapshot(body: dict[str, Any]) -> dict[str, Any]:
    _HUB.touch()
    now_iso = datetime.now(timezone.utc).isoformat()
    threads = [dict(t) for t in (body.get("threads") or []) if isinstance(t, dict) and t.get("thread_id")]
    for t in threads:
        # R11/R12 P1-01：先保留设备原始 environment_id，且显式检测双环境字段冲突（raw_environment_id != environment_id 一律判无效），
        # 再填展示字段，杜绝覆盖或伪造绕过严格身份核验！
        has_raw_env = "raw_environment_id" in t
        has_env = "environment_id" in t
        raw_val = str(t.get("raw_environment_id") or "").strip() if has_raw_env else ""
        env_val = str(t.get("environment_id") or "").strip() if has_env else ""
        if bool(t.get("raw_environment_conflict")) or (has_raw_env and has_env and raw_val != env_val):
            t["raw_environment_id"] = ""
            t["raw_environment_conflict"] = True
        else:
            t["raw_environment_id"] = raw_val if has_raw_env else env_val
            t["raw_environment_conflict"] = False
        t["environment_id"] = ENV_ID
        t["environment_label"] = ENV_LABEL
        t["engine"] = "kettu"
    agents = [a for a in (body.get("agents") or []) if isinstance(a, dict) and a.get("id")]
    projects = [p for p in (body.get("projects") or []) if isinstance(p, dict)]
    caps = body.get("capabilities") if isinstance(body.get("capabilities"), dict) else {
        "ok": True, "environment_id": ENV_ID, "environment_label": ENV_LABEL, "providers": [],
    }
    _HUB.sampled_at = str(body.get("sampled_at") or now_iso)
    _HUB.snapshot = {
        "environment": {"id": ENV_ID, "label": ENV_LABEL, "engine": "kettu", "online": True},
        "agents": agents,
        "capabilities": caps,
        "projects": projects,
        "threads": threads,
    }
    sig_items = [(t.get("thread_id"), t.get("status"), t.get("updated_at"), t.get("title")) for t in threads[:60]]
    sig = hashlib.sha1(json.dumps(sig_items, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if sig != _HUB.last_sig:
        _HUB.last_sig = sig
        streams.publish_space_event("resource_changed", {"collection": "workshop", "env_id": ENV_ID})
        if callable(_HUB.stream_notifier):
            for t in threads[:40]:
                _HUB.stream_notifier(str(t.get("thread_id") or ""))
    return {"ok": True, "synced": len(threads), "sampled_at": _HUB.sampled_at}


def _parse_iso_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _exact_delivery_worktree_match(worktree_path: str, root: str, request: str) -> bool:
    """R9 P0-02：严格规范化 POSIX 路径段匹配，要求以 ('jobs', root, request) 三段精确结尾且不含 '..' 穿越。"""
    raw = str(worktree_path or "").strip().replace("\\", "/")
    if not raw or ".." in raw.split("/"):
        return False
    parts = [p for p in raw.split("/") if p]
    return len(parts) >= 3 and parts[-3] == "jobs" and parts[-2] == root and parts[-1] == request


_is_antigravity_agent = kettu_desktop.is_antigravity_agent


def find_delivery_session_in_snapshot(
    *,
    root: str,
    request: str,
    phase: str,
    project: str = "",
    assigned_model: str = "",
    expected_model: str = "",
    excluded_sessions: set[str] | frozenset[str] | None = None,
    require_after: Any = None,
) -> str | None:
    """R9 P0-02 / R10 P0-01 / R10 P1-01：从在线新鲜 Kettu 快照中仅按精确工作树路径段（jobs/<root>/<request>）
    + 项目 + 阶段实际分配模型 + 非空设备/原始 Agent 身份 + 历史排除反查真实会话。
    关键身份字段（environment_id / raw_agent / model / project）任一缺失或不匹配一律拒绝，绝不凭展示默认值或短标题授权绑定或停止！"""
    if not _HUB.online() or not _HUB.sampled_at:
        return None
    req_after_dt = _parse_iso_dt(require_after)
    sampled_dt = _parse_iso_dt(_HUB.sampled_at)
    if req_after_dt is not None and (sampled_dt is None or sampled_dt < req_after_dt):
        return None
    threads = _HUB.snapshot.get("threads") or []
    clean_root = str(root or "").strip()
    clean_req = str(request or "").strip()
    clean_proj = str(project or "").strip()
    eff_model = (
        str(assigned_model or "").strip()
        or str(expected_model or "").strip()
        or flow.resolve_phase_model(phase, MODEL)
    )
    if not clean_root or not clean_req or not clean_proj or not eff_model:
        return None
    excluded = {str(x).strip() for x in (excluded_sessions or set()) if str(x).strip()}
    expected_title = flow.session_title(clean_req, phase) if phase in flow.LABELS else ""
    exact_matches: list[dict[str, Any]] = []
    for t in threads:
        if not isinstance(t, dict) or t.get("archived"):
            continue
        sid = str(t.get("thread_id") or "").strip()
        if not sid or sid == clean_root or sid in excluded:
            continue
        if not _exact_delivery_worktree_match(str(t.get("worktree_path") or ""), clean_root, clean_req):
            continue
        if str(t.get("project") or "").strip() != clean_proj:
            continue
        if str(t.get("model") or "").strip() != eff_model:
            continue
        # R10/R11/R12 P1-01：严格要求显式原始设备身份（raw_environment_id / raw_agent / started_by_you）全部存在、无双字段冲突且精确匹配！
        # 绝不允许缺字段、双环境字段冲突、旧展示格式或 _sync_snapshot 展示默认值绕过恢复与停止授权！
        if t.get("raw_environment_conflict") is True:
            continue
        raw_env = str(t.get("raw_environment_id") if "raw_environment_id" in t else (t.get("environment_id") or "")).strip()
        if raw_env != ENV_ID:
            continue
        if "raw_agent" not in t or not _is_antigravity_agent(t.get("raw_agent")):
            continue
        if "started_by_you" not in t or t.get("started_by_you") is not True:
            continue
        exact_matches.append(t)
    if len(exact_matches) == 1:
        return str(exact_matches[0]["thread_id"]).strip()
    if len(exact_matches) > 1 and expected_title:
        narrowed = [t for t in exact_matches if str(t.get("title") or "").strip() == expected_title]
        if len(narrowed) == 1:
            return str(narrowed[0]["thread_id"]).strip()
    return None


def _remove_queued_rpc(req_id: str) -> bool:
    for idx, item in enumerate(_HUB.queue):
        if item.get("id") == req_id:
            del _HUB.queue[idx]
            _HUB.rpc_meta.pop(req_id, None)
            return True
    _HUB.rpc_meta.pop(req_id, None)
    return False


async def revoke_queued_start_rpcs(launch_request_ids: list[str]) -> set[str]:
    """R8 P0-03：任务停止提交后，立即撤回尚未被设备领取的排队开工 RPC，确保零外发。"""
    targets = {str(x or "").strip() for x in (launch_request_ids or []) if str(x or "").strip()}
    if not targets:
        return set()
    retracted_lreqs: set[str] = set()
    callbacks_to_run: list[tuple[Any, str]] = []
    kept: deque[dict[str, Any]] = deque()
    while _HUB.queue:
        item = _HUB.queue.popleft()
        req_id = str(item.get("id") or "")
        meta = _HUB.rpc_meta.get(req_id) or {}
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        lreq = str(meta.get("launch_request_id") or payload.get("initial_message_id") or payload.get("client_request_id") or "").strip()
        if item.get("action") == "start" and lreq and lreq in targets:
            _HUB.rpc_meta.pop(req_id, None)
            _HUB.persist_callbacks.pop(req_id, None)
            retracted_lreqs.add(lreq)
            retract_cb = meta.get("on_retracted_before_claim")
            if callable(retract_cb):
                callbacks_to_run.append((retract_cb, "任务已停止，开工指令在设备领取前已撤回"))
            fut = _HUB.waiters.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result({"ok": False, "stopped": True, "error": "任务已停止，开工指令在设备领取前已撤回"})
            continue
        kept.append(item)
    _HUB.queue = kept
    for cb, reason in callbacks_to_run:
        try:
            await asyncio.shield(cb(reason))
        except Exception:  # noqa: BLE001
            log.exception("kettu stop pre-claim retraction callback failed")
    return retracted_lreqs


async def _claim_queued_rpc_async(st: Any = None) -> dict[str, Any] | None:
    """R8 P0-03：设备调用 _rpc_poll 领取队列指令时，对任务关联 start 指令在短事务内原子核验持久化启动许可；
    若任务已停止或已换代则撤回该指令并跳过，绝不派发给设备！"""
    eff_st = st if st is not None else http_core.state
    pool = getattr(eff_st, "pool", None)
    while _HUB.queue:
        item = _HUB.queue.popleft()
        req_id = str(item.get("id") or "")
        meta = _HUB.rpc_meta.pop(req_id, None) or {}
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        if item.get("action") == "start" and pool is not None:
            lreq = str(meta.get("launch_request_id") or payload.get("initial_message_id") or payload.get("client_request_id") or "").strip()
            if lreq:
                async with pool.acquire() as conn, conn.transaction():
                    auth = await task_execution.authorize_and_mark_rpc_claimed(
                        conn,
                        launch_request_id=lreq,
                        rpc_id=req_id,
                    )
                if not auth.get("authorized"):
                    _HUB.persist_callbacks.pop(req_id, None)
                    reason = (
                        "任务已停止，开工指令在设备领取前已撤回"
                        if auth.get("stopped")
                        else "任务已换代或不可开工，开工指令在设备领取前已撤回"
                    )
                    retract_cb = meta.get("on_retracted_before_claim")
                    if callable(retract_cb):
                        try:
                            await asyncio.shield(retract_cb(reason))
                        except Exception:  # noqa: BLE001
                            log.exception("kettu poll-claim retraction callback failed (req_id=%s)", req_id)
                    fut = _HUB.waiters.pop(req_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result({"ok": False, "stopped": bool(auth.get("stopped")), "error": reason})
                    continue
        if req_id:
            _HUB.in_flight[req_id] = {
                "action": item.get("action"),
                "dispatched_at": time.monotonic(),
                "timed_out": False,
            }
        return item
    return None


def _is_bad_request_error(text: str) -> bool:
    return any(
        k in text
        for k in (
            "暂不支持",
            "需要提供",
            "未知或不可用的目标项目",
            "缺少明确的目标项目",
            "不是 Git 仓库",
            "请写清楚",
            "开单编号冲突",
            "仅支持在 Kettu 桌面端操作",
            "无法唯一匹配",
            "无法安全匹配",
            "已不存在或已处理",
            "权限请求已变化",
            "授权范围一致的选项",
        )
    )


def _start_fingerprint(payload: dict[str, Any]) -> str:
    raw_prompt = payload.get("raw_prompt")
    prompt_val = raw_prompt if raw_prompt is not None else payload.get("prompt")
    canonical = json.dumps(
        {
            "project": str(payload.get("project") or "").strip(),
            "title": str(payload.get("title") or "").strip(),
            "prompt": str(prompt_val or "").strip(),
            "worktree": bool(payload.get("worktree", True)),
            "agent": str(payload.get("agent") or payload.get("provider") or "").strip(),
            "model": str(payload.get("model") or "").strip(),
            "effort": str(payload.get("effort") or "high").strip(),
            "inject_capsule": bool(payload.get("inject_capsule", False)),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def rpc_call(
    action: str,
    payload: dict[str, Any],
    *,
    timeout: float = 25.0,
    req_id: str | None = None,
    launch_request_id: str = "",
    on_result_persist: Any = None,
    on_cancelled_in_flight: Any = None,
    on_retracted_before_claim: Any = None,
) -> dict[str, Any]:
    _HUB.prune_stale()
    if not _HUB.online():
        raise RpcNotDispatchedError("Mac Studio 的 Kettu 桥接暂未在线，请确认 Mac Studio 上 Kettu 已打开")
    if len(_HUB.queue) >= _RPC_MAX_QUEUE:
        raise RpcNotDispatchedError("Kettu 桥接指令队列繁忙，请稍后再试")
    loop = asyncio.get_running_loop()
    eff_req_id = str(req_id or uuid.uuid4())
    fut: asyncio.Future[dict[str, Any]] = loop.create_future()
    _HUB.waiters[eff_req_id] = fut
    if callable(on_result_persist):
        _HUB.persist_callbacks[eff_req_id] = on_result_persist
    eff_lreq = str(
        launch_request_id
        or (payload.get("initial_message_id") if isinstance(payload, dict) else "")
        or (payload.get("client_request_id") if isinstance(payload, dict) else "")
        or ""
    ).strip()
    if eff_lreq or callable(on_retracted_before_claim):
        _HUB.rpc_meta[eff_req_id] = {
            "launch_request_id": eff_lreq,
            "on_retracted_before_claim": on_retracted_before_claim,
        }
    _HUB.queue.append({"id": eff_req_id, "action": action, "payload": payload})
    _HUB._event().set()
    try:
        res = await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError as exc:
        _HUB.waiters.pop(eff_req_id, None)
        if _remove_queued_rpc(eff_req_id):
            _HUB.persist_callbacks.pop(eff_req_id, None)
            if callable(on_retracted_before_claim):
                try:
                    await asyncio.shield(on_retracted_before_claim(f"等待 Mac Studio Kettu 领取指令超时（{action}），指令已撤回未执行"))
                except Exception:  # noqa: BLE001
                    log.exception("kettu pre-claim timeout retraction failed (req_id=%s)", eff_req_id)
            raise RpcNotDispatchedError(f"等待 Mac Studio Kettu 领取指令超时（{action}），指令已撤回未执行") from exc
        flight = _HUB.in_flight.get(eff_req_id)
        if flight is not None:
            flight["timed_out"] = True
        raise RpcUncertainError(f"等待 Mac Studio Kettu 执行回执超时（{action}），结果未明，请核对后再操作") from exc
    except asyncio.CancelledError:
        _HUB.waiters.pop(eff_req_id, None)
        if _remove_queued_rpc(eff_req_id):
            _HUB.persist_callbacks.pop(eff_req_id, None)
            if callable(on_retracted_before_claim):
                try:
                    await asyncio.shield(on_retracted_before_claim("请求在被桥接领取前取消，指令已撤回未执行"))
                except Exception:  # noqa: BLE001
                    log.exception("kettu pre-claim cancellation retraction failed (req_id=%s)", eff_req_id)
        else:
            flight = _HUB.in_flight.get(eff_req_id)
            if flight is not None:
                flight["timed_out"] = True
            if callable(on_cancelled_in_flight):
                try:
                    await asyncio.shield(on_cancelled_in_flight())
                except Exception:  # noqa: BLE001
                    log.exception("kettu in-flight cancellation persistence failed (req_id=%s)", eff_req_id)
        raise
    if not isinstance(res, dict) or res.get("ok") is not True:
        msg = str((res or {}).get("error") or f"Kettu 执行失败（{action}）")
        if isinstance(res, dict) and (res.get("uncertain") or res.get("quarantined")):
            raise RpcUncertainError(
                msg,
                quarantined=bool(res.get("quarantined")),
                thread_id=str(res.get("thread_id") or ""),
                returned_project=str(res.get("returned_project") or ""),
            )
        raise RpcRejectedError(msg, bad_request=_is_bad_request_error(msg))
    return res.get("result") if isinstance(res.get("result"), dict) else res


async def _rpc_poll(body: dict[str, Any], *, st: Any = None) -> dict[str, Any]:
    _HUB.touch()
    try:
        wait_sec = max(0.0, min(float(body.get("wait") or 20.0), 25.0))
    except (TypeError, ValueError):
        wait_sec = 20.0
    if (claimed := await _claim_queued_rpc_async(st)) is not None:
        return {"ok": True, "rpc": claimed}
    if wait_sec <= 0:
        return {"ok": True, "rpc": None}
    ev = _HUB._event()
    ev.clear()
    if (claimed := await _claim_queued_rpc_async(st)) is not None:
        return {"ok": True, "rpc": claimed}
    try:
        await asyncio.wait_for(ev.wait(), timeout=wait_sec)
    except asyncio.TimeoutError:
        pass
    _HUB.touch()
    if (claimed := await _claim_queued_rpc_async(st)) is not None:
        return {"ok": True, "rpc": claimed}
    return {"ok": True, "rpc": None}


def _unseal_json(sealer: Any, blob: Any, default: Any) -> Any:
    if not blob or sealer is None:
        return default
    try:
        raw = sealer.open(blob)
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return default


async def _rpc_result(body: dict[str, Any]) -> dict[str, Any]:
    """Persist durable receipt BEFORE acknowledging ok=True or popping callbacks.

    Survives server restarts and in-memory callback eviction by reconciling against
    PostgreSQL via persisted rpc_id, and never fakes ok=True for untracked start receipts.
    """
    _HUB.touch()
    req_id = str(body.get("id") or "").strip()
    action = str(body.get("action") or "").strip().lower()
    payload = {
        "ok": bool(body.get("ok")),
        "uncertain": bool(body.get("uncertain")),
        "quarantined": bool(body.get("quarantined")),
        "thread_id": str(body.get("thread_id") or ""),
        "returned_project": str(body.get("returned_project") or ""),
        "result": body.get("result"),
        "error": str(body.get("error") or ""),
    }
    persist_cb = _HUB.persist_callbacks.get(req_id)
    in_flight = _HUB.in_flight.get(req_id)
    if callable(persist_cb):
        try:
            maybe = persist_cb(payload)
            if asyncio.iscoroutine(maybe):
                await maybe
        except _ReceiptPersistReject as rej:
            log.warning("kettu rpc_result rejected permanently (req_id=%s code=%s)", req_id, rej.code)
            return {"ok": False, "error": rej.code}
        except Exception as exc:  # noqa: BLE001
            log.exception("kettu rpc_result persistence failed (req_id=%s)", req_id)
            return {"ok": False, "retryable": True, "error": f"回执持久化失败: {exc}"}
    elif in_flight is None or in_flight.get("action") == "start":
        st = getattr(http_core, "state", None)
        outcome = "not_found"
        meta: dict[str, Any] | None = None
        if st is not None and getattr(st, "pool", None) is not None and req_id:
            try:
                outcome, meta = await workshop_state.reconcile_rpc_result_by_id(st, req_id, payload)
            except Exception as exc:  # noqa: BLE001
                log.exception("kettu rpc_result DB reconciliation failed (req_id=%s)", req_id)
                return {"ok": False, "retryable": True, "error": f"回执落库对账失败: {exc}"}
        if outcome in ("conflict_terminal", "stale_rpc"):
            log.warning("kettu rpc_result rejected conflicting/stale receipt (req_id=%s outcome=%s)", req_id, outcome)
            return {"ok": False, "error": outcome}
        if outcome in ("updated", "already_matched", "ignored_terminal"):
            tid = str((meta or {}).get("thread_id") or "").strip()
            if tid:
                if (meta or {}).get("kind") == "nijika" and (outcome == "updated" or not (meta or {}).get("registered")):
                    entry = (meta or {}).get("entry") or {}
                    desc = _unseal_json(getattr(st, "sealer", None), entry.get("description"), ["", ""])
                    watch_cfg = _unseal_json(getattr(st, "sealer", None), entry.get("watch"), {})
                    if not isinstance(desc, list) or len(desc) < 2:
                        desc = ["", ""]
                    if not isinstance(watch_cfg, dict):
                        watch_cfg = {}
                    is_bg_entry = str(watch_cfg.get("origin") or "") == "bg"
                    try:
                        await workshop_state.register_start_watch(
                            st,
                            None if is_bg_entry else (meta or {}).get("task_id"),
                            str((meta or {}).get("request_id") or ""),
                            env_id=ENV_ID,
                            env_label=ENV_LABEL,
                            thread_id=tid,
                            project=str(desc[0] or ""),
                            title=str(desc[1] or ""),
                            **watch_cfg,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.exception("kettu late nijika watch registration failed (req_id=%s, tid=%s)", req_id, tid)
                        return {"ok": False, "retryable": True, "error": f"补登盯梢失败: {exc}"}
                if callable(_HUB.stream_notifier):
                    _HUB.stream_notifier(tid)
                streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": tid, "env_id": ENV_ID})
        else:
            res_obj = payload.get("result") if isinstance(payload.get("result"), dict) else None
            looks_like_start = (
                action == "start"
                or (in_flight is not None and in_flight.get("action") == "start")
                or payload.get("quarantined")
                or (not action and payload.get("uncertain"))
                or (not action and bool(res_obj and str(res_obj.get("thread_id") or "").strip()))
            )
            if looks_like_start:
                log.warning("kettu rpc_result rejected untracked start receipt (req_id=%s action=%s)", req_id, action)
                return {"ok": False, "error": "unknown_rpc_id"}
    _HUB.persist_callbacks.pop(req_id, None)
    _HUB.in_flight.pop(req_id, None)
    fut = _HUB.waiters.pop(req_id, None)
    if fut is not None and not fut.done():
        fut.set_result(payload)
    return {"ok": True}


def _require_key(st, who):
    if not (who and who.kind == "key" and who.via == "key" and who.key_id
            and who.scopes == {"kettu_studio"}):
        raise PermissionError("仅限 Studio 工坊接单身份")


async def _active_watch(conn, watch, d, sealer, now):
    if (not watch or watch.get("env_id") != ENV_ID or watch.get("stop_requested")
            or not watch.get("commission_message_id") or not d or d.get("engine") != "kettu"):
        return False
    if d.get("phase") in flow.TERMINAL or watch.get("dispatch_message_id") != d.get("initial_request"):
        return False
    if now - datetime.fromisoformat(d["started"]) >= flow.LIMIT:
        return False
    return await flow.qualified(conn, d.get("task"), watch.get("tell_thread"), sealer)


def _validate_detail(detail, d, request, session):
    if not isinstance(detail, dict) or not isinstance(detail.get("meta"), dict):
        return False
    meta = detail["meta"]
    expected_model = str(d.get("assigned_model") or flow.resolve_phase_model(d["phase"], d.get("model", MODEL)))
    worktree = str(meta.get("worktree_path") or "").replace("\\", "/")
    if (meta.get("environment_id") != ENV_ID or meta.get("thread_id") != session
            or meta.get("status") != "completed" or meta.get("latest_run_id") != request
            or meta.get("latest_user_message_id") != request
            or meta.get("model") != expected_model or meta.get("archived") or meta.get("settled")
            or "/.t3/scratch" in worktree):
        return False
    return flow._matches(meta, request, detail)


async def route(
    st,
    *,
    task,
    chat,
    project,
    environment,
    provider,
    model,
    value,
    title,
    goal,
    observe,
    autonomy_level: str = "",
    redlines: Any = None,
    acceptance_criteria: Any = None,
    supersedes_execution_id: int | None = None,
):
    eff_proj = (project or "").strip()
    if not eff_proj:
        return {"ok": False, "blocked_by": "project_conflict", "error": "缺少明确的目标项目，无法启动自动交付"}
    if eff_proj not in DELIVERY_PROJECTS:
        return {"ok": False, "blocked_by": "project_conflict", "error": f"项目「{eff_proj}」暂不在 Mac Studio 自动交付仓库清单内"}
    if (environment.strip().lower() not in ("", ENV_ID) or value.strip()
            or provider.strip() not in ("", "blue", "antigravity", workshop_state.BLUE_PROVIDER) or model.strip() not in ("", MODEL)):
        return {"ok": False, "error": "工坊自动交付委托仅由 Mac Studio 的 blue Hydrogen 接单"}
    return await start(
        st,
        task=task,
        chat=chat,
        project=eff_proj,
        title=title.strip() or goal[:56],
        goal=goal,
        observe=observe,
        autonomy_level=autonomy_level,
        redlines=redlines,
        acceptance_criteria=acceptance_criteria,
        supersedes_execution_id=supersedes_execution_id,
    )


async def start(
    st,
    *,
    task,
    chat,
    project,
    title,
    goal,
    observe=None,
    autonomy_level: str = "",
    redlines: Any = None,
    acceptance_criteria: Any = None,
    supersedes_execution_id: int | None = None,
) -> dict:
    if project not in DELIVERY_PROJECTS or not task or not chat or not title.strip() or not goal.strip():
        return {"ok": False, "error": "仅支持已核验本人对话的受支持项目委托"}
    if (autonomy_level or "").strip() or redlines or acceptance_criteria:
        try:
            coordinator_protocol.build_autonomy_policy(autonomy_level, redlines=redlines)
            coordinator_protocol.normalize_string_list(acceptance_criteria)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    async with st.pool.acquire() as conn:
        if not await flow.qualified(conn, task, chat, st.sealer):
            return {"ok": False, "error": "仅支持已核验本人对话的受支持项目委托"}
    bound = await flow.delegate_project(st, task, chat)
    if bound is not None and bound != project:
        return {"ok": False, "error": "项目与本次工坊委托不一致"}
    req_seed = (
        f"workshop:delivery:{task}:{project}:retry:{supersedes_execution_id}"
        if supersedes_execution_id is not None
        else f"workshop:delivery:{task}:{project}"
    )
    req = str(uuid.uuid5(uuid.NAMESPACE_URL, req_seed))
    d = flow.initial(
        st.sealer,
        task,
        goal,
        req,
        project,
        autonomy_level=autonomy_level,
        redlines=redlines,
        acceptance_criteria=acceptance_criteria,
    )
    if observe:
        d["shadow"] = await observe(st, work="开发")
    d.update(engine="kettu", model=MODEL, reason="等待 Mac Studio Kettu 接单", label=flow.LABELS[d["phase"]])
    watch: dict[str, Any] = dict(
        env_id=ENV_ID,
        env_label=ENV_LABEL,
        thread_id=req,
        project=project,
        title=title,
        tell_thread=chat,
        origin="chat",
        review_policy={"delivery": d},
    )
    if supersedes_execution_id is not None:
        watch["supersedes_execution_id"] = supersedes_execution_id
    reserved = await workshop_state.reserve_start_receipt(st, task, req, ENV_ID, project, title, watch=watch)
    if reserved is not None:
        return {
            "ok": False,
            "deduplicated": bool(reserved.get("deduplicated")),
            **({"invalid_supersede": True} if reserved.get("invalid_supersede") else {}),
            **({"stopped": True} if reserved.get("stopped") else {}),
            **({"stale_turn": True} if reserved.get("stale_turn") else {}),
            "error": reserved.get("error") or "该委托已派工，禁止重复派工",
            "environment_id": reserved.get("environment_id"),
            "thread_id": reserved.get("thread_id"),
        }
    # R7 P0-04：登记 watch 前再次核验持久化启动许可，若任务刚被停止则立即撤回
    if getattr(st, "pool", None) is not None:
        async with st.pool.acquire() as auth_c:
            if not await task_execution.is_launch_authorized(auth_c, launch_request_id=req):
                await workshop_state.record_start_receipt(st, task, req, {"outcome": "failed", "error": "任务已停止，未登记委托"})
                return {"ok": False, "stopped": True, "error": "任务已停止，已取消工坊委托"}
    if not await workshop_state.register_start_watch(st, task, req, **watch):
        await workshop_state.record_start_receipt(st, task, req, {"outcome": "failed"})
        return {"ok": False, "error": "登记Kettu委托失败"}
    await workshop_state.record_start_receipt(st, task, req, {"thread_id": req, "outcome": "queued"})
    streams.publish_space_event("resource_changed", {"collection": "workshop"})
    exec_id: int | None = None
    if getattr(st, "pool", None) is not None:
        async with st.pool.acquire() as ec:
            raw_eid = await ec.fetchval("SELECT id FROM task_executions WHERE launch_request_id = $1", req)
            if raw_eid is not None:
                exec_id = int(raw_eid)
    coord_meta = d.get("coordinator") if isinstance(d.get("coordinator"), dict) else None
    return {"ok": True, "root": req, "thread_id": req, "request": req,
            **({"execution_id": exec_id} if exec_id is not None else {}),
            "environment_id": ENV_ID, "environment_label": ENV_LABEL, "project": project,
            "status": "queued", "delivery": d["phase"],
            **({"autonomy_level": coord_meta["autonomy_level"], "coordinator_protocol": True} if coord_meta else {})}


def _claimable_project(watch: dict[str, Any], d: dict[str, Any]) -> str:
    watch_proj = str(watch.get("project") or "").strip()
    delivery_proj = str(d.get("project_id") or "").strip()
    if not watch_proj or not delivery_proj or watch_proj != delivery_proj:
        return ""
    if watch_proj not in DELIVERY_PROJECTS:
        return ""
    return watch_proj


async def _claim(st, who, now, *, peek=False, observe=None, available_models: list[str] | set[str] | None = None) -> dict:
    async with st.pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn)
        eligible = [(k, w, d) for k, w in watches.items() if (d := flow.state(w))
                    and await _active_watch(conn, w, d, st.sealer, now)
                    and await task_execution.is_delivery_claim_authorized_readonly(
                        conn,
                        launch_request_id=str(d.get("initial_request") or ""),
                        workshop_root_id=str(w.get("thread_id") or ""),
                    )
                    and not d.get("claimed_at") and not d.get("session") and not d.get("waiting")
                    and _claimable_project(w, d)]
    if peek:
        needed_models = sorted({
            flow.resolve_phase_model(d["phase"], d.get("model", MODEL))
            for _, _, d in eligible
        })
        return {"ok": True, "available": bool(eligible), **({"models": needed_models} if needed_models else {})}
    avail_set = {str(m).strip() for m in (available_models or []) if str(m).strip()}
    for key, watch, d in eligible:
        claim_proj = _claimable_project(watch, d)
        if not claim_proj:
            continue
        phase = d["phase"]
        assigned_model = flow.resolve_phase_model(phase, d.get("model", MODEL))
        if avail_set and assigned_model not in avail_set:
            continue
        updated = copy.deepcopy(d)
        # Only the verified diff determines risk. Freeze at claim, never on peek or recheck.
        if observe and d["phase"] == "review" and d.get("tier") == "low" and d.get("shadow"):
            updated["review_shadow"] = await observe(st, work="复核")
        updated.update(key_id=who.key_id, claimed_at=now.isoformat(), model=assigned_model, assigned_model=assigned_model)
        claimed_map = dict(updated.get("claimed_requests") or {}) if isinstance(updated.get("claimed_requests"), dict) else {}
        claimed_map[str(updated["request"])] = str(who.key_id or "")
        if len(claimed_map) > 16:
            claimed_map = dict(list(claimed_map.items())[-16:])
        updated["claimed_requests"] = claimed_map
        updated.pop("reason", None)
        if await flow._store(st, key, watch, updated, is_claim=True):
            return {"ok": True, "job": {
                "root": watch["thread_id"], "request": updated["request"], "phase": phase,
                "project": claim_proj,
                "model": assigned_model,
                "prompt": flow.instruction(updated, st.sealer),
                "head": updated.get("head", ""), "base": updated.get("base", ""),
            }}
    return {"ok": True, "job": None}


async def _report(st, who, body, now) -> dict:
    root, request, session, status = (body.get(k) for k in ("root", "request", "session", "status"))
    if not all(isinstance(v, str) and v.strip() and v == v.strip() and len(v) <= 128 for v in (root, request)):
        return {"ok": False, "error": "缺少有效标识"}
    if not isinstance(session, str) or len(session) > 128 or (not session.strip() and status != "failed"):
        return {"ok": False, "error": "缺少有效标识"}
    if status not in ("running", "waiting", "failed", "completed"):
        return {"ok": False, "error": "不支持的状态"}
    receipt = None
    if status in ("completed", "failed"):
        payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        receipt = {"key_id": who.key_id, "digest": hashlib.sha256(payload).hexdigest()}
    key = f"{ENV_ID}:{root}"
    async with st.pool.acquire() as conn:
        watch = (await workshop_state._load_nijika_watches(conn)).get(key)
        d = flow.state(watch) if watch else None
        # A lost response can arrive again after the phase has advanced or ended.
        # Only acknowledge the identical receipt from the original worker.
        if receipt and d and d.get("engine") == "kettu" and d.get("last_receipt") == receipt:
            return {"ok": True, "duplicate": True}
        # Phase B (R7 P0-02): 已接单后用户请求停止的窗口——
        # 1. 先执行与常规路径相同的 session 一致性校验，防止伪造/串话 session；
        # 2. 严格区分 start_unconfirmed / 未知启动回执（必须进 reconciling，绝不伪造 stopped）、真实完成（done）、确认终止（stopped）与真实执行失败（failed）。
        if (
            isinstance(watch, dict)
            and watch.get("stop_requested")
            and isinstance(d, dict)
            and d.get("engine") == "kettu"
            and d.get("claimed_at")
            and d.get("key_id") == who.key_id
            and request == d.get("request")
        ):
            if session and (
                session == root
                or session in {s["thread"] for s in d.get("steps", [])}
                or (d.get("session") and d["session"] != session)
            ):
                return {"ok": False, "error": "会话不匹配或与历史步骤重复"}
            if session and not d.get("session"):
                async with conn.transaction():
                    await workshop_state._lock_nijika_watches(conn)
                    watches = await workshop_state._load_nijika_watches(conn)
                    cur_w = watches.get(key)
                    cur_d = flow.state(cur_w) if cur_w else None
                    if isinstance(cur_w, dict) and isinstance(cur_d, dict) and cur_d.get("request") == request:
                        cur_d["session"] = session
                        cur_d.pop("start_unconfirmed", None)
                        cur_d.pop("start_unconfirmed_at", None)
                        cur_w["updated_at"] = now.isoformat()
                        await workshop_state._save_nijika_watches(conn, watches)
            eff_session = session or str(d.get("session") or "").strip()
            existing_confirmed_sid = str(d.get("session") or "").strip()
            keep_active = False
            recovered_for_worker = ""
            release_active = False
            if status in ("running", "waiting"):
                exec_st_rw = await conn.fetchval(
                    """SELECT execution_status FROM task_executions
                        WHERE launch_request_id = $1 OR workshop_root_id = $2
                        ORDER BY id DESC LIMIT 1""",
                    str(d.get("initial_request") or ""), root,
                )
                is_exp_rw = False
                if d.get("started"):
                    try:
                        is_exp_rw = (now - datetime.fromisoformat(d["started"])) >= flow.LIMIT
                    except ValueError:
                        is_exp_rw = False
                if str(exec_st_rw or "") in ("done", "failed", "stopped") or d.get("phase") in flow.TERMINAL or is_exp_rw:
                    release_active = True
            if status in ("completed", "failed"):
                detail = body.get("detail")
                hint = detail.get("hint").strip().lower() if isinstance(detail, dict) and isinstance(detail.get("hint"), str) else ""
                # R10 P1-02：服务端已通过快照或先前上报拥有可信 session 时，绝不被迟到 start_unconfirmed 覆写回未知态！
                # 直接把服务端已找回 session 返回给 Worker 核验收敛；若执行器已终态则通知 Worker 释放 active.json！
                if status == "failed" and not session and hint == "start_unconfirmed":
                    exec_st_now = await conn.fetchval(
                        """SELECT execution_status FROM task_executions
                            WHERE launch_request_id = $1 OR workshop_root_id = $2
                            ORDER BY id DESC LIMIT 1""",
                        str(d.get("initial_request") or ""), root,
                    )
                    if str(exec_st_now or "") in ("done", "failed", "stopped") or d.get("phase") in flow.TERMINAL:
                        return {"ok": True, "stop_requested": True, "session": eff_session, "release_active": True, "terminal": True}
                    if existing_confirmed_sid:
                        return {
                            "ok": True,
                            "stop_requested": True,
                            "session": existing_confirmed_sid,
                            "recovered_session": existing_confirmed_sid,
                            "keep_active": True,
                        }
                if status == "completed":
                    mapped_raw = "done"
                    ms_summary = "工坊会话在停止生效前已完成"
                    release_active = True
                elif hint == "start_unconfirmed" or (
                    not eff_session and hint not in PRE_START_FAILURE_HINTS
                ):
                    # R8 P0-02：设备可能已开工但回执丢失 -> 持久化 start_unconfirmed 并保留认领上下文，要求 worker 保留 active.json 待重连核实！
                    mapped_raw = "reconciling"
                    ms_summary = "启动回执未知（start_unconfirmed），保持对账待核实真实会话后再确认停止"
                    keep_active = True
                    async with conn.transaction():
                        await workshop_state._lock_nijika_watches(conn)
                        watches = await workshop_state._load_nijika_watches(conn)
                        cur_w = watches.get(key)
                        cur_d = flow.state(cur_w) if cur_w else None
                        if isinstance(cur_w, dict) and isinstance(cur_d, dict) and cur_d.get("request") == request:
                            if str(cur_d.get("session") or "").strip():
                                recovered_for_worker = str(cur_d["session"]).strip()
                                eff_session = recovered_for_worker
                            else:
                                cur_d["start_unconfirmed"] = True
                                cur_d.setdefault("start_unconfirmed_at", now.isoformat())
                                cur_d["reason"] = ms_summary
                                cur_w["updated_at"] = now.isoformat()
                                await workshop_state._save_nijika_watches(conn, watches)
                elif hint in ("stopped", "cancelled", "canceled", "interrupted") or hint in PRE_START_FAILURE_HINTS:
                    mapped_raw = "stopped"
                    ms_summary = "设备确认已停止或未启动"
                    release_active = True
                    async with conn.transaction():
                        await workshop_state._lock_nijika_watches(conn)
                        watches = await workshop_state._load_nijika_watches(conn)
                        cur_w = watches.get(key)
                        cur_d = flow.state(cur_w) if cur_w else None
                        if isinstance(cur_w, dict) and isinstance(cur_d, dict) and cur_d.get("request") == request:
                            cur_d.pop("start_unconfirmed", None)
                            cur_d.pop("start_unconfirmed_at", None)
                            cur_w["updated_at"] = now.isoformat()
                            await workshop_state._save_nijika_watches(conn, watches)
                else:
                    mapped_raw = "failed"
                    ms_summary = "已收到已停止委托的失败回执"
                    release_active = True
                if not recovered_for_worker:
                    async with conn.transaction():
                        await task_execution.sync_workshop_progress(
                            conn,
                            st.sealer,
                            workshop_thread_id=root,
                            workshop_root_id=root,
                            launch_request_id=str(d.get("initial_request") or ""),
                            raw_status=mapped_raw,
                            milestone_summary=ms_summary,
                        )
                    task_execution.publish_tasks_changed_after_commit("kettu_stopped_report")
            return {
                "ok": True,
                "stop_requested": True,
                "session": eff_session,
                **({"recovered_session": recovered_for_worker} if recovered_for_worker else {}),
                **({"release_active": True} if release_active else {}),
                **({"reconciling": True, "keep_active": True} if keep_active else {}),
            }
        async def _audit_and_release_late(reason_code: str) -> dict[str, Any]:
            det_obj = body.get("detail") if isinstance(body.get("detail"), dict) else {}
            late_entry = {
                "at": now.isoformat(),
                "key_id": who.key_id,
                "request": request,
                "session": session,
                "status": status,
                "hint": str(det_obj.get("hint") or "")[:80],
                "reason": reason_code,
            }
            async with conn.transaction():
                await workshop_state._lock_nijika_watches(conn)
                w_all = await workshop_state._load_nijika_watches(conn)
                cur_w = w_all.get(key)
                cur_d = flow.state(cur_w) if cur_w else None
                if isinstance(cur_w, dict) and isinstance(cur_d, dict):
                    lr_list = list(cur_d.get("late_receipts") or [])
                    lr_list.append(late_entry)
                    cur_d["late_receipts"] = lr_list[-5:]
                    cur_w["updated_at"] = now.isoformat()
                    await workshop_state._save_nijika_watches(conn, w_all)
            return {
                "ok": True,
                "late_receipt": True,
                "release_active": True,
                "terminal": True,
                "reason": reason_code,
            }

        def _is_verified_claimant_for_request(d_obj: dict[str, Any]) -> bool:
            claimed_map = d_obj.get("claimed_requests") if isinstance(d_obj.get("claimed_requests"), dict) else {}
            if request in claimed_map:
                return str(claimed_map.get(request) or "") == str(who.key_id or "")
            # R13 P1：按请求独立核验！当前步骤仅能用当前 key_id 证明，绝不允许现任领取者冒领历史 request！
            if request == str(d_obj.get("request") or ""):
                return bool(d_obj.get("key_id")) and d_obj.get("key_id") == who.key_id
            for step in (d_obj.get("steps") or []):
                if isinstance(step, dict) and str(step.get("run") or "") == request:
                    return bool(step.get("key_id")) and str(step.get("key_id")) == str(who.key_id or "")
            return False

        # R11/R12 P0-01：统一处理已终态、已超时、已被后续步骤替代或已从 watch 清理的合法迟到回执（覆盖启动前失败、运行中/等权限、完成回执与 start_unconfirmed）；
        # 严格按 (root, request, key_id) 核验认领归属，落盘审计留痕但绝不推进阶段，并明确返回 release_active=True 释放唯一 Worker！
        if not await _active_watch(conn, watch, d, st.sealer, now):
            if isinstance(watch, dict) and isinstance(d, dict) and d.get("engine") == "kettu":
                is_expired = False
                if d.get("started"):
                    try:
                        is_expired = (now - datetime.fromisoformat(d["started"])) >= flow.LIMIT
                    except ValueError:
                        is_expired = False
                is_terminal = d.get("phase") in flow.TERMINAL
                is_superseded_req = request != str(d.get("request") or "")
                if _is_verified_claimant_for_request(d) and (is_terminal or is_expired or is_superseded_req):
                    reason_code = "terminal" if is_terminal else ("expired" if is_expired else "superseded_request")
                    return await _audit_and_release_late(reason_code)
            elif watch is None:
                exec_term = await conn.fetchval(
                    """SELECT execution_status FROM task_executions
                        WHERE (workshop_root_id = $1 OR launch_request_id = $1)
                          AND execution_status IN ('done', 'failed', 'stopped')
                          AND claimed_requests->>$2 = $3
                        ORDER BY id DESC LIMIT 1""",
                    root, request, str(who.key_id or ""),
                )
                if exec_term is not None:
                    return {
                        "ok": True,
                        "late_receipt": True,
                        "release_active": True,
                        "terminal": True,
                        "reason": "watch_pruned_terminal",
                    }
            return {"ok": False, "error": "委托不可用或已停止"}
        # R12/R14 P0-01/P1：即便当前阶段仍活跃，若收到经按请求独立核验的历史旧步骤（superseded request，含 claimed_requests 与 steps.key_id）迟到回执，同样审计释放而不误伤当前步骤！
        if isinstance(d, dict) and request != str(d.get("request") or ""):
            if _is_verified_claimant_for_request(d):
                return await _audit_and_release_late("superseded_request")
            return {"ok": False, "error": "认领人或请求不匹配"}
    if not d.get("claimed_at") or d.get("key_id") != who.key_id or request != d.get("request"):
        return {"ok": False, "error": "认领人或请求不匹配"}
    if session and (session == root or session in {s["thread"] for s in d.get("steps", [])} or (d.get("session") and d["session"] != session)):
        return {"ok": False, "error": "会话不匹配或与历史步骤重复"}
    # R10 P1-02（正常路径）：服务端已通过快照找回 session 时，绝不被迟到 start_unconfirmed 覆写！
    if status == "failed" and not session and str(d.get("session") or "").strip():
        det_n = body.get("detail")
        hint_n = det_n.get("hint").strip().lower() if isinstance(det_n, dict) and isinstance(det_n.get("hint"), str) else ""
        if hint_n == "start_unconfirmed":
            sid_known = str(d["session"]).strip()
            return {"ok": True, "phase": d["phase"], "request": d["request"], "session": sid_known, "recovered_session": sid_known, "keep_active": True}
    updated = copy.deepcopy(d)
    if session:
        updated["session"] = session
        updated.pop("start_unconfirmed", None)
        updated.pop("start_unconfirmed_at", None)
    keep_active_norm = False
    if status == "running":
        updated.pop("waiting", None)
        updated.pop("reason", None)
    elif status == "waiting":
        updated.update(waiting=True, reason=WAIT_REASON)
    elif status == "failed":
        detail = body.get("detail")
        code = detail.get("hint").strip().lower() if isinstance(detail, dict) and isinstance(detail.get("hint"), str) else ""
        if code == "start_unconfirmed" or (not session and code not in PRE_START_FAILURE_HINTS):
            # R8 P0-02（Path B）：先收到 start_unconfirmed，绝不归入失败终态或清除认领上下文！
            # 持久化 start_unconfirmed=True 保留 key_id/claimed_at/request/phase，让后续停止或设备重连都能找回真实会话！
            updated["start_unconfirmed"] = True
            updated.setdefault("start_unconfirmed_at", now.isoformat())
            updated["reason"] = "启动回执未知（start_unconfirmed），待设备重连核实真实会话"
            keep_active_norm = True
            receipt = None
        else:
            updated.pop("start_unconfirmed", None)
            updated.pop("start_unconfirmed_at", None)
            raw_fail_sid = updated.get("session") if isinstance(updated.get("session"), str) and updated.get("session").strip() else session
            fail_sid = raw_fail_sid.strip() if isinstance(raw_fail_sid, str) else ""
            flow.stop(updated, _FAIL_REASONS.get(code, "Kettu 未交回可核验的结果，已停止自动跟进"), session_id=fail_sid)
            for k in ("key_id", "claimed_at", "session"):
                updated.pop(k, None)
    else:
        detail = body.get("detail")
        if not _validate_detail(detail, updated, request, session):
            return {"ok": False, "error": "回执校验失败"}
        old_phase = updated["phase"]
        raw_done_sid = updated.get("session") if isinstance(updated.get("session"), str) and updated.get("session").strip() else session
        done_sid = raw_done_sid.strip() if isinstance(raw_done_sid, str) else ""
        flow.consume(updated, detail, st.sealer, watch["project"])
        if updated["phase"] != old_phase:
            if updated["phase"] in flow.TERMINAL and done_sid and done_sid != root:
                updated.setdefault("terminal_session", done_sid)
            if updated["phase"] not in flow.TERMINAL:
                updated["request"] = str(uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"workshop:delivery:{updated['task']}:{updated['initial_request']}:{len(updated['steps'])}",
                ))
                updated.pop("reason", None)
            for k in ("waiting", "key_id", "claimed_at", "session"):
                updated.pop(k, None)
    if receipt:
        updated["last_receipt"] = receipt
    if updated != d and not await flow._store(st, key, watch, updated):
        return {"ok": False, "error": "委托状态已变化，请重试"}
    return {
        "ok": True,
        "phase": updated["phase"],
        "request": updated["request"],
        "head": updated.get("head", ""),
        "status": "reconciling" if keep_active_norm else status,
        **({"reconciling": True, "keep_active": True} if keep_active_norm else {}),
    }


async def exchange(st, who, body, *, observe=None) -> dict:
    _require_key(st, who)
    if not isinstance(body, dict):
        return {"ok": False, "error": "无效请求体"}
    now = datetime.now(timezone.utc)
    op = body.get("op")
    if op == "sync":
        return _sync_snapshot(body)
    if op == "rpc_poll":
        return await _rpc_poll(body, st=st)
    if op == "rpc_result":
        return await _rpc_result(body)
    if op == "peek":
        _HUB.touch()
        return await _claim(st, who, now, peek=True)
    if op == "claim":
        _HUB.touch()
        raw_avail = body.get("available_models")
        avail_models = raw_avail if isinstance(raw_avail, list) else None
        return await _claim(st, who, now, observe=observe, available_models=avail_models)
    if op == "report":
        _HUB.touch()
        return await _report(st, who, body, now)
    return {"ok": False, "error": "不支持的操作"}


async def api_exchange(request, who, *, observe):
    st = http_core.state
    if not st.settings.workshop_kettu_enabled:
        return http_core._json(404, {"ok": False, "error": "disabled"})
    try:
        _require_key(st, who)
    except PermissionError as exc:
        return http_core._json(403, {"ok": False, "error": str(exc)})
    body = await http_core._body(request)
    result = await exchange(st, who, body, observe=observe)
    return http_core._json(200 if result.get("ok") else 409, result)


def enabled(st: Any = None) -> bool:
    s = st if st is not None else http_core.state
    return bool(getattr(getattr(s, "settings", None), "workshop_kettu_enabled", False))


def bare_id(thread_ref: str) -> str:
    tid = str(thread_ref or "").strip()
    prefix = f"{ENV_ID}:"
    return tid[len(prefix):] if tid.startswith(prefix) else tid


def is_target(st: Any, thread_ref: str = "", environment: str = "") -> bool:
    if not enabled(st):
        return False
    env = str(environment or "").strip().lower()
    if env == ENV_ID:
        return True
    if env and env != ENV_ID:
        return False
    tid = str(thread_ref or "").strip()
    return tid.startswith(f"{ENV_ID}:") or has_thread(tid)


def apply_overview(out: dict[str, Any], *, st: Any = None, merge_threads_fn: Any = None, merge_projects_fn: Any = None, thread_limit: int = 100) -> dict[str, Any]:
    kettu_on = enabled(st)
    if not kettu_on:
        out.setdefault("engine", "t3")
        out.setdefault("kettu_enabled", False)
        out.setdefault("kettu_online", False)
        return out
    snap = get_snapshot()
    kettu_online = bool(snap.get("online"))
    kettu_threads = list(snap.get("threads") or [])
    kettu_projects = list(snap.get("projects") or [])
    kettu_agents = list(snap.get("agents") or [])
    if kettu_threads:
        if callable(merge_threads_fn):
            out["threads"] = merge_threads_fn(kettu_threads, out.get("threads") or [], [], limit=thread_limit)
        else:
            seen = {(t.get("environment_id"), t.get("thread_id")) for t in kettu_threads}
            out["threads"] = (kettu_threads + [t for t in (out.get("threads") or []) if (t.get("environment_id"), t.get("thread_id")) not in seen])[:thread_limit]
    if kettu_projects:
        existing = list(out.get("projects") or [])
        seen_p = {(p.get("environment_id"), p.get("id") or p.get("title")) for p in kettu_projects}
        out["projects"] = kettu_projects + [p for p in existing if (p.get("environment_id"), p.get("id") or p.get("title")) not in seen_p]
    env_obj = out.get("environment") if isinstance(out.get("environment"), dict) else {}
    primary_id = str(env_obj.get("id") or "")
    primary_label = str(env_obj.get("label") or "WSL T3")
    primary_ok = bool(out.get("primary_reachable"))
    peers = list(out.get("peers") or [])
    kettu_env = {"id": ENV_ID, "label": ENV_LABEL, "engine": "kettu", "online": kettu_online}
    if kettu_online or not primary_ok:
        if env_obj and primary_id and primary_id != ENV_ID:
            peers = [{"environment_id": primary_id, "label": primary_label, "connected": primary_ok, "engine": "t3"}, *peers]
        out["environment"] = kettu_env
        out["primary_reachable"] = kettu_online
    else:
        peers = [{"environment_id": ENV_ID, "label": ENV_LABEL, "connected": kettu_online, "engine": "kettu"}, *peers]
    out["peers"] = peers
    out["engine"] = "kettu"
    out["kettu_enabled"] = True
    out["kettu_online"] = kettu_online
    out["kettu_agents"] = kettu_agents
    out["configured"] = True
    out["reachable"] = bool(out.get("reachable")) or kettu_online
    if kettu_online and snap.get("sampled_at"):
        out["sampled_at"] = snap["sampled_at"]
    if out["reachable"]:
        out.pop("detail", None)
    elif not out.get("detail"):
        out["detail"] = "Mac Studio Kettu 暂未连上"
    return out


async def search_threads(q: str, env_hint: str = "") -> list[dict[str, Any]]:
    if not (enabled() and is_online() and env_hint in ("", ENV_ID)):
        return []
    try:
        return [m for m in (await rpc_call("search", {"query": q}, timeout=8.0)).get("matches") or [] if isinstance(m, dict)]
    except RuntimeError:
        return []


async def archived_threads(env_hint: str = "") -> list[dict[str, Any]]:
    if not (enabled() and is_online() and env_hint in ("", ENV_ID)):
        return []
    try:
        return [r for r in (await rpc_call("archived", {}, timeout=10.0)).get("threads") or [] if isinstance(r, dict)]
    except RuntimeError:
        return []


def _effective_status(row: dict[str, Any]) -> str:
    st = str(row.get("status") or "").strip().lower()
    if st == "idle" and bool(row.get("settled")):
        return "completed"
    if st == "error":
        return "failed"
    return st


async def patrol_direct_watches(st: Any, *, wake: Any) -> int:
    """巡检非自动交付的直连 Kettu 会话盯梢（op='start' / op='send'），在结束、待确认或失败时幂等唤醒虹夏。"""
    if not enabled(st) or not is_online() or getattr(st, "pool", None) is None or not callable(wake):
        return 0
    now = datetime.now(timezone.utc)
    async with st.pool.acquire() as conn:
        watches = await workshop_state._load_nijika_watches(conn, now)
    snap = get_snapshot()
    live = {
        str(t.get("thread_id") or ""): t
        for t in (snap.get("threads") or [])
        if isinstance(t, dict) and t.get("thread_id")
    }
    woken = 0
    for key, w in watches.items():
        if w.get("env_id") != ENV_ID or flow.state(w) or w.get("stop_requested"):
            continue
        tid = str(w.get("thread_id") or "").strip()
        row = live.get(tid)
        if not tid or row is None or row.get("archived"):
            continue
        snap_status = _effective_status(row)
        if snap_status not in ("completed", "waiting", "failed"):
            continue
        row_upd = workshop_state._parse_dt(row.get("updated_at"))
        watch_upd = workshop_state._parse_dt(w.get("updated_at"))
        if (
            w.get("notified_sig")
            and w.get("last_status") == snap_status
            and row_upd is not None
            and watch_upd is not None
            and row_upd <= watch_upd
        ):
            continue
        sent_dt = workshop_state._parse_dt(w.get("sent_at"))
        if sent_dt is not None and (now - sent_dt) <= workshop_state.WATCH_SEND_GRACE and row_upd is not None and row_upd <= sent_dt:
            continue
        try:
            detail_kwargs: dict[str, Any] = {"include_diff": (snap_status == "completed"), "max_messages": 6}
            if snap_status == "completed":
                try:
                    sig_params = inspect.signature(read_detail).parameters
                    if "include_images" in sig_params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()):
                        detail_kwargs["include_images"] = True
                except (TypeError, ValueError):
                    pass
            detail = await read_detail(tid, **detail_kwargs)
        except RuntimeError:
            continue
        meta = detail.get("meta") if isinstance(detail.get("meta"), dict) else {}
        if meta.get("archived"):
            continue
        eff_status = _effective_status(meta) or snap_status
        if eff_status not in ("completed", "waiting", "failed"):
            continue
        latest_run_id = str(meta.get("latest_run_id") or "").strip()
        prior_run_id = str(w.get("last_run_id") or w.get("sent_run_id") or "").strip()
        if sent_dt is not None and (now - sent_dt) <= workshop_state.WATCH_SEND_GRACE and latest_run_id and latest_run_id == prior_run_id:
            continue
        pending = [p for p in (detail.get("pending_requests") or []) if isinstance(p, dict)]
        req = pending[0] if (eff_status == "waiting" and pending) else None
        assistant_msgs = [
            str(m.get("text") or "").strip()
            for m in (detail.get("messages") or [])
            if isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("text") or "").strip()
        ]
        last_reply = assistant_msgs[-1] if assistant_msgs else str(meta.get("latest_message") or "").strip()
        milestone = coordinator_protocol.parse_milestone_report(last_reply) if last_reply else None
        if milestone is not None:
            handoff = milestone.to_companion_summary()
            detail_excerpt = handoff
        else:
            handoff = ""
            detail_excerpt = workshop_state._clip_final_excerpt(last_reply) if last_reply else ""
        if eff_status == "waiting" and req:
            req_title = str(req.get("title") or "").strip()
            req_prompt = str(req.get("prompt") or "").strip()
            summary = (f"{req_title}：{req_prompt}" if (req_title and req_prompt) else (req_title or req_prompt))[:220] or WAIT_REASON
        elif milestone is not None:
            summary = handoff.splitlines()[0].strip()[:220]
        elif last_reply:
            summary = last_reply.splitlines()[0].strip()[:220]
        elif eff_status == "failed":
            summary = "Kettu 会话执行失败"
        else:
            summary = "Kettu 会话已结束"
        if eff_status == "waiting":
            req_id = str((req or {}).get("request_id") or "").strip()
            sig = f"waiting:{req_id}" if req_id else f"waiting:h:{hashlib.sha1(f'{tid}:{latest_run_id}:{summary}'.encode()).hexdigest()[:12]}"
        else:
            sig = f"{eff_status}:h:{hashlib.sha1(f'{tid}:{latest_run_id}:{last_reply or summary}'.encode()).hexdigest()[:16]}"
        if workshop_state._watch_sig_same(str(w.get("notified_sig") or ""), sig) or workshop_state._watch_sig_same(str(w.get("delivered_sig") or ""), sig):
            continue
        git_info = detail.get("git") if isinstance(detail.get("git"), dict) else {}
        changed_files = [str(f) for f in (git_info.get("files_changed") or []) if isinstance(f, str)][:200]
        raw_vf = detail.get("verify_facts")
        if isinstance(raw_vf, dict) and str(raw_vf.get("kind") or "") in ("verified_pass", "history_pass", "verified_fail", "none"):
            verify_facts: dict[str, Any] | None = {
                "kind": str(raw_vf["kind"]),
                "commands": [str(c) for c in (raw_vf.get("commands") or []) if isinstance(c, str)][:4],
            }
        elif isinstance(detail.get("activities"), list):
            verify_facts = workshop_rules.extract_turn_verify_facts(detail["activities"], run_id=latest_run_id)
        else:
            verify_facts = None
        image_attachments = [
            a for a in (detail.get("image_attachments") or [])
            if isinstance(a, dict) and str(a.get("id") or "").strip()
        ][:3]
        ok = await wake(
            st,
            env_id=ENV_ID,
            env_label=str(w.get("env_label") or ENV_LABEL),
            thread_id=tid,
            project=str(w.get("project") or meta.get("project") or "箱庭"),
            title=str(w.get("title") or meta.get("title") or "Kettu 会话"),
            status=eff_status,
            summary=summary,
            watch=w,
            sig=sig,
            request=req,
            detail_excerpt=detail_excerpt,
            changed_files=changed_files or None,
            changed_files_scope="turn",
            run_id=latest_run_id,
            image_attachments=image_attachments or None,
            diff_text=str(git_info.get("diff_excerpt") or ""),
            diff_truncated=bool(git_info.get("diff_truncated")),
            verify_facts=verify_facts,
            claim_watch={
                "watch_key": key,
                "expected_rev": int(w.get("rev") or 1),
                "retire_on_done": eff_status in ("completed", "failed"),
                "last_status": eff_status,
                "last_summary": summary[:220],
                "last_run_id": latest_run_id,
                "now_utc": now,
            },
        )
        if ok:
            woken += 1
        # Phase B (B2b): 将工坊进展与真实 Git Diff 同步至绑定任务次对话并走唯一结算器
        if getattr(st, "pool", None) is not None:
            delivery_d = flow.state(w) or {}
            synced: list[dict[str, Any]] = []
            async with st.pool.acquire() as conn:
                if callable(getattr(conn, "transaction", None)):
                    async with conn.transaction():
                        synced = await task_execution.sync_workshop_progress(
                            conn,
                            st.sealer,
                            workshop_thread_id=tid,
                            workshop_root_id=str(delivery_d.get("root") or w.get("root") or ""),
                            raw_status=eff_status,
                            delivery_phase=str(delivery_d.get("phase") or ""),
                            milestone_summary=summary,
                            diff_excerpt=str(git_info.get("diff_excerpt") or ""),
                            diff_truncated=bool(git_info.get("diff_truncated")),
                            files_changed=len(changed_files or []),
                            commit_sha=str(git_info.get("head") or ""),
                            branch=str(git_info.get("branch") or ""),
                            project=str(w.get("project") or meta.get("project") or "箱庭"),
                        )
            if any(x.get("changed") for x in synced):
                task_execution.publish_tasks_changed_after_commit("workshop_kettu_patrol")
    return woken


async def read_detail(
    thread_ref: str,
    *,
    include_diff: bool = True,
    max_messages: int = 60,
    include_images: bool = False,
) -> dict[str, Any]:
    out = await rpc_call(
        "detail",
        {
            "thread_id": bare_id(thread_ref),
            "include_diff": include_diff,
            "max_messages": max_messages,
            "include_images": bool(include_images),
        },
    )
    out.setdefault("sampled_at", datetime.now(timezone.utc).isoformat())
    return out


async def send_message(thread_ref: str, message: str, *, mode: str = "auto") -> dict[str, Any]:
    return await rpc_call("send", {"thread_id": bare_id(thread_ref), "message": message, "mode": (mode or "auto").strip().lower()})


async def handle_http_action(
    who: Any,
    kind: str,
    *,
    tid: str = "",
    payload: dict[str, Any] | None = None,
    notify_fn: Any = None,
    build_capsule_fn: Any = None,
) -> Any:
    st = http_core.state
    bare = bare_id(tid)
    body = dict(payload or {})
    if bare:
        body.setdefault("thread_id", bare)
    req_key = ""
    rpc_req_id: str | None = None
    on_persist = None
    on_cancel_inflight = None
    on_retracted = None
    if kind == "start":
        proj_name = str(body.get("project") or "").strip()
        if not proj_name:
            return http_core._json(400, {"error": "invalid_project", "accepted": False, "detail": "缺少明确的目标项目"})
        req_key = str(body.get("initial_message_id") or body.get("client_request_id") or "").strip()
        if not req_key or len(req_key) > 120:
            return http_core._json(400, {"error": "invalid_request_id", "accepted": False, "detail": "缺少有效的开单编号（initial_message_id）"})
        raw_prompt = str(body.get("raw_prompt") if body.get("raw_prompt") is not None else body.get("prompt") or "")
        body["raw_prompt"] = raw_prompt
        body["initial_message_id"] = req_key
        body["client_request_id"] = req_key
        fp = _start_fingerprint(body)
        body["request_fingerprint"] = fp
        rpc_req_id = str(uuid.uuid4())
        prior = await workshop_state.reserve_http_start_receipt(
            st,
            req_key,
            fp,
            environment=ENV_ID,
            project=proj_name,
            title=str(body.get("title") or "").strip(),
            rpc_id=rpc_req_id,
        )
        if prior is not None:
            if prior.get("ok") and isinstance(prior.get("result"), dict):
                return http_core._json(200, {**prior["result"], "deduplicated": True})
            if prior.get("conflict"):
                return http_core._json(409, {"error": "idempotency_conflict", "conflict": True, "accepted": False, "detail": prior["detail"]})
            return http_core._json(
                409,
                {
                    "error": "kettu_start_uncertain",
                    "uncertain_delivery": True,
                    **({"quarantined": True} if prior.get("quarantined") else {}),
                    "initial_message_id": req_key,
                    **({"thread_id": prior["thread_id"]} if prior.get("thread_id") else {}),
                    "detail": prior.get("detail") or "同一开工请求仍在进行或状态待核对，已阻止重复开工",
                },
            )

        try:
            if callable(build_capsule_fn):
                capsule = await build_capsule_fn()
                body["prompt"] = f"{raw_prompt}\n\n{capsule}" if capsule else raw_prompt
        except BaseException as exc:
            try:
                await asyncio.shield(
                    workshop_state.update_http_start_receipt(
                        st, req_key, state="rejected", error=f"派单前准备中断: {exc}", expected_rpc_id=rpc_req_id
                    )
                )
            except Exception:  # noqa: BLE001
                log.exception("kettu failed to release pre-dispatch reservation (req_key=%s)", req_key)
            raise

        async def _persist_http_result(res_payload: dict[str, Any]) -> None:
            res_obj = res_payload.get("result") if isinstance(res_payload.get("result"), dict) else None
            if res_payload.get("ok") and res_obj and str(res_obj.get("thread_id") or "").strip():
                real_tid = str(res_obj["thread_id"]).strip()
                outcome = await workshop_state.update_http_start_receipt(
                    st, req_key, state="started", result=res_obj, expected_rpc_id=rpc_req_id
                )
                if outcome in ("not_found", "stale_rpc", "conflict_terminal"):
                    raise _ReceiptPersistReject(outcome)
                if callable(notify_fn):
                    notify_fn(real_tid)
                streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": real_tid, "env_id": ENV_ID})
            elif res_payload.get("quarantined"):
                outcome = await workshop_state.update_http_start_receipt(
                    st,
                    req_key,
                    state="quarantined",
                    error=str(res_payload.get("error") or ""),
                    thread_id=str(res_payload.get("thread_id") or ""),
                    returned_project=str(res_payload.get("returned_project") or ""),
                    expected_rpc_id=rpc_req_id,
                )
                if outcome in ("not_found", "stale_rpc", "conflict_terminal"):
                    raise _ReceiptPersistReject(outcome)
            elif res_payload.get("uncertain"):
                outcome = await workshop_state.update_http_start_receipt(
                    st, req_key, state="unknown", error=str(res_payload.get("error") or ""), expected_rpc_id=rpc_req_id
                )
                if outcome in ("not_found", "stale_rpc", "conflict_terminal"):
                    raise _ReceiptPersistReject(outcome)
            else:
                outcome = await workshop_state.update_http_start_receipt(
                    st, req_key, state="rejected", error=str(res_payload.get("error") or ""), expected_rpc_id=rpc_req_id
                )
                if outcome in ("not_found", "stale_rpc", "conflict_terminal"):
                    raise _ReceiptPersistReject(outcome)

        async def _mark_http_cancelled_unknown() -> None:
            await workshop_state.update_http_start_receipt(
                st, req_key, state="unknown", error="等待回执期间请求中断，结果待核对，已阻止自动重复开工", expected_rpc_id=rpc_req_id
            )

        async def _mark_http_retracted_rejected(reason: str) -> None:
            await workshop_state.update_http_start_receipt(
                st, req_key, state="rejected", error=reason, expected_rpc_id=rpc_req_id
            )

        on_persist = _persist_http_result
        on_cancel_inflight = _mark_http_cancelled_unknown
        on_retracted = _mark_http_retracted_rejected

    try:
        out = await rpc_call(
            kind,
            body,
            req_id=rpc_req_id,
            on_result_persist=on_persist,
            on_cancelled_in_flight=on_cancel_inflight,
            on_retracted_before_claim=on_retracted,
        )
    except RpcUncertainError as exc:
        if req_key:
            await workshop_state.update_http_start_receipt(
                st,
                req_key,
                state="quarantined" if exc.quarantined else "unknown",
                error=str(exc),
                thread_id=exc.thread_id,
                returned_project=exc.returned_project,
                expected_rpc_id=rpc_req_id or "",
            )
        await http_core.audit(
            who, f"t3_thread_{kind}", {"thread_id": bare, "env": ENV_ID},
            {"error": str(exc), "uncertain": True, "quarantined": exc.quarantined}, ok=False,
        )
        return http_core._json(
            504,
            {
                "error": f"kettu_{kind}_uncertain",
                "uncertain_delivery": True,
                **({"quarantined": True, "thread_id": exc.thread_id} if exc.quarantined else {}),
                **({"initial_message_id": req_key} if req_key else {}),
                "detail": str(exc),
            },
        )
    except RpcNotDispatchedError as exc:
        if req_key:
            await workshop_state.update_http_start_receipt(
                st, req_key, state="rejected", error=str(exc), expected_rpc_id=rpc_req_id or ""
            )
        await http_core.audit(who, f"t3_thread_{kind}", {"thread_id": bare, "env": ENV_ID}, {"error": str(exc)}, ok=False)
        return http_core._json(502, {"error": f"kettu_{kind}", "accepted": False, "detail": str(exc)})
    except RpcRejectedError as exc:
        # Rejection was already persisted atomically inside _rpc_result -> _persist_http_result before waking fut.
        await http_core.audit(who, f"t3_thread_{kind}", {"thread_id": bare, "env": ENV_ID}, {"error": str(exc)}, ok=False)
        code = 400 if exc.bad_request else 502
        return http_core._json(code, {"error": f"kettu_{kind}", "accepted": False, "detail": str(exc)})
    out_tid = str(out.get("thread_id") or bare)
    if callable(notify_fn) and out_tid:
        notify_fn(out_tid)
    if kind in ("start", "interrupt", "organize"):
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": out_tid, "env_id": ENV_ID})
        await http_core.audit(who, f"t3_thread_{kind}", {"thread_id": out_tid, "env": ENV_ID}, {"ok": True})
    return http_core._json(200, out)


async def try_nijika_op(
    st: Any,
    who: Any,
    *,
    act: str,
    thread_id: str,
    environment: str,
    project: str,
    prompt: str,
    message: str,
    title: str,
    worktree: bool,
    provider: str,
    model: str,
    action: str,
    value: str,
    inject_capsule: bool,
    relayed_consent_ctx: dict[str, Any] | None,
    turn_meta: dict[str, Any],
    is_bg: bool,
    canon_project_fn: Any,
    resolve_chat_fn: Any,
    capsule_fn: Any,
    notify_fn: Any,
    observe: Any,
    autonomy_level: str = "",
    redlines: Any = None,
    acceptance_criteria: Any = None,
    supersedes_execution_id: int | None = None,
) -> dict[str, Any] | None:
    explicit = environment.strip().lower() == ENV_ID
    on = enabled(st)
    if explicit and not on:
        return {"ok": False, "error": "Kettu 本机连接尚未启用，未启动或改派任务"}
    if not on:
        return None
    if explicit or act in ("start", "create", "new", "deliver"):
        eligible = (act in ("start", "create", "new", "deliver") and worktree and not thread_id.strip()
                    and not relayed_consent_ctx and turn_meta.get("task_id") and not is_bg)
        if eligible:
            chat = await resolve_chat_fn(st, turn_meta)
            bound = await flow.delegate_project(st, turn_meta["task_id"], chat)
            eff_proj = canon_project_fn(project) if project.strip() else (bound or "")
            if bound is not None or act == "deliver":
                if not eff_proj:
                    return {"ok": False, "blocked_by": "project_conflict", "error": "缺少明确的目标项目，无法启动自动交付"}
                return await route(
                    st,
                    task=turn_meta["task_id"],
                    chat=chat,
                    project=eff_proj,
                    environment=environment,
                    provider=provider,
                    model=model,
                    value=value,
                    title=title,
                    goal=(prompt or message).strip(),
                    observe=observe,
                    autonomy_level=autonomy_level,
                    redlines=redlines,
                    acceptance_criteria=acceptance_criteria,
                    supersedes_execution_id=supersedes_execution_id,
                )
        env_norm = environment.strip().lower()
        kettu_start_env = env_norm in ("", ENV_ID, "kettu", "studio", "auto", "macbook", "wsl")
        if act in ("start", "create", "new") and not thread_id.strip() and (explicit or (kettu_start_env and is_online())):
            goal_txt = (prompt or message).strip()
            if not goal_txt:
                return {"ok": False, "error": "start 需要提供 prompt 任务说明"}
            if not project.strip():
                return {"ok": False, "error": "start 需要明确指定目标项目（例如「箱庭」「年轮」或「随手对话」），禁止默认回落"}
            eff_proj = canon_project_fn(project)
            eff_title = title.strip() or goal_txt.splitlines()[0][:56]
            has_coord_cfg = bool((autonomy_level or "").strip() or redlines or acceptance_criteria)
            coord_policy: coordinator_protocol.AutonomyPolicy | None = None
            coord_criteria: tuple[str, ...] = ()
            effective_goal = goal_txt
            if has_coord_cfg:
                try:
                    coord_policy = coordinator_protocol.build_autonomy_policy(autonomy_level, redlines=redlines)
                    coord_criteria = coordinator_protocol.normalize_string_list(acceptance_criteria)
                    brief = coordinator_protocol.GoalBrief(
                        goal=goal_txt,
                        project=eff_proj,
                        title=eff_title,
                        acceptance_criteria=coord_criteria,
                        policy=coord_policy,
                    )
                    effective_goal = coordinator_protocol.compile_coordinator_brief(brief)
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}
            task_id = turn_meta.get("task_id")
            if not task_id:
                return {"ok": False, "error": "缺少有效的回合任务编号，无法保障开单幂等性，已拒绝开工"}
            chat = await resolve_chat_fn(st, turn_meta) if (not is_bg and callable(resolve_chat_fn)) else None
            spec_items: list[Any] = [eff_proj, eff_title, goal_txt, environment, provider, model, bool(worktree)]
            if coord_policy is not None:
                spec_items.extend([coord_policy.level, list(coord_policy.effective_redlines), list(coord_criteria)])
            if supersedes_execution_id is not None:
                spec_items.extend(["supersedes_execution_id", supersedes_execution_id])
            spec = json.dumps(spec_items, ensure_ascii=False)
            launch_msg_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"hakoniwa:inbox:{task_id}:{spec}"))
            start_payload: dict[str, Any] = {
                "project": eff_proj,
                "title": eff_title,
                "prompt": effective_goal,
                "raw_prompt": effective_goal,
                "inject_capsule": bool(inject_capsule),
                "worktree": bool(worktree),
                "agent": provider.strip(),
                "model": model.strip(),
                "effort": "high",
                "initial_message_id": launch_msg_id,
                "client_request_id": launch_msg_id,
            }
            req_fp = _start_fingerprint(start_payload)
            start_payload["request_fingerprint"] = req_fp
            watch: dict[str, Any] = {
                "tell_thread": chat,
                "origin": "bg" if is_bg else "chat",
                **({"relayed_consent_id": str(relayed_consent_ctx["consent_id"])} if relayed_consent_ctx else {}),
                **({"supersedes_execution_id": supersedes_execution_id} if supersedes_execution_id is not None else {}),
            }
            if coord_policy is not None:
                watch["review_policy"] = {
                    "coordinator": {
                        **coord_policy.to_dict(),
                        "acceptance_criteria": list(coord_criteria),
                    }
                }
            if getattr(st, "pool", None) is not None:
                prior = await workshop_state.reserve_start_receipt(
                    st, task_id, launch_msg_id, ENV_ID, eff_proj, eff_title, watch=watch, fingerprint=req_fp
                )
                if prior is not None:
                    return prior
            rpc_req_id = str(uuid.uuid4())
            capsule = ""
            sealed = None
            try:
                capsule = await capsule_fn(st, eff_proj, goal_txt, include_concerns=True) if inject_capsule else ""
                start_payload["prompt"] = f"{effective_goal}\n\n{capsule}" if capsule else effective_goal
                shadow = await observe(st)
                try:
                    sealed = st.sealer.seal(json.dumps(shadow, ensure_ascii=False))
                except (SealError, UnicodeError):
                    sealed = None
                if getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(st, task_id, launch_msg_id, {"rpc_id": rpc_req_id})
            except BaseException as exc:
                if getattr(st, "pool", None) is not None:
                    try:
                        await asyncio.shield(
                            workshop_state.record_start_receipt(
                                st, task_id, launch_msg_id, {"outcome": "failed", "error": f"派单前准备中断: {exc}"}
                            )
                        )
                    except Exception:  # noqa: BLE001
                        log.exception("kettu failed to release nijika pre-dispatch reservation (msg_id=%s)", launch_msg_id)
                raise
            persisted_watch_registered = False

            async def _persist_nijika_start(res_payload: dict[str, Any]) -> None:
                nonlocal persisted_watch_registered
                res_obj = res_payload.get("result") if isinstance(res_payload.get("result"), dict) else None
                res_tid = str(res_obj.get("thread_id") or "").strip() if (res_payload.get("ok") and res_obj) else ""
                if res_tid and getattr(st, "pool", None) is not None:
                    ok = await workshop_state.record_start_receipt(
                        st,
                        task_id,
                        launch_msg_id,
                        {"environment": ENV_ID, "thread_id": res_tid, "outcome": "started"},
                    )
                    if not ok:
                        raise _ReceiptPersistReject("conflict_terminal")
                    persisted_watch_registered = await workshop_state.register_start_watch(
                        st,
                        task_id if not is_bg else None,
                        launch_msg_id,
                        env_id=ENV_ID,
                        env_label=ENV_LABEL,
                        thread_id=res_tid,
                        project=eff_proj,
                        title=eff_title,
                        **watch,
                    )
                    streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": res_tid, "env_id": ENV_ID})
                elif res_payload.get("quarantined") and getattr(st, "pool", None) is not None:
                    ok = await workshop_state.record_start_receipt(
                        st,
                        task_id,
                        launch_msg_id,
                        {
                            "outcome": "quarantined",
                            "thread_id": str(res_payload.get("thread_id") or ""),
                            "returned_project": str(res_payload.get("returned_project") or ""),
                            "error": str(res_payload.get("error") or ""),
                        },
                    )
                    if not ok:
                        raise _ReceiptPersistReject("conflict_terminal")
                elif res_payload.get("uncertain") and getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(
                        st,
                        task_id,
                        launch_msg_id,
                        {"outcome": "unknown", "rpc_id": rpc_req_id, "error": str(res_payload.get("error") or "")},
                    )
                elif not res_payload.get("ok") and getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(
                        st,
                        task_id,
                        launch_msg_id,
                        {"outcome": "failed", "error": str(res_payload.get("error") or "")},
                    )

            async def _mark_nijika_cancelled_unknown() -> None:
                if getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(
                        st,
                        task_id,
                        launch_msg_id,
                        {"outcome": "unknown", "rpc_id": rpc_req_id, "error": "等待回执期间协程取消，状态待核"},
                    )

            async def _mark_nijika_retracted_failed(reason: str) -> None:
                if getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(
                        st, task_id, launch_msg_id, {"outcome": "failed", "error": reason}
                    )

            # R7 P0-04：外部发 RPC 前再次核验持久化启动许可，任务已停止则绝不发出外部开工 RPC
            if getattr(st, "pool", None) is not None:
                async with st.pool.acquire() as auth_c:
                    if not await task_execution.is_launch_authorized(auth_c, launch_request_id=launch_msg_id):
                        await workshop_state.record_start_receipt(
                            st, task_id, launch_msg_id, {"outcome": "failed", "error": "任务已停止，已取消工坊开工"}
                        )
                        return {"ok": False, "stopped": True, "error": "任务已停止，已取消工坊开工"}

            try:
                out = await rpc_call(
                    "start",
                    start_payload,
                    req_id=rpc_req_id,
                    launch_request_id=launch_msg_id,
                    on_result_persist=_persist_nijika_start,
                    on_cancelled_in_flight=_mark_nijika_cancelled_unknown,
                    on_retracted_before_claim=_mark_nijika_retracted_failed,
                )
            except RpcUncertainError as exc:
                if getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(
                        st,
                        task_id,
                        launch_msg_id,
                        {
                            "outcome": "quarantined" if exc.quarantined else "unknown",
                            "rpc_id": rpc_req_id,
                            **({"thread_id": exc.thread_id} if exc.thread_id else {}),
                            **({"returned_project": exc.returned_project} if exc.returned_project else {}),
                            "error": str(exc),
                        },
                    )
                await http_core.audit(
                    who,
                    "nijika_t3_start",
                    {"project": eff_proj, "env": ENV_ID},
                    {"error": str(exc), "uncertain": True, "quarantined": exc.quarantined, "launch_msg_id": launch_msg_id},
                    ok=False,
                )
                return {
                    "ok": False,
                    "uncertain_delivery": True,
                    **({"quarantined": True, "thread_id": exc.thread_id} if exc.quarantined else {}),
                    "initial_message_id": launch_msg_id,
                    "error": str(exc),
                }
            except RuntimeError as exc:
                if getattr(st, "pool", None) is not None:
                    await workshop_state.record_start_receipt(st, task_id, launch_msg_id, {"outcome": "failed", "error": str(exc)})
                await http_core.audit(who, "nijika_t3_start", {"project": eff_proj, "env": ENV_ID}, {"error": str(exc)}, ok=False)
                return {"ok": False, "error": str(exc)}
            new_tid = str(out.get("thread_id") or "").strip()
            watch_registered = persisted_watch_registered
            if new_tid and getattr(st, "pool", None) is not None and not watch_registered:
                await workshop_state.record_start_receipt(st, task_id, launch_msg_id, {"environment": ENV_ID, "thread_id": new_tid, "outcome": "started"})
                watch_registered = await workshop_state.register_start_watch(
                    st,
                    task_id if not is_bg else None,
                    launch_msg_id,
                    env_id=ENV_ID,
                    env_label=ENV_LABEL,
                    thread_id=new_tid,
                    project=eff_proj,
                    title=eff_title,
                    **watch,
                )
            streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": new_tid, "env_id": ENV_ID})
            await http_core.audit(who, "nijika_t3_start", {"project": eff_proj, "env": ENV_ID},
                                  {"thread_id": new_tid, "capsule": bool(capsule),
                                   "agent": out.get("agent"), "model": out.get("model"),
                                   "shadow": sealed,
                                   **({"autonomy_level": coord_policy.level} if coord_policy is not None else {})})
            direct_exec_id: int | None = None
            if getattr(st, "pool", None) is not None:
                async with st.pool.acquire() as ec:
                    raw_deid = await ec.fetchval("SELECT id FROM task_executions WHERE launch_request_id = $1", launch_msg_id)
                    if raw_deid is not None:
                        direct_exec_id = int(raw_deid)
            return {**out, "ok": True, "capsule_attached": bool(capsule), "watch_registered": watch_registered,
                    **({"execution_id": direct_exec_id} if direct_exec_id is not None else {}),
                    **({"autonomy_level": coord_policy.level, "coordinator_protocol": True} if coord_policy is not None else {}),
                    "ui": {"kind": "page", "page": "workshop", "thread_id": new_tid, "env_id": ENV_ID}}
        if explicit and act in ("start", "create", "new", "deliver"):
            return {"ok": False, "error": "Kettu 仅支持独立新委托或在 Mac Studio 在线时发起新会话"}
    if act in ("interrupt", "stop", "cancel") and is_target(st, thread_id, environment):
        bare = bare_id(thread_id)
        try:
            out = await rpc_call("interrupt", {"thread_id": bare})
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        if getattr(st, "pool", None) is not None:
            await workshop_state.sync_after_t3_interrupt(st, env_id=ENV_ID, thread_id=bare)
        notify_fn(bare)
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": bare, "env_id": ENV_ID})
        return {"ok": True, **out, "ui": {"kind": "page", "page": "workshop", "thread_id": bare, "env_id": ENV_ID}}
    if act in ("organize", "settle", "archive", "rename") and is_target(st, thread_id, environment):
        org_act = (action or ("" if act == "organize" else act)).strip().lower()
        bare = bare_id(thread_id)
        try:
            out = await rpc_call("organize", {"thread_id": bare, "action": org_act, "value": value})
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        if org_act == "archive" and getattr(st, "pool", None) is not None:
            await workshop_state.unregister_nijika_watch(st, env_id=ENV_ID, thread_id=bare)
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": bare, "env_id": ENV_ID})
        return {"ok": True, **out}
    if act == "status" and thread_id.strip() and is_target(st, thread_id, environment):
        bare = bare_id(thread_id)
        # R11/R12 P2-01：先按被查工坊 thread_id (bare) 定位其真正归属的任务线程，再校验调用方上下文权限，
        # 彻底杜绝“任务 A 查询工坊 B 却串单返回 A 的失败执行器”；设备离线或无 live session 仍返回一致契约！
        retryable_failed: list[dict[str, Any]] = []
        if getattr(st, "pool", None) is not None:
            async with st.pool.acquire() as rc_conn:
                if callable(getattr(rc_conn, "fetchval", None)):
                    raw_owner_tid = await rc_conn.fetchval(
                        """SELECT task_thread_id FROM task_executions
                            WHERE workshop_thread_id = $1 OR workshop_root_id = $1 OR launch_request_id = $1
                            ORDER BY id DESC LIMIT 1""",
                        bare,
                    )
                    workshop_owner_tid = int(raw_owner_tid) if raw_owner_tid is not None else None
                    has_task_ctx = "task_id" in turn_meta
                    caller_tid: int | None = None
                    if has_task_ctx:
                        raw_tid_val = turn_meta.get("task_id")
                        parsed_tid_val: int | None = None
                        if isinstance(raw_tid_val, int) and not isinstance(raw_tid_val, bool):
                            if 1 <= raw_tid_val <= 9223372036854775807:
                                parsed_tid_val = raw_tid_val
                        elif isinstance(raw_tid_val, str):
                            s_tid = raw_tid_val.strip()
                            if s_tid and len(s_tid) <= 19 and s_tid.isascii() and s_tid.isdigit():
                                iv = int(s_tid)
                                if 1 <= iv <= 9223372036854775807:
                                    parsed_tid_val = iv
                        if parsed_tid_val is not None:
                            t_inf = await task_execution.resolve_task_for_inbox(rc_conn, parsed_tid_val)
                            if t_inf is not None:
                                caller_tid = int(t_inf["task_thread_id"])
                    authorized_for_workshop = workshop_owner_tid is not None and (
                        (has_task_ctx and caller_tid is not None and caller_tid == workshop_owner_tid)
                        or (not has_task_ctx and getattr(who, "kind", "") == "owner")
                    )
                    if authorized_for_workshop:
                        retryable_failed = await task_execution.list_retryable_failed_executions(
                            rc_conn, st.sealer, task_thread_id=workshop_owner_tid
                        )
        try:
            detail = await rpc_call("detail", {"thread_id": bare, "include_diff": False, "max_messages": 6})
        except RuntimeError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "environment_id": ENV_ID,
                "thread_id": bare,
                "retryable_failed_executions": retryable_failed,
            }
        meta = detail.get("meta") or {}
        assistant_msgs = [
            str(m.get("text") or "").strip()
            for m in (detail.get("messages") or [])
            if isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("text") or "").strip()
        ]
        last_reply = assistant_msgs[-1] if assistant_msgs else str(meta.get("latest_message") or "").strip()
        milestone = coordinator_protocol.parse_milestone_report(last_reply) if last_reply else None
        return {"ok": True, "configured": True, "receipt": "received", "environment_id": ENV_ID,
                "thread_id": bare, "status": meta.get("status"), "meta": meta,
                "retryable_failed_executions": retryable_failed,
                **({"milestone": milestone.to_dict(), "milestone_summary": milestone.to_companion_summary()} if milestone is not None else {})}
    return None


task_execution.register_kettu_hooks(
    revoke_queued_start_rpcs_fn=revoke_queued_start_rpcs,
    find_delivery_session_in_snapshot_fn=find_delivery_session_in_snapshot,
)
