"""A deliberate read of the previous owner turn must not fall back to an older namesake."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_recall, chat_main, commission_recall, nijika_bridge as bridge, plain_chat, server
from hakoniwa.auth import create_key
from test_plain_chat import Gateway, chat_clean, done_message, newest_job, read, running, say, until


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("registered,gap", [(False, False), (True, False), (False, True)])
async def test_previous_owner_status(pool, chat_clean, settings, monkeypatch, registered, gap):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        seal, brain = server.state.sealer, server.state.brain
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            tid = await chat_main.ensure_main_thread(c, seal)
            key = await create_key(c, "fixture", ["read", "nijika", "sealed"])
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key}

        async def rpc(method, **params):
            resp = await ac.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            assert resp.status_code == 200
            return resp.json()["result"]

        name = "hakoniwa_subconscious"
        spec = next(t for t in (await rpc("tools/list"))["tools"] if t["name"] == name)
        assert spec["inputSchema"]["properties"]["previous_message"]["type"] == "boolean"
        assert "previous_message" in spec["description"]
        prev = None

        async def start(text):
            action = say(ac, tid, text, parent=prev)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id > (prev or 0))
            job = newest_job()
            claim = (await bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
            assert claim["context"]["main_thread"] and claim["run_id"] == job.run_id
            headers.update({"x-hakoniwa-bridge-task": str(claim["task_id"]), "x-hakoniwa-bridge-run": str(job.run_id),
                            "x-hakoniwa-bridge-lane": "chat"})

            async def finish(reply):
                nonlocal prev
                await bridge.complete_task(pool, seal, brain, {"task_id": claim["task_id"], "run_id": job.run_id,
                                                               "status": "done", "reply": reply})
                prev = done_message(await read(action))["id"]

            return job.user_id, claim["task_id"], finish

        async def tool(op="status", **kw):
            result = await rpc("tools/call", name=name, arguments={"op": op, **kw})
            assert not result.get("isError"), result
            return result["structuredContent"]

        first, _, finish = await start("请核对纸船海报尺寸。")
        assert not (await tool(previous_message=True))["ok"]
        old = await tool("dispatch", task="核对纸船海报")
        await finish("已交后台。")
        if gap:
            _, _, finish = await start("晚饭吃什么？")
            assert (await tool())["task_id"] == (await tool(task="纸船"))["task_id"] == old["task_id"]
            await finish("合成晚饭。")
        second, turn, finish = await start("请核对纸船海报用色。" if registered else "只是问能否核对纸船海报用色，别实际去做。")
        if registered:
            new = await tool("dispatch", task="核对纸船海报")
        await finish("已交后台。" if registered else "没有实际去做。")
        if gap:
            intervening, middle, finish = await start("还有汤吗？")
            await finish("有。")
        _, _, finish = await start("那纸船后来呢？" if gap else "我上条说的纸船那句话，后台接了吗？")
        for kw in ({"op": "stop", "task_id": old["task_id"]}, {"task": "纸船"}, {"op": "status", "origin_message_id": first},
                   {"op": "status", "task_id": old["task_id"]}, {"op": "status", "task": "纸船"}):
            assert (await rpc("tools/call", name=name, arguments={"previous_message": True, **kw}))["isError"]
        assert (await tool(origin_message_id=first))["task_id"] == old["task_id"]
        scoped = await tool(previous_message=True)
        assert scoped == await tool(origin_message_id=intervening if gap else second)
        if not registered:
            other = await pool.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            await pool.execute("UPDATE chat_messages SET thread_id=$1 WHERE id=$2", other, prev)
            assert not (await tool(previous_message=True))["ok"]
            await pool.execute("UPDATE chat_messages SET thread_id=$1 WHERE id=$2", tid, prev)
            assert scoped == await tool(previous_message=True)
            assert scoped["match"] == "not_found" and "state" not in scoped
            assert (await tool(task="尺寸"))["task_id"] == old["task_id"]
            assert (await tool(task="用色"))["match"] == "not_found"
            with monkeypatch.context() as m:
                read_old = AsyncMock(wraps=bg_recall.read_candidate)
                m.setattr(bg_recall, "read_candidate", read_old)
                for kw in ({}, {"task": "纸船"}, {"task": "核对纸船海报"}):
                    got = await tool(**kw)
                    assert got["match"] == "ambiguous", got
                    assert got["conflicting_message_id"] == second
                    assert got["choices"][0]["origin_message_id"] == first
                    assert not {"task_id", "receipt", "artifacts", "summary", "state"} & got.keys()
                    assert "用色" not in str(got)
                read_old.assert_not_called()
            if gap:
                # A visible older message across a withdrawn turn is not a continuous context.
                await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                                      WHERE id=$1""", middle)
                assert (await tool())["task_id"] == old["task_id"]
                await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','false')
                                      WHERE id=$1""", middle)
            await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                                  WHERE id=$1""", turn)
            assert (await tool())["task_id"] == old["task_id"]
        else:
            assert scoped["task_id"] == new["task_id"] and scoped["origin"]["origin_message_id"] == second
            lookup = commission_recall.read

            async def revoke(*args, **kwargs):
                result = await lookup(*args, **kwargs)
                await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                                      WHERE id=$1""", turn)
                return result

            with monkeypatch.context() as m:
                m.setattr(commission_recall, "read", revoke)
                stale = await tool(previous_message=True)
                assert not stale["ok"] and "state" not in stale
            assert not (await tool(previous_message=True))["ok"]
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='subconscious'") == 1 + registered
        await finish("合成核对。")
        assert not gw.calls
