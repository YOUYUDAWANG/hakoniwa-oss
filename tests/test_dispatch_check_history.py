"""History only: synthetic worker, intercepted transports, local scalar; no backups."""
import json
from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import apns, confirm_cards, hands, http_core, nijika_bridge as bridge
from test_butler import OWNER
from test_dispatch_recall import _item, _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_proactive_notify_dedupe import _fake_brain


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", ["none", "revoked", "wrong_thread", "wrong_report", "revised", "multiple", "stopped"])
async def test_sent_report_and_later_check_in_original_history(pool, chat_clean, settings, monkeypatch, change, tmp_path):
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
        claim = "合成结果已成功。"

        async def publish(key):
            mid, rid = await _turn(c, st.sealer, tid, "核对合成备份")
            iid = await _item(c, st.sealer, rid, key)
            assert await hands.save_report(c, st.sealer, key, "已结束。") == iid
            task = (await bridge.poll_and_claim(pool, st.sealer, host="lab", lane="bg", wait_sec=0))["task"]
            assert task["context"]["item_id"] == iid
            payload = {"task_id": task["task_id"], "status": "done", "reply": claim}
            await bridge.complete_task(pool, st.sealer, _fake_brain(settings), payload)
            assert (await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture)))["sent"] == 1
            assert attempts[-1]["aps"]["alert"]["body"] == claim
            return iid, attempts[-1]["message_id"], task["task_id"], rid

        iid, sent, task, run = await publish("one")
        _, twin, _, _ = await publish("two")
        assert (await ac.put(f"/api/chat/messages/{sent}/mark", json={"verdict": "got"})).is_success
        raw = await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", sent)

        pages = []

        async def reopen():
            page = (await ac.get(f"/api/chat/threads/{tid}?limit=20")).json()
            pages.append(page)
            messages = {m["id"]: m for m in page["messages"]}
            assert messages[sent]["parts"][0]["text"] == messages[twin]["parts"][0]["text"] == claim
            assert "card_followup" not in messages[sent]
            assert messages[sent]["mark"] == "got" and not messages[twin].get("mark")
            assert "private_fixture" not in str(messages) and "SELECT" not in str(messages)
            return messages[sent].get("dispatch_check"), messages[twin].get("dispatch_check")

        initial = await reopen()
        await c.execute("CREATE TEMP TABLE check_fixture (item_id bigint PRIMARY KEY)")
        await confirm_cards.attach_verify_spec(c, iid, [
            {"type": "sql_scalar", "name": "private_fixture", "op": "eq", "expected": 1,
             "sql": "SELECT count(*) FROM check_fixture WHERE item_id=$1", "params": [iid]}])
        for _ in range(2):
            check = await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid)
            assert check["detail"]["checks"][0]["detail"] == "SELECT=0 (eq 1)"
        failed = await reopen()
        assert failed == await reopen()
        if change == "revoked":
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", run, st.sealer.seal('{"no_observe":true}'))
        elif change == "wrong_thread":
            await c.execute("UPDATE nijika_inbox SET origin_thread_id=$2 WHERE id=$1", task, await new_thread(ac))
        elif change == "wrong_report":
            await c.execute("UPDATE her_reach_log SET delivery_key=delivery_key||'0' WHERE message_id=$1", sent)
        elif change == "revised":
            await c.execute("UPDATE butler_items SET exec=exec||jsonb_build_object('revise_count',1) WHERE id=$1", iid)
        elif change == "multiple":
            await c.execute("INSERT INTO hand_reports(item_id,hand,mode,body) VALUES($1,'synthetic','check',$2)",
                            iid, st.sealer.seal("第二份合成报告"))
        elif change == "stopped":
            await confirm_cards.verify_dispatch(c, st.brain.env(), iid, "cancelled", "不再继续", OWNER)
        else:
            await c.execute("INSERT INTO check_fixture VALUES ($1)", iid)
            assert (await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid))["ok"]
        final = await reopen()
        assert not (await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture)))["claimed"]
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind='hand_callback'") == 2
        assert await c.fetchval("SELECT count(*) FROM her_reach_log WHERE tell_class='reply_back'") == 2
        assert await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", sent) == raw
        assert len(attempts) == push.await_count == 2 and not gateway.calls
        assert "核验未通过" in (failed[0] or "")
        if change == "none":
            assert "核验通过" in final[0]
        else:
            assert final[0] is None
        (tmp_path / f"history-{change}.json").write_text(json.dumps({"sent": sent, "twin": twin, "pages": pages}))
        assert "待核实" in (initial[0] or "") and initial[0] == initial[1] == failed[1] == final[1]
