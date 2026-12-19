"""实际本人主聊入队 + 认领，模型动作仅模拟，绝非本人或真实模型行为。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from hakoniwa import chat_main, mcp_tools, nijika_bridge as bridge, plain_chat, server
from test_bg_control import HER
from test_plain_chat import Gateway, chat_clean, newest_job, read, running, say, until  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["tentative", "yes", "steer", "revise", "missing", "unbound", "correct", "correct_mismatch"])
async def test_confirm_must_not_use_another_turn_as_consent(pool, chat_clean, settings, monkeypatch, case):
    gw = Gateway()
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    positive = "对，我想每天练习水彩，记下来吧。"
    negative = "每天练习水彩这件事还没定，只是想想，别记成长期偏好。"
    words = negative if case in ("tentative", "steer", "missing") else positive
    correction = "是上周的想法了，只在周末画水彩。"
    if case == "correct":
        words = correction
    action = "correct" if case.startswith("correct") else "confirm"
    expected = {"yes": "confirmed", "steer": "confirmed", "correct": "corrected"}.get(case, "proposed")
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gw) as ac:
        seal = server.state.sealer
        monkeypatch.setattr(mcp_tools, "_state", server.state)
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='synthetic', last_seen_at=now() WHERE id=1")
            tid = await chat_main.ensure_main_thread(c, seal)
            pid = await c.fetchval(
                """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
                   VALUES ('want',$1,$2,'proposed', CURRENT_DATE,CURRENT_DATE) RETURNING id""",
                seal.seal("想每天练习水彩"), seal.seal("[]"),
            )
        turn = say(ac, tid, words)
        await until(lambda: plain_chat._jobs and newest_job().run_id is not None)
        claim = (await bridge.poll_and_claim(pool, seal, host="synthetic", wait_sec=0, lane="chat"))["task"]
        assert claim["run_id"] == newest_job().run_id
        if case in ("steer", "revise"):
            steer = positive if case == "steer" else negative
            response = await ac.post(f"/api/chat/messages/{newest_job().message_id}/steer", json={"text": steer})
            assert response.status_code == 200
            progress = await bridge.apply_progress(pool, server.state.brain, {
                "task_id": claim["task_id"], "run_id": claim["run_id"], "phase": "thinking",
            })
            assert progress["steer_text"] == steer
        request = Request({"type": "http", "state": {"principal": HER}, "headers": []})
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=request, meta={
            "bridge_task_id": claim["task_id"], "bridge_run_id": claim["run_id"], "bridge_lane": "chat"}))
        if case == "unbound":
            # 即使有本人的活跃回合，也不能把无绑定调用退回当前忙碌会话。
            ctx.request_context.meta = {}
        token = bridge.set_mcp_turn_meta(None)
        try:
            cited = correction if action == "correct" else positive
            quote = None if case == "missing" else [cited.replace("，", ", ").rstrip("。")]
            result = await mcp_tools.hakoniwa_nijika_portrait(action, ctx, item_id=pid, quotes=quote)
        finally:
            bridge.reset_mcp_turn_meta(token)
            await bridge.complete_task(pool, seal, server.state.brain, {
                "task_id": claim["task_id"], "run_id": claim["run_id"], "reply": "合成测试结束", "status": "done",
            })
            await read(turn)
        assert not gw.calls
        status = await pool.fetchval("SELECT status FROM portrait_items WHERE id=$1", pid)
        child = await pool.fetchval("SELECT text FROM portrait_items WHERE corrects_id=$1", pid)
        assert (seal.open(child) if child else None) == (words if case == "correct" else None)
    assert (result["ok"], status) == (expected != "proposed", expected)
