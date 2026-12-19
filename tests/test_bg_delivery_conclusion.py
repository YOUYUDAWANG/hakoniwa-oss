"""Claimed synthetic replies: real publication, intercepted Web Push/APNs, no worker."""
import json
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import apns, growth, http_core, nijika_bridge as bridge, plain_chat
from test_bg_control import _claim, _ctl, _dispatch
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["stop", "amend_stop", "stale", "acked", "silent", "cancelled", "normal", "in_flight", "already"])
async def test_claimed_background_visible_receipt(pool, chat_clean, settings, monkeypatch, case):
    web, gateway, wire = AsyncMock(), Gateway(), []
    monkeypatch.setattr(bridge.notify, "push", web)
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)

    def capture(request):
        wire.append(json.loads(request.content))
        return httpx.Response(200)

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        st = http_core.state
        async with pool.acquire() as c:
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            mid, rid, turn = await _owner(c, st, tid, "核对图纸")
            await apns.register_endpoint(c, st.sealer, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
        bid = await _dispatch(st, monkeypatch, rid, turn, "核对图纸")
        assert (await _claim(pool, st.sealer))["task_id"] == bid
        amend = "改用乙稿"
        if case in ("stale", "amend_stop", "acked"):
            assert (await _ctl(st, "amend", bid, amend))["goal_rev"] == 2
        if case == "in_flight":
            await bridge.apply_progress(pool, None, {
                "task_id": bid, "run_id": None, "steer_ack_mode": True, "tool_start": {"tool": "synthetic"}})
        if case in ("stop", "amend_stop", "silent", "cancelled", "in_flight"):
            assert (await _ctl(st, "stop", bid))["state"] == "stopping"
        answer = "乙稿已完成。" if case == "acked" else "甲稿已完成。"
        if case == "stop":
            answer += "合成说明。" * 40  # APNs preview truncates; the caveat must survive.
        payload = {"task_id": bid, "status": "cancelled" if case in ("cancelled", "in_flight") else "done",
                   "reply": "（不打扰）" if case == "silent" else answer}
        if case == "acked":
            payload["acked_steer"] = amend
        # Owner left the conversation. Exercise normal notification eligibility, not a forced send.
        now = (apns.clock.now() + timedelta(days=1)).replace(hour=13)
        monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
        brain = _fake_brain(settings)
        await bridge.complete_task(pool, st.sealer, brain, payload)
        if case == "already":
            await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture))
            assert len(wire) == 1 and not (await _ctl(st, "stop", bid))["ok"]
        duplicate = await bridge.complete_task(pool, st.sealer, brain, {**payload, "reply": "迟到的其他版本。"})
        assert duplicate["already_complete"]
        await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture))
        desk = (await ac.post("/api/say/her", json={})).json()["offer"]
        progress = (await ac.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()
        deliveries = await pool.fetch(
            """SELECT m.parts, m.id FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
               WHERE l.held='' AND m.thread_id=$1""", tid)
        assert not gateway.calls
        if case == "in_flight":
            assert "最后一步可能已执行" in progress["line"]
        if case in ("silent", "cancelled", "in_flight"):
            assert not deliveries and not wire and not web.await_count
            return
        assert len(deliveries) == len(wire) == web.await_count == 1
        delivered = plain_chat._plain(plain_chat._parts(st.sealer, deliveries[0]["parts"]))
        assert wire[0]["message_id"] == deliveries[0]["id"]
        assert desk["thread_id"] == tid
        assert answer in delivered
        alert = wire[0]["aps"]["alert"]["body"]
        if case == "stop":
            notice = "没能停下，这次执行已经结束，成果待核实。"
            assert progress["line"].startswith(notice) and len(alert) < len(answer)
            assert st.sealer.open(await pool.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", bid)) == answer
            assert all(text.startswith(notice) for text in (alert, desk["line"], delivered))
        for text in (alert, desk["line"], delivered):
            if case in ("stop", "amend_stop"):
                assert "停" in text.split("已完成", 1)[0]
            if case in ("stale", "amend_stop"):
                assert "改目标之前" in text
            if case in ("normal", "acked", "already"):
                assert text == answer
