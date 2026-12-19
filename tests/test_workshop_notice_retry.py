"""Synthetic start-notice retries: recovery is not a new commission or a second delivery."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import nijika_bridge as bridge, plain_chat, t3_chat_bridge as patrol, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["normal", "silent", "late", "queued_retry", "stop_before_retry"])
async def test_start_notice_retry_is_one_delivery_or_none(pool, clean, settings, monkeypatch, case):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", patrol.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", patrol.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    reconcile = AsyncMock(return_value=None)
    async with pool.acquire() as c:
        origin = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, _, source = await _owner(c, st, origin, "合成场景：纸月")
        previous = await c.fetchval("SELECT max(id) FROM chat_messages")
    watch = {"origin": "chat", "tell_thread": origin}
    assert await patrol.reserve_start_receipt(st, source, "key", "dev", "测试", "纸月", watch=watch) is None
    queued = case in ("queued_retry", "stop_before_retry")
    if queued:
        monkeypatch.setattr(workshop_state, "_ENV_HEALTH", {"dev": {"reachable": True}})
        await pool.execute("INSERT INTO t3_threads(environment_id,thread_id,status) VALUES('dev','paper','queued')")
        await patrol.record_start_receipt(st, source, "key", {
            "thread_id": "paper", "requested": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()})
    else:
        await patrol.record_start_receipt(st, source, "key", {"outcome": "failed"})
    retry = await patrol.reserve_start_receipt(st, source, "key", "dev", "测试", "纸月", watch=watch)
    assert retry["ok"] is queued and retry["deduplicated"]
    await pool.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", source)

    async def inspect():
        return await patrol.inspect_start_receipts(st, reconcile_start=reconcile)

    async def claim():
        return (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]

    assert sorted(await asyncio.gather(inspect(), inspect())) == [0, 1]
    tasks = await asyncio.gather(claim(), claim())
    task, = [t for t in tasks if t]
    assert task["job"] == "start_receipt" and task["context"]["receipt_key"] == "key"
    assert task["context"]["condition"] == ("not_started" if queued else "failed")
    notice = task["task_id"]

    async def complete(reply, status="done"):
        return await bridge.complete_task(pool, st.sealer, None,
            {"task_id": notice, "status": status, "reply": reply})

    if case == "late" or queued:
        # Transport failure before the daemon's eventual completion.
        await complete("", "error")
        assert await pool.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", notice) == "error"
        if case == "stop_before_retry":
            await workshop_state.sync_after_t3_interrupt(st, env_id="dev", thread_id="paper")
            assert await pool.fetchval("SELECT status FROM t3_threads WHERE environment_id='dev' AND thread_id='paper'") == "interrupted"
    text = plain_chat.SILENT_REPLY if case == "silent" else "这次工坊启动失败，尚未交付。"
    if queued:
        text = "这次工坊还没有开工。"
    results = await asyncio.gather(complete(text), complete(text))
    assert sum(bool(r.get("already_complete")) for r in results) == 1
    assert (await complete("另一条迟到的补报"))["already_complete"]
    assert await inspect() == 0 and await claim() is None
    assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='start_receipt'") == 1
    sent = case in ("normal", "late", "queued_retry")
    rows = await pool.fetch("SELECT thread_id,parts FROM chat_messages WHERE id>$1", previous)
    assert [r["thread_id"] for r in rows] == ([origin] if sent else [])
    if sent:
        assert plain_chat._parts(st.sealer, rows[0]["parts"])[0]["text"] == text
    assert await pool.fetchval("SELECT count(*) FROM her_reach_log WHERE message_id IS NOT NULL") == int(sent)
    if not queued:
        ref = st.sealer.hmac_hex(f"{source}:key", context=b"workshop-launch")
        key = f"t3:start:{ref}:failed"
        assert await pool.fetchval("SELECT delivery_key FROM nijika_inbox WHERE id=$1", notice) == key
        linked = await pool.fetch("""SELECT m.id FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
            WHERE l.delivery_key=$1 AND l.held='' AND m.thread_id=$2 AND m.id>$3""", key, origin, previous)
        assert len(linked) == int(sent)
    assert await pool.fetchval("SELECT count(*) FROM chat_threads WHERE unread_at IS NOT NULL") == int(sent)
    assert await pool.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", notice) == (
        "cancelled" if case == "stop_before_retry" else "done")
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
    bridge._push_told.assert_not_awaited()
    reconcile.assert_not_awaited()
