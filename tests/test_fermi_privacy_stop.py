"""Exercise real mark intake and maintenance with synthetic data and a fake HTTP gateway."""
import asyncio

import pytest

from hakoniwa import growth, http_core, nijika_inner, plain_chat
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_negative_mark_is_saved_but_auto_rewrite_does_not_reach_gateway(pool, chat_clean, settings, monkeypatch):
    gw = Gateway()
    scheduled = []
    original = growth._bg_populate_better_reply

    async def observe_job(*args, **kw):
        scheduled.append(True)
        await original(*args, **kw)

    monkeypatch.setattr(growth, "_bg_populate_better_reply", observe_job)
    async with running(settings, monkeypatch, gw, fallbacks="synthetic-fallback") as ac:
        async with pool.acquire() as c:
            sealer = http_core.state.sealer
            posted = await plain_chat.post_from_her(c, sealer, text="SYNTHETIC_MARKED_REPLY_ONLY")
            mid = posted["message_id"]
        response = await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "missed"})
        assert response.status_code == 200 and response.json()["mark"] == "missed"
        await asyncio.sleep(0)
        assert not scheduled, "a negative mark must not schedule an unverified disclosure"
        transport = http_core.state.llm_transport
        assert await growth.backfill_missing_better_replies(pool, sealer, transport=transport) == 0
        async with pool.acquire() as c:
            outcome = await growth.generate_better_reply_for_mark(c, sealer, mid, transport=transport)
            assert outcome == {"ok": False, "skipped": "private_rewrite_route_unverified"}
            assert await c.fetchval("SELECT verdict FROM chat_message_marks WHERE message_id=$1", mid) == "missed"
        assert not gw.calls, "not even a primary, retry, or fallback request may carry the transcript"
        assert (await nijika_inner.op(http_core.state, op="answer_mark", item_id=mid, text="合成手动下场", about="fixture"))["ok"]
