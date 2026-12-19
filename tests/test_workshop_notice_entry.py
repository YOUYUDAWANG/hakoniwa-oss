"""A launch notice is a locatable reply, not a proactive nudge or proof of a read."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request

from hakoniwa import auth, http_core, interrupt_bandit, mcp_tools, nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipts
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_status_locates_notice_outside_latest_page(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(mcp_tools, "_state", st)
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    push, notify = AsyncMock(), AsyncMock()
    monkeypatch.setattr(bridge.notify, "push", push)
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", notify)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, owner = await _owner(c, st, tid, "合成委托：检查谱面")
        await receipts.reserve_start_receipt(st, owner, "attempt", "dev", "合成", "谱面",
                                             watch={"origin": "chat", "tell_thread": tid})
        await receipts.record_start_receipt(st, owner, "attempt", {"outcome": "failed"})
        await _owner(c, st, tid, "顺便聊聊天气")
        assert await receipts.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
        notice = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        marker = "合成谱面检查：这一次没有启动。"
        await bridge.complete_task(pool, st.sealer, SimpleNamespace(settings=settings, live_runs={}),
                                   {"task_id": notice["task_id"], "status": "done", "reply": marker})
        push.assert_not_awaited()
        notify.assert_not_awaited()
        row = await c.fetchrow("SELECT message_id,tell_class FROM her_reach_log WHERE held='' AND message_id IS NOT NULL")
        assert row["tell_class"] not in interrupt_bandit.LEARNABLE_TELL_CLASSES
        assert not await interrupt_bandit.record_reward(c, st.sealer, message_id=row["message_id"], reward=1)
        assert (await interrupt_bandit.summary(c))["pending"] == 0
        for _ in range(11):
            await _owner(c, st, tid, "无关话题")
        _, rid, front = await _owner(c, st, tid, "后来有发给我吗？")
        req = Request({"type": "http", "state": {"principal": HER}, "headers": []})
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=req, meta={
            "bridge_task_id": front, "bridge_run_id": rid, "bridge_lane": "chat"}))

        async def lookup():
            token = bridge.set_mcp_turn_meta(None)
            try:
                return await mcp_tools.hakoniwa_subconscious(ctx, op="status")
            finally:
                bridge.reset_mcp_turn_meta(token)

        before = await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid)
        count = await c.fetchval("SELECT count(*) FROM nijika_inbox")
        result = await lookup()
        assert before is not None and await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid) == before
        assert "status" in result, result
        assert result["status"] == "launch_failed" and result["origin"]["origin_message_id"] == mid
        assert result["notice_delivery"] == "posted" and result["delivery_message_id"] == row["message_id"]
        assert not result["artifacts"] and not result["release_verified"]
        app = Starlette(routes=plain_chat.routes())
        url = f"/api/chat/threads/{result['thread_id']}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac:
            recent = (await ac.get(url, params={"limit": 20})).json()
            assert recent["has_more"] and all(x["id"] != result["delivery_message_id"] for x in recent["messages"])
            older = (await ac.get(url, params={"limit": 20, "before_id": recent["earliest_id"]})).json()
            posted, = [x for x in older["messages"] if x["id"] == result["delivery_message_id"]]
            assert posted["role"] == "assistant" and plain_chat._plain(posted["parts"]) == marker
            assert [x["message_id"] for x in posted["parts"] if x["type"] == "reply_to"] == [mid]
        assert await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid) is None
        # Opening a page that didn't even contain this message isn't a read receipt.
        assert await lookup() == result
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == count
