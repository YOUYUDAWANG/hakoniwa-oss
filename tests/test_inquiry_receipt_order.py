"""A withdrawn, never sent question cannot stand in for a commissioned result."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, confirm_cards, growth, hands, http_core, nijika_bridge as bridge, nijika_mcp
from test_dispatch_recall import _item, _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["failed", "progress", "drained", "stopped", "open", "mixed", "event",
                                  "same", "unknown", "linked", "sent", "split", "retry", "reopened",
                                  "leased", "revised", "unlinked"])
async def test_inquiry_and_owner_report_do_not_cancel_each_other(pool, chat_clean, settings, monkeypatch, case):
    now = datetime(2026, 12, 13, 13, 15, tzinfo=ZoneInfo("Asia/Tokyo"))
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)
    gateway, wire = Gateway(), []

    def capture(request):
        wire.append(json.loads(request.content))
        return httpx.Response(503 if case == "retry" and len(wire) == 1 else 200)

    async def send(limit=20):
        return await apns.process_outbox(pool, seal, settings, limit=limit, transport=httpx.MockTransport(capture))

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        st = http_core.state
        seal, tid = st.sealer, await new_thread(ac)
        async with pool.acquire() as c:
            await apns.register_endpoint(c, seal, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")
            if case == "split":
                await apns.register_endpoint(c, seal, installation_id="tablet", token="e" * 64,
                                             token_kind="device", environment="sandbox")
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            mid, rid = await _turn(c, seal, tid, "核对合成车次")
            iid = await _item(c, seal, rid, "check")
            _, question_run = await _turn(c, seal, tid, "换一张封面")

            async def report(text):
                assert await hands.save_report(c, seal, "check", text) == iid
                task = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
                await bridge.complete_task(pool, seal, _fake_brain(settings),
                                           {"task_id": task["task_id"], "status": "done", "reply": text})

            if case in ("failed", "progress"):
                await report("初查时刻表。")
            now += timedelta(seconds=5)
            reply = "已改到下午三点。" if case == "progress" else "失败：原件无法打开。"
            if case == "unknown":
                question_run = None
            elif case == "same":
                question_run = rid
            card = await nijika_mcp._mcp_inquire(st, key="cover", title="选哪张封面？", why=reply,
                                                  options=["甲", "乙"], run_id=question_run)
            assert card["ok"]
            if case in ("sent", "split", "retry"):
                assert (await send(limit=1))["retry" if case == "retry" else "sent"] == 1
            if case == "linked":
                await c.execute("INSERT INTO butler_chat_items(run_id,item_id) VALUES($1,$2)", rid, card["item"])
            if case == "mixed":
                assert (await nijika_mcp._mcp_inquire(st, key="other", title="哪天发？", run_id=question_run))["ok"]
            if case != "open":
                await confirm_cards.butler_withdraw_item(c, seal, card["item"], "已撤回", now.date())
            if case == "reopened":
                assert (await ac.post(f"/api/butler/items/{card['item']}/undo", json={})).json()["item"]["status"] == "open"
            if case == "drained":
                assert (await send())["dropped"] == 1
            now += timedelta(seconds=30)
            if case == "leased":
                await c.execute("UPDATE push_deliveries SET lease_until=$1 WHERE template_key='decision'",
                                now + timedelta(seconds=10))
            if case in ("revised", "unlinked"):
                # The original chat has committed its reply, but phone enqueue has not started.
                async def change_before_enqueue(*args, **kwargs):
                    if case == "revised":
                        await c.execute("UPDATE butler_items SET exec=jsonb_set(exec,'{revise_count}','1') WHERE id=$1", iid)
                    else:
                        await c.execute("UPDATE nijika_inbox SET origin_message_id=NULL WHERE task_kind='hand_callback'")

                monkeypatch.setattr(bridge.notify, "push", change_before_enqueue)
            if case == "event":
                task = await bridge.enqueue_task(c, seal, task_kind="agent_note", prompt="合成", sender="event_coalescer",
                    context={"tell": True, "tell_thread": tid, "delivery_key": "synthetic-event",
                             "items": [{"source": "gcal", "kind": "reminder"}]})
                await bridge.complete_task(pool, seal, _fake_brain(settings),
                                           {"task_id": task, "status": "done", "reply": reply})
            else:
                await report(reply)
                assert bool(await c.fetchval("SELECT exec->'run_failure' FROM butler_items WHERE id=$1", iid)) == (case != "progress")
            if case == "stopped":
                result = await ac.post(f"/api/butler/items/{iid}/verify",
                                       json={"outcome": "cancelled", "evidence": "隔离测试"})
                assert result.is_success
            reached = await c.fetch("SELECT message_id,tell_class FROM her_reach_log WHERE held='' ORDER BY id")
            assert reached[-1]["tell_class"] == ("event" if case == "event" else "reply_back")
        if case == "leased":
            now += timedelta(seconds=15)
        await send()
        assert not gateway.calls and not (await send())["claimed"]
        alerts = [p for p in wire if p.get("template") == "her_message"]
        expect_question = case in ("open", "mixed", "sent", "split", "retry", "reopened")
        assert sum(p.get("template") == "decision" for p in wire) == int(expect_question)
        expected = [reached[-1]["message_id"]] if case in ("failed", "progress", "drained") else []
        assert [p["message_id"] for p in alerts] == expected
        if case == "stopped":
            assert await pool.fetchval("SELECT count(*) FROM push_deliveries WHERE last_error='owner_stopped_report'") == 1
        if case in ("failed", "progress"):
            assert alerts[0]["aps"]["interruption-level"] == "passive" and "sound" not in alerts[0]["aps"]
            assert reply in (await ac.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()["reply"]
            assert await pool.fetchval("SELECT count(*) FROM push_deliveries WHERE last_error='superseded_report'") == 1
