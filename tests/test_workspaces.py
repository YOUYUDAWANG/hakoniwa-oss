"""One Xia, separate working contexts and concurrent background calls."""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from hakoniwa import chat_main, confirm_cards, nijika_bridge as bridge, nijika_mcp, workspaces as ws
from hakoniwa.auth import Principal
from hakoniwa.brain import schedule
from hakoniwa.seal import Sealer


def test_boundaries():
    for key, title in ws.LABELS.items():
        assert ws.domain("scheduled_job", "schedule", "routine", {}, f"【例行的事】{title}巡看") == key
    assert ws.domain("agent_note", "event_coalescer", "", {"items": [{"source": "watch"}]}) == "ops"
    assert not ws.domain("user_chat", "owner", "ask", {}, "煤炉")
    assert not ws.domain("agent_note", "buyer", "", {}, "【例行的事】煤炉")
    assert not ws.may_file("mail", "event_coalescer", "urgent", {"tell": True})
    for flag in ("owner_scheduled", "user_origin", "extra_parts", "push_public"):
        assert not ws.may_file("mercari", "schedule", "normal", {"tell": True, flag: True})


@pytest.mark.asyncio(loop_scope="session")
async def test_work_threads(pool, clean, settings, monkeypatch):
    s = Sealer(settings.seal_key.get_secret_value())
    pushes = []

    async def push(pool, sealer, brain, told, **kw):
        pushes.append(told["thread_id"])

    monkeypatch.setattr(bridge, "_push_told", push)

    async def finish(tid, reply):
        await bridge.complete_task(pool, s, None, {"task_id": tid, "status": "done", "reply": reply})

    brain = SimpleNamespace(pool=pool, sealer=s, live_runs={})

    async def routine(**ctx):
        # A real routine's own run is also recorded as its origin. This isn't an owner callback.
        task_id, _ = await schedule._enqueue_bridge_scheduled_job(
            brain,
            "routine",
            f"r3-slot-{len(brain.live_runs)}",
            "【例行的事】煤炉巡看\n准备分析",
            extra_ctx={"routine_id": 3, "tell": True, "owner_scheduled": False, **ctx},
            budgeted=False,
        )
        return task_id

    async def claim(lane):
        return await bridge.claim_task(pool, s, host="studio", lane=lane)

    async with pool.acquire() as c:
        main = await chat_main.ensure_main_thread(c, s)
        long = await bridge.enqueue_task(c, s, task_kind="hand_callback", job="dev", prompt="长任务")
        mail = await bridge.enqueue_task(
            c,
            s,
            task_kind="agent_note",
            sender="event_coalescer",
            prompt="邮件",
            context={"tell": True, "items": [{"source": "mail"}]},
        )
    task = await routine()
    jobs = await asyncio.gather(*(claim(l) for l in ("general", "notices", "business")))
    assert [j["task_id"] for j in jobs] == [long, mail, task]
    for j in jobs:
        assert not j["persist_history"]
        assert not {"pulse_header", "related_concerns", "fermi_examples", "memory_pack"}.intersection(
            j["context"]
        )
    assert ws.ALERT in jobs[2]["prompt"]
    assert await claim("business") is None
    token = bridge.set_mcp_turn_meta({"task_id": mail, "lane": "bg"})
    try:
        async with pool.acquire() as c:
            card = await confirm_cards.create(
                c,
                s,
                run_id=None,
                key="mail-note",
                mode="suggested",
                kind="提醒",
                title="拍板邮件",
                why="核实",
                action={"type": "note"},
                status="open",
            )
    finally:
        bridge.reset_mcp_turn_meta(token)
    await finish(task, "销量持平")
    assert not pushes
    token = bridge.set_mcp_turn_meta({"task_id": mail, "lane": "bg"})
    try:
        async with pool.acquire() as c:
            with pytest.raises(PermissionError):
                await ws.recent(c, s, "mercari")
    finally:
        bridge.reset_mcp_turn_meta(token)
    async with pool.acquire() as c:
        tid = await ws.thread(c, s, "mercari")
        assert tid and tid != main and await ws.for_thread(c, tid) == "mercari"
        assert not await c.fetchval("select unread_at from chat_threads where id=$1", tid)
        assert not await c.fetchval("select 1 from chat_messages where thread_id=$1", main)
        assert "拍板邮件" not in s.open(
            await c.fetchval("select parts from chat_messages where thread_id=$1", tid)
        )
        assert not (await ws.recent(c, s, "mail"))["recent"]
    state = SimpleNamespace(pool=pool, sealer=s)
    result = await nijika_mcp.nijika_context_op(
        state, Principal("owner", "owner"), sections="workspace:mercari"
    )
    assert result["recent"][0]["text"] == "销量持平"
    await finish(mail, "（不打扰）")
    assert pushes == [main]
    async with pool.acquire() as c:
        parts = json.loads(
            s.open(await c.fetchval("select parts from chat_messages where thread_id=$1", main))
        )
        assert any(p.get("type") == "items" and p["items"][0]["id"] == card for p in parts)
    await finish(long, "后台处理完成")
    for reply, ctx, mark in [
        (ws.ALERT + "库存告急", {}, True),
        ("（不打扰）", {}, True),
        ("指定答复", {"tell_thread": main}, False),
    ]:
        task = await routine(**ctx)
        job = await claim("business")
        assert (ws.ALERT in job["prompt"]) == mark
        await finish(task, reply)
    assert pushes == [main, main, main]
    async with pool.acquire() as c:
        text = [
            s.open(r["parts"])
            for r in await c.fetch("select parts from chat_messages where thread_id=$1", main)
        ]
        assert any("库存告急" in p for p in text) and all(ws.ALERT not in p for p in text)
        assert len((await ws.recent(c, s, "mercari"))["recent"]) == 1


@pytest.mark.asyncio
async def test_parallel_workers_and_recovery(tmp_path):
    from deploy.runtime import nijika_hermes_daemon as runtime

    workers = ("general", "business", "notices", "delegated", "subconscious")
    started = {k: threading.Event() for k in workers}
    release = threading.Event()
    seen = {}

    class Agent:
        model = "test"

        def __init__(self, name):
            self.session_id = name
            self.name = name

        def run_conversation(self, *, user_message, conversation_history, **kwargs):
            seen[self.name] = (user_message, list(conversation_history))
            if self.name in started:
                started[self.name].set()
                assert release.wait(8)
            return {"final_response": "ok", "messages": []}

    class Writer:
        def write(self, data):
            self.event = json.loads(data)

        async def drain(self):
            pass

    daemon = runtime.NijikaHermesDaemon(
        agent=Agent("main"),
        bg_agent=Agent("general"),
        subconscious_agent=Agent("subconscious"),
        workspace_agents={k: Agent(k) for k in workers[1:-1]},
        session_db=None,
        initial_session_id="main",
        main_session_file=tmp_path / "main.json",
    )

    async def ask(i, name):
        out = Writer()
        delegated = name in ("delegated", "subconscious")
        await daemon._handle_run_turn(
            out,
            {
                "kind": "user_chat" if name == "main" else "agent_note" if delegated else "scheduled_job",
                "job": "subconscious" if delegated else "routine",
                "task_id": i,
                "context": {"_worker_lane": name, "main_thread": name == "main"},
                "prompt": "private-" + name,
                "persist_history": name == "main",
            },
        )
        assert out.event["status"] == "done"

    tasks = [asyncio.create_task(ask(i, k)) for i, k in enumerate(workers, 1)]
    try:
        for event in started.values():
            assert await asyncio.to_thread(event.wait, 3)
        await asyncio.wait_for(ask(8, "main"), 2)
        assert all(not t.done() for t in tasks)
        assert set(daemon.active_side_agents) == {2, 3, 4}
        assert daemon.active_subconscious_task_id == 5
        for name, (prompt, history) in seen.items():
            assert "private-" + name in prompt and not history
            assert all("private-" + k not in prompt for k in workers if k != name)
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert not daemon.active_side_agents
    daemon.reload_mcp_fn = lambda *agents: [a.name for a in agents]
    async with daemon._workspace_locks["business"]:
        recovery = asyncio.create_task(daemon._mcp_recovery.reload(daemon))
        await asyncio.sleep(0.02)
        assert not recovery.done()
    assert set(await recovery) == {"main", *workers}
