"""An explicitly scoped question is not an automatic last-parent guess."""
from contextlib import asynccontextmanager

import pytest

from hakoniwa import bg_control_tool, bg_recall, confirm_cards, nijika_bridge as bridge
from test_bg_control import HER, _claim, _dispatch
from test_card_followup import _answer
from test_card_next import _hand_off
from test_plain_chat import chat_clean, read, say, until_db  # noqa: F401


@asynccontextmanager
async def _follow(st, client, tid, monkeypatch, item=None):
    extra = {}
    if item:
        obj = f"item:{item}"
        extra = {"reply_form": "bubble", "scope": {"area": "desk", "object": obj},
                 "focus": {"kind": "butler_item", "id": obj, "title": "选哪张图？", "app_label": "台面"}}
    parent = await st.pool.fetchval("SELECT max(id) FROM chat_messages WHERE thread_id=$1", tid)
    stream = say(client, tid, "后来呢？", parent=parent, **extra)
    await until_db(st.pool, "SELECT EXISTS(SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='pending')")
    turn = (await bridge.poll_and_claim(st.pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
    meta = {"run_id": turn["run_id"], "task_id": turn["task_id"], "lane": "chat"}
    monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: meta)

    async def lookup(**opts):
        return await bg_control_tool.control_op(st, HER, op="status", task_id=0, **opts)

    try:
        assert turn["context"].get("chat_scope") == extra.get("scope")
        assert turn["prompt"][:turn["user_text_length"]] == "后来呢？"
        yield turn, lookup
    finally:
        await bridge.complete_task(st.pool, st.sealer, None, {**meta, "status": "done", "reply": "合成测试结束"})
        await read(stream)


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_item_and_auto_parent_are_different(pool, chat_clean, settings, monkeypatch):
    async with _answer(pool, settings, monkeypatch, main=True) as (st, client, reply, task, _):
        run, tid = reply["run"], reply["thread"]
        first = await _hand_off(st, monkeypatch, run, task, "一张封面")
        assert (await _claim(pool, st.sealer))["task_id"] == first
        await pool.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                           VALUES('paper-moon',$1,'text/plain',5,$2,'bridge_upload')""",
                           st.sealer.seal("初稿.txt"), st.sealer.seal_bytes(b"draft"))
        await bridge.complete_task(pool, st.sealer, None, {
            "task_id": first, "status": "done", "reply": "第一张初稿：[打开](/api/chat/files/paper-moon)"})
        mid = await pool.fetchval("SELECT origin_message_id FROM butler_runs WHERE id=$1", run)
        progress = (await client.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()
        assert progress["files"] and (await client.get(progress["files"][0]["url"])).content == b"draft", progress
        async with pool.acquire() as conn:
            card = await confirm_cards.create(
                conn, st.sealer, run_id=run, key="ask:other", mode="suggested", kind="叩问", title="选哪张图？",
                why="只做一张海报", action={"type": "inquire", "options": ["纸月", "夜景"]}, status="open")
        other = (await client.post(f"/api/butler/items/{card}/reply", json={"answer": "夜景"})).json()
        assert other["thread"] == tid
        job = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
        second = await _hand_off(st, monkeypatch, other["run"], job, "一张海报")
        async with _follow(st, client, tid, monkeypatch) as (_, lookup):
            result = await lookup()
            assert result["match"] == "ambiguous"
            assert {c["commission"] for c in result["choices"]} == {"纸月", "夜景"}
        async with _follow(st, client, tid, monkeypatch, reply["item"]["id"]) as (turn, lookup):
            got = await lookup()
            assert got["match"] == "unique" and got["task_id"] == first
            assert got["origin"]["commission"] == "纸月" and got["artifacts"] == progress["files"]
            assert (await client.get(got["artifacts"][0]["url"])).content == b"draft"
            assert (await lookup(source="background"))["task_id"] == first
            for opts in ({"source": "workshop"}, {"source": "dispatch"}, {"query": "夜景"}):
                assert (await lookup(**opts))["match"] == "not_found"
            # The selection cannot grant access if the answer is withdrawn.
            saved = await pool.fetchval("SELECT payload FROM nijika_inbox WHERE id=$1", task["task_id"])
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1",
                               task["task_id"])
            assert (await lookup())["match"] == "not_found"
            await pool.execute("UPDATE nijika_inbox SET payload=$2 WHERE id=$1", task["task_id"], saved)
        async with _follow(st, client, tid, monkeypatch, card) as (_, lookup):
            got = await lookup()
            assert got["match"] == "unique" and got["task_id"] == second and got["state"] == "queued"
            assert got["origin"]["commission"] == "夜景" and not got["artifacts"]
        async with _follow(st, client, tid, monkeypatch) as (_, lookup):
            assert (await lookup())["match"] == "ambiguous"
        async with _follow(st, client, tid, monkeypatch, reply["item"]["id"]) as (turn, lookup):
            # The answer must still be an ancestor after file I/O.
            verify = bg_recall._verified_artifacts

            async def fork(*args):
                await pool.execute("UPDATE chat_messages SET parent_id=NULL WHERE id=$1", turn["context"]["origin_message_id"])
                return await verify(*args)

            monkeypatch.setattr(bg_recall, "_verified_artifacts", fork)
            lost = await lookup()
            assert lost["match"] == "not_found" and not lost.get("artifacts")
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='subconscious'") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_one_answer_with_two_jobs_needs_only_the_difference(pool, chat_clean, settings, monkeypatch):
    async with _answer(pool, settings, monkeypatch, main=True) as (st, client, reply, task, _):
        run = reply["run"]
        a = await _dispatch(st, monkeypatch, run, task["task_id"], "只看构图")
        b = await _hand_off(st, monkeypatch, run, task, "只看颜色")
        async with _follow(st, client, reply["thread"], monkeypatch, reply["item"]["id"]) as (_, lookup):
            both = await lookup()
            assert both["match"] == "ambiguous" and "不要索要编号" in both["guidance"]
            assert {c["title"] for c in both["choices"]} == {"只看构图", "只看颜色"}
            assert (await lookup(query="构图"))["task_id"] == a
            assert (await lookup(query="颜色"))["task_id"] == b
            assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='subconscious'") == 2
