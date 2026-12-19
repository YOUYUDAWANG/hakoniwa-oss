"""A queued workshop update crossing a changed owner goal, before/after claim.
Synthetic PG only. Normal callback delivery is the positive control."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import nijika_bridge as bridge, t3_chat_bridge as receipt, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", ["keep", "amend", "stop"])
@pytest.mark.parametrize("claimed", [False, True])
async def test_pending_workshop_receipt_respects_owner_change(pool, clean, settings, monkeypatch, change, claimed):
    st = SimpleNamespace(pool=pool, settings=settings, sealer=Sealer(settings.seal_key.get_secret_value()))
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)

    async def claim():
        return (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0)).get("task")

    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, _, first = await _owner(c, st, tid, "纸月初稿")
    wd = dict(env_id="dev", thread_id="task", tell_thread=tid, project="合成", title="纸月", origin="chat")
    await workshop_state.register_nijika_watch(st, **wd, owner_task_id=first, sent="started")
    async with pool.acquire() as c:
        w = (await workshop_state._load_nijika_watches(c))["dev:task"]
    assert await receipt.wake_nijika_for_t3_watch(
        st, env_id="dev", env_label="合成", thread_id="task", project="合成", title="纸月", status="completed",
        summary="初稿", detail_excerpt="旧稿", watch=w, sig="completed:one", run_id="run-one",
        claim_watch={"watch_key": "dev:task", "expected_rev": w["rev"], "retire_on_done": True, "last_run_id": "run-one"},
    )
    task = await claim() if claimed else None
    if claimed:
        assert task and task["job"] == "t3_watch_update"
    if change == "amend":
        async with pool.acquire() as c:
            _, _, follow = await _owner(c, st, tid, "改成新稿")
        await workshop_state.register_nijika_watch(st, **wd, owner_task_id=follow, sent="steered")
    elif change == "stop":
        await workshop_state.sync_after_t3_interrupt(st, env_id="dev", thread_id="task")
    n = await pool.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1", tid)
    if not claimed:
        task = await claim()
    if task:
        assert task["job"] == "t3_watch_update"
        await bridge.complete_task(pool, st.sealer, None, {"task_id": task["task_id"], "status": "done", "reply": "做完了。"})
    delta = await pool.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1", tid) - n
    delivered = await pool.fetchval("SELECT count(*) FROM her_reach_log WHERE held='' AND delivery_key<>''")
    print("change",change,"claimed_before",claimed,"chat delta",delta,"delivery delta",delivered)
    assert delta == delivered == int(change == "keep")
