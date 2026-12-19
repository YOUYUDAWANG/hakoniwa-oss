"""An owner question can mention a target without commissioning it. No model or media requests."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from hakoniwa import bg_recall, chat_main, mcp_tools, nijika_bridge as bridge, plain_chat, server
from test_bg_control import HER, _claim
from test_plain_chat import Gateway, chat_clean, done_message, newest_job, read, running, say, until


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("title,old,new", [
    ("《纸船》", "第一季第一集", "第二季第一集"),
    ("纸船", "第2季第1集", "第2季第3集"),
    ("纸船", "S01E03", "S02E03"),
    ("纸船", "第二十季第一集", "第二季第一集"),
])
async def test_ordinary_followup_not_the_only_registered_job(pool, chat_clean, settings, monkeypatch, title, old, new):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        seal, brain = server.state.sealer, server.state.brain
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            tid = await chat_main.ensure_main_thread(c, seal)
        prev = None

        async def post(q):
            action = say(ac, tid, q, parent=prev)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id != prev)
            job = newest_job()
            claim = (await bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
            assert claim["context"]["main_thread"] and claim["prompt"].startswith(q)
            assert claim["run_id"] == job.run_id
            req = Request({"type": "http", "state": {"principal": HER}, "headers": []})
            ctx = SimpleNamespace(request_context=SimpleNamespace(request=req, meta={
                "bridge_task_id": claim["task_id"], "bridge_run_id": job.run_id, "bridge_lane": "chat"}))

            async def tool(op="status", **kw):
                token = bridge.set_mcp_turn_meta(None)
                try:
                    return await mcp_tools.hakoniwa_subconscious(ctx, op=op, **kw)
                finally:
                    bridge.reset_mcp_turn_meta(token)

            async def finish(reply):
                nonlocal prev
                await bridge.complete_task(pool, seal, brain, {"task_id": claim["task_id"], "run_id": job.run_id,
                                                               "status": "done", "reply": reply})
                prev = done_message(await read(action))["id"]

            return job.user_id, tool, finish, claim

        async def progress(mid):
            return (await ac.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()["line"]

        origin, tool, finish, _ = await post(f"请在后台核实{title}{old}，只查我已有的片库。")
        task = await tool("dispatch", task=f"核实{title}{old}")
        await finish("已交后台核实。")
        assert "排队" in await progress(origin)
        assert (await _claim(pool, seal))["task_id"] == task["task_id"]
        assert "已接手" in await progress(origin)

        same = old.replace("二十", "20")
        _, tool, finish, _ = await post(f"{title}{same}那一集有人接手了吗？")
        status = await tool()
        assert status.get("state") == "running", status
        await finish("已接手，结果还没有。")

        blocked, _, finish, last = await post(f"另一个是{title}{new}，补好发入口。")
        reply = "这集没查到，入口无法锁定季号，没有提交。"
        await finish(reply)
        assert "没找到" in await progress(blocked)
        _, tool, finish, claim = await post("刚才要补的那集办到哪儿了？")
        history = str(claim["context"]["recent_history"])
        assert new in history and reply in history
        with monkeypatch.context() as m:
            m.setattr(bg_recall, "read_candidate", AsyncMock(side_effect=AssertionError("不要读取旧单结果")))
            for kw in ({}, {"task": "纸船"}):
                result = await tool(**kw)
                assert result["match"] == "ambiguous" and result["conflicting_message_id"] == blocked
                candidate, = result["choices"]
                assert candidate["origin_message_id"] == origin and candidate["task_id"] == task["task_id"]
                assert not {"state", "receipt", "artifacts", "summary", "task_id"} & result.keys()
                assert new not in str(result)
            for kw in ({"task": f"纸船 {new}"}, {"origin_message_id": blocked},
                       {"task_id": task["task_id"], "origin_message_id": blocked}):
                result = await tool(**kw)
                assert result["match"] == "not_found" and "未核实到关联委托" in result["guidance"]
        for kw in ({"task": f"纸船 {old}"}, {"origin_message_id": origin}):
            found = await tool(**kw)
            assert found["state"] == "running" and found["origin"]["origin_message_id"] == origin
        await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                              WHERE id=$1""", last["task_id"])
        assert "conflicting_message_id" not in await tool()
        await finish("合成回合。")

        current, tool, finish, _ = await post(f"我是问{title}{new}的进展。")
        assert (await tool(task="纸船"))["conflicting_message_id"] == current
        await finish("合成回合。")
        assert not gw.calls
        assert await pool.fetchval("SELECT count(*) FROM cinema_media_jobs") == 0
        # Independent life_transitions notes are not commissions from this conversation.
        jobs = await pool.fetch("""SELECT id,origin_message_id FROM nijika_inbox
                                   WHERE sender='subconscious' AND origin_thread_id=$1""", tid)
        assert [tuple(row) for row in jobs] == [(task["task_id"], origin)]
