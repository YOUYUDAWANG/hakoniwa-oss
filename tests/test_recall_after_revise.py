"""同一委托查回执期间，另一路改口或叫停；只用隔离 PostgreSQL 行和合成任务。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import auth, bg_control_tool, http_core, nijika_bridge as bridge, plain_chat
from test_bg_control import HER, _claim, _ctl, _dispatch
from test_butler import FakeLLM, make_brain
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", ["amend", "stop", "cancel", "withdraw", "same"])
async def test_recheck_original_while_receipt_lookup_waits(pool, clean, settings, monkeypatch, change):
    llm = FakeLLM()
    brain, _ = await make_brain(pool, settings, llm)
    seal = brain.sealer
    st = SimpleNamespace(pool=pool, brain=brain, sealer=seal, settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    app = Starlette(routes=plain_chat.routes())
    async with (pool.acquire() as c,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac):
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, front = await _owner(c, st, tid, "帮我整理纸月初稿")
        url = f"/api/chat/threads/{tid}/messages/{mid}/progress"
        bid = await _dispatch(st, monkeypatch, rid, front, "整理纸月初稿")
        if change != "cancel":
            assert (await _claim(pool, seal))["task_id"] == bid
        _, current, cid = await _owner(c, st, tid, "上次那件事后来呢？")
        monkeypatch.setattr(bridge, "current_mcp_turn_meta",
                            lambda: {"run_id": current, "task_id": cid, "lane": "chat"})

        async def lookup(query=""):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0, query=query)

        before = await lookup("纸月初稿")
        assert before["match"] == "unique" and before["task_id"] == bid
        assert (await _ctl(st, "amend", bid, "第一版改成清晨"))["goal_rev"] == 2
        count = await c.fetchval("SELECT count(*) FROM nijika_inbox")
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            async with c.transaction():
                # 两个正式入口均已读完执行状态，阻在原对话交付记录查询；不按延时猜顺序。
                await c.execute("LOCK TABLE her_reach_log IN ACCESS EXCLUSIVE MODE")
                progress = group.create_task(ac.get(url))
                inquiry = group.create_task(lookup("清晨"))
                while await c.fetchval("""SELECT count(*) FROM pg_locks WHERE NOT granted
                        AND relation='her_reach_log'::regclass AND pg_backend_pid()=ANY(pg_blocking_pids(pid))""") < 2:
                    assert not progress.done() and not inquiry.done()
                if change == "amend":
                    assert (await _ctl(st, "amend", bid, "最终要夜景"))["goal_rev"] == 3
                elif change == "withdraw":
                    await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", rid,
                                    seal.seal('{"wake":{"no_observe":true}}'))
                elif change != "same":
                    assert (await _ctl(st, "stop", bid))["ok"]
        seen = inquiry.result()
        latest = await lookup()
        prompt = progress.result().json()
        current_page = (await ac.get(url)).json()
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == count and not llm.requests
        assert prompt == current_page and not prompt["files"]
        if change == "withdraw":
            assert seen["match"] == latest["match"] == "not_found" and "task_id" not in seen
        else:
            assert seen == latest
            assert seen["task_id"] == bid and seen["origin"]["origin_message_id"] == mid
            if change == "amend":
                assert seen["goal_rev"] == 3 and seen["amends"][-1]["note"] == "最终要夜景"
            elif change == "cancel":
                assert seen["receipt"]["state"] == "not_started"
            elif change == "stop":
                assert seen["stop_requested"] is True
            else:
                assert seen["goal_rev"] == 2 and not seen["stop_requested"]
