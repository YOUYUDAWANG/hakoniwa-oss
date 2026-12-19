"""行动生命周期与核验证据分层（箱庭第四阶段 4A，2026-11-14）。

复用 butler_items.exec / action.verification，不另造任务表。
区分：工具调用成功 ≠ 外部状态已变 ≠ 用户目标达成。
模型自行生成的完成报告不得当作现实证据（evidence_class=tool_ok 不能结案为 done）。
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

VERIFY_PHASES = (
    "request",
    "authorize",
    "execute",
    "pending_verify",
    "verifying",
    "success",
    "fail",
    "unknown",
)

EVIDENCE_CLASSES = ("self_report", "tool_ok", "external_state", "user_goal")

# 核验进行中租约：超时后可重新排队，避免进程重启/断线后永远卡在 verifying
VERIFY_LEASE_MINUTES = 20


def verify_phase(action: dict[str, Any], status: str, execution: dict[str, Any]) -> str:
    """从现有 status/exec 推导统一生命周期阶段（读时计算，兼容旧行）。"""
    ex = execution or {}
    atype = (action or {}).get("type")
    if atype != "dispatch":
        if status in ("open", "later"):
            return "request"
        if status == "accepted":
            return "authorize"
        if status == "running":
            return "execute"
        if status in ("done",):
            return "success"
        if status in ("failed", "rejected"):
            return "fail"
        return "unknown"

    verified = str(ex.get("verified_by") or "")
    state = str(ex.get("state") or "")
    stored = ex.get("verify_phase")

    if verified:
        if state in ("done",):
            if verified == "devloop":
                return "pending_verify"
            return "success"
        if state in ("failed", "cancelled"):
            return "fail"
        return "pending_verify"

    if stored in ("verifying", "pending_verify", "execute", "authorize", "request"):
        if stored == "verifying" and lease_expired(ex):
            return "pending_verify"
        return stored

    if status == "open":
        return "request"
    if status == "running" or state in ("queued", "running", "sent"):
        return "execute"
    if status == "accepted" and state in ("needs_review", "unknown", "ready_for_merge", ""):
        return "pending_verify"
    if status == "accepted" and not state:
        return "pending_verify"
    if status in ("failed",):
        return "fail"
    if status == "done" and not verified:
        return "pending_verify"
    return "unknown"


def lease_expired(execution: dict[str, Any], *, now: datetime | None = None) -> bool:
    ex = execution or {}
    raw = ex.get("verify_started_at") or ""
    if not raw:
        return True
    try:
        started = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return True
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return now - started > timedelta(minutes=VERIFY_LEASE_MINUTES)


def new_attempt_id() -> str:
    return uuid.uuid4().hex[:16]


def infer_evidence_class(
    evidence: str,
    explicit: str | None = None,
    *,
    has_external_proof: bool = False,
) -> str:
    """证据分层标记：优先尊重显式传入；无真实回执且无外部凭据 refs 时如实记为 self_report。"""
    if explicit:
        cls = str(explicit).strip().lower()
        if cls in EVIDENCE_CLASSES:
            return cls
    if not (evidence or "").strip():
        return "tool_ok"
    return "external_state" if has_external_proof else "self_report"


def refuse_done_without_world_evidence(outcome: str, evidence_class: str) -> str | None:
    """兼容钩子：不再靠证据分层正则强拒结案。"""
    del outcome, evidence_class
    return None


def begin_verify_patch(*, attempt_id: str | None = None, inbox_id: int | None = None) -> dict[str, Any]:
    """开始一次核验尝试时写入 exec 的字段（不写 checked_at，避免未完成就挡住重试）。"""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    patch: dict[str, Any] = {
        "verify_phase": "verifying",
        "verify_started_at": now,
        "verify_attempt_id": attempt_id or new_attempt_id(),
    }
    if inbox_id is not None:
        patch["verify_inbox_id"] = inbox_id
    return patch


def clear_verify_lease_patch() -> dict[str, Any]:
    """租约过期或核验结束时清掉进行中标记。"""
    return {
        "verify_phase": "pending_verify",
        "verify_started_at": None,
        "verify_attempt_id": None,
        "verify_inbox_id": None,
    }


def finish_verify_patch(*, phase: str, checked: bool = True) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    patch: dict[str, Any] = {
        "verify_phase": phase,
        "verify_started_at": None,
        "verify_attempt_id": None,
        "verify_inbox_id": None,
    }
    if checked:
        patch["checked_at"] = now
        patch["checked_by"] = patch.get("checked_by") or "butler"
    return patch


# --- 4B：副作用幂等与补偿边界 ---

EFFECT_STATES = ("planned", "submitted", "unknown", "applied", "failed", "compensated")
EFFECT_CLASSES = ("local", "hub_dispatch", "nenrin", "mail", "calendar", "pay", "permission", "delete")
# 高风险：禁止自动重试/自动补偿绕过授权（与愿景、用户 4B 约束一致）
HIGH_RISK_EFFECTS = frozenset({"mail", "pay", "permission", "delete"})
MAX_AUTO_RETRY = 1


def begin_effect_patch(
    *,
    effect_class: str,
    effect_key: str,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    return {
        "effect_class": effect_class if effect_class in EFFECT_CLASSES else "local",
        "effect_key": str(effect_key or "")[:160],
        "effect_state": "submitted",
        "attempt_id": attempt_id or new_attempt_id(),
        "effect_submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def mark_effect_unknown_patch(reason: str) -> dict[str, Any]:
    return {
        "effect_state": "unknown",
        "effect_unknown_reason": str(reason or "")[:300],
        "verify_phase": "pending_verify",
    }


def mark_effect_applied_patch(receipt_id: str | None = None) -> dict[str, Any]:
    patch: dict[str, Any] = {"effect_state": "applied"}
    if receipt_id is not None:
        patch["receipt_id"] = str(receipt_id)[:160]
    return patch


def mark_effect_failed_patch(reason: str = "") -> dict[str, Any]:
    return {
        "effect_state": "failed",
        "effect_fail_reason": str(reason or "")[:300],
    }


def is_high_risk_effect(effect_class: str | None) -> bool:
    return str(effect_class or "") in HIGH_RISK_EFFECTS


def can_auto_retry(execution: dict[str, Any]) -> tuple[bool, str]:
    """是否允许程序自动再派/再试一次。高风险与未知态默认否。"""
    ex = execution or {}
    if is_high_risk_effect(ex.get("effect_class")):
        return False, "高风险动作不可自动重试或自动补偿，须本人授权"
    state = str(ex.get("effect_state") or "")
    if state == "unknown":
        return False, "结果未知：先核对真实状态，不可盲目重做"
    if state == "submitted":
        return False, "已提交未确认：先查外部状态，不可换新幂等键重发"
    if state in ("applied", "compensated"):
        return False, f"副作用已终态（{state}），禁止重复自动重试"
    tries = int(ex.get("auto_retry_count") or 0)
    if tries >= MAX_AUTO_RETRY:
        return False, f"已自动重试 {tries} 次，停止以免循环"
    return True, ""


def report_receipt_key(event_id: str, hand: str, mode: str, text: str) -> str:
    import hashlib

    digest = hashlib.sha1(f"{event_id}|{hand}|{mode}|{(text or '')[:800]}".encode()).hexdigest()[:20]
    return f"rr:{digest}"


def already_has_receipt(execution: dict[str, Any], receipt_key: str) -> bool:
    keys = (execution or {}).get("report_receipts") or []
    return isinstance(keys, list) and receipt_key in keys


def append_receipt_patch(execution: dict[str, Any], receipt_key: str) -> dict[str, Any]:
    keys = list((execution or {}).get("report_receipts") or [])
    if receipt_key not in keys:
        keys.append(receipt_key)
    return {"report_receipts": keys[-40:], "last_report_receipt": receipt_key}
