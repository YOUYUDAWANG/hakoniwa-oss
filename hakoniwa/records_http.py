"""各领域通用增删改查、目标子步骤、汇总、全局搜索与 API Key / 审计的 HTTP 路由（2026-11-22 阶段 5.2 从 server.py 拆出）。"""

from __future__ import annotations

import logging
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import cognition_synergy, domains, goal_sync, jp_clinic, knowledge_prism, loop, mcp_tool_output, nexts
from .auth import RESOURCE_HINTS, SCOPES, Principal, ScopeError, create_key
from .brain.llm import load_config as load_llm_config
from .butler_http import _enrich_making_brief_item, _normalize_brief_kind
from .domain_action import ActionContext, ActionNotFound
from .goal_step_actions import GOAL_STEP_DELETE, GOAL_STEP_UPDATE, GOAL_STEPS_ADD, GOAL_STEPS_LIST
from .person_actions import PERSON_DONE_PROMISE, PERSON_LOG_CONTACT
from .http_core import _body, _json, api, audit, register_error, state, today
from .nenrin import NenrinError

log = logging.getLogger("alife.records")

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


def _check_sealed_fields(c: domains.C, who: Principal, data: dict[str, Any], *, is_update: bool = False) -> None:
    if who.can("sealed"):
        return
    sealed_keys = [
        f.name for f in c.fields
        if f.sealed and f.name in data and (is_update or data[f.name] not in (None, ""))
    ]
    if sealed_keys:
        raise ScopeError(RESOURCE_HINTS["sealed_data"])


def _strip_sealed_fields(c: domains.C, who: Principal, item: dict[str, Any]) -> dict[str, Any]:
    if who.can("sealed"):
        return item
    return {k: v for k, v in item.items() if not ((f := c.field(k)) and f.sealed)}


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
                                         until=_date.fromisoformat(until) if until else None, limit=limit, offset=offset,
                                         include_sealed=who.can("sealed"))
    await audit(who, f"list:{c.name}", {"where": sorted(q)}, {"count": len(items)})
    return _json(200, {"items": items})


@api("read")
async def api_create(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    body = await _body(request)
    _check_sealed_fields(c, who, body)
    async with state.pool.acquire() as conn:
        if c.name == "interactions":
            actx = ActionContext(caller="ui", principal=who, today=today(), sealer=state.sealer)
            item = (await PERSON_LOG_CONTACT.run(conn, actx, {**body, "_strict_fields": True})).data["item"]
        else:
            item = await domains.create(conn, c, body, state.sealer, who.actor, "web" if who.kind == "owner" else "api")
        if c.name == "goals":
            await goal_sync.sync(conn, state.nenrin, item, who, today().isoformat())
    await audit(who, f"create:{c.name}", {}, {"id": item["id"]})
    return _json(200, {"item": _strip_sealed_fields(c, who, item)})


@api("read")
async def api_get(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=False)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        item = await domains.get(conn, c, request.path_params["item_id"], state.sealer, include_sealed=who.can("sealed"))
    return _json(200, {"item": item}) if item else _json(404, {"error": "not_found", "detail": "没有这一条"})


@api("read")
async def api_update(request: Request, who: Principal) -> Response:
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    data = await _body(request)
    _check_sealed_fields(c, who, data, is_update=True)
    if_updated_at = str(data.pop("_if_updated_at", "") or "") or None   # 乐观锁：带上次看到的 updated_at，中间被改过就 409
    async with state.pool.acquire() as conn:
        if c.name == "promises" and set(data) == {"done"}:
            actx = ActionContext(caller="ui", principal=who, today=today(), sealer=state.sealer)
            item = (await PERSON_DONE_PROMISE.run(
                conn, actx, {"promise_id": request.path_params["item_id"], "done": data["done"], "if_updated_at": if_updated_at},
            )).data["promise"]
        else:
            item = await domains.update(conn, c, request.path_params["item_id"], data, state.sealer, actor=who.actor, if_updated_at=if_updated_at)
        if item and c.name == "goals":
            await goal_sync.sync(conn, state.nenrin, item, who, today().isoformat(), set(data))
    if item is None:
        return _json(404, {"error": "not_found", "detail": "没有这一条"})
    await audit(who, f"update:{c.name}", {"id": item["id"], "fields": sorted(data)}, {"ok": True})
    return _json(200, {"item": _strip_sealed_fields(c, who, item)})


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
        return _json(200, {"history": await domains.history(conn, c, request.path_params["item_id"], state.sealer, include_sealed=who.can("sealed"))})


@api("read")
async def api_restore(request: Request, who: Principal) -> Response:
    """把删掉的那一条原样放回去。"""
    c = _collection(request, who, write=True)
    if isinstance(c, JSONResponse):
        return c
    async with state.pool.acquire() as conn:
        item = await domains.restore(conn, c, request.path_params["item_id"], state.sealer)
    await audit(who, f"restore:{c.name}", {"id": item["id"]}, {"ok": True})
    return _json(200, {"item": _strip_sealed_fields(c, who, item)})


@api("read")
async def api_goal_steps_list(request: Request, who: Principal) -> Response:
    ctx = ActionContext(caller="ui", principal=who, today=today())
    async with state.pool.acquire() as conn:
        res = await GOAL_STEPS_LIST.run(conn, ctx, {"goal_id": request.path_params["goal_id"]})
    return _json(200, {"steps": res.data["steps"]})


@api("write")
async def api_goal_steps_add(request: Request, who: Principal) -> Response:
    b = await _body(request)
    ctx = ActionContext(caller="ui", principal=who, today=today())
    async with state.pool.acquire() as conn:
        res = await GOAL_STEPS_ADD.run(conn, ctx, {**b, "goal_id": request.path_params["goal_id"]})
    await audit(who, "goal_steps_add", res.audit_params, res.audit_result)
    return _json(200, {"steps": res.data["created"]})


@api("write")
async def api_goal_step_update(request: Request, who: Principal) -> Response:
    b = await _body(request)
    ctx = ActionContext(caller="ui", principal=who, today=today())
    async with state.pool.acquire() as conn:
        res = await GOAL_STEP_UPDATE.run(conn, ctx, {"step_id": request.path_params["step_id"], "patch": b})
    step = res.data["step"]
    await audit(who, "goal_step_update", {"step_id": step["id"], "done": step["done"]}, {"ok": True})
    return _json(200, {"step": step})


@api("write")
async def api_goal_step_delete(request: Request, who: Principal) -> Response:
    sid = request.path_params["step_id"]
    ctx = ActionContext(caller="ui", principal=who, today=today())
    try:
        async with state.pool.acquire() as conn:
            res = await GOAL_STEP_DELETE.run(conn, ctx, {"step_id": sid})
    except ActionNotFound:
        await audit(who, "goal_step_delete", {"step_id": sid}, {"ok": False})
        return _json(404, {"ok": False})
    await audit(who, "goal_step_delete", {"step_id": sid}, {"ok": res.data["ok"]})
    return _json(200, {"ok": res.data["ok"]})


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
        raw_list = [
            {k: f.get(k) for k in ("id", "project", "category", "text", "evidence_date")}
            for f in ((raw_facts.get("facts") if isinstance(raw_facts, dict) else raw_facts) or [])
            if isinstance(f, dict) and f.get("id")
        ]
        if hasattr(state.nenrin, "annotate_with_crossrefs"):
            facts = await state.nenrin.annotate_with_crossrefs(raw_list, inject_cross_project=True, max_injected=3)
        else:
            facts = raw_list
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
    if not re.match(r"^[a-z0-9_-]{2,32}$", name):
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
        row = await conn.fetchrow("UPDATE api_keys SET revoked_at = now() WHERE id = $1 AND revoked_at IS NULL RETURNING name", key_id)
    ok = row is not None
    if ok and row["name"]:
        try:
            mcp_tool_output.purge_artifacts(
                getattr(getattr(state, "settings", None), "blob_dir", None),
                sealer=getattr(state, "sealer", None),
                owner_actor=f"key:{row['name']}",
            )
        except Exception:  # noqa: BLE001
            log.warning("purge artifacts on key revoke failed (key_id=%s)", key_id, exc_info=True)
    await audit(who, "key_revoke", {"id": key_id}, {"ok": ok})
    return _json(200 if ok else 404, {"ok": ok})




@api("write")
async def api_goals_jp_clinic(request: Request, who: Principal) -> Response:
    body = await _body(request)
    situation = str(body.get("situation") or "").strip()
    user_draft = str(body.get("user_draft") or "").strip()
    audience = str(body.get("audience") or "").strip()
    goal_title = str(body.get("goal_title") or "").strip()
    if not user_draft:
        return _json(400, {"error": "invalid", "detail": "先写一句你现在会说出口的日语草稿"})
    cfg = None
    try:
        async with state.pool.acquire() as conn:
            cfg = await load_llm_config(conn, state.sealer)
    except Exception:  # noqa: BLE001
        cfg = None
    try:
        result = await jp_clinic.analyze_jp_expression(
            cfg,
            situation=situation,
            user_draft=user_draft,
            audience=audience,
            goal_title=goal_title,
        )
    except ValueError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    return _json(200, result)


@api("write")
async def api_prism_explain(request: Request, who: Principal) -> Response:
    if not who.can("read"):
        return _json(403, {"error": "forbidden", "detail": "需要同时具备 read 与 write 作用域"})
    body = await _body(request)
    topic = str(body.get("topic") or "").strip()
    question = str(body.get("question") or "").strip()
    mode = str(body.get("mode") or "auto").strip()
    if not topic:
        return _json(400, {"error": "invalid", "detail": "先输入你想听懂的概念、架构变化或论文片段"})
    cfg = None
    corpus: list[dict[str, str]] = []
    try:
        async with state.pool.acquire() as conn:
            cfg = await load_llm_config(conn, state.sealer)
            corpus = await cognition_synergy.collect_non_sealed_corpus(conn, state.sealer, getattr(state, "nenrin", None))
    except Exception:  # noqa: BLE001
        cfg = None
    embed_url = str(getattr(getattr(state, "settings", None), "embed_url", "") or "")
    try:
        out = await knowledge_prism.explain_concept(
            cfg, topic=topic, question=question, mode=mode, personal_corpus=corpus, embed_url=embed_url,
        )
    except ValueError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    return _json(200, out)


@api("write")
async def api_prism_sparks(request: Request, who: Principal) -> Response:
    if not who.can("read"):
        return _json(403, {"error": "forbidden", "detail": "需要同时具备 read 与 write 作用域"})
    body = await _body(request)
    focus = str(body.get("focus") or "").strip()
    mode = str(body.get("mode") or "auto").strip()
    cfg = None
    corpus: list[dict[str, str]] = []
    try:
        async with state.pool.acquire() as conn:
            cfg = await load_llm_config(conn, state.sealer)
            corpus = await cognition_synergy.collect_non_sealed_corpus(conn, state.sealer, getattr(state, "nenrin", None))
    except Exception:  # noqa: BLE001
        cfg = None
    embed_url = str(getattr(getattr(state, "settings", None), "embed_url", "") or "")
    out = await knowledge_prism.generate_sparks(cfg, corpus=corpus, focus=focus, mode=mode, embed_url=embed_url)
    return _json(200, out)


@api("write")
async def api_prism_questions(request: Request, who: Principal) -> Response:
    if not who.can("read"):
        return _json(403, {"error": "forbidden", "detail": "需要同时具备 read 与 write 作用域"})
    body = await _body(request)
    focus = str(body.get("focus") or "").strip()
    cfg = None
    corpus: list[dict[str, str]] = []
    try:
        async with state.pool.acquire() as conn:
            cfg = await load_llm_config(conn, state.sealer)
            corpus = await cognition_synergy.collect_non_sealed_corpus(conn, state.sealer, getattr(state, "nenrin", None))
    except Exception:  # noqa: BLE001
        cfg = None
    embed_url = str(getattr(getattr(state, "settings", None), "embed_url", "") or "")
    out = await knowledge_prism.discover_questions(cfg, corpus=corpus, focus=focus, embed_url=embed_url)
    return _json(200, out)


@api("write")
async def api_prism_evolution(request: Request, who: Principal) -> Response:
    if not who.can("read"):
        return _json(403, {"error": "forbidden", "detail": "需要同时具备 read 与 write 作用域"})
    body = await _body(request)
    topic = str(body.get("topic") or "").strip()
    if not topic:
        return _json(400, {"error": "invalid", "detail": "先输入想回看思想演变与理解变化的主题"})
    cfg = None
    corpus: list[dict[str, str]] = []
    try:
        async with state.pool.acquire() as conn:
            cfg = await load_llm_config(conn, state.sealer)
            corpus = await cognition_synergy.collect_evolution_corpus(
                conn, state.sealer, getattr(state, "nenrin", None), topic=topic,
            )
    except Exception:  # noqa: BLE001
        cfg = None
    embed_url = str(getattr(getattr(state, "settings", None), "embed_url", "") or "")
    try:
        out = await knowledge_prism.trace_thought_evolution(cfg, topic=topic, corpus=corpus, embed_url=embed_url)
    except ValueError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    return _json(200, out)


@api("write")
async def api_prism_keep(request: Request, who: Principal) -> Response:
    body = await _body(request)
    title = str(body.get("title") or "").strip()
    content = str(body.get("body") or body.get("hypothesis") or "").strip()
    level = str(body.get("epistemic_level") or "inspiration").strip()
    mechanism = str(body.get("mechanism") or "").strip()
    source_ref = str(body.get("bridge_sources") or "").strip()
    try:
        async with state.pool.acquire() as conn:
            out = await cognition_synergy.save_idea_amber(
                conn,
                state.sealer,
                title=title,
                body=content,
                actor=who.actor,
                on_date=today(),
                epistemic_level=level,
                mechanism=mechanism,
                source_ref=source_ref,
                via="web" if who.kind == "owner" else "api",
            )
    except ValueError as exc:
        return _json(400, {"error": "invalid", "detail": str(exc)})
    await audit(who, "prism_keep_idea", {"level": level}, {"id": out["id"]})
    return _json(200, out)


@api("sealed", owner_only=True)
async def api_next_draft(request: Request, who: Principal) -> Response:
    note = str((await _body(request)).get("note") or "").strip()
    if not note or len(note) > 1000:
        return _json(400, {"error": "invalid", "detail": "写一句处理了哪些，不超过 1000 字"})
    f = await nexts.find(state.nenrin, request.path_params["fact_id"])
    out = await nexts.draft(await state.brain.config(), f, note, today(), transport=getattr(state, "llm_transport", None))
    await audit(who, "next_draft", {"fact": f["id"]}, {"chars": len(out["remaining"])})
    return _json(200, {"original": f["text"], "version": f["version"], **out})


@api("sealed", owner_only=True)
async def api_next_close(request: Request, who: Principal) -> Response:
    b = await _body(request)
    try:
        version = int(b.get("version"))
    except (TypeError, ValueError):
        return _json(400, {"error": "invalid", "detail": "要带 version"})
    f = await nexts.find(state.nenrin, request.path_params["fact_id"])
    out = await nexts.close(state.nenrin, f, version, today(), remaining=str(b.get("remaining") or ""), done=str(b.get("done") or ""))
    await audit(who, "next_close", {"fact": f["id"], "partial": bool(str(b.get("remaining") or "").strip())}, out)
    return _json(200, out)


def routes() -> list[Route]:
    register_error(ActionNotFound, 404, "not_found")
    return [
        Route("/api/nexts/{fact_id:int}/draft", api_next_draft, methods=["POST"]),
        Route("/api/nexts/{fact_id:int}/close", api_next_close, methods=["POST"]),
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
        Route("/api/goals/jp-clinic", api_goals_jp_clinic, methods=["POST"]),
        Route("/api/prism/explain", api_prism_explain, methods=["POST"]),
        Route("/api/prism/sparks", api_prism_sparks, methods=["POST"]),
        Route("/api/prism/questions", api_prism_questions, methods=["POST"]),
        Route("/api/prism/evolution", api_prism_evolution, methods=["POST"]),
        Route("/api/prism/keep", api_prism_keep, methods=["POST"]),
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
