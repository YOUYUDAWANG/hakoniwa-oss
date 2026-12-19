"""Delayed personal alerts stay available, but never ring on crossing into quiet hours."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, growth, hands, http_core, nijika_bridge as bridge, nijika_mcp, plain_chat
from test_dispatch_recall import _item, _turn
from hakoniwa.seal import Sealer, new_key
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("template,retry,hour,minute,expect", [
    ("her_message", True, 23, 29, "passive"),  # 503，过静默边界后重试
    ("t3_waiting", False, 23, 29, "passive"),  # 首次出箱就已到静默期
    ("her_message", False, 7, 29, "passive"),  # 过静默期也不能重启已静音的提醒
    ("her_message", True, 13, 29, "active"),
    ("test", False, 23, 29, "active"),
])
async def test_alert_delay_respects_quiet_hours(pool, clean, settings, template, retry, hour, minute, expect):
    seal = Sealer(new_key())
    queued = datetime(2026, 12, 9, hour, minute, 30, tzinfo=ZoneInfo("Asia/Tokyo"))
    async with pool.acquire() as c:
        await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                     token_kind="device", environment="sandbox")
        assert await apns.enqueue_for_active_endpoints(
            c, push_type="alert", dedupe_key="synthetic", template_key=template,
            thread_id="chat-42", url="hakoniwa://chat?thread=42", body="合成回执", now_dt=queued,
        ) == 1

    attempts = []

    def capture(request):
        attempts.append(json.loads(request.content))
        return httpx.Response(503 if retry and len(attempts) == 1 else 200)

    async def send(now):
        return await apns.process_outbox(pool, seal, settings, now_dt=now, transport=httpx.MockTransport(capture))

    if retry:
        assert (await send(queued))["retry"] == 1
        assert attempts[0]["aps"]["sound"] == "default"
    end = queued + timedelta(seconds=30)
    assert (await send(end))["sent"] == 1
    assert (await send(end))["claimed"] == 0
    last = attempts[-1]
    assert last["url"] == "hakoniwa://chat?thread=42" and last["aps"]["alert"]["body"] == "合成回执"
    assert last["aps"]["interruption-level"] == expect
    assert ("sound" in last["aps"]) == (expect == "active")


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("owner", [False, True])
async def test_night_delivery_keeps_original_message_and_source(pool, clean, settings, monkeypatch, owner):
    seal = Sealer(new_key())
    now = datetime(2026, 12, 9, 23, 29, 55, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    async with pool.acquire() as c:
        await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                     token_kind="device", environment="sandbox")
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        ctx = {"tell": True, "tell_thread": tid, "delivery_key": "synthetic"}
        ctx.update({"user_origin": True} if owner else {"items": [{"source": "gcal", "kind": "reminder"}]})
        task = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成",
            sender="subconscious" if owner else "event_coalescer", context=ctx)
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": task, "status": "done", "reply": "合成提醒"})
        row = await c.fetchrow("""SELECT m.id, l.tell_class FROM chat_messages m
                              JOIN her_reach_log l ON l.message_id=m.id WHERE m.thread_id=$1""", tid)
        assert row and row["tell_class"] == ("reply_back" if owner else "event")
        mid = row["id"]
    sent = []

    def capture(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    now += timedelta(seconds=5)
    result = await apns.process_outbox(pool, seal, settings, transport=httpx.MockTransport(capture))
    assert result["sent"] == 1 and len(sent) == 1
    alert, = sent
    assert alert["message_id"] == mid and alert["chat_thread_id"] == tid
    assert alert["aps"]["interruption-level"] == "passive" and "sound" not in alert["aps"]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("action", ["refresh", "other", "undo", "got", "dont"])
async def test_retry_uses_exact_message_feedback_not_a_refresh(pool, chat_clean, settings, monkeypatch, action):
    now = datetime(2026, 12, 9, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)
    gateway = Gateway()
    attempts = []

    def capture(request):
        attempts.append(json.loads(request.content))
        return httpx.Response(503 if len(attempts) == 1 else 200)

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        seal = http_core.state.sealer
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
            other = await plain_chat.post_from_her(c, seal, text="同名合成回报", thread_id=tid)
            task = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成", sender="subconscious",
                context={"tell": True, "tell_thread": tid, "delivery_key": "fixture", "user_origin": True})
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": task, "status": "done", "reply": "同名合成回报"})
        transport = httpx.MockTransport(capture)
        assert (await apns.process_outbox(pool, seal, settings, transport=transport))["retry"] == 1
        assert attempts[0]["aps"]["sound"] == "default"
        mid = attempts[0]["message_id"]
        view = (await ac.get(f"/api/chat/threads/{tid}?limit=20")).json()
        assert view["messages"][-1]["id"] == mid and not view["thread"]["unread"]
        if action != "refresh":
            target = other["message_id"] if action == "other" else mid
            for verdict in (["got", ""] if action == "undo" else ["got" if action == "other" else action]):
                assert (await ac.put(f"/api/chat/messages/{target}/mark", json={"verdict": verdict})).status_code == 200
        now += timedelta(seconds=30)
        assert (await apns.process_outbox(pool, seal, settings, transport=transport))["sent"] == 1
        quiet = action in ("got", "dont")
        assert len(attempts) == 2 and attempts[1]["message_id"] == mid and not gateway.calls
        assert attempts[1]["aps"]["interruption-level"] == ("passive" if quiet else "active")
        assert ("sound" not in attempts[1]["aps"]) == quiet


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("returned", ["talk", "sent", "stale", "desk"])
async def test_queued_event_meets_a_live_chat_and_an_entrusted_reply(pool, chat_clean, settings, monkeypatch, returned):
    """主动提醒入队后才回来聊天：不靠读取历史页或未读点判定在场。"""
    now = datetime(2026, 12, 9, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    gateway = Gateway()
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        seal = http_core.state.sealer
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
            event = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成", sender="event_coalescer",
                context={"tell": True, "tell_thread": tid, "delivery_key": "synthetic-event",
                         "items": [{"source": "gcal", "kind": "reminder"}]})
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": event, "status": "done", "reply": "合成日程"})
        attempts = []

        def capture(request):
            attempts.append(json.loads(request.content))
            return httpx.Response(503 if len(attempts) == 1 else 200)

        mock = httpx.MockTransport(capture)
        assert (await apns.process_outbox(pool, seal, settings, transport=mock))["retry"] == 1
        assert attempts[0]["aps"]["sound"] == "default"
        now += timedelta(seconds=30)
        posture = "talk" if returned in ("talk", "stale") else "desk"
        assert (await ac.post("/api/space/presence", json={"posture": posture})).json()["posture"] == posture
        async with pool.acquire() as c:
            # 对齐 PostgreSQL 的 now() 与可控发送时钟。
            await c.execute("UPDATE space_presence SET updated_at=$1 WHERE id=1",
                            now - timedelta(seconds=121 if returned == "stale" else 0))
            if returned == "sent":
                await c.execute("""INSERT INTO nijika_inbox(sender,task_kind,content,bridge_status,created_at)
                                   VALUES('owner','user_chat','','done',$1)""", now)
            task = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成", sender="subconscious",
                context={"tell": True, "tell_thread": tid, "delivery_key": "fixture", "user_origin": True})
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": task, "status": "done", "reply": "合成受托回执"})
        here = returned in ("talk", "sent")
        assert await apns.should_suppress_talk_push(pool) == here
        result = await apns.process_outbox(pool, seal, settings, transport=mock)
        assert result["sent"] == (1 if here else 2)
        assert attempts[1]["message_id"] == attempts[0]["message_id"]
        assert ("sound" not in attempts[1]["aps"]) == here
        async with pool.acquire() as c:
            rows = await c.fetch("""SELECT l.tell_class FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
                                    WHERE m.thread_id=$1 ORDER BY m.id""", tid)
            assert [r["tell_class"] for r in rows] == ["event", "reply_back"]
        assert not gateway.calls


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["separate", "linked", "unknown", "mixed", "same_thread"])
async def test_decision_dedupe_keeps_a_provably_independent_receipt(pool, chat_clean, settings, monkeypatch, case):
    now = datetime(2026, 12, 9, 13, 24, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    gateway = Gateway()
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        st, tid, other = http_core.state, await new_thread(ac), await new_thread(ac)
        seal = st.sealer
        async with pool.acquire() as c:
            await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
            await c.execute("UPDATE space_presence SET posture='desk', updated_at=$1 WHERE id=1", now)
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            _, run = await _turn(c, seal, tid, "核对时间")
            _, decision = await _turn(c, seal, tid if case == "same_thread" else other, "选择封面")
            item = await _item(c, seal, run, "timetable")
            proposal = await nijika_mcp._mcp_inquire(st, key="cover", title="哪张当封面？", options=["甲", "乙"],
                                                     run_id=None if case == "unknown" else decision)
            assert proposal["ok"]
            if case == "linked":
                await c.execute("INSERT INTO butler_chat_items(run_id,item_id) VALUES($1,$2)", run, proposal["item"])
            if case == "mixed":
                assert (await nijika_mcp._mcp_inquire(st, key="time", title="哪一天？", options=["今天", "明天"],
                                                      run_id=run))["ok"]
            now += timedelta(seconds=45)
            assert await hands.save_report(c, seal, "timetable", "内部合成报告") == item
        task = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": task["task_id"], "status": "done", "reply": "时间核对好了"})
        sent = []

        def capture(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200)

        await apns.process_outbox(pool, seal, settings, transport=httpx.MockTransport(capture))
        assert sum(p["template"] == "decision" for p in sent) == (2 if case == "mixed" else 1)
        mid = await pool.fetchval("""SELECT l.message_id FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
                                     WHERE m.thread_id=$1 AND l.tell_class='reply_back'""", tid)
        assert mid and not gateway.calls
        alerts = [p for p in sent if p["template"] == "her_message"]
        if case == "separate":
            alert, = alerts
            assert (alert["chat_thread_id"], alert["message_id"]) == (tid, mid)
            assert alert["aps"]["interruption-level"] == "passive" and "sound" not in alert["aps"]
        else:
            assert not alerts

@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("undo", [False, True])
async def test_rejected_event_retry_cannot_overwrite_sent_owner_result(pool, chat_clean, settings, monkeypatch, undo):
    """同一折叠键：用户拒绝旧事件，新受托回报先送达，才轮到旧事件重试。"""
    now = datetime(2026, 12, 13, 13, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)
    gateway, wire = Gateway(), []

    def capture(request):
        payload = json.loads(request.content)
        wire.append((request.headers["apns-collapse-id"], payload["message_id"]))
        return httpx.Response(503 if len(wire) == 1 else 200)

    async def send():
        return await apns.process_outbox(pool, seal, settings, transport=httpx.MockTransport(capture))

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        seal = http_core.state.sealer
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            mid, rid = await _turn(c, seal, tid, "核对合成展签")
            iid = await _item(c, seal, rid, "label")
            event = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成", sender="event_coalescer",
                context={"tell": True, "tell_thread": tid, "delivery_key": "evt",
                         "items": [{"source": "gcal", "kind": "reminder"}]})
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": event, "status": "done", "reply": "合成日程提醒。"})
        assert (await send())["retry"] == 1
        old = wire[0][1]
        assert (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"][-1]["id"] == old
        mark = f"/api/chat/messages/{old}/mark"
        assert (await ac.put(mark, json={"verdict": "dont"})).is_success
        now += timedelta(seconds=5)
        async with pool.acquire() as c:
            assert await hands.save_report(c, seal, "label", "核对完毕") == iid
        bg = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
        await bridge.complete_task(pool, seal, _fake_brain(settings),
                                   {"task_id": bg["task_id"], "status": "done", "reply": "合成展签已经核对。"})
        assert (await send())["sent"] == 1
        recent = wire[-1][1]
        assert wire[0][0] == wire[1][0] and recent != old
        if undo:
            assert (await ac.put(mark, json={"verdict": ""})).is_success
        now += timedelta(seconds=30)
        result = await send()
        assert not gateway.calls
        rows = await pool.fetch("SELECT message_id,tell_class FROM her_reach_log WHERE held='' ORDER BY id")
        assert [(r["message_id"], r["tell_class"]) for r in rows] == [(old, "event"), (recent, "reply_back")]
        assert "合成展签已经核对" in (await ac.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()["reply"]
        assert (await ac.post("/api/say/her", json={})).json()["offer"]["line"] == "合成展签已经核对。"
        assert wire[2:] == ([wire[0]] if undo else [])
        assert result["sent" if undo else "dropped"] == 1
        assert await pool.fetchval("SELECT count(*) FROM push_deliveries WHERE last_error='superseded_event'") == int(not undo)
