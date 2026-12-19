"""Worker callback vs late verification, local-only scalar and mocked transports."""
import json
from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, confirm_cards, dispatch_recall, hands, http_core, nijika_bridge as bridge
from test_butler import OWNER
from test_dispatch_recall import _item, _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("order", [
    "claimed", "published", "sent", "silent", "sibling", "recovered", "revised", "two_reports", "stopped", "stated",
])
async def test_check_after_report_never_creates_another_callback(pool, chat_clean, settings, monkeypatch, order):
    now = datetime(2026, 12, 9, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    gateway, push, attempts = Gateway(), AsyncMock(), []
    monkeypatch.setattr(bridge.notify, "push", push)

    def capture(request):
        attempts.append(json.loads(request.content))
        return httpx.Response(200)

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac, pool.acquire() as c:
        st = http_core.state
        tid = await new_thread(ac)
        await apns.register_endpoint(c, st.sealer, installation_id="offline", token="d" * 64,
                                     token_kind="device", environment="sandbox")
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        mid, rid = await _turn(c, st.sealer, tid, "核对合成备份")
        iid = await _item(c, st.sealer, rid, "first")

        async def callback(event, item):
            for _ in range(2):
                assert await hands.save_report(c, st.sealer, event, "执行动作已结束。") == item
            task = (await bridge.poll_and_claim(pool, st.sealer, host="lab", lane="bg", wait_sec=0))["task"]
            assert task["context"]["item_id"] == item
            return task["task_id"]

        async def finish(task, silent=False):
            reply = "执行动作已结束。"
            if order == "stated":
                reply = "这笔委托此前程序核验未通过，仍需复核。\n" + reply
            payload = {"task_id": task, "status": "done", "reply": "（不打扰）" if silent else reply}
            await bridge.complete_task(pool, st.sealer, _fake_brain(settings), payload)
            assert (await bridge.complete_task(pool, st.sealer, _fake_brain(settings), payload))["already_complete"]

        async def send():
            return await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture))

        first = await callback("first", iid)
        if order in ("published", "sent"):
            await finish(first)
            if order == "sent":
                assert (await send())["sent"] == 1
        await c.execute("CREATE TEMP TABLE check_fixture (item_id bigint PRIMARY KEY)")
        await confirm_cards.attach_verify_spec(c, iid, [
            {"type": "sql_scalar", "name": "private_fixture", "op": "eq", "expected": 1,
             "sql": "SELECT count(*) FROM check_fixture WHERE item_id=$1", "params": [iid]}])
        for _ in range(2):
            check = await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid)
            assert check["detail"]["checks"][0]["detail"] == "SELECT=0 (eq 1)"
        if order == "recovered":
            await c.execute("INSERT INTO check_fixture VALUES ($1)", iid)
            assert (await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid))["ok"]
        if order == "stopped":
            await confirm_cards.verify_dispatch(c, st.brain.env(), iid, "cancelled", "隔离停止", OWNER)
        if order == "revised":
            await c.execute("UPDATE butler_items SET exec=exec || jsonb_build_object('revise_count',1) WHERE id=$1", iid)
        if order == "two_reports":
            assert await hands.save_report(c, st.sealer, "first", "合成更新。") == iid
        if order not in ("published", "sent"):
            await finish(first, order in ("silent", "sibling"))
        progress = (await ac.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()
        origin = {"item_id": iid, "origin_message_id": mid}
        read = await dispatch_recall.read_candidate(c, st.sealer, origin, thread_id=tid)
        if order == "sibling":
            mid2, rid2 = await _turn(c, st.sealer, tid, "核对合成备份")
            second = await _item(c, st.sealer, rid2, "second")
            await finish(await callback("second", second))
            read = await dispatch_recall.read_candidate(c, st.sealer, {"item_id": second, "origin_message_id": mid2}, thread_id=tid)
        await send()
        assert not (await send())["claimed"] and not gateway.calls
        callbacks = await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind='hand_callback'")
        assert callbacks == 1 + int(order in ("sibling", "two_reports"))
        replies = await c.fetchval("SELECT count(*) FROM her_reach_log WHERE tell_class='reply_back'")
        assert replies == len(attempts) == push.await_count == int(order not in ("silent", "stopped"))
        assert ("核验未通过" in progress["line"]) == (order not in ("recovered", "stopped"))
        if order in ("silent", "stopped"):
            assert not read["delivery_message_id"]
            return
        if order not in ("revised", "two_reports"):
            assert attempts[0]["message_id"] == read["delivery_message_id"]
        view = (await ac.get(f"/api/chat/threads/{tid}")).json()
        latest = view["messages"][-1]
        assert latest["id"] == attempts[0]["message_id"]
        body = attempts[0]["aps"]["alert"]["body"]
        for text in (latest["parts"][0]["text"], body):
            assert "执行动作已结束。" in text and "private_fixture" not in text and "SELECT" not in text
            assert text.count("核验未通过") == int(order in ("claimed", "stated"))
