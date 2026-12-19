"""Native completion lost after claim: recover an original owner's attachment, not the last retry."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import db, nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipt, workshop_recall, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner
from test_atelier import _png


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("old_first", [True, False])
async def test_cold_recovery_reads_only_the_delivered_retry(pool, clean, settings, monkeypatch, old_first):
    def boot(pool):
        return SimpleNamespace(pool=pool, settings=settings, sealer=Sealer(settings.seal_key.get_secret_value()))

    st = boot(pool)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)
    png = _png((4, 4), (7, 31, 11))
    monkeypatch.setattr(receipt, "_ATTACHMENT_FETCHER_FN", AsyncMock(return_value=(png, "image/png")))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, qid = await _owner(c, st, tid, "【验收】返航截图")
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", qid)
    await workshop_state.register_nijika_watch(st, env_id="dev", thread_id="task", tell_thread=tid,
        project="合成", title="返航", origin="chat", owner_task_id=qid, sent="started")

    async def ingest(state):
        async with state.pool.acquire() as c:
            watch = (await workshop_state._load_nijika_watches(c))["dev:task"]
        assert await receipt.wake_nijika_for_t3_watch(
            state, env_id="dev", env_label="合成", thread_id="task", project="合成", title="返航",
            status="completed", summary="截图", detail_excerpt="初步完成", watch=watch,
            sig="completed:single", run_id="run", endpoint=SimpleNamespace(env_id="dev"),
            image_attachments=[{"id": "native", "name": "返航.png", "mime_type": "image/png"}],
            claim_watch={"watch_key":"dev:task", "expected_rev":watch["rev"], "retire_on_done":False})
        task = (await bridge.poll_and_claim(state.pool, state.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        assert task["job"] == "t3_watch_update"
        return task["task_id"]

    old = await ingest(st)
    async with pool.acquire() as c:
        current, _, second = await _owner(c, st, tid, "【验收】另一话题")
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", second)
    await pool.execute("""UPDATE nijika_inbox SET claimed_at=now()-interval '10 min',
            updated_at=now()-interval '10 min', timing='{}' WHERE id=$1""", old)
    await pool.execute("UPDATE nijika_bridge_state SET last_seen_at=now()-interval '10 min'")
    # Successful claim, then offline. No memory of which callback should have won on the new worker.
    async with await db.create_pool(settings.dsn, 1, 4) as fresh:
        state = boot(fresh)
        assert await receipt.reap_orphaned_t3_watch_tasks(fresh, state.sealer) == 1
        retry = await ingest(state)
        winner, loser = (old, retry) if old_first else (retry, old)
        for task_id in (winner, loser, winner):
            result = await bridge.complete_task(fresh, state.sealer, None, {
                "task_id":task_id, "status":"done", "reply":f"【验收】截图回执 {task_id}"})
            assert result["ok"]
        assert result["already_complete"]
    async with await db.create_pool(settings.dsn, 1, 4) as cold, cold.acquire() as c:
        state = boot(cold)
        messages = await c.fetch("""SELECT m.id,m.parts FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
            WHERE m.thread_id=$1 AND l.held='' AND l.delivery_key<>''""", tid)
        assert len(messages) == 1
        parts = plain_chat._parts(state.sealer, messages[0]["parts"])
        assert any(p.get("type")=="reply_to" and p["message_id"]==mid for p in parts)
        actual, = [p["file_id"] for p in parts if p.get("type")=="image"]
        rows, partial = await workshop_recall.find_candidates(c,state.sealer,thread_id=tid,current_message_id=current,origin_message_id=mid)
        assert len(rows) == 1 and not partial
        result = await workshop_recall.read_candidate(c,state.sealer,rows[0],thread_id=tid,blob_dir=settings.blob_dir)
        print("order",winner,loser,"posted",len(messages),"found files",len(result["artifacts"]),"missing",result["unavailable_artifacts"])
        assert result["delivery_message_id"] == messages[0]["id"]
        assert [item["file_id"] for item in result["artifacts"]] == [actual]
        assert result["unavailable_artifacts"] == 0
