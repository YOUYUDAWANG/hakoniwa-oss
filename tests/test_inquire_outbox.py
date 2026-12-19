"""A question answered from another surface must not ring again on the phone."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, confirm_cards, http_core, nijika_bridge as bridge, nijika_mcp
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("action,retry", [
    ("reply", False), ("reply", True), ("later", True), ("reject", False), ("undo", True), ("view", True), ("withdraw", False),
])
async def test_inquiry_rechecks_this_card_before_send(pool, chat_clean, settings, monkeypatch, action, retry):
    now = datetime(2026, 12, 13, 12, 30, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    gateway, wire = Gateway(), []

    def capture(request):
        wire.append(json.loads(request.content))
        return httpx.Response(503 if retry and len(wire) == 1 else 200)

    async def send():
        return await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture))

    async def ask(key):
        # Same public preview; distinct underlying questions.
        result = await nijika_mcp._mcp_inquire(st, key=key, title="请帮我选封面" * 12 + key, why="选一版", options=["甲", "乙"])
        assert result["ok"], result
        return result["item"]

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        st = http_core.state
        monkeypatch.setattr(st.brain, "start", AsyncMock(side_effect=confirm_cards.ButlerOff("offline")))
        async with pool.acquire() as c:
            await apns.register_endpoint(c, st.sealer, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
        old = await ask("first")
        if retry:
            assert (await send())["retry"] == 1
            assert wire[0]["decision_id"] == str(old)
        now += timedelta(seconds=5)
        path = f"/api/butler/items/{old}"
        if action == "view":
            assert (await ac.get(path)).json()["item"]["status"] == "open"
        elif action == "withdraw":
            async with pool.acquire() as c:
                await confirm_cards.butler_withdraw_item(c, st.sealer, old, "已过时", now.date())
            assert (await ac.get(path)).json()["item"]["status"] == "expired"
        elif action == "reply":
            r = await ac.post(path + "/reply", json={"answer": "乙"})
            assert r.json()["item"]["status"] == "accepted"
            assert r.json()["processing"] == "not_started"
        else:
            decision = "later" if action == "undo" else action
            r = await ac.post(path + "/decide", json={"decision": decision})
            assert r.json()["item"]["status"] == ("later" if decision == "later" else "rejected")
            if action == "undo":
                assert (await ac.post(path + "/undo", json={})).json()["item"]["status"] == "open"
        new = await ask("second")
        now += timedelta(seconds=30)
        start = len(wire)
        result = await send()
        alerts = [p for p in wire[start:] if p.get("template") == "decision"]
        assert any(p.get("sync") == "decide" for p in wire[start:]) == (action != "view")
        assert all(p["aps"]["sound"] == "default" for p in alerts)
        if retry:
            assert wire[0]["aps"]["alert"] == alerts[-1]["aps"]["alert"]
        assert not gateway.calls
        pending = action in ("undo", "view")
        assert sorted(int(p["decision_id"]) for p in alerts) == ([old, new] if pending else [new])
        assert result["dropped"] == int(not pending)
        assert (await send())["claimed"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_unverified_inquiry_does_not_suppress():
    pool = AsyncMock()
    delivery = {"endpoint_id": "offline", "dedupe_key": "butler-open:2:offline"}
    payload = {"item_kind": "butler", "action_type": "inquire", "decision_id": "1"}
    assert not await apns._closed_inquiry(pool, payload, delivery, "decide-1", None, "Asia/Tokyo")
    pool.fetchval.assert_not_awaited()
    pool.fetchval.side_effect = TimeoutError()
    payload["decision_id"] = "2"
    assert not await apns._closed_inquiry(pool, payload, delivery, "decide-2", None, "Asia/Tokyo")
    pool.fetchval.assert_awaited_once()
