"""A receipt can identify only its own exact attempt, even across identical user turns."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import commission_recall, nijika_bridge as bridge, plain_chat, t3_chat_bridge as patrol, workshop_recall
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("same_turn,first", [
    (False, "posted"), (False, "silent"), (True, "posted"), (True, "silent"), (True, "recovered"),
])
async def test_delivered_notice_is_specific_to_one_attempt(pool, clean, settings, monkeypatch, same_turn, first):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", patrol.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", patrol.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    reconcile = AsyncMock()
    text = "合成委托：检查纸月"
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        a, _, owner = await _owner(c, st, tid, text)
        b, _, other = (a, None, owner) if same_turn else await _owner(c, st, tid, text)
        current, _, _ = await _owner(c, st, tid, "之前有发给我吗？")
        cutoff = await c.fetchval("SELECT max(id) FROM chat_messages")
    watch = {"origin": "chat", "tell_thread": tid}
    # Same user sentence and title. Reuse even the raw key across different owners.
    attempts = [(owner, "launch-a"), (other, "launch-b" if same_turn else "launch-a")]
    for task, key in attempts:
        assert await patrol.reserve_start_receipt(st, task, key, "dev", "合成", "纸月", watch=watch) is None
        await patrol.record_start_receipt(st, task, key, {"outcome": "failed"})
    assert await patrol.inspect_start_receipts(st, reconcile_start=reconcile) == 2
    jobs = {}
    for _ in range(2):
        notice = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        ctx = notice["context"]
        jobs[ctx["origin_task_id"], ctx["receipt_key"]] = notice["task_id"]
    assert set(jobs) == set(attempts)

    async def read(mid=0):
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            return await commission_recall.read(conn, st.sealer, thread_id=tid, current_message_id=current,
                                                origin_message_id=mid, query="纸月")

    before = await read()
    assert before["match"] == "ambiguous" and len(before["choices"]) == 2
    refs = [st.sealer.hmac_hex(f"{task}:{key}", context=b"workshop-launch") for task, key in attempts]
    candidates = {item["attempt_ref"]: item for item in before["choices"]}
    assert set(candidates) == set(refs)
    # Second attempt returns first. An error and a duplicate must still yield only one pointer.
    posted = {}
    for i in (1, 0):
        task, key = attempts[i]
        job = jobs[task, key]
        if i == 0 and first == "recovered":
            await patrol.record_start_receipt(st, task, key, {"thread_id": "recovered"})
            assert await patrol.register_start_watch(st, task, key, env_id="dev", thread_id="recovered",
                                                     project="合成", title="纸月", **watch)
        prior = await pool.fetchval("SELECT max(id) FROM chat_messages")
        await bridge.complete_task(pool, st.sealer, None, {"task_id": job, "status": "error", "error": "合成断线"})
        reply = plain_chat.SILENT_REPLY if i == 0 and first == "silent" else "这次没启动。"
        for _ in range(2):
            await bridge.complete_task(pool, st.sealer, None, {"task_id": job, "status": "done", "reply": reply})
        rows = await pool.fetch("SELECT id,thread_id,parts FROM chat_messages WHERE id>$1", prior)
        if i == 0 and first != "posted":
            assert not rows
        else:
            row, = rows
            assert row["thread_id"] == tid
            assert [p["message_id"] for p in plain_chat._parts(st.sealer, row["parts"])
                    if p["type"] == "reply_to"] == [[a, b][i]]
            posted[i] = row["id"]
    assert await pool.fetchval("SELECT count(*) FROM her_reach_log WHERE message_id>$1", cutoff) == len(posted)
    assert (await read())["match"] == "ambiguous"
    if same_turn:
        assert (await read(a))["match"] == "ambiguous"
    for i, mid in enumerate((a, b)):
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            got = await workshop_recall.read_candidate(conn, st.sealer, candidates[refs[i]], thread_id=tid)
        if not same_turn:
            assert (await read(mid))["delivery_message_id"] == posted.get(i)
        if i == 0 and first == "recovered":
            assert not got["ok"] and got["match"] == "not_found"
            continue
        assert got["status"] == "launch_failed" and not got["release_verified"] and not got["artifacts"]
        assert got["delivery_message_id"] == posted.get(i)
        assert got["notice_delivery"] == ("posted" if i in posted else "silent" if i == 0 and first == "silent" else "unconfirmed")
    reconcile.assert_not_awaited()
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
    bridge._push_told.assert_not_awaited()
