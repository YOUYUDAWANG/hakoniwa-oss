"""Synthetic dispatches only: save_report + real bridge callback; no worker or model."""
import pytest

from hakoniwa import confirm_cards, dispatch_recall as adapter, hands, http_core, nijika_bridge, plain_chat
from test_butler import OWNER
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401


async def _turn(c, seal, tid, text, *, trigger="owner", legacy=False, context=""):
    mid = await c.fetchval(
        """INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
           VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done') RETURNING id""",
        tid, plain_chat._seal_parts(seal, [{"type": "text", "text": text}]))
    rid = await c.fetchval(
        """INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id,request_context)
           VALUES ('ask',$1,'hermes-nijika',$2,'done',$3,$4,$5) RETURNING id""",
        trigger, seal.seal(text), None if legacy else tid, None if legacy else mid, seal.seal(context) if context else "")
    await c.execute(
        """INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id)
           VALUES ($1,$2,'assistant','nijika',$3,'done',$4)""",
        tid, mid, plain_chat._seal_parts(seal, [{"type": "text", "text": "收到了。"}]), rid)
    return mid, rid


async def _item(c, seal, rid, event):
    return await confirm_cards.create(
        c, seal, run_id=rid, key=f"dispatch:{event}", mode="done", kind="派活", title="同名研究", why="",
        action={"type": "dispatch", "task": "复查合成记录", "project": "合成", "to": "synthetic", "mode": "check"},
        status="accepted", exec_={"hand": "synthetic", "mode": "check", "event_id": event, "state": "sent"})


@pytest.mark.asyncio(loop_scope="session")
async def test_hand_dispatch_from_original_before_after_report_and_actual_delivery(pool, chat_clean, settings, monkeypatch):
    async def no_push(*args, **kwargs):
        pass

    monkeypatch.setattr(nijika_bridge, "_push_told", no_push)
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway) as ac:
        seal = http_core.state.sealer
        tid, other = await new_thread(ac), await new_thread(ac)
        async with pool.acquire() as c:
            mid, rid = await _turn(c, seal, tid, "最早的合成委托甲")
            iid = await _item(c, seal, rid, "first")
            await c.execute("UPDATE butler_items SET created_at=now()-interval '32 days' WHERE id=$1", iid)
            old, old_run = await _turn(c, seal, tid, "合成旧委托乙", legacy=True)
            old_item = await _item(c, seal, old_run, "legacy")
            await c.execute("""UPDATE butler_items SET exec='{"state":"done","verified_by":"butler"}' WHERE id=$1""", old_item)
            _, foreign_run = await _turn(c, seal, other, "同名研究")
            await _item(c, seal, foreign_run, "other")
            _, ext = await _turn(c, seal, tid, "同名研究", trigger="key:test")
            await _item(c, seal, ext, "external")
            _, hidden = await _turn(c, seal, tid, "同名研究", context='{"no_observe":true}')
            await _item(c, seal, hidden, "hidden")
            await _item(c, seal, None, "unbound")
            later, lr = await _turn(c, seal, tid, "可以了")
            await c.execute("INSERT INTO butler_chat_items(run_id,item_id) VALUES($1,$2)", lr, iid)
            cur, _ = await _turn(c, seal, tid, "我之前的委托呢？")

            async def find(**kwargs):
                rows, incomplete = await adapter.find_candidates(c, seal, thread_id=tid, current_message_id=cur, **kwargs)
                assert not incomplete
                return rows

            matches = await find(query="同名研究")
            assert {d["item_id"] for d in matches} == {iid, old_item}
            assert await find(origin_message_id=later) == []  # an approval is not the original commission
            first, = await find(query="合成委托甲")
            assert first["origin_message_id"] == mid
            legacy, = await find(origin_message_id=old)
            assert legacy["item_id"] == old_item
            historical = (await adapter.read_candidate(c, seal, legacy, thread_id=tid))["receipt"]
            assert historical["latest_goal"] == "unverified" and not historical["has_receipt"]
            assert historical["verify_phase"] == "pending_verify" and not historical["evidence_source"]
            assert (await adapter.read_candidate(c, seal, first, thread_id=other))["match"] == "not_found"

            async def read():
                return await adapter.read_candidate(c, seal, first, thread_id=tid, blob_dir=settings.blob_dir)

            start = await read()
            assert start["receipt"]["state"] == "sent" and start["receipt"]["report_id"] is None
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            body = "合成内部回报，不是交付 [内部](/api/chat/files/unpublished)"
            assert await hands.save_report(c, seal, "first", body) == iid
            pending = await read()
            assert pending["receipt"]["state"] == "needs_review" and pending["receipt"]["report_id"]
            assert not pending["delivery_message_id"] and pending["artifacts"] == [] and "内部" not in str(pending)
            raw = b"synthetic hand result"
            await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                               VALUES('hand-08',$1,'text/plain',$2,$3,'bridge_upload')""",
                            seal.seal("合成结果.txt"), len(raw), seal.seal_bytes(raw))
            task = (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="bg"))["task"]
            await nijika_bridge.complete_task(pool, seal, None, {"task_id": task["task_id"], "status": "done",
                                               "reply": "合成初稿：[查看](/api/chat/files/hand-08)"})
            before = await c.fetchrow("SELECT status,exec,action FROM butler_items WHERE id=$1", iid)
            delivered = await read()
            assert delivered["delivery_message_id"] and "合成初稿" in delivered["summary"]
            assert "hand-08" not in delivered["summary"] and "内部" not in str(delivered)
            assert delivered["receipt"]["latest_goal"] == "unverified"
            assert delivered["artifacts"] == [{"name": "合成结果.txt", "url": "/api/chat/files/hand-08"}]
            assert (await ac.get(delivered["artifacts"][0]["url"])).content == raw
            parts = plain_chat._parts(seal, await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", delivered["delivery_message_id"]))
            assert any(p["type"] == "reply_to" and p["message_id"] == mid for p in parts)
            assert await c.fetchrow("SELECT status,exec,action FROM butler_items WHERE id=$1", iid) == before
            damaged = seal.seal_bytes(raw)
            await c.execute("UPDATE chat_files SET data=$1 WHERE id='hand-08'", damaged[:-1] + bytes([damaged[-1] ^ 1]))
            broken = await read()
            assert broken["delivery_message_id"] == delivered["delivery_message_id"]
            assert broken["artifacts"] == [] and broken["unavailable_artifacts"] == 1
            await c.execute("UPDATE chat_files SET data=$1 WHERE id='hand-08'", damaged)
            with monkeypatch.context() as budget:
                budget.setattr(plain_chat, "MAX_MEDIA_UPLOAD", len(raw) - 1)
                limited = await read()
                assert limited["artifacts"] == [] and limited["unavailable_artifacts"] == 0
                assert limited["unverified_artifacts"] == 1
            assert (await read())["artifacts"] == delivered["artifacts"]
            # Missing or truncated before/after a valid file must never spend its verification budget.
            extra = [{"type": "file", "file_id": fid} for fid in ("a-broken", "z-lost")]
            await c.execute("""INSERT INTO chat_files(id,name,mime,size,data)
                VALUES('a-broken','','text/plain',$1,$2), ('z-lost','','text/plain',$1,NULL)""",
                len(raw), damaged[:-5])
            await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1",
                            delivered["delivery_message_id"], plain_chat._seal_parts(seal, parts + extra))
            with monkeypatch.context() as budget:
                budget.setattr(plain_chat, "MAX_MEDIA_UPLOAD", len(raw))
                budget.setattr(plain_chat, "MAX_FILES", 1)
                mixed = await read()
                assert mixed["artifacts"] == delivered["artifacts"]
                assert mixed["unavailable_artifacts"] == 2 and mixed["unverified_artifacts"] == 0
            await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1",
                            delivered["delivery_message_id"], plain_chat._seal_parts(seal, parts))
            await c.execute("DELETE FROM chat_files WHERE id='hand-08'")
            expired = await read()
            assert expired["artifacts"] == [] and expired["unavailable_artifacts"] == 1
            assert await hands.save_report(c, seal, "first", "合成第二份回报") == iid
            newer = await read()
            assert newer["receipt"]["report_id"] != pending["receipt"]["report_id"]
            assert newer["delivery_message_id"] is None and not newer["summary"]
        assert not gateway.calls


@pytest.mark.asyncio(loop_scope="session")
async def test_verified_dispatch_has_program_evidence_but_no_invented_delivery(pool, chat_clean, settings, monkeypatch):
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway) as ac:
        seal = http_core.state.sealer
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            mid, rid = await _turn(c, seal, tid, "程序可查的合成结果")
            iid = await _item(c, seal, rid, "verified")
            cur, _ = await _turn(c, seal, tid, "后来呢？")
            await confirm_cards.attach_verify_spec(c, iid, [
                {"type": "sql_scalar", "name": "fixture_exists", "sql": "SELECT count(*) FROM butler_items WHERE id=$1",
                 "params": [iid], "op": "eq", "expected": 1}])
            assert await hands.save_report(c, seal, "verified", "执行手的合成报告") == iid
            rows, incomplete = await adapter.find_candidates(c, seal, thread_id=tid, current_message_id=cur, origin_message_id=mid)
            assert not incomplete and len(rows) == 1
            out = await adapter.read_candidate(c, seal, rows[0], thread_id=tid)
            assert out["receipt"]["evidence_source"] == "program_checks"
            assert out["receipt"]["verify_phase"] == "success" and out["receipt"]["has_receipt"]
            assert out["delivery_message_id"] is None and out["artifacts"] == []
            assert out["receipt"]["latest_goal"] == "unverified" and "执行手的合成报告" not in str(out)
        task, = [t for t in (await ac.get(f"/api/chat/side?thread={tid}")).json()["tasks"] if t.get("item_id") == iid]
        assert task["phase"] == "done" and task["status_text"] == "程序核验通过"
        assert not gateway.calls


@pytest.mark.asyncio(loop_scope="session")
async def test_self_report_is_not_verified_activity_until_there_is_evidence(pool, chat_clean, settings, monkeypatch, file_receipt):
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway) as ac:
        seal, env = http_core.state.sealer, http_core.state.brain.env()
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            mid, rid = await _turn(c, seal, tid, "核对合成展签")
            iid = await _item(c, seal, rid, "self-check")
            cur, _ = await _turn(c, seal, tid, "之前那张呢？")
            rows, incomplete = await adapter.find_candidates(c, seal, thread_id=tid, current_message_id=cur, origin_message_id=mid)
            assert not incomplete and len(rows) == 1

            async def surfaces():
                receipt = (await adapter.read_candidate(c, seal, rows[0], thread_id=tid))["receipt"]
                pulse = (await ac.get("/api/pulse")).json()["momentum_7d"]["butler_done"]
                tasks = (await ac.get(f"/api/chat/side?thread={tid}")).json()["tasks"]
                task, = [t for t in tasks if t.get("item_id") == iid]
                assert task["here"] and not task["stale"]
                return receipt, pulse, task

            await confirm_cards.butler_verify_dispatch(c, env, iid, "done", "已核实", "仅有核实自述")
            receipt, count, task = await surfaces()
            assert receipt["evidence_class"] == "self_report" and receipt["verify_phase"] == "pending_verify"
            assert count == 0 and task["phase"] == "waiting" and "待核验" in task["status_text"]
            await confirm_cards.butler_verify_dispatch(c, env, iid, "done", "有引用", "引用本单",
                                                        refs=[{"item_id": iid, "kind": "report"}])
            receipt, count, task = await surfaces()
            assert receipt["evidence_source"] == "item_reference" and count == 0 and task["phase"] == "waiting"

            await confirm_cards.attach_verify_spec(c, iid, file_receipt["verify_spec"])
            await confirm_cards.butler_verify_dispatch(c, env, iid, "done", "已核实", "核对合成文件")
            receipt, count, task = await surfaces()
            assert receipt["evidence_source"] == "stored_receipt" and receipt["latest_goal"] == "unverified"
            assert count == 1 and task["phase"] == "done" and "核验" in task["status_text"]

            # 原有核验成功后本人改判，旧凭据不能再把这张计为完成。
            await confirm_cards.verify_dispatch(c, env, iid, "cancelled", "不再继续这件事", OWNER)
            assert (await ac.get("/api/pulse")).json()["momentum_7d"]["butler_done"] == 0
            assert not any(t.get("item_id") == iid for t in (await ac.get(f"/api/chat/side?thread={tid}")).json()["tasks"])

            other = await _item(c, seal, rid, "owner-confirmation")
            await confirm_cards.verify_dispatch(c, env, other, "done", "核对过合成展签", OWNER)
            only, = [t for t in (await ac.get(f"/api/chat/side?thread={tid}")).json()["tasks"] if t.get("item_id") == other]
            assert only["phase"] == "done" and only["status_text"] == "本人已确认完成"
        assert not gateway.calls


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", [
    "verified_first", "claimed_first", "external", "hidden", "stop_before", "stop_after", "claimed_stop",
    "auto", "inline", "already_sent", "new_report", "stop_pending",
])
async def test_verified_owner_report_distinct_from_delivery(pool, chat_clean, settings, monkeypatch, case):
    import asyncio

    import httpx
    from test_oauth import _owner_session

    pushes, gateway = [], Gateway()

    async def capture(pool, sealer, brain, told, **kwargs):
        pushes.append(told["message_id"])

    monkeypatch.setattr(nijika_bridge, "_push_told", capture)
    async with running(settings, monkeypatch, gateway, owner=False) as ac:
        st = http_core.state
        seal = st.sealer
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        ac.headers["Origin"] = st.settings.origin
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            mid, rid = await _turn(c, seal, tid, "核对合成展签", trigger="key:test" if case == "external" else "owner",
                                   context='{"no_observe":true}' if case == "hidden" else "")
            iid = await _item(c, seal, rid, "owner-report")
            if case in ("auto", "inline", "already_sent"):
                await c.execute("UPDATE butler_items SET exec=exec || jsonb_build_object('auto_dispatched',true) WHERE id=$1", iid)
            await _turn(c, seal, tid, "在聊别的")

            async def verify_spec():
                await confirm_cards.attach_verify_spec(c, iid, [
                    {"type": "sql_scalar", "name": "fixture_exists", "sql": "SELECT count(*) FROM butler_items WHERE id=$1",
                     "params": [iid], "op": "eq", "expected": 1}])

            if case == "inline":
                await verify_spec()
            assert await hands.save_report(c, seal, "owner-report", "报告摘要甲") == iid
            inbox = await c.fetchrow("""SELECT id,sender,delivery_key FROM nijika_inbox WHERE task_kind='hand_callback'
                                        AND payload #>> '{context,item_id}'=$1""", str(iid))
            assert inbox

            async def claim():
                return (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="bg"))["task"]

            task = await claim() if case in ("claimed_first", "claimed_stop", "already_sent") else None
            if case == "already_sent":
                await nijika_bridge.complete_task(pool, seal, None, {
                    "task_id": task["task_id"], "status": "done", "reply": "首次回报"})
                assert len(pushes) == 1
            if case != "inline":
                await verify_spec()
                await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid)
            if case == "already_sent":
                assert not await claim() and len(pushes) == 1 and not gateway.calls
                return

            async def read():
                return await adapter.read_candidate(c, seal, {"item_id": iid, "origin_message_id": mid}, thread_id=tid)

            if case not in ("external", "hidden"):
                before = await read()
                assert before["receipt"]["evidence_source"] == "program_checks" and not before["delivery_message_id"]
            if case == "stop_before":
                await c.execute("UPDATE butler_runs SET cancel_requested=true WHERE id=$1", rid)
            if case == "stop_pending":
                await confirm_cards.verify_dispatch(c, st.brain.env(), iid, "cancelled", "合成停止", OWNER)
            if task is None:
                claims = [t for t in await asyncio.gather(claim(), claim()) if t]
                if case in ("external", "hidden", "stop_before", "stop_pending"):
                    assert not claims and not pushes and not gateway.calls
                    return
                assert len(claims) == 1, inbox
                task, = claims
                assert "仅回报" in task["prompt"] and "verify_dispatch" not in task["prompt"]
                assert "核对合成展签" in task["prompt"] and "报告摘要甲" in task["prompt"]
                assert task["context"]["state"] == "done" and "goal_continuity" not in task["context"]
            assert task["task_id"] == inbox["id"]
            if case in ("stop_after", "claimed_stop"):
                await confirm_cards.verify_dispatch(c, st.brain.env(), iid, "cancelled", "合成停止", OWNER)
            if case == "new_report":
                await hands.save_report(c, seal, "owner-report", "报告摘要乙")
            snapshot = await c.fetchrow("SELECT status,exec,action FROM butler_items WHERE id=$1", iid)

            async def deliver():
                return await nijika_bridge.complete_task(pool, seal, None, {
                    "task_id": task["task_id"], "status": "done", "reply": "合成展签回报甲"})

            results = await asyncio.gather(deliver(), deliver())
            assert sum(bool(r.get("already_complete")) for r in results) == 1
            assert await c.fetchrow("SELECT status,exec,action FROM butler_items WHERE id=$1", iid) == snapshot
            out = await read()
            assert not await claim() and not gateway.calls
            sent = case not in ("stop_after", "claimed_stop", "new_report")
            assert bool(out["delivery_message_id"]) == sent
            assert pushes == ([out["delivery_message_id"]] if sent else [])
            async with httpx.AsyncClient(transport=ac._transport, base_url=ac.base_url,
                                         cookies={"hk_session": await _owner_session(pool, settings)}) as phone:
                assert (await phone.get("/api/chat/unread")).json()["threads"] == int(sent)
                messages = (await phone.get(f"/api/chat/threads/{tid}")).json()["messages"]
                assert sum("合成展签回报甲" in str(m) for m in messages) == int(sent)
                if sent:
                    assert out["receipt"]["latest_goal"] == "unverified"
                    assert any(p["type"] == "reply_to" and p["message_id"] == mid for p in messages[-1]["parts"])
