"""A previously verified receipt is still withdrawable before alerting. Local transports only."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, hands, http_core, confirm_cards, nijika_bridge as bridge
from test_dispatch_recall import _item, _turn
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["pending", "retry", "sibling", "previous", "kept", "sent", "event"])
async def test_stopped_autochecked_report(pool, chat_clean, settings, monkeypatch, case):
    now = datetime(2026, 12, 9, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    web = AsyncMock()
    monkeypatch.setattr(bridge.notify, "push", web)
    gateway, attempts = Gateway(), []

    def sink(request):
        attempts.append(json.loads(request.content)["message_id"])
        return httpx.Response(503 if case == "retry" and len(attempts) == 1 else 200)

    async def drain():
        return await apns.process_outbox(pool, seal, settings, transport=httpx.MockTransport(sink))

    settings = settings.model_copy(update={"background_loops": False})
    async with running(settings, monkeypatch, gateway, owner=False) as ac, pool.acquire() as c:
        seal = http_core.state.sealer
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        ac.headers["Origin"] = http_core.state.settings.origin
        tid = await new_thread(ac)
        await apns.register_endpoint(c, seal, installation_id="offline", token="b" * 64,
                                     token_kind="device", environment="sandbox")
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        _, rid = await _turn(c, seal, tid, "核对合成展签")
        iid = await _item(c, seal, rid, "first")
        sibling = await _item(c, seal, rid, "second")
        await c.execute("UPDATE butler_items SET exec=exec||jsonb_build_object('auto_dispatched',true) WHERE id=$1", iid)
        await confirm_cards.attach_verify_spec(c, iid, [
            {"type": "sql_scalar", "name": "fixture", "op": "eq", "expected": 1,
             "sql": "SELECT count(*) FROM butler_items WHERE id=$1", "params": [iid]}])
        for _ in range(2):
            assert await hands.save_report(c, seal, "first", "合成展签已保存") == iid
        task = (await bridge.poll_and_claim(pool, seal, host="lab", lane="bg", wait_sec=0))["task"]
        assert task["context"]["item_id"] == iid and task["context"]["state"] == "done"
        reply = "核验通过的是展签记录。"
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": task["task_id"], "status": "done", "reply": reply})
        posted, = await c.fetch("SELECT message_id,delivery_key FROM her_reach_log WHERE held='' AND tell_class='reply_back'")
        assert posted["delivery_key"].startswith(f"single:{iid}:r0:done:report:")
        sent = posted["message_id"]
        assert await c.fetchval("SELECT count(*) FROM hand_reports WHERE item_id=$1", iid) == 1
        if case in ("retry", "sent"):
            assert (await drain())["retry" if case == "retry" else "sent"] == 1
            now += timedelta(seconds=31)
        if case != "kept":
            target = sibling if case == "sibling" else iid
            result = await ac.post(f"/api/butler/items/{target}/verify", json={"outcome": "cancelled", "evidence": "合成取消"})
            assert result.status_code == 200 and result.json()["item"]["exec"]["state"] == "cancelled"
        if case == "previous":
            await c.execute("UPDATE butler_items SET exec=exec||jsonb_build_object('revise_count',1) WHERE id=$1", iid)

        if case == "event":
            other = await new_thread(ac)
            for _ in range(2):
                event = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成", sender="event_coalescer",
                    context={"tell": True, "tell_thread": other, "delivery_key": "fixture:event",
                             "items": [{"source": "gcal", "kind": "reminder"}]})
                await bridge.complete_task(pool, seal, _fake_brain(settings),
                                           {"task_id": event, "status": "done", "reply": reply})
            event_id, = await c.fetch("SELECT message_id FROM her_reach_log WHERE held='' AND tell_class='event'")
        stats = await drain()
        offer = (await ac.post("/api/say/her", json={})).json()["offer"]
        assert await c.fetchval("SELECT unread_at IS NOT NULL FROM chat_threads WHERE id=$1", tid)
        assert (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"][-1]["id"] == sent
        assert not (await drain())["claimed"] and not gateway.calls and web.await_count == (2 if case == 'event' else 1)
        if case == "event":
            assert attempts == [event_id["message_id"]]
            assert stats["sent"] == stats["dropped"] == 1
            assert offer["thread_id"] == other and offer["line"] == reply
            return
        stopped = case in ("pending", "retry", "sent")
        expected = [] if case == "pending" else [sent]
        assert (attempts, bool(offer)) == (expected, not stopped)
        if case in ("pending", "retry"):
            assert stats["dropped"] == 1
            assert await c.fetchval("SELECT count(*) FROM push_deliveries WHERE last_error='owner_stopped_report'") == 1
        elif case == "sent":
            assert not stats["claimed"] and await c.fetchval("SELECT count(*) FROM push_deliveries WHERE status='sent'") == 1
        else:
            assert stats["sent"] == 1 and offer["line"] == reply
