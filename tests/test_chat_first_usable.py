"""真实对话入口、合成桥事件；不把占位、工具名、读到一条 delta 当可用结果。"""
import asyncio

import pytest

from hakoniwa import agent_ui, chat_title, nijika_bridge, plain_chat, sanctuary, server
from test_plain_chat import Gateway, chat_clean, done_message, new_thread, newest_job, read, running, say, snapshots, until


async def _skip_title(*a, **kw):
    pass


async def _start(ac, pool, monkeypatch, text):
    brain, seal = server.state.brain, server.state.sealer
    monkeypatch.setattr(brain, "_should_title_root", lambda *a, **kw: False)
    monkeypatch.setattr(plain_chat, "_title_step", _skip_title)
    monkeypatch.setattr(chat_title, "maybe_title_after_root_done", _skip_title)
    await pool.execute("UPDATE nijika_bridge_state SET host='lab', last_seen_at=now() WHERE id=1")
    tid = await new_thread(ac)
    stream = say(ac, tid, text)
    await until(lambda: plain_chat._jobs and newest_job().run_id and snapshots(newest_job()))
    job = newest_job()
    claim = (await nijika_bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
    assert claim["run_id"] == job.run_id
    return stream, job, {"run_id": job.run_id, "task_id": claim["task_id"]}


@pytest.mark.asyncio(loop_scope="session")
async def test_committed_answer_reaches_stream_while_live_activity_lock_held(pool, chat_clean, settings, monkeypatch):
    """未分段的短聊：末次通知整理有锁竞争，已保存的原答无需等它放行或下次轮询。"""
    async with running(settings, monkeypatch, Gateway()) as ac:
        monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 30)  # 不得等下次兜底轮询才看到答案
        stream, job, keys = await _start(ac, pool, monkeypatch, "六时加二十分钟？")
        answer = "六点二十分。"
        async with pool.acquire() as c, c.transaction():
            await c.execute("SELECT pg_advisory_xact_lock(hashtext('apns.live_lanes'))")
            pid = c.get_server_pid()
            finish = asyncio.create_task(nijika_bridge.complete_task(pool, server.state.sealer,
                server.state.brain, dict(keys, reply=answer, status="done")))
            async with asyncio.timeout(2):
                while not await c.fetchval("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE NOT granted AND locktype='advisory' AND $1=ANY(pg_blocking_pids(pid)))", pid):
                    await asyncio.sleep(.005)
            assert await c.fetchval("SELECT status='done' FROM butler_runs WHERE id=$1", job.run_id)
            await asyncio.wait_for(job.settled.wait(), 3)
            assert not finish.done()
            assert await c.fetchval("SELECT status='done' FROM chat_messages WHERE id=$1", job.message_id)
            body = done_message(await read(stream))
        await finish
        assert body["parts"] == [{"type": "text", "text": answer}]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("first", ["A", "B"])
async def test_only_ready_work_opens_while_another_tool_is_running(pool, chat_clean, settings, monkeypatch, first):
    async with running(settings, monkeypatch, Gateway()) as ac:
        stream, job, keys = await _start(ac, pool, monkeypatch, "做两份读书清单")
        brain, seal = server.state.brain, server.state.sealer
        tool = "hakoniwa_nijika_sanctuary"
        other = "B" if first == "A" else "A"
        slug = f"usable-{first.lower()}"
        for cid in ("A", "B"):
            await nijika_bridge.apply_progress(pool, brain, dict(keys, phase="tool",
                tool_start={"id": cid, "tool": tool, "ui_args": {"op": "create", "slug": f"usable-{cid.lower()}"}}))
        async with pool.acquire() as c:
            await sanctuary.create_creation(c, slug=slug, kind="mini_tool", title="清单" + first,
                placement="desk", widget_type="checklist", widget_spec={"title": "读书", "items": [{"id": "read", "label": "读完"}]})
        assert not snapshots(job)[-1]["ops"]
        await nijika_bridge.apply_progress(pool, brain, dict(keys, phase="thinking", tool_done={"id": first, "tool": tool, "ok": True}))
        await until(lambda: snapshots(job)[-1]["ops"])
        first_ops = snapshots(job)[-1]["ops"]
        assert not job.terminal
        assert brain.live_runs[job.run_id]["active_tool"]["id"] == other
        opened = await ac.get("/api/sanctuary/creations/" + first_ops[0]["slug"])
        await nijika_bridge.apply_progress(pool, brain, dict(keys, phase="thinking", tool_done={"id": other, "tool": tool, "ok": False}))
        await nijika_bridge.complete_task(pool, seal, brain, dict(keys, reply="做成一份。", status="done"))
        final = done_message(await read(stream))
        assert first_ops == [{"type": "page", "slug": slug}]
        assert opened.status_code == 200 and opened.json()["title"] == "清单" + first
        assert [p for p in final["parts"] if p["type"] == "page"] == first_ops


def test_unknown_duplicate_and_missing_ids_do_not_steal_another_link():
    live = {}
    name = "hakoniwa_nijika_sanctuary"
    for cid in ("A", "B", "B"):
        agent_ui.begin_live_tool(live, {"id": cid, "ui_args": {"op": "create", "slug": cid}}, name, "创作")
    for cid in ("C", "", "B", "B"):
        assert not agent_ui.finish_live_tool(live, {"id": cid, "tool": name}).get("ui")
    assert agent_ui.finish_live_tool(live, {"id": "A", "tool": name})["ui"] == {"kind": "creation", "id": "A"}
    assert not live["active_tool"]
