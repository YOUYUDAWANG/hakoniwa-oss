"""Two independent same-title workshop updates in the same chat, one image each."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipt, workshop_recall, workshop_state
from hakoniwa.seal import Sealer
from test_atelier import _png
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
async def test_same_title_different_commissions_deliver_their_own_artifacts(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, settings=settings, sealer=Sealer(settings.seal_key.get_secret_value()))
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)
    monkeypatch.setattr(receipt, "_ATTACHMENT_FETCHER_FN", AsyncMock(side_effect=[
        (_png((16, 16), (200, 10, 10)), "image/png"), (_png((16, 16), (10, 200, 10)), "image/png")]))
    tid = await pool.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
    expected = {}
    for key in ("A", "B"):
        async with pool.acquire() as c:
            mid, _, qid = await _owner(c, st, tid, "纸月原稿" + key)
        await workshop_state.register_nijika_watch(st, env_id="dev", thread_id=key, tell_thread=tid,
                                              project="合成", title="纸月", origin="chat", owner_task_id=qid, sent="started")
        async with pool.acquire() as c:
            w = (await workshop_state._load_nijika_watches(c))["dev:" + key]
        assert await receipt.wake_nijika_for_t3_watch(
            st, env_id="dev", env_label="合成", thread_id=key, project="合成", title="纸月", status="completed",
            summary="合成" + key, detail_excerpt="回报" + key, watch=w, sig="completed:" + key, run_id="run-" + key,
            endpoint=SimpleNamespace(env_id="dev"),
            image_attachments=[{"id": "image-" + key, "name": "纸月.png", "mime_type": "image/png"}],
            claim_watch={"watch_key": "dev:" + key, "expected_rev": w["rev"], "retire_on_done": True, "last_run_id": "run-" + key},
        )
        ctx = await pool.fetchval("SELECT payload->'context' FROM nijika_inbox WHERE sender='t3_workshop' AND origin_message_id=$1", mid)
        expected[mid] = {p["file_id"] for p in ctx["extra_parts"] if p.get("type") == "image"}
        assert len(expected[mid]) == 1
    assert len(set.union(*expected.values())) == 2
    # The product shows reply_to only when the owner has since changed topic.
    async with pool.acquire() as c:
        await _owner(c, st, tid, "这是后来的无关话题")
    claims = 0
    for _ in range(2):
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0)).get("task")
        if not task:
            break
        claims += 1
        await bridge.complete_task(pool, st.sealer, None, {"task_id": task["task_id"], "status": "done", "reply": "合成回执" + str(claims)})
    async with pool.acquire() as c:
        current, _, _ = await _owner(c, st, tid, "纸月两份如何？")
        found, partial = await workshop_recall.find_candidates(c, st.sealer, thread_id=tid, current_message_id=current, query="纸月")
        assert len(found) == 2 and not partial
        got, reply_ids = {}, {}
        for cand in found:
            res = await workshop_recall.read_candidate(c, st.sealer, cand, thread_id=tid, blob_dir=settings.blob_dir)
            mid = cand["origin_message_id"]
            got[mid] = {f["file_id"] for f in res["artifacts"]}
            parts = await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", res["delivery_message_id"])
            reply_ids[mid] = [p["message_id"] for p in plain_chat._parts(st.sealer, parts) if p.get("type") == "reply_to"] if parts else []
        print("claims:",claims, "origins:",list(expected),"expected counts:", [len(s) for s in expected.values()],
              "retrieved counts:", {mid:len(files) for mid,files in got.items()}, "reply links:", reply_ids)
        assert got == expected
        assert all(reply_ids[mid] == [mid] for mid in expected)
