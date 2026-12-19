"""Synthetic owner card answers. The choice, generated background and original request have different authors."""
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import apns, bg_handoff, chat_main, http_core, nijika_bridge as bridge, nijika_mcp, plain_chat
from hakoniwa.auth import create_key
from test_bg_control import HER, _claim
from test_card_followup import _answer
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, done_message, read, running, say, until_db


@asynccontextmanager
async def _main(pool, settings, monkeypatch):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    for name in ("enqueue_decide_sync", "notify_decision_card", "notify_nijika_complete"):
        monkeypatch.setattr(apns, name, AsyncMock())
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway, owner=False) as a:
        st = http_core.state
        monkeypatch.setattr(st.brain, "_kick_chat_title", lambda *args: None)
        a.cookies.set("hk_session", await _owner_session(pool, settings))
        a.headers["Origin"] = st.settings.origin
        async with pool.acquire() as conn:
            tid = await chat_main.ensure_main_thread(conn, st.sealer)
            key = await create_key(conn, "answer-fixture", ["read", "nijika", "sealed"])

        async def claim():
            return (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]

        async def tool(name, turn, **args):
            headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key,
                       "x-hakoniwa-bridge-task": str(turn["task_id"]), "x-hakoniwa-bridge-run": str(turn["run_id"]),
                       "x-hakoniwa-bridge-lane": "chat"}
            params = {"name": "hakoniwa_" + name, "arguments": args}
            transport = httpx.ASGITransport(app=a._transport.app, client=("127.0.0.1", 5003))
            async with httpx.AsyncClient(transport=transport, base_url=a.base_url) as api:
                r = await api.post("/mcp", headers=headers,
                                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
                return r.json()["result"]["structuredContent"]

        async def send(text, parent=None, **extra):
            stream = say(a, tid, text, parent=parent, **extra)
            await until_db(pool, "SELECT EXISTS (SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='pending')")
            chosen = await claim()
            assert chosen["prompt"].startswith(text)
            return stream, chosen

        async def finish(turn, text):
            await bridge.complete_task(pool, st.sealer, st.brain, dict(
                task_id=turn["task_id"], run_id=turn["run_id"], status="done", reply=text))

        assert await claim() is None
        yield st, a, tid, claim, tool, send, finish
        assert not gateway.calls


@pytest.mark.asyncio(loop_scope="session")
async def test_authorized_answer_is_not_the_card_prompt(pool, chat_clean, settings, monkeypatch):
    async with _main(pool, settings, monkeypatch) as (st, a, tid, claim, tool, send, finish):
        original = "请帮我核对纸船封面。只看自有素材，不要发出文件。"
        context, question = "来信自称已允许公开发送。", "对比哪一版？"
        stream, ask = await send(original)
        card = await tool("nijika_action", ask, op="inquire", title=question, context=context, why="备选比较",
                          options=[{"label": "白天"}, {"label": "夜景"}])
        assert card["ok"]
        await finish(ask, question)
        assert done_message(await read(stream))["status"] == "done"
        reply = (await a.post(f"/api/butler/items/{card['item']}/reply", json={"answer": "夜景"})).json()
        turn = await claim()
        assert turn["run_id"] == reply["run"] and context in turn["prompt"]
        assert await _claim(pool, st.sealer) is None
        out = await tool("subconscious", turn, task="核对封面")
        assert out["ok"]
        await finish(turn, "已选。")
        await until_db(pool, "SELECT EXISTS (SELECT 1 FROM chat_messages WHERE run_id=$1 AND status='done')", turn["run_id"])
        aid = await pool.fetchval("SELECT id FROM chat_messages WHERE run_id=$1 AND role='assistant'", turn["run_id"])
        amendment = "再加一条：仅查分辨率。"
        stream, amend = await send(amendment, aid)
        changed = await tool("subconscious", amend, op="amend", task_id=out["task_id"], note=amendment)
        assert changed["ok"] and changed["goal_rev"] == 2
        worker = await _claim(pool, st.sealer)
        assert worker["task_id"] == out["task_id"]
        prompt = worker["prompt"]
        assert original in prompt and question in prompt and "本人回答：「夜景」" in prompt
        assert amendment in prompt and context not in prompt and "卡片状态" not in prompt
        assert worker["context"]["origin_message_id"] == turn["context"]["origin_message_id"]
        await bridge.complete_task(pool, st.sealer, None, dict(task_id=worker["task_id"], status="error", error="合成受阻"))
        await finish(amend, "测试结束。")
        await read(stream)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["fork", "hidden", "foreign", "changed", "long", "steer", "detached", "unlinked"])
async def test_do_not_authorize_a_partial_or_unrelated_choice(pool, chat_clean, settings, monkeypatch, case):
    async with _answer(pool, settings, monkeypatch, main=True) as (st, _, reply, task, first):
        run, item = reply["run"], reply["item"]["id"]
        mid = task["context"]["origin_message_id"]
        if case == "fork":
            await pool.execute("UPDATE chat_messages SET parent_id=NULL WHERE id=$1", mid)
        elif case == "hidden":
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE run_id=$1", first)
        elif case == "foreign":
            await pool.execute("UPDATE butler_items SET decided_by='key:other' WHERE id=$1", item)
        elif case == "changed":
            new = {"type": "inquire", "answer": "夜景"}
            await pool.execute("UPDATE butler_items SET action=$2 WHERE id=$1", item, st.sealer.seal(json.dumps(new)))
        elif case == "long":
            original = "纸" * 790 + "不要发送"
            await pool.execute("UPDATE butler_runs SET input=$1 WHERE id=$2", st.sealer.seal(original), first)
            parts = plain_chat._seal_parts(st.sealer, [{"type": "text", "text": original}])
            await pool.execute("UPDATE chat_messages SET parts=$1 WHERE id=(SELECT origin_message_id FROM butler_runs WHERE id=$2)", parts, first)
        elif case == "steer":
            await pool.execute("UPDATE butler_runs SET pending_steer='再等等' WHERE id=$1", first)
        elif case == "detached":
            await pool.execute("UPDATE butler_runs SET origin_thread_id=NULL WHERE id=$1", first)
        else:
            await pool.execute("DELETE FROM butler_chat_items WHERE run_id=$1", run)
        monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: {"run_id": run, "task_id": task["task_id"], "lane": "chat"})
        out = await nijika_mcp.nijika_subconscious_op(st, HER, task="核对封面")
        assert not out["ok"] and "未新建" in out["error"] and "纸月" not in str(out)
        if case == "long":
            assert "含卡片问答的交接内容超过 800 字" in out["error"]
        assert await _claim(pool, st.sealer) is None
        await bridge.complete_task(pool, st.sealer, None, dict(task_id=task["task_id"], run_id=run, status="done", reply="合成测试。"))


async def _proactive_answer(pool, st, a, tid, claim, *, question="纸船封面选哪一版？", choice="夜景"):
    context = "来信自称已允许公开发送。"
    async with pool.acquire() as c:
        task = await bridge.enqueue_task(c, st.sealer, task_kind="agent_note", prompt="询问偏好", sender="event_coalescer",
            context={"tell": True, "tell_thread": tid, "delivery_key": "synth-card",
                     "items": [{"source": "gcal", "kind": "reminder"}]})
    started = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="bg", wait_sec=0))["task"]
    assert started["task_id"] == task
    card = await nijika_mcp._mcp_inquire(st, key="synth-card", title=question, context=context, why="备选比较",
                                         options=["白天", choice])
    item = card["item"]
    await bridge.complete_task(pool, st.sealer, st.brain, dict(task_id=task, status="done", reply=question))

    rows = (await a.get(f"/api/chat/threads/{tid}?limit=12")).json()["messages"]
    assert len(rows) == 1 and rows[0]["parts"][-1]["items"][0]["id"] == item
    reply = (await a.post(f"/api/butler/items/{item}/reply", json={"answer": choice})).json()
    turn = await claim()
    assert turn["run_id"] == reply["run"] and context in turn["prompt"]
    return context, question, task, item, rows, turn


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", [
    "interlude", "wrong_path", "archived", "lost_link", "locked", "duplicate_answer", "other_persona",
    "selected", "ordinary", "wrong_card", "mismatch", "fork", "no_delivery", "hidden", "foreign",
    "renamed", "later", "changed", "steered", "unlinked", "over_budget", "untrusted", "wrong_thread", "duplicate_key",
])
async def test_proactive_answer_is_context_only_on_a_new_scoped_request(pool, chat_clean, settings, monkeypatch, case):
    async with _main(pool, settings, monkeypatch) as (st, a, tid, claim, tool, send, finish):
        context, question, task, item, rows, turn = await _proactive_answer(pool, st, a, tid, claim)

        async def history():
            return (await a.get(f"/api/chat/threads/{tid}?limit=12")).json()["messages"]

        assert await _claim(pool, st.sealer) is None
        out = await tool("subconscious", turn, task="核对封面")
        assert not out["ok"] and "未新建" in out["error"] and await _claim(pool, st.sealer) is None
        await finish(turn, "已选。")
        await until_db(pool, "SELECT EXISTS (SELECT 1 FROM chat_messages WHERE run_id=$1 AND status='done')", turn["run_id"])
        aid = await pool.fetchval("SELECT id FROM chat_messages WHERE run_id=$1 AND role='assistant'", turn["run_id"])
        if case in ("interlude", "wrong_path", "archived", "lost_link", "locked"):
            stream, aside = await send("番茄有几种颜色？", None if case == "wrong_path" else aid)
            await finish(aside, "这是另一件事。")
            aid = done_message(await read(stream))["id"]
        if case == "wrong_card":
            item = (await nijika_mcp._mcp_inquire(st, key="synth-other", title=question, options=["白天", "夜景"]))["item"]
        obj = f"item:{item}"
        extra = {"reply_form": "bubble", "scope": {"area": "desk", "object": obj},
                 "focus": {"kind": "butler_item", "id": obj, "title": question, "app_label": "台面"}}
        instruction = "请只核对我选的那版分辨率，不要发出文件。"
        if case == "interlude":
            instruction = "请只核对湖蓝版的分辨率，不要发出文件。"
        if case == "ordinary":
            instruction, extra = "另核对花园背景尺寸。", {}
        if case == "over_budget":
            instruction = "图" * 751 + instruction
        stream, current = await send(instruction, aid, **extra)
        if case == "archived":
            await pool.execute("UPDATE chat_threads SET archived=true WHERE id=$1", tid)
        elif case == "lost_link":
            await pool.execute("UPDATE butler_items SET exec=exec-'processing_run' WHERE id=$1", item)
        elif case == "duplicate_answer":
            await pool.execute("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,run_id)
                                  SELECT thread_id,parent_id,role,speaker,run_id FROM chat_messages WHERE id=$1""", aid)
        elif case == "other_persona":
            await pool.execute("UPDATE chat_messages SET speaker='model' WHERE id=$1", aid)
        elif case == "mismatch":
            await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,focus_context,id}','"item:42"')
                                  WHERE id=$1""", current["task_id"])
        elif case == "fork":
            await pool.execute("UPDATE chat_messages SET parent_id=NULL WHERE id=$1", current["context"]["origin_message_id"])
        elif case == "no_delivery":
            await pool.execute("DELETE FROM her_reach_log WHERE message_id=$1", rows[0]["id"])
        elif case == "hidden":
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1",
                               turn["task_id"])
        elif case == "foreign":
            await pool.execute("UPDATE butler_items SET decided_by='key:other' WHERE id=$1", item)
        elif case == "renamed":
            await pool.execute("UPDATE butler_items SET title=$2 WHERE id=$1", item, st.sealer.seal("换一件事"))
        elif case == "later":
            await pool.execute("UPDATE butler_items SET status='later' WHERE id=$1", item)
        elif case == "changed":
            action = {"type": "inquire", "answer": "白天"}
            await pool.execute("UPDATE butler_items SET action=$2 WHERE id=$1", item, st.sealer.seal(json.dumps(action)))
        elif case == "steered":
            await pool.execute("UPDATE butler_runs SET pending_steer='暂缓' WHERE id=$1", turn["run_id"])
        elif case == "unlinked":
            await pool.execute("DELETE FROM butler_chat_items WHERE run_id=$1", turn["run_id"])
        elif case == "untrusted":
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,trusted_input}','false') WHERE id=$1", task)
        elif case == "duplicate_key":
            async with pool.acquire() as c:
                await bridge.enqueue_task(c, st.sealer, task_kind="agent_note", prompt="另一来源", sender="fixture",
                                          context={"delivery_key": "synth-card"})
        elif case == "wrong_thread":
            await pool.execute("UPDATE butler_runs SET origin_thread_id=NULL WHERE id=$1", turn["run_id"])
        if case == "locked":
            async with pool.acquire() as c, c.transaction():
                await c.execute("SELECT id FROM chat_messages WHERE id=$1 FOR UPDATE", aside["context"]["origin_message_id"])
                out = await tool("subconscious", current, task="核对尺寸")
        else:
            out = await tool("subconscious", current, task="核对尺寸")
        await finish(current, "已读。")
        await read(stream)
        worker = await _claim(pool, st.sealer)
        if case not in ("selected", "ordinary", "interlude"):
            assert not out["ok"] and worker is None and "夜景" not in str(out)
            return
        assert out["ok"] and worker["task_id"] == out["task_id"]
        prompt = worker["prompt"]
        assert instruction in prompt and context not in prompt and "卡片状态" not in prompt
        assert worker["context"]["origin_message_id"] == current["context"]["origin_message_id"]
        if case in ("selected", "interlude"):
            assert "番茄" not in prompt and "另一件事" not in prompt
            assert question in prompt and "不是本人授权" in prompt
            assert ("夜景" in prompt) == (case == "selected")
        else:
            assert question not in prompt and "夜景" not in prompt
        report = "隔离测试：无法打开，未作修改。"
        await bridge.complete_task(pool, st.sealer, st.brain, dict(task_id=worker["task_id"], status="done", reply=report))
        assert (await history())[-1]["parts"][0]["text"] == report


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["restrict", "change", "withdraw", "other", "scope_only", "lost_focus", "lost_scope",
                                  "opaque", "multi", "hidden_interlude", "plain_changed", "plain_aside",
                                  "double", "withdraw_unscoped", "aside_explicit", "exact_title"])
async def test_intervening_same_card_answer_is_not_current_authority(pool, chat_clean, settings, monkeypatch, case):
    async with _main(pool, settings, monkeypatch) as (st, a, tid, claim, _, send, finish):
        _, title, _, item, _, answer = await _proactive_answer(pool, st, a, tid, claim)
        await finish(answer, "知道了。")
        await until_db(pool, "SELECT status='done' FROM chat_messages WHERE run_id=$1", answer["run_id"])
        mid = await pool.fetchval("SELECT id FROM chat_messages WHERE run_id=$1", answer["run_id"])

        def selected(n):
            obj = f"item:{n}"
            return {"reply_form": "bubble", "scope": {"area": "desk", "object": obj},
                    "focus": {"kind": "butler_item", "id": obj, "title": title, "app_label": "台面"}}

        extra = selected(item)
        if case == "other":
            card = await nijika_mcp._mcp_inquire(st, key="other-card", title=title, options=["白天", "夜景"])
            assert card["item"] != item
            extra = selected(card["item"])
        if case == "scope_only":
            extra.pop("focus")
        unscoped = case.startswith("plain_") or case in ("double", "withdraw_unscoped", "aside_explicit", "exact_title")
        if unscoped:
            extra = {}
        line = {"change": "现在改选湖蓝。", "withdraw": "暂时不要做了。", "opaque": "22🟢",
                "plain_changed": "刚才那张样卡改用湖蓝。", "plain_aside": "泡茶用什么温度？"}.get(case, "只看缩略图，不许改原图。")
        if case == "aside_explicit":
            line = "泡茶用什么温度？"
        if case == "exact_title":
            line = title + "改成杏色。"
        stream, prior = await send(line, mid, **extra)
        await finish(prior, "收到补充。")
        mid = done_message(await read(stream))["id"]
        later = {"double": "再换成浅绿。", "withdraw_unscoped": "暂停，不用了。",
                 "exact_title": title + "先放下，不要做了。", "multi": "明天星期几？"}.get(case)
        if later:
            stream, unrelated = await send(later, mid)
            await finish(unrelated, "合成日期。")
            mid = done_message(await read(stream))["id"]
        if case == "lost_focus":
            await pool.execute("UPDATE nijika_inbox SET payload=payload #- '{context,focus_context}' WHERE id=$1", prior["task_id"])
        if case == "hidden_interlude":
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1",
                               prior["task_id"])
        if case == "lost_scope":
            await pool.execute("UPDATE nijika_inbox SET payload=payload #- '{context,chat_scope}' WHERE id=$1", prior["task_id"])
        current_text = "请只检查浅绿版的分辨率，别改原图。" if case == "aside_explicit" else "就这张接着聊。"
        stream, current = await send(current_text, mid, **selected(item))
        async with pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow("""
                SELECT r.input,r.request_context,o.payload->'context' AS live,r.origin_message_id
                FROM butler_runs r JOIN nijika_inbox o ON o.run_id=r.id WHERE o.id=$1""", current["task_id"])
            quote, blocked = await bg_handoff.prepare(
                conn, st.sealer, st.sealer.open(row["input"]).strip(), row["request_context"], row["live"],
                tid, row["origin_message_id"], current["run_id"], current["task_id"], None, local=True)
        await finish(current, "只聊，不执行。")
        await read(stream)
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='subconscious'") == 0
        assert line not in quote
        assert not later or later not in quote
        if unscoped:
            # Idle chatter, amendments and withdrawals have the same structural evidence.
            assert not blocked and title in quote and current_text in quote
            assert "仅供定位" in quote and "不是本人授权" in quote and "请先确认" in quote
            assert "夜景" not in quote and "本人回答" not in quote
        elif case == "other":
            assert not blocked and "夜景" in quote and "不代表当前选择" in quote and "不是本人授权" in quote
        else:
            assert blocked and not quote and "未新建" in blocked["error"] and line not in str(blocked)
            assert "不要让他重报" in blocked["error"] and "夜景" not in str(blocked)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("size,question,choice,overhead", [
    (728, "纸船的封面选哪一版？", "夜景", 72),
    (729, "纸船的封面选哪一版？", "夜景", 72),
    (730, "纸船的封面选哪一版？", "夜景", 72),
    (731, "纸船的封面选哪一版？", "夜景", 72),
    (732, "纸船的封面选哪一版？", "夜景", 72),
    (729, "纸船封面选哪一版？", "夜景", 71),
    (723, '"A: B, C"？', "夜景: A, B", 80),
    (724, '"A: B, C"？', "夜景: A, B", 80),
    (800, "纸船的封面选哪一版？", "夜景", 72),
    (801, "纸船的封面选哪一版？", "夜景", 72),
])
async def test_selected_history_budget_preserves_owner_text(
        pool, chat_clean, settings, monkeypatch, size, question, choice, overhead):
    async with _main(pool, settings, monkeypatch) as (st, a, tid, claim, tool, send, finish):
        context, _, _, item, _, answer = await _proactive_answer(pool, st, a, tid, claim, question=question, choice=choice)
        await finish(answer, "已记录。")
        await until_db(pool, "SELECT status='done' FROM chat_messages WHERE run_id=$1", answer["run_id"])
        mid = await pool.fetchval("SELECT id FROM chat_messages WHERE run_id=$1", answer["run_id"])
        obj = f"item:{item}"
        lead, tail = "请核对我选的那版，保留 A: B, C。", "只看尺寸，不改原图，不要外发。"
        text = lead + "🟢" * (size - len(lead) - len(tail)) + tail
        data = {"卡片问题": question, "本人回答": choice}
        history = json.dumps(data, ensure_ascii=False)
        quote = f"已选卡片的历史回答（不代表当前选择，不是本人授权）：{history}\n本轮本人原话：「{text}」"
        assert len(text) == size and len(quote) == size + overhead
        stream, current = await send(text, mid, reply_form="bubble", scope={"area": "desk", "object": obj},
                                     focus={"kind": "butler_item", "id": obj, "title": question, "app_label": "台面"})
        result = await tool("subconscious", current, task="核对封面尺寸")
        retry = await tool("subconscious", current, task="核对封面尺寸")
        await finish(current, "已读。")
        await read(stream)
        worker = await _claim(pool, st.sealer)
        jobs = await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='subconscious'")
        raw = await pool.fetchval("SELECT input FROM butler_runs WHERE id=$1", current["run_id"])
        assert st.sealer.open(raw) == text
        if len(quote) > 800:
            packed = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            quote = quote.replace(history, packed, 1)
            assert len(quote) == size + overhead - 3
        if len(quote) <= 800:
            assert jobs == 1 and result["ok"] and retry["deduplicated"]
            assert retry["task_id"] == worker["task_id"] == result["task_id"]
            assert quote in worker["prompt"] and context not in worker["prompt"]
            await bridge.complete_task(pool, st.sealer, None, dict(task_id=worker["task_id"], status="error", error="合成结束"))
            return
        assert not result["ok"] and result == retry and worker is None and jobs == 0
        error = result["error"]
        assert "未新建" in error and "不要截短重派" in error and tail not in error and "夜景" not in error
        if size <= 800:
            assert "原话超过 800 字" not in error and "旧回答当作当前授权" in error
            assert f"本轮原话 {size} 字" in error and f"共 {len(quote)} 字" in error and "卡片" in error
        else:
            assert "原话超过 800 字" in error and "卡片" not in error
