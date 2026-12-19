"""One user turn can start several identical-looking attempts. Only the rebound key recovers."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import nijika_bridge as bridge, t3_chat_bridge as receipt, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", [
    "before_claim", "in_flight", "after_error", "late_failure", "sibling", "both_failed", "new_callback",
])
async def test_rebound_start_is_not_a_failed_sibling(pool, clean, settings, monkeypatch, case):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    reconcile = AsyncMock(return_value=None)
    async with pool.acquire() as conn:
        tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, _, owner = await _owner(conn, st, tid, "分别试两份同名素材")
        last = await conn.fetchval("SELECT max(id) FROM chat_messages")
    watch = {"origin": "chat", "tell_thread": tid}
    for key in (["a", "b"] if case in ("sibling", "both_failed") else ["a"]):
        assert await receipt.reserve_start_receipt(st, owner, key, "dev", "合成", "同名", watch=watch) is None
    await pool.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", owner)

    async def record(key, **fields):
        await receipt.record_start_receipt(st, owner, key, fields)

    async def claim():
        return (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0)).get("task")

    if case == "late_failure":
        await record("a", thread_id="bound")
    if case == "both_failed":
        await record("b", outcome="failed")
    await record("a", outcome="failed")
    queued = await receipt.inspect_start_receipts(st, reconcile_start=reconcile)
    assert queued == (0 if case == "late_failure" else 2 if case == "both_failed" else 1)
    if case in ("before_claim", "both_failed"):
        await record("a", thread_id="bound")
    task = await claim()
    if case == "both_failed" and not task:
        task = await claim()  # The poll may consume only the stale item.
    if case in ("before_claim", "late_failure"):
        assert not task
    else:
        assert task and task["job"] == "start_receipt"
        assert task["context"]["receipt_key"] == ("b" if case == "both_failed" else "a")
        if case == "after_error":
            await bridge.complete_task(pool, st.sealer, None, {
                "task_id": task["task_id"], "status": "error", "error": "合成中断"})
        if case != "both_failed":
            await record("b" if case == "sibling" else "a", thread_id="bound")
        if case == "new_callback":
            assert await receipt.register_start_watch(
                st, owner, "a", env_id="dev", thread_id="bound", title="同名", **watch)
            async with pool.acquire() as conn:
                registered = (await workshop_state._load_nijika_watches(conn))["dev:bound"]
            assert await receipt.wake_nijika_for_t3_watch(
                st, env_id="dev", env_label="合成", thread_id="bound", project="合成", title="同名",
                status="completed", summary="合成完成", watch=registered, sig="completed:v1", run_id="new")
        await bridge.complete_task(pool, st.sealer, None, {
            "task_id": task["task_id"], "status": "done", "reply": "这一份启动失败。"})
    expected = int(case in ("sibling", "both_failed"))
    assert await pool.fetchval("SELECT count(*) FROM chat_messages WHERE id>$1", last) == expected
    if case == "new_callback":
        update = await claim()
        assert update and update["job"] == "t3_watch_update"
        await bridge.complete_task(pool, st.sealer, None, {
            "task_id": update["task_id"], "status": "done", "reply": "这份已经完成。"})
        expected = 1
    assert await receipt.inspect_start_receipts(st, reconcile_start=reconcile) == 0
    reconcile.assert_not_awaited()
    assert await pool.fetchval("SELECT count(*) FROM her_reach_log WHERE held=''") == expected
    assert await pool.fetchval("SELECT count(*) FROM chat_messages WHERE id>$1 AND thread_id=$2", last, tid) == expected
    bridge._push_told.assert_not_awaited()
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
