"""目标子步骤（goal_steps）单契约多入口业务动作定义。

HTTP（records_http.py）、MCP（mcp_tools.py）、交互卡片（card_actions.py）与顺手提议（offers.py）
共用此处的 4 个 DomainAction：统一参数校验、目标/步骤归属边界、事务提交与 resource_changed 广播。
"""

from __future__ import annotations

from typing import Any

import asyncpg

from . import domains
from .domain_action import ActionContext, ActionNotFound, ActionResult, DomainAction, escape_like, pos_int


def _pos_int(raw: Any, label: str) -> int:
    return pos_int(raw, label, err_cls=domains.Invalid)


async def _resolve_goal(conn: asyncpg.Connection, *, goal_id: int | None = None, goal: str = "") -> tuple[int, str]:
    if goal_id is not None:
        row = await conn.fetchrow("SELECT id, title FROM goals WHERE id=$1", goal_id)
        if row is None:
            raise ActionNotFound(f"目标 #{goal_id} 不存在")
        return int(row["id"]), str(row["title"])
    text = goal.strip()
    if not text:
        raise domains.Invalid("请提供目标编号或标题关键词")
    if text.isascii() and text.isdigit():
        gid = _pos_int(text, "goal")
        row = await conn.fetchrow("SELECT id, title FROM goals WHERE id=$1", gid)
        if row is None:
            raise ActionNotFound(f"没找到目标「{goal}」")
        return int(row["id"]), str(row["title"])
    exact = await conn.fetch(
        "SELECT id, title FROM goals WHERE lower(btrim(title)) = lower($1) ORDER BY status='进行中' DESC, id DESC",
        text,
    )
    rows = exact or await conn.fetch(
        "SELECT id, title FROM goals WHERE title ILIKE '%' || $1 || '%' ESCAPE '\\' ORDER BY status='进行中' DESC, id DESC",
        escape_like(text),
    )
    if len(rows) > 1:
        raise domains.Invalid(f"有 {len(rows)} 个目标都对得上「{goal}」，请用编号：{[int(r['id']) for r in rows]}")
    if not rows:
        raise ActionNotFound(f"没找到目标「{goal}」")
    return int(rows[0]["id"]), str(rows[0]["title"])


async def _resolve_step(
    conn: asyncpg.Connection,
    *,
    step_id: int | None,
    expected_goal_id: int | None,
    match_title: str = "",
    for_update: bool = True,
) -> asyncpg.Record:
    lock = " FOR UPDATE" if for_update else ""
    if step_id is None:
        kw = match_title.strip()
        if expected_goal_id is None or not kw:
            raise domains.Invalid("请提供 step_id 或可匹配的 title")
        exact = await conn.fetch(
            f"SELECT * FROM goal_steps WHERE goal_id=$1 AND lower(btrim(title)) = lower($2) ORDER BY id{lock}",
            expected_goal_id, kw,
        )
        rows = exact or await conn.fetch(
            f"SELECT * FROM goal_steps WHERE goal_id=$1 AND title ILIKE '%' || $2 || '%' ESCAPE '\\' ORDER BY id{lock}",
            expected_goal_id, escape_like(kw),
        )
        if not rows:
            raise ActionNotFound(f"目标 #{expected_goal_id} 下没找到匹配「{kw}」的步骤")
        if len(rows) > 1:
            raise domains.Invalid(f"有 {len(rows)} 个步骤都对得上「{kw}」，请用 step_id：{[int(r['id']) for r in rows]}")
        return rows[0]
    if expected_goal_id is not None:
        row = await conn.fetchrow(f"SELECT * FROM goal_steps WHERE id=$1 AND goal_id=$2{lock}", int(step_id), expected_goal_id)
        if row is None:
            raise ActionNotFound(f"步骤 #{step_id} 不存在或不属于目标 #{expected_goal_id}")
        return row
    row = await conn.fetchrow(f"SELECT * FROM goal_steps WHERE id=$1{lock}", int(step_id))
    if row is None:
        raise ActionNotFound(f"步骤 #{step_id} 不存在")
    return row


def _val_list(raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("goal_id") is not None:
        return {"goal_id": _pos_int(raw["goal_id"], "goal_id"), "goal": "", "require_goal": bool(raw.get("require_goal", False))}
    goal = str(raw.get("goal") or "").strip()
    if not goal:
        raise domains.Invalid("请提供 goal_id 或 goal")
    return {"goal_id": None, "goal": goal, "require_goal": True}


async def _exec_list(conn: asyncpg.Connection, _ctx: ActionContext, a: dict[str, Any]) -> ActionResult:
    if a["require_goal"] or a["goal_id"] is None:
        gid, _ = await _resolve_goal(conn, goal_id=a["goal_id"], goal=a["goal"])
    else:
        gid = a["goal_id"]
    steps = await domains.list_goal_steps(conn, gid)
    return ActionResult(data={"goal_id": gid, "steps": steps}, audit_params={"goal": gid}, audit_result={"count": len(steps)})


def _val_add(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise domains.Invalid("新增步骤参数必须是对象")
    gid = _pos_int(raw["goal_id"], "goal_id") if raw.get("goal_id") is not None else None
    goal = str(raw.get("goal") or "").strip() if gid is None else ""
    if gid is None and not goal:
        raise domains.Invalid("goal_steps_add 要带正整数 goal_id 或 goal")
    if "steps" in raw and raw["steps"] is not None:
        steps_in = raw["steps"]
    elif raw.get("title") is not None and str(raw.get("title") or "").strip():
        steps_in = [{"title": raw["title"], "due": raw.get("due"), "note": raw.get("note"), "ord": raw.get("ord")}]
    else:
        raise domains.Invalid("请提供 steps 列表或 title")
    return {"goal_id": gid, "goal": goal, "steps": domains.normalize_goal_steps(steps_in)}


async def _exec_add(conn: asyncpg.Connection, ctx: ActionContext, a: dict[str, Any]) -> ActionResult:
    gid, gtitle = await _resolve_goal(conn, goal_id=a["goal_id"], goal=a["goal"])
    created = await domains.add_goal_steps(conn, gid, a["steps"], ctx.actor, ctx.source)
    all_steps = await domains.list_goal_steps(conn, gid)
    return ActionResult(
        data={"goal_id": gid, "goal_title": gtitle, "created": created, "steps": all_steps},
        echo={"goal_id": gid, "step_ids": [s["id"] for s in created]},
        audit_params={"goal_id": gid, "count": len(created)},
        audit_result={"ok": True},
    )


def _val_update(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise domains.Invalid("更新步骤参数必须是对象")
    sid = _pos_int(raw["step_id"], "step_id") if raw.get("step_id") is not None else None
    egid = _pos_int(raw["expected_goal_id"], "expected_goal_id") if raw.get("expected_goal_id") is not None else None
    goal = str(raw.get("goal") or "").strip()
    match_title = str(raw.get("match_title") or "").strip()
    if sid is None and not (match_title and (egid is not None or goal)):
        raise domains.Invalid("请提供正整数 step_id 或可匹配的 title")
    patch_in = raw["patch"] if isinstance(raw.get("patch"), dict) else {
        k: raw[k] for k in ("title", "done", "due", "note", "ord", "log_progress") if k in raw
    }
    return {
        "step_id": sid,
        "expected_goal_id": egid,
        "goal": goal,
        "match_title": match_title,
        "patch": domains.normalize_goal_step_patch(patch_in),
        "require_undone": bool(raw.get("require_undone", False)),
    }


async def _exec_update(conn: asyncpg.Connection, ctx: ActionContext, a: dict[str, Any]) -> ActionResult:
    egid = a["expected_goal_id"]
    if egid is None and a["goal"]:
        egid, _ = await _resolve_goal(conn, goal=a["goal"])
    row = await _resolve_step(conn, step_id=a["step_id"], expected_goal_id=egid, match_title=a["match_title"])
    if a["require_undone"] and row["done"]:
        raise domains.Invalid(f"步骤 #{row['id']} 已经是完成的了")
    step = await domains.update_goal_step(conn, int(row["id"]), a["patch"], ctx.today, ctx.actor)
    assert step is not None
    gid = int(step["goal_id"])
    progress = await conn.fetchval("SELECT progress FROM goals WHERE id=$1", gid)
    all_steps = await domains.list_goal_steps(conn, gid)
    return ActionResult(
        data={"goal_id": gid, "progress": progress, "step": step, "steps": all_steps},
        echo={"goal_id": gid, "step_id": step["id"], "done": step["done"]},
        audit_params={"step_id": step["id"], "goal_id": gid, "done": step["done"]},
        audit_result={"ok": True, "progress": progress},
    )


def _val_delete(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise domains.Invalid("删除步骤参数必须是对象")
    sid = _pos_int(raw["step_id"], "step_id") if raw.get("step_id") is not None else None
    egid = _pos_int(raw["expected_goal_id"], "expected_goal_id") if raw.get("expected_goal_id") is not None else None
    goal = str(raw.get("goal") or "").strip()
    match_title = str(raw.get("match_title") or "").strip()
    if sid is None and not (match_title and (egid is not None or goal)):
        raise domains.Invalid("请提供正整数 step_id 或可匹配的 title")
    return {"step_id": sid, "expected_goal_id": egid, "goal": goal, "match_title": match_title}


async def _exec_delete(conn: asyncpg.Connection, _ctx: ActionContext, a: dict[str, Any]) -> ActionResult:
    egid = a["expected_goal_id"]
    if egid is None and a["goal"]:
        egid, _ = await _resolve_goal(conn, goal=a["goal"])
    row = await _resolve_step(conn, step_id=a["step_id"], expected_goal_id=egid, match_title=a["match_title"])
    sid, gid = int(row["id"]), int(row["goal_id"])
    ok = await domains.delete_goal_step(conn, sid)
    all_steps = await domains.list_goal_steps(conn, gid)
    return ActionResult(
        data={"ok": ok, "goal_id": gid, "step_id": sid, "steps": all_steps},
        echo={"goal_id": gid, "step_id": sid, "deleted": True},
        audit_params={"step_id": sid, "goal_id": gid},
        audit_result={"ok": ok},
    )


async def preflight_goal_step_card(conn: asyncpg.Connection, action: dict[str, Any]) -> None:
    """交互卡片预检：复用同一目标/步骤存在性与未完成约束。"""
    if action["type"] == "goal_steps_add":
        await _resolve_goal(conn, goal_id=int(action["goal_id"]))
    elif action["type"] == "goal_step_done":
        row = await _resolve_step(conn, step_id=int(action["step_id"]), expected_goal_id=None, for_update=False)
        if row["done"]:
            raise domains.Invalid(f"步骤 #{action['step_id']} 已经是完成的了")


GOAL_STEPS_LIST = DomainAction(
    name="goal_steps.list",
    visibility=frozenset({"ui", "mcp"}),
    scope="read",
    validate=_val_list,
    execute=_exec_list,
)

GOAL_STEPS_ADD = DomainAction(
    name="goal_steps.add",
    visibility=frozenset({"ui", "mcp", "card"}),
    scope="write",
    validate=_val_add,
    execute=_exec_add,
    echo_collection="goal_steps",
)

GOAL_STEP_UPDATE = DomainAction(
    name="goal_steps.update",
    visibility=frozenset({"ui", "mcp", "card", "offer"}),
    scope="write",
    validate=_val_update,
    execute=_exec_update,
    echo_collection="goal_steps",
)

GOAL_STEP_DELETE = DomainAction(
    name="goal_steps.delete",
    visibility=frozenset({"ui", "mcp"}),
    scope="write",
    validate=_val_delete,
    execute=_exec_delete,
    echo_collection="goal_steps",
)
