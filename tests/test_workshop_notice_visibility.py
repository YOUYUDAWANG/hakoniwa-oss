"""Only a currently readable, linked assistant message proves a start notice was posted."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, t3_chat_bridge as receipts, workshop_recall
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", [
    "revoke", "private", "persona", "deleted", "wrong_thread", "wrong_sender", "stopped",
    "wrong_run", "missing_anchor", "held", "legacy", "foreign_key", "changed_key", "concurrent_revoke",
])
async def test_start_notice_rechecks_access_and_message(pool, clean, settings, monkeypatch, change):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        other = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, owner = await _owner(c, st, tid, "合成委托")
        await receipts.reserve_start_receipt(st, owner, "start", "dev", "合成", "测试",
                                             watch={"origin": "chat", "tell_thread": tid})
        await receipts.record_start_receipt(st, owner, "start", {"outcome": "failed"})
        assert await receipts.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "start_receipt"
        cur, _, _ = await _owner(c, st, tid, "之前有发给我吗")
        await bridge.complete_task(pool, st.sealer, None, {"task_id": task["task_id"], "status": "done",
                                                           "reply": "合成：这次启动没有成功。"})
        bridge._push_told.assert_not_awaited()
        bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
        posted = await c.fetchval("SELECT message_id FROM her_reach_log WHERE held=''")
        assert posted and posted > cur

        async def read():
            return await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=cur,
                                                origin_message_id=mid, source="workshop")

        async with c.transaction(readonly=True):
            before = await read()
        # Remove one edge at a time; the same key, text or a numeric coincidence is not sufficient.
        if change == "concurrent_revoke":
            # PostgreSQL READ COMMITTED: retract consent after selection, before locating the message.
            linked = workshop_recall._linked
            async def revoke_after_selection(conn, sealer, thread_id, current, explicit):
                found = await linked(conn, sealer, thread_id, current, explicit)
                if not current:
                    async with pool.acquire() as second:
                        await second.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", owner)
                return found
            monkeypatch.setattr(workshop_recall, "_linked", revoke_after_selection)
        elif change == "changed_key":
            await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,delivery_key}','"other"') WHERE id=$1""", task["task_id"])
        elif change == "revoke":
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,trusted_input}','false') WHERE id=$1", owner)
        elif change == "private":
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", owner)
        elif change == "persona":
            await c.execute("INSERT INTO persona_cards(id,card_sealed,thread_id) VALUES ('other','',$1)", tid)
        elif change == "deleted":
            await c.execute("DELETE FROM chat_messages WHERE id=$1", posted)
        elif change == "wrong_thread":
            await c.execute("UPDATE chat_messages SET thread_id=$2,parent_id=NULL WHERE id=$1", posted, other)
        elif change == "wrong_sender":
            await c.execute("UPDATE chat_messages SET speaker='model' WHERE id=$1", posted)
        elif change == "stopped":
            await c.execute("UPDATE chat_messages SET status='stopped' WHERE id=$1", posted)
        elif change == "wrong_run":
            # A different valid assistant reply in that very conversation is not the notice.
            await c.execute("UPDATE her_reach_log SET message_id=(SELECT id FROM chat_messages WHERE run_id=$2) WHERE message_id=$1", posted, rid)
        elif change == "missing_anchor":
            await c.execute("UPDATE nijika_inbox SET origin_message_id=$2 WHERE id=$1", task["task_id"], cur)
        elif change == "held":
            await c.execute("UPDATE her_reach_log SET held='repeat' WHERE message_id=$1", posted)
        elif change == "legacy":
            await c.execute("UPDATE nijika_inbox SET delivery_key=NULL, payload=payload #- '{context,delivery_key}' WHERE id=$1", task["task_id"])
            await c.execute("UPDATE her_reach_log SET delivery_key='', id=$1 WHERE message_id=$1", posted)
        elif change == "foreign_key":
            await c.execute("UPDATE her_reach_log SET delivery_key='other-notice' WHERE message_id=$1", posted)
        async with c.transaction(readonly=True):
            after = await read()
        if change == "concurrent_revoke":
            assert await c.fetchval("SELECT payload #>> '{context,no_observe}' FROM nijika_inbox WHERE id=$1", owner) == "true"
        if change in ("revoke", "private", "persona", "concurrent_revoke"):
            assert after["match"] == "not_found" and "origin" not in after
        else:
            assert after["status"] == "launch_failed" and after["notice_delivery"] == "unconfirmed"
            assert after["delivery_message_id"] is None
        assert before["notice_delivery"] == "posted" and before["delivery_message_id"] == posted
