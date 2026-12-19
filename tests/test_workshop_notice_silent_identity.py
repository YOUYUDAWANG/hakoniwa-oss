"""Launch silence cannot outlive its condition, migrate to a sibling, or erase a post."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, plain_chat, t3_chat_bridge as patrol, workshop_recall
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
async def test_silence_belongs_to_one_launch_and_condition(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", patrol.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", patrol.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    reconcile = AsyncMock(return_value=None)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, owner = await _owner(c, st, tid, "合成委托：纸月")
        current, _, _ = await _owner(c, st, tid, "之前有发给我吗？")
        cutoff = await c.fetchval("SELECT max(id) FROM chat_messages")
    watch = {"origin": "chat", "tell_thread": tid}
    for key in ("a", "b"):
        assert await patrol.reserve_start_receipt(st, owner, key, "dev", "合成", "纸月", watch=watch) is None
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    await patrol.record_start_receipt(st, owner, "a", {"requested": past.isoformat()})
    await patrol.record_start_receipt(st, owner, "b", {"outcome": "failed"})
    async with pool.acquire() as c, c.transaction(readonly=True):
        result = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=current,
                                              origin_message_id=mid)
    assert result["match"] == "ambiguous"
    choices = {item["attempt_ref"]: item for item in result["choices"]}

    async def read(key):
        ref = st.sealer.hmac_hex(f"{owner}:{key}", context=b"workshop-launch")
        async with pool.acquire() as c, c.transaction(readonly=True):
            item = await workshop_recall.read_candidate(c, st.sealer, choices[ref], thread_id=tid)
        return item.get("notice_delivery"), item.get("delivery_message_id"), item.get("status", item["match"])

    async def claim():
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        ctx = task["context"]
        return (ctx["receipt_key"], ctx["condition"]), task["task_id"]

    async def emit(job, reply, status="done"):
        return await bridge.complete_task(pool, st.sealer, None, {"task_id": job, "status": status, "reply": reply})

    assert await patrol.inspect_start_receipts(st, reconcile_start=reconcile) == 2
    jobs = dict([await claim(), await claim()])
    old, sibling = jobs["a", "unknown"], jobs["b", "failed"]
    await emit(old, plain_chat.SILENT_REPLY)
    await emit(sibling, plain_chat.SILENT_REPLY, "error")
    assert not await pool.fetchval("SELECT timing ? 'start_receipt_silent' FROM nijika_inbox WHERE id=$1", sibling)
    assert await read("b") == ("unconfirmed", None, "launch_failed")
    assert await read("a") == ("silent", None, "launch_unconfirmed")

    await patrol.record_start_receipt(st, owner, "a", {"outcome": "failed"})
    assert await patrol.inspect_start_receipts(st, reconcile_start=reconcile) == 1
    identity, fresh = await claim()
    assert identity == ("a", "failed")
    await emit(sibling, plain_chat.SILENT_REPLY)
    assert await read("b") == ("silent", None, "launch_failed")
    assert await read("a") == ("unconfirmed", None, "launch_failed")

    await emit(fresh, "这次启动失败。")
    for job, late in ((old, "迟到"), (sibling, "误补报"), (fresh, plain_chat.SILENT_REPLY)):
        assert (await emit(job, late))["already_complete"]
    row, = await pool.fetch("SELECT id FROM chat_messages WHERE id>$1", cutoff)
    assert await read("a") == ("posted", row["id"], "launch_failed")
    assert await read("b") == ("silent", None, "launch_failed")

    await patrol.record_start_receipt(st, owner, "b", {"thread_id": "restored"})
    assert await patrol.register_start_watch(st, owner, "b", env_id="dev", thread_id="restored",
                                             project="合成", title="纸月", **watch)
    assert await read("b") == (None, None, "not_found")
    assert await read("a") == ("posted", row["id"], "launch_failed")
    bridge._push_told.assert_not_awaited()
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
