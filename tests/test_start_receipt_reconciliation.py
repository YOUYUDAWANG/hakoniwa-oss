"""Bind the patroller's notice to the actual launch, even after a worker claims it."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import nijika_bridge as bridge, t3_chat_bridge as receipt
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize("phase", ["before_claim", "before_delivery"])
async def test_notice_invalid_after_same_launch_is_bound(pool, clean, settings, monkeypatch, phase):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, _, owner = await _owner(c, st, tid, "隔离启动")
        await receipt.reserve_start_receipt(st, owner, "key", "", "合成", "题目",
                                            watch={"origin": "chat", "tell_thread": tid})
        await receipt.record_start_receipt(st, owner, "key", {"outcome": "failed"})
        assert await receipt.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
        notice = await c.fetchval("SELECT id FROM nijika_inbox WHERE job='start_receipt'")

        notice_row = await c.fetchrow("SELECT * FROM nijika_inbox WHERE id=$1", notice)
        context = bridge._json_dict(notice_row["payload"])["context"]
        assert not await bridge.bridge_lease.current_start_receipt(c, None, notice_row, context)

        async def claim():
            return (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]

        if phase == "before_delivery":
            assert (await claim())["task_id"] == notice
        await receipt.record_start_receipt(st, owner, "key", {"environment": "dev", "thread_id": "resolved"})
        if phase == "before_claim":
            assert await claim() is None
        else:
            body = {"task_id": notice, "status": "done", "reply": "过期启动失败"}
            assert (await bridge.complete_task(pool, st.sealer, None, body))["status"] == "cancelled"
            assert (await bridge.complete_task(pool, st.sealer, None, body))["already_complete"]
        assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", notice) == "cancelled"
        assert not await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid)
        assert not await c.fetchval("SELECT count(*) FROM her_reach_log")
        bridge.apns.notify_nijika_complete.assert_not_awaited()
        bridge._push_told.assert_not_awaited()
