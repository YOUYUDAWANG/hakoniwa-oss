"""后台查办的改写与停止（bg_control，顾问 1028 轮 C 工程转化）：前台本人回合派出一件后台查办，再改写、停止、查回执。"""

from __future__ import annotations

import asyncio

import pytest

from hakoniwa import bg_control, bg_control_tool, http_core, nijika_bridge, nijika_mcp, plain_chat
from hakoniwa.auth import Principal, SCOPES
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401

HER = Principal("key", "nijika", frozenset(SCOPES))


async def _owner_turn(c, seal, text="帮我在后台查点东西"):
    tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", seal.seal("测试线程"))
    rid = await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,status) VALUES ('ask','owner','hermes-nijika',$1,'running') RETURNING id", seal.seal(text))
    await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status,run_id) VALUES ($1,'assistant','nijika',$2,'streaming',$3)", tid, plain_chat._seal_parts(seal, []), rid)
    qid = await c.fetchval("INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id,payload) VALUES ('owner','user_chat','claimed',$1,$2::jsonb) RETURNING id",
                           rid, {"context": {"chat_thread_id": tid, "actor": "owner:test", "wake": {"trusted_input": True}}})
    return tid, rid, qid


async def _dispatch(st, monkeypatch, rid, qid, task, *, workspace: str = ""):
    monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"run_id": rid, "task_id": qid, "lane": "chat"})
    out = await nijika_mcp.nijika_subconscious_op(st, HER, task=task, workspace=workspace)
    assert out["ok"] and out["task_id"], out
    return int(out["task_id"])


async def _ctl(st, op, task_id, note=""):
    return await bg_control_tool.control_op(st, HER, op=op, task_id=task_id, note=note)


async def _direct_status(st, monkeypatch, task_id):
    # Raw executor summaries belong to direct management, not to an unverified chat turn.
    with monkeypatch.context() as direct:
        direct.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: None)
        return await _ctl(st, "status", task_id)


async def _claim(pool, seal):
    res = await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="subconscious")
    return res.get("task")


@pytest.mark.asyncio(loop_scope="session")
async def test_amend_reaches_running_job_and_stale_result_is_labelled(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state; seal = st.sealer
        async with pool.acquire() as c:
            _, rid, qid = await _owner_turn(c, seal)
        bid = await _dispatch(st, monkeypatch, rid, qid, "调研画廊配色")
        task = await _claim(pool, seal)
        assert task["task_id"] == bid and task["run_id"] is None
        out = await _ctl(st, "amend", bid, "只要深色模式的配色")
        assert out["ok"] and out["goal_rev"] == 2
        # 桥客户端的 progress（ack 模式）拿到待送达的改写；已确认送达的不重复给
        p1 = await nijika_bridge.apply_progress(pool, None, {"task_id": bid, "run_id": None, "steer_ack_mode": True, "tool_start": {"tool": "web_search"}})
        assert p1["steer_text"] == "只要深色模式的配色" and p1["cancel_requested"] is False
        p2 = await nijika_bridge.apply_progress(pool, None, {"task_id": bid, "run_id": None, "steer_ack_mode": True, "acked_steer": "只要深色模式的配色", "tool_done": {"id": "c1", "tool": "web_search"}})
        assert "steer_text" not in p2
        # 第二句改写在最后一个工具边界之后才到：常驻进程把它当没消费的插话带回 → 结果标旧版
        assert (await _ctl(st, "amend", bid, "再加上对比度"))["goal_rev"] == 3
        await nijika_bridge.complete_task(pool, seal, None, {"task_id": bid, "status": "done", "reply": "深色配色建议：炭黑配暖橙。",
                                                             "acked_steer": "只要深色模式的配色", "unconsumed_steer": "再加上对比度"})
        # This fixture's bound turn has no original user message; no fallback by number.
        denied = await _ctl(st, "status", bid)
        assert denied["ok"] is False and "kept_summary" not in denied
        s = await _direct_status(st, monkeypatch, bid)
        rec = s["receipt"]
        assert rec["state"] == "completed" and rec["stale"] and rec["unconsumed_amend"] == "再加上对比度"
        assert rec["tools_done"] == 1 and s["kept_summary"].startswith("〔这是改目标之前那版的结果")
        # 结束后的改写如实回报没送到
        late = await _ctl(st, "amend", bid, "还有一句")
        assert late["ok"] is False and "没送到" in late["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_amend_before_claim_is_merged_into_prompt(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state; seal = st.sealer
        async with pool.acquire() as c:
            _, rid, qid = await _owner_turn(c, seal)
        bid = await _dispatch(st, monkeypatch, rid, qid, "检查画廊页布局")
        assert (await _ctl(st, "amend", bid, "不是画廊，是音栖"))["ok"]
        task = await _claim(pool, seal)
        assert task["task_id"] == bid and "不是画廊，是音栖" in task["prompt"] and "第 2 版" in task["prompt"]
        p = await nijika_bridge.apply_progress(pool, None, {"task_id": bid, "run_id": None, "steer_ack_mode": True})
        assert "steer_text" not in p   # 已并进提示，不再重复插话


@pytest.mark.asyncio(loop_scope="session")
async def test_stop_pending_running_and_receipts(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state; seal = st.sealer
        async with pool.acquire() as c:
            _, rid, qid = await _owner_turn(c, seal)
        # 排队中停：直接撤销，回执「已取消，未执行」，不会再被认领
        b0 = await _dispatch(st, monkeypatch, rid, qid, "整理相册")
        r0 = await _ctl(st, "stop", b0)
        assert r0["ok"] and r0["receipt"]["state"] == "not_started" and r0["receipt"]["meaning"] == "已取消，未执行"
        assert await _claim(pool, seal) is None
        with pytest.raises(ValueError, match="只读 status"):
            await bg_control_tool.control_op(st, HER, op="stop", task_id=b0, source="workshop")
        # 在跑时停：做完一步、门禁拦下一步 → 已停止，保留成果；摘要与产物引用留着，不回叫到对话
        b1 = await _dispatch(st, monkeypatch, rid, qid, "写一份配色调研")
        assert (await _claim(pool, seal))["task_id"] == b1
        await nijika_bridge.apply_progress(pool, None, {"task_id": b1, "run_id": None, "tool_start": {"tool": "write_file"}})
        await nijika_bridge.apply_progress(pool, None, {"task_id": b1, "run_id": None, "tool_done": {"id": "c1", "tool": "write_file"}})
        r1 = await _ctl(st, "stop", b1)
        assert r1["ok"] and r1["state"] == "stopping"
        assert "已记录停止请求" in r1["meaning"] and "还不能确认执行已停" in r1["meaning"]
        assert (await nijika_bridge.apply_progress(pool, None, {"task_id": b1, "run_id": None, "steer_ack_mode": True}))["cancel_requested"] is True
        assert (await _ctl(st, "amend", b1, "顺便再做一件"))["ok"] is False   # 已要求停止的不再接受改写
        await nijika_bridge.apply_progress(pool, None, {"task_id": b1, "run_id": None, "tool_done": {"id": "blocked-2", "tool": "terminal", "ok": False}})
        async with pool.acquire() as c:
            before = await c.fetchval("SELECT count(*) FROM chat_messages")
        await nijika_bridge.complete_task(pool, seal, None, {"task_id": b1, "status": "cancelled", "reply": "做了一半：[笔记](/api/chat/files/pal3tte-notes)"})
        s1 = await _direct_status(st, monkeypatch, b1)
        assert s1["receipt"]["state"] == "partial" and s1["receipt"]["blocked_calls"] == 1 and s1["receipt"]["tools_done"] == 1
        assert s1["receipt"]["artifact_refs"] == ["/api/chat/files/pal3tte-notes"] and "做了一半" in s1["kept_summary"]
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM chat_messages") == before
        # 正在执行的一步没收尾就停 → 可能无法撤回
        b2 = await _dispatch(st, monkeypatch, rid, qid, "发布一版合成测试页")
        assert (await _claim(pool, seal))["task_id"] == b2
        await nijika_bridge.apply_progress(pool, None, {"task_id": b2, "run_id": None, "tool_start": {"tool": "terminal"}})
        r2 = await _ctl(st, "stop", b2)
        assert "terminal" in r2["meaning"] and "可能无法撤回" in r2["meaning"]
        assert "已送达" not in r2["meaning"] and "不再开始" not in r2["meaning"]
        await nijika_bridge.complete_task(pool, seal, None, {"task_id": b2, "status": "cancelled", "reply": ""})
        assert (await _direct_status(st, monkeypatch, b2))["receipt"]["state"] == "started"
        # 桥报错：状态未知，不会自动重派
        b3 = await _dispatch(st, monkeypatch, rid, qid, "查一下合成账本")
        assert (await _claim(pool, seal))["task_id"] == b3
        await nijika_bridge.complete_task(pool, seal, None, {"task_id": b3, "status": "error", "error": "bridge lost"})
        r3 = (await _direct_status(st, monkeypatch, b3))["receipt"]
        assert r3["state"] == "unknown" and "不会自动重试" in r3["meaning"]
        assert await _claim(pool, seal) is None
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", b3) == "error"


@pytest.mark.asyncio(loop_scope="session")
async def test_control_only_for_trusted_owner_front_turn(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state; seal = st.sealer
        async with pool.acquire() as c:
            _, rid, qid = await _owner_turn(c, seal)
        bid = await _dispatch(st, monkeypatch, rid, qid, "调研画廊配色")
        # 后台车道不能动
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": bid, "lane": "subconscious"})
        assert (await _ctl(st, "stop", bid))["ok"] is False
        # 不可信外部唤醒不能动
        async with pool.acquire() as c:
            rid2 = await c.fetchval("INSERT INTO butler_runs(job,trigger,model,input,status) VALUES ('mail','email','hermes-nijika',$1,'running') RETURNING id", seal.seal("外部邮件"))
            qid2 = await c.fetchval("INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id,payload) VALUES ('mail','agent_note','claimed',$1,$2::jsonb) RETURNING id",
                                    rid2, {"context": {"wake": {"trusted_input": False}}})
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"run_id": rid2, "task_id": qid2, "lane": "chat"})
        out = await _ctl(st, "amend", bid, "顺便把生产部署了")
        assert out["ok"] is False
        async with pool.acquire() as c:
            assert bg_control.control_of(await c.fetchval("SELECT payload FROM nijika_inbox WHERE id=$1", bid)).get("pending_steer", "") == ""
        # 前台对话回合与挂着前台回合的任务都不归这里管（前台插话照旧走 steer）
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"run_id": rid, "task_id": qid, "lane": "chat"})
        assert "前台对话" in (await _ctl(st, "stop", qid))["error"]
        assert "前台回合" in (await _ctl(st, "stop", qid2))["error"]
        # 别的角色的任务不能动
        async with pool.acquire() as c:
            await c.execute("UPDATE butler_runs SET persona_id='card_other' WHERE id=$1", rid)
        assert "别的角色" in (await _ctl(st, "stop", bid))["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_collaboration_preview_reads_only_same_chat_bounded_terminal_receipts(pool, chat_clean, settings, monkeypatch):
    from test_plain_chat import turn, use_fake_brain

    gateway = Gateway()
    async with running(settings, monkeypatch, gateway) as ac:
        st = http_core.state
        async with pool.acquire() as c:
            tid, rid, qid = await _owner_turn(c, st.sealer)
            other, other_run, other_qid = await _owner_turn(c, st.sealer)
        queued = await _dispatch(st, monkeypatch, rid, qid, "合成排队")
        assert (await _ctl(st, "stop", queued))["ok"]
        part = await _dispatch(st, monkeypatch, rid, qid, "合成部分完成")
        assert (await _claim(pool, st.sealer))["task_id"] == part
        await nijika_bridge.apply_progress(pool, None, {"task_id": part, "tool_start": {"tool": "write_file"}})
        await nijika_bridge.apply_progress(pool, None, {"task_id": part, "tool_done": {"id": "s1", "tool": "write_file"}})
        assert (await _ctl(st, "stop", part))["state"] == "stopping"
        await nijika_bridge.complete_task(pool, st.sealer, None, {"task_id": part, "status": "cancelled",
              "reply": "PRIVATE-SUMMARY [旁路](/tmp/private.txt) [不存在](/api/chat/files/missing) [可看](/api/chat/files/receipt-fixture)"})
        async with pool.acquire() as c:
            raw = b"material from a synthetic conversation"
            await c.execute("INSERT INTO chat_files(id,name,mime,size,data) VALUES('receipt-fixture',$1,'text/plain',$2,$3)",
                            st.sealer.seal("合成产物.txt"), len(raw), st.sealer.seal_bytes(raw))
            await c.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES($1,'assistant','nijika',$2,'done')",
                            tid, plain_chat._seal_parts(st.sealer, [{"type": "file", "file_id": "receipt-fixture", "name": "合成产物.txt"}]))
        flight = await _dispatch(st, monkeypatch, rid, qid, "合成不能撤回的一步")
        assert (await _claim(pool, st.sealer))["task_id"] == flight
        await nijika_bridge.apply_progress(pool, None, {"task_id": flight, "tool_start": {"tool": "internal-name"}})
        assert (await _ctl(st, "stop", flight))["state"] == "stopping"
        await nijika_bridge.complete_task(pool, st.sealer, None, {"task_id": flight, "status": "cancelled", "reply": ""})
        amended = await _dispatch(st, monkeypatch, rid, qid, "合成改目标")
        assert (await _claim(pool, st.sealer))["task_id"] == amended
        assert (await _ctl(st, "amend", amended, "PRIVATE-AMEND"))["ok"]
        await nijika_bridge.complete_task(pool, st.sealer, None, {"task_id": amended, "status": "done",
              "reply": "旧目标结果", "unconsumed_steer": "PRIVATE-AMEND"})
        unrelated = await _dispatch(st, monkeypatch, other_run, other_qid, "其他对话合成任务")
        assert (await _ctl(st, "stop", unrelated))["ok"]

        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET replied_at=now()-interval '4 hours' WHERE id=ANY($1::bigint[])", [queued, part])
            await c.execute("UPDATE nijika_inbox SET replied_at=now()-interval '26 hours' WHERE id=$1", flight)
        url = f"/api/chat/side?thread={tid}&collaboration=1"
        response = await ac.get(url)
        assert response.status_code == 200, response.text
        receipts = response.json()["collaboration_receipts"]
        by_title = {r["title"]: r["outcome"] for r in receipts}
        assert by_title == {"合成排队": "not_started", "合成部分完成": "partial", "合成改目标": "previous_goal"}
        assert all(x not in str(receipts) for x in ("PRIVATE-SUMMARY", "PRIVATE-AMEND", "/tmp/private.txt", "missing", "internal-name"))
        partial = next(r for r in receipts if r["outcome"] == "partial")
        assert partial["files"] == [{"file_id": "receipt-fixture", "name": "合成产物.txt"}]
        assert (await ac.get("/api/chat/files/receipt-fixture")).content == raw
        # The ordinary side panel is not changed, and doesn't receive the extra receipt data.
        assert "collaboration_receipts" not in (await ac.get(f"/api/chat/side?thread={tid}")).json()
        assert "collaboration_receipts" not in (await ac.get("/api/chat/side?collaboration=1")).json()
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET replied_at=now() WHERE id=$1", flight)
        new_receipts = (await ac.get(url)).json()["collaboration_receipts"]
        assert any(r["outcome"] == "started" for r in new_receipts)
        fake = use_fake_brain(monkeypatch)
        await turn(ac, fake, tid, "今天的风真舒服。", "嗯，听着就让人放松。")
        assert (await ac.get(url)).json()["collaboration_receipts"] == new_receipts
        assert gateway.calls == []  # No actual model call, including for the ordinary chat fixture.


@pytest.mark.asyncio(loop_scope="session")
async def test_completed_chat_artifact_reopens_from_original_after_recent_receipts_roll_off(pool, chat_clean, settings, monkeypatch):
    import httpx
    from test_oauth import _owner_session
    from test_plain_chat import read, say, started, use_fake_brain

    async def no_push(*args, **kwargs):
        pass

    monkeypatch.setattr(nijika_bridge, "_push_told", no_push)
    async with running(settings, monkeypatch, Gateway(), owner=False) as a:
        st = http_core.state
        first_session = await _owner_session(pool, settings)
        second_session = await _owner_session(pool, settings)
        assert first_session != second_session
        a.cookies.set("hk_session", first_session)

        async def origin(tid, question):
            async with pool.acquire() as c:
                mid = await c.fetchval(
                    """INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
                       VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done') RETURNING id""",
                    tid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": question}]))
                rid = await c.fetchval(
                    "INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id) VALUES ('ask','owner','hermes-nijika',$1,'running',$2,$3) RETURNING id",
                    st.sealer.seal(question), tid, mid)
                await c.execute(
                    "INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id) VALUES ($1,$2,'assistant','nijika',$3,'done',$4)",
                    tid, mid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": "在后台查。"}]), rid)
                qid = await c.fetchval(
                    "INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id,payload) VALUES ('owner','user_chat','claimed',$1,$2::jsonb) RETURNING id",
                    rid, {"context": {"chat_thread_id": tid, "actor": "owner:test", "wake": {"trusted_input": True}}})
            return mid, rid, qid

        from hakoniwa import atelier
        from test_space_wallpaper import _image
        png = _image("PNG", (3, 15, 87))
        async with pool.acquire() as c:
            source = await atelier.create_work(c, st.sealer, title="同名曲绘", actor="song_art")
            async def same_image():
                return await atelier.store_image(c, png, actor="song_art", role="result", version_id=source["version_id"],
                                                 sealer=st.sealer, blob_dir=st.settings.blob_dir)
            art, twin = await same_image(), await same_image()
        assert art["id"] != twin["id"]

        async def delivery(tid, question, fid, raw, *, revise=False, extra=""):
            mid, rid, qid = await origin(tid, question)
            bid = await _dispatch(st, monkeypatch, rid, qid, "同名研究")
            assert (await _claim(pool, st.sealer))["task_id"] == bid
            await nijika_bridge.apply_progress(pool, None, {"task_id": bid, "tool_done": {"id": "artifact-1", "tool": "write_file"}})
            if revise:
                assert (await _ctl(st, "amend", bid, "只核新案"))["ok"]
            # 新话题已经出现，使真实回传必须指向原消息而不是当前这句。
            await origin(tid, "另一句合成话题")
            async with pool.acquire() as c:
                await c.execute(
                    "INSERT INTO chat_files(id,name,mime,size,data,origin) VALUES($1,$2,'text/plain',$3,$4,'bridge_upload')",
                    fid, st.sealer.seal("同名研究.txt"), len(raw), st.sealer.seal_bytes(raw))
            await nijika_bridge.complete_task(pool, st.sealer, None, {
                "task_id": bid, "status": "done", "reply": f"这里是结果：[打开同名研究](/api/chat/files/{fid}){extra}",
                **({"unconsumed_steer": "只核新案"} if revise else {}),
            })
            return mid, bid

        first = (await a.post("/api/chat/threads", json={}, headers={"Origin": st.settings.origin})).json()["thread"]["id"]
        second = (await a.post("/api/chat/threads", json={}, headers={"Origin": st.settings.origin})).json()["thread"]["id"]
        old_bytes, recent_bytes, other_bytes = b"old original", b"crowded original", b"same title, other thread"
        old_mid, old_task = await delivery(first, "原委托甲：晚到", "age-fixture-file", old_bytes, revise=True)
        crowded_mid, crowded_task = await delivery(first, "原委托乙：被挤走", "crowd-fixture-file", recent_bytes,
                                                   extra=f"\n[打开同名曲绘]({art['url']})")
        other_mid, other_task = await delivery(second, "另一对话的同名委托", "other-fixture-file", other_bytes,
                                              extra=f"\n[打开同名曲绘]({twin['url']})")
        _, stop_rid, stop_qid = await origin(first, "合成委托丙：撤回")
        stopped = await _dispatch(st, monkeypatch, stop_rid, stop_qid, "只用虚构丙")
        assert (await _ctl(st, "stop", stopped))["ok"]
        assert (await a.get("/api/chat/files/age-fixture-file")).content == old_bytes
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET replied_at=now()-interval '27 hours' WHERE id=$1", old_task)
            await c.execute("UPDATE nijika_inbox SET replied_at=now()-interval '5 hours' WHERE id=$1", crowded_task)
        for i in range(9):
            _mid, rid, qid = await origin(first, f"更新的合成工作{i}")
            fill = await _dispatch(st, monkeypatch, rid, qid, f"更新的合成工作{i}")
            assert (await _claim(pool, st.sealer))["task_id"] == fill
            await nijika_bridge.apply_progress(pool, None, {"task_id": fill, "tool_done": {"id": "synthetic-1", "tool": "write_file"}})
            await nijika_bridge.complete_task(pool, st.sealer, None, {"task_id": fill, "status": "done", "reply": "合成工作结束。"})

        # Keep a historically stored contradictory receipt to prove fix-on-read.
        async with pool.acquire() as c:
            await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{control,receipt,meaning}',to_jsonb($2::text))
                               WHERE id=$1""", old_task, "已完成，如实报告结果")
        gateway = use_fake_brain(monkeypatch)
        async with httpx.AsyncClient(transport=a._transport, base_url=str(a.base_url), cookies={"hk_session": second_session},
                                    headers={"User-Agent": "isolated-second-device", "Origin": st.settings.origin}) as b:
            fresh = (await b.get(f"/api/chat/side?thread={first}&collaboration=1")).json()["collaboration_receipts"]
            ids = {r["id"] for r in fresh}
            assert len(ids) == 8
            assert not ids.intersection({f"receipt:{i}" for i in (old_task, crowded_task, other_task)})
            # 第二登录没有旧缓存；直接从原对话分两页读旧消息。
            original, before = [], None
            for _ in range(8):
                opts = {"limit": 12, **({"before_id": before} if before else {})}
                window = (await b.get(f"/api/chat/threads/{first}", params=opts)).json()
                original += window["messages"]
                if not window["has_more"]:
                    break
                before = window["earliest_id"]

            for mid, fid, raw, stale in ((old_mid, "age-fixture-file", old_bytes, True), (crowded_mid, "crowd-fixture-file", recent_bytes, False)):
                assert any(m["role"] == "user" and m["id"] == mid for m in original)
                replies = [m for m in original if any(p.get("type") == "reply_to" and p.get("message_id") == mid for p in m["parts"])]
                expected_path = f"/api/chat/files/{fid}"
                matching = [p["text"] for m in replies for p in m["parts"] if p.get("type") == "text" and expected_path in p.get("text", "")]
                assert len(matching) == 1 and "other-fixture-file" not in matching[0]
                assert ("改目标之前" in matching[0]) == stale
                file = await b.get(expected_path)
                assert file.status_code == 200 and file.content == raw

            # A real front-chat request on the second login. The fake executor stops
            # at the tool boundary; no claim is made about a live model's selection.
            async with pool.acquire() as c:
                head = await c.fetchval("SELECT max(id) FROM chat_messages WHERE thread_id=$1", first)
            task = say(b, first, "之前委托甲那件事，后来有什么结果？", parent=head)
            try:
                front = (await started(gateway, 1))["run"]
            except AssertionError:
                if task.done():
                    response = task.result()
                    pytest.fail(f"synthetic second chat request did not start: {response.status_code} {response.text[:500]}")
                raise
            async with pool.acquire() as c:
                mid = await c.fetchval("SELECT parent_id FROM chat_messages WHERE run_id=$1 AND role='assistant'", front)
                # Mirror the real bridge runner's binding; FakeBrain intentionally only stores a synthetic snapshot.
                await c.execute("UPDATE butler_runs SET origin_thread_id=$2,origin_message_id=$3,status='running' WHERE id=$1", front, first, mid)
                qid = await c.fetchval("""INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id,payload)
                                        VALUES('owner','user_chat','claimed',$1,$2) RETURNING id""",
                                       front, {"context": {"actor": "owner:synthetic", "wake": {"trusted_input": True}}})
            monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"run_id": front, "task_id": qid, "lane": "chat"})

            async def recall(**kw):
                return await bg_control_tool.control_op(st, HER, op="status", task_id=kw.pop("task_id", 0), **kw)

            async with pool.acquire() as c:
                snapshot = await c.fetch("SELECT id,bridge_status,payload,reply FROM nijika_inbox ORDER BY id")
                unread = await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", first)
            prior = await recall(query="原委托甲")
            assert prior["match"] == "unique" and prior["origin"]["origin_message_id"] == old_mid, prior
            assert prior["receipt"]["state"] == "completed" and prior["receipt"]["outcome"] == "previous_goal"
            assert prior["receipt"]["latest_goal"] == "not_met_by_this_run" and "不能算" in prior["receipt"]["meaning"]
            assert prior["receipt"]["unconsumed_amend"] == "只核新案"
            assert (await recall(query="只核新案"))["task_id"] == old_task
            assert "改目标之前" in prior["summary"] and "age-fixture-file" not in prior["summary"]
            assert prior["artifacts"] == [{"name": "同名研究.txt", "url": "/api/chat/files/age-fixture-file"}]
            assert (await b.get(prior["artifacts"][0]["url"])).content == old_bytes
            crowded = await recall(origin_message_id=crowded_mid)
            assert crowded["match"] == "unique" and crowded["receipt"]["latest_goal"] == "unverified"
            assert {f["url"] for f in crowded["artifacts"]} == {"/api/chat/files/crowd-fixture-file", art["url"]}
            assert art["url"] not in crowded["summary"]
            assert (await b.get(art["url"])).content == png
            stopped_out = await recall(query="合成委托丙")
            assert stopped_out["task_id"] == stopped and stopped_out["receipt"]["state"] == "not_started"
            forks = await recall(query="同名研究")
            assert forks["match"] == "ambiguous"
            assert {x["origin_message_id"] for x in forks["choices"]} == {old_mid, crowded_mid}
            assert len({x["commission"] for x in forks["choices"]}) == 2
            assert (await recall())["match"] == "ambiguous"
            assert (await recall(origin_message_id=other_mid))["match"] == "not_found"
            assert (await recall(task_id=other_task))["match"] == "not_found"
            assert (await recall(query="跟委托毫无关系的风和树"))["match"] == "not_found"
            async with pool.acquire() as c:
                assert await c.fetch("SELECT id,bridge_status,payload,reply FROM nijika_inbox ORDER BY id") == snapshot
                assert await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", first) == unread
                await c.execute("DELETE FROM chat_files WHERE id='age-fixture-file'")
                await c.execute("UPDATE atelier_images SET blob_key=NULL, image=NULL WHERE id=$1", art["id"])
            for phase in ("bytes_missing", "row_missing"):
                if phase == "row_missing":
                    async with pool.acquire() as c:
                        await c.execute("DELETE FROM atelier_images WHERE id=$1", art["id"])
                assert (await b.get(art["url"])).status_code == 404
                assert (await b.get(twin["url"])).content == png
                lost = await recall(origin_message_id=crowded_mid)
                assert [f["url"] for f in lost["artifacts"]] == ["/api/chat/files/crowd-fixture-file"]
                assert lost["unavailable_artifacts"] == 1 and art["url"] not in lost["summary"]
            expired = await recall(origin_message_id=old_mid)
            assert expired["artifacts"] == [] and expired["unavailable_artifacts"] == 1
            assert (await b.get("/api/chat/files/age-fixture-file")).status_code == 404
            async with pool.acquire() as c:
                await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,trusted_input}','false') WHERE id=$1", qid)
            assert (await recall(origin_message_id=old_mid))["ok"] is False
            gateway.finish(front, answer="这是合成测试，不计真实模型答复。")
            await read(task)
            # Ordinary conversation does not itself call the recall tool or dispatch.
            from test_plain_chat import turn
            async with pool.acquire() as c:
                task_count = await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind <> 'user_chat'")
                head = await c.fetchval("SELECT max(id) FROM chat_messages WHERE thread_id=$1", first)
            await turn(b, gateway, first, "今天的风很好。", "嗯。", parent=head)
            async with pool.acquire() as c:
                assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind <> 'user_chat'") == task_count

            # 撤回的是第二个独立会话；新的网络请求不能再读聊天、回执与文件。
            await st.passkeys.logout(second_session)
            assert (await b.get(f"/api/chat/threads/{first}")).status_code == 401
            assert (await b.get(f"/api/chat/side?thread={first}&collaboration=1")).status_code == 401
            assert (await b.get("/api/chat/files/crowd-fixture-file")).status_code == 401
            assert (await a.get("/api/chat/files/crowd-fixture-file")).content == recent_bytes


@pytest.mark.asyncio(loop_scope="session")
async def test_status_without_stored_receipt_uses_the_execution_timestamp(pool, chat_clean, settings, monkeypatch):
    """An unstructured executor result must not be stamped as a newly created receipt on every read."""
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state
        async with pool.acquire() as c:
            _, rid, qid = await _owner_turn(c, st.sealer)
        bid = await _dispatch(st, monkeypatch, rid, qid, "只用合成资料写一句")
        assert (await _claim(pool, st.sealer))["task_id"] == bid
        await nijika_bridge.complete_task(pool, st.sealer, None, {
            "task_id": bid, "status": "done", "reply": "只有执行器的合成摘要，没有结构化验收。",
        })
        async with pool.acquire() as c:
            row = await c.fetchrow(
                """UPDATE nijika_inbox SET replied_at='2026-12-01T10:32:00Z'::timestamptz
                   WHERE id=$1 RETURNING payload #> '{control,receipt}' AS receipt,replied_at""", bid)
            assert row["receipt"] is None
        first = await _direct_status(st, monkeypatch, bid)
        second = await _direct_status(st, monkeypatch, bid)
        assert first["receipt"]["finished_at"] == row["replied_at"].isoformat(timespec="seconds")
        assert first == second
        assert first["receipt"]["latest_goal"] == "unverified"
        assert first["receipt_stored"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_background_legacy_guessed_origin_is_not_recalled_as_the_later_message(pool, chat_clean, settings, monkeypatch):
    from hakoniwa import bg_recall

    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state
        async with pool.acquire() as c:
            tid, rid, qid = await _owner_turn(c, st.sealer)
            async def user(text):
                return await c.fetchval(
                    "INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES($1,'user','user',$2,'done') RETURNING id",
                    tid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": text}]))
            original = await user("真正的合成原委托")
            await c.execute("UPDATE chat_messages SET parent_id=$2 WHERE run_id=$1 AND role='assistant'", rid, original)
            later = await user("不相干的后来聊天")
        bid = await _dispatch(st, monkeypatch, rid, qid, "旧版缺锚工作")
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT origin_message_id FROM nijika_inbox WHERE id=$1", bid) == later
            out = await bg_recall.read(c, st.sealer, thread_id=tid, current_message_id=0, origin_message_id=later)
            assert out["match"] == "not_found", out
            recovered = await bg_recall.read(c, st.sealer, thread_id=tid, current_message_id=0, origin_message_id=original)
            assert recovered["match"] == "unique" and recovered["task_id"] == bid


@pytest.mark.asyncio(loop_scope="session")
async def test_same_background_request_has_one_accepted_task_under_parallel_calls(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state
        async with pool.acquire() as c:
            tid, rid, qid = await _owner_turn(c, st.sealer)
        entered, release, competing_insert = asyncio.Event(), asyncio.Event(), asyncio.Event()
        enqueue = nijika_bridge.enqueue_task

        async def before_enqueue(*args, **kwargs):
            if '另查 C' in kwargs['prompt']:
                return await enqueue(*args, **kwargs)
            if entered.is_set():
                competing_insert.set()  # In the old version the second SELECT already missed the row.
            else:
                entered.set()
                await release.wait()
            return await enqueue(*args, **kwargs)

        monkeypatch.setattr(nijika_bridge, "enqueue_task", before_enqueue)
        a = asyncio.create_task(_dispatch(st, monkeypatch, rid, qid, "比较  A 与 B"))
        await asyncio.wait_for(entered.wait(), 4)
        b = asyncio.create_task(_dispatch(st, monkeypatch, rid, qid, "比较 A 与 B"))
        try:
            async with asyncio.timeout(4):
                async with pool.acquire() as c:
                    while not competing_insert.is_set():
                        if await c.fetchval("""SELECT EXISTS(
                              SELECT 1 FROM pg_stat_activity WHERE pid<>pg_backend_pid()
                              AND datname=current_database() AND wait_event='advisory'
                              AND query LIKE 'SELECT pg_advisory_xact_lock(%')"""):
                            break
                        await asyncio.sleep(.01)
                # Another request on the same turn must not queue behind this lock.
                other = await _dispatch(st, monkeypatch, rid, qid, "另查 C")
        finally:
            release.set()
        first, second = await asyncio.gather(a, b)
        async with pool.acquire() as c:
            assert first == second
            assert other != first
            assert await c.fetchval(
                "SELECT count(*) FROM nijika_inbox WHERE sender='subconscious' AND origin_thread_id=$1", tid) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_stop_followed_by_done_cannot_order_physical_completion(pool, chat_clean, settings, monkeypatch):
    """We know when the report arrived, not when the worker actually finished."""
    from test_workshop_origin_recall import _owner

    async with running(settings, monkeypatch, Gateway()) as ac:
        st = http_core.state
        async with pool.acquire() as conn:
            tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            mid, run, turn = await _owner(conn, st, tid, "核对蓝图尺寸")
        bid = await _dispatch(st, monkeypatch, run, turn, "蓝图尺寸")
        assert (await _claim(pool, st.sealer))["task_id"] == bid
        assert (await _ctl(st, "stop", bid))["state"] == "stopping"
        await nijika_bridge.complete_task(pool, st.sealer, None, {"task_id": bid, "status": "done", "reply": "尺寸已核对。"})
        progress = (await ac.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()
        side = (await ac.get(f"/api/chat/side?thread={tid}&collaboration=1")).json()
        receipt, = side["collaboration_receipts"]
        assert receipt["outcome"] == "completed_before_stop"
        assert "没能停下" in progress["line"] and "成果待核实" in progress["line"]
        assert "叫停之前" not in progress["line"]
