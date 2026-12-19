"""The right to observe a launch can change between choosing it and reading its notice."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from hakoniwa import commission_recall, mcp_tools, nijika_bridge as bridge, t3_chat_bridge as receipts, workshop_recall
from hakoniwa.chat_bridge_runtime import ChatBridgeRuntime
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("withdraw", [
    "trusted", "private", "wake_private", "persona", "cancel", "request_cancel", "request_private",
])
async def test_silent_notice_requires_current_authority(pool, clean, settings, monkeypatch, withdraw):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, owner = await _owner(c, st, tid, "合成委托")
        await receipts.reserve_start_receipt(st, owner, "start", "dev", "合成", "测试",
                                             watch={"origin": "chat", "tell_thread": tid})
        await receipts.record_start_receipt(st, owner, "start", {"outcome": "failed"})
        assert await receipts.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "start_receipt"
        cur, ask_run, ask_task = await _owner(c, st, tid, "之前有发给我吗")
        last = await c.fetchval("SELECT max(id) FROM chat_messages")
        assert (await bridge.complete_task(pool, st.sealer, None, {
            "task_id": task["task_id"], "status": "done", "reply": "[silent]",
        }))["ok"]

        # The reader may open the owner's original description, never the return body.
        reply = await c.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", task["task_id"])
        assert reply.startswith("enc:")
        unseal = st.sealer.open

        def check_open(stored):
            if stored == reply:
                pytest.fail("read decrypted an inbox reply to infer silence")
            return unseal(stored)

        monkeypatch.setattr(st.sealer, "open", check_open)

        # A direct read checks the original grant. MCP must also recheck the asking turn.
        requester = withdraw.startswith("request_")
        monkeypatch.setattr(mcp_tools, "_state", st)
        req = Request({"type": "http", "state": {"principal": HER}, "headers": []})
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=req, meta={
            "bridge_task_id": ask_task, "bridge_run_id": ask_run, "bridge_lane": "chat"}))

        async def read():
            if requester:
                token = bridge.set_mcp_turn_meta(None)
                try:
                    result = await mcp_tools.hakoniwa_subconscious(ctx, op="status")
                finally:
                    bridge.reset_mcp_turn_meta(token)
            else:
                async with c.transaction(isolation="read_committed", readonly=True):
                    result = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=cur,
                                                           origin_message_id=mid, source="workshop")
            assert "[silent]" not in str(result) and reply not in str(result)
            return result

        before = await read()
        linked = workshop_recall._linked
        changed = False

        async def withdraw_after_selection(conn, sealer, thread_id, current, explicit):
            nonlocal changed
            found = await linked(conn, sealer, thread_id, current, explicit)
            if not current and not changed:
                assert found[0]
                if withdraw == "request_cancel":
                    brain = ChatBridgeRuntime(pool, st.sealer, None, None, settings, None, None)
                    assert await brain.cancel(ask_run)
                    changed = True
                    return found
                async with pool.acquire() as other:
                    if withdraw == "persona":
                        await other.execute("INSERT INTO persona_cards(id,card_sealed,thread_id) VALUES ('other','',$1)", tid)
                    elif withdraw == "cancel":
                        await other.execute("UPDATE butler_runs SET cancel_requested=true WHERE id=$1", rid)
                    else:
                        path = ["context", "wake", "no_observe"]
                        if withdraw == "trusted":
                            path[-1] = "trusted_input"
                        elif withdraw == "private":
                            path.remove("wake")
                        await other.execute("""UPDATE nijika_inbox
                            SET payload=jsonb_set(payload,$2::text[],to_jsonb($3::bool)) WHERE id=$1""",
                            ask_task if requester else owner, path, withdraw != "trusted")
                changed = True
            return found

        monkeypatch.setattr(workshop_recall, "_linked", withdraw_after_selection)
        racing = await read()
        assert changed
        for denied in (racing, await read()):
            assert not denied.get("ok") or denied.get("match") == "not_found"
            assert not {"origin", "notice_delivery", "delivery_message_id", "summary"}.intersection(denied)
        assert not await c.fetchval("SELECT 1 FROM chat_messages WHERE id>$1", last)
        assert not await c.fetchval("SELECT 1 FROM chat_threads WHERE unread_at IS NOT NULL")
        assert not await c.fetchval("SELECT 1 FROM her_reach_log WHERE held=''")
        bridge._push_told.assert_not_awaited()
        bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
        assert before["notice_delivery"] == "silent" and before["delivery_message_id"] is None
