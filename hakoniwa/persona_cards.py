"""本人角色卡安装目录。卡片是密封数据，不是系统指令或工具授权。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock, context_builder, http_core, persona_runtime, portrait, task_artifacts, task_specialists
from .seal import Sealer
from .http_core import _body, _json, api, audit

MAX_CARD_BYTES = 65536
FIELDS = {"name": 64, "description": 4000, "personality": 2000, "scenario": 2000, "first_mes": 2000}


def owner_can_read(who: Any) -> bool:
    return getattr(who, 'kind', None) == 'owner' and getattr(who, 'via', None) != 'viewer'


async def can_read_thread(conn: Any, who: Any, thread_id: int | None = None, *, message_id: int | None = None) -> bool:
    if owner_can_read(who):
        return True
    if message_id is not None:
        thread_id = await conn.fetchval('SELECT thread_id FROM chat_messages WHERE id=$1', message_id)
    if thread_id is None:
        return True
    is_task = await conn.fetchval("SELECT thread_kind = 'task' FROM chat_threads WHERE id=$1", thread_id)
    if is_task:
        return False
    return not await conn.fetchval('SELECT 1 FROM persona_cards WHERE thread_id=$1', thread_id)


async def can_read_run(conn: Any, who: Any, run_id: int) -> bool:
    if owner_can_read(who):
        return True
    return not await conn.fetchval(
        """SELECT 1 FROM butler_runs r
           WHERE r.id=$1 AND (
               r.persona_id <> 'nijika'
               OR EXISTS (SELECT 1 FROM chat_threads t WHERE t.id=r.origin_thread_id AND t.thread_kind='task')
               OR EXISTS (SELECT 1 FROM chat_messages m JOIN persona_cards p ON p.thread_id=m.thread_id WHERE m.run_id=r.id)
               OR EXISTS (SELECT 1 FROM chat_messages m JOIN chat_threads t ON t.id=m.thread_id WHERE m.run_id=r.id AND t.thread_kind='task')
           ) LIMIT 1""",
        int(run_id),
    )


def parse_card(raw: bytes) -> tuple[str, dict[str, Any]]:
    if len(raw) > MAX_CARD_BYTES:
        raise ValueError("角色卡不能超过 64 KB")
    try:
        obj = json.loads(raw)
    except RecursionError as exc:
        raise ValueError("角色卡嵌套层数过多") from exc
    if not isinstance(obj, dict):
        raise ValueError("请选择 JSON 角色卡")
    data = obj.get("data", obj)
    if not isinstance(data, dict):
        raise ValueError("角色卡内容格式不正确")
    card: dict[str, Any] = {}
    for field, limit in FIELDS.items():
        val = data.get(field, "")
        if not isinstance(val, str) or len(val) > limit:
            raise ValueError(f"角色卡 {field} 格式或长度不正确")
        card[field] = val.strip()
    if not card["name"] or not card["description"]:
        raise ValueError("角色卡需要名字与角色介绍")
    cog = persona_runtime.extract_cognitive_profile(data)
    if cog:
        card["cognitive_profile"] = cog
    # Identity belongs to the host: never accept an external id, grants or executable fields.
    canonical = json.dumps(card, ensure_ascii=False, sort_keys=True)
    return "card_" + hashlib.sha256(canonical.encode()).hexdigest()[:24], card


async def _read_card(request: Request) -> bytes:
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_CARD_BYTES:
            raise ValueError("角色卡不能超过 64 KB")
    return bytes(raw)


def _view(row: Any) -> dict[str, Any]:
    card = json.loads(http_core.state.sealer.open(row["card_sealed"]))
    grants = list(row["granted_capabilities"]) if "granted_capabilities" in row and row["granted_capabilities"] else []
    clock_cid = str(getattr(http_core.state.settings, "persona_clock_card_id", "") or "")
    eff_grants = sorted(set(grants) | ({"clock"} if clock_cid and row["id"] == clock_cid else set()))
    return {
        "id": row["id"],
        "card": card,
        "status": row["status"],
        "runnable": http_core.state.settings.persona_preview_enabled and row["status"] == "active",
        "thread_id": row["thread_id"],
        "card_version": int(row["card_version"] if "card_version" in row and row["card_version"] else 1),
        "granted_capabilities": eff_grants,
        "updated_at": row["updated_at"].isoformat(),
    }


@api("sealed", owner_only=True)
async def list_cards(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    async with http_core.state.pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM persona_cards WHERE status <> 'archived' ORDER BY created_at, id")
    return _json(200, {
        "cards": [_view(row) for row in rows],
        "primary": "nijika",
        "runtime_available": http_core.state.settings.persona_preview_enabled,
        "available_capabilities": [
            {"id": k, "label": v["label"]} for k, v in persona_runtime.CAPABILITY_CATALOG.items()
        ],
    })


@api("sealed", owner_only=True)
async def install_card(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    pid, card = parse_card(await _read_card(request))
    sealed = http_core.state.sealer.seal(json.dumps(card, ensure_ascii=False))
    async with http_core.state.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """INSERT INTO persona_cards(id, card_sealed) VALUES ($1, $2)
               ON CONFLICT(id) DO UPDATE SET
                   status = CASE WHEN persona_cards.status='archived' THEN 'installed' ELSE persona_cards.status END,
                   thread_id = CASE WHEN persona_cards.status='archived' THEN NULL ELSE persona_cards.thread_id END,
                   granted_capabilities = CASE WHEN persona_cards.status='archived' THEN '{}'::text[] ELSE persona_cards.granted_capabilities END,
                   archived_at = CASE WHEN persona_cards.status='archived' THEN NULL ELSE persona_cards.archived_at END,
                   card_sealed = CASE WHEN persona_cards.status='archived' THEN EXCLUDED.card_sealed ELSE persona_cards.card_sealed END,
                   updated_at = now()
               RETURNING *""",
            pid, sealed,
        )
    await audit(who, "persona_card_install", {"id": pid}, {"ok": True})
    return _json(200, _view(row))


@api("sealed", owner_only=True)
async def pause_card(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    cid = request.path_params["card_id"]
    cancelled_ids: list[int] = []
    cancelled_runs: list[int] = []
    async with http_core.state.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "UPDATE persona_cards SET status='paused', updated_at=now() WHERE id=$1 AND status <> 'archived' RETURNING *",
            cid,
        )
        if row is not None:
            cancelled_ids, cancelled_runs = await persona_runtime.cancel_pending_persona_turns(conn, cid, "角色已停用")
    if row is None:
        return _json(404, {"detail": "没有这张角色卡"})
    brain = getattr(http_core.state, "brain", None)
    if brain is not None and hasattr(brain, "live_runs"):
        for rid in cancelled_runs:
            brain.live_runs.pop(rid, None)
    persona_runtime.notify_persona_tasks_done(cancelled_ids)
    await audit(who, "persona_card_pause", {"id": row["id"], "cancelled_pending": len(cancelled_ids)}, {"ok": True})
    return _json(200, _view(row))


@api("sealed", owner_only=True)
async def remove_card(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    cid = request.path_params["card_id"]
    cancelled_ids: list[int] = []
    cancelled_runs: list[int] = []
    async with http_core.state.pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "UPDATE persona_cards SET status='archived', granted_capabilities='{}'::text[], archived_at=now(), updated_at=now() WHERE id=$1",
            cid,
        )
        cancelled_ids, cancelled_runs = await persona_runtime.cancel_pending_persona_turns(conn, cid, "角色已卸载归档", archive_thread=True)
    brain = getattr(http_core.state, "brain", None)
    if brain is not None and hasattr(brain, "live_runs"):
        for rid in cancelled_runs:
            brain.live_runs.pop(rid, None)
    persona_runtime.notify_persona_tasks_done(cancelled_ids)
    await audit(who, "persona_card_remove", {"id": cid, "cancelled_pending": len(cancelled_ids)}, {"ok": True})
    return _json(200, {"ok": True, "cancelled_pending": len(cancelled_ids)})


async def thread_card(conn: Any, sealer: Any, thread_id: int) -> dict[str, Any] | None:
    row = await conn.fetchrow("SELECT * FROM persona_cards WHERE thread_id=$1", thread_id)
    if row is None:
        return None
    if sealer is None or not http_core.state.settings.persona_preview_enabled or row["status"] != "active":
        raise ValueError("这个角色尚未启用或已停用")
    ver = int(row["card_version"] if "card_version" in row and row["card_version"] else 1)
    return {"id": row["id"], **json.loads(sealer.open(row["card_sealed"])), **({"card_version": ver} if ver > 1 else {})}


@api("sealed", owner_only=True)
async def select_card(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    if not http_core.state.settings.persona_preview_enabled:
        return _json(409, {"detail": "外部角色暂不开放对话"})
    released_ids: list[int] = []
    async with http_core.state.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow("SELECT * FROM persona_cards WHERE id=$1 FOR UPDATE", request.path_params["card_id"])
        if row is None or row["status"] == "archived":
            return _json(404, {"detail": "没有这张角色卡"})
        tid = row["thread_id"]
        if tid is not None and await conn.fetchval("SELECT archived FROM chat_threads WHERE id=$1", tid):
            tid = None
        if tid is None:
            card = json.loads(http_core.state.sealer.open(row["card_sealed"]))
            tid = await conn.fetchval(
                "INSERT INTO chat_threads(title) VALUES ($1) RETURNING id",
                http_core.state.sealer.seal("[角色] " + card["name"]),
            )
        row = await conn.fetchrow(
            "UPDATE persona_cards SET thread_id=$2, status='active', updated_at=now() WHERE id=$1 RETURNING *",
            row["id"], tid,
        )
        released_ids = await persona_runtime.release_paused_callbacks(
            conn, http_core.state.sealer, persona_id=str(row["id"]), thread_id=int(tid),
        )
    await audit(who, "persona_card_select", {"id": row["id"], "released_callbacks": len(released_ids)}, {"ok": True})
    out = _view(row)
    if released_ids:
        out["released_message_ids"] = released_ids
    return _json(200, out)


@api("sealed", owner_only=True)
async def upgrade_card(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    cid = request.path_params["card_id"]
    _ignored_new_id, card = parse_card(await _read_card(request))
    sealed = http_core.state.sealer.seal(json.dumps(card, ensure_ascii=False))
    async with http_core.state.pool.acquire() as conn, conn.transaction():
        cur = await conn.fetchrow("SELECT * FROM persona_cards WHERE id=$1 FOR UPDATE", cid)
        if cur is None or cur["status"] == "archived":
            return _json(404, {"detail": "没有这张角色卡"})
        row = await conn.fetchrow(
            "UPDATE persona_cards SET card_sealed=$2, card_version=COALESCE(card_version, 1) + 1, updated_at=now() WHERE id=$1 RETURNING *",
            cid, sealed,
        )
        if row["thread_id"] is not None:
            await conn.execute(
                "UPDATE chat_threads SET title=$2, updated_at=now() WHERE id=$1",
                int(row["thread_id"]), http_core.state.sealer.seal("[角色] " + card["name"]),
            )
    await audit(who, "persona_card_upgrade", {"id": cid, "card_version": int(row["card_version"])}, {"ok": True})
    return _json(200, _view(row))


@api("sealed", owner_only=True)
async def get_card_grants(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    cid = request.path_params["card_id"]
    async with http_core.state.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM persona_cards WHERE id=$1 AND status <> 'archived'", cid)
    if row is None:
        return _json(404, {"detail": "没有这张角色卡"})
    v = _view(row)
    return _json(200, {
        "id": cid,
        "granted_capabilities": v["granted_capabilities"],
        "effective_hermes_tools": persona_runtime.hermes_tool_allowlist(v["granted_capabilities"]),
    })


@api("sealed", owner_only=True)
async def put_card_grants(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    cid = request.path_params["card_id"]
    body = await _body(request)
    caps = persona_runtime.normalize_capabilities(body.get("capabilities", []))
    async with http_core.state.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "UPDATE persona_cards SET granted_capabilities=$2::text[], updated_at=now() WHERE id=$1 AND status <> 'archived' RETURNING *",
            cid, caps,
        )
    if row is None:
        return _json(404, {"detail": "没有这张角色卡"})
    await audit(who, "persona_card_grants", {"id": cid, "capabilities": caps}, {"ok": True})
    v = _view(row)
    return _json(200, {
        **v,
        "effective_hermes_tools": persona_runtime.hermes_tool_allowlist(v["granted_capabilities"]),
    })


@api("sealed", owner_only=True)
async def list_card_receipts(request: Request, who: Any) -> Response:
    if not owner_can_read(who):
        return _json(403, {"detail": "需要本人登录"})
    cid = request.path_params["card_id"]
    async with http_core.state.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT delivery_key, persona_id, origin_thread_id, origin_run_id, origin_message_id,
                      task_id, exec_ref, status, message_id, created_at, updated_at
               FROM persona_callback_receipts WHERE persona_id=$1 ORDER BY created_at DESC LIMIT 100""",
            cid,
        )
    return _json(200, {
        "id": cid,
        "receipts": [
            {
                "delivery_key": r["delivery_key"],
                "persona_id": r["persona_id"],
                "origin_thread_id": r["origin_thread_id"],
                "origin_run_id": r["origin_run_id"],
                "origin_message_id": r["origin_message_id"],
                "task_id": r["task_id"],
                "exec_ref": r["exec_ref"],
                "status": r["status"],
                "message_id": r["message_id"],
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in rows
        ],
    })


def _runtime_settings() -> Any:
    try:
        return http_core.state.settings
    except AttributeError:
        return None


async def _shared_facts(conn: Any, sealer: Sealer, query: str, *, versioned: bool = False) -> list[dict[str, str]]:
    return await persona_runtime.shared_facts_for_persona(
        conn, sealer, query, versioned=versioned, settings=_runtime_settings(),
    )


def _shared_ref(row: Any) -> str:
    return persona_runtime._shared_ref(row)


async def _invalid_shared_refs(conn: Any, tid: int, *, allowed: bool) -> list[str]:
    return await persona_runtime.invalid_shared_refs_for_thread(conn, tid, allowed=allowed)


async def restore_claim(conn: Any, sealer: Any, task: dict[str, Any], *, allow_private: bool, allow_shared: bool) -> Any:
    return await persona_runtime.restore_persona_claim(
        conn, sealer, _runtime_settings(), task, allow_private=allow_private, allow_shared=allow_shared,
    )


def thread_labels(row: Any, sealer: Any) -> dict[str, str]:
    if not row.get("persona_id"):
        return {}
    card = json.loads(sealer.open(row["persona_card"]))
    return {"persona_id": row["persona_id"], "persona_name": card["name"]}


def routes() -> list[Route]:
    return [
        Route("/api/persona-cards", list_cards, methods=["GET"]),
        Route("/api/persona-cards", install_card, methods=["POST"]),
        Route("/api/persona-cards/{card_id}/select", select_card, methods=["POST"]),
        Route("/api/persona-cards/{card_id}/resume", select_card, methods=["POST"]),
        Route("/api/persona-cards/{card_id}/pause", pause_card, methods=["POST"]),
        Route("/api/persona-cards/{card_id}/upgrade", upgrade_card, methods=["POST"]),
        Route("/api/persona-cards/{card_id}/grants", get_card_grants, methods=["GET"]),
        Route("/api/persona-cards/{card_id}/grants", put_card_grants, methods=["PUT"]),
        Route("/api/persona-cards/{card_id}/receipts", list_card_receipts, methods=["GET"]),
        Route("/api/persona-cards/{card_id}", remove_card, methods=["DELETE"]),
    ]

_TASK_SPEC_LABELS = {
    "general": "通用执行", "engineering": "开发工坊", "research": "深度调研", "finance": "财务",
    "mail": "邮件与事务", "ops": "设备与运维", "mercari": "煤炉经营", "ebay": "eBay 经营",
}


def thread_view(sealer: Sealer, row: Any, preview: str = "") -> dict[str, Any]:
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    kind = str(row["thread_kind"] or "chat") if "thread_kind" in keys else ("main" if row["pin_key"] == "main" else "chat")
    out: dict[str, Any] = {
        "id": row["id"], "title": sealer.open(row["title"]), "model": row["model"], "archived": row["archived"],
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] is not None else None,
        "preview": preview, "unread": row["unread_at"] is not None, "pin": row["pin_key"],
        **thread_labels(row, sealer),
    }
    created = str(row["created_by"] or "") if "created_by" in keys else ""
    if created.startswith("key:"):
        out["by"] = "agent:" + created[4:]
    if kind == "task":
        out["thread_kind"] = "task"
        raw_spec = (row["task_domain"] if "task_domain" in keys and row["task_domain"] else None) or (row["task_specialist"] if "task_specialist" in keys else "general")
        spec_obj = task_specialists.get_specialist_spec(raw_spec, strict=False)
        raw_deliv = row["task_deliverables"] if "task_deliverables" in keys else ""
        try:
            deliv = json.loads(sealer.open(raw_deliv)) if raw_deliv else []
        except (ValueError, TypeError):
            deliv = []
        plan_steps, steps_rev = task_artifacts.open_plan_steps(
            sealer,
            row["task_plan_steps"] if "task_plan_steps" in keys else "",
            int(row["task_steps_revision"] or 0) if "task_steps_revision" in keys else 0,
        )
        out.update({
            "parent_thread_id": int(row["parent_thread_id"]) if ("parent_thread_id" in keys and row["parent_thread_id"] is not None) else None,
            "parent_message_id": int(row["parent_message_id"]) if ("parent_message_id" in keys and row["parent_message_id"] is not None) else None,
            "task_status": str(row["task_status"] or "running") if "task_status" in keys else "running",
            "task_specialist": spec_obj.domain,
            "task_domain": spec_obj.domain,
            "task_execution_profile": spec_obj.execution_profile,
            "task_specialist_label": spec_obj.label,
            "task_goal": sealer.open(row["task_goal"]) if ("task_goal" in keys and row["task_goal"]) else "",
            "task_summary": sealer.open(row["task_summary"]) if ("task_summary" in keys and row["task_summary"]) else "",
            "task_progress_label": sealer.open(row["task_progress_label"]) if ("task_progress_label" in keys and row["task_progress_label"]) else "",
            "task_plan_steps": plan_steps,
            "task_steps_revision": steps_rev,
            "task_plan_progress": task_artifacts.plan_progress_summary(plan_steps),
            "task_workshop_id": str(row["task_workshop_id"] or "") if "task_workshop_id" in keys else "",
            "task_source": str(row["task_source"] or "user") if "task_source" in keys else "user",
            "task_execution_identity": str(row["task_execution_identity"] or "owner_task") if "task_execution_identity" in keys else "owner_task",
            "task_deliverables": deliv if isinstance(deliv, list) else [],
            "task_active_message_id": int(row["task_active_message_id"]) if ("task_active_message_id" in keys and row["task_active_message_id"] is not None) else None,
            "task_generation": int(row["task_generation"] or 0) if "task_generation" in keys else 0,
        })
    return out



def thread_route_context(tid: int, pin_key: str | None, labels: dict[str, str]) -> dict[str, Any]:
    pin = {"main_thread": True} if pin_key == "main" else ({"pinned_topic": labels[pin_key]} if pin_key in labels else {})
    return {"chat_thread_id": tid, **pin}




async def require_primary(*, thread_id: int | None = None, message_id: int | None = None, allow_t3_widget_id: str = "") -> None:
    """Only the primary Nijika lane accepts arbitrary widgets/rewrites; active personas may submit bound T3 widgets."""
    async with http_core.state.pool.acquire() as conn:
        msg_parts_raw = None
        if message_id is not None:
            m_row = await conn.fetchrow("SELECT thread_id, parts FROM chat_messages WHERE id=$1", message_id)
            if m_row is not None:
                thread_id = m_row["thread_id"]
                msg_parts_raw = m_row["parts"]
        if thread_id is None:
            return
        p_row = await conn.fetchrow("SELECT id, status FROM persona_cards WHERE thread_id=$1", thread_id)
        if p_row is None:
            return
        if allow_t3_widget_id and p_row["status"] == "active" and http_core.state.settings.persona_preview_enabled and msg_parts_raw:
            pts = json.loads(http_core.state.sealer.open(msg_parts_raw) or "[]")
            if any(
                isinstance(p, dict)
                and p.get("type") in ("widget", "suggestions")
                and str(p.get("id") or "") == allow_t3_widget_id
                and isinstance(p.get("t3_target"), dict)
                for p in pts
            ):
                return
        raise ValueError("角色隔离体验目前仅支持按顺序继续文字对话")


async def message_model(conn: Any, sealer: Sealer, thread_id: int, run_id: int | None, fallback: str) -> str:
    """A persona's display model comes from the completed bridge receipt, never a UI slot."""
    if not await conn.fetchval("SELECT 1 FROM persona_cards WHERE thread_id=$1", thread_id):
        return fallback
    raw = await conn.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", run_id) if run_id else None
    context = json.loads(sealer.open(raw)) if raw else {}
    return str(context.get("served_model") or "")[:80]


async def unread_count(conn: Any, *, include_personas: bool = False) -> int:
    return int(await conn.fetchval(
        """SELECT count(*) FROM chat_threads
           WHERE unread_at IS NOT NULL AND NOT archived
             AND ($1 OR NOT EXISTS(SELECT 1 FROM persona_cards p WHERE p.thread_id=chat_threads.id))
             AND NOT EXISTS(SELECT 1 FROM settings ws WHERE (ws.key LIKE 'xia.workspace.%' AND ws.value=chat_threads.id::text) OR ws.key='xia.workspace_tid.'||chat_threads.id::text)""",
        include_personas,
    ))
