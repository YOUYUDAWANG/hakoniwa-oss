"""A missing message or a held callback is not a decision to stay silent."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, t3_chat_bridge as receipts
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", [
    "silent", "empty", "whitespace", "held", "historical", "unkeyed", "lost_context_key",
    "string_true", "nested", "damaged", "deleted_message", "missing_log", "missing_receipt",
])
async def test_start_notice_needs_positive_silence_evidence(pool, clean, settings, monkeypatch, case):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, owner = await _owner(c, st, tid, "合成委托")
        await receipts.reserve_start_receipt(st, owner, "start", "dev", "合成", "测试",
                                             watch={"origin": "chat", "tell_thread": tid})
        await receipts.record_start_receipt(st, owner, "start", {"outcome": "failed"})
        assert await receipts.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "start_receipt"
        notice = task["task_id"]
        key = await c.fetchval("SELECT delivery_key FROM nijika_inbox WHERE id=$1", notice)
        assert key
        cur, _, _ = await _owner(c, st, tid, "之前有发给我吗")
        if case == "held":
            # Exercise system suppression independently of whether this job is exempt today.
            monkeypatch.setattr(bridge.growth, "prepare_proactive_delivery",
                                AsyncMock(return_value=("repeat", "other", [], key, "", "")))
        posted = case in ("deleted_message", "missing_log")
        reply = "合成：启动未成功。" if posted or case == "held" else "[silent]"
        await bridge.complete_task(pool, st.sealer, None, {
            "task_id": notice, "status": "done", "reply": {"empty": "", "whitespace": "  \n"}.get(case, reply),
        })
        bridge._push_told.assert_not_awaited()
        bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
        delivered = await c.fetchval("SELECT message_id FROM her_reach_log WHERE delivery_key=$1", key)
        assert bool(delivered) == posted
        if case == "held":
            assert await c.fetchval("SELECT held FROM her_reach_log WHERE delivery_key=$1", key) == "repeat"
        if case in ("empty", "whitespace", "held"):
            assert not await c.fetchval("SELECT timing ? 'start_receipt_silent' FROM nijika_inbox WHERE id=$1", notice)
        if case == "held":
            # The keyed hold still contradicts a damaged positive flag.
            await c.execute("""UPDATE nijika_inbox SET timing='{"start_receipt_silent":true}' WHERE id=$1""", notice)
        elif case == "historical":
            # Leave even an exact old sentinel in place; do not reinterpret the archived reply.
            await c.execute("UPDATE nijika_inbox SET timing=timing-'start_receipt_silent' WHERE id=$1", notice)
        elif case == "unkeyed":
            await c.execute("UPDATE nijika_inbox SET delivery_key=NULL WHERE id=$1", notice)
        elif case == "lost_context_key":
            await c.execute("UPDATE nijika_inbox SET payload=payload #- '{context,delivery_key}' WHERE id=$1", notice)
        elif case == "string_true":
            await c.execute("""UPDATE nijika_inbox SET timing='{"start_receipt_silent":"true"}' WHERE id=$1""", notice)
        elif case == "nested":
            await c.execute("""UPDATE nijika_inbox SET timing='{"start_receipt_silent":[true]}' WHERE id=$1""", notice)
        elif case == "damaged":
            await c.execute("""UPDATE nijika_inbox SET timing='[{"start_receipt_silent":true}]' WHERE id=$1""", notice)
        elif posted:
            # A contradictory flag cannot turn missing evidence of a post into a decision not to post.
            await c.execute("""UPDATE nijika_inbox SET timing='{"start_receipt_silent":true}' WHERE id=$1""", notice)
            if case == "deleted_message":
                await c.execute("DELETE FROM chat_messages WHERE id=$1", delivered)
            else:
                await c.execute("DELETE FROM her_reach_log WHERE delivery_key=$1", key)
        elif case == "missing_receipt":
            await c.execute("DELETE FROM nijika_inbox WHERE id=$1", notice)

        async with c.transaction(readonly=True):
            result = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=cur,
                                                  origin_message_id=mid, source="workshop")
        assert result["status"] == "launch_failed" and result["launch_scope"] == "attempt"
        assert result["delivery_message_id"] is None
        assert result["notice_delivery"] == ("silent" if case == "silent" else "unconfirmed")
