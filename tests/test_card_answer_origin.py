"""The owner's reply to a question is its own chat message, not the earlier question."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, confirm_cards, http_core, nijika_bridge as bridge, plain_chat
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, new_thread, running, until_db
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["normal", "missing", "busy", "offline"])
async def test_question_reply_has_its_own_origin(pool, chat_clean, settings, monkeypatch, case):
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "enqueue_decide_sync", AsyncMock())
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway, owner=False) as a:
        st = http_core.state
        monkeypatch.setattr(st.brain, "_kick_chat_title", lambda *args: None)
        a.cookies.set("hk_session", await _owner_session(pool, settings))
        a.headers["Origin"] = st.settings.origin
        await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0)
        tid = await new_thread(a) if case != "missing" else None
        async with pool.acquire() as c:
            ask_run = None
            if tid is not None:
                _, ask_run, _ = await _owner(c, st, tid, "上次看的是什么书？")
                _, latest_run, _ = await _owner(c, st, tid, "另一句无关的闲聊")
                if case == "busy":
                    await c.execute("UPDATE chat_messages SET status='streaming' WHERE run_id=$1", latest_run)
                await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE origin_thread_id=$1", tid)
                await c.execute("UPDATE butler_runs SET status='done' WHERE origin_thread_id=$1", tid)
            card = await confirm_cards.create(
                c, st.sealer, run_id=ask_run, key="ask:paper", mode="suggested", kind="叩问",
                title="选哪张图？", why="", action={"type": "inquire", "options": ["纸月", "夜景"]}, status="open")
        answer = "纸月"
        real_start = st.brain.start

        async def inspect_start(*args, **kwargs):
            # A second connection must see the actual owner row before the queue can be claimed.
            ctx = kwargs["context"]
            parts = await pool.fetchval(
                "SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2 AND role='user' AND status='done'",
                ctx["origin_message_id"], ctx["chat_thread_id"])
            assert parts and plain_chat._plain(plain_chat._parts(st.sealer, parts)) == answer
            # Reconnecting to a streaming row with no run/job would prematurely stop it.
            assert not await pool.fetchval(
                "SELECT EXISTS(SELECT FROM chat_messages WHERE parent_id=$1 AND status='streaming' AND run_id IS NULL)",
                ctx["origin_message_id"])
            if case == "offline":
                raise confirm_cards.ButlerOff("synthetic offline")
            return await real_start(*args, **kwargs)

        monkeypatch.setattr(st.brain, "start", inspect_start)
        response = await a.post(f"/api/butler/items/{card}/reply", json={"answer": answer})
        assert response.status_code == 200, response.text
        out = response.json()
        if case == "offline":
            assert out["processing"] == "not_started" and out["run"] is None and "message_id" not in out
            latest = await pool.fetchrow("""
                SELECT a.status, a.finished_at, a.error, a.run_id, u.parts
                FROM chat_messages a JOIN chat_messages u ON u.id=a.parent_id AND u.role='user'
                WHERE a.thread_id=$1 ORDER BY a.id DESC LIMIT 1""", tid)
            assert latest["status"] == "failed" and latest["finished_at"] and latest["error"] and not latest["run_id"]
            assert plain_chat._plain(plain_chat._parts(st.sealer, latest["parts"])) == answer
            assert not await pool.fetchval("SELECT EXISTS (SELECT FROM nijika_inbox WHERE bridge_status='pending')")
            assert not gateway.calls
            return
        assert out["processing"] == "started"
        if case == "normal":
            assert tid == out["thread"]
        else:
            assert out["thread"] != tid and await pool.fetchval("SELECT pin_key FROM chat_threads WHERE id=$1", out["thread"]) == "main"
        rid = out["run"]
        row = await pool.fetchrow("""
            SELECT a.id AS assistant_id,u.id AS mid,u.parts,u.thread_id,r.origin_message_id AS run_mid,i.origin_message_id AS task_mid,
                   r.origin_thread_id AS run_tid,i.origin_thread_id AS task_tid
            FROM chat_messages a JOIN chat_messages u ON a.parent_id=u.id AND u.role='user'
            JOIN butler_runs r ON r.id=a.run_id JOIN nijika_inbox i ON i.run_id=r.id
            WHERE a.run_id=$1 AND a.role='assistant' AND i.task_kind='user_chat'""", rid)
        assert out.get("message_id") == row["assistant_id"] != row["mid"]
        task = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
        assert task["run_id"] == rid and answer in task["prompt"]
        await bridge.complete_task(pool, st.sealer, None, {
            "task_id": task["task_id"], "run_id": rid, "status": "done", "reply": "收到。"})
        async with pool.acquire() as c:
            await until_db(c, "SELECT status='done' FROM chat_messages WHERE run_id=$1", rid)
        print("case, reply, run, inbox:", case, row["mid"], row["run_mid"], row["task_mid"])
        assert not gateway.calls
        assert plain_chat._plain(plain_chat._parts(st.sealer, row["parts"])) == answer
        assert row["thread_id"] == row["run_tid"] == row["task_tid"] == out["thread"]
        assert row["mid"] == row["run_mid"] == row["task_mid"]
