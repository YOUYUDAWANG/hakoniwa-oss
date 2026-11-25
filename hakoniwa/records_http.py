"""各领域通用增删改查、目标子步骤、汇总、全局搜索与 API Key / 审计的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import re
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import domains, goal_sync, loop
from .auth import SCOPES, Principal, create_key
from .butler_http import _enrich_making_brief_item, _normalize_brief_kind
from .http_core import _body, _json, api, audit, state, today
from .nenrin import NenrinError

# ---------- 各领域：一套通用的增删改查，加上汇总 ----------

def _collection(request: Request, who: Principal, write: bool) -> domains.C | JSONResponse:
    c = domains.get_collection(request.path_params["name"])
    if c.sealed and not who.can("sealed"):
        return _json(403, {"error": "forbidden", "detail": f"{c.label}是封存的，要本人或 sealed 作用域"})
    if write and not who.can("write"):
        return _json(403, {"error": "forbidden", "detail": "需要 write 作用域"})
    return c


@api("read")
async def api_schema(request: Request, who: Principal) -> Response:
    return _json(200, {"collections": [c for c in domains.schema() if not c["sealed"] or who.can("sealed")]})


@api("read")
async def api_list(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=False)
    if isinstance(c, JSONResponse):
        return c
    q = dict(request.query_params)
    since, until = q.pop("since", None), q.pop("until", None)
    limit, offset = int(q.pop("limit", "200")), int(q.pop("offset", "0"))
    from datetime import date as _date
    async with state.pool.acquire() as conn:
        items = await domains.list_items(conn, c, state.sealer, where=q, since=_date.fromisoformat(since) if since else None,
                                         until=_date.fromisoformat(until) if until else None, limit=limit, offset=offset)
    await audit(who, f"list:{c.name}", {"where": sorted(q)}, {"count": len(items)})
    return _json(200, {"items": items})


@api("read")
async def api_create(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        item = await domains.create(conn, c, await _body(request), state.sealer, who.actor, "web" if who.kind == "owner" else "api")
        if c.name == "goals":
            await goal_sync.sync(conn, state.nenrin, item, who, today().isoformat())
    await audit(who, f"create:{c.name}", {}, {"id": item["id"]})
    return _json(200, {"item": item})


@api("read")
async def api_get(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=False)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        item = await domains.get(conn, c, request.path_params["item_id"], state.sealer)
    return _json(200, {"item": item}) if item else _json(404, {"error": "not_found", "detail": "没有这一条"})


@api("read")
async def api_update(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    data = await _body(request)
    if_updated_at = str(data.pop("_if_updated_at", "") or "") or None   # 乐观锁：带上次看到的 updated_at，中间被改过就 409
    async with state.pool.acquire() as conn:
        item = await domains.update(conn, c, request.path_params["item_id"], data, state.sealer, actor=who.actor, if_updated_at=if_updated_at)
        if item and c.name == "goals":
            await goal_sync.sync(conn, state.nenrin, item, who, today().isoformat(), set(data))
    if item is None:
        return _json(404, {"error": "not_found", "detail": "没有这一条"})
    await audit(who, f"update:{c.name}", {"id": item["id"], "fields": sorted(data)}, {"ok": True})
    return _json(200, {"item": item})


@api("read")
async def api_delete(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        ok = await domains.delete(conn, c, request.path_params["item_id"], actor=who.actor)
    await audit(who, f"delete:{c.name}", {"id": request.path_params["item_id"]}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok, "restore": f"/api/c/{c.name}/{request.path_params['item_id']}/restore" if ok else None})


@api("read")
async def api_history(request: Request, who: Principal) -> Response:
    """一条记录的改动历史（改前、删前的样子）。"""
    c = _collection(request, who, write=False)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        return _json(200, {"history": await domains.history(conn, c, request.path_params["item_id"], state.sealer)})


@api("read")
async def api_restore(request: Request, who: Principal) -> Response:
    """把删掉的那一条原样放回去。"""
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        item = await domains.restore(conn, c, request.path_params["item_id"], state.sealer)
    await audit(who, f"restore:{c.name}", {"id": item["id"]}, {"ok": True})
    return _json(200, {"item": item})


@api("read")
async def api_goal_steps_list(request: Request, who: Principal) -> Response:
    gid = request.path_params["goal_id"]
    async with state.pool.acquire() as conn:
        steps = await domains.list_goal_steps(conn, gid)
    return _json(200, {"steps": steps})


@api("write")
async def api_goal_steps_add(request: Request, who: Principal) -> Response:
    gid = request.path_params["goal_id"]
    b = await _body(request)
    raw_steps = b.get("steps") if isinstance(b.get("steps"), list) else [b]
    async with state.pool.acquire() as conn:
        steps = await domains.add_goal_steps(conn, gid, raw_steps, who.actor, "web" if who.kind == "owner" else "api")
    await audit(who, "goal_steps_add", {"goal_id": gid, "count": len(steps)}, {"ok": True})
    return _json(200, {"steps": steps})


@api("write")
async def api_goal_step_update(request: Request, who: Principal) -> Response:
    sid = request.path_params["step_id"]
    b = await _body(request)
    async with state.pool.acquire() as conn:
        step = await domains.update_goal_step(conn, sid, b, today(), who.actor)
    if step is None:
        return _json(404, {"error": "not_found", "detail": "没有这一步"})
    await audit(who, "goal_step_update", {"step_id": sid, "done": step["done"]}, {"ok": True})
    return _json(200, {"step": step})


@api("write")
async def api_goal_step_delete(request: Request, who: Principal) -> Response:
    sid = request.path_params["step_id"]
    async with state.pool.acquire() as conn:
        ok = await domains.delete_goal_step(conn, sid)
    await audit(who, "goal_step_delete", {"step_id": sid}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})


@api("sealed")
async def api_person_dossier(request: Request, who: Principal) -> Response:
    pid = request.path_params["person_id"]
    async with state.pool.acquire() as conn:
        out = await domains.person_dossier(conn, state.nenrin, state.sealer, pid)
    if out is None:
        return _json(404, {"error": "not_found", "detail": "没有这个人"})
    return _json(200, out)


@api("read")
async def api_digest(request: Request, who: Principal) -> Response:
    kind = request.path_params["kind"]
    if kind in ("people", "health", "finance", "documents", "devices") and not who.can("sealed"):
        return _json(403, {"error": "forbidden", "detail": "这是封存的，要本人或 sealed 作用域"})
    d = today()
    async with state.pool.acquire() as conn:
        if kind == "people":
            out = await domains.people_digest(conn, state.sealer, d)
        elif kind == "goals":
            goals_list = await domains.goals_digest(conn, d)
            concs: list[dict[str, Any]] = []
            if who.can("sealed"):
                c_rows = await conn.fetch("SELECT * FROM conclusions ORDER BY on_date DESC, id DESC LIMIT 60")
                concs = [domains._row(domains.COLLECTIONS["conclusions"], r, state.sealer) for r in c_rows]  # noqa: SLF001
            out = {"goals": goals_list, "conclusions": concs}
        elif kind == "health":
            out = await domains.health_digest(conn, d)
        elif kind == "finance":
            out = await domains.finance_digest(conn, state.sealer, d)
        elif kind == "documents":
            out = await domains.documents_digest(conn, state.sealer, d)
        elif kind == "devices":
            out = await domains.devices_digest(conn, state.sealer, d)
        else:
            return _json(404, {"error": "not_found", "detail": "没有这种汇总"})
    return _json(200, {"today": d.isoformat(), **out})


@api("sealed", owner_only=True)
async def api_answer(request: Request, who: Principal) -> Response:
    """本人在网页上回答中台的卡片，转给中台，名字报 loop_answerer（空着用 owner_name）。"""
    if state.loop is None:
        return _json(503, {"error": "loop_off", "detail": "「箱庭」没有连上 agent-autoloop 中台"})
    card_id = request.path_params["card_id"]
    try:
        body = await request.json()
        choice, text = body.get("choice"), body.get("text")
        if choice is not None and (not isinstance(choice, int) or isinstance(choice, bool) or choice < 0):
            raise ValueError
        if text is not None and (not isinstance(text, str) or len(text) > 2000):
            raise ValueError
    except (ValueError, AttributeError):
        return _json(400, {"error": "bad_request", "detail": '要 {"choice": 序号} 或 {"text": "一句话"}'})
    params = {"card": card_id, "choice": choice, "chars": len(text or "")}
    async with state.pool.acquire() as conn:
        if not await conn.fetchval("SELECT 1 FROM loop_cards WHERE id=$1", card_id):
            return _json(404, {"error": "not_found", "detail": f"卡片不存在: {card_id}"})
    try:
        result = await state.loop.answer(card_id, by=state.settings.loop_answerer or state.settings.owner_name or "owner", choice=choice, text=(text or "").strip() or None)
    except loop.LoopError as exc:
        await audit(who, "answer", params, {"error": str(exc)}, ok=False)
        return _json(409, {"error": "loop_refused", "detail": str(exc)})
    await audit(who, "answer", params, {"ok": True})
    return _json(200, {"ok": True, "result": result})



# ---------- 全局搜索（年轮事实 + 「人生」各领域明细） ----------

def search_snippet(c: Any, r: dict[str, Any], ql: str, title: str, width: int = 90) -> str:
    """搜索结果下面那一行：只取文字类字段、不重复标题，优先显示含搜索词的那一段（2026-11-09：原来把编号、金额、日期
    原样拼起来，「2 2026-11-04 支出 2400 JPY…」读不通）。"""
    texts = [str(r.get(f.name) or "").strip() for f in c.fields if f.type in ("text", "longtext") and f.name != c.title]
    texts = [t for t in texts if t and t != title]
    if not texts:
        return ""
    hit = next((t for t in texts if ql in t.lower()), texts[0])
    i = hit.lower().find(ql)
    if i <= width // 2 or i < 0:
        return hit[:width] + ("…" if len(hit) > width else "")
    start = max(0, i - width // 3)
    return "…" + hit[start:start + width] + ("…" if start + width < len(hit) else "")


@api("read")
async def api_search(request: Request, who: Principal) -> Response:
    q = (request.query_params.get("q") or "").strip()
    if not q:
        return _json(200, {"q": "", "facts": [], "items": [], "steps": [], "briefs": [], "notes": []})
    ql = q.lower()
    facts: list[dict[str, Any]] = []
    nenrin_error: str | None = None
    try:
        raw_facts = await state.nenrin.call_tool("search_facts", query=q, limit=25)
        for f in (raw_facts.get("facts") if isinstance(raw_facts, dict) else raw_facts) or []:
            if isinstance(f, dict) and f.get("id"):
                facts.append({k: f.get(k) for k in ("id", "project", "category", "text", "evidence_date")})
    except NenrinError as exc:
        nenrin_error = str(exc)[:200] or "年轮暂时读不到"
    matched: list[dict[str, Any]] = []
    steps_matched: list[dict[str, Any]] = []
    briefs_matched: list[dict[str, Any]] = []
    notes_matched: list[dict[str, Any]] = []
    can_sealed = who.can("sealed")
    async with state.pool.acquire() as conn:
        for c in domains.COLLECTIONS.values():
            if c.sealed and not can_sealed:
                continue
            rows = await domains.search(conn, c, state.sealer, q, can_sealed=can_sealed)   # 明文列库里筛，封存列解密扫，不再只看最近 300 条
            for r in rows:
                if not can_sealed:
                    for f in c.fields:
                        if f.sealed:
                            r.pop(f.name, None)
                hay = " ".join(str(r.get(f.name) or "") for f in c.fields if r.get(f.name) not in (None, ""))
                if ql in hay.lower():
                    date_val = next((r.get(f.name) for f in c.fields if f.type == "date" and r.get(f.name)), None)
                    title_val = str(r.get(c.title) or f"#{r['id']}")
                    matched.append({
                        "collection": c.name,
                        "label": c.label,
                        "domain": c.domain,
                        "id": r["id"],
                        "person_id": r.get("person_id"),
                        "goal_id": r.get("goal_id"),
                        "title": title_val[:120],
                        "on_date": date_val,
                        "snippet": search_snippet(c, r, ql, title_val),
                    })
                    if len(matched) >= 60:
                        break
            if len(matched) >= 60:
                break

        s_rows = await conn.fetch(
            """SELECT s.id, s.goal_id, s.title, s.note, s.due, s.done, g.title AS goal_title
               FROM goal_steps s JOIN goals g ON g.id = s.goal_id ORDER BY s.id DESC LIMIT 200"""
        )
        for sr in s_rows:
            hay = f"{sr['title']} {sr['note']} {sr['goal_title']}"
            if ql in hay.lower():
                steps_matched.append({
                    "id": sr["id"],
                    "goal_id": sr["goal_id"],
                    "goal_title": sr["goal_title"],
                    "title": sr["title"],
                    "note": sr["note"],
                    "due": sr["due"].isoformat() if sr["due"] else None,
                    "done": sr["done"],
                })

        if can_sealed:
            b_rows = await conn.fetch("SELECT id, kind, slug, on_date, title, body FROM briefs ORDER BY on_date DESC, id DESC LIMIT 60")
            for br in b_rows:
                b_title = state.sealer.open(br["title"])
                b_body = state.sealer.open(br["body"])
                base_kind, is_making = _normalize_brief_kind(br["kind"])
                if ql in f"{b_title} {b_body} {base_kind} {br['slug'] or ''}".lower():
                    hit: dict[str, Any] = {
                        "id": br["id"],
                        "kind": base_kind,
                        "slug": br["slug"] or "",
                        "is_making": is_making,
                        "on_date": br["on_date"].isoformat(),
                        "title": b_title,
                        "snippet": b_body[:200],
                    }
                    if is_making:
                        _enrich_making_brief_item(hit, b_title, b_body, base_kind, br["slug"] or "")
                        hit["snippet"] = (hit.get("summary") or hit.get("clean_body") or b_body)[:200]
                    briefs_matched.append(hit)

            n_rows = await conn.fetch("SELECT key, body, updated_at, by_user FROM butler_notes ORDER BY updated_at DESC")
            for nr in n_rows:
                n_body = state.sealer.open(nr["body"])
                if ql in f"{nr['key']} {n_body}".lower():
                    notes_matched.append({
                        "key": nr["key"],
                        "body": n_body[:240],
                        "by_user": nr["by_user"],
                        "updated_at": nr["updated_at"].date().isoformat(),
                    })

    return _json(200, {
        "q": q,
        "facts": facts,
        "items": matched,
        "steps": steps_matched[:25],
        "briefs": briefs_matched[:20],
        "notes": notes_matched[:20],
        **({"nenrin_error": nenrin_error} if nenrin_error else {}),
    })


# ---------- API Key 与审计日志管理（仅本人） ----------

@api("sealed", owner_only=True)
async def api_keys_list(request: Request, who: Principal) -> Response:
    async with state.pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, name, scopes, note, created_at, revoked_at FROM api_keys ORDER BY revoked_at NULLS FIRST, id DESC")
        audit_rows = await conn.fetch("SELECT id, at, actor, action, params, result, ok FROM audit_log ORDER BY id DESC LIMIT 50")
    return _json(200, {
        "keys": [{"id": r["id"], "name": r["name"], "scopes": list(r["scopes"]), "note": r["note"],
                  "created_at": r["created_at"].isoformat(), "revoked_at": r["revoked_at"].isoformat() if r["revoked_at"] else None} for r in rows],
        "audit": [{"id": r["id"], "at": r["at"].isoformat(), "actor": r["actor"], "action": r["action"],
                   "params": r["params"], "result": r["result"], "ok": r["ok"]} for r in audit_rows],
    })


@api("sealed", owner_only=True)
async def api_keys_create(request: Request, who: Principal) -> Response:
    b = await _body(request)
    name = str(b.get("name") or "").strip().lower()
    import re as _re
    if not _re.match(r"^[a-z0-9_-]{2,32}$", name):
        return _json(400, {"error": "invalid", "detail": "名字用 2-32 位小写字母、数字、下划线或连字符，比如 alice、shortcut"})
    scopes = [str(s) for s in (b.get("scopes") or ["read"]) if str(s) in SCOPES]
    if not scopes:
        return _json(400, {"error": "invalid", "detail": "至少选一个作用域（read / write / sealed）"})
    note = str(b.get("note") or "").strip()[:200]
    async with state.pool.acquire() as conn:
        try:
            raw_key = await create_key(conn, name, scopes, note)
        except Exception as exc:  # noqa: BLE001
            return _json(409, {"error": "conflict", "detail": f"创建失败（可能名字重了）：{exc}"})
    await audit(who, "key_create", {"name": name, "scopes": scopes}, {"ok": True})
    return _json(201, {"key": raw_key, "name": name, "scopes": scopes})


@api("sealed", owner_only=True)
async def api_keys_scopes(request: Request, who: Principal) -> Response:
    """改一把 key 能做什么（比如让某个 agent 能看邮箱）。只有本人。"""
    scopes = [str(s) for s in ((await _body(request)).get("scopes") or []) if str(s) in SCOPES]
    if not scopes:
        return _json(400, {"error": "invalid", "detail": f"至少留一个作用域（{' / '.join(SCOPES)}）"})
    key_id = request.path_params["key_id"]
    async with state.pool.acquire() as conn:
        ok = await conn.execute("UPDATE api_keys SET scopes=$2 WHERE id=$1 AND revoked_at IS NULL", key_id, scopes) == "UPDATE 1"
    await audit(who, "key_scopes", {"id": key_id, "scopes": scopes}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok, "scopes": scopes})


@api("sealed", owner_only=True)
async def api_keys_revoke(request: Request, who: Principal) -> Response:
    key_id = request.path_params["key_id"]
    async with state.pool.acquire() as conn:
        ok = await conn.execute("UPDATE api_keys SET revoked_at = now() WHERE id = $1 AND revoked_at IS NULL", key_id) == "UPDATE 1"
    await audit(who, "key_revoke", {"id": key_id}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})




def routes() -> list[Route]:
    return [
        Route("/api/cards/{card_id:int}/answer", api_answer, methods=["POST"]),
        Route("/api/schema", api_schema),
        Route("/api/c/{name}", api_list, methods=["GET"]),
        Route("/api/c/{name}", api_create, methods=["POST"]),
        Route("/api/c/{name}/{item_id:int}", api_get, methods=["GET"]),
        Route("/api/c/{name}/{item_id:int}", api_update, methods=["POST"]),
        Route("/api/c/{name}/{item_id:int}/history", api_history),
        Route("/api/c/{name}/{item_id:int}/restore", api_restore, methods=["POST"]),
        Route("/api/c/{name}/{item_id:int}/delete", api_delete, methods=["POST"]),
        Route("/api/goals/{goal_id:int}/steps", api_goal_steps_list, methods=["GET"]),
        Route("/api/goals/{goal_id:int}/steps", api_goal_steps_add, methods=["POST"]),
        Route("/api/goals/steps/{step_id:int}", api_goal_step_update, methods=["POST"]),
        Route("/api/goals/steps/{step_id:int}/delete", api_goal_step_delete, methods=["POST"]),
        Route("/api/people/{person_id:int}/dossier", api_person_dossier, methods=["GET"]),
        Route("/api/digest/{kind}", api_digest),
    ]


def tail_routes() -> list[Route]:
    return [
        Route("/api/search", api_search),
        Route("/api/keys", api_keys_list, methods=["GET"]),
        Route("/api/keys", api_keys_create, methods=["POST"]),
        Route("/api/keys/{key_id:int}/revoke", api_keys_revoke, methods=["POST"]),
        Route("/api/keys/{key_id:int}/scopes", api_keys_scopes, methods=["POST"]),
    ]
