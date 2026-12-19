"""An explicit owner chat correction concerns this conversation, not another namesake."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, nijika_bridge as bridge, plain_chat, server
from hakoniwa.auth import create_key
from test_bg_control import _claim
from test_plain_chat import Gateway, chat_clean, done_message, new_thread, newest_job, read, running, say, until


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["wrong_stop", "wrong_amend", "before", "in_flight", "amend", "ended",
                                  "revoke_source", "revoke_turn", "change_page", "direct", "same_turn"])
async def test_bound_control_after_claim(pool, chat_clean, settings, monkeypatch, case):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    gw = Gateway()
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gw) as ac:
        seal, brain = server.state.sealer, server.state.brain
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            main = await chat_main.ensure_main_thread(c, seal)
            key = await create_key(c, "fixture", ["read", "nijika", "sealed"])
        other = await new_thread(ac)
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key}
        prev = {}

        async def start(tid, text, **extra):
            action = say(ac, tid, text, parent=prev.get(tid), **extra)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id > max(prev.values(), default=0))
            job = newest_job()
            front = (await bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
            assert front["run_id"] == job.run_id
            headers.update({"x-hakoniwa-bridge-task": str(front["task_id"]), "x-hakoniwa-bridge-run": str(job.run_id),
                            "x-hakoniwa-bridge-lane": "chat"})

            async def finish():
                await bridge.complete_task(pool, seal, brain, {"task_id": front["task_id"], "run_id": job.run_id,
                                                               "status": "done", "reply": "合成对话。"})
                prev[tid] = done_message(await read(action))["id"]

            return job.user_id, finish

        async def tool(op, **kw):
            resp = await ac.post("/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "hakoniwa_subconscious", "arguments": {"op": op, **kw}}})
            assert resp.status_code == 200
            result = resp.json()["result"]
            assert not result.get("isError"), result
            return result["structuredContent"]

        async def dispatch(tid):
            mid, finish = await start(tid, "核对纸船海报尺寸。")
            try:
                out = await tool("dispatch", task="核对纸船海报")
                assert out["ok"], out
                return mid, out["task_id"]
            finally:
                await finish()

        async def snapshot(task):
            return await pool.fetchrow("SELECT bridge_status, payload->'control' AS control FROM nijika_inbox WHERE id=$1", task)

        _, old = await dispatch(other)
        if case == "same_turn":
            _, finish = await start(main, "核对纸船海报尺寸。")
            try:
                current = (await tool("dispatch", task="核对纸船海报"))["task_id"]
                for task in (old, current):
                    assert (await _claim(pool, seal))["task_id"] == task
                untouched = await snapshot(old)
                assert (await tool("amend", task_id=current, note="只查高度"))["goal_rev"] == 2
                assert (await tool("stop", task_id=current))["state"] == "stopping"
                assert await snapshot(old) == untouched and not gw.calls
            finally:
                await finish()
            return
        mid, current = await dispatch(main)
        if case == "direct":
            initial = await snapshot(current)
            headers = {k: v for k, v in headers.items() if not k.startswith("x-hakoniwa-")}
            out = await tool("stop", task_id=old)
            assert out.get("receipt", {}).get("state") == "not_started", out
            assert await snapshot(current) == initial and not gw.calls
            return
        for task in (old, current):
            assert (await _claim(pool, seal))["task_id"] == task
        untouched = await snapshot(old)
        initial = await snapshot(current)
        assert untouched["control"] is None and initial["control"] is None
        amend = "只核对宽度"
        op = "amend" if case in ("amend", "wrong_amend") else "stop"
        racing = case in ("revoke_source", "revoke_turn", "change_page")
        _, finish = await start(main, "这段对话里的纸船海报，" + (amend if op == "amend" else "停下"))
        try:
            scoped = await tool("status", origin_message_id=mid)
            assert scoped["task_id"] == current and scoped["state"] == "running"
            if case == "in_flight":
                await bridge.apply_progress(pool, None, {"task_id": current, "tool_start": {"tool": "synthetic"}})
            wrong = case.startswith("wrong")
            if wrong:
                assert (await tool("status", task_id=old))["match"] == "not_found"
            if racing:
                async with pool.acquire() as writer, writer.transaction():
                    src = await writer.fetchval("SELECT origin_run_id FROM nijika_inbox WHERE id=$1 FOR UPDATE", current)
                    waiting = asyncio.create_task(tool(op, task_id=current))
                    async with asyncio.timeout(5):
                        while not await writer.fetchval(
                                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)))"):
                            await asyncio.sleep(0.01)
                    if case == "revoke_source":
                        await writer.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1",
                                             src, seal.seal('{"no_observe":true}'))
                    else:
                        patch = {"no_observe": True} if case == "revoke_turn" else {
                            "chat_scope": {"area": "desk", "object": "item:3001"}}
                        await writer.execute(
                            """UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context}',(payload->'context') || $2::jsonb)
                               WHERE id=$1""", int(headers["x-hakoniwa-bridge-task"]), patch)
                out = await waiting
            else:
                out = await tool(op, task_id=old if wrong else current, note=amend if op == "amend" else "")
        finally:
            await finish()
        assert await snapshot(old) == untouched
        assert not gw.calls
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='subconscious'") == 2
        if wrong or racing:
            assert not out["ok"] and "没有改动" in out["error"] and await snapshot(current) == initial
            assert not {"receipt", "state", "task_id", "goal_rev"}.intersection(out)
            return
        assert out["ok"] and out["task_id"] == current
        tick = await bridge.apply_progress(pool, None, {"task_id": current, "steer_ack_mode": True})
        if op == "amend":
            assert tick["steer_text"] == amend and out["goal_rev"] == 2
        else:
            assert tick["cancel_requested"] and out["state"] == "stopping"
        payload = {"task_id": current, "status": "done" if case in ("amend", "ended") else "cancelled",
                   "reply": "合成宽度 10。" if op == "amend" else "原报告。"}
        if op == "amend":
            payload["acked_steer"] = amend
        await bridge.complete_task(pool, seal, brain, payload)
        result = (await ac.get(f"/api/chat/threads/{main}/messages/{mid}/progress")).json()
        expected = {"before": "没有执行", "in_flight": "最后一步可能已执行", "amend": "执行已结束", "ended": "没能停下"}
        assert expected[case] in result["line"]
        if case == "amend":
            assert result["reply"] == payload["reply"]
        assert await snapshot(old) == untouched
