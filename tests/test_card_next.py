"""Answer a card in main chat; a later explicit lookup can use the question, not just the answer."""
from contextlib import asynccontextmanager

import pytest

from hakoniwa import bg_control_tool, bg_recall, confirm_cards, nijika_bridge as bridge
from test_bg_control import HER, _dispatch
from test_card_followup import _answer
from test_plain_chat import chat_clean, read, say, until_db  # noqa: F401


async def _hand_off(st, monkeypatch, run, task, goal):
    bg = await _dispatch(st, monkeypatch, run, task["task_id"], goal)
    await bridge.complete_task(st.pool, st.sealer, None, {
        "task_id": task["task_id"], "run_id": run, "status": "done", "reply": "请到主对话再说一遍。"})
    await until_db(st.pool, "SELECT status='done' FROM chat_messages WHERE run_id=$1", run)
    return bg


@asynccontextmanager
async def _next(st, client, tid, run, monkeypatch, question):
    parent = await st.pool.fetchval("SELECT id FROM chat_messages WHERE run_id=$1", run)
    stream = say(client, tid, question, parent=parent)
    await until_db(st.pool, "SELECT EXISTS(SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='pending')")
    turn = (await bridge.poll_and_claim(st.pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
    meta = {"run_id": turn["run_id"], "task_id": turn["task_id"], "lane": "chat"}
    monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: meta)

    async def lookup(query=""):
        return await bg_control_tool.control_op(st, HER, op="status", task_id=0, query=query)

    try:
        assert turn["context"]["thread_id"] == run and turn["context"]["main_thread"] is True
        assert turn["prompt"][:turn["user_text_length"]] == question
        yield turn, lookup
    finally:
        await bridge.complete_task(st.pool, st.sealer, None, {**meta, "status": "done", "reply": "合成测试结束"})
        await read(stream)


@pytest.mark.asyncio(loop_scope="session")
async def test_answered_question_as_search_term_only(pool, chat_clean, settings, monkeypatch):
    async with _answer(pool, settings, monkeypatch, main=True) as (st, client, reply, task, _):
        run, tid = reply["run"], reply["thread"]
        bg = await _hand_off(st, monkeypatch, run, task, "只做一张封面")
        await pool.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", bg)
        async with _next(st, client, tid, run, monkeypatch, "选哪张图那张卡，后来怎么样了？") as (turn, lookup):
            history = [m["content"] for m in turn["context"]["recent_history"]]
            assert "只做一张封面" in history[-2] and "纸月" in history[-2] and history[-1] == "请到主对话再说一遍。"
            for query in ("选哪张图", "纸月", "选哪张图 纸月", ""):
                got = await lookup(query)
                assert got["match"] == "unique" and got["state"] == "running" and got["task_id"] == bg
                assert got["origin"]["commission"] == "纸月"
            assert (await lookup("今天晚饭"))["match"] == "not_found"
            assert (await lookup("选哪张图 夜景"))["match"] == "not_found"
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{control}',$2) WHERE id=$1",
                               bg, {"goal_rev": 2, "amends": [{"rev": 2, "note": "改用蓝色"}], "cancel_requested": True})
            for query in ("选哪张图 纸月", "选哪张图 蓝色"):
                got = await lookup(query)
                assert got["goal_rev"] == 2 and got["stop_requested"] and got["task_id"] == bg
            await pool.execute("""UPDATE nijika_inbox SET bridge_status='cancelled',
                                  payload=jsonb_set(payload,'{control,receipt}',$2) WHERE id=$1""", bg, {"state": "not_started"})
            assert (await lookup("选哪张图"))["receipt"]["state"] == "not_started"
            for qid in (task["task_id"], bg):
                payload = await pool.fetchval("SELECT payload FROM nijika_inbox WHERE id=$1", qid)
                await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", qid)
                assert (await lookup("选哪张图"))["match"] == "not_found"
                await pool.execute("UPDATE nijika_inbox SET payload=$2 WHERE id=$1", qid, payload)
            # A card association can disappear while checking a posted artifact.
            real_verify = bg_recall._verified_artifacts

            async def unlink(*args):
                await pool.execute("DELETE FROM butler_chat_items WHERE run_id=$1", run)
                return await real_verify(*args)

            monkeypatch.setattr(bg_recall, "_verified_artifacts", unlink)
            assert (await lookup("选哪张图"))["match"] == "not_found"
            assert (await lookup("纸月"))["task_id"] == bg
            assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='subconscious'") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_same_question_different_answers(pool, chat_clean, settings, monkeypatch):
    async with _answer(pool, settings, monkeypatch, main=True) as (st, client, reply, task, _):
        run, tid = reply["run"], reply["thread"]
        first = await _hand_off(st, monkeypatch, run, task, "一张封面")
        async with pool.acquire() as conn:
            card = await confirm_cards.create(
                conn, st.sealer, run_id=run, key="ask:other", mode="suggested", kind="叩问", title="选哪张图？",
                why="只做一张海报", action={"type": "inquire", "options": ["纸月", "夜景"]}, status="open")
        other = (await client.post(f"/api/butler/items/{card}/reply", json={"answer": "夜景"})).json()
        assert other["thread"] == tid
        turn = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
        second = await _hand_off(st, monkeypatch, other["run"], turn, "一张海报")
        async with _next(st, client, tid, other["run"], monkeypatch, "选哪张图那张呢？") as (_, lookup):
            for query in ("", "选哪张图"):
                result = await lookup(query)
                assert result["match"] == "ambiguous"
                assert {c["commission"] for c in result["choices"]} == {"纸月", "夜景"}
            assert (await lookup("选哪张图 纸月"))["task_id"] == first
            assert (await lookup("选哪张图 夜景"))["task_id"] == second
            assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='subconscious'") == 2
