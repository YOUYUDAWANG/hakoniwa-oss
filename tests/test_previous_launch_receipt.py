"""The message can fail even though the turn closed with a real, readable launch receipt."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, commission_recall, http_core, nijika_bridge as bridge, plain_chat, t3_chat_bridge
from hakoniwa.auth import create_key
from test_plain_chat import Gateway, chat_clean, done_message, read, running, say, until_db


@pytest.mark.asyncio(loop_scope="session")
async def test_empty_answer_with_verified_failed_launch(pool, settings, monkeypatch, chat_clean):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    gateway = Gateway()
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as client:
        st = http_core.state
        await bridge.poll_and_claim(pool, st.sealer, host="lab", lane="chat", wait_sec=0)
        async with pool.acquire() as c:
            tid = await chat_main.ensure_main_thread(c, st.sealer)
            key = await create_key(c, "fixture", ["read", "nijika", "sealed"])

        async def start(text, parent=None):
            stream = say(client, tid, text, parent=parent)
            await until_db(pool, "SELECT EXISTS(SELECT FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='pending')")
            turn = (await bridge.poll_and_claim(pool, st.sealer, host="lab", lane="chat", wait_sec=0))["task"]
            return turn, stream

        first, stream = await start("只做一份展会样张，不发布。")
        qid, mid = first["task_id"], first["context"]["origin_message_id"]
        await t3_chat_bridge.reserve_start_receipt(st, qid, "sample", "lab", "项目", "展会样张",
                                                   watch={"origin": "chat", "tell_thread": tid})
        await t3_chat_bridge.record_start_receipt(st, qid, "sample", {"outcome": "failed"})
        await bridge.complete_task(pool, st.sealer, None, dict(task_id=qid, run_id=first["run_id"], status="done",
            reply="", tool_calls=[dict(tool="mcp__alife__hakoniwa_nijika_t3", args=dict(op="start"), ok=True)]))
        answer = done_message(await read(stream))
        assert answer["status"] == "failed" and answer["parts"][0]["workshop_receipt"]
        current, stream = await start("先查上条，不要再发。", answer["id"])

        async def status(**kw):
            headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key,
                       "x-hakoniwa-bridge-task": str(current["task_id"]), "x-hakoniwa-bridge-run": str(current["run_id"]),
                       "x-hakoniwa-bridge-lane": "chat"}
            r = await client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "hakoniwa_subconscious", "arguments": {"op": "status", **kw}}})
            return r.json()["result"]["structuredContent"]

        result = await status(previous_message=True)
        assert result == await status(origin_message_id=mid)
        assert result["status"] == "launch_failed" and result["launch_scope"] == "attempt"
        assert result["origin"]["origin_message_id"] == mid
        blurred = [{"type": "tool", "workshop_receipt": "结果未确认", "ok": None}]
        for parts in (blurred, answer["parts"]):
            await pool.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", answer["id"], plain_chat._seal_parts(st.sealer, parts))
            assert (await status(previous_message=True))["ok"] == (parts == answer["parts"])
        for state in ("streaming", "stopped"):
            await pool.execute("UPDATE chat_messages SET status=$2 WHERE id=$1", answer["id"], state)
            assert not (await status(previous_message=True))["ok"]
        await pool.execute("UPDATE chat_messages SET status='failed' WHERE id=$1", answer["id"])
        await t3_chat_bridge.record_start_receipt(st, qid, "sample", {"outcome": "unknown"})
        assert not (await status(previous_message=True))["ok"]
        await t3_chat_bridge.record_start_receipt(st, qid, "sample", {"outcome": "failed"})
        assert result == await status(previous_message=True)

        sibling = await pool.fetchval("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,status)
            VALUES ($1,$2,'assistant','nijika','done') RETURNING id""", tid, mid)
        assert not (await status(previous_message=True))["ok"]
        await pool.execute("DELETE FROM chat_messages WHERE id=$1", sibling)
        assert result == await status(previous_message=True)
        original = commission_recall.read

        async def withdraw(*args, **kwargs):
            got = await original(*args, **kwargs)
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", qid)
            return got

        monkeypatch.setattr(commission_recall, "read", withdraw)
        assert not (await status(previous_message=True))["ok"]
        await bridge.complete_task(pool, st.sealer, None, dict(task_id=current["task_id"], run_id=current["run_id"],
                                                               status="done", reply="仅核对了记录。"))
        await stream
        assert not gateway.calls and not await pool.fetchval("SELECT EXISTS(SELECT FROM nijika_inbox WHERE job='subconscious')")
