"""台面气泡并进整页对话以后，页面话题那一句照旧隔离（2026-11-16 需求说明：「同一段，那句照旧隔离」，年轮 、）。

以前：气泡带着页面话题（chat_scope）说的每一句，话题一换，云端就把她那边的会话链断开（scoped_parent），一页一段。
现在：气泡说的照旧带着页面话题——那一轮她只围绕这一页答、记忆包不注入无关隐私——但带着 scope_same_thread，接在同一段后面。
别的入口（没带这个标记的）照旧按话题断开。
"""

from __future__ import annotations

from datetime import time

import pytest

from hakoniwa import nijika_bridge

from test_butler import FakeLLM, make_brain


async def _online(pool, brain):
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='agent_host_15-nijika', last_seen_at=now() WHERE id=1")


async def _claim(pool, brain) -> dict:
    return (await nijika_bridge.poll_and_claim(pool, brain.sealer, host="agent_host_15-nijika", wait_sec=0, lane="chat"))["task"]


@pytest.mark.asyncio(loop_scope="session")
async def test_bubble_turn_stays_isolated_but_keeps_the_same_conversation(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]), clock=time(10, 0))
    await _online(pool, brain)
    music = {"area": "music", "object": "song-1"}
    cal = {"area": "calendar", "object": ""}
    r1 = await brain.start("ask", "owner", "这首歌讲什么", context={"chat_scope": music, "scope_same_thread": True,
                                                                    "focus_context": {"title": "シリウスの心臓"}})
    t1 = await _claim(pool, brain)
    assert "本轮页面话题" in t1["prompt"] and "scope_same_thread" not in str(t1["context"])
    await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": t1["task_id"], "run_id": r1, "status": "done", "reply": "讲的是……"})

    # 换到日历的话题、同一段对话：照旧隔离，但她那边接着同一条会话链
    r2 = await brain.start("ask", "owner", "那明天有什么安排", thread_id=r1, context={"chat_scope": cal, "scope_same_thread": True})
    t2 = await _claim(pool, brain)
    assert "本轮页面话题" in t2["prompt"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT thread_id FROM butler_runs WHERE id=$1", r2) == r1
    await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": t2["task_id"], "run_id": r2, "status": "done", "reply": "明天……"})

    # 不带标记的（旧入口）：话题一换照旧断开
    r3 = await brain.start("ask", "owner", "再说回那首歌", thread_id=r2, context={"chat_scope": music})
    await _claim(pool, brain)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT thread_id FROM butler_runs WHERE id=$1", r3) is None
