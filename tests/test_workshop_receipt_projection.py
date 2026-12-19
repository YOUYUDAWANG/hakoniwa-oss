"""Only private synthetic database fixtures and bridge message codecs. Never call a worker."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_bridge_runtime, chat_workshop_steps, nijika_bridge, plain_chat, t3_chat_bridge
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


def _run(rid, ok=True, op="start"):
    calls = [{"tool": "mcp__alife__hakoniwa_nijika_t3", "args": {"op": op}, "ok": ok,
              "summary": "完成" if ok else "未启动"} for _ in range(2)]
    calls.append({"tool": "web_search", "ok": True})
    raw = nijika_bridge._build_bridge_transcript("【验收】新建合成封面", "核对过了。", calls, [])
    return dict(id=rid, status="done", answer="核对过了。", tool_log=chat_bridge_runtime.extract_tool_log(raw))


def test_message_response_is_not_successful_workshop_execution():
    run = _run(7, False)
    status, error, parts = plain_chat.nijika_final(run)
    assert (status, error) == ("done", "")
    assert parts[0]["label"] == parts[0]["workshop_receipt"] == "工坊有 2 步没办成"
    assert not parts[0]["ok"] and [s["ok"] for s in parts[0]["steps"]] == [False, False, True]
    assert parts[1:] == [{"type": "text", "text": "核对过了。"}]
    assert "再说" not in plain_chat.nijika_final({**run, "status": "failed"})[1]
    assert "再问" not in plain_chat.nijika_final({**run, "answer": ""})[1]
    assert plain_chat.nijika_final({**run, "status": "cancelled"})[:2] == ("stopped", "")


@pytest.mark.asyncio(loop_scope="session")
async def test_collapse_only_native_launches_from_original_owner_turn(pool, clean, settings):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, task = await _owner(c, st, tid, "【验收】新建合成封面")
        second, other, _ = await _owner(c, st, tid, "【验收】新建合成封面")
    run = _run(rid)

    async def read():
        enriched = await chat_workshop_steps.for_turn(pool, st.sealer, tid, mid, run)
        return plain_chat.nijika_final(enriched)[2]

    async def reserve(key, target=tid):
        return await t3_chat_bridge.reserve_start_receipt(
            st, task, key, "synth", "项目", "同名封面", watch={"origin": "chat", "tell_thread": target})

    async def update(key, **fields):
        await t3_chat_bridge.record_start_receipt(st, task, key, fields)

    assert await reserve("first") is None
    assert (await read())[0]["label"] == "工坊有 1 次启动待核实"
    await update("first", outcome="failed")
    assert (await reserve("first"))["deduplicated"]
    await reserve("foreign", tid + 1)
    await update("foreign", outcome="failed")
    parts = await read()
    assert parts[0]["label"] == "工坊启动失败 1 次" and not parts[0]["ok"]
    assert parts[1:] == [{"type": "text", "text": run["answer"]}]
    assert "workshop_launches" not in run  # no mutation / cross-turn cache
    for t, m, r in ((tid + 1, mid, rid), (tid, second, rid), (tid, mid, other)):
        assert "workshop_launches" not in await chat_workshop_steps.for_turn(pool, st.sealer, t, m, _run(r))
    await reserve("second")
    await update("second", outcome="failed")
    assert (await read())[0]["label"] == "工坊启动失败 2 次"
    await update("second", thread_id="new-thread")
    assert (await read())[0]["label"] == "工坊启动失败 1 次 · 工坊已建 1 个会话"
    await update("first", outcome="cancelled")
    assert (await read())[0]["label"] == "工坊已建 1 个会话"
    assert (await read())[0]["ok"]
    await reserve("third")
    await update("third", thread_id="other-thread")
    assert not any(p.get("page") == "workshop" for p in await read())
    await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", task)
    assert (await read())[0]["workshop_receipt"] == "工坊结果未确认"


@pytest.mark.asyncio(loop_scope="session")
async def test_plain_turn_skips_lookup_and_unavailable_receipt_never_deletes_reply():
    fake = SimpleNamespace(fetch=AsyncMock(side_effect=OSError()))
    for run in ({**_run(7), "tool_log": []}, {**_run(7), "status": "cancelled"}):
        assert await chat_workshop_steps.for_turn(fake, None, 1, 2, run) is run
    fake.fetch.assert_not_awaited()
    run = _run(7, False)
    assert await chat_workshop_steps.for_turn(fake, None, 1, 2, run) is run
    fake.fetch.assert_awaited_once()


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["failed", "unknown", "query", "mixed"])
async def test_sse_and_reopen_keep_original_message_and_exact_native_failure(pool, clean, settings, monkeypatch, case):
    from hakoniwa import server
    from test_plain_chat import Gateway, done_message, new_thread, read, running, say, started, use_fake_brain

    gw = Gateway()
    async with running(settings, monkeypatch, gw) as client:
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(client)
        text = "【验收】按刚才的卡片做合成封面"
        request = say(client, tid, text)
        origin = await started(fake, 1)
        mid, rid = origin["context"]["origin_message_id"], origin["run"]
        st = server.state
        async with st.pool.acquire() as c:
            await c.execute("UPDATE butler_runs SET origin_thread_id=$2, origin_message_id=$3 WHERE id=$1", rid, tid, mid)
            task = await nijika_bridge.enqueue_task(c, st.sealer, sender="owner", task_kind="user_chat", run_id=rid,
                prompt=text, context={"chat_thread_id": tid, "origin_message_id": mid})
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", task)
        watch = {"origin": "chat", "tell_thread": tid}
        if case in ("failed", "mixed"):
            await t3_chat_bridge.reserve_start_receipt(st, task, "one", "isolated", "项目", "封面", watch=watch)
            await t3_chat_bridge.record_start_receipt(st, task, "one", {"outcome": "failed"})
        if case == "mixed":
            await t3_chat_bridge.reserve_start_receipt(st, task, "two", "isolated", "项目", "封面", watch=watch)
            await t3_chat_bridge.record_start_receipt(st, task, "two", {"thread_id": "second"})
        await st.pool.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", task)
        fake.runs[rid]["tool_log"] = _run(rid, op="overview" if case == "query" else "start")["tool_log"]
        body = "核对过了。" if case == "query" else "去工坊看看。"
        fake.finish(rid, answer=body)
        reply = done_message(await read(request))
        assert reply["status"] == "done" and reply["parent_id"] == mid
        tools, answer, *links = reply["parts"]
        assert answer == {"type": "text", "text": body}
        if case == "query":
            assert tools["ok"] and "workshop_receipt" not in tools and not links
        elif case == "unknown":
            assert tools["workshop_receipt"] == "工坊结果未确认" and tools["ok"] is None and not links
        else:
            suffix = " · 工坊已建 1 个会话" if case == "mixed" else ""
            assert tools["workshop_receipt"] == "工坊启动失败 1 次" + suffix and tools["ok"] is False
            assert tools["steps"][-1] == {"label": "工坊启动 1 次", "ok": False}
            assert bool(links) == (case == "mixed")
            if links:
                assert len(links) == 1 and links[0]["thread_id"] == "second" and links[0]["env_id"] == "isolated"
        reopened = (await client.get(f"/api/chat/threads/{tid}")).json()["messages"]
        assert reopened[0]["parts"] == [{"type": "text", "text": text}]
        assert reopened[1]["parts"] == reply["parts"]
        assert len(fake.starts) == 1 and not gw.calls
