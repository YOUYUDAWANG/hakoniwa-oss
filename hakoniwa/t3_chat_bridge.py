"""箱庭 · 对话与 T3 工坊总控台桥接模块（选择卡直写、在盯事务任务条、截图转存与回传兜底）。"""

from __future__ import annotations

import asyncio
import base64
from contextlib import nullcontext
from dataclasses import dataclass
import hashlib
import io
import json
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.responses import Response

from . import blobstore, chat_interact, http_core, nijika_bridge, persona_runtime, status as hk_status, streams, workshop_kettu, workshop_review, workshop_state
from .workshop_rules import (
    WorkshopError,
    WorkshopRequestChanged,
    WorkshopUncertainDeliveryError,
)
from .workshop_envelopes import (
    _LEGACY_TAIL_ARRIVAL_RE,
    _MERGED_ENVELOPE_HARD_BUDGET,
    _SELF_CLAIM_EXPLICIT_FAIL_RE,
    _SELF_CLAIM_GLOBAL_FAIL_RE,
    _SELF_CLAIM_NEG_RE,
    _SELF_CLAIM_POS_RE,
    _classify_completion_verification,
    _escape_envelope_inline,
    _has_affirmative_self_claim,
    _render_merged_watch_section,
    _requires_qa_gate,
    _safe_inline_arrival,
    _wrap_untrusted_cdata,
    merge_t3_watch_envelopes,
    render_t3_watch_envelope,
)

log = logging.getLogger("hakoniwa.t3_chat_bridge")

_T3_WIDGET_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_VALID_APPROVAL_DECISIONS = frozenset({"accept", "acceptForSession", "acceptAlways", "decline", "cancel"})
_APPROVAL_LABEL_DEFAULTS = {
    "accept": ("同意继续", "primary"),
    "acceptForSession": ("本次会话均同意", "default"),
    "acceptAlways": ("始终同意", "default"),
    "decline": ("先拒绝", "danger"),
    "cancel": ("取消本次操作", "danger"),
}
_T3_CHAT_IMAGE_MAX_BYTES = 8 * 1024 * 1024

# ---------- 洁净室 INV-1 + INV-2：纯函数不确定投递五态机（零 I/O、零时钟） ----------

WIDGET_DELIVERY_STATES: tuple[str, ...] = ("open", "dispatching", "accepted", "failed", "unknown")
WIDGET_DELIVERY_EVENTS: tuple[str, ...] = (
    "submit",
    "remote_accepted",
    "rejected_before_admission",
    "uncertain_delivery",
    "stale_timeout",
    "reconcile_still_pending",
    "reconcile_echo_found",
    "reconcile_unconfirmed",
    "retry",
)

_DELIVERY_STATE_ALIASES: dict[str, str] = {
    "open": "open",
    "submitting": "dispatching",
    "dispatching": "dispatching",
    "answered": "accepted",
    "accepted": "accepted",
    "failed": "failed",
    "unknown": "unknown",
}


class WidgetDeliveryProtocolError(ValueError):
    """非法的五态投递状态迁移（INV-1 显式拒绝未定义组合，绝不静默吞并）。"""


@dataclass(frozen=True)
class WidgetDeliveryStep:
    prev_state: str
    event: str
    next_state: str
    effects: tuple[str, ...]


_WIDGET_DELIVERY_TRANSITIONS: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {
    ("open", "submit"): ("dispatching", ("claim_dispatching",)),
    ("dispatching", "remote_accepted"): ("accepted", ("persist_accepted",)),
    ("dispatching", "rejected_before_admission"): ("failed", ("persist_failed",)),
    ("dispatching", "uncertain_delivery"): ("unknown", ("persist_unknown",)),
    ("dispatching", "stale_timeout"): ("unknown", ("persist_unknown",)),
    ("failed", "retry"): ("open", ("release_to_open",)),
    ("failed", "submit"): ("dispatching", ("claim_dispatching",)),
    ("unknown", "reconcile_still_pending"): ("open", ("release_to_open",)),
    ("unknown", "reconcile_echo_found"): ("accepted", ("persist_accepted",)),
    ("unknown", "reconcile_unconfirmed"): ("unknown", ("keep_unknown",)),
}


def normalize_widget_delivery_state(raw_state: str | None) -> str:
    """将持久化/UI 卡片状态规范映射到五态机词汇；未知或非投递态原样返回以便调用方拦截。"""
    key = str(raw_state or "open").strip().lower()
    return _DELIVERY_STATE_ALIASES.get(key, key)


def step_widget_delivery(state: str, event: str) -> WidgetDeliveryStep:
    """纯函数五态投递迁移（open | dispatching | accepted | failed | unknown）。

    硬不变量：
    - `dispatching` 遇 `uncertain_delivery` 或 `stale_timeout` 必落入 `unknown`，绝不转 `dismissed` 或静默重放；
    - `unknown` 禁止直接 `submit` / `retry`，必须先经原生对账（`reconcile_still_pending` -> `open` 或 `reconcile_echo_found` -> `accepted`）；
    - `accepted` 为终态不可再迁移；任何未定义 `(state, event)` 必抛 `WidgetDeliveryProtocolError`。
    """
    norm_state = normalize_widget_delivery_state(state)
    norm_event = str(event or "").strip().lower()
    if norm_state not in WIDGET_DELIVERY_STATES:
        raise WidgetDeliveryProtocolError(f"非法投递状态：{state!r}")
    if norm_event not in WIDGET_DELIVERY_EVENTS:
        raise WidgetDeliveryProtocolError(f"非法投递事件：{event!r}")
    hit = _WIDGET_DELIVERY_TRANSITIONS.get((norm_state, norm_event))
    if hit is None:
        raise WidgetDeliveryProtocolError(f"禁止从状态 {norm_state!r} 执行事件 {norm_event!r}")
    next_state, effects = hit
    return WidgetDeliveryStep(prev_state=norm_state, event=norm_event, next_state=next_state, effects=effects)


def is_t3_approval_target(t3_target: dict[str, Any] | None) -> bool:
    """单一真源安全审批判定：委托 workshop_state.is_approval_request，覆盖 approval/permission/command/file_change/plan 及 decisions。"""
    if not isinstance(t3_target, dict):
        return False
    return workshop_state.is_approval_request(t3_target, has_actionable_plan=bool(t3_target.get("has_actionable_plan")))


@dataclass(frozen=True)
class WorkshopTarget:
    env_id: str
    label: str


_RECONCILE_CARDS_FN: Any = None
_CLEAR_DIGEST_CACHE_FN: Any = None
_POST_FROM_HER_FN: Any = None
_TARGET_RESOLVER_FN: Any = None
_DETAIL_FETCHER_FN: Any = None
_RESPOND_DISPATCHER_FN: Any = None
_ATTACHMENT_FETCHER_FN: Any = None


def bind_workspace_callbacks(
    *, reconcile_cards: Any = None, clear_digest_cache: Any = None, post_from_her: Any = None,
    target_resolver: Any = None, detail_fetcher: Any = None, respond_dispatcher: Any = None,
    attachment_fetcher: Any = None,
) -> None:
    global _RECONCILE_CARDS_FN, _CLEAR_DIGEST_CACHE_FN, _POST_FROM_HER_FN
    global _TARGET_RESOLVER_FN, _DETAIL_FETCHER_FN, _RESPOND_DISPATCHER_FN, _ATTACHMENT_FETCHER_FN
    if reconcile_cards is not None: _RECONCILE_CARDS_FN = reconcile_cards
    if clear_digest_cache is not None: _CLEAR_DIGEST_CACHE_FN = clear_digest_cache
    if post_from_her is not None: _POST_FROM_HER_FN = post_from_her
    if target_resolver is not None: _TARGET_RESOLVER_FN = target_resolver
    if detail_fetcher is not None: _DETAIL_FETCHER_FN = detail_fetcher
    if respond_dispatcher is not None: _RESPOND_DISPATCHER_FN = respond_dispatcher
    if attachment_fetcher is not None: _ATTACHMENT_FETCHER_FN = attachment_fetcher


async def resolve_workshop_target(st: Any, thread_ref: str, *, environment: str = "") -> tuple[WorkshopTarget, str]:
    if callable(_TARGET_RESOLVER_FN):
        return await _TARGET_RESOLVER_FN(st, thread_ref, environment=environment)
    if workshop_kettu.is_target(st, thread_ref, environment):
        return WorkshopTarget(workshop_kettu.ENV_ID, workshop_kettu.ENV_LABEL), workshop_kettu.bare_id(thread_ref)
    raise WorkshopError("旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话")


async def fetch_workshop_detail(ep: Any, thread_id: str, *, include_diff: bool = False, max_messages: int = 12) -> dict[str, Any]:
    if callable(_DETAIL_FETCHER_FN):
        return await _DETAIL_FETCHER_FN(ep, thread_id, include_diff=include_diff, max_messages=max_messages)
    if (getattr(ep, "env_id", None) or (ep if isinstance(ep, str) else "")) == workshop_kettu.ENV_ID:
        try:
            return await workshop_kettu.read_detail(thread_id, include_diff=include_diff, max_messages=max_messages)
        except RuntimeError as exc:
            raise WorkshopError(str(exc)) from exc
    raise WorkshopError("旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话")


async def dispatch_workshop_respond(
    ep: Any, thread_id: str, *, request_id: str = "", decision: str = "",
    answers: dict[str, Any] | None = None, feedback: str = "", command_id: str = "", request_version: str | None = None,
) -> dict[str, Any]:
    if callable(_RESPOND_DISPATCHER_FN):
        return await _RESPOND_DISPATCHER_FN(
            ep, thread_id, request_id=request_id, decision=decision,
            answers=answers, feedback=feedback, command_id=command_id, request_version=request_version,
        )
    if (getattr(ep, "env_id", None) or (ep if isinstance(ep, str) else "")) == workshop_kettu.ENV_ID:
        try:
            out = await workshop_kettu.rpc_call("respond", {
                "thread_id": thread_id, "request_id": request_id, "decision": decision,
                "answers": answers, "feedback": feedback, "command_id": command_id, "request_version": request_version,
            })
        except workshop_kettu.RpcUncertainError as exc:
            raise WorkshopUncertainDeliveryError(str(exc), expected_answers=answers) from exc
        except workshop_kettu.RpcRejectedError as exc:
            msg = str(exc)
            if "权限请求已变化" in msg or "已不存在或已处理" in msg:
                raise WorkshopRequestChanged(msg) from exc
            raise WorkshopError(msg) from exc
        except RuntimeError as exc:
            raise WorkshopError(str(exc)) from exc
        if not isinstance(out, dict) or out.get("ok") is not True or out.get("answered") is not True:
            err_msg = str(out.get("error") or "Kettu 未确认接受权限响应") if isinstance(out, dict) else "Kettu 返回无效权限响应"
            raise WorkshopError(err_msg)
        return out
    raise WorkshopError("旧 T3 传输层已退役，请改用 Mac Studio Kettu 会话")


def bind_post_from_her(fn: Any) -> None:
    bind_workspace_callbacks(post_from_her=fn)


def _t3_widget_lock(mid: int, wid: str) -> asyncio.Lock:
    key = (int(mid), str(wid))
    if len(_T3_WIDGET_LOCKS) > 256:
        # 仅惰性回收未持锁条目，严禁 .clear() 驱逐在持锁造成并发穿透
        for k in [k for k, existing in _T3_WIDGET_LOCKS.items() if k != key and not existing.locked()]:
            _T3_WIDGET_LOCKS.pop(k, None)
    lk = _T3_WIDGET_LOCKS.get(key)
    if lk is None:
        lk = asyncio.Lock()
        _T3_WIDGET_LOCKS[key] = lk
    return lk


def _extract_req_options(raw_q: dict[str, Any], fallback_req: dict[str, Any] | None = None) -> list[dict[str, str]]:
    items = raw_q.get("option_items") or (fallback_req or {}).get("option_items")
    if items:
        return [dict(item) for item in items if isinstance(item, dict)]
    opts = raw_q.get("options") or (fallback_req or {}).get("options") or []
    return [{"label": str(o), "value": str(o)} for o in opts if str(o).strip()]


def needs_full_question(req: dict[str, Any]) -> bool:
    """A compact chat/desk preview must never synthesize a different option or omit a question."""
    qs = req.get("questions") or []
    if len(qs) > 6:
        return True
    for q in qs or [req]:
        if q.get("requires_full_form") or len(str(q.get("question") or "")) > 180 or (q.get("min_selections") or 0) > 1:
            return True
        opts = _extract_req_options(q, req if len(qs) == 1 else None)
        if len(opts) > 8 or (not opts and q.get("allow_custom_answer") is False):
            return True
        labels, values = set(), set()
        for opt in opts:
            label = " ".join(str(opt.get("label") or "").split())
            value = opt.get("value", label)
            if (not label or len(label) > 48 or label in labels or opt.get("preview") or len(opt.get("description") or "") > 120
                    or not isinstance(value, str) or not value.strip() or value != value.strip()
                    or len(value) > 160 or "\n" in value or "\r" in value or value in values):
                return True
            labels.add(label)
            values.add(value)
    return False


def build_t3_chat_widget(
    *,
    env_id: str,
    env_label: str,
    thread_id: str,
    project: str,
    title: str,
    request: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """将 T3 会话的 pending_request 转为对话内原生可点击选择卡（强制精确 request_id 绑定，审批禁自定义误放行）。"""
    req = request if isinstance(request, dict) else {}
    req_id = str(req.get("request_id") or "").strip()
    if not req_id or req.get("user_only") is True:
        return None
    cap_type = str(req.get("response_capability") or "").strip().lower()
    if cap_type in ("none", "unsupported", "user_only", "readonly"):
        return None

    pr_kind = str(req.get("kind") or "question").strip().lower()
    pr_prompt = str(req.get("prompt") or req.get("title") or "").strip()
    raw_qs = [q for q in (req.get("questions") or []) if isinstance(q, dict) and str(q.get("question") or "").strip()]
    if not pr_prompt and raw_qs:
        pr_prompt = str(raw_qs[0].get("question") or "").strip()
    if not pr_prompt:
        return None

    clean_proj = workshop_state.canon_project(project or "随手对话")
    clean_title = (title or "").strip()[:22]
    tag = f"【{clean_proj} · {clean_title}】" if clean_title else f"【{clean_proj}】"
    help_txt = str(req.get("detail") or "").strip()[:220]
    cid = f"t3w_{hashlib.sha1(f'{env_id}:{thread_id}:{req_id}'.encode('utf-8')).hexdigest()[:12]}"
    is_approval = workshop_state.is_approval_request(req)
    allowed_decisions: list[str] = []
    qid_map: dict[str, str] = {}

    try:
        if is_approval:
            raw_decs = req.get("decisions") if isinstance(req.get("decisions"), list) else []
            dec_opts: list[dict[str, str]] = []
            for d in raw_decs[:5]:
                if isinstance(d, dict):
                    dv = str(d.get("decision") or "").strip()
                    if dv in _VALID_APPROVAL_DECISIONS and dv not in allowed_decisions:
                        def_lbl, def_st = _APPROVAL_LABEL_DEFAULTS.get(dv, (dv, "default"))
                        dec_opts.append({"label": str(d.get("label") or def_lbl)[:48], "value": dv, "style": def_st})
                        allowed_decisions.append(dv)
            if not dec_opts:
                dec_opts = [
                    {"label": "同意继续", "value": "accept", "style": "primary"},
                    {"label": "先拒绝", "value": "decline", "style": "danger"},
                ]
                allowed_decisions = ["accept", "decline"]
            card = chat_interact.build_widget_card(
                prompt=f"{tag}{pr_prompt}"[:200],
                options=dec_opts,
                presentation="inline",
                card_id=cid,
                help_text=help_txt,
                allow_custom=False,
                dismiss_on_move_on=False,
            )
        elif needs_full_question(req):
            return None
        elif len(raw_qs) >= 2:
            norm_qs: list[dict[str, Any]] = []
            for idx, q in enumerate(raw_qs):
                up_qid = str(q.get("id") or f"q{idx + 1}")
                q_opts = _extract_req_options(q)
                q_entry: dict[str, Any] = {
                    "id": up_qid,
                    "prompt": str(q.get("question") or "")[:180],
                    "options": q_opts or [{"label": "按你建议的办", "value": "按你建议的办", "style": "primary"}],
                    "multi": bool(q.get("multi_select")),
                    "allow_custom": q.get("allow_custom_answer") is not False,
                }
                if q.get("required") is False:
                    q_entry["required"] = False
                norm_qs.append(q_entry)
            card = chat_interact.build_widget_card(
                prompt=f"{tag}{pr_prompt}"[:200],
                questions=norm_qs,
                presentation="modal",
                card_id=cid,
                help_text=help_txt,
                allow_custom=True,
                dismiss_on_move_on=False,
            )
            for idx, built_q in enumerate(card.get("questions") or []):
                if idx < len(raw_qs):
                    qid_map[str(built_q.get("id") or f"q{idx + 1}")] = str(raw_qs[idx].get("id") or f"q{idx + 1}")
        else:
            q0 = raw_qs[0] if raw_qs else {}
            clean_opts = _extract_req_options(q0, fallback_req=req)
            pr_prompt = str(q0.get("question") or pr_prompt)
            if len(tag + pr_prompt) > 200:
                return None
            if q0.get("id"):
                qid_map["q0"] = str(q0["id"])
            card = chat_interact.build_widget_card(
                prompt=f"{tag}{pr_prompt}"[:200],
                options=clean_opts or [{"label": "按你建议的继续", "value": "按你建议的继续", "style": "primary"}],
                multi=bool(q0.get("multi_select")),
                presentation="inline",
                card_id=cid,
                help_text=help_txt,
                allow_custom=q0.get("allow_custom_answer") is not False,
                dismiss_on_move_on=False,
            )
            if q0.get("required") is False:
                card["required"] = False
    except Exception:  # noqa: BLE001
        return None

    card["t3_target"] = {
        "env_id": env_id,
        "env_label": env_label,
        "thread_id": thread_id,
        "request_id": req_id,
        **({"request_version": req["request_version"]} if req.get("request_version") else {}),
        "kind": pr_kind,
        "is_approval": is_approval,
        "project": clean_proj,
        "title": (title or "").strip()[:80],
        "question_ids": [str(q.get("id") or "") for q in raw_qs if str(q.get("id") or "")],
        **({"question_id_map": qid_map} if qid_map else {}),
        **({"allowed_decisions": allowed_decisions} if allowed_decisions else {}),
    }
    return card


_T3_SUBMITTING_STALE_SEC = 60


def _norm_echo_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip())


def _norm_answer_seq(val: Any) -> tuple[str, ...]:
    if isinstance(val, list):
        return tuple(_norm_echo_text(str(x)) for x in val if _norm_echo_text(str(x)))
    s = _norm_echo_text(str(val)) if val is not None else ""
    return (s,) if s else ()


def _answers_match_echo(expected_answers: dict[str, Any], rec_ans: dict[str, Any]) -> bool:
    if not expected_answers or not rec_ans:
        return False
    for qk, qv in expected_answers.items():
        want_seq = _norm_answer_seq(qv)
        has_key = qk in rec_ans and rec_ans.get(qk) is not None
        got_seq = _norm_answer_seq(rec_ans.get(qk)) if has_key else None
        has_other = f"{qk}_other" in rec_ans and rec_ans.get(f"{qk}_other") is not None
        other_seq = _norm_answer_seq(rec_ans.get(f"{qk}_other")) if has_other else None
        if not want_seq:
            if not (has_key and got_seq == ()):
                return False
            continue
        if got_seq != want_seq and not (len(want_seq) == 1 and other_seq == want_seq):
            return False
    return True


async def reconcile_t3_message_echo(
    ep: Any,
    thread_id: str,
    *,
    client_msg_id: str = "",
    expected_text: str = "",
    request_version: str | None = None,
    request_id: str = "",
    expected_decision: str = "",
    expected_answers: dict[str, Any] | None = None,
    detail: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """原生消息/响应回声对账（INV-2）：

    返回 `(event, detail)`：
    - `reconcile_still_pending`：原 `request_id` 仍在远端 `pending_requests`，确认尚未生效；
    - `reconcile_echo_found`：查到同 `client_msg_id` 或与本次 `decision`/`answers`/正文一致的回声，确认远端已受理；
    - `reconcile_unconfirmed`：远端不可达、仅见裸 `resolved_request_ids` 无一致回声或决定相反，必须维持 `unknown`。
    """
    live = detail
    if live is None:
        try:
            live = await fetch_workshop_detail(ep, thread_id, include_diff=False, max_messages=12)
        except Exception:  # noqa: BLE001 — 对账失败绝不猜测，维持 unknown
            return "reconcile_unconfirmed", None
    if not isinstance(live, dict) or not live.get("meta"):
        return "reconcile_unconfirmed", live if isinstance(live, dict) else None

    rid = str(request_id or "").strip()
    cid = str(client_msg_id or "").strip()
    want_txt = _norm_echo_text(expected_text)
    exp_dec = str(expected_decision or "").strip()
    exp_ans = expected_answers if isinstance(expected_answers, dict) and (request_version or expected_answers) else None

    if rid:
        still_pending = any(
            str(pr.get("request_id") or "").strip() == rid
            for pr in (live.get("pending_requests") or [])
            if isinstance(pr, dict)
        )
        if still_pending:
            if request_version:
                versions = [pr.get("request_version") for pr in live["pending_requests"] if pr.get("request_id") == rid]
                if versions != [request_version] or rid in (live.get("resolved_request_ids") or []):
                    return "reconcile_unconfirmed", live
            return "reconcile_still_pending", live
        has_resolved_projection = "resolved_request_ids" in live or "resolved_requests" in live
        resolved_rids = {str(x).strip() for x in (live.get("resolved_request_ids") or []) if str(x).strip()}
        res_reqs = live.get("resolved_requests") if isinstance(live.get("resolved_requests"), dict) else {}
        if rid in resolved_rids:
            rec_info = res_reqs.get(rid) if isinstance(res_reqs.get(rid), dict) else {}
            rec_cid = str(rec_info.get("command_id") or "").strip()
            rec_dec = str(rec_info.get("decision") or "").strip()
            rec_ans = rec_info.get("answers") if isinstance(rec_info.get("answers"), dict) else {}
            # A later question can reuse both the id and the same answer.
            if request_version and (not cid or cid != rec_cid):
                return "reconcile_unconfirmed", live
            if cid and rec_cid:
                if rec_cid != cid:
                    return "reconcile_unconfirmed", live
                if exp_dec and rec_dec != exp_dec:
                    return "reconcile_unconfirmed", live
                if exp_ans is not None:
                    # Wire enum values may differ by a single space. Only legacy echoes are lossy.
                    same = exp_ans == rec_info.get("answers") if request_version else _answers_match_echo(exp_ans, rec_ans)
                    if not same:
                        return "reconcile_unconfirmed", live
                return "reconcile_echo_found", live
            if exp_dec:
                if rec_dec:
                    return ("reconcile_echo_found", live) if rec_dec == exp_dec else ("reconcile_unconfirmed", live)
                return "reconcile_unconfirmed", live
            if exp_ans is not None:
                if rec_ans:
                    return ("reconcile_echo_found", live) if _answers_match_echo(exp_ans, rec_ans) else ("reconcile_unconfirmed", live)
                return "reconcile_unconfirmed", live
            if rec_dec and want_txt:
                return ("reconcile_echo_found", live) if _norm_echo_text(rec_dec) == want_txt else ("reconcile_unconfirmed", live)
            if rec_ans and want_txt:
                seq_vals = [item for v in rec_ans.values() for item in _norm_answer_seq(v)]
                if (len(seq_vals) == 1 and seq_vals[0] == want_txt) or (seq_vals and _norm_echo_text(" ".join(seq_vals)) == want_txt):
                    return "reconcile_echo_found", live
                return "reconcile_unconfirmed", live
            return "reconcile_unconfirmed", live
        if request_version or has_resolved_projection or exp_dec or not cid:
            return "reconcile_unconfirmed", live

    msgs = [m for m in (live.get("messages") or []) if isinstance(m, dict)]
    queued = [q for q in (live.get("queued_messages") or []) if isinstance(q, dict)]
    acts = [a for a in (live.get("activities") or []) if isinstance(a, dict)]
    run_umids = {str(x).strip() for x in (live.get("run_user_message_ids") or []) if str(x).strip()}

    # 1) 强证据：远端消息/排队项/运行记录/活动精确回显同一 client_msg_id
    if cid:
        if cid in run_umids:
            return "reconcile_echo_found", live
        if any(str(m.get("id") or "").strip() == cid for m in msgs):
            return "reconcile_echo_found", live
        if any(str(q.get("message_id") or q.get("id") or "").strip() == cid for q in queued):
            return "reconcile_echo_found", live
        if any(str(a.get("id") or "").strip() == cid for a in acts):
            return "reconcile_echo_found", live

    # 2) 内容回声（仅限无 request_id 的续派消息；带 request_id 的问答/审批严禁靠旧消息或排队正文模糊结案）
    if want_txt and not exp_dec and not rid:
        recent_user_msgs = [m for m in msgs[-6:] if str(m.get("role") or "").lower() in ("user", "")]
        if recent_user_msgs and _norm_echo_text(str(recent_user_msgs[-1].get("text") or "")) == want_txt:
            return "reconcile_echo_found", live
        if any(_norm_echo_text(str(q.get("text") or "")) == want_txt for q in queued[-4:]):
            return "reconcile_echo_found", live

    return "reconcile_unconfirmed", live


async def reconcile_t3_after_uncertain(
    ep: Any,
    thread_id: str,
    *,
    client_msg_id: str = "",
    expected_text: str = "",
    request_version: str | None = None,
    request_id: str = "",
    expected_decision: str = "",
    expected_answers: dict[str, Any] | None = None,
    delays: tuple[float, ...] = (0.0, 0.45, 1.1),
    sleep_fn: Any = asyncio.sleep,
) -> tuple[str, dict[str, Any] | None]:
    """G5.2-2 只读短退避对账：抗 0.5～1s 网络瞬断尾波，全程 0 次写命令重放。"""
    last_ev, last_detail = "reconcile_unconfirmed", None
    for idx, d in enumerate(delays):
        if idx > 0 and d > 0:
            await sleep_fn(d)
        ev, det = await reconcile_t3_message_echo(
            ep,
            thread_id,
            client_msg_id=client_msg_id,
            expected_text=expected_text,
            request_version=request_version,
            request_id=request_id,
            expected_decision=expected_decision,
            expected_answers=expected_answers,
        )
        last_ev, last_detail = ev, det
        if ev != "reconcile_unconfirmed":
            return ev, det
    return last_ev, last_detail


async def refresh_t3_widgets(conn: Any, messages: list[dict[str, Any]], sealer: Any = None) -> None:
    """刷新聊天消息里的 T3 选择卡：
    - 已不在等待原 request_id 的 open 卡置 dismissed；
    - 已点「先聊聊」(discussed) 的卡根据原 request_id 是否仍在等待动态标记 reopenable；
    - 超时 dispatching/submitting 在行锁事务内落库为 unknown（当轮绝不用刚生成的 unknown_at 误对账）；
    - unknown 卡仅在 t3_threads.synced_at > unknown_at 且原 request_id 明确仍在 waiting 时行锁回退为 open，无回声证据绝不被动写成 answered。
    """
    tracked_widgets: list[tuple[dict[str, Any], dict[str, Any]]] = []
    db_mutations: dict[int, dict[str, tuple[str, str]]] = {}
    tids: set[str] = set()
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat(timespec="seconds")
    eff_sealer = sealer if sealer is not None else getattr(http_core.state, "sealer", None)
    can_persist = conn is not None and eff_sealer is not None and getattr(eff_sealer, "ready", False)

    for m in messages:
        mid_val = m.get("id")
        has_mid = isinstance(mid_val, int) and not isinstance(mid_val, bool)
        for p in m.get("parts") or []:
            if not (isinstance(p, dict) and p.get("type") == "widget" and isinstance(p.get("t3_target"), dict) and p["t3_target"].get("thread_id")):
                continue
            st_val = str(p.get("state") or "open")
            wid_s = str(p.get("id") or "")
            if st_val in ("submitting", "dispatching"):
                sub_dt = workshop_state._parse_dt(p.get("submitting_at"))
                if sub_dt is not None and (now_utc - sub_dt).total_seconds() >= _T3_SUBMITTING_STALE_SEC:
                    step = step_widget_delivery("dispatching", "stale_timeout")
                    if has_mid and can_persist and wid_s:
                        db_mutations.setdefault(int(mid_val), {})[wid_s] = ("stale_to_unknown", now_iso)
                    else:
                        p["state"] = step.next_state
                        p["delivery_state"] = step.next_state
                        p.setdefault("unknown_at", now_iso)
                continue
            if st_val in ("open", "unknown") or (st_val == "dismissed" and p.get("discussed")):
                tracked_widgets.append((m, p))
                tids.add(str(p["t3_target"]["thread_id"]))

    live_map: dict[tuple[str, str], Any] = {}
    if tracked_widgets:
        try:
            if await workshop_state._has_projection_table(conn):
                rows = await conn.fetch(
                    "SELECT environment_id, thread_id, status, settled, archived, pending_request_sealed, synced_at FROM t3_threads WHERE thread_id = ANY($1::text[])",
                    sorted(tids),
                )
                live_map = {(str(r["environment_id"]), str(r["thread_id"])): r for r in rows}
        except Exception:  # noqa: BLE001
            live_map = {}

    for msg_obj, wp in tracked_widgets:
        t3_t = wp["t3_target"]
        st_val = str(wp.get("state") or "open")
        card_rid = str(t3_t.get("request_id") or "").strip()
        env_id_s = str(t3_t.get("env_id") or "")
        tid_s = str(t3_t.get("thread_id") or "")
        r = live_map.get((env_id_s, tid_s))
        if not card_rid:
            if st_val == "open":
                wp["state"] = "dismissed"
            elif st_val == "dismissed" and wp.get("discussed"):
                wp["reopenable"] = False
            continue
        if r is None:
            continue
        live_rid = ""
        raw_pr = workshop_state._open(eff_sealer, r["pending_request_sealed"])
        if raw_pr:
            try:
                live_rid = str((json.loads(raw_pr) or {}).get("request_id") or "").strip()
            except ValueError:
                live_rid = ""
        still_same_waiting = (
            str(r["status"] or "") == "waiting"
            and not bool(r["settled"])
            and not bool(r["archived"])
            and (not live_rid or live_rid == card_rid)
        )
        if st_val == "open":
            if not still_same_waiting:
                wp["state"] = "dismissed"
        elif st_val == "dismissed" and wp.get("discussed"):
            wp["reopenable"] = bool(still_same_waiting)
        elif st_val == "unknown":
            env_h = workshop_state.get_env_health().get(env_id_s)
            if env_h is not None and env_h.get("reachable") is False:
                continue
            unk_dt = workshop_state._parse_dt(wp.get("unknown_at"))
            sync_dt = workshop_state._parse_dt(r["synced_at"])
            if unk_dt is None or sync_dt is None or sync_dt <= unk_dt:
                continue
            # F1 铁律：无回声证据绝不在被动刷新里将 unknown 标为 answered；仅确认原 request_id 仍在 waiting 时安全解锁为 open
            if still_same_waiting and live_rid == card_rid:
                mid_v = msg_obj.get("id")
                wid_s = str(wp.get("id") or "")
                if isinstance(mid_v, int) and not isinstance(mid_v, bool) and can_persist and wid_s:
                    db_mutations.setdefault(int(mid_v), {})[wid_s] = ("unknown_to_open", f"{env_id_s}\x1f{tid_s}\x1f{card_rid}")
                else:
                    step_r = step_widget_delivery("unknown", "reconcile_still_pending")
                    wp["state"] = step_r.next_state
                    for k_rm in ("delivery_state", "unknown_at", "delivery_detail", "submitting_at"):
                        wp.pop(k_rm, None)

    if db_mutations and can_persist:
        assert eff_sealer is not None
        committed_cards: dict[tuple[int, str], dict[str, Any]] = {}
        try:
            # 始终走 conn.transaction()：外层已有事务时自动开 SAVEPOINT，失败回滚不污染外层事务
            async with conn.transaction():
                for mid_int in sorted(db_mutations):
                    locked = await conn.fetchrow("SELECT parts FROM chat_messages WHERE id = $1 FOR UPDATE", mid_int)
                    if locked is None or not locked["parts"]:
                        continue
                    l_pts = json.loads(eff_sealer.open(locked["parts"]))
                    if not isinstance(l_pts, list):
                        continue
                    mut_map = db_mutations[mid_int]
                    changed = False
                    new_l_pts: list[Any] = []
                    for lp in l_pts:
                        wid_lp = str(lp.get("id") or "") if (isinstance(lp, dict) and lp.get("type") == "widget") else ""
                        if wid_lp and wid_lp in mut_map:
                            act_kind, act_ts = mut_map[wid_lp]
                            db_st = str(lp.get("state") or "open")
                            if act_kind == "stale_to_unknown" and db_st in ("submitting", "dispatching"):
                                step_s = step_widget_delivery("dispatching", "stale_timeout")
                                updated_lp = {k: v for k, v in lp.items() if k != "submitting_at"}
                                updated_lp["state"] = step_s.next_state
                                updated_lp["delivery_state"] = step_s.next_state
                                updated_lp.setdefault("unknown_at", act_ts)
                                new_l_pts.append(updated_lp)
                                committed_cards[(mid_int, wid_lp)] = updated_lp
                                changed = True
                            elif act_kind == "unknown_to_open" and db_st == "unknown":
                                env_re, tid_re, rid_re = (act_ts.split("\x1f", 2) + ["", "", ""])[:3]
                                th_locked = await conn.fetchrow(
                                    "SELECT status, settled, archived, pending_request_sealed, synced_at FROM t3_threads WHERE environment_id = $1 AND thread_id = $2 FOR SHARE",
                                    env_re, tid_re,
                                )
                                lp_unk_dt = workshop_state._parse_dt(lp.get("unknown_at"))
                                th_sync_dt = workshop_state._parse_dt(th_locked["synced_at"]) if th_locked is not None else None
                                th_pr_raw = workshop_state._open(eff_sealer, th_locked["pending_request_sealed"]) if th_locked is not None else ""
                                try:
                                    th_live_rid = str((json.loads(th_pr_raw) or {}).get("request_id") or "").strip() if th_pr_raw else ""
                                except ValueError:
                                    th_live_rid = ""
                                still_valid_in_tx = (
                                    th_locked is not None
                                    and str(th_locked["status"] or "") == "waiting"
                                    and not bool(th_locked["settled"])
                                    and not bool(th_locked["archived"])
                                    and bool(rid_re)
                                    and th_live_rid == rid_re
                                    and lp_unk_dt is not None
                                    and th_sync_dt is not None
                                    and th_sync_dt > lp_unk_dt
                                )
                                if still_valid_in_tx:
                                    step_o = step_widget_delivery("unknown", "reconcile_still_pending")
                                    updated_lp = {
                                        k: v
                                        for k, v in lp.items()
                                        if k not in ("delivery_state", "unknown_at", "delivery_detail", "submitting_at")
                                    }
                                    updated_lp["state"] = step_o.next_state
                                    new_l_pts.append(updated_lp)
                                    committed_cards[(mid_int, wid_lp)] = updated_lp
                                    changed = True
                                else:
                                    new_l_pts.append(lp)
                                    committed_cards[(mid_int, wid_lp)] = lp
                            else:
                                new_l_pts.append(lp)
                                committed_cards[(mid_int, wid_lp)] = lp
                        else:
                            new_l_pts.append(lp)
                    if changed:
                        await conn.execute(
                            "UPDATE chat_messages SET parts = $2 WHERE id = $1",
                            mid_int,
                            eff_sealer.seal(json.dumps(new_l_pts, ensure_ascii=False)),
                        )
        except Exception:  # noqa: BLE001
            log.warning("refresh_t3_widgets transactional persist failed", exc_info=True)
            committed_cards.clear()

        if committed_cards:
            for msg_obj in messages:
                mid_v = msg_obj.get("id")
                if not (isinstance(mid_v, int) and not isinstance(mid_v, bool)):
                    continue
                for p in msg_obj.get("parts") or []:
                    if isinstance(p, dict) and p.get("type") == "widget":
                        hit_card = committed_cards.get((int(mid_v), str(p.get("id") or "")))
                        if hit_card is not None:
                            p.clear()
                            p.update(hit_card)


def _matches_settleable_t3_widget(
    p: Any,
    *,
    env_id: str,
    thread_id: str,
    request_version: str | None = None,
    request_id: str = "",
    for_answer: bool = False,
) -> bool:
    if not (isinstance(p, dict) and p.get("type") in ("widget", "suggestions")):
        return False
    cur_st = str(p.get("state") or "open")
    if cur_st in ("answered", "accepted"):
        return False
    if cur_st == "dismissed" and not p.get("discussed"):
        return False
    t3_t = p.get("t3_target") if isinstance(p.get("t3_target"), dict) else None
    if not t3_t or str(t3_t.get("thread_id") or "") != thread_id:
        return False
    if env_id and str(t3_t.get("env_id") or "") and str(t3_t.get("env_id") or "") != env_id:
        return False
    if request_id and str(t3_t.get("request_id") or "") and str(t3_t.get("request_id") or "") != request_id:
        return False
    if for_answer and request_version and t3_t.get("request_version") != request_version:
        return False
    if for_answer and not request_id and is_t3_approval_target(t3_t):
        return False
    return True


async def settle_open_t3_chat_widgets(
    conn: Any,
    sealer: Any,
    *,
    env_id: str,
    thread_id: str,
    request_version: str | None = None,
    request_id: str = "",
    new_state: str = "dismissed",
    chosen: str = "",
) -> int:
    """当工坊提问在台面/工坊/虹夏已答复结案时，键集分页全量定位（消除 LIMIT 80 漏销账）并按 id ASC 固定锁序同事务结算未决 `t3w_*` 选择卡。"""
    if conn is None or sealer is None or not getattr(sealer, "ready", False) or not thread_id:
        return 0
    hit_ids: list[int] = []
    cursor_id: int | None = None
    batch_size = 200
    for_answer = new_state in ("answered", "accepted")
    while True:
        rows = await conn.fetch(
            """SELECT id, parts FROM chat_messages
                WHERE role = 'assistant'
                  AND parts IS NOT NULL
                  AND parts <> ''
                  AND ($1::bigint IS NULL OR id < $1)
                ORDER BY id DESC
                LIMIT $2""",
            cursor_id,
            batch_size,
        )
        if not rows:
            break
        for r in rows:
            try:
                pts = json.loads(sealer.open(r["parts"]))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(pts, list):
                continue
            if any(_matches_settleable_t3_widget(p, env_id=env_id, thread_id=thread_id, request_id=request_id, request_version=request_version, for_answer=for_answer) for p in pts):
                hit_ids.append(int(r["id"]))
        if len(rows) < batch_size:
            break
        cursor_id = int(rows[-1]["id"])
    if not hit_ids:
        return 0
    settled_count = 0
    tx_ctx = nullcontext() if (hasattr(conn, "is_in_transaction") and conn.is_in_transaction()) else conn.transaction()
    async with tx_ctx:
        for row_id in sorted(set(hit_ids)):
            locked = await conn.fetchrow("SELECT parts FROM chat_messages WHERE id = $1 FOR UPDATE", row_id)
            if locked is None or not locked["parts"]:
                continue
            try:
                l_pts = json.loads(sealer.open(locked["parts"]))
            except Exception:  # noqa: BLE001
                continue
            changed = False
            new_pts: list[dict[str, Any]] = []
            for p in l_pts:
                if _matches_settleable_t3_widget(p, env_id=env_id, thread_id=thread_id, request_id=request_id, request_version=request_version, for_answer=for_answer):
                    nc = {
                        k: v
                        for k, v in p.items()
                        if k not in ("submitting_at", "unknown_at", "delivery_detail", "pending_echo", "pending_chosen", "expected_echo", "pending_decision", "pending_answers")
                    }
                    nc["state"] = new_state
                    if for_answer:
                        nc["delivery_state"] = "accepted"
                        nc.pop("reopenable", None)
                    elif new_state == "dismissed" and nc.get("discussed"):
                        nc["reopenable"] = False
                    if chosen:
                        nc["chosen"] = chosen[:120]
                    new_pts.append(nc)
                    changed = True
                    settled_count += 1
                else:
                    new_pts.append(p)
            if changed:
                await conn.execute(
                    "UPDATE chat_messages SET parts = $2 WHERE id = $1",
                    row_id,
                    sealer.seal(json.dumps(new_pts, ensure_ascii=False)),
                )
    return settled_count


def format_proactive_t3_widget_notes(parts: list[dict[str, Any]]) -> list[str]:
    """为主动发言消息提取未结清或刚点『先聊聊』的非审批 T3 提问卡寻址与展示项，注入虹夏下一轮上下文防失忆（严禁注入安全审批卡或审批决定值）。"""
    notes: list[str] = []
    for p in parts:
        if p.get("type") != "widget" or not isinstance(p.get("t3_target"), dict):
            continue
        t3_t = p["t3_target"]
        if is_t3_approval_target(t3_t):
            continue
        if any(isinstance(o, dict) and str(o.get("value") or "") in _VALID_APPROVAL_DECISIONS for o in (p.get("options") or [])):
            continue
        st_s = str(p.get("state") or "open")
        is_disc = st_s == "dismissed" and bool(p.get("discussed")) and p.get("reopenable", True) is not False
        if st_s != "open" and not is_disc:
            continue
        opts = [
            str(o.get("label") or o.get("value") or "")
            for o in (p.get("options") or [])[:6]
            if isinstance(o, dict) and (o.get("label") or o.get("value"))
        ]
        if not opts and isinstance(p.get("questions"), list):
            for q in p["questions"][:4]:
                if isinstance(q, dict):
                    opts.append(f"{q.get('id')}:{q.get('prompt', '')[:30]}")
        mode_lbl = "用户刚点了「先聊聊」准备文字商议" if is_disc else "待回答选择卡"
        notes.append(
            f"[{mode_lbl} thread_id={t3_t.get('env_id') or ''}:{t3_t.get('thread_id') or ''} request_id={t3_t.get('request_id') or ''}"
            + (f" 选项={' / '.join(opts)}" if opts else "")
            + "]"
        )
    return notes


async def record_widget_discuss_in_tx(
    st: Any,
    conn: Any,
    t3_target: dict[str, Any],
    *,
    tell_thread: int | None = None,
) -> None:
    """在 chat_messages FOR UPDATE 同一事务内原子登记 discussed 盯梢，杜绝事务外失败导致幽灵等待。"""
    env_id = str(t3_target.get("env_id") or "").strip()
    tid = str(t3_target.get("thread_id") or "").strip()
    if not env_id or not tid:
        return
    await workshop_state.mark_watch_discussed(
        st,
        env_id=env_id,
        env_label=str(t3_target.get("env_label") or ""),
        thread_id=tid,
        project=str(t3_target.get("project") or ""),
        title=str(t3_target.get("title") or ""),
        request_id=str(t3_target.get("request_id") or ""),
        tell_thread=int(tell_thread) if tell_thread is not None else None,
        conn=conn,
    )


async def dispatch_respond_checked(
    st: Any,
    tid: str,
    *,
    environment: str = "",
    request_id: str = "",
    decision: str = "",
    answers: dict[str, Any] | None = None,
    feedback: str = "",
    request_version: str | None = None,
    command_id: str = "",
) -> tuple[Any, str, dict[str, Any]]:
    """统一执行工坊 runtime-request 答复并在遇不确定投递时自动执行原生对账（支持外部传入幂等 command_id 供 still_pending 安全重试复用）。"""
    ep, bare_tid = await resolve_workshop_target(st, tid, environment=environment)
    if request_version is not None and (environment != ep.env_id or not environment or tid not in (bare_tid, f"{environment}:{bare_tid}")):
        raise WorkshopRequestChanged()
    cmd_id = str(command_id or "").strip() or str(uuid.uuid4())
    try:
        out = await dispatch_workshop_respond(
            ep, bare_tid, request_id=request_id, decision=decision, answers=answers, feedback=feedback, command_id=cmd_id,
            request_version=request_version,
        )
        return ep, bare_tid, out
    except WorkshopUncertainDeliveryError as exc:
        rec_ev, _ = await reconcile_t3_after_uncertain(
            ep,
            bare_tid,
            client_msg_id=cmd_id,
            request_version=request_version,
            request_id=request_id,
            expected_decision=decision,
            expected_answers=exc.expected_answers if exc.expected_answers is not None else answers,
            expected_text=(feedback or decision).strip(),
        )
        if rec_ev == "reconcile_echo_found":
            return ep, bare_tid, {
                "ok": True,
                "thread_id": bare_tid,
                "environment_id": ep.env_id,
                "environment_label": ep.label,
                "request_id": request_id,
                "command_id": cmd_id,
                "reconciled": True,
            }
        if rec_ev == "reconcile_still_pending":
            retry_err = WorkshopError("工坊仍在等待该回答，尚未送达，可以安全重试")
            retry_err.command_id = cmd_id  # type: ignore[attr-defined]
            raise retry_err from exc
        raise


async def handle_t3_widget_submit(
    st: Any,
    who: Any,
    *,
    mid: int,
    tid: int,
    wid: str,
    body: dict[str, Any],
    helpers: dict[str, Any],
) -> Response | None:
    """若被点选的聊天 widget 绑定了 t3_target，带并发锁与精确 request_id 校验直写对应 T3 线程并续盯，以标准 2 帧 SSE 秒级返回回执。"""
    parse_parts = helpers["parts"]
    seal_parts = helpers["seal_parts"]
    to_msg = helpers["message"]
    thread_full = helpers["thread_full"]
    frame_fn = helpers["frame"]
    sse_fn = helpers["sse"]
    not_found = helpers["not_found"]

    async with _t3_widget_lock(mid, wid):
        # Phase 1: 在发远端 RPC 前，先在行锁事务内校验状态与输入并持久认领为 submitting，杜绝另一端并发略过或双提交导致远端生效却漏写回执
        async with st.pool.acquire() as c, c.transaction():
            row = await c.fetchrow("SELECT id, thread_id, role, status, parts FROM chat_messages WHERE id=$1 FOR UPDATE", mid)
            if row is None or row["role"] != "assistant":
                return not_found("没有这条回答")
            pts = parse_parts(st.sealer, row["parts"])
            target_card = next((p for p in pts if p.get("type") == "widget" and str(p.get("id") or "") == wid), None)
            if target_card is None or not isinstance(target_card.get("t3_target"), dict):
                return None

            cur_state = str(target_card.get("state") or "open")
            norm_cur = normalize_widget_delivery_state(cur_state)
            if norm_cur == "accepted":
                return http_core._json(409, {"error": "already_answered", "detail": "这张选项卡已经选过了"})
            if norm_cur == "unknown":
                return http_core._json(409, {"error": "uncertain_delivery", "state": "unknown", "detail": "上次提交状态待核对，请到工坊确认，切勿盲目重发"})
            if norm_cur == "dispatching":
                sub_dt = workshop_state._parse_dt(target_card.get("submitting_at"))
                if sub_dt is not None and (datetime.now(timezone.utc) - sub_dt).total_seconds() >= _T3_SUBMITTING_STALE_SEC:
                    step_stale = step_widget_delivery("dispatching", "stale_timeout")
                    unk_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    unk_pts = [
                        (
                            {
                                **{k: v for k, v in p.items() if k != "submitting_at"},
                                "state": step_stale.next_state,
                                "delivery_state": step_stale.next_state,
                                "unknown_at": unk_iso,
                            }
                            if (p.get("type") == "widget" and str(p.get("id") or "") == wid)
                            else p
                        )
                        for p in pts
                    ]
                    await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, unk_pts))
                    stale_t3 = target_card["t3_target"]
                    stale_unknown = (
                        str(stale_t3.get("env_id") or "").strip(),
                        str(stale_t3.get("thread_id") or "").strip(),
                        str(stale_t3.get("request_id") or "").strip(),
                        str(stale_t3.get("request_version") or ""),
                    )
                else:
                    return http_core._json(409, {"error": "already_answered", "detail": "这张选项卡正在提交中，请稍候"})
            else:
                stale_unknown = None
            if stale_unknown is None and norm_cur not in ("open", "failed"):
                if cur_state == "dismissed" and target_card.get("discussed"):
                    return http_core._json(409, {"error": "discussed", "detail": "这张卡片已收起转讨论，请先点「重新点选」展开后再选"})
                return http_core._json(409, {"error": "dismissed", "detail": "这条工坊提问已处理或过期"})
            if stale_unknown is None:
                t3_t = target_card["t3_target"]
                env_id = str(t3_t.get("env_id") or "").strip()
                thread_id = str(t3_t.get("thread_id") or "").strip()
                req_id = str(t3_t.get("request_id") or "").strip()
                if not req_id:
                    return http_core._json(409, {"error": "dismissed", "detail": "这张旧卡片缺少精确请求编号，请直接到工坊处理"})

                if await workshop_state._has_projection_table(c):
                    pr_row = await c.fetchrow(
                        "SELECT status, settled, archived, pending_request_sealed FROM t3_threads WHERE environment_id=$1 AND thread_id=$2",
                        env_id, thread_id,
                    )
                    if pr_row is not None:
                        stale_card = str(pr_row["status"] or "") != "waiting" or bool(pr_row["settled"]) or bool(pr_row["archived"])
                        if not stale_card:
                            pr_str = workshop_state._open(st.sealer, pr_row["pending_request_sealed"])
                            if pr_str:
                                try:
                                    live_rid = str((json.loads(pr_str) or {}).get("request_id") or "").strip()
                                    if live_rid and live_rid != req_id:
                                        stale_card = True
                                except ValueError:
                                    pass
                        if stale_card:
                            u_pts = [{**p, "state": "dismissed"} if (p.get("type") == "widget" and str(p.get("id") or "") == wid) else p for p in pts]
                            await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, u_pts))
                            return http_core._json(409, {"error": "dismissed", "detail": "这条工坊提问已在别处处理或更新为新问题"})

                is_approval = is_t3_approval_target(t3_t)
                if not is_approval:
                    # Cards persisted before the compact-form guard may contain identical captions.
                    for q in target_card.get("questions") or [target_card]:
                        labels = [o.get("label") for o in q.get("options") or []]
                        if len(set(labels)) != len(labels):
                            return http_core._json(409, {"error": "request_changed", "detail": "旧选项无法区分，请在工坊核对完整题目后作答"})
                chosen_summary, user_say, structured = chat_interact.resolve_widget_submission(target_card, body)
                allowed_decs = {str(x) for x in (t3_t.get("allowed_decisions") or []) if str(x)} or _VALID_APPROVAL_DECISIONS
                qids = [str(x) for x in (t3_t.get("question_ids") or []) if str(x)]
                qid_map = t3_t.get("question_id_map") if isinstance(t3_t.get("question_id_map"), dict) else {}
                proj_lbl = str(t3_t.get("project") or "工坊").strip()
                title_lbl = str(t3_t.get("title") or "").strip()

                decision = ""
                answers: dict[str, Any] | None = None
                feedback = ""
                if is_approval:
                    raw_v = str(body.get("value") or "").strip()
                    if raw_v not in allowed_decs:
                        return http_core._json(400, {"error": "invalid", "detail": "审批卡仅支持从明确给出的审批按钮中点选，不能用自由文本替代审批决定"})
                    decision = raw_v
                    feedback = str(body.get("custom") or "").strip()
                elif target_card.get("mode") == "form" and isinstance(structured, dict):
                    if not structured and not isinstance(body.get("answers"), dict):
                        raise ValueError("请明确提交选填答案或选择留空")
                    answers = {}
                    for card_qid, entry in structured.items():
                        up_qid = str(qid_map.get(card_qid) or card_qid)
                        if isinstance(entry, dict) and "values" in entry:
                            answers[up_qid] = entry["values"]
                        else:
                            answers[up_qid] = str((entry or {}).get("value") or (entry or {}).get("label") or "")
                elif target_card.get("mode") == "multi" and isinstance(structured, dict):
                    raw_multi_vals = [str(v) for v in (structured.get("values") or []) if str(v)]
                    joined_val = ", ".join(raw_multi_vals) if (raw_multi_vals or target_card.get("required") is False) else chosen_summary
                    if qids:
                        if not raw_multi_vals and body.get("values") != []:
                            raise ValueError("请明确选择或留空")
                        answers = {qids[0]: raw_multi_vals}
                    else:
                        feedback = joined_val
                else:
                    raw_choice = str(body.get("value") if body.get("value") is not None else (body.get("custom") or ""))
                    if not raw_choice.strip() and target_card.get("required") is False:
                        exact_val = ""
                    else:
                        exact_val = raw_choice if raw_choice.strip() else chosen_summary
                        for opt in (target_card.get("options") or []):
                            if isinstance(opt, dict) and str(opt.get("value") or "") == raw_choice:
                                exact_val = str(opt["value"])
                                break
                    if qids:
                        if not exact_val and body.get("value") != "":
                            raise ValueError("请明确选择或留空")
                        answers = {qids[0]: exact_val} if exact_val else {}
                    else:
                        feedback = exact_val

                step_claim = step_widget_delivery(norm_cur, "submit")
                sub_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
                client_cmd_id = str(body.get("client_msg_id") or "").strip() or str(uuid.uuid4())
                expected_echo = (
                    feedback
                    or decision
                    or (" ".join(str(v) for v in (answers or {}).values() if str(v)) if isinstance(answers, dict) else "")
                    or chosen_summary
                ).strip()
                claim_pts = [
                    (
                        {
                            **{k: v for k, v in p.items() if k not in ("unknown_at", "delivery_detail", "discussed", "reopenable", "pending_decision", "pending_answers")},
                            "state": "submitting",
                            "delivery_state": step_claim.next_state,
                            "submitting_at": sub_iso,
                            "client_cmd_id": client_cmd_id,
                            "pending_echo": expected_echo[:600],
                            "expected_echo": expected_echo[:600],
                            "pending_chosen": chosen_summary[:120],
                            **({"pending_decision": decision} if decision else {}),
                            **({"pending_answers": answers} if isinstance(answers, dict) else {}),
                        }
                        if (p.get("type") == "widget" and str(p.get("id") or "") == wid)
                        else p
                    )
                    for p in pts
                ]
                await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, claim_pts))

        if stale_unknown is not None:
            s_env, s_tid, s_rid, s_version = stale_unknown
            await _on_widget_unknown(st, env_id=s_env, thread_id=s_tid, request_id=s_rid, request_version=s_version)
            return http_core._json(502, {"error": "uncertain_delivery", "state": "unknown", "detail": "上次提交未能确认，已标为待核对，请点击「重新核对状态」或到工坊核验"})

        async def _set_card_state(new_st: str, *, delivery_state: str = "", detail: str = "") -> None:
            async with st.pool.acquire() as c_rev, c_rev.transaction():
                r_l = await c_rev.fetchrow("SELECT parts FROM chat_messages WHERE id=$1 FOR UPDATE", mid)
                if not r_l:
                    return
                now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
                rev_pts: list[dict[str, Any]] = []
                for p in parse_parts(st.sealer, r_l["parts"]):
                    if (
                        p.get("type") == "widget"
                        and str(p.get("id") or "") == wid
                        and str(p.get("state") or "") in ("submitting", "dispatching")
                    ):
                        cleaned = {k: v for k, v in p.items() if k != "submitting_at"}
                        cleaned["state"] = new_st
                        if delivery_state:
                            cleaned["delivery_state"] = delivery_state
                        elif new_st == "open":
                            for tmp_k in ("delivery_state", "unknown_at", "delivery_detail", "pending_echo", "expected_echo", "pending_chosen", "pending_decision", "pending_answers"):
                                cleaned.pop(tmp_k, None)
                        if new_st == "unknown":
                            cleaned["unknown_at"] = now_iso
                        if detail:
                            cleaned["delivery_detail"] = detail[:200]
                        rev_pts.append(cleaned)
                    else:
                        rev_pts.append(p)
                await c_rev.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, rev_pts))
            if new_st == "unknown":
                await _on_widget_unknown(st, env_id=env_id, thread_id=bare_tid, request_id=req_id, request_version=version)

        # Phase 2: 调用远端 T3；所有迁移经由纯函数五态机 step_widget_delivery 约束，遇不确定投递先原生回声对账，绝不盲写 dismissed
        dispatched = False
        ep: Any = None
        bare_tid = thread_id
        try:
            ep, bare_tid = await resolve_workshop_target(st, thread_id, environment=env_id)
            if not env_id or ep.env_id != env_id or bare_tid != thread_id:
                raise WorkshopRequestChanged()
            version = str(t3_t.get("request_version") or "")
            dispatched = True
            await dispatch_workshop_respond(
                ep, bare_tid, request_id=req_id, decision=decision, answers=answers, feedback=feedback, command_id=client_cmd_id,
                request_version=version,
            )
            step_widget_delivery("dispatching", "remote_accepted")
        except WorkshopUncertainDeliveryError:
            step_unc = step_widget_delivery("dispatching", "uncertain_delivery")
            assert ep is not None
            reconcile_ev, _ = await reconcile_t3_after_uncertain(
                ep,
                bare_tid,
                client_msg_id=client_cmd_id,
                expected_text=expected_echo,
                request_id=req_id, request_version=version,
                expected_decision=decision,
                expected_answers=answers,
            )
            step_rec = step_widget_delivery(step_unc.next_state, reconcile_ev)
            if step_rec.next_state == "open":
                await _set_card_state("open")
                return http_core._json(502, {"error": "t3_reply_failed", "detail": "工坊仍在等待这条回答，可以重试"})
            if step_rec.next_state != "accepted":
                await _set_card_state(
                    "unknown",
                    delivery_state="unknown",
                    detail="暂时无法确认回答是否送达，请到工坊核验，切勿盲目重发",
                )
                return http_core._json(
                    502,
                    {"error": "uncertain_delivery", "state": "unknown", "detail": "暂时无法确认回答是否送达，请到工坊核验"},
                )
            # 原生回声明确命中 -> 继续进入 Phase 3 落盘回执
        except WorkshopError as exc:
            err_s = str(exc)
            if isinstance(exc, WorkshopRequestChanged) or any(k in err_s for k in ("已经处理过或失效", "not found", "resolved", "expired", "cancelled")):
                await _set_card_state("dismissed")
                return http_core._json(409, {"error": "dismissed", "detail": err_s})
            step_fail = step_widget_delivery("dispatching", "rejected_before_admission")
            step_rel = step_widget_delivery(step_fail.next_state, "retry")
            await _set_card_state(step_rel.next_state)
            return http_core._json(502, {"error": "t3_reply_failed", "detail": err_s})
        except Exception:
            if dispatched:
                step_unk = step_widget_delivery("dispatching", "uncertain_delivery")
                await _set_card_state(step_unk.next_state, delivery_state=step_unk.next_state)
            else:
                step_fail = step_widget_delivery("dispatching", "rejected_before_admission")
                step_rel = step_widget_delivery(step_fail.next_state, "retry")
                await _set_card_state(step_rel.next_state)
            raise

        # Phase 3: 远端已明确确认生效（或回声对账命中），单事务落盘 answered 状态、聊天回执、本地投影和续盯
        assert ep is not None
        tag = f"【{proj_lbl} · {title_lbl[:24]}】" if title_lbl else f"【{proj_lbl}】"
        receipt_txt = f"已把你的选择「{chosen_summary}」直接传回{tag}，它已经继续跑了，跑完或再卡住我马上告诉你。"
        asst_parts: list[dict[str, Any]] = [
            {"type": "text", "text": receipt_txt},
            {"type": "goto", "page": "workshop", "thread_id": bare_tid, "env_id": ep.env_id, "label": "工坊"},
        ]

        try:
            async with st.pool.acquire() as c, c.transaction():
                await c.execute("SELECT 1 FROM chat_threads WHERE id=$1 FOR UPDATE", tid)
                r_lock = await c.fetchrow("SELECT parts FROM chat_messages WHERE id=$1 FOR UPDATE", mid)
                if r_lock is not None:
                    locked_pts = parse_parts(st.sealer, r_lock["parts"])
                    new_pts: list[dict[str, Any]] = []
                    for p in locked_pts:
                        if p.get("type") == "widget" and str(p.get("id") or "") == wid:
                            nc = {k: v for k, v in p.items() if k not in ("submitting_at", "unknown_at", "delivery_detail", "pending_echo", "expected_echo", "pending_chosen", "pending_decision", "pending_answers", "reopenable")}
                            nc.update({"state": "answered", "delivery_state": "accepted", "chosen": chosen_summary})
                            if structured is not None:
                                nc["answers"] = structured
                            new_pts.append(nc)
                        else:
                            new_pts.append(p)
                    await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, new_pts))
                tail_parent = await c.fetchval("SELECT id FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", tid)
                role_pid = await c.fetchval("SELECT id FROM persona_cards WHERE thread_id=$1", tid)
                u_row = await c.fetchrow(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at) VALUES ($1, $2, 'user', 'user', $3, 'done', now()) RETURNING *",
                    tid, tail_parent, seal_parts(st.sealer, [{"type": "text", "text": user_say}]),
                )
                a_row = await c.fetchrow(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at) VALUES ($1, $2, 'assistant', $4, $3, 'done', now()) RETURNING *",
                    tid, u_row["id"], seal_parts(st.sealer, asst_parts), str(role_pid or "nijika"),
                )
                await c.execute("UPDATE chat_threads SET updated_at=now(), archived=false WHERE id=$1", tid)
                if await workshop_state._has_projection_table(c):
                    await workshop_state.clear_answered_projection(
                        c, st.sealer, env_id=ep.env_id, thread_id=bare_tid, request_id=req_id, request_version=version,
                    )
                thread_obj = await thread_full(c, st.sealer, tid)
                await workshop_state.register_nijika_watch(
                    st,
                    env_id=ep.env_id,
                    env_label=ep.label,
                    thread_id=bare_tid,
                    project=proj_lbl,
                    title=title_lbl,
                    tell_thread=tid,
                    origin="chat",
                    sent="responded",
                    keep_notified_sig=True,
                    seed_notified_sig=f"waiting:{req_id}",
                    conn=c,
                )
        except Exception:
            log.warning("T3 reply accepted but local receipt failed for %s/%s", ep.env_id, bare_tid, exc_info=True)
            try:
                step_p3 = step_widget_delivery("dispatching", "uncertain_delivery")
                await _set_card_state(
                    step_p3.next_state,
                    delivery_state=step_p3.next_state,
                    detail="工坊已收到回答，聊天回执暂未同步，请到工坊核对",
                )
            except Exception:  # noqa: BLE001
                pass
            return http_core._json(
                502,
                {"error": "uncertain_delivery", "state": "unknown", "detail": "工坊已收到回答，聊天回执暂未同步，请到工坊核对"},
            )

        if _CLEAR_DIGEST_CACHE_FN is not None:
            _CLEAR_DIGEST_CACHE_FN()
        if _RECONCILE_CARDS_FN is not None:
            await _RECONCILE_CARDS_FN(st, target_env_id=ep.env_id, target_thread_id=bare_tid,
                                          target_request_id=req_id, target_request_version=version,
                                          action_types=("t3_respond",), force_withdraw=True)
        streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": bare_tid, "env_id": ep.env_id, "chat_widgets_settled": 1})
        streams.publish_space_event("resource_changed", {"collection": "chat", "reason": "t3_widget_settled", "thread_id": bare_tid, "env_id": ep.env_id, "request_id": req_id, "settled": 1})
        await http_core.audit(who, "chat_t3_widget", {"thread": tid, "message": mid, "t3_thread": bare_tid, "env": ep.env_id}, {"chosen": chosen_summary[:80]})

        u_msg = to_msg(st.sealer, u_row)
        a_msg = to_msg(st.sealer, a_row)

        async def _stream():
            yield frame_fn(1, "start", {"thread": thread_obj, "user": u_msg, "assistant": a_msg})
            yield frame_fn(2, "done", {"message": a_msg, "usage": {"in": 0, "out": 0}})

        return sse_fn(_stream())


_UNKNOWN_WITHDRAW_REASON = "聊天提交待核对，请先核对状态以免重复发送"


async def _on_widget_unknown(st: Any, *, env_id: str, thread_id: str, request_id: str, request_version: str = "") -> None:
    """聊天卡片进入 unknown（待核对）时，撤下同源台面可盲点按钮并广播跨端刷新，防跨平面双提交。"""
    if _RECONCILE_CARDS_FN is not None and thread_id:
        try:
            await _RECONCILE_CARDS_FN(
                st,
                target_env_id=env_id,
                target_thread_id=thread_id,
                target_request_id=request_id, target_request_version=request_version,
                action_types=("t3_respond",),
                force_withdraw=True,
                withdraw_reason=_UNKNOWN_WITHDRAW_REASON,
            )
        except Exception:  # noqa: BLE001
            log.warning("withdraw desk card on unknown widget failed for %s/%s", env_id, thread_id, exc_info=True)
    streams.publish_space_event(
        "resource_changed",
        {"collection": "chat", "reason": "t3_widget_unknown", "thread_id": thread_id, "env_id": env_id, "request_id": request_id},
    )


async def _restore_unknown_desk_cards(st: Any, *, env_id: str, thread_id: str, request_id: str, request_version: str = "") -> int:
    """BE-F2：reconcile 确认远端 still_pending 并将聊天卡恢复 open 后，原样复原因 unknown 防呆暂撤的同源台面待定卡。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None or sealer is None or not thread_id:
        return 0
    restored = 0
    try:
        async with pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """SELECT id, action FROM butler_items
                    WHERE mode = 'suggested'
                      AND status = 'expired'
                      AND decided_by = 'butler'
                      AND result LIKE $1
                    ORDER BY id DESC LIMIT 20""",
                f"%{_UNKNOWN_WITHDRAW_REASON}%",
            )
            for r in rows:
                try:
                    act = json.loads(sealer.open(r["action"]) or "{}")
                except Exception:  # noqa: BLE001
                    continue
                if str(act.get("type") or "") != "t3_respond":
                    continue
                if str(act.get("thread_id") or "").strip() != thread_id:
                    continue
                a_env = str(act.get("environment_id") or "").strip()
                a_req = str(act.get("request_id") or "").strip()
                if a_req != request_id or a_env != env_id or str(act.get("request_version") or "") != request_version:
                    continue
                res = await conn.execute(
                    "UPDATE butler_items SET status='open', decided_at=NULL, decided_by=NULL, result='' WHERE id=$1 AND status='expired'",
                    int(r["id"]),
                )
                if res.endswith(" 1"):
                    restored += 1
    except Exception:  # noqa: BLE001
        log.warning("restore unknown desk card failed for %s/%s", env_id, thread_id, exc_info=True)
        return 0
    if restored:
        streams.publish_space_event("resource_changed", {"collection": "butler"})
    return restored


async def handle_t3_widget_action(
    st: Any,
    who: Any,
    *,
    mid: int,
    wid: str,
    body: dict[str, Any],
    helpers: dict[str, Any],
) -> Response:
    """处理工坊卡片的非提交动作：reopen（「先聊聊」后原地重开可选）与 reconcile（unknown 态主动查远端回声核对恢复）。"""
    parse_parts = helpers["parts"]
    seal_parts = helpers["seal_parts"]
    not_found = helpers["not_found"]
    is_reopen = bool(body.get("reopen"))

    async with _t3_widget_lock(mid, wid):
        if is_reopen:
            async with st.pool.acquire() as c, c.transaction():
                row = await c.fetchrow("SELECT id, thread_id, role, parts FROM chat_messages WHERE id=$1 FOR UPDATE", mid)
                if row is None or row["role"] != "assistant":
                    return not_found("没有这条回答")
                pts = parse_parts(st.sealer, row["parts"])
                card = next((p for p in pts if p.get("type") == "widget" and str(p.get("id") or "") == wid), None)
                if card is None or not isinstance(card.get("t3_target"), dict):
                    return not_found("这条回答里没有对应的工坊选项卡")
                t3_t = card["t3_target"]
                if is_t3_approval_target(t3_t):
                    return http_core._json(400, {"error": "invalid", "detail": "安全审批卡不支持折叠重开"})
                cur_st = str(card.get("state") or "open")
                if cur_st == "open":
                    return http_core._json(200, {"ok": True, "state": "open"})
                if cur_st != "dismissed":
                    return http_core._json(409, {"error": "already_answered", "detail": "这条工坊提问已处理，无法重新展开"})
                env_id = str(t3_t.get("env_id") or "").strip()
                thread_id = str(t3_t.get("thread_id") or "").strip()
                req_id = str(t3_t.get("request_id") or "").strip()
                if await workshop_state._has_projection_table(c):
                    pr_row = await c.fetchrow(
                        "SELECT status, settled, archived, pending_request_sealed FROM t3_threads WHERE environment_id=$1 AND thread_id=$2",
                        env_id, thread_id,
                    )
                    if pr_row is not None:
                        stale = str(pr_row["status"] or "") != "waiting" or bool(pr_row["settled"]) or bool(pr_row["archived"])
                        if not stale and req_id:
                            pr_str = workshop_state._open(st.sealer, pr_row["pending_request_sealed"])
                            if pr_str:
                                try:
                                    live_rid = str((json.loads(pr_str) or {}).get("request_id") or "").strip()
                                    if live_rid and live_rid != req_id:
                                        stale = True
                                except ValueError:
                                    pass
                        if stale:
                            closed_pts = [
                                ({**p, "reopenable": False} if (p.get("type") == "widget" and str(p.get("id") or "") == wid) else p)
                                for p in pts
                            ]
                            await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, closed_pts))
                            return http_core._json(409, {"error": "dismissed", "detail": "这条工坊提问已在别处处理或更新为新问题"})
                next_pts = [
                    (
                        {**{k: v for k, v in p.items() if k not in ("discussed", "reopenable", "delivery_detail", "unknown_at", "submitting_at")}, "state": "open"}
                        if (p.get("type") == "widget" and str(p.get("id") or "") == wid)
                        else p
                    )
                    for p in pts
                ]
                await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, next_pts))
            streams.publish_space_event(
                "resource_changed",
                {"collection": "chat", "reason": "t3_widget_reopened", "thread_id": thread_id, "env_id": env_id, "request_id": req_id},
            )
            await http_core.audit(who, "chat_t3_widget_reopen", {"message": mid, "widget_id": wid, "t3_thread": thread_id}, {"ok": True})
            return http_core._json(200, {"ok": True, "state": "open"})

        # reconcile：主动对账 unknown / submitting / dispatching 态工坊卡
        async with st.pool.acquire() as c:
            row = await c.fetchrow("SELECT id, thread_id, role, parts FROM chat_messages WHERE id=$1", mid)
        if row is None or row["role"] != "assistant":
            return not_found("没有这条回答")
        tid = int(row["thread_id"])
        pts = parse_parts(st.sealer, row["parts"])
        card = next((p for p in pts if p.get("type") == "widget" and str(p.get("id") or "") == wid), None)
        if card is None or not isinstance(card.get("t3_target"), dict):
            return not_found("这条回答里没有对应的工坊选项卡")
        cur_st = str(card.get("state") or "open")
        if cur_st in ("answered", "accepted"):
            return http_core._json(200, {"ok": True, "state": "answered", "chosen": str(card.get("chosen") or ""), "detail": "这条回答已确认送达"})
        if cur_st == "open":
            return http_core._json(200, {"ok": True, "state": "open", "detail": "工坊仍在等待回答，可以直接重选"})
        if cur_st not in ("unknown", "submitting", "dispatching"):
            return http_core._json(409, {"error": "dismissed", "detail": "这条工坊提问已结束"})

        t3_t = card["t3_target"]
        env_id = str(t3_t.get("env_id") or "").strip()
        thread_id = str(t3_t.get("thread_id") or "").strip()
        req_id = str(t3_t.get("request_id") or "").strip()
        version = str(t3_t.get("request_version") or "")
        client_cmd_id = str(card.get("client_cmd_id") or "").strip()
        expected_echo = str(card.get("pending_echo") or card.get("expected_echo") or card.get("pending_chosen") or "").strip()
        pending_dec = str(card.get("pending_decision") or "").strip()
        pending_ans = card.get("pending_answers") if isinstance(card.get("pending_answers"), dict) else None
        chosen_lbl = str(card.get("pending_chosen") or card.get("chosen") or "已确认送达").strip()
        proj_lbl = str(t3_t.get("project") or "工坊").strip()
        title_lbl = str(t3_t.get("title") or "").strip()

        try:
            ep, bare_tid = await resolve_workshop_target(st, thread_id, environment=env_id)
            reconcile_ev, _ = await reconcile_t3_after_uncertain(
                ep,
                bare_tid,
                client_msg_id=client_cmd_id,
                expected_text=expected_echo,
                request_id=req_id, request_version=version,
                expected_decision=pending_dec,
                expected_answers=pending_ans,
                delays=(0.0, 0.35),
            )
        except Exception:  # noqa: BLE001
            log.warning("reconcile widget echo failed for msg=%s wid=%s", mid, wid, exc_info=True)
            return http_core._json(200, {"ok": False, "state": "unknown", "detail": "暂时连不上工坊，稍后再点核对或直接进工坊查看"})

        step_rec = step_widget_delivery("unknown", reconcile_ev)
        if step_rec.next_state == "open":
            concurrent_resp: Response | None = None
            async with st.pool.acquire() as c, c.transaction():
                r_l = await c.fetchrow("SELECT parts FROM chat_messages WHERE id=$1 FOR UPDATE", mid)
                if r_l:
                    locked_pts = parse_parts(st.sealer, r_l["parts"])
                    cur_w = next((p for p in locked_pts if p.get("type") == "widget" and str(p.get("id") or "") == wid), None)
                    cur_live_st = str((cur_w or {}).get("state") or "")
                    if cur_w is None or cur_live_st not in ("unknown", "submitting", "dispatching"):
                        if cur_live_st in ("answered", "accepted"):
                            concurrent_resp = http_core._json(200, {"ok": True, "state": "answered", "chosen": str((cur_w or {}).get("chosen") or ""), "detail": "这条回答已在别处确认送达"})
                        elif cur_live_st == "open":
                            concurrent_resp = http_core._json(200, {"ok": True, "state": "open", "detail": "工坊仍在等待回答，可以直接重选"})
                        else:
                            concurrent_resp = http_core._json(409, {"error": "dismissed", "detail": "这条工坊提问已结束"})
                    else:
                        upd = [
                            (
                                {**{k: v for k, v in p.items() if k not in ("delivery_state", "unknown_at", "delivery_detail", "submitting_at", "pending_echo", "expected_echo", "pending_chosen", "pending_decision", "pending_answers")}, "state": "open"}
                                if (p.get("type") == "widget" and str(p.get("id") or "") == wid)
                                else p
                            )
                            for p in locked_pts
                        ]
                        await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, upd))
            if concurrent_resp is not None:
                return concurrent_resp
            await _restore_unknown_desk_cards(st, env_id=ep.env_id, thread_id=bare_tid, request_id=req_id, request_version=version)
            streams.publish_space_event("resource_changed", {"collection": "chat", "reason": "t3_widget_reconciled", "thread_id": bare_tid, "env_id": ep.env_id, "request_id": req_id})
            await http_core.audit(who, "chat_t3_widget_reconcile", {"message": mid, "widget_id": wid, "t3_thread": bare_tid}, {"result": "open"})
            return http_core._json(200, {"ok": True, "state": "open", "detail": "已核对：工坊仍在等待你的回答，现已恢复可选"})

        if step_rec.next_state == "accepted":
            concurrent_resp = None
            async with st.pool.acquire() as c, c.transaction():
                await c.execute("SELECT 1 FROM chat_threads WHERE id=$1 FOR UPDATE", tid)
                r_l = await c.fetchrow("SELECT parts FROM chat_messages WHERE id=$1 FOR UPDATE", mid)
                if r_l:
                    locked_pts = parse_parts(st.sealer, r_l["parts"])
                    cur_w = next((p for p in locked_pts if p.get("type") == "widget" and str(p.get("id") or "") == wid), None)
                    cur_live_st = str((cur_w or {}).get("state") or "")
                    if cur_w is None or cur_live_st not in ("unknown", "submitting", "dispatching"):
                        if cur_live_st in ("answered", "accepted"):
                            concurrent_resp = http_core._json(200, {"ok": True, "state": "answered", "chosen": str((cur_w or {}).get("chosen") or ""), "detail": "这条回答已在别处确认送达"})
                        elif cur_live_st == "open":
                            concurrent_resp = http_core._json(200, {"ok": True, "state": "open", "detail": "工坊仍在等待回答，可以直接重选"})
                        else:
                            concurrent_resp = http_core._json(409, {"error": "dismissed", "detail": "这条工坊提问已结束"})
                    else:
                        upd = [
                            (
                                {
                                    **{k: v for k, v in p.items() if k not in ("submitting_at", "unknown_at", "delivery_detail", "pending_echo", "expected_echo", "pending_chosen", "pending_decision", "pending_answers")},
                                    "state": "answered",
                                    "delivery_state": "accepted",
                                    "chosen": chosen_lbl,
                                }
                                if (p.get("type") == "widget" and str(p.get("id") or "") == wid)
                                else p
                            )
                            for p in locked_pts
                        ]
                        await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid, seal_parts(st.sealer, upd))
                if concurrent_resp is None:
                    if await workshop_state._has_projection_table(c):
                        await workshop_state.clear_answered_projection(
                            c, st.sealer, env_id=ep.env_id, thread_id=bare_tid, request_id=req_id, request_version=version,
                        )
                    await workshop_state.register_nijika_watch(
                        st,
                        env_id=ep.env_id,
                        env_label=ep.label,
                        thread_id=bare_tid,
                        project=proj_lbl,
                        title=title_lbl,
                        tell_thread=tid,
                        origin="chat",
                        sent="responded",
                        keep_notified_sig=True,
                        seed_notified_sig=f"waiting:{req_id}",
                        conn=c,
                    )
            if concurrent_resp is not None:
                return concurrent_resp
            if _CLEAR_DIGEST_CACHE_FN is not None:
                _CLEAR_DIGEST_CACHE_FN()
            if _RECONCILE_CARDS_FN is not None:
                await _RECONCILE_CARDS_FN(st, target_env_id=ep.env_id, target_thread_id=bare_tid,
                                          target_request_id=req_id, target_request_version=version,
                                          action_types=("t3_respond",), force_withdraw=True)
            streams.publish_space_event("resource_changed", {"collection": "workshop", "thread_id": bare_tid, "env_id": ep.env_id, "chat_widgets_settled": 1})
            streams.publish_space_event("resource_changed", {"collection": "chat", "reason": "t3_widget_settled", "thread_id": bare_tid, "env_id": ep.env_id, "request_id": req_id, "settled": 1})
            await http_core.audit(who, "chat_t3_widget_reconcile", {"message": mid, "widget_id": wid, "t3_thread": bare_tid}, {"result": "answered"})
            return http_core._json(200, {"ok": True, "state": "answered", "chosen": chosen_lbl, "detail": "已核对：工坊已收到你的回答并继续推进"})

        return http_core._json(200, {"ok": False, "state": "unknown", "detail": "暂未查到确切回声，请点「去工坊确认」查看现场"})


_T3_IMAGE_MAX_PIXELS = 50_000_000
_T3_IMAGE_MAX_SIDE = 2048


def _sanitize_t3_raster_image(raw: bytes) -> tuple[bytes, str]:
    """与聊天上传共用位图解码与重编码安全口径：仅放行有效位图，剥离 EXIF，坚决拦截 SVG/HTML 等可执行文档。"""
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.width * im.height > _T3_IMAGE_MAX_PIXELS:
                raise ValueError("image too large")
            im.seek(0)
            alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            pic = ImageOps.exif_transpose(im)
            pic.thumbnail((_T3_IMAGE_MAX_SIDE, _T3_IMAGE_MAX_SIDE))
            buf = io.BytesIO()
            if alpha:
                pic.convert("RGBA").save(buf, format="PNG", optimize=True)
                return buf.getvalue(), "image/png"
            pic.convert("RGB").save(buf, format="JPEG", quality=90)
            return buf.getvalue(), "image/jpeg"
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("unsupported or invalid raster image") from exc


async def _prepare_t3_chat_images(
    st: Any,
    ep: Any,
    image_attachments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """纯内存解码与清洗工坊位图附件（不落库不写 blob），供事务内原子落盘以防并发重复巡检产生孤儿 chat_files。"""
    if not image_attachments:
        return []
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None or sealer is None or not sealer.ready:
        return []
    max_b64_len = ((_T3_CHAT_IMAGE_MAX_BYTES + 2) // 3) * 4 + 16
    prepared: list[dict[str, Any]] = []
    for att in image_attachments[:3]:
        if not isinstance(att, dict):
            continue
        aid = str(att.get("id") or "").strip()
        if not aid:
            continue
        mime_hint = str(att.get("mime_type") or "image/png").strip().lower()
        if "svg" in mime_hint:
            continue
        raw_name = str(att.get("name") or f"t3-{aid[:8]}.png").strip()[:120]
        try:
            inline_b64 = att.get("data_b64")
            if isinstance(inline_b64, str) and inline_b64.strip():
                b64_clean = inline_b64.strip()
                if len(b64_clean) > max_b64_len:
                    continue
                raw = base64.b64decode(b64_clean, validate=True)
                ctype = mime_hint
            elif ep is not None and callable(_ATTACHMENT_FETCHER_FN):
                raw, ctype = await _ATTACHMENT_FETCHER_FN(ep, aid, mime_type=mime_hint, timeout=10.0)
            else:
                continue
            if not raw or len(raw) > _T3_CHAT_IMAGE_MAX_BYTES or "svg" in ctype.lower():
                continue
            clean_bytes, clean_mime = await asyncio.to_thread(_sanitize_t3_raster_image, raw)
            if not clean_bytes or len(clean_bytes) > _T3_CHAT_IMAGE_MAX_BYTES:
                continue
            prepared.append({
                "file_id": secrets.token_urlsafe(16),
                "name": raw_name,
                "mime": clean_mime,
                "bytes": clean_bytes,
            })
        except Exception:  # noqa: BLE001
            log.debug("prepare t3 image %s failed", aid, exc_info=True)
    return prepared


async def _persist_prepared_t3_chat_images(
    conn: Any,
    st: Any,
    prepared: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not prepared:
        return []
    sealer = getattr(st, "sealer", None)
    if sealer is None or not sealer.ready:
        return []
    blob_dir = getattr(getattr(st, "settings", None), "blob_dir", None)
    out: list[dict[str, Any]] = []
    for item in prepared:
        fid = str(item["file_id"])
        raw_name = str(item["name"])
        clean_mime = str(item["mime"])
        clean_bytes = item["bytes"]
        try:
            bkey = await blobstore.put_async(clean_bytes, "chat_files", sealer=sealer, blob_dir=blob_dir)
            tx_cm = conn.transaction() if callable(getattr(conn, "transaction", None)) else nullcontext()
            async with tx_cm:
                await conn.execute(
                    "INSERT INTO chat_files(id, name, mime, size, data, blob_key, text) VALUES ($1, $2, $3, $4, NULL, $5, $6)",
                    fid, sealer.seal(raw_name), clean_mime, len(clean_bytes), bkey, sealer.seal(""),
                )
            out.append({"type": "image", "file_id": fid, "name": raw_name})
        except Exception:  # noqa: BLE001 — 单张图片落盘异常隔离回滚 SAVEPOINT，绝不拖垮整个 wake() 与巡检循环
            log.warning("persist prepared t3 chat image %s failed (isolated)", fid, exc_info=True)
    return out


async def _ingest_t3_images_to_chat_files(
    st: Any,
    ep: Any,
    image_attachments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """将工坊本轮产出的位图附件经解码重编码校验后安全转存进箱庭 `chat_files`，返回可直接随虹夏回复渲染的 image parts。"""
    prepared = await _prepare_t3_chat_images(st, ep, image_attachments)
    if not prepared:
        return []
    pool = getattr(st, "pool", None)
    if pool is None:
        return []
    async with pool.acquire() as c:
        return await _persist_prepared_t3_chat_images(c, st, prepared)


_CHAT_EXECUTION_FRESH = timedelta(seconds=120)


def chat_execution_sample(thread: dict[str, Any], now: datetime) -> bool:
    """A recent, matched native run with recent provider-side progress; a fresh poll alone is not progress."""
    synced = workshop_state._parse_dt(thread.get("synced_at"))
    updated = workshop_state._parse_dt(thread.get("updated_at"))
    return bool(
        thread.get("status") == "running"
        and thread.get("active_run_id")
        and thread["active_run_id"] == thread.get("latest_run_id")
        and synced is not None and timedelta(0) <= now - synced <= _CHAT_EXECUTION_FRESH
        and updated is not None and timedelta(0) <= now - updated <= _CHAT_EXECUTION_FRESH
    )


def _chat_owner_request(thread: dict[str, Any], now: datetime) -> bool:
    """Only a currently projected, identifiable owner request may be promoted."""
    synced = workshop_state._parse_dt(thread.get("synced_at"))
    request = thread.get("pending_request")
    return bool(
        thread.get("status") == "waiting"
        and thread.get("has_pending_request")
        and isinstance(request, dict) and str(request.get("request_id") or "").strip()
        and thread.get("active_run_id") and thread["active_run_id"] == thread.get("latest_run_id")
        and synced is not None and timedelta(0) <= now - synced <= _CHAT_EXECUTION_FRESH
    )


async def collect_watched_t3_tasks(
    conn: Any,
    sealer: Any,
    thread_id: int | None,
    now: datetime,
    *,
    matched_t3_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """二期总控台核心：把虹夏正在盯的全部工坊事务（进行中/待点选/卡住/出错/待验收）汇入聊天顶部实时任务条与 iOS 任务列表。"""
    try:
        watches = await workshop_state._load_nijika_watches(conn, now)
    except Exception:  # noqa: BLE001
        return []
    if not watches:
        return []
    tids = [str(w.get("thread_id") or "") for w in watches.values() if w.get("thread_id")]
    live_map: dict[tuple[str, str], dict[str, Any]] = {}
    if tids and await workshop_state._has_projection_table(conn):
        rows = await conn.fetch("SELECT * FROM t3_threads WHERE thread_id = ANY($1::text[])", tids)
        for r in rows:
            th = workshop_state._row_to_thread(r, sealer)
            live_map[(th["environment_id"], th["thread_id"])] = th

    ranked_out: list[tuple[tuple[int, str], dict[str, Any]]] = []
    local_seen = set(matched_t3_ids) if matched_t3_ids is not None else set()
    # 先全量过滤已完结/已归档项，再按单一紧急度真源排序后截断 [:15]，严禁先按 updated_at 切片把 waiting/failed 挤隐身
    for _wk, wv in sorted(
        watches.items(),
        key=lambda kv: str(kv[1].get("updated_at") or kv[1].get("created_at") or ""),
        reverse=True,
    ):
        t3_env = str(wv.get("env_id") or "")
        t3_tid = str(wv.get("thread_id") or "")
        if not t3_tid or t3_tid in local_seen:
            continue
        live = live_map.get((t3_env, t3_tid))
        if live is not None and (live.get("archived") or live.get("settled")):
            continue
        raw_st = str((live or {}).get("status") or wv.get("last_status") or "running").lower()
        live_upd = workshop_state._parse_dt((live or {}).get("updated_at"))
        watch_upd = workshop_state._parse_dt(wv.get("updated_at")) or workshop_state._parse_dt(wv.get("created_at"))
        if raw_st in ("running", "starting", "queued") and live_upd and watch_upd:
            upd_dt = max(live_upd, watch_upd)
        else:
            upd_dt = live_upd or watch_upd or now
        needs_review = workshop_state.watch_needs_review(wv)
        if raw_st == "completed" and not needs_review:
            continue   # 普通的查办跑完就收：结果她已经在对话里交了，不挂成待办；要本人验收的才留到明确收尾
        proj = str((live or {}).get("project") or wv.get("project") or "工坊")
        title_s = str((live or {}).get("title") or wv.get("title") or "工坊任务")[:64]
        env_lbl = workshop_state._short_env_label(str((live or {}).get("environment_label") or wv.get("env_label") or ""))
        live_run = str((live or {}).get("latest_run_id") or "")
        run_no = workshop_state.run_ordinal(live_run)
        run_word = f"第 {run_no} 轮" if run_no else "本轮"
        # 回执属于哪一轮：只在它就是设备现在这一轮时才当说明用，旧一轮的不盖新一轮
        last_sum = str(wv.get("last_summary") or "") if (not live_run or str(wv.get("last_run_id") or "") == live_run) else ""
        # 刚续派、设备快照还停在发出时那一轮：如实写发出了什么，不冒充已完工或已在跑
        sent_kind = str(wv.get("sent_kind") or "")
        sent_at = workshop_state._parse_dt(wv.get("sent_at"))
        awaiting_send = bool(
            sent_kind and sent_at and live is not None and (now - sent_at) <= workshop_state.WATCH_SEND_GRACE
            and live_run == str(wv.get("sent_run_id") or "")
        )
        busy_st = raw_st in ("running", "starting", "queued")
        tell_tid = wv.get("tell_thread")
        is_here = bool(thread_id is not None and isinstance(tell_tid, int) and tell_tid == int(thread_id))
        env_health = workshop_state.get_env_health().get(t3_env)
        host_offline = bool(env_health is not None and env_health.get("reachable") is False)
        age = hk_status.ago(now - upd_dt)
        stale = False
        needs_owner = not host_offline and not awaiting_send and _chat_owner_request(live or {}, now)

        if awaiting_send and sent_kind == "started" and not busy_st:
            phase, status_text = "queued", "已发出，等设备确认"
            hint = ""
        elif awaiting_send and sent_kind == "queued" and busy_st:
            phase, status_text = "queued", f"已排队，等{run_word}跑完"
            hint = ""
        elif awaiting_send and sent_kind == "steered" and busy_st:
            if not host_offline and chat_execution_sample(live or {}, now):
                phase, status_text = "running", f"已插话，{run_word}仍在推进"
            else:
                phase, status_text = "queued", f"已插话，等{run_word}的执行回执"
            hint = ""
        elif raw_st == "waiting":
            phase = "waiting"
            status_text = ("等你定方案" if wv.get("discussed") else "等你点一下") if needs_owner else "等待处理，尚未确认需要你决定"
            pr = (live or {}).get("pending_request") if isinstance((live or {}).get("pending_request"), dict) else {}
            hint = str(pr.get("prompt") or last_sum)[:72]
        elif raw_st == "failed":
            phase, status_text = "failed", "运行出错"
            hint = str((live or {}).get("last_error") or last_sum)[:72]
        elif raw_st == "completed":
            phase, status_text = "done", f"{run_word}已完工 · 待验收"
            hint = str(last_sum or (live or {}).get("latest_message") or "")[:72]
        elif raw_st in ("running", "starting", "queued", "stalled"):
            if host_offline:
                phase, status_text, stale = "stalled", f"{env_lbl or '设备'}离线，暂无法拉取新进展", True
            elif raw_st == "stalled" or (now - upd_dt) >= workshop_state.WATCH_STALL_AFTER:
                dur = age.removesuffix("前")
                phase, status_text, stale = "stalled", f"已 {dur}无新进展，可能卡住", True
            elif chat_execution_sample(live or {}, now):
                phase, status_text = "running", f"{run_word} · 正在推进"
            else:
                phase, status_text = "queued", "等待设备确认执行"
            hint = str(last_sum or (live or {}).get("branch") or "")[:72]
        else:
            continue

        delivery = (wv.get("review_policy") or {}).get("delivery")
        if delivery and not wv.get("stop_requested"):
            stage = delivery.get("phase")
            if stage == "done":
                phase, status_text = "done", "已收到验收结果 · 未发布"
            elif stage == "blocked":
                phase, status_text = "failed", "需要处理"
            else:
                phase, status_text = "running", "小夏在跟进 · " + str(delivery.get("label") or "开发")
            hint = delivery.get("reason") or (delivery.get("head") or "")[:12]
        det_parts = [x for x in (proj, env_lbl, hint) if x]
        local_seen.add(t3_tid)
        urgency_rank = workshop_state.thread_status_urgency({
            "status": "stalled" if phase == "stalled" else raw_st,
            "has_pending_request": needs_owner,
            "is_dispatch": False if needs_owner else bool((live or {}).get("is_dispatch")),
            "settled": False,
            "archived": False,
        })
        upd_iso = upd_dt.isoformat(timespec="seconds")
        ranked_out.append(((urgency_rank, upd_iso), {
            "id": f"t3watch:{t3_env[:8]}:{t3_tid}",
            "kind": "t3_watch",
            "kind_label": f"{proj} · R{run_no}" if run_no else proj,
            "project": proj,
            "title": title_s,
            "phase": phase,
            "state": phase,
            "status_text": status_text,
            "status_label": status_text,
            "detail": " · ".join(det_parts),
            "progress": None,
            "progress_label": "",
            "updated_at": upd_iso,
            "started_at": str(wv.get("created_at") or "") or None,
            "age_label": age,
            "stale": stale,
            "here": is_here,
            "t3_thread_id": t3_tid,
            "t3_env_id": t3_env,
            "run_no": run_no,
            "needs_owner": needs_owner,
        }))
    ranked_out.sort(key=lambda pair: pair[0], reverse=True)
    chosen = [item for _, item in ranked_out[:15]]
    if matched_t3_ids is not None:
        for it in chosen:
            matched_t3_ids.add(it["t3_thread_id"])
    return chosen


async def on_t3_watch_task_complete(
    pool: Any,
    sealer: Any,
    *,
    ctx_dict: dict[str, Any],
    raw_status: str,
    told: dict[str, Any] | None,
    reply_text: str = "",
    silent: bool = False,
    task_id: int | None = None,
    conn: Any = None,
    post_from_her: Any = None,
) -> dict[str, Any] | None:
    """随回执落库补发待拍板卡，或在提醒送达后更新盯梢。"""
    if (conn is None and pool is None) or sealer is None or not isinstance(ctx_dict, dict):
        return told
    w_sig = str(ctx_dict.get("watch_sig") or "").strip()
    env_id = str(ctx_dict.get("environment_id") or "").strip()
    tid_str = str(ctx_dict.get("thread_id") or "").strip()
    w_status = str(ctx_dict.get("watch_status") or "").strip().lower()
    eff_post = post_from_her if post_from_her is not None else _POST_FROM_HER_FN

    async def _run_in_tx(c: Any) -> dict[str, Any] | None:
        if w_status == "waiting":
            if told is not None or not ctx_dict.get("tell") or eff_post is None:
                return told
            extra_parts = ctx_dict.get("extra_parts") if isinstance(ctx_dict.get("extra_parts"), list) else []
            fallback_text = str(ctx_dict.get("fallback_text") or "").strip()
            if extra_parts and fallback_text:
                raw_thread = ctx_dict.get("tell_thread")
                target_tid = int(raw_thread) if isinstance(raw_thread, (int, str)) and str(raw_thread).isdigit() else None
                if task_id is not None:
                    row, delivered = await nijika_bridge.lock_watch_delivery(c, task_id)
                    if delivered or row is None or (row["bridge_status"] == "done" and raw_status != "done"):
                        return None
                watch_pid = str(ctx_dict.get("persona_id") or "").strip()
                if watch_pid and watch_pid != persona_runtime.PRIMARY_PERSONA_ID:
                    dkey = persona_runtime.make_delivery_key(
                        persona_id=watch_pid, task_id=task_id, explicit_key=str(ctx_dict.get("delivery_key") or ""),
                        sender="t3_workshop", job="t3_watch_update",
                    )
                    rec = await persona_runtime.deliver_persona_callback(
                        c, sealer, persona_id=watch_pid, delivery_key=dkey, text=fallback_text,
                        origin_thread_id=target_tid, origin_run_id=ctx_dict.get("origin_run_id"),
                        origin_message_id=ctx_dict.get("origin_message_id"), task_id=task_id,
                        exec_ref="t3_watch_waiting_fallback", extra_parts=extra_parts,
                    )
                    result = (
                        {"thread_id": rec["thread_id"], "message_id": rec["message_id"], "first": rec.get("first", ""), "persona_id": watch_pid}
                        if rec["status"] == "delivered" and rec.get("message_id") is not None
                        else None
                    )
                else:
                    eff_dkey = persona_runtime.canonical_callback_key(ctx_dict.get("delivery_key"))
                    if not await persona_runtime.guard_primary_callback_once(c, eff_dkey):
                        return None
                    result = await eff_post(
                        c, sealer, text=fallback_text, thread_id=target_tid,
                        allow_streaming_thread=True, allow_silence=False, extra_parts=extra_parts,
                    )
                    res_mid = int(result["message_id"]) if isinstance(result, dict) and result.get("message_id") is not None else (int(result) if isinstance(result, int) else None)
                    if result is not None and eff_dkey:
                        await c.execute(
                            """INSERT INTO her_reach_log(message_id, held, tell_class, sources, body, delivery_key, subject_key, state_hash)
                               VALUES ((SELECT id FROM chat_messages WHERE id = $1), '', 'other', '[]'::jsonb, '', $2, $3, '')
                               ON CONFLICT (delivery_key) WHERE delivery_key <> '' AND held = '' DO NOTHING""",
                            res_mid, eff_dkey, str(ctx_dict.get("subject_key") or "")[:160],
                        )
                if result is not None and task_id is not None:
                    await c.execute(
                        """UPDATE nijika_inbox SET payload = jsonb_set(payload, '{context,fallback_delivered}', 'true')
                            WHERE id = $1""", task_id,
                    )
                return result
            return None
        delivered = raw_status == "done" and (
            told is not None or silent or (not ctx_dict.get("tell") and bool(reply_text.strip()))
        )
        # 主条保护（P1-R4）：需过 QA 门禁且面向主聊的完成回执，若本轮未向用户发出 QA 汇报（told is None，如静默退出/防撞中断且未触发 op='send' 升 rev），
        # 绝不写 delivered_sig 或 retire 销账，而是清掉 notified_sig 保留独立再验收机会（若本轮已 op='send' 升 rev，expected_rev 自动跳过不影响新 rev）。
        main_qa_unreported = _requires_qa_gate(ctx_dict) and bool(ctx_dict.get("tell")) and told is None
        eff_delivered = False if main_qa_unreported else delivered
        eff_retire = False if main_qa_unreported else bool(ctx_dict.get("retire_on_done"))
        if main_qa_unreported and task_id is not None:
            await c.execute(
                """UPDATE nijika_inbox
                   SET payload = jsonb_set(COALESCE(payload, '{}'::jsonb), '{context,qa_unreported}', 'true'::jsonb, true)
                   WHERE id = $1""",
                task_id,
            )
        # 完成回执若已写入聊天，聊天行锁先于盯梢锁。回收事务只取其中一种锁。
        if w_sig and env_id and tid_str and (not eff_delivered or w_status in ("completed", "failed")):
            await workshop_state.reset_watch_notified_sig(
                pool, env_id=env_id, thread_id=tid_str, expected_sig=w_sig, is_stall=(w_status == "stalled"),
                delivered=eff_delivered, retire=eff_retire,
                expected_rev=ctx_dict.get("watch_rev"), conn=c,
            )
        merged_watches = ctx_dict.get("merged_watches")
        if isinstance(merged_watches, list) and merged_watches:
            told_mid = int(told["message_id"]) if isinstance(told, dict) and told.get("message_id") is not None else None
            for mw in merged_watches:
                if not isinstance(mw, dict):
                    continue
                m_env = str(mw.get("environment_id") or "").strip()
                m_tid = str(mw.get("thread_id") or "").strip()
                m_sig = str(mw.get("watch_sig") or "").strip()
                m_st = str(mw.get("watch_status") or "completed").strip().lower()
                mw_needs_qa = _requires_qa_gate(mw)
                mw_delivered = False if mw_needs_qa else delivered
                mw_retire = False if mw_needs_qa else bool(mw.get("retire_on_done"))
                if m_sig and m_env and m_tid and (not mw_delivered or m_st in ("completed", "failed")):
                    await workshop_state.reset_watch_notified_sig(
                        pool, env_id=m_env, thread_id=m_tid, expected_sig=m_sig, is_stall=False,
                        delivered=mw_delivered, retire=mw_retire,
                        expected_rev=mw.get("watch_rev"), conn=c,
                    )
                if mw_delivered and told_mid is not None:
                    m_dkey = persona_runtime.canonical_callback_key(mw.get("delivery_key") or mw.get("watch_event_key"))
                    m_skey = str(mw.get("subject_key") or (f"t3:{m_env}:{m_tid}" if m_env and m_tid else "")).strip()[:160]
                    m_shash = str(mw.get("state_hash") or "").strip()[:64]
                    if m_dkey or m_skey:
                        await c.execute(
                            """INSERT INTO her_reach_log(message_id, held, tell_class, sources, body, delivery_key, subject_key, state_hash)
                               VALUES ($1, '', 'other', '[]'::jsonb, '', $2, $3, $4)
                               ON CONFLICT (delivery_key) WHERE delivery_key <> '' AND held = '' DO NOTHING""",
                            told_mid, m_dkey, m_skey, m_shash,
                        )
        return told

    if conn is not None:
        return await _run_in_tx(conn)
    async with pool.acquire() as c, c.transaction():
        return await _run_in_tx(c)


reserve_start_receipt = workshop_state.reserve_start_receipt
record_start_receipt = workshop_state.record_start_receipt
register_start_watch = workshop_state.register_start_watch


native_start_condition = nijika_bridge.bridge_lease.native_start_condition
background_condition = nijika_bridge.bridge_lease.background_condition


_CONDITION_TEXT = {"not_started": "接单后仍无实际运行证据", "failed": "执行已失败",
                   "stalled": "运行后长时间无新进展", "unknown": "设备状态或开工回执待核对"}


async def inspect_start_receipts(st, *, reconcile_start=None):
    """Existing workshop patrol, including turns that have no native thread yet."""
    pool = getattr(st, "pool", None)
    if pool is None or not getattr(st, "sealer", None):
        return 0
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        rows = await conn.fetch("""SELECT id,payload,timing,content,bridge_status,created_at,updated_at FROM nijika_inbox
            WHERE bridge_status <> 'cancelled' AND
            ((sender='subconscious' AND payload #>> '{context,observe_start}'='true'
               AND bridge_status IN ('pending','claimed','error')) OR timing ? 't3_starts')""")
    n = 0
    for row in rows:
        timing = nijika_bridge._json_dict(row["timing"])
        context = nijika_bridge._json_dict(row["payload"]).get("context", {})
        findings = {}
        if context.get("observe_start"):
            condition, _ = background_condition(row, now)
            if condition:
                findings["background"] = condition
        for key, entry in timing.get("t3_starts", {}).items():
            if entry.get("observed") or entry.get("outcome") == "cancelled":
                continue
            if entry.get("outcome") == "failed" and not entry.get("thread_id"):
                findings[key] = "failed"
                continue
            when = workshop_state._parse_dt(entry["requested"])
            if now - when < workshop_state.WATCH_SEND_GRACE:
                continue
            env, thread = entry.get("environment", ""), entry.get("thread_id", "")
            if not thread:
                project, title = json.loads(st.sealer.open(entry["description"]))
                found = await reconcile_start(st, env, key, project, title, when) if callable(reconcile_start) else None
                if not found:
                    findings[key] = "unknown"
                    continue
                env, thread = found["environment_id"], found["thread_id"]
                await record_start_receipt(st, row["id"], key, {"environment":env, "thread_id":thread})
                entry = {**entry, "environment":env, "thread_id":thread}
            if not entry.get("registered") and "watch" in entry:
                async with pool.acquire() as conn:
                    still_active = await nijika_bridge.bridge_lease.start_thread_active(conn, env, thread)
                if still_active:
                    project, title = json.loads(st.sealer.open(entry["description"]))
                    await register_start_watch(st, row["id"], key, env_id=env, thread_id=thread,
                                               project=project, title=title, **json.loads(st.sealer.open(entry["watch"])))
            async with pool.acquire() as conn:
                condition = await native_start_condition(conn, entry, now)
            if condition in ("observed", "cancelled"):
                fields = {"observed":True} if condition == "observed" else {"outcome":"cancelled"}
                await record_start_receipt(st, row["id"], key, fields)
            elif condition:
                findings[key] = condition
        for key, condition in findings.items():
            async with pool.acquire() as conn, conn.transaction():
                current = await conn.fetchrow("SELECT bridge_status,timing,created_at,updated_at FROM nijika_inbox WHERE id=$1 FOR UPDATE", row["id"])
                if not current or current["bridge_status"] == "cancelled":
                    break
                state = nijika_bridge._json_dict(current["timing"])
                live = (background_condition(current, now)[0] if key == "background"
                        else await native_start_condition(conn, state.get("t3_starts", {}).get(key), now))
                if live != condition:
                    continue
                notices = nijika_bridge._json_dict(current["timing"]).get("start_notices", {})
                if notices.get(key) == condition:
                    continue
                notices[key] = condition
                await conn.execute("UPDATE nijika_inbox SET timing=COALESCE(timing,'{}'::jsonb) || jsonb_build_object('start_notices',$2::jsonb) WHERE id=$1",
                                   row["id"], notices)
                entry = state.get("t3_starts", {}).get(key, {})
                watch = json.loads(st.sealer.open(entry["watch"])) if entry.get("watch") else {}
                tid = watch.get("tell_thread") or context.get("tell_thread")
                project, title = json.loads(st.sealer.open(entry["description"])) if entry.get("description") else ("", "")
                raw_excerpt = nijika_bridge._open_text(st.sealer, row["content"])
                env, thread = entry.get("environment", ""), entry.get("thread_id", "")
                # Key the *notice*, not the commission. A successful chat post records
                # this exact key in her_reach_log; silent completions do not.
                notice = {}
                if not thread and tid and watch.get("origin") == "chat":
                    notice["delivery_key"] = nijika_bridge.bridge_lease.launch_notice_key(
                        st.sealer, row["id"], key, condition)
                await nijika_bridge.enqueue_task(conn, st.sealer, task_kind="agent_note", sender="t3_workshop",
                    job="start_receipt", prompt=nijika_bridge.bridge_lease.format_start_receipt_prompt(
                        task_id=row["id"], condition_text=_CONDITION_TEXT[condition], env=env, thread=thread,
                        project=project, title=title, raw_content=raw_excerpt),
                    context={**notice, "origin_task_id": row["id"], "receipt_key": key, "condition": condition,
                             **await nijika_bridge.bridge_lease.start_receipt_anchor(conn, row["id"], tid),
                             "environment_id": env, "thread_id": thread,
                             "tell": bool(tid and (watch.get("origin") == "chat" or context.get("tell"))),
                             "tell_thread": tid, "push_public": False,
                             "wake": {"trusted_input": False, "allow_silence": True}})
                n += 1
    if n:
        nijika_bridge.notify_inbox_wakeup()
    return n


async def reap_orphaned_t3_watch_tasks(pool: Any, sealer: Any, *, idle_sec: int = 180) -> int:
    """逐条回收：待拍板事务只补发聊天，其他回传事务只复位盯梢。"""
    if pool is None or sealer is None:
        return 0
    eligible = """SELECT i.id FROM nijika_inbox i
            WHERE i.id > $1 AND ($4::bigint IS NULL OR i.id = $4) AND i.sender = 't3_workshop' AND (
                (i.bridge_status = 'claimed'
                 AND greatest(i.claimed_at, i.updated_at,
                              NULLIF(i.timing->>'last_heartbeat_at', '')::timestamptz)
                     < now() - make_interval(secs => $2)
                 AND NOT EXISTS (
                     SELECT 1 FROM nijika_bridge_state b
                      WHERE b.id = 1 AND b.busy_task_id = i.id
                        AND b.last_seen_at >= now() - make_interval(secs => $3)))
                OR (i.bridge_status = 'error'
                    AND i.created_at > now() - interval '6 hours'
                    AND i.payload->'context'->>'watch_status' = 'waiting'
                    AND i.payload->'context'->>'tell' = 'true'
                    AND jsonb_array_length(COALESCE(i.payload->'context'->'extra_parts', '[]'::jsonb)) > 0
                    AND i.payload->'context'->>'fallback_text' <> ''
                    AND COALESCE(i.payload->'context'->>'fallback_delivered', 'false') <> 'true')
            )
            ORDER BY i.id LIMIT 1"""
    count = last_id = 0
    async with pool.acquire() as conn:
        while True:
            async with conn.transaction():
                args = (last_id, float(idle_sec), float(nijika_bridge.ONLINE_WINDOW_SEC))
                candidate = await conn.fetchval(eligible, *args, None)
                if candidate is None:
                    return count
                last_id = int(candidate)
                row, delivered = await nijika_bridge.lock_watch_delivery(conn, last_id)
                if row is None or not await conn.fetchval(eligible, *args, last_id):
                    continue
                if row["bridge_status"] == "claimed":
                    await conn.execute(
                        """UPDATE nijika_inbox SET bridge_status='error', replied_at=now(),
                                  error='工坊回传认领后未在时限内完成，已自动回收重试' WHERE id=$1""",
                        last_id,
                    )
                p = nijika_bridge._json_dict(row["payload"])
                ctx = p.get("context") if isinstance(p.get("context"), dict) else p
                if not delivered:
                    await on_t3_watch_task_complete(
                        pool, sealer, ctx_dict=ctx, raw_status="error", told=None, task_id=last_id, conn=conn
                    )
                count += 1


def _resolve_workshop_goto_target(
    watch: dict[str, Any],
    thread_id: str,
    env_id: str,
) -> tuple[str, str]:
    """解析工坊回执跳转目标 (thread_id, env_id)。

    全 Kettu 架构下不再剥离 Kettu 回执的直达参数：
    - 常规会话盯梢直接使用 (thread_id, env_id)；
    - Kettu 多步交付单按「当前 session → 终态 terminal_session → 最近有效步骤 → 总览("")」解析，
      对脏字段/非字符串安全降级，且 blocked 终态不误跳到较早通过的前序步骤或虚假根单号。
    """
    tid = thread_id.strip() if isinstance(thread_id, str) else ""
    eid = env_id.strip() if isinstance(env_id, str) else ""
    rp = watch.get("review_policy") if isinstance(watch, dict) else None
    delivery = rp.get("delivery") if isinstance(rp, dict) else None
    if isinstance(delivery, dict) and delivery.get("engine") == "kettu":
        init_req = delivery.get("initial_request").strip() if isinstance(delivery.get("initial_request"), str) else ""
        phase = delivery.get("phase").strip() if isinstance(delivery.get("phase"), str) else ""

        def _valid_sid(raw: Any) -> str:
            if not isinstance(raw, str):
                return ""
            val = raw.strip()
            return val if (val and val != init_req) else ""

        resolved = _valid_sid(delivery.get("session")) or _valid_sid(delivery.get("terminal_session"))
        if not resolved:
            raw_steps = delivery.get("steps")
            if isinstance(raw_steps, list):
                for step in reversed(raw_steps):
                    if not isinstance(step, dict):
                        continue
                    st_tid = _valid_sid(step.get("thread"))
                    if not st_tid:
                        continue
                    if phase != "blocked" or step.get("result") == "blocked":
                        resolved = st_tid
                    break
        if resolved:
            tid = resolved
        elif (init_req and tid == init_req) or phase == "blocked":
            tid = ""
    return tid, eid


async def wake_nijika_for_t3_watch(
    st: Any,
    *,
    env_id: str,
    env_label: str,
    thread_id: str,
    project: str,
    title: str,
    status: str,
    summary: str,
    watch: dict[str, Any],
    sig: str,
    request: dict[str, Any] | None = None,
    detail_excerpt: str = "",
    changed_files: list[str] | None = None,
    changed_files_scope: str = "turn",
    endpoint: Any = None,
    run_id: str = "",
    image_attachments: list[dict[str, Any]] | None = None,
    stalled_minutes: int = 0,
    stall_activities: list[str] | None = None,
    stuck_verdict: Any = None,
    claim_watch: dict[str, Any] | None = None,
    diff_text: str = "",
    diff_truncated: bool = False,
    review_classification: dict[str, Any] | None = None,
    verify_facts: dict[str, Any] | None = None,
) -> bool:
    """虹夏经工坊发起/续盯的会话跑完、待确认、卡住或报错时，按单件事干净隔离回传给她（waiting 附一键选择卡，completed 附交付截图）。"""
    pool = getattr(st, "pool", None)
    sealer = getattr(st, "sealer", None)
    if pool is None or sealer is None:
        return False
    canon_sig = workshop_state._canonical_watch_sig(sig)
    event_id = json.dumps((env_id, thread_id, canon_sig), separators=(",", ":"))
    sess_key = f"t3w:{hashlib.sha256(event_id.encode()).hexdigest()[:32]}"
    is_det_stuck = stuck_verdict is not None and getattr(stuck_verdict, "stuck", False)
    status_zh = {
        "completed": "已跑完",
        "waiting": "卡在待确认提问",
        "failed": "运行出错",
        "stalled": (
            f"检测到疑似死循环（{stuck_verdict.reason or '连续空转无进展'}）"
            if is_det_stuck
            else f"已停滞约 {stalled_minutes or 20} 分钟无新进展"
        ),
    }.get(status, status)
    origin = str(watch.get("origin") or "chat")
    tell_thread = watch.get("tell_thread")
    run_no = workshop_state.run_ordinal(run_id)
    run_word = f"第 {run_no} 轮" if run_no else "本轮"
    goto_part: dict[str, Any] = {"type": "goto", "page": "workshop", "label": "工坊"}
    goto_tid, goto_eid = _resolve_workshop_goto_target(watch, thread_id, env_id)
    if goto_tid:
        goto_part["thread_id"] = goto_tid
    else:
        goto_part["overview"] = True
    if goto_eid:
        goto_part["env_id"] = goto_eid
    extra_parts: list[dict[str, Any]] = []
    widget_card = (
        build_t3_chat_widget(
            env_id=env_id, env_label=env_label, thread_id=thread_id, project=project, title=title, request=request,
        )
        if status == "waiting" and origin == "chat"
        else None
    )
    prepared_images: list[dict[str, Any]] = []
    delivered_images: list[dict[str, Any]] = []
    if status == "completed" and origin == "chat" and image_attachments:
        # 先做轻量无锁预检：明显重复或盯梢已变化时提前退出，避免无意义的解码与孤儿 chat_files
        async with pool.acquire() as pre_conn:
            if claim_watch is not None:
                cw_now_pre = claim_watch.get("now_utc") or datetime.now(timezone.utc)
                pre_ws = await workshop_state._load_nijika_watches(pre_conn, cw_now_pre)
                pre_rec = pre_ws.get(str(claim_watch.get("watch_key") or ""))
                pre_sig_field = "stall_notified_sig" if bool(claim_watch.get("is_stall")) else "notified_sig"
                if (
                    pre_rec is None
                    or pre_rec.get("stop_requested")
                    or int(pre_rec.get("rev") or 0) != int(claim_watch.get("expected_rev") or 0)
                    or workshop_state._watch_sig_same(str(pre_rec.get(pre_sig_field) or ""), canon_sig)
                ):
                    return False
            pre_attempts = await pre_conn.fetchrow(
                """SELECT count(*) FILTER (WHERE created_at > now() - interval '24 hours') AS recent_total,
                          bool_or(bridge_status IN ('pending', 'claimed')
                                  OR (bridge_status = 'done' AND COALESCE(reply, '') <> ''
                                      AND COALESCE(payload #>> '{context,qa_unreported}', 'false') <> 'true')
                                  OR payload #>> '{context,fallback_delivered}' = 'true') AS in_progress_or_delivered
                   FROM nijika_inbox
                   WHERE sender = 't3_workshop'
                     AND (
                         payload #>> '{context,watch_event_key}' = $1
                         OR (
                             payload->'context'->>'environment_id' = $2
                             AND payload->'context'->>'thread_id' = $3
                             AND (
                                 payload->'context'->>'watch_sig' = $4
                                 OR payload->'context'->>'watch_sig' LIKE $4 || ':%'
                             )
                         )
                     )""",
                sess_key, env_id, thread_id, canon_sig,
            )
            if pre_attempts["in_progress_or_delivered"] or pre_attempts["recent_total"] >= 3:
                return False
        prepared_images = await _prepare_t3_chat_images(st, endpoint, image_attachments)
        delivered_images = [{"type": "image", "file_id": it["file_id"], "name": it["name"]} for it in prepared_images]
        extra_parts.extend(delivered_images)
    full_question = bool(
        status == "waiting" and origin == "chat" and widget_card is None and request and request.get("request_id")
        and not request.get("user_only") and not workshop_state.is_approval_request(request)
        and request.get("response_capability") not in ("none", "unsupported", "user_only", "readonly")
        and request.get("questions")
    )
    if full_question:
        goto_part["label"] = "在工坊查看完整问题"
    if widget_card is not None:
        extra_parts.append(widget_card)
    if origin == "chat":
        extra_parts.append(goto_part)

    fallback_text = ""
    q_lines: list[str] = []
    rev_guidance = ""
    updated_rp: dict[str, Any] | None = None
    if status == "waiting" and widget_card is not None:
        if request and isinstance(request.get("questions"), list) and request["questions"]:
            for idx, q in enumerate(request["questions"][:4], 1):
                q_opts = " / ".join(str(o) for o in (q.get("options") or [])[:5])
                q_lines.append(f"{idx}. {q.get('question', '')}" + (f"（选项：{q_opts}）" if q_opts else ""))
        elif summary:
            q_lines.append(summary[:280])
        fallback_text = f"【{project} · {title[:24]}】卡在待确认提问，直接在下面点一下我帮你传回去继续跑。"
    elif status == "completed" and not (watch.get("review_policy") or {}).get("delivery"):
        rev_guidance, updated_rp = workshop_review.build_watch_completion_guidance(
            project=project, watch=watch, changed_files=changed_files, diff_text=diff_text,
            diff_truncated=diff_truncated, precomputed_classification=review_classification,
            detail_excerpt=detail_excerpt, verify_facts=verify_facts,
        )

    qa_round = int(watch.get("qa_rework_round") or 0)
    is_delivery = bool((watch.get("review_policy") or {}).get("delivery"))
    qa_verified = bool(watch.get("qa_verified"))
    needs_qa_gate = bool(status == "completed" and not is_delivery and not qa_verified)
    note_prompt, envelope_meta = render_t3_watch_envelope(
        status=status,
        env_id=env_id,
        env_label=env_label,
        thread_id=thread_id,
        project=project,
        title=title,
        run_word=run_word,
        run_id=run_id,
        status_zh=status_zh,
        summary=summary,
        detail_excerpt=detail_excerpt,
        changed_files=changed_files,
        changed_files_scope=changed_files_scope,
        rev_guidance=rev_guidance,
        delivered_image_count=len(delivered_images),
        q_lines=q_lines,
        stalled_minutes=stalled_minutes,
        stall_activities=stall_activities,
        stuck_verdict=stuck_verdict,
        has_widget=(widget_card is not None),
        verify_facts=verify_facts,
        qa_rework_round=qa_round,
    )
    envelope_meta["needs_qa_gate"] = needs_qa_gate

    if full_question:
        fallback_text = f"【{project} · {title[:24]}】有待答问题。请打开工坊核对完整题目和选项后作答。"
    must_deliver = bool(status == "waiting" and (widget_card is not None or full_question))
    if is_delivery and sig.startswith("delivery:"):
        must_deliver = True
        fallback_text = f"{project} · {title[:36]}：{summary[:180]}"
    tier = str((updated_rp or {}).get("tier") or "")
    has_code_changes = bool(changed_files or (diff_text and diff_text.strip()))
    need_deep = bool(tier in ("high", "medium") or (status == "completed" and (has_code_changes or origin == "chat")))
    hydrated_fast = bool(must_deliver or (status == "completed" and detail_excerpt and not need_deep) or status == "stalled")
    state_hash = hashlib.sha256(
        f"{status}|{canon_sig}|{(detail_excerpt or summary or '').strip()[:400]}".encode("utf-8")
    ).hexdigest()[:24]
    ctx: dict[str, Any] = {
        "lane": "bg",
        "environment_id": env_id,
        "thread_id": thread_id,
        "project": project,
        "item_title": title[:80],
        "watch_sig": canon_sig,
        **({"owner_relay": watch["owner_relay"]} if watch.get("owner_relay") else {}),
        "watch_event_key": sess_key,
        "watch_status": status,
        **({"qa_rework_round": qa_round} if (qa_round or status == "completed") else {}),
        **({"qa_verified": True} if qa_verified else {}),
        **({"needs_qa_gate": needs_qa_gate} if status == "completed" else {}),
        **({"is_delivery": True} if is_delivery else {}),
        "delivery_key": sess_key,
        "subject_key": f"t3:{env_id}:{thread_id}"[:160],
        "state_hash": state_hash,
        "envelope": envelope_meta,
        **({"watch_rev": claim_watch["expected_rev"], "retire_on_done": claim_watch["retire_on_done"]} if claim_watch else {}),
        "tell": origin == "chat",
        "push_public": must_deliver,
        "wake": {"allow_silence": not must_deliver},
        **({"fallback_text": fallback_text} if fallback_text else {}),
        **({"effort": "low"} if hydrated_fast else {}),
        **({"extra_parts": extra_parts} if extra_parts else {}),
    }
    if origin == "chat" and isinstance(tell_thread, int):
        ctx["tell_thread"] = tell_thread
    if watch.get("commission_message_id"):
        ctx["commission_message_id"] = watch["commission_message_id"]
    if watch.get("persona_id"):
        ctx["persona_id"] = str(watch["persona_id"])
    if isinstance(watch.get("origin_run_id"), int):
        ctx["origin_run_id"] = int(watch["origin_run_id"])
    if isinstance(watch.get("origin_message_id"), int):
        ctx["origin_message_id"] = int(watch["origin_message_id"])
    async with pool.acquire() as conn, conn.transaction():
        cur_ws: dict[str, dict[str, Any]] | None = None
        if claim_watch is not None:
            await workshop_state._lock_nijika_watches(conn)
            cw_now = claim_watch.get("now_utc") or datetime.now(timezone.utc)
            cur_ws = await workshop_state._load_nijika_watches(conn, cw_now)
            w_key = str(claim_watch.get("watch_key") or "")
            exp_rev = int(claim_watch.get("expected_rev") or 0)
            is_stall_cw = bool(claim_watch.get("is_stall"))
            sig_field = "stall_notified_sig" if is_stall_cw else "notified_sig"
            cur_rec = cur_ws.get(w_key)
            if (
                cur_rec is None
                or cur_rec.get("stop_requested")
                or int(cur_rec.get("rev") or 0) != exp_rev
                or workshop_state._watch_sig_same(str(cur_rec.get(sig_field) or ""), canon_sig)
            ):
                return False
        attempts = await conn.fetchrow(
            """SELECT count(*) FILTER (WHERE created_at > now() - interval '24 hours') AS recent_total,
                      bool_or(bridge_status IN ('pending', 'claimed')
                              OR (bridge_status = 'done' AND COALESCE(reply, '') <> ''
                                  AND COALESCE(payload #>> '{context,qa_unreported}', 'false') <> 'true')
                              OR payload #>> '{context,fallback_delivered}' = 'true') AS in_progress_or_delivered
               FROM nijika_inbox
               WHERE sender = 't3_workshop'
                 AND (
                     payload #>> '{context,watch_event_key}' = $1
                     OR (
                         payload->'context'->>'environment_id' = $2
                         AND payload->'context'->>'thread_id' = $3
                         AND (
                             payload->'context'->>'watch_sig' = $4
                             OR payload->'context'->>'watch_sig' LIKE $4 || ':%'
                         )
                     )
                 )""",
            sess_key, env_id, thread_id, canon_sig,
        )
        if attempts["in_progress_or_delivered"] or attempts["recent_total"] >= 3:
            return False
        if prepared_images:
            persisted_imgs = await _persist_prepared_t3_chat_images(conn, st, prepared_images)
            if len(persisted_imgs) != len(prepared_images):
                kept_fids = {str(p.get("file_id") or "") for p in persisted_imgs}
                filtered_parts = [
                    p for p in (ctx.get("extra_parts") or [])
                    if not (isinstance(p, dict) and p.get("type") == "image" and str(p.get("file_id") or "") not in kept_fids)
                ]
                if filtered_parts:
                    ctx["extra_parts"] = filtered_parts
                else:
                    ctx.pop("extra_parts", None)
                note_prompt, envelope_meta = render_t3_watch_envelope(
                    status=status,
                    env_id=env_id,
                    env_label=env_label,
                    thread_id=thread_id,
                    project=project,
                    title=title,
                    run_word=run_word,
                    run_id=run_id,
                    status_zh=status_zh,
                    summary=summary,
                    detail_excerpt=detail_excerpt,
                    changed_files=changed_files,
                    changed_files_scope=changed_files_scope,
                    rev_guidance=rev_guidance,
                    delivered_image_count=len(persisted_imgs),
                    q_lines=q_lines,
                    stalled_minutes=stalled_minutes,
                    stall_activities=stall_activities,
                    stuck_verdict=stuck_verdict,
                    has_widget=(widget_card is not None),
                    verify_facts=verify_facts,
                    qa_rework_round=qa_round,
                )
                envelope_meta["needs_qa_gate"] = needs_qa_gate
                ctx["envelope"] = envelope_meta
        if status in ("completed", "stalled"):
            # 跳过正被领取或结案的旧任务，盯梢锁内不等待收件箱行锁。
            await conn.execute(
                """UPDATE nijika_inbox SET bridge_status='cancelled', replied_at=now(), error='已被更新的工坊进展替代'
                    WHERE id IN (
                        SELECT id FROM nijika_inbox
                         WHERE sender='t3_workshop' AND bridge_status='pending'
                           AND payload->'context'->>'environment_id'=$1
                           AND payload->'context'->>'thread_id'=$2
                           AND payload->'context'->>'watch_status' IN ('completed', 'stalled')
                         FOR UPDATE SKIP LOCKED
                    )""",
                env_id, thread_id,
            )
        await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="agent_note",
            prompt=note_prompt,
            sender="t3_workshop",
            priority="normal",
            job=("t3_watch_stall" if status == "stalled" else "t3_watch_update"),
            session_id=sess_key,
            persist_history=True,
            context=ctx,
        )
        if claim_watch is not None and cur_ws is not None:
            w_key = str(claim_watch.get("watch_key") or "")
            is_stall_cw = bool(claim_watch.get("is_stall"))
            cw_now = claim_watch.get("now_utc") or datetime.now(timezone.utc)
            last_sum = str(claim_watch.get("last_summary") or "")[:220]
            last_run = str(claim_watch.get("last_run_id") or "")
            if is_stall_cw:
                cur_ws[w_key]["stall_notified_sig"] = canon_sig
                cur_ws[w_key]["last_status"] = "stalled"
                if claim_watch.get("last_stuck_activity_id"):
                    cur_ws[w_key]["last_stuck_activity_id"] = str(claim_watch["last_stuck_activity_id"])
                if last_sum:
                    cur_ws[w_key]["last_summary"] = last_sum
                    cur_ws[w_key]["last_run_id"] = last_run
            else:
                cur_ws[w_key]["notified_sig"] = canon_sig
                cur_ws[w_key]["last_status"] = str(claim_watch.get("last_status") or status)
                cur_ws[w_key]["updated_at"] = workshop_state._iso(cw_now)
                if last_sum:
                    cur_ws[w_key]["last_summary"] = last_sum
                    cur_ws[w_key]["last_run_id"] = last_run
                if isinstance(claim_watch.get("review_policy"), dict):
                    cur_ws[w_key]["review_policy"] = claim_watch["review_policy"]
            await workshop_state._save_nijika_watches(conn, cur_ws)
    nijika_bridge.notify_inbox_wakeup()
    return True


def _sig_completed_dt(sig: str) -> datetime | None:
    canon = workshop_state._canonical_watch_sig(sig)
    if not canon.startswith(("completed:", "failed:")):
        return None
    ts_part = canon.split(":", 1)[1].strip()
    if not ts_part or ts_part.startswith("h:"):
        return None
    return workshop_state._parse_dt(ts_part + "+00:00" if ("+" not in ts_part and not ts_part.endswith("Z")) else ts_part)


async def _is_stale_t3_watch_item(conn: Any, row_id: int, ctx: dict[str, Any]) -> str | None:
    """认领前核对 t3_threads 最新真实终态与队列更新条目：已归档或已被更新轮次推进的中间进展直接淘汰。"""
    env_id = str(ctx.get("environment_id") or "").strip()
    tid = str(ctx.get("thread_id") or "").strip()
    if not env_id or not tid:
        return None
    newer_id = await conn.fetchval(
        """SELECT id FROM nijika_inbox
           WHERE sender = 't3_workshop' AND job = 't3_watch_update'
             AND bridge_status = 'pending' AND id > $1
             AND payload->'context'->>'environment_id' = $2
             AND payload->'context'->>'thread_id' = $3
             AND payload->'context'->>'watch_status' IN ('completed', 'failed')
           LIMIT 1""",
        int(row_id), env_id, tid,
    )
    if newer_id is not None:
        return f"已被更新的工坊回执 #{int(newer_id)} 替代"
    th = await conn.fetchrow(
        "SELECT status, archived, last_run_completed_at FROM t3_threads WHERE environment_id = $1 AND thread_id = $2",
        env_id, tid,
    )
    if th is None:
        return None
    if bool(th["archived"]):
        return "工坊会话已归档，无需再播报旧回执"
    sig_dt = _sig_completed_dt(str(ctx.get("watch_sig") or ""))
    live_done = th["last_run_completed_at"]
    if sig_dt is not None and live_done is not None:
        if live_done.tzinfo is None:
            live_done = live_done.replace(tzinfo=timezone.utc)
        if (live_done - sig_dt).total_seconds() > 2.0:
            return "已被更新的工坊完成轮次替代"
    return None


async def prepare_t3_watch_claim(conn: Any, sealer: Any, row: Any, ctx: dict[str, Any]) -> dict[str, Any] | None:
    """认领工坊回执前：淘汰过时中间进展；若同对话积压 >= 2 条普通已完成/失败回执，合并成 1 条总汇报发给虹夏。
    待拍板 waiting 选择卡与强制直达任务永不合批，原样立刻放行。
    """
    if row["job"] == "start_receipt":
        valid = await nijika_bridge.bridge_lease.current_start_receipt(conn, sealer, row, ctx)
        return None if valid else {"action":"skip","reason":"原任务已取消、转交或状态已变化"}
    if await workshop_state.obsolete_owner_watch(conn, ctx, sealer=sealer):
        return {"action": "skip", "reason": "原委托已停止、改口或转交"}
    if str(row["sender"] or "") != "t3_workshop" or str(row["job"] or "") != "t3_watch_update":
        return None
    w_status = str(ctx.get("watch_status") or "").strip().lower()
    wake_cfg = ctx.get("wake") if isinstance(ctx.get("wake"), dict) else {}
    if w_status not in ("completed", "failed") or wake_cfg.get("allow_silence", True) is False:
        return None

    stale_reason = await _is_stale_t3_watch_item(conn, int(row["id"]), ctx)
    if stale_reason:
        return {"action": "skip", "reason": stale_reason}

    def _open_prompt(raw: Any) -> str:
        s = str(raw or "")
        if not s:
            return ""
        if sealer is not None and s.startswith("enc:"):
            try:
                return sealer.open(s)
            except Exception:  # noqa: BLE001
                return ""
        return s

    # Each direct commission needs its own delivery key, original quote and final revision check.
    if ctx.get("commission_message_id"):
        return None
    main_prompt = _open_prompt(row["content"])
    # 未走完独立真机 QA 验收关的完成回执严禁作为主条发起合批，避免丢掉真机验收关并误销账。
    if _requires_qa_gate(ctx, main_prompt):
        return None
    tell_tid = ctx.get("tell_thread")
    tell_tid_str = str(tell_tid) if tell_tid is not None else ""
    row_persona = str((row["persona_id"] if "persona_id" in row and row["persona_id"] else None) or ctx.get("persona_id") or "nijika")
    peers = await conn.fetch(
        """SELECT * FROM nijika_inbox
           WHERE sender = 't3_workshop' AND job = 't3_watch_update'
             AND bridge_status = 'pending' AND id > $1
             AND payload #>> '{context,commission_message_id}' IS NULL
             AND payload->'context'->>'watch_status' IN ('completed', 'failed')
             AND COALESCE(payload->'context'->>'needs_qa_gate', 'false') <> 'true'
             AND COALESCE(payload->'context'->'wake'->>'allow_silence', 'true') <> 'false'
             AND COALESCE(payload->'context'->>'tell', 'false') = $2
             AND COALESCE(payload->'context'->>'tell_thread', '') = $3
             AND COALESCE(persona_id, 'nijika') = $4
           ORDER BY id ASC
           LIMIT 12
           FOR UPDATE SKIP LOCKED""",
        int(row["id"]),
        "true" if ctx.get("tell") else "false",
        tell_tid_str,
        row_persona,
    )
    if not peers:
        return None

    valid_peers: list[tuple[Any, dict[str, Any], str]] = []
    seen_threads: set[tuple[str, str]] = {(str(ctx.get("environment_id") or ""), str(ctx.get("thread_id") or ""))}
    for pr in peers:
        p_payload = pr["payload"] if isinstance(pr["payload"], dict) else (json.loads(pr["payload"]) if isinstance(pr["payload"], str) and pr["payload"].strip() else {})
        p_ctx = p_payload.get("context") if isinstance(p_payload.get("context"), dict) else p_payload
        p_prompt = _open_prompt(pr["content"])
        if _requires_qa_gate(p_ctx, p_prompt):
            continue
        p_stale = await _is_stale_t3_watch_item(conn, int(pr["id"]), p_ctx)
        key_pair = (str(p_ctx.get("environment_id") or ""), str(p_ctx.get("thread_id") or ""))
        if p_stale or (key_pair[0] and key_pair[1] and key_pair in seen_threads):
            await conn.execute(
                "UPDATE nijika_inbox SET bridge_status = 'cancelled', replied_at = now(), error = $2 WHERE id = $1",
                int(pr["id"]),
                p_stale or "同会话重复积压回执已折叠",
            )
            continue
        if key_pair[0] and key_pair[1]:
            seen_threads.add(key_pair)
        valid_peers.append((pr, p_ctx, p_prompt))
        if len(valid_peers) >= 7:
            break

    if not valid_peers:
        return None

    envelope_items: list[tuple[dict[str, Any], str]] = [(ctx, main_prompt)]
    merged_meta: list[dict[str, Any]] = []
    merged_widgets: list[dict[str, Any]] = []
    merged_images: list[dict[str, Any]] = []
    per_item_images: list[int] = []
    any_non_low_effort = str(ctx.get("effort") or "") != "low"

    def _collect_item_images(task_no: int, item_c: dict[str, Any]) -> int:
        kept = 0
        proj_tag = str((item_c.get("envelope") or {}).get("project") or item_c.get("project") or "工坊")[:16]
        for ep_item in (item_c.get("extra_parts") if isinstance(item_c.get("extra_parts"), list) else []):
            if not isinstance(ep_item, dict):
                continue
            ptype = str(ep_item.get("type") or "")
            if ptype in ("", "goto"):
                continue
            if ptype in ("widget", "suggestions"):
                merged_widgets.append(dict(ep_item))
                continue
            if len(merged_images) >= 6:
                continue
            tagged = dict(ep_item)
            if ptype == "image":
                orig_n = str(tagged.get("name") or "screenshot.png")
                tagged["name"] = f"[#{task_no} {proj_tag}] {orig_n}"[:140]
            merged_images.append(tagged)
            kept += 1
        return kept

    per_item_images.append(_collect_item_images(1, ctx))
    for peer_idx, (pr, p_ctx, p_prompt) in enumerate(valid_peers, 2):
        envelope_items.append((p_ctx, p_prompt))
        if str(p_ctx.get("effort") or "") != "low":
            any_non_low_effort = True
        per_item_images.append(_collect_item_images(peer_idx, p_ctx))
        merged_meta.append({
            "task_id": int(pr["id"]), "environment_id": str(p_ctx.get("environment_id") or ""),
            "thread_id": str(p_ctx.get("thread_id") or ""), "watch_sig": str(p_ctx.get("watch_sig") or ""),
            "watch_status": str(p_ctx.get("watch_status") or "completed"), "watch_rev": p_ctx.get("watch_rev"),
            "retire_on_done": bool(p_ctx.get("retire_on_done")), "watch_event_key": str(p_ctx.get("watch_event_key") or ""),
            "delivery_key": str(p_ctx.get("delivery_key") or p_ctx.get("watch_event_key") or ""),
            "subject_key": str(p_ctx.get("subject_key") or ""), "state_hash": str(p_ctx.get("state_hash") or ""),
            **({"qa_verified": True} if p_ctx.get("qa_verified") else {}),
            **({"qa_passed": True} if p_ctx.get("qa_passed") else {}),
            **({"is_delivery": True} if p_ctx.get("is_delivery") else {}),
            **({"needs_qa_gate": p_ctx.get("needs_qa_gate")} if "needs_qa_gate" in p_ctx else {}),
        })
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status='done', replied_at=now(), error=$2 WHERE id=$1",
            int(pr["id"]), f"已合并至工坊汇总回执 #{int(row['id'])}",
        )

    digest_prompt = merge_t3_watch_envelopes(envelope_items, per_item_images=per_item_images)
    new_ctx = dict(ctx)
    if any_non_low_effort:
        new_ctx.pop("effort", None)
    new_ctx["merged_watches"] = merged_meta
    final_parts = [*merged_widgets, *merged_images]
    if ctx.get("tell"):
        final_parts.append({"type": "goto", "page": "workshop", "label": "工坊总览"})
    if final_parts:
        new_ctx["extra_parts"] = final_parts
    else:
        new_ctx.pop("extra_parts", None)
    return {"action": "merge", "prompt": digest_prompt, "context": new_ctx}
