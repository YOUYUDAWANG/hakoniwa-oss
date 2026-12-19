"""Only isolated PG + embedded ASGI + intercepted iPhone sandbox transport."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, dispatch_recall, growth, hands, http_core, nijika_bridge as bridge, plain_chat
from test_dispatch_recall import _item, _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["denied", "retry", "refresh", "feedback", "old_retry", "old_pending", "other", "silent"])
async def test_phone_failure_is_not_a_missing_original_reply(pool, chat_clean, settings, monkeypatch, case):
    now = datetime(2026, 12, 9, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)
    gateway = Gateway()
    attempts = []

    def capture(request):
        attempts.append(json.loads(request.content))
        if len(attempts) == 1 and case != "old_pending":
            return httpx.Response(410 if case == "denied" else 503)
        return httpx.Response(200)

    async def send():
        return await apns.process_outbox(pool, seal, settings, transport=httpx.MockTransport(capture))

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac, pool.acquire() as c:
        seal = http_core.state.sealer
        tid = await new_thread(ac)
        await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                     token_kind="device", environment="sandbox")
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        mid, rid = await _turn(c, seal, tid, "核对车次")
        iid = await _item(c, seal, rid, "first")
        second = await _item(c, seal, rid, "second") if case == "other" else iid

        async def report(event, text):
            await hands.save_report(c, seal, event, text)
            task = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
            return task["task_id"]

        async def finish(task, text):
            await bridge.complete_task(pool, seal, _fake_brain(settings), {"task_id": task, "status": "done", "reply": text})

        older = await report("first", "17:00")
        reverse = case in ("denied", "retry", "refresh", "feedback")
        if not reverse:
            await finish(older, "原订 17:00 出发")
            if case != "old_pending":
                assert (await send())["retry"] == 1
            now += timedelta(seconds=2)

        later = await report("second" if case == "other" else "first", "17:30")
        await finish(later, "（不打扰）" if case == "silent" else "改为 17:30 出发")
        result = await send()
        out = await dispatch_recall.read_candidate(c, seal, {"item_id": second, "origin_message_id": mid}, thread_id=tid)
        newer = out["delivery_message_id"]
        assert bool(newer) == (case != "silent")
        if reverse:
            assert result["dropped" if case == "denied" else "retry"] == 1
            if case in ("refresh", "feedback"):
                view = (await ac.get(f"/api/chat/threads/{tid}")).json()
                assert view["messages"][-1]["id"] == newer and not view["thread"]["unread"]
                if case == "feedback":
                    assert (await ac.put(f"/api/chat/messages/{newer}/mark", json={"verdict": "got"})).status_code == 200
            await finish(older, "原订 17:00 出发")
        now += timedelta(seconds=30)
        await send()
        assert not (await send())["claimed"] and not gateway.calls
        reached = [r["message_id"] for r in await c.fetch("SELECT message_id FROM her_reach_log WHERE tell_class='reply_back' ORDER BY message_id")]
        assert all(a["chat_thread_id"] == tid for a in attempts)
        stale = await c.fetch("SELECT dedupe_key FROM push_deliveries WHERE status='dropped' AND last_error='superseded_report'")
        assert len(stale) == int(case in ("old_pending", "old_retry"))
        if reverse:
            assert reached == [newer]
            assert [a["message_id"] for a in attempts] == [newer] * (1 if case == "denied" else 2)
            assert bool(attempts[-1]["aps"].get("sound")) == (case != "feedback")
        elif case in ("old_retry", "old_pending"):
            assert reached[-1] == newer and len(reached) == 2
            assert stale[0]["dedupe_key"].startswith(f"her:{reached[0]}:")
            assert attempts[-1]["message_id"] == newer and "17:30" in attempts[-1]["aps"]["alert"]["body"]
            assert "sound" not in attempts[-1]["aps"]
            assert len(attempts) == (1 if case == "old_pending" else 2)
        else:
            assert len(attempts) == (3 if case == "other" else 2) and attempts[-1]["aps"].get("sound")


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("action", ["got", "dont", "undo", "refresh", "cancelled", "cancelled_retry", "sibling", "done"])
async def test_second_session_acts_on_queued_dispatch(pool, chat_clean, settings, monkeypatch, action):
    from test_oauth import _owner_session

    now = datetime(2026, 12, 9, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)
    gateway, attempts = Gateway(), []

    def capture(request):
        attempts.append(json.loads(request.content))
        return httpx.Response(503 if action == "cancelled_retry" and len(attempts) == 1 else 200)

    async def send():
        return await apns.process_outbox(pool, seal, settings, transport=httpx.MockTransport(capture))

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway, owner=False) as ac:
        seal = http_core.state.sealer
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        ac.headers["Origin"] = http_core.state.settings.origin
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            if action == "cancelled_retry":
                other = await new_thread(ac)
                await plain_chat.post_from_her(c, seal, text="另一笔已经核对。", thread_id=other)
            await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            mid, rid = await _turn(c, seal, tid, "核对合成展签")
            iid = await _item(c, seal, rid, "first")
            sibling = await _item(c, seal, rid, "second")
            assert await hands.save_report(c, seal, "first", "原件初核完成") == iid
            task = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
            await bridge.complete_task(pool, seal, _fake_brain(settings),
                                       {"task_id": task["task_id"], "status": "done", "reply": "现在请确认展签，等你决定。"})
            origin = {"item_id": iid, "origin_message_id": mid}
            sent = (await dispatch_recall.read_candidate(c, seal, origin, thread_id=tid))["delivery_message_id"]
            assert sent
            if action == "cancelled_retry":
                assert (await send())["retry"] == 1
                now += timedelta(seconds=30)
        async with httpx.AsyncClient(transport=ac._transport, base_url=ac.base_url, headers={"Origin": ac.headers["Origin"]},
                                     cookies={"hk_session": await _owner_session(pool, settings)}) as second:
            if action in ("got", "dont", "undo", "refresh"):
                view = (await second.get(f"/api/chat/threads/{tid}")).json()
                assert view["messages"][-1]["id"] == sent and not view["thread"]["unread"]
                if action != "refresh":
                    for value in (["got", ""] if action == "undo" else [action]):
                        assert (await second.put(f"/api/chat/messages/{sent}/mark", json={"verdict": value})).is_success
            else:
                target = sibling if action == "sibling" else iid
                outcome = "done" if action == "done" else "cancelled"
                verified = await second.post(f"/api/butler/items/{target}/verify",
                    json={"outcome": outcome, "evidence": "隔离测试"})
                assert verified.status_code == 200 and verified.json()["item"]["exec"]["state"] == outcome
        result = await send()
        desk = (await ac.post("/api/say/her", json={})).json()["offer"]
        if action == "cancelled":
            assert desk is None
        elif action == "cancelled_retry":
            assert desk["thread_id"] == other and desk["line"] == "另一笔已经核对。"
        elif action in ("done", "sibling"):
            assert desk["thread_id"] == tid and desk["line"] == "现在请确认展签，等你决定。"
        assert not gateway.calls and not (await send())["claimed"]
        if action in ("cancelled", "cancelled_retry"):
            assert (await ac.get("/api/chat/unread")).json()["threads"] == (2 if action == "cancelled_retry" else 1)
            assert await pool.fetchval("""SELECT count(*) FROM push_deliveries WHERE status='dropped'
                                        AND last_error='owner_stopped_report' AND attempts=$1""",
                                       int(action == "cancelled_retry")) == 1
        view = (await ac.get(f"/api/chat/threads/{tid}")).json()
        assert view["messages"][-1]["id"] == sent
        if action in ("cancelled", "cancelled_retry"):
            assert len(attempts) == int(action == "cancelled_retry") and result["dropped"] == 1
        else:
            assert len(attempts) == result["sent"] == 1 and attempts[0]["message_id"] == sent
            assert ("sound" not in attempts[0]["aps"]) == (action in ("got", "dont"))
