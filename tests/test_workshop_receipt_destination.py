"""An in-flight start notice cannot fall back to the main conversation or a different owner."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from hakoniwa import apns, nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipts
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", [
    "valid_stream", "concurrent_delete", "deleted_thread", "deleted_message", "wrong_payload", "wrong_origin", "revoked",
])
async def test_claimed_start_receipt_stays_on_original_chat(pool, clean, settings, monkeypatch, change):
    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()), pool=pool, settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        main = await plain_chat.her_thread(c, st.sealer)
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        origin, _, task = await _owner(c, st, tid, "合成委托")
    watch = {"origin": "chat", "tell_thread": tid}
    await receipts.reserve_start_receipt(st, task, "start", "dev", "合成", "测试", watch=watch)
    await receipts.record_start_receipt(st, task, "start", {"outcome": "failed"})
    await pool.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", task)
    assert await receipts.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
    claimed = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
    assert claimed["job"] == "start_receipt"
    notice = claimed["task_id"]
    if change == "concurrent_delete":
        # A committed deletion *before* validation must suppress delivery. Once
        # validated, a competing delete must not move this post to the main chat.
        post = plain_chat.post_from_her

        async def competing_delete(*args, **kwargs):
            async with pool.acquire() as other:
                try:
                    async with other.transaction():
                        await other.execute("SET LOCAL lock_timeout='120ms'")
                        await other.execute("DELETE FROM chat_threads WHERE id=$1", tid)
                except asyncpg.LockNotAvailableError:
                    pass
            return await post(*args, **kwargs)

        monkeypatch.setattr(plain_chat, "post_from_her", AsyncMock(side_effect=competing_delete))
    elif change == "valid_stream":
        await pool.execute("UPDATE chat_messages SET status='streaming' WHERE thread_id=$1 AND role='assistant'", tid)
    elif change == "deleted_thread":
        await pool.execute("DELETE FROM chat_threads WHERE id=$1", tid)
    elif change == "deleted_message":
        await pool.execute("DELETE FROM chat_messages WHERE id=$1", origin)
    elif change == "wrong_payload":
        await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,tell_thread}',to_jsonb($2::bigint)) WHERE id=$1", notice, main)
    elif change == "wrong_origin":
        await pool.execute("UPDATE nijika_inbox SET origin_thread_id=$2 WHERE id=$1", notice, main)
    elif change == "revoked":
        await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", task)
    last = await pool.fetchval("SELECT coalesce(max(id),0) FROM chat_messages")
    for _ in range(2):
        await bridge.complete_task(pool, st.sealer, None, {"task_id": notice, "status":"done", "reply":"合成启动未成功"})
    valid = change in ("valid_stream", "concurrent_delete")
    expected = [tid] if valid else []
    if change == "concurrent_delete":
        plain_chat.post_from_her.assert_awaited_once()
    bridge._push_told.assert_not_awaited()
    apns.enqueue_for_active_endpoints.assert_not_awaited()
    posted = await pool.fetch("SELECT thread_id FROM chat_messages WHERE id>$1", last)
    unread = await pool.fetch("SELECT id FROM chat_threads WHERE unread_at IS NOT NULL")
    assert ([m["thread_id"] for m in posted], [t["id"] for t in unread]) == (expected, expected)
    assert await pool.fetchval("SELECT count(*) FROM her_reach_log WHERE held=''") == int(valid)
    assert await pool.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", notice) == ("done" if valid else "cancelled")
