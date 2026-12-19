"""Delivery recognizes a final sentinel, not words in prose or a missing answer."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, plain_chat, t3_chat_bridge as patrol
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("reply,allow,expected", [
    (plain_chat.SILENT_REPLY, True, "silent"),
    ("［SiLeNt]！", True, "silent"),
    ("合成检查结束。\n（静默) ～\n", True, "silent"),
    ("NO_REPLY", True, "silent"),
    ("这次（不打扰）是示例，不是回执。", True, "posted"),
    ("[silent]\n上面只是示例。", True, "posted"),
    ("[silent]", False, "posted"),
    ("。。。！", True, "unconfirmed"),
])
async def test_start_notice_silence_grammar(pool, clean, settings, monkeypatch, reply, allow, expected):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", patrol.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", patrol.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, owner = await _owner(c, st, tid, "合成委托：检查月相")
        cutoff = await c.fetchval("SELECT max(id) FROM chat_messages")
    watch = {"origin": "chat", "tell_thread": tid}
    await patrol.reserve_start_receipt(st, owner, "key", "dev", "合成", "月相", watch=watch)
    await patrol.record_start_receipt(st, owner, "key", {"outcome": "failed"})
    reconcile = AsyncMock()
    assert await patrol.inspect_start_receipts(st, reconcile_start=reconcile) == 1
    reconcile.assert_not_awaited()
    if not allow:
        await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,allow_silence}','false')
                              WHERE job='start_receipt'""")
    task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
    assert task["job"] == "start_receipt" and task["context"]["wake"]["allow_silence"] is allow
    await bridge.complete_task(pool, st.sealer, None, {"task_id": task["task_id"], "status": "done", "reply": reply})
    rows = await pool.fetch("SELECT id,thread_id,parts FROM chat_messages WHERE id>$1", cutoff)
    sent = expected == "posted"
    assert [r["thread_id"] for r in rows] == ([tid] if sent else [])
    if sent:
        assert plain_chat._parts(st.sealer, rows[0]["parts"])[0]["text"] == reply
    assert await pool.fetchval("SELECT unread_at IS NOT NULL FROM chat_threads WHERE id=$1", tid) is sent
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
    bridge._push_told.assert_not_awaited()
    async with pool.acquire() as c:
        current, _, _ = await _owner(c, st, tid, "之前有发给我吗？")
    async with pool.acquire() as c, c.transaction(readonly=True):
        got = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=current, origin_message_id=mid)
    assert got["delivery_message_id"] == (rows[0]["id"] if sent else None)
    assert got["notice_delivery"] == expected
