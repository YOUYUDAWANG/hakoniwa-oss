"""Request-local bridge identity, shared by the inbox and confirmation cards."""

import contextvars
import json
from typing import Any

from .auth import trusted_local_handoff_flags

_MCP_TURN_META: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "mcp_turn_meta", default=None
)


def set_mcp_turn_meta(meta: dict[str, Any] | None) -> contextvars.Token:
    """绑定当前异步请求任务的桥接回合元信息（task_id / run_id / lane），隔离并发车道。"""
    return _MCP_TURN_META.set(dict(meta) if isinstance(meta, dict) and meta else None)


def reset_mcp_turn_meta(token: contextvars.Token) -> None:
    """释放当前请求绑定的桥接回合元信息，防止在复用协程中泄漏。"""
    _MCP_TURN_META.reset(token)


def current_mcp_turn_meta() -> dict[str, Any] | None:
    m = _MCP_TURN_META.get()
    return m if isinstance(m, dict) else None


def _turn_ctx_from_dict(
    ctx: dict[str, Any], *, sender: str = "", trusted_local_key_ids: tuple[int, ...] = ()
) -> dict[str, Any]:
    actor = str(ctx.get("actor") or sender or "").strip()
    is_ext = sender.startswith("key:") or actor.startswith("key:")
    raw_sc = ctx.get("_caller_scopes", ctx.get("caller_scopes"))
    scopes = (
        frozenset(str(s) for s in raw_sc if isinstance(s, str) and s)
        if (is_ext and isinstance(raw_sc, list))
        else (frozenset() if is_ext else None)
    )
    wake = ctx.get("wake") if isinstance(ctx.get("wake"), dict) else {}
    trusted_local, tlk_id = trusted_local_handoff_flags(ctx, wake, scopes, trusted_local_key_ids)
    trusted = wake.get("trusted_input") is not False and (
        not is_ext
        or trusted_local
        or (sender == "subconscious" and wake.get("trusted_input") is True and "sealed" in (scopes or ()))
    )
    rc_id = str(ctx.get("relayed_consent_id") or "").strip() or None
    wsrc = str(wake.get("source") or "").strip().lower()
    return {
        "scope": str(ctx.get("scope") or "").strip().lower(),
        "actor": actor,
        "caller_scopes": scopes,
        "trusted_input": trusted,
        "trusted_local_handoff": trusted_local,
        "trusted_local_key_id": tlk_id,
        "relayed_consent_id": rc_id,
        "relayed_consent_verified": False,
        "relayed_consent_conflict": False,
        "wake_source": wsrc,
        "agent_chat": bool(ctx.get("agent_chat")),
        "no_observe": bool(ctx.get("no_observe") or wake.get("no_observe")),
    }


def _merge_turn_ctx(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    if not a:
        return b
    if not b:
        return a
    sa, sb = a.get("caller_scopes"), b.get("caller_scopes")
    sc = (sa & sb) if (sa is not None and sb is not None) else (sa if sa is not None else sb)
    both_ok = bool(a.get("trusted_input", True) and b.get("trusted_input", True))
    ag = bool(a.get("agent_chat") or b.get("agent_chat"))
    tlh = both_ok and not ag and bool(a.get("trusted_local_handoff") and b.get("trusted_local_handoff"))
    ra, rb = a.get("relayed_consent_id"), b.get("relayed_consent_id")
    rc_conflict = bool(
        a.get("relayed_consent_conflict")
        or b.get("relayed_consent_conflict")
        or (ra and rb and ra != rb)
        or ((ra or rb) and (a.get("actor") and b.get("actor") and a.get("actor") != b.get("actor")))
    )
    rc_id = (
        None
        if rc_conflict
        else (
            ra
            if ra == rb
            else (
                ra or rb
                if not (
                    a.get("caller_scopes") is not None
                    and b.get("caller_scopes") is not None
                    and (not ra or not rb)
                )
                else None
            )
        )
    )
    wsrc = (
        "inbound"
        if (a.get("wake_source") == "inbound" or b.get("wake_source") == "inbound")
        else (a.get("wake_source") or b.get("wake_source") or "")
    )
    return {
        "scope": "work"
        if (a.get("scope") == "work" or b.get("scope") == "work")
        else (a.get("scope") or b.get("scope") or ""),
        "actor": a.get("actor") or b.get("actor") or "",
        "caller_scopes": sc,
        "trusted_input": both_ok,
        "trusted_local_handoff": tlh,
        "trusted_local_key_id": a.get("trusted_local_key_id")
        if tlh and a.get("trusted_local_key_id") == b.get("trusted_local_key_id")
        else None,
        "relayed_consent_id": rc_id,
        "relayed_consent_verified": False,
        "relayed_consent_conflict": rc_conflict,
        "wake_source": wsrc,
        "agent_chat": ag,
        "no_observe": bool(a.get("no_observe") or b.get("no_observe")),
    }


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}
