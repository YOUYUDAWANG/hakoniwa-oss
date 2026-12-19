from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from hakoniwa import nijika_bridge as bridge, t3_chat_bridge as receipts, t3_workspace, workshop_state
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_idle_patrol_distinguishes_claim_failure_unknown_and_cancellation(pool, clean, settings, monkeypatch):
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        async def source(status, timing=None):
            tid = await bridge.enqueue_task(conn, seal, task_kind="agent_note", job="subconscious",
                sender="subconscious", prompt="隔离中的既有委托", context={"observe_start": True})
            await conn.execute("""UPDATE nijika_inbox SET created_at=now()-interval '2 hours',
                updated_at=now()-interval '1 hour', bridge_status=$2, timing=$3 WHERE id=$1""", tid, status, timing or {})
            return tid
        now = datetime.now(timezone.utc)
        accepted = await source("claimed", {"execution_started_at": now.isoformat()})  # 旧草稿的就绪标志
        failed = await source("error")
        stalled = await source("claimed", {"first_progress_ms": 60000, "last_heartbeat_at": now.isoformat()})
        unknown = await source("claimed", {"first_progress_ms": 60000})
        transferred = await source("cancelled")
    # No new chat round. Reinstantiating state between ticks emulates a service restart.
    for _ in range(2):
        await t3_workspace.sync_once(SimpleNamespace(pool=pool, sealer=seal))
    async with pool.acquire() as conn:
        notes = await conn.fetch("SELECT * FROM nijika_inbox WHERE job='start_receipt' ORDER BY id")
        def ctx(r):
            return bridge._json_dict(r["payload"])["context"]
        assert {ctx(r)["origin_task_id"]:ctx(r)["condition"] for r in notes} == {
            accepted:"not_started", failed:"failed", stalled:"stalled", unknown:"unknown"}
        assert len(notes) == 4 and all(ctx(r)["origin_task_id"] != transferred for r in notes)
        await conn.execute("UPDATE nijika_inbox SET bridge_status='cancelled' WHERE id=$1", accepted)
        late = next(r for r in notes if ctx(r)["origin_task_id"] == accepted)
        assert (await receipts.prepare_t3_watch_claim(conn, seal, late, ctx(late)))["action"] == "skip"


@pytest.mark.asyncio(loop_scope="session")
async def test_native_start_id_is_reserved_once_and_unconfirmed_receipt_is_never_redispatched(pool, clean, settings):
    import asyncio
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal)
    async with pool.acquire() as conn:
        tid = await bridge.enqueue_task(conn, seal, task_kind="user_chat", prompt="启动工程")
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", tid)
    async def reserve():
        return await receipts.reserve_start_receipt(st, tid, "native-message", "test", "test-project", "test-title")
    res = await asyncio.gather(reserve(), reserve())
    assert res.count(None) == 1 and next(r for r in res if r)["uncertain_delivery"]
    await receipts.record_start_receipt(st, tid, "native-message", {"environment":"env", "thread_id":"thread"})
    assert (await reserve()) == {"ok":True,"deduplicated":True,"thread_id":"thread","environment_id":"env"}
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == 1
    await pool.execute("UPDATE nijika_inbox SET bridge_status='cancelled' WHERE id=$1", tid)
    assert not await receipts.register_start_watch(st, tid, "native-message", env_id="env", thread_id="thread")
    async with pool.acquire() as conn:
        assert "env:thread" not in await workshop_state._load_nijika_watches(conn)


def test_repeated_multiline_steer_preserves_order_and_count():
    from hakoniwa import plain_chat
    heard = "第一行\n\n重复"
    unread = "重复\n重复"
    assert bridge._subtract_steer_lines(heard+"\n"+unread, heard) == unread
    assert bridge._subtract_steer_lines(unread, unread) == ""
    assert plain_chat._steer_parts(["重复", "重复"], "重复") == [
        {"type":"steer", "text":"重复"}, {"type":"steer", "text":"重复", "missed": True}]


@pytest.mark.asyncio(loop_scope="session")
async def test_late_native_receipt_joins_original_watch_only_until_transfer(pool, clean, settings, monkeypatch):
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal)
    monkeypatch.setattr(workshop_state, "_ENV_HEALTH", {"device":{"reachable":True}})
    async with pool.acquire() as conn:
        tid = await bridge.enqueue_task(conn, seal, task_kind="user_chat", prompt="原单")
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", tid)
    await receipts.reserve_start_receipt(st, tid, "msg", "device", "proj", "title", watch={"tell_thread":42})
    await receipts.record_start_receipt(st, tid, "msg", {"requested":(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()})
    async def reconcile(*args):
        return {"environment_id":"device","thread_id":"thread"}
    await pool.execute("INSERT INTO t3_threads(environment_id,thread_id,status) VALUES('device','thread','queued')")
    assert await receipts.inspect_start_receipts(st, reconcile_start=reconcile) == 1
    assert await receipts.inspect_start_receipts(st, reconcile_start=reconcile) == 0
    async with pool.acquire() as conn:
        assert (await workshop_state._load_nijika_watches(conn))["device:thread"]["tell_thread"] == 42
        note = await conn.fetchrow("SELECT * FROM nijika_inbox WHERE job='start_receipt'")
        ctx = bridge._json_dict(note["payload"])["context"]
        assert ctx["condition"] == "not_started"
        await conn.execute("UPDATE t3_threads SET latest_run_id='real-run'")
        assert (await receipts.prepare_t3_watch_claim(conn, seal, note, ctx))["action"] == "skip"
    await workshop_state.unregister_nijika_watch(st, env_id="device", thread_id="thread")
    assert await receipts.inspect_start_receipts(st, reconcile_start=reconcile) == 0
    async with pool.acquire() as conn:
        assert "device:thread" not in await workshop_state._load_nijika_watches(conn)
        state = bridge._json_dict(await conn.fetchval("SELECT timing FROM nijika_inbox WHERE id=$1", tid))
        assert state["t3_starts"]["msg"]["outcome"] == "cancelled"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("silent", [False, True])
async def test_patrol_claim_queries_workshop_and_delivers_only_to_origin(pool, clean, settings, monkeypatch, silent):
    from hakoniwa import mcp_tools
    from hakoniwa.auth import Principal
    from starlette.requests import Request
    from mcp.server.mcpserver.exceptions import ToolError
    seal = Sealer(settings.seal_key.get_secret_value())
    brain = SimpleNamespace(settings=settings, live_runs={}, env=lambda: SimpleNamespace(
        sealer=seal, today=datetime.now(timezone.utc).date(), nenrin=None))
    st = SimpleNamespace(pool=pool, sealer=seal, settings=settings, brain=brain, nenrin=None)
    monkeypatch.setattr(mcp_tools, "_state", st)
    async with pool.acquire() as conn:
        tid = await conn.fetchval("INSERT INTO chat_threads(title) VALUES ('巡检回执') RETURNING id")
        original = await bridge.enqueue_task(conn, seal, sender="subconscious", job="subconscious", task_kind="agent_note",
            prompt="用户委托的资料", context={"observe_start":True, "tell":True, "tell_thread":tid})
        await conn.execute("UPDATE nijika_inbox SET bridge_status='error' WHERE id=$1", original)
        await conn.execute("INSERT INTO t3_threads(environment_id,thread_id,status) VALUES('test','projected-evidence','failed')")
    assert await receipts.inspect_start_receipts(st) == 1
    task = (await bridge.poll_and_claim(pool, seal, host="isolated", lane="bg", wait_sec=0))["task"]
    assert task["job"] == "start_receipt" and task["context"]["wake"]["trusted_input"] is False
    assert "用户委托的资料" in task["prompt"] and task["persist_history"]
    sr = task["task_id"]
    request = Request({"type":"http", "headers":[(b"x-hakoniwa-bridge-task", str(sr).encode()),(b"x-hakoniwa-bridge-lane",b"bg")]})
    request.state.principal = Principal("key","test-bridge",frozenset({"nijika","read","write","sealed"}))
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=request))
    token = bridge.set_mcp_turn_meta(None)
    try:
        result = await mcp_tools.hakoniwa_nijika_t3(op="overview", ctx=ctx)
        assert result["ok"] and "projected-evidence" in str(result)
        with pytest.raises(ToolError, match="403"):
            await mcp_tools.hakoniwa_nijika_t3(op="routing", ctx=ctx)
        with pytest.raises(ToolError, match="403"):
            await mcp_tools.hakoniwa_nijika_t3(op="start", ctx=ctx)
        with pytest.raises(ToolError, match="403"):
            await mcp_tools.hakoniwa_person_dossier(person="巡检无权查私人档案",ctx=ctx)
        async with pool.acquire() as conn:
            for task_id, lane in ((None, "bg"), (sr, "chat")):
                # A legacy no-ID lookup may narrow access, but cannot borrow another task's grant.
                tok = bridge.set_mcp_turn_meta({"lane": lane})
                try:
                    origin = await bridge.active_turn_context(conn, seal, explicit_task_id=task_id, lane=lane)
                    assert origin.get("caller_scopes") == frozenset() and "patrol_target" not in origin
                finally:
                    bridge.reset_mcp_turn_meta(tok)
        reply = "（不打扰）" if silent else "工坊里这项执行失败，原任务仍在。"
        await bridge.complete_task(pool, seal, brain, {"task_id":sr,"status":"done","reply":reply})
    finally:
        bridge.reset_mcp_turn_meta(token)
    assert await pool.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id=$1",tid) == int(not silent)
    assert await receipts.inspect_start_receipts(st) == 0


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("job", ["start_receipt", "t3_watch_update", "t3_watch_stall"])
async def test_patrol_reads_its_bound_compound_reference_without_guessing_environment(pool, clean, settings, monkeypatch, job):
    from hakoniwa import mcp_tools
    from hakoniwa.auth import Principal
    from starlette.requests import Request
    from mcp.server.mcpserver.exceptions import ToolError
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool,sealer=seal)
    monkeypatch.setattr(mcp_tools,"_state",st)
    async with pool.acquire() as c:
        task = await bridge.enqueue_task(c,seal,sender="t3_workshop",job=job,task_kind="agent_note",
            prompt="隔离回执",context={"environment_id":"macbook","thread_id":"mcp:launch:123","wake":{"trusted_input":False}})
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1",task)
    request = Request({"type":"http","headers":[(b"x-hakoniwa-bridge-task",str(task).encode()),(b"x-hakoniwa-bridge-lane",b"bg")]})
    request.state.principal=Principal("key","test-bridge",frozenset({"nijika","sealed"}))
    ctx=SimpleNamespace(request_context=SimpleNamespace(request=request))
    async def read(st, who, **kwargs):
        assert who.can("sealed")
        return {"ok":True,"target":[kwargs["environment"],kwargs["thread_id"]]}
    monkeypatch.setattr(t3_workspace,"nijika_t3_op",read)
    for env in ("","macbook"):
        result=await mcp_tools.hakoniwa_nijika_t3(ctx=ctx,op="read",thread_id="macbook:mcp:launch:123",environment=env)
        assert result["target"] == ["macbook","mcp:launch:123"]
    with pytest.raises(ToolError,match="403"):
        await mcp_tools.hakoniwa_nijika_t3(ctx=ctx,op="read",thread_id="macbook:mcp:launch:123",environment="another")
    # 总览授权不能借 op=status 加 thread_id 扩成精确查询，已绑定的复合引用也不行。
    for env in ("", "macbook", "another"):
        with pytest.raises(ToolError, match="403"):
            await mcp_tools.hakoniwa_nijika_t3(
                ctx=ctx, op="status", thread_id="macbook:mcp:launch:123", environment=env,
            )
    with pytest.raises(ToolError, match="403"):
        await mcp_tools.hakoniwa_nijika_t3(ctx=ctx, op="status", thread_id="other:mcp:launch:9", environment="macbook")
    if job == "start_receipt":
        bare = await mcp_tools.hakoniwa_nijika_t3(ctx=ctx, op="status")
        assert bare["target"] == ["", ""]
    else:
        with pytest.raises(ToolError, match="403"):
            await mcp_tools.hakoniwa_nijika_t3(ctx=ctx, op="status")
        for op in ("overview", "start", "send", "interrupt"):
            with pytest.raises(ToolError, match="403"):
                await mcp_tools.hakoniwa_nijika_t3(ctx=ctx, op=op, thread_id="macbook:mcp:launch:123")


@pytest.mark.asyncio(loop_scope="session")
async def test_kettu_started_session_is_observed_without_legacy_t3_threads_row(pool, clean, settings, monkeypatch):
    from hakoniwa import bridge_lease, workshop_kettu

    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal)
    async with pool.acquire() as conn:
        tid = await bridge.enqueue_task(conn, seal, task_kind="user_chat",
            prompt="帮我研究一下 Shopify\n\n【主对话】这是你和他的长期主对话「小夏」，自然回应即可。")
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", tid)
    await receipts.reserve_start_receipt(st, tid, "kettu-req", workshop_kettu.ENV_ID, "箱庭", "Shopify 预检", watch={"tell_thread": 64, "origin": "chat"})
    await receipts.record_start_receipt(st, tid, "kettu-req", {
        "environment": workshop_kettu.ENV_ID,
        "thread_id": "426d033f-8590-47f5-b260-58b1eb9b65bb",
        "outcome": "started",
        "requested": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
    })
    await receipts.register_start_watch(st, tid, "kettu-req", env_id=workshop_kettu.ENV_ID,
        thread_id="426d033f-8590-47f5-b260-58b1eb9b65bb", project="箱庭", title="Shopify 预检", tell_thread=64, origin="chat")
    monkeypatch.setattr(workshop_kettu, "is_online", lambda *a, **kw: True)
    monkeypatch.setattr(workshop_kettu, "get_snapshot", lambda: {
        "online": True,
        "threads": [{"thread_id": "426d033f-8590-47f5-b260-58b1eb9b65bb", "status": "running", "archived": False, "settled": False}],
    })
    # t3_threads has zero rows for kettu-studio, yet Kettu patrol must observe it cleanly with 0 false start_receipts.
    assert await receipts.inspect_start_receipts(st) == 0
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='start_receipt'") == 0
        state = bridge._json_dict(await conn.fetchval("SELECT timing FROM nijika_inbox WHERE id=$1", tid))
        assert state["t3_starts"]["kettu-req"]["observed"] is True

    # Prompt formatting must strip chat routing suffix and explicitly mark patrol as non-user message.
    p = bridge_lease.format_start_receipt_prompt(
        task_id=tid, condition_text="执行已失败", env=workshop_kettu.ENV_ID, thread="t1",
        project="箱庭", title="Shopify", raw_content="哦 还有人要让我去研究shopify\n\n【主对话】这是你和他的长期主对话「小夏」",
    )
    assert "【系统后台巡检 · 非用户新消息】" in p
    assert "【主对话】" not in p
    assert "研究shopify" in p

