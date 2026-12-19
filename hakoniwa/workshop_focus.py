"""按当前这条消息解析工坊会话。显式脱离引用或无目标时不跨窗口猜测。"""
from __future__ import annotations

from typing import Any

from . import nijika_bridge, presence
from .workshop_rules import (
    PROJECT_ALIASES,
    canon_project,
    canon_project_name,
    infer_project_from_thread,
)


def focus_line_for_subconscious(focus_ctx: dict[str, Any] | None) -> str:
    """供潜意识查办注入当前同看工坊会话提示。"""
    if not isinstance(focus_ctx, dict) or not focus_ctx.get("id"):
        return ""
    if str(focus_ctx.get("kind") or "").strip() != "t3_thread" and str(focus_ctx.get("collection") or "").strip() != "workshop":
        return ""
    title = str(focus_ctx.get("title") or "").strip()
    return f"当前同看工坊会话：thread_id={focus_ctx['id']}" + (f"（标题「{title}」）" if title else "")


async def focused_t3_thread(st: Any, *, turn_meta: dict[str, Any] | None = None) -> dict[str, str]:
    pool = getattr(st, "pool", None)
    if pool is None:
        return {}
    try:
        async with pool.acquire() as conn:
            # 1) 优先使用本轮随消息/工坊气泡/回传绑定的工坊上下文，防止多窗口并行聊天时被另一窗口的全局焦点劫持
            task_id = (turn_meta or {}).get("task_id")
            if isinstance(task_id, int):
                raw_payload = await conn.fetchval("SELECT payload FROM nijika_inbox WHERE id = $1", task_id)
                payload_d = nijika_bridge._json_dict(raw_payload)
                ctx_d = payload_d.get("context") if isinstance(payload_d.get("context"), dict) else {}
                fctx = ctx_d.get("focus_context") if isinstance(ctx_d.get("focus_context"), dict) else {}
                if fctx.get("domain") == "workshop_detached":
                    return {}
                fid = str(fctx.get("id") or "").strip()
                if fid and (
                    str(fctx.get("kind") or "").strip() == "t3_thread"
                    or str(fctx.get("collection") or "").strip() == "workshop"
                ):
                    fenv = str(fctx.get("env_id") or fctx.get("environment_id") or "").strip()
                    return {"thread_id": fid, "environment_id": fenv, "title": str(fctx.get("title") or "")}
                cscope = ctx_d.get("chat_scope") if isinstance(ctx_d.get("chat_scope"), dict) else {}
                if str(cscope.get("area") or "").strip().lower() == "workshop":
                    sobj = str(cscope.get("object") or "").strip()
                    return {"thread_id": sobj, "environment_id": str(cscope.get("env_id") or ""), "title": ""} if sobj else {}
                ctx_tid = str(ctx_d.get("thread_id") or "").strip()
                ctx_env = str(ctx_d.get("environment_id") or ctx_d.get("env_id") or "").strip()
                if ctx_tid and ctx_env:
                    return {"thread_id": ctx_tid, "environment_id": ctx_env, "title": str(ctx_d.get("item_title") or "")}
            # 2) 本轮未绑定特定工坊目标时，才回退到全局 presence 焦点
            snap = await presence.get_presence(conn)
            if not snap.get("stale") and snap.get("posture") == "workshop":
                fc = snap.get("focus_card") if isinstance(snap.get("focus_card"), dict) else {}
                tid = str(fc.get("id") or "").strip()
                if fc.get("kind") == "t3_thread" and tid:
                    fenv = str(fc.get("env_id") or fc.get("environment_id") or "").strip()
                    return {"thread_id": tid, "environment_id": fenv, "title": str(fc.get("title") or "")}
    except Exception:  # noqa: BLE001
        return {}
    return {}
