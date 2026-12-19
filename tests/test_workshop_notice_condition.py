"""Later failure must not inherit a previous unknown-condition post."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, plain_chat, t3_chat_bridge as patrol
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("late,silent", [(False, True), (False, False), (True, False), (True, True)])
async def test_start_notice_condition_change(pool, clean, settings, monkeypatch, late, silent):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", patrol.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", patrol.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    reconcile = AsyncMock(return_value=None)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, owner = await _owner(c, st, tid, "合成委托：纸月")
        current, _, _ = await _owner(c, st, tid, "后来呢")
        cutoff = await c.fetchval("SELECT max(id) FROM chat_messages")
    watch = {"origin": "chat", "tell_thread": tid}
    assert await patrol.reserve_start_receipt(st, owner, "key", "dev", "合成", "纸月", watch=watch) is None
    await patrol.record_start_receipt(st, owner, "key",
        {"requested": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()})

    async def claim(condition):
        assert await patrol.inspect_start_receipts(st, reconcile_start=reconcile) == 1
        job = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        assert job["context"]["condition"] == condition
        return job["task_id"]

    async def read(status, expected, *, quiet=False):
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            got = await commission_recall.read(conn, st.sealer, thread_id=tid, current_message_id=current,
                                               origin_message_id=mid)
        assert got["status"] == status and got["delivery_message_id"] == expected
        assert got["notice_delivery"] == ("posted" if expected else "silent" if quiet else "unconfirmed")

    async def emit(job, text):
        return await bridge.complete_task(pool, st.sealer, None, {"task_id": job, "status": "done", "reply": text})

    unknown = await claim("unknown")
    if not late:
        await emit(unknown, "尝试未核实。")
        await read("launch_unconfirmed", await pool.fetchval("SELECT max(id) FROM chat_messages WHERE id>$1", cutoff))
    await patrol.record_start_receipt(st, owner, "key", {"outcome": "failed"})
    await read("launch_failed", None)
    failed = await claim("failed")
    await read("launch_failed", None)
    await emit(failed, plain_chat.SILENT_REPLY if silent else "尝试失败。")
    await emit(unknown, "迟到了。")
    rows = await pool.fetch("SELECT id FROM chat_messages WHERE id>$1 ORDER BY id", cutoff)
    assert len(rows) == int(not late) + int(not silent)
    await read("launch_failed", None if silent else rows[-1]["id"], quiet=silent)
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
    bridge._push_told.assert_not_awaited()
    reconcile.assert_awaited_once()
