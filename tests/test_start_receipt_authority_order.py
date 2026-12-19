"""Race the real in-transaction start notice write against owner withdrawal (isolated PG)."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipts
from hakoniwa.chat_bridge_runtime import ChatBridgeRuntime
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _wait_for_lock(c, pending):
    # Let the second writer either finish (broken guard) or demonstrably wait for the first.
    async with asyncio.timeout(5):
        while not pending.done():
            if await c.fetchval("""SELECT EXISTS (SELECT 1 FROM pg_locks
                WHERE NOT granted AND pid<>pg_backend_pid()
                  AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"""):
                return True
    return False


@pytest.mark.parametrize(("first", "change"), [
    (first, change) for first in ("withdrawal", "delivery")
    for change in ("cancel", "no_observe", "cancel_requested")
] + [("withdrawal", "pending")])
async def test_start_notice_serializes_with_owner(pool, clean, settings, monkeypatch, change, first):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, run, owner = await _owner(c, st, tid, "合成练习稿")
        current, _, _ = await _owner(c, st, tid, "那件事呢")
        last = await c.fetchval("SELECT max(id) FROM chat_messages")
        await receipts.reserve_start_receipt(st, owner, "one", "dev", "demo", "练习稿",
                                             watch={"origin": "chat", "tell_thread": tid})
        await receipts.record_start_receipt(st, owner, "one", {"outcome": "failed"})
        reconcile = AsyncMock()
        assert await receipts.inspect_start_receipts(st, reconcile_start=reconcile) == 1
        reconcile.assert_not_awaited()
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "start_receipt" and task["context"]["origin_task_id"] == owner
        body = {"task_id": task["task_id"], "status": "done", "reply": "这次合成启动失败。"}

        async def read():
            async with c.transaction(readonly=True):
                return await commission_recall.read(c, st.sealer, thread_id=tid,
                                                     origin_message_id=mid, current_message_id=current)

        async def withdraw():
            if change == "cancel":
                await c.execute("UPDATE nijika_inbox SET bridge_status='cancelled' WHERE id=$1", owner)
            elif change == "no_observe":
                await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,
                                '{context,no_observe}','true') WHERE id=$1""", owner)
            else:
                @asynccontextmanager
                async def acquire():
                    yield c

                runtime = ChatBridgeRuntime(SimpleNamespace(acquire=acquire), st.sealer, None, None, settings, None, None)
                assert await runtime.cancel(run)

        async def deliver():
            return await bridge.complete_task(pool, st.sealer, None, body)

        assert (await read())["status"] == "launch_failed"
        if first == "withdrawal":
            if change == "pending":
                await c.execute("UPDATE nijika_inbox SET bridge_status='pending' WHERE id=$1", owner)
            async with c.transaction():
                runtime_stop = change in ("cancel_requested", "pending")
                if runtime_stop:
                    # Pause with the first lock of cancel(): the real method then also needs
                    # the inbox row if the original owner turn was put back on the queue.
                    await c.fetchval("SELECT id FROM butler_runs WHERE id=$1 FOR NO KEY UPDATE", run)
                else:
                    await withdraw()
                other = asyncio.create_task(deliver())
                locked = await _wait_for_lock(c, other)
                if runtime_stop:
                    await withdraw()
            await other
            if change == "pending":
                assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", owner) == "cancelled"
        else:
            # Interleave the second transaction just before the real chat insert.
            post = plain_chat.post_from_her
            other, locked = None, False

            async def race(conn, *args, **kwargs):
                nonlocal other, locked
                other = asyncio.create_task(withdraw())
                locked = await _wait_for_lock(conn, other)
                return await post(conn, *args, **kwargs)

            monkeypatch.setattr(plain_chat, "post_from_her", race)
            await deliver()
            assert other is not None
            await other
        assert (await read())["match"] == "not_found"
        assert (await deliver())["already_complete"]
        messages = await c.fetch("SELECT id,thread_id FROM chat_messages WHERE id>$1 ORDER BY id", last)
        logged = await c.fetch("SELECT message_id FROM her_reach_log WHERE held=''")
        unread = await c.fetch("SELECT id FROM chat_threads WHERE unread_at IS NOT NULL")
        marker = await c.fetchval("""SELECT payload #>> '{context,fallback_delivered}' FROM nijika_inbox
                                  WHERE id=$1""", task["task_id"])
        expected = int(first == "delivery")
        assert (len(messages), len(logged), len(unread)) == (expected,) * 3
        assert (marker == "true") == bool(expected)
        if expected:
            assert messages[0]["thread_id"] == unread[0]["id"] == tid
            assert messages[0]["id"] == logged[0]["message_id"]
        bridge._push_told.assert_not_awaited()
        bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
        # A requeued owner can be disqualified immediately, without waiting on its run.
        assert locked or change == "pending", "competing writer bypassed the authority lock"
