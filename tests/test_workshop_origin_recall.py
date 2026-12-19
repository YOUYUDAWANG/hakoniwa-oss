"""Synthetic owner chat → native watch → posted attachment, without a worker or a gateway."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import blobstore, nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipt, workshop_state
from hakoniwa.seal import Sealer
from test_plain_chat import Gateway, running

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _owner(c, st, tid, text):
    mid = await c.fetchval("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
        VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done') RETURNING id""",
        tid, plain_chat._seal_parts(st.sealer, [{"type":"text","text":text}]))
    rid = await c.fetchval("""INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id)
        VALUES ('ask','owner','synthetic',$1,'running',$2,$3) RETURNING id""", st.sealer.seal(text), tid, mid)
    await c.execute("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id)
        VALUES ($1,$2,'assistant','nijika',$3,'done',$4)""",tid,mid,st.sealer.seal("[]"),rid)
    qid = await bridge.enqueue_task(c, st.sealer, sender="owner", task_kind="user_chat", run_id=rid,
        prompt=text, context={"chat_thread_id":tid,"origin_message_id":mid})
    await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1",qid)
    return mid,rid,qid


async def test_origin_survives_late_registration_and_real_image_delivery(pool, clean, settings, monkeypatch):
    import io
    from PIL import Image
    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()),pool=pool,settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        first,rid,qid = await _owner(c,st,tid,"纸月原稿")
    watch = {"origin":"chat","tell_thread":tid}
    await receipt.reserve_start_receipt(st,qid,"launch","dev","合成","纸月",watch=watch)
    await receipt.record_start_receipt(st,qid,"launch",{"thread_id":"task"})
    async with pool.acquire() as c:
        other,_,_ = await _owner(c,st,tid,"不相关的第二句")
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1",qid)
    assert await receipt.register_start_watch(st,qid,"launch",env_id="dev",thread_id="task",title="纸月",**watch)
    async with pool.acquire() as c:
        w = (await workshop_state._load_nijika_watches(c))["dev:task"]
        assert (w.get("origin_message_id"),w.get("origin_run_id")) == (first,rid)
    png = io.BytesIO()
    Image.new("RGB",(2,2),"#abcdef").save(png,format="PNG")
    monkeypatch.setattr(receipt,"_ATTACHMENT_FETCHER_FN",AsyncMock(return_value=(png.getvalue(),"image/png")))
    monkeypatch.setattr(bridge,"_push_told",AsyncMock())
    monkeypatch.setattr(bridge,"_T3_WATCH_COMPLETE_HOOK",receipt.on_t3_watch_task_complete)
    assert await receipt.wake_nijika_for_t3_watch(st,env_id="dev",env_label="合成",thread_id="task",project="合成",
        title="纸月",status="completed",summary="",detail_excerpt="测试通过，已经上线。",watch=w,
        sig="completed:one",run_id="run-one",endpoint=SimpleNamespace(env_id="dev"),
        image_attachments=[{"id":"image-one","name":"纸月.png","mime_type":"image/png"}])
    from hakoniwa import workshop_recall as recall
    async with pool.acquire() as c:
        task = await c.fetchrow("SELECT * FROM nijika_inbox WHERE sender='t3_workshop'")
        assert (task["origin_message_id"],task["origin_run_id"]) == (first,rid)
        found,partial = await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=other,query="纸月")
        assert len(found)==1 and not partial
        async def read():
            return await recall.read_candidate(c,st.sealer,found[0],thread_id=tid,blob_dir=settings.blob_dir)
        assert (await read())["artifacts"] == []  # ingest is not yet a chat delivery
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed',claimed_at=now() WHERE id=$1",task["id"])
        assert (await bridge.complete_task(pool,st.sealer,None,{"task_id":task["id"],"status":"done","reply":"合成截图在这里。"}))["ok"]
        await workshop_state.unregister_nijika_watch(st,env_id="dev",thread_id="task")
        got = await read()
        assert got["verification"]=="self_reported_only" and not got["release_verified"]
        assert len(got["artifacts"])==1 and got["artifacts"][0]["url"].startswith("/api/chat/files/")
        parts = plain_chat._parts(st.sealer,await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1",got["delivery_message_id"]))
        assert any(p.get("type")=="reply_to" and p.get("message_id")==first for p in parts)
        # The real workshop upload keeps a blob key and no inline fallback.
        # A missing original must disappear from both sidebars without deleting its receipt.
        fid = got["artifacts"][0]["file_id"]
        key = await c.fetchval("SELECT blob_key FROM chat_files WHERE id=$1", fid)
        path = blobstore.blob_path(key, "chat_files", blob_dir=settings.blob_dir)
        async with running(settings, monkeypatch, Gateway()) as ac:
            async def check(available, *, damaged=False):
                def forbid_read(*args, **kwargs):
                    pytest.fail("sidebar polling must not read or decrypt the file")

                with monkeypatch.context() as guard:
                    guard.setattr(Sealer, "open_bytes", forbid_read)
                    guard.setattr(blobstore, "get", forbid_read)
                    for extra in ("", "&collaboration=1"):
                        side = await ac.get(f"/api/chat/side?thread={tid}{extra}")
                        assert any(m.get("file_id") == fid for m in side.json()["made"]) is available
                result = await read()
                assert result["delivery_message_id"] == got["delivery_message_id"]
                assert bool(result["artifacts"]) is available
                assert result["unavailable_artifacts"] == int(not available)
                status = 503 if damaged else (200 if available else 404)
                assert (await ac.get(got["artifacts"][0]["url"])).status_code == status

            await check(True)
            original = path.read_bytes()
            try:
                for damaged in (b"", original[:-5]):
                    path.write_bytes(damaged)
                    await check(False, damaged=True)
                # Present but broken is NOT missing: even a valid inline copy cannot override it.
                await c.execute("UPDATE chat_files SET data=$2 WHERE id=$1", fid, original)
                await check(False, damaged=True)
            finally:
                path.write_bytes(original)
                await c.execute("UPDATE chat_files SET data=NULL WHERE id=$1", fid)
            await check(True)
            offline = path.with_suffix(".offline")
            path.rename(offline)
            try:
                await check(False)
            finally:
                offline.rename(path)
            await check(True)
            await c.execute("DELETE FROM chat_files WHERE id=$1", fid)
            await check(False)
        assert (await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=other,origin_message_id=other))[0]==[]
        assert not (await recall.read_candidate(c,st.sealer,found[0],thread_id=tid+1,blob_dir=settings.blob_dir))["ok"]


async def test_late_steer_and_stop_do_not_bind_an_old_result(pool, clean, settings):
    from hakoniwa import workshop_recall as recall
    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()), pool=pool, settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        first,_,o1 = await _owner(c,st,tid,"原稿")
        second,_,o2 = await _owner(c,st,tid,"改成新稿")
        current,_,_ = await _owner(c,st,tid,"后来呢")
        for task, action in [(o1,"started"),(o2,"steered")]:
            await workshop_state.register_nijika_watch(st, env_id="dev", thread_id="task", project="demo", title="纸月",
                tell_thread=tid, owner_task_id=task, sent=action, dispatch_message_id=action)
        await workshop_state.sync_after_t3_interrupt(st, env_id="dev", thread_id="task")
        for anchor in (first,second):
            found, partial = await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=current,origin_message_id=anchor)
            assert len(found)==1 and not partial
            assert found[0]["origin_message_id"]==first and found[0]["latest_message_id"]==second
            out = await recall.read_candidate(c,st.sealer,found[0],thread_id=tid)
            assert out["status"]=="stop_requested" and not out["artifacts"] and not out["release_verified"]
        await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,trusted_input}','false') WHERE id=$1",o2)
        assert not (await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=current))[0]


async def test_ambiguous_workshop_never_picks_a_title_or_guesses_unbound_origin(pool,clean,settings):
    from hakoniwa import workshop_recall as recall
    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()), pool=pool, settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        for i in range(6):
            mid,_,qid = await _owner(c,st,tid,"同名委托")
            await workshop_state.register_nijika_watch(st, env_id="dev", thread_id=f"task-{i}", project="demo", title="同名",
                tell_thread=tid, owner_task_id=qid, sent="started")
        current,_,_ = await _owner(c,st,tid,"找一下")
        rows, partial = await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=current,query="同名")
        assert len(rows)==4 and partial
        found, partial = await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=current,origin_message_id=mid)
        assert len(found)==1 and not partial and found[0]["thread_id"]=="task-5"
        await workshop_state.register_nijika_watch(st,env_id="dev",thread_id="guess",title="猜中",tell_thread=tid)
        assert not (await recall.find_candidates(c,st.sealer,thread_id=tid,current_message_id=current,query="猜中"))[0]


async def test_one_amendment_can_link_two_exact_targets_without_guessing(pool, clean, settings):
    from hakoniwa import workshop_recall

    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()), pool=pool, settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        root, _, q1 = await _owner(c, st, tid, "合成初稿")
        edit, _, q2 = await _owner(c, st, tid, "合成改口两份")
        last, _, q3 = await _owner(c, st, tid, "合成终稿")
        unbound, _, _ = await _owner(c, st, tid, "合成改口两份")
        current, _, _ = await _owner(c, st, tid, "后来呢")
    for target in ("a", "b", "c"):
        for qid in (q1, q2, q3):
            if target == "c" and qid == q2:
                continue
            await workshop_state.register_nijika_watch(
                st, env_id="dev", thread_id=target, title="同名", tell_thread=tid,
                owner_task_id=qid, sent="started" if qid == q1 else "steered",
            )
    async with pool.acquire() as c:
        async def find(**kw):
            rows, partial = await workshop_recall.find_candidates(
                c, st.sealer, thread_id=tid, current_message_id=current, **kw)
            assert not partial
            return {(r["origin_message_id"], r["latest_message_id"], r["thread_id"]) for r in rows}
        selected = {(root, last, "a"), (root, last, "b")}
        assert await find(origin_message_id=edit) == await find(query="合成改口两份") == selected
        assert await find(origin_message_id=unbound) == set()
        assert await find(origin_message_id=root) == selected | {(root, last, "c")}
        await c.execute("UPDATE nijika_inbox SET timing=timing-'t3_amends' WHERE id=$1", q2)
        assert not await find(origin_message_id=edit)
        assert not await find(query="合成改口两份")
        await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", q1)
        assert not await find(origin_message_id=last)


async def test_middle_amendment_uses_latest_posted_receipt_not_late_reply(pool, clean, settings, monkeypatch):
    from hakoniwa import apns, workshop_recall

    st = SimpleNamespace(sealer=Sealer(settings.seal_key.get_secret_value()), pool=pool, settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipt.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipt.prepare_t3_watch_claim)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")

    async def send(text, mode):
        async with pool.acquire() as c:
            mid, _, task = await _owner(c, st, tid, text)
        await workshop_state.register_nijika_watch(st, env_id="dev", thread_id="work", title="合成",
                                             owner_task_id=task, tell_thread=tid, sent=mode)
        return mid

    async def claim(run):
        async with pool.acquire() as c:
            watch = (await workshop_state._load_nijika_watches(c))["dev:work"]
        assert await receipt.wake_nijika_for_t3_watch(
            st, env_id="dev", env_label="合成", thread_id="work", project="合成", title="合成",
            status="completed", summary=run, detail_excerpt=run, watch=watch, sig=f"completed:{run}", run_id=run,
            claim_watch={"watch_key":"dev:work", "expected_rev":watch["rev"], "retire_on_done":False},
        )
        task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
        return task["task_id"]

    root = await send("原委托", "started")
    middle = await send("改为白天", "steered")
    old = await claim("day")
    last = await send("改为夜景", "steered")
    new = await claim("night")
    for task, text in ((new, "合成夜景完成"), (old, "旧日景迟到"), (old, "日景重发")):
        await bridge.complete_task(pool, st.sealer, None, {"task_id":task, "status":"done", "reply":text})
    await workshop_state.unregister_nijika_watch(st, env_id="dev", thread_id="work")
    async with pool.acquire() as c:
        front, _, _ = await _owner(c, st, tid, "后来呢？")
        delivered, = await c.fetch("SELECT message_id FROM her_reach_log WHERE held=''")
        for mid in (root, middle, last):
            rows, partial = await workshop_recall.find_candidates(c, st.sealer, thread_id=tid, current_message_id=front,
                                                                    origin_message_id=mid)
            assert not partial and len(rows) == 1 and rows[0]["latest_message_id"] == last
            found = await workshop_recall.read_candidate(c, st.sealer, rows[0], thread_id=tid)
            assert found["delivery_message_id"] == delivered["message_id"]
            assert found["status"] == "completed" and not found["release_verified"]
