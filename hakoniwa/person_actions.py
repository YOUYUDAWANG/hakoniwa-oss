"""人物往来与约定兑现（interactions / promises）单契约多入口业务动作定义。

HTTP（records_http.py）、MCP（mcp_tools.py）、交互卡片（card_actions.py）与顺手提议（offers.py）
共用此处的 2 个 DomainAction：统一封存作用域、渠道口径映射、人物归属与归档检查、行锁防并发竞争与提交后 SSE 广播。
"""

from __future__ import annotations

from typing import Any

import asyncpg

from . import domains
from .domain_action import ActionContext, ActionNotFound, ActionResult, DomainAction, pos_int
from .views import norm

_INTERACTIONS_COL = domains.COLLECTIONS["interactions"]
_PROMISES_COL = domains.COLLECTIONS["promises"]
_KIND_FIELD = _INTERACTIONS_COL.field("kind")
_DATE_FIELD = _INTERACTIONS_COL.field("on_date")
_DONE_FIELD = _PROMISES_COL.field("done")
assert _KIND_FIELD is not None and _DATE_FIELD is not None and _DONE_FIELD is not None

INTERACTION_KINDS: tuple[str, ...] = tuple(_KIND_FIELD.choices)
# 顺手提议自然口语渠道 → domains.COLLECTIONS["interactions"].kind 合法枚举映射（修复旧 offers.py 硬编码非法渠道必 400 崩溃）
CONTACT_KIND_ALIASES: dict[str, str] = {
    "通话": "电话",
    "微信": "消息",
    "line": "消息",
    "短信": "消息",
    "邮件": "消息",
}
_UI_ALLOWED_KEYS = frozenset(f.name for f in _INTERACTIONS_COL.fields)


def _pos_int(raw: Any, label: str) -> int:
    return pos_int(raw, label, err_cls=domains.Invalid)


def _map_contact_kind(raw: str) -> str | None:
    s = raw.strip()
    if s in INTERACTION_KINDS:
        return s
    return CONTACT_KIND_ALIASES.get(s.lower())


def parse_contact_arg(arg: str, person_name: str) -> tuple[str, str]:
    """把顺手提议里的 arg（渠道 / 「渠道：内容」 / 自由描述）规范化为合法 (kind, summary)。"""
    text = (arg or "").strip()
    if not text:
        return "消息", f"今天通过消息联系了{person_name}"
    if mapped := _map_contact_kind(text):
        return mapped, f"今天通过{text}联系了{person_name}"
    for sep in ("：", ":"):
        if sep in text:
            k_part, s_part = text.split(sep, 1)
            if mapped := _map_contact_kind(k_part):
                summary = s_part.strip() or f"今天通过{k_part.strip()}联系了{person_name}"
                return mapped, summary[:400]
            return "消息", text[:400]
    return "消息", text[:400]


async def _match_person_rows(conn: asyncpg.Connection, text: str, key: str) -> tuple[int, str, bool] | None:
    rows = await conn.fetch("SELECT id, name, aka, archived FROM people ORDER BY id")
    active = [r for r in rows if not r["archived"] and (norm(r["name"]) == key or domains.aka_has(r["aka"], text))]
    if len(active) > 1:
        raise domains.Invalid(f"有 {len(active)} 位联系人都对得上「{text}」，请用编号：{[int(r['id']) for r in active]}")
    if len(active) == 1:
        return int(active[0]["id"]), str(active[0]["name"]), False
    archived = [r for r in rows if r["archived"] and (norm(r["name"]) == key or domains.aka_has(r["aka"], text))]
    if archived:
        raise domains.Invalid(f"人物「{archived[0]['name']}」已归档，无法记录往来")
    return None


async def _resolve_person(
    conn: asyncpg.Connection,
    ctx: ActionContext,
    *,
    person_id: int | None,
    person: str,
    create_if_missing: bool,
) -> tuple[int, str, bool]:
    if person_id is not None:
        row = await conn.fetchrow("SELECT id, name, archived FROM people WHERE id=$1 FOR SHARE", person_id)
        if row is None:
            raise ActionNotFound(f"人物 #{person_id} 不存在")
        if row["archived"]:
            raise domains.Invalid(f"人物「{row['name']}」已归档，无法记录往来")
        return int(row["id"]), str(row["name"]), False

    text = person.strip()
    if not text:
        raise domains.Invalid("请提供人物编号或姓名")
    if text.isascii() and text.isdigit():
        pid = _pos_int(text, "person")
        row = await conn.fetchrow("SELECT id, name, archived FROM people WHERE id=$1 FOR SHARE", pid)
        if row is None:
            raise ActionNotFound(f"人物 #{pid} 不存在")
        if row["archived"]:
            raise domains.Invalid(f"人物「{row['name']}」已归档，无法记录往来")
        return int(row["id"]), str(row["name"]), False

    key = norm(text)
    if hit := await _match_person_rows(conn, text, key):
        return hit
    if not create_if_missing:
        raise ActionNotFound(f"没找到联系人「{person}」")
    if ctx.sealer is None:
        raise RuntimeError("person.log_contact 缺少宿主注入的 sealer")
    # 对同名建人路径加事务级顾问锁并二次核查，消除并发建人竞态
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('people:' || $1))", key)
    if hit := await _match_person_rows(conn, text, key):
        return hit
    created = await domains.create(
        conn, domains.COLLECTIONS["people"],
        {"name": text, "relation": "其他"},
        ctx.sealer, ctx.actor, ctx.source,
    )
    return int(created["id"]), str(created["name"]), True


def _val_log_contact(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise domains.Invalid("往来参数必须是对象")
    strict = bool(raw.get("_strict_fields", False))
    if strict:
        unknown = {k for k in raw if not k.startswith("_")} - _UI_ALLOWED_KEYS
        if unknown:
            raise domains.Invalid(f"{_INTERACTIONS_COL.label}没有这些字段：{', '.join(sorted(unknown))}")
    pid = _pos_int(raw["person_id"], "person_id") if raw.get("person_id") not in (None, "") else None
    person = str(raw.get("person") or "").strip() if pid is None else ""
    if pid is None and not person:
        raise domains.Invalid("人要填")
    has_arg = "contact_arg" in raw and raw["contact_arg"] is not None
    contact_arg = str(raw.get("contact_arg") or "").strip() if has_arg else None
    kind_val: str | None = None
    if not has_arg and "kind" in raw and raw["kind"] not in (None, ""):
        kind_val = domains.coerce(_KIND_FIELD, raw["kind"])
    on_date_val = domains.coerce(_DATE_FIELD, raw["on_date"]) if raw.get("on_date") not in (None, "") else None
    summary = str(raw["summary"]) if raw.get("summary") is not None else ""
    if len(summary) > domains.MAX_LONG:
        raise domains.Invalid(f"聊了什么最多 {domains.MAX_LONG} 字")
    return {
        "person_id": pid,
        "person": person,
        "contact_arg": contact_arg,
        "kind": kind_val,
        "summary": summary,
        "on_date": on_date_val.isoformat() if on_date_val is not None else None,
        "create_if_missing": bool(raw.get("create_if_missing", False)),
    }


async def _exec_log_contact(conn: asyncpg.Connection, ctx: ActionContext, a: dict[str, Any]) -> ActionResult:
    if ctx.sealer is None:
        raise RuntimeError("person.log_contact 缺少宿主注入的 sealer")
    pid, pname, new_person = await _resolve_person(
        conn, ctx, person_id=a["person_id"], person=a["person"], create_if_missing=a["create_if_missing"],
    )
    if a["contact_arg"] is not None:
        c_kind, c_summary = parse_contact_arg(a["contact_arg"], pname)
    else:
        c_kind = a["kind"] or "聊天"
        c_summary = a["summary"]
    payload: dict[str, Any] = {
        "person_id": pid,
        "on_date": a["on_date"] or ctx.today.isoformat(),
        "kind": c_kind,
        "summary": c_summary,
    }
    item = await domains.create(conn, _INTERACTIONS_COL, payload, ctx.sealer, ctx.actor, ctx.source)
    return ActionResult(
        data={"item": item, "person_id": pid, "person_name": pname, "new_person": new_person},
        echo={"person_id": pid, "interaction_id": item["id"]},
        audit_params={"person_id": pid, "new_person": new_person},
        audit_result={"id": item["id"]},
    )


def _val_done_promise(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise domains.Invalid("约定参数必须是对象")
    pr_id = _pos_int(raw.get("promise_id"), "promise_id")
    ep_id = _pos_int(raw["expected_person_id"], "expected_person_id") if raw.get("expected_person_id") is not None else None
    done_val = domains.coerce(_DONE_FIELD, raw.get("done", True))
    if_updated_at = str(raw.get("if_updated_at") or "").strip() or None
    return {
        "promise_id": pr_id,
        "expected_person_id": ep_id,
        "done": bool(done_val),
        "require_undone": bool(raw.get("require_undone", False)),
        "if_updated_at": if_updated_at,
    }


async def _exec_done_promise(conn: asyncpg.Connection, ctx: ActionContext, a: dict[str, Any]) -> ActionResult:
    if ctx.sealer is None:
        raise RuntimeError("person.done_promise 缺少宿主注入的 sealer")
    row = await conn.fetchrow("SELECT id, person_id, done FROM promises WHERE id=$1 FOR UPDATE", a["promise_id"])
    if row is None:
        raise ActionNotFound(f"约定 #{a['promise_id']} 不存在")
    if a["expected_person_id"] is not None and row["person_id"] != a["expected_person_id"]:
        raise ActionNotFound(f"约定 #{a['promise_id']} 不存在或不属于人物 #{a['expected_person_id']}")
    if a["require_undone"] and row["done"]:
        raise domains.Invalid("这条约定已经标为完成了")
    changed = bool(row["done"]) != a["done"]
    if not changed and a["if_updated_at"] is None:
        after = await domains.get(conn, _PROMISES_COL, a["promise_id"], ctx.sealer)
    else:
        after = await domains.update(
            conn, _PROMISES_COL, a["promise_id"], {"done": a["done"]}, ctx.sealer,
            actor=ctx.actor, if_updated_at=a["if_updated_at"],
        )
    assert after is not None
    return ActionResult(
        data={"promise": after, "person_id": after.get("person_id"), "changed": changed},
        echo={"promise_id": int(after["id"]), "person_id": after.get("person_id"), "done": bool(after.get("done"))},
        should_echo=changed or a["if_updated_at"] is not None,
        audit_params={"id": int(after["id"]), "done": bool(after.get("done"))},
        audit_result={"ok": True, "changed": changed},
    )


PERSON_LOG_CONTACT = DomainAction(
    name="person.log_contact",
    visibility=frozenset({"ui", "mcp", "card", "offer"}),
    scope="write",
    validate=_val_log_contact,
    execute=_exec_log_contact,
    echo_collection="interactions",
    sealed=True,
)

PERSON_DONE_PROMISE = DomainAction(
    name="person.done_promise",
    visibility=frozenset({"ui", "mcp", "card", "offer"}),
    scope="write",
    validate=_val_done_promise,
    execute=_exec_done_promise,
    echo_collection="promises",
    sealed=True,
)
