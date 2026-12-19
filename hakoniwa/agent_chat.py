"""钥匙用网页对话那条管道和虹夏说话。

plain_chat 末尾挂 install(模块)。起对话轮次的 _start_nijika 由本人和 agent_chat 共用，
并给所有人补上「这句话是谁说的」和「当前对话不落到钥匙开的那段」。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import anyio
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import chat_bridge_runtime, chat_main, chat_presentation, chat_tasks, daytalk, growth, http_core, persona_cards, relayed_consent, sanctuary, task_specialists
from .auth import agent_author, is_agent_chat
from .brain.llm import load_config
from .chat_side_tasks import has_pending_subconscious

_pc: Any = None


def extra(who: Any) -> dict[str, Any]:
    """这一句交给虹夏时附带的：标明说话人，不带他正在看的页面、歌或空间。"""
    return {
        "reply_form": "page",
        "agent_chat": True,
        "agent_speaker": agent_author(who),
        "actor": who.actor,
        "no_observe": True,
    }


async def may_thread(conn: Any, who: Any, thread_id: int | None) -> bool:
    """本人能看全部。agent_chat 钥匙只能看自己开的那段。"""
    if not is_agent_chat(who):
        return True
    if thread_id is None:
        return False
    return await conn.fetchval("SELECT created_by FROM chat_threads WHERE id=$1", int(thread_id)) == who.actor


async def holds_message(who: Any, message_id: int) -> bool:
    if not is_agent_chat(who):
        return True
    async with http_core.state.pool.acquire() as conn:
        tid = await conn.fetchval("SELECT thread_id FROM chat_messages WHERE id=$1", message_id)
        return await may_thread(conn, who, tid)


def _with_author(orig):
    def _message(sealer, row):
        out = orig(sealer, row)
        keys = row.keys() if hasattr(row, "keys") else ()
        author = str(row["author"] or "") if "author" in keys else ""
        if author:
            out["author"] = author
        return out
    return _message


async def _current_thread(conn, sealer, *, include_personas: bool = False):
    """只看本人最近发言，主对话长期续接，其余对话按气泡时限判断。"""
    rows = await conn.fetch(
        """SELECT m.thread_id, m.parts, m.created_at, t.pin_key,
                  LEAST(m.created_at, t.updated_at) > now() - make_interval(secs => $1) AS fresh
           FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id
           WHERE m.role='user' AND m.parts <> '' AND m.author = '' AND NOT t.archived AND t.created_by = '' AND COALESCE(t.thread_kind, 'chat') <> 'task'
             AND ($2 OR NOT EXISTS(SELECT 1 FROM persona_cards p WHERE p.thread_id=t.id))
             AND NOT EXISTS(SELECT 1 FROM settings ws WHERE (ws.key LIKE 'xia.workspace.%' AND ws.value=t.id::text) OR ws.key='xia.workspace_tid.'||t.id::text)
           ORDER BY m.id DESC LIMIT 12""",
        _pc.BUBBLE_CONTINUE.total_seconds(), include_personas,
    )
    for row in rows:
        if not daytalk.is_probe(_pc._plain(_pc._parts(sealer, row["parts"]))):
            fresh = bool(row["fresh"]) or (row["pin_key"] == _pc.MAIN_PIN_KEY)
            return {"id": int(row["thread_id"]), "spoken_at": row["created_at"], "fresh": fresh}
    return None


async def _start_nijika(job) -> None:
    """原来的起一轮，加上：只接这把钥匙自己的会话链，并把钥匙的作用域交下去收窄。"""
    async with job.pool.acquire() as conn:
        # 重答与并发时，本轮的原话是当前回答的父消息，不一定是这段对话里的最新一句。
        allow_handoff = bool(job.extra.get("task_handoff"))
        thread = await conn.fetchrow(
            """SELECT t.pin_key, t.thread_kind, t.task_specialist, t.task_domain, t.task_source,
                      t.task_execution_identity, t.task_generation, u.id AS origin_mid, u.author AS origin_author
               FROM chat_threads t
               LEFT JOIN chat_messages a ON a.id=$2 AND a.thread_id=t.id AND a.role='assistant'
               LEFT JOIN chat_messages u ON u.id=a.parent_id AND u.thread_id=t.id AND u.role='user'
                    AND (u.author='' OR ($3 AND u.author=$4))
               WHERE t.id=$1""",
            job.thread_id, job.message_id, allow_handoff, chat_tasks.TASK_HANDOFF_AUTHOR,
        )
        owner_turn = job.trigger == "owner" and not job.extra.get("agent_chat")
        if not thread or (owner_turn and (not thread["origin_mid"] or thread["origin_mid"] != job.user_id)):
            raise _pc.ChatError("找不到这条回答对应的原话")
        rows = await _pc._path(conn, job.user_id)
        thread_run = await _pc._chain_run(conn, job.sealer, rows[:-1], job.extra.get("chat_scope"))
        page_turns = [] if job.extra.get("chat_scope") else await _pc._page_turns(conn, job.sealer, rows[:-1])
        proactive_turns = [] if job.extra.get("chat_scope") else _pc._proactive_turns_since_chained(job.sealer, rows[:-1], thread_run)
        if job.extra.get("agent_chat") and thread_run is not None:
            same = await conn.fetchval(
                """WITH RECURSIVE chain AS (
                       SELECT id, thread_id, trigger, 1 AS depth FROM butler_runs WHERE id=$1
                       UNION ALL
                       SELECT b.id, b.thread_id, b.trigger, c.depth + 1
                       FROM butler_runs b JOIN chain c ON b.id = c.thread_id
                       WHERE c.depth < 2000
                   )
                   SELECT coalesce(bool_and(trigger = $2), false) FROM chain""",
                thread_run, job.trigger,
            )
            if not same:
                thread_run = None
        role_card = await persona_cards.thread_card(conn, job.sealer, job.thread_id)
    text, file_ids = _pc._said_to_her(_pc._parts(job.sealer, rows[-1]["parts"]))
    if not text.strip() and not file_ids:
        raise _pc.ChatError("这句话是空的，没有东西可以交给她")
    context: dict[str, Any] = {
        "reply_form": "page", "_caller_scopes": list(job.scopes), **job.extra,
        **persona_cards.thread_route_context(job.thread_id, thread["pin_key"], _pc.PIN_LABEL),
    }
    context.pop("origin_message_id", None)
    if not role_card and thread["origin_mid"] and (
        owner_turn or (allow_handoff and str(thread["thread_kind"] or "") == "task")
    ):
        context["origin_message_id"] = int(thread["origin_mid"])
    if str(thread["thread_kind"] or "") == "task":
        domain, exec_prof = task_specialists.resolve_specialist(thread["task_domain"] or thread["task_specialist"], strict=False)
        exec_id = str(thread["task_execution_identity"] or "owner_task")
        context["task_thread"] = True
        context["main_thread"] = False
        context["task_specialist"] = domain
        context["task_domain"] = domain
        context["task_execution_profile"] = exec_prof
        context["task_source"] = str(thread["task_source"] or "user")
        context["task_execution_identity"] = exec_id
        context["task_generation"] = int(thread["task_generation"] or 0)
    if context.get("agent_chat"):
        context["_caller_scopes"] = list(job.scopes)
        context["no_observe"] = True
        context["main_thread"] = False
    if role_card:
        context = {
            "chat_thread_id": job.thread_id, "main_thread": False, "reply_form": "page",
            "_caller_scopes": list(job.scopes),
            **{k: job.extra[k] for k in ("no_observe", "sensitive") if k in job.extra},
        }
        page_turns, proactive_turns, file_ids = [], [], []
    if page_turns:
        context["page_turns"] = page_turns
    if file_ids:
        context["chat_file_ids"] = file_ids
    if chat_presentation.eligible(job.trigger, context):
        job.presentation_question = text
    async with _pc._runs_lock:
        if job.stop_requested:
            return
        async with job.pool.acquire() as conn:
            msg_state = await conn.fetchrow("SELECT status, run_id FROM chat_messages WHERE id=$1", job.message_id)
        if msg_state is None or msg_state["status"] != "streaming":
            job.stop_requested = True
            return
        if msg_state["run_id"] is not None:
            job.run_id = int(msg_state["run_id"])
            return
        supports_bind = bool(getattr(http_core.state.brain, "supports_chat_message_bind", False))
        start_kw: dict[str, Any] = {"thread_id": thread_run, "context": context, "delivered": proactive_turns}
        if supports_bind:
            start_kw["chat_message_id"] = job.message_id
        try:
            run_id = await http_core.state.brain.start("ask", job.trigger, text, **start_kw)
        except chat_bridge_runtime.ChatMessageStoppedError:
            job.stop_requested = True
            return
        except (_pc.ButlerOff, ValueError) as exc:
            raise _pc.ChatError(f"没叫到小夏：{exc}") from exc
        job.run_id = int(run_id)
        if not supports_bind:
            async def _persist_run_link() -> None:
                async with job.pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE chat_messages SET run_id=$2 WHERE id=$1 AND status='streaming' AND run_id IS NULL",
                        job.message_id, job.run_id,
                    )
                    await conn.execute(
                        "UPDATE task_turns SET run_id=$2 WHERE assistant_message_id=$1 AND run_id IS NULL",
                        job.message_id, job.run_id,
                    )

            await asyncio.shield(_persist_run_link())


def _wrap_start(orig):
    async def start_turn(who, tid, parent_id, text, file_ids, model, extra_ctx, audit_as="chat_send", on_tx=None):
        if is_agent_chat(who):
            return await _agent_start(who, tid, parent_id, text, file_ids, extra_ctx, audit_as, on_tx)
        return await orig(who, tid, parent_id, text, file_ids, model, extra_ctx, audit_as=audit_as, on_tx=on_tx)
    return start_turn


async def _agent_start(who, tid, parent_id, text, file_ids, extra_ctx, audit_as, on_tx):
    st = http_core.state
    async with st.pool.acquire() as conn:
        created_by = await conn.fetchval("SELECT created_by FROM chat_threads WHERE id=$1", tid)
        if created_by is None or created_by != who.actor:
            return _pc._not_found("没有这段对话")
        if file_ids:
            raise ValueError("代理对话只收文字")
        role_card = await persona_cards.thread_card(conn, st.sealer, tid)
        if role_card and any(extra_ctx.get(k) for k in ("chat_scope", "focus_context", "kit_snapshot", "music", "space")):
            raise ValueError("角色隔离体验目前仅支持文字对话")
        if parent_id is not None:
            parent = await conn.fetchrow("SELECT thread_id, role FROM chat_messages WHERE id=$1", parent_id)
            if parent is None or parent["thread_id"] != tid or parent["role"] != "assistant":
                raise ValueError("parent_id 要是这段对话里的一条回答，或者 null（这段对话的第一句）")
        focus = extra_ctx.get("focus_context")
        extra_mut = dict(extra_ctx or {})
        user_extra_parts: list[dict[str, Any]] = []
        try:
            async with conn.transaction():
                await conn.execute("SELECT 1 FROM chat_threads WHERE id=$1 FOR UPDATE", tid)
                bound = await sanctuary.kit_focus(conn, st.sealer, extra_mut.get("chat_scope"), extra_mut.pop("kit_snapshot", None), who)
                if bound:
                    focus = extra_mut["focus_context"] = bound
                if parent_id is not None and on_tx is None:
                    has_user = await conn.fetchval("SELECT 1 FROM chat_messages WHERE parent_id=$1 AND role='user' LIMIT 1", parent_id)
                    if not has_user:
                        for _ in range(8):
                            nxt = await conn.fetchval(
                                "SELECT id FROM chat_messages WHERE parent_id=$1 AND role='assistant' ORDER BY id DESC LIMIT 1",
                                parent_id,
                            )
                            if nxt is None:
                                break
                            if await conn.fetchval("SELECT 1 FROM chat_messages WHERE parent_id=$1 AND role='user' LIMIT 1", nxt):
                                parent_id = int(nxt)
                                break
                            parent_id = int(nxt)
                latest = await conn.fetchval("SELECT id FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", tid)
                if latest is not None and parent_id != latest:
                    if role_card:
                        raise ValueError("角色隔离体验暂不支持修改旧分支")
                    extra_mut["branch_reset"] = True
                if on_tx is not None:
                    tx_out = await on_tx(conn)
                    if isinstance(tx_out, Response):
                        raise _pc._TxAbort(tx_out)
                    if isinstance(tx_out, str):
                        text = tx_out
                    elif isinstance(tx_out, dict):
                        if isinstance(tx_out.get("text"), str):
                            text = tx_out["text"]
                        if isinstance(tx_out.get("user_parts"), list):
                            user_extra_parts = [part for part in tx_out["user_parts"] if isinstance(part, dict)]
                        if isinstance(tx_out.get("extra"), dict):
                            extra_mut.update(tx_out["extra"])
                elif parent_id is not None:
                    raw = await conn.fetchval("SELECT parts FROM chat_messages WHERE id=$1 FOR UPDATE", parent_id)
                    if raw:
                        parts_now = _pc._parts(st.sealer, raw)
                        if any(
                            part.get("type") in ("widget", "suggestions")
                            and part.get("state", "open") == "open"
                            and part.get("dismiss_on_move_on", True)
                            for part in parts_now
                        ):
                            dismissed = [
                                (
                                    {**part, "state": "dismissed"}
                                    if part.get("type") in ("widget", "suggestions")
                                    and part.get("state", "open") == "open"
                                    and part.get("dismiss_on_move_on", True)
                                    else part
                                )
                                for part in parts_now
                            ]
                            await conn.execute(
                                "UPDATE chat_messages SET parts=$2 WHERE id=$1",
                                parent_id, _pc._seal_parts(st.sealer, dismissed),
                            )
                parts = user_extra_parts + ([{"type": "text", "text": text}] if text.strip() else [])
                model = "" if role_card else _pc._her_model(await load_config(conn, st.sealer))
                user = await conn.fetchrow(
                    """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at, focus, author)
                       VALUES ($1, $2, 'user', 'user', $3, 'done', now(), $4, $5) RETURNING *""",
                    tid, parent_id, _pc._seal_parts(st.sealer, parts),
                    st.sealer.seal(json.dumps(focus, ensure_ascii=False)) if focus else "", agent_author(who),
                )
                assistant = await conn.fetchrow(
                    """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, model, status)
                       VALUES ($1, $2, 'assistant', $4, $3, 'streaming') RETURNING *""",
                    tid, user["id"], model, role_card["id"] if role_card else "nijika",
                )
                await conn.execute(
                    "UPDATE chat_threads SET updated_at=now(), archived=CASE WHEN pin_key IS NOT NULL THEN false ELSE $2 END WHERE id=$1",
                    tid, role_card is None and daytalk.is_probe(text),
                )
                thread = await _pc._thread_full(conn, st.sealer, tid)
        except _pc._TxAbort as ab:
            return ab.response
    job = _pc._launch(
        thread=thread, user=_pc._message(st.sealer, user), assistant=_pc._message(st.sealer, assistant),
        user_id=user["id"], model=model, who=who, extra=extra_mut,
    )
    await http_core.audit(
        who, audit_as, {"thread": tid, "model": model, "files": 0, "form": extra_ctx.get("reply_form") or "page"},
        {"message": job.message_id},
    )
    return job


def _wrap_threads(orig):
    async def api_threads(request, who):
        if is_agent_chat(who):
            return await _thread_list(request, who)
        return await orig(request, who)
    return api_threads


def _wrap_create(orig):
    async def api_thread_create(request, who):
        if not is_agent_chat(who):
            return await orig(request, who)
        st = http_core.state
        async with st.pool.acquire() as conn:
            row = await conn.fetchrow("INSERT INTO chat_threads(created_by) VALUES ($1) RETURNING *", who.actor)
        return http_core._json(200, {"thread": persona_cards.thread_view(st.sealer, row)})
    return api_thread_create


def _wrap_thread(orig):
    async def api_thread(request, who):
        if is_agent_chat(who):
            return await _read_thread(request, who)
        return await orig(request, who)
    return api_thread


def _wrap_send(orig):
    async def api_send(request, who):
        if not is_agent_chat(who):
            return await orig(request, who)
        tid = request.path_params["thread_id"]
        body = await http_core._body(request)
        text, file_ids = _pc._said(body)
        parent_id = body.get("parent_id")
        if parent_id is not None and (isinstance(parent_id, bool) or not isinstance(parent_id, int)):
            raise ValueError("parent_id 要是一条回答的 id，或者 null")
        if file_ids:
            raise ValueError("代理对话只收文字")
        if (busy := _pc._busy()) is not None:
            return busy
        ctx = extra(who)
        raw_cid = str(body.get("consent_id") or "").strip()
        raw_rc = body.get("relayed_consent")
        if raw_cid or raw_rc is not None:
            st = http_core.state
            async with st.pool.acquire() as conn, conn.transaction():
                consent = await relayed_consent.resolve_for_enqueue(
                    conn, st.sealer, st.settings, who,
                    consent_id=raw_cid, relayed_consent=raw_rc, default_matter=text[:400],
                )
            if consent is not None:
                ctx.update(relayed_consent.enqueue_context_fields(consent))
        return await _pc._send_into(who, tid, parent_id, text, file_ids, "", ctx)
    return api_send


def _wrap_hold(orig, missing: str):
    async def wrapped(request, who):
        if is_agent_chat(who) and not await holds_message(who, int(request.path_params["message_id"])):
            return _pc._not_found(missing)
        return await orig(request, who)
    return wrapped


def _wrap_routes(orig):
    def routes():
        agent = http_core.api("agent_chat")
        handlers = {
            ("/api/chat/models", "GET"): _pc.api_models,
            ("/api/chat/threads", "GET"): _pc.api_threads,
            ("/api/chat/threads", "POST"): _pc.api_thread_create,
            ("/api/chat/threads/{thread_id:int}", "GET"): _pc.api_thread,
            ("/api/chat/threads/{thread_id:int}/messages", "POST"): _pc.api_send,
            ("/api/chat/messages/{message_id:int}/events", "GET"): _pc.api_events,
            ("/api/chat/messages/{message_id:int}/stop", "POST"): _pc.api_stop,
        }
        out = []
        for route in orig():
            methods = route.methods or ()
            chosen = next((m for m in ("GET", "POST") if m in methods and (route.path, m) in handlers), None)
            if chosen is None:
                out.append(route)
            else:
                out.append(Route(route.path, agent(handlers[(route.path, chosen)]), methods=[chosen]))
        return out
    return routes


async def _thread_list(request: Request, who: Any) -> Response:
    st = http_core.state
    qp = request.query_params
    archived = (qp.get("archived") or "0").lower() in ("1", "true", "yes")
    q = (qp.get("q") or "").strip().casefold()
    limit = max(1, min(_pc._int_param(qp.get("limit"), 50, "limit"), 100))
    before = _pc._parse_before(qp.get("before"))
    actor = who.actor
    async with st.pool.acquire() as conn:
        if q:
            found = await _search_own(conn, st.sealer, q, actor, archived=archived, limit=limit, before=before)
            return http_core._json(200, {"threads": found[:limit], "more": len(found) > limit})
        rows = await conn.fetch(
            """SELECT * FROM chat_threads
               WHERE created_by=$1 AND archived=$2 AND ($3::timestamptz IS NULL OR updated_at < $3)
               ORDER BY updated_at DESC, id DESC LIMIT $4""",
            actor, archived, before, limit + 1,
        )
        ids = [row["id"] for row in rows]
        msgs = await conn.fetch(
            """SELECT DISTINCT ON (thread_id) thread_id, parts FROM chat_messages
               WHERE thread_id = ANY($1::bigint[]) AND parts <> '' ORDER BY thread_id, id DESC""",
            ids,
        ) if ids else []
        last = {msg["thread_id"]: _pc._plain(_pc._parts(st.sealer, msg["parts"])) for msg in msgs}
        items = [persona_cards.thread_view(st.sealer, row, _pc._preview_text(last.get(row["id"], ""))) for row in rows]
    return http_core._json(200, {"threads": items[:limit], "more": len(items) > limit})


async def _search_own(conn, sealer, q, actor, *, archived, limit, before):
    """只在这把钥匙自己的对话里找。扫的范围和 search_threads 一样，但不会扫到本人的。"""
    rows = await conn.fetch(
        """SELECT * FROM chat_threads
           WHERE created_by=$1 AND archived=$2 AND ($3::timestamptz IS NULL OR updated_at < $3)
           ORDER BY updated_at DESC, id DESC LIMIT $4""",
        actor, archived, before, _pc.SEARCH_SCAN,
    )
    ids = [row["id"] for row in rows]
    msgs = await conn.fetch(
        "SELECT thread_id, parts FROM chat_messages WHERE thread_id = ANY($1::bigint[]) AND parts <> '' ORDER BY id DESC",
        ids,
    ) if ids else []

    def _decrypt():
        texts: dict[int, list[str]] = {}
        for msg in msgs:
            texts.setdefault(msg["thread_id"], []).append(_pc._plain(_pc._parts(sealer, msg["parts"])))
        return [
            (row, texts.get(row["id"], []), persona_cards.thread_view(
                sealer, row, _pc._one_line((texts.get(row["id"]) or [""])[0])[:60],
            ))
            for row in rows
        ]

    items = await anyio.to_thread.run_sync(_decrypt)
    terms = [part for part in (q or "").casefold().split() if part]
    found = []
    for _row, mine, item in items:
        title_cf = item["title"].casefold()
        hit = next((piece for piece in mine if all(word in piece.casefold() for word in terms)), None) if terms else None
        if hit is None and terms and not all(word in title_cf for word in terms):
            hit = next((piece for piece in mine if all(word in f"{title_cf}\n{piece.casefold()}" for word in terms)), None)
            if hit is None:
                continue
        if hit is not None:
            flat = _pc._one_line(hit)
            flat_cf = flat.casefold()
            at = flat_cf.find(q) if q else -1
            if at < 0:
                for word in terms:
                    at = flat_cf.find(word)
                    if at >= 0:
                        break
            at = max(0, at)
            item["hit"] = ("…" if at > 20 else "") + flat[max(0, at - 20):at + 40]
        found.append(item)
        if len(found) > limit:
            break
    return found


async def _read_thread(request: Request, who: Any) -> Response:
    st = http_core.state
    tid = request.path_params["thread_id"]
    qp = request.query_params
    has_window = ("limit" in qp) or ("before_id" in qp)
    limit = _pc._int_param(qp.get("limit"), 120, "limit") if "limit" in qp else None
    before_id = _pc._int_param(qp.get("before_id"), 0, "before_id") if qp.get("before_id") else None
    async with st.pool.acquire() as conn:
        if not await may_thread(conn, who, tid):
            return _pc._not_found("没有这段对话")
        thread = await _pc._thread_full(conn, st.sealer, tid, include_personas=persona_cards.owner_can_read(who))
        if thread is None:
            return _pc._not_found("没有这段对话")
        rows, has_more, earliest_id = await chat_main.slice_thread_messages(conn, tid, limit=limit, before_id=before_id)
        messages = [_pc._message(st.sealer, row) for row in rows]
        await _pc._fresh_items(conn, st.sealer, messages)
        marks = await growth.marks_for(conn, [msg["id"] for msg in messages if msg["role"] == "assistant"])
        for msg in messages:
            if msg["id"] in marks:
                msg["mark"] = marks[msg["id"]]
        pending = await has_pending_subconscious(conn, tid)
    out: dict[str, Any] = {"thread": thread, "messages": messages, "pending_followup": pending}
    if has_window:
        out["has_more"] = has_more
        out["earliest_id"] = earliest_id
    return http_core._json(200, out)


def install(mod) -> None:
    global _pc
    _pc = mod
    mod._message = _with_author(mod._message)
    mod.start_turn = _wrap_start(mod.start_turn)
    mod.api_threads = _wrap_threads(mod.api_threads)
    mod.api_thread_create = _wrap_create(mod.api_thread_create)
    mod.api_thread = _wrap_thread(mod.api_thread)
    mod.api_send = _wrap_send(mod.api_send)
    mod.api_events = _wrap_hold(mod.api_events, "没有这条回答")
    mod.api_stop = _wrap_hold(mod.api_stop, "没有这条回答")
    mod.routes = _wrap_routes(mod.routes)
    mod._agent_extra = extra

    async def _stop_task_message(request: Request, who: Any, mid: int) -> Response:
        req = Request({**request.scope, "path_params": {**request.path_params, "message_id": mid}}, request.receive)
        return await mod.api_stop(req, who)

    async def _steer_task_message(request: Request, who: Any, mid: int, text: str) -> Response:
        raw_body = json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
        sent = False

        async def _recv() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        req = Request({**request.scope, "path_params": {**request.path_params, "message_id": mid}}, _recv)
        return await mod.api_steer(req, who)

    async def _recover_message_launch(
        pool: Any,
        sealer: Any,
        *,
        who: Any,
        thread_id: int,
        user_message_id: int,
        assistant_message_id: int,
        extra: dict[str, Any],
        on_tx: Any = None,
    ) -> Any:
        """Phase B (P0-06 / R7 P0-03): 恢复原消息启动前，在同一持锁事务内复核：
        1. 线程未归档、未停止、未终态；
        2. 待恢复的 assistant 仍是 chat_threads.task_active_message_id；
        3. task_turns 对应代际与线程当前 task_generation 一致（用户已开新轮次则绝不恢复旧消息）；
        4. 执行共享 on_tx 授权校验。"""
        live = mod._live_job(int(assistant_message_id))
        if live is not None:
            return live
        async with pool.acquire() as c, c.transaction():
            t_row = await c.fetchrow(
                """SELECT id, thread_kind, archived, task_status, task_stop_requested_at,
                          task_generation, task_active_message_id
                   FROM chat_threads WHERE id = $1 FOR UPDATE""",
                int(thread_id),
            )
            if t_row is None or bool(t_row["archived"]):
                return None
            if str(t_row["thread_kind"] or "") == "task":
                if (
                    t_row["task_stop_requested_at"] is not None
                    or str(t_row["task_status"] or "") in ("done", "failed", "stopped")
                ):
                    return None
                if t_row["task_active_message_id"] is None or int(t_row["task_active_message_id"]) != int(assistant_message_id):
                    return None
                turn_gen = await c.fetchval(
                    "SELECT task_generation FROM task_turns WHERE task_thread_id = $1 AND assistant_message_id = $2",
                    int(thread_id),
                    int(assistant_message_id),
                )
                if turn_gen is not None and int(turn_gen) != int(t_row["task_generation"] or 0):
                    return None
            if callable(on_tx):
                rej = await on_tx(c)
                if rej is not None:
                    return rej
            u_row = await c.fetchrow("SELECT * FROM chat_messages WHERE id = $1 AND thread_id = $2", int(user_message_id), int(thread_id))
            a_row = await c.fetchrow("SELECT * FROM chat_messages WHERE id = $1 AND thread_id = $2 FOR UPDATE", int(assistant_message_id), int(thread_id))
            if u_row is None or a_row is None or str(a_row["status"] or "") != "streaming" or a_row["run_id"] is not None:
                return None
            thread = await mod._thread_full(c, sealer, int(thread_id))
        return mod._launch(
            thread=thread,
            user=mod._message(sealer, u_row),
            assistant=mod._message(sealer, a_row),
            user_id=int(u_row["id"]),
            model=str(a_row["model"] or ""),
            who=who,
            extra=dict(extra or {}),
        )

    chat_tasks.register_runtime(
        start_turn_fn=mod.start_turn,
        stop_message_fn=_stop_task_message,
        steer_message_fn=_steer_task_message,
        live_job_fn=mod._live_job,
        recover_launch_fn=_recover_message_launch,
    )
