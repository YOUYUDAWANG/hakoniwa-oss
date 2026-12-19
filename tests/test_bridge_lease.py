"""Wave 1 运行时可靠性全链路真实 PG + 并发 + WSL 守护进程集成测试。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from hakoniwa import bg_control, bridge_lease, chat_interact, chat_side_tasks, nijika_bridge, plain_chat, server
from hakoniwa.auth import Principal, create_key
from hakoniwa.seal import Sealer
from test_plain_chat import Gateway, new_thread, running

WSL_DIR = Path(__file__).resolve().parents[1] / "deploy" / "runtime"


def _load_wsl(name: str, filename: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, WSL_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio(loop_scope="session")
async def test_long_running_leased_task_survives_reaper_while_expired_without_side_effects_requeues_until_poison(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
        long_tid = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="长分析", run_id=rid, context={"chat_thread_id": 11})
        short_tid = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="毒丸任务", context={"chat_thread_id": 12})

    c1 = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="boot-1")
    c2 = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="boot-1")
    claimed_ids = {c1["task"]["task_id"], c2["task"]["task_id"]}
    assert claimed_ids == {long_tid, short_tid}

    # long_tid 跑了 2 小时但一直在做心跳续租；short_tid 租约过期且无副作用
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET claimed_at=now()-interval '2 hours', updated_at=now()-interval '2 hours' WHERE id=$1", long_tid)
    await nijika_bridge.apply_progress(pool, None, {"task_id": long_tid, "run_id": rid, "worker_boot_id": "boot-1", "phase": "thinking", "text_delta": ""})
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET lease_expires_at=now()-interval '1 second' WHERE id=$1", short_tid)

    s1 = await bridge_lease.reap_expired_tasks(pool, sealer)
    assert s1["requeued"] == 1 and s1["poison_broken"] == 0
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", long_tid) == "claimed"
        assert await c.fetchval("SELECT bridge_status || ':' || crash_count FROM nijika_inbox WHERE id=$1", short_tid) == "pending:1"

    # 第 2 次与第 3 次崩溃（均无副作用）：第 3 次撞崩当场熔断，不再回到 pending
    for exp_boot, exp_next in (("boot-2", "pending:2"), ("boot-3", "error:3")):
        p = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id=exp_boot)
        assert p["task"] and p["task"]["task_id"] == short_tid
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET lease_expires_at=now()-interval '1 second' WHERE id=$1", short_tid)
        await bridge_lease.reap_expired_tasks(pool, sealer)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT bridge_status || ':' || crash_count FROM nijika_inbox WHERE id=$1", short_tid) == exp_next


@pytest.mark.asyncio(loop_scope="session")
async def test_side_effect_started_user_chat_enters_unknown_even_same_boot_late_complete_rejected_409(pool, clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()) as ac:
        async with server.state.pool.acquire() as c:
            bkey = await create_key(c, "bridge-wave1-se", ["read", "write", "sealed", "nijika"])
            rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
            tid = await nijika_bridge.enqueue_task(c, server.state.sealer, task_kind="user_chat", prompt="帮我转存", run_id=rid, context={"chat_thread_id": 22})
        hdr = {"Authorization": f"Bearer {bkey}"}
        await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-se", "host": "wsl"})
        polled = await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-se", "lane": "chat", "wait_sec": 0})
        assert polled.json()["task"]["task_id"] == tid
        await ac.post("/api/nijika/bridge/progress", headers=hdr, json={"task_id": tid, "run_id": rid, "worker_boot_id": "boot-se", "tool_start": {"tool": "terminal"}})

        # 新代际重启 /hello 或租约过期：因 timing.tools_started > 0，绝不重跑
        h2 = await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-se-2", "host": "wsl"})
        assert h2.json()["recovered"]["side_effect_unknown"] == 1
        assert (await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-se-2", "lane": "chat", "wait_sec": 0})).json()["task"] is None

        # 同旧 boot_id 断网后晚归也必须被 409 拦截，不能覆盖已判 unknown 的记录
        late = await ac.post("/api/nijika/bridge/complete", headers=hdr, json={"task_id": tid, "run_id": rid, "worker_boot_id": "boot-se", "status": "done", "reply": "晚到正文"})
        assert late.status_code == 409 and late.json()["stale_boot"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_unconsumed_steer_followup_idempotent_respects_cancel_and_selection_card(pool, clean, settings, monkeypatch):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = server.state.sealer
        th = await new_thread(ac)
        async with server.state.pool.acquire() as c:
            bkey = await create_key(c, "bridge-wave1-steer", ["read", "write", "sealed", "nijika"])
            r1 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
            t1 = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="先查账", run_id=r1, context={"chat_thread_id": th})
        hdr = {"Authorization": f"Bearer {bkey}"}

        # 1) 正常回合尾声未消费 steer -> 自动续排 1 次，且重复投递 /complete 不双排；完成后直接进对话
        await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-st", "lane": "chat", "wait_sec": 0})
        await nijika_bridge.queue_steer(server.state.pool, r1, "顺便加上上个月对比")
        comp1 = await ac.post("/api/nijika/bridge/complete", headers=hdr, json={
            "task_id": t1, "run_id": r1, "worker_boot_id": "boot-st", "status": "done",
            "reply": "本月合计 1200。", "unconsumed_steer": "顺便加上上个月对比",
        })
        assert comp1.status_code == 200 and comp1.json().get("steer_followup_task_id")
        fu_tid = comp1.json()["steer_followup_task_id"]
        fu_rid = comp1.json()["steer_followup_run_id"]
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT pending_steer FROM butler_runs WHERE id=$1", r1) == ""
            assert await chat_side_tasks.has_pending_subconscious(c, th) is True
        comp1_dup = await ac.post("/api/nijika/bridge/complete", headers=hdr, json={
            "task_id": t1, "run_id": r1, "worker_boot_id": "boot-st", "status": "done",
            "reply": "本月合计 1200。", "unconsumed_steer": "顺便加上上个月对比",
        })
        assert comp1_dup.json()["already_complete"] is True

        # 认领并完成续接回合：直接经 post_from_her 落回原对话，且后续 /complete(awaiting_user_selection) 与 cancel 不误补跑
        p_fu = (await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-st", "lane": "chat", "wait_sec": 0})).json()["task"]
        assert p_fu and p_fu["task_id"] == fu_tid
        await ac.post("/api/nijika/bridge/complete", headers=hdr, json={
            "task_id": fu_tid, "run_id": fu_rid, "worker_boot_id": "boot-st", "status": "done",
            "reply": "上个月是 980，多花了 220。",
        })
        msgs = (await ac.get(f"/api/chat/threads/{th}")).json()["messages"]
        assert any("多花了 220" in json.dumps(m["parts"], ensure_ascii=False) for m in msgs)

        # 2) awaiting_user_selection 回合即使带尾声插话，也不自动顶掉交互卡
        async with server.state.pool.acquire() as c:
            r2 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
            t2 = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="卡片问题", run_id=r2, context={"chat_thread_id": th})
        await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-st", "lane": "chat", "wait_sec": 0})
        comp2 = await ac.post("/api/nijika/bridge/complete", headers=hdr, json={
            "task_id": t2, "run_id": r2, "worker_boot_id": "boot-st", "status": "done",
            "reply": "", "end_turn_reason": "awaiting_user_selection", "unconsumed_steer": "等等再选",
        })
        assert not comp2.json().get("steer_followup_task_id")

        # 3) 用户取消后哪怕传了 unconsumed_steer 也绝不补跑
        async with server.state.pool.acquire() as c:
            r3 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status, cancel_requested) VALUES ('ask', 'owner', 'hermes-nijika', 'running', true) RETURNING id")
            t3 = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="被取消", run_id=r3, context={"chat_thread_id": th})
        comp3 = await nijika_bridge.complete_task(server.state.pool, sealer, server.state.brain, {
            "task_id": t3, "run_id": r3, "status": "done", "reply": "晚了", "unconsumed_steer": "被取消后不该跑",
        })
        assert comp3["status"] == "cancelled" and not comp3.get("steer_followup_task_id")


@pytest.mark.asyncio(loop_scope="session")
async def test_interact_op_end_turn_reason_and_nijika_final_with_card_only(pool, clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()):
        who = Principal("owner", "kumo", frozenset({"read", "write", "sealed"}))
        async with server.state.pool.acquire() as c:
            rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
        choice_res = await chat_interact.nijika_interact_op(
            server.state, who, op="choice", prompt="选哪套？", options=["方案 A", "方案 B"],
            push_card_fn=nijika_bridge.push_inline_card, busy_run_fn=lambda _c: asyncio.sleep(0, result=rid), run_id=rid,
        )
        assert choice_res["end_turn_reason"] == "awaiting_user_selection"
        sugg_res = await chat_interact.nijika_interact_op(
            server.state, who, op="suggestions", items=["好的"],
            push_card_fn=nijika_bridge.push_inline_card, busy_run_fn=lambda _c: asyncio.sleep(0, result=rid), run_id=rid,
        )
        assert "end_turn_reason" not in sugg_res

    st, err, parts = plain_chat.nijika_final({
        "status": "done", "answer": "", "error": "",
        "inline_cards": [choice_res["card"]], "tool_log": [],
    })
    assert st == "done" and err == "" and any(p.get("type") == "widget" for p in parts)


@pytest.mark.asyncio
async def test_daemon_awaiting_user_selection_halts_only_chat_turn_without_affecting_bg_or_suggestions(tmp_path):
    dmod = _load_wsl("daemon_w1_sel", "nijika_hermes_daemon.py")
    events_log: list[dict[str, Any]] = []

    class _FakeAgent:
        def __init__(self, mode: str) -> None:
            self.mode = mode
            self.model = "gpt-6.2-sol"
            self.session_id = f"sid-{mode}"
            self.interrupted = False
            self.interrupt_calls = 0
            self.stream_delta_callback = None
            self.interim_assistant_callback = None
            self.tool_start_callback = None
            self.tool_complete_callback = None
            self.reasoning_callback = None
            self._persist_disabled = False
            self.max_iterations = 8

        def interrupt(self, *_a: Any) -> None:
            self.interrupted = True
            self.interrupt_calls += 1

        def run_conversation(self, **_kw: Any) -> dict[str, Any]:
            self.tool_start_callback("c1", "mcp__alife__hakoniwa_chat_interact", {"op": self.mode})
            if self.mode == "choice":
                res = {"ok": True, "end_turn_reason": "awaiting_user_selection", "card": {"type": "widget", "id": "w1"}}
            else:
                res = {"ok": True, "card": {"type": "suggestions", "id": "s1"}}
            self.tool_complete_callback("c1", "mcp__alife__hakoniwa_chat_interact", {"op": self.mode}, json.dumps(res))
            return {
                "final_response": "[Interrupted]" if self.interrupted else "继续完成回复",
                "interrupted": self.interrupted,
                "messages": [],
            }

    class _CaptureWriter:
        def write(self, data: bytes) -> None:
            for ln in data.decode("utf-8").splitlines():
                if ln.strip():
                    events_log.append(json.loads(ln))

        async def drain(self) -> None:
            return None

    async def _run_case(mode: str, kind: str) -> tuple[dict[str, Any], _FakeAgent, _FakeAgent]:
        events_log.clear()
        main_ag = _FakeAgent(mode)
        bg_ag = _FakeAgent("choice")
        daemon = dmod.NijikaHermesDaemon(
            agent=main_ag, bg_agent=bg_ag, session_db=None,
            initial_session_id="sid-choice", initial_history=[],
            sock_path=tmp_path / f"{mode}-{kind}.sock",
            main_session_file=tmp_path / f"main-{mode}-{kind}.json",
            image_dir=tmp_path / "img", socket_group=None,
        )
        await daemon._handle_run_turn(_CaptureWriter(), {
            "cmd": "run_turn", "task_id": 701, "run_id": 801,
            "kind": kind, "job": "ask" if kind == "user_chat" else "routine",
            "prompt": "帮我决定", "persist_history": False, "context": {},
        })
        done_ev = next(ev for ev in events_log if ev.get("event") == "done")
        return done_ev, main_ag, bg_ag

    done_choice, chat_ag, untouched_bg = await _run_case("choice", "user_chat")
    assert done_choice["status"] == "done"
    assert done_choice["end_turn_reason"] == "awaiting_user_selection"
    assert chat_ag.interrupt_calls == 1 and untouched_bg.interrupt_calls == 0

    done_sugg, sugg_ag, _ = await _run_case("suggestions", "user_chat")
    assert done_sugg["status"] == "done" and "end_turn_reason" not in done_sugg
    assert sugg_ag.interrupt_calls == 0

    done_bg, _unused_chat, bg_runner = await _run_case("choice", "scheduled_job")
    assert done_bg["status"] == "done" and bg_runner.interrupt_calls == 0


@pytest.mark.asyncio
async def test_bridge_client_stops_reporting_and_interrupts_on_409_stale_boot():
    import tempfile
    import urllib.error

    cmod = _load_wsl("client_w1_409", "nijika_bridge_client.py")
    calls: list[str] = []
    got_interrupt = asyncio.Event()

    async def fake_daemon(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raw = await reader.readline()
        req = json.loads(raw.decode("utf-8"))
        cmd = req.get("cmd")
        if cmd == "interrupt":
            got_interrupt.set()
            writer.write(b'{"event":"interrupted","ok":true}\n')
            await writer.drain()
            writer.close()
            return
        if cmd == "run_turn":
            writer.write(b'{"event":"started","task_id":9,"session_id":"s1"}\n')
            await writer.drain()
            writer.write(b'{"event":"delta","task_id":9,"text":"\xe4\xbd\xa0\xe5\xa5\xbd"}\n')
            await writer.drain()
            await asyncio.wait_for(got_interrupt.wait(), timeout=2.0)
            writer.write(b'{"event":"done","task_id":9,"status":"cancelled","reply":""}\n')
            await writer.drain()
            writer.close()

    with tempfile.TemporaryDirectory(prefix="/tmp/hk_sock_") as td:
        sock_path = Path(td) / "c409.sock"
        srv = await asyncio.start_unix_server(fake_daemon, path=str(sock_path))
        try:
            class _Http409:
                async def post_json(self, path: str, payload: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
                    calls.append(path)
                    if path == "/api/nijika/bridge/progress":
                        raise urllib.error.HTTPError("http://test", 409, "Conflict", {}, None)
                    return {"ok": True}

            cli = cmod.NijikaBridgeClient(http_client=_Http409(), sock_path=sock_path, host="wsl-test", delta_batch_sec=0.02)
            await cli.execute_task({"task_id": 9, "run_id": 99, "kind": "user_chat", "job": "ask", "prompt": "hi", "context": {}})
            assert got_interrupt.is_set()
            assert "/api/nijika/bridge/complete" not in calls

            # 回滚安全：旧 OCI 返回 404 时降级继续，不阻塞轮询
            class _Http404:
                async def post_json(self, path: str, payload: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
                    raise urllib.error.HTTPError("http://test", 404, "Not Found", {}, None)

            cli_compat = cmod.NijikaBridgeClient(http_client=_Http404(), sock_path=sock_path)
            assert await cli_compat.ensure_hello() is False
            assert cli_compat._hello_done is True
        finally:
            srv.close()
            await srv.wait_closed()


@pytest.mark.asyncio(loop_scope="session")
async def test_steer_followup_delivers_card_only_awaiting_selection(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ('') RETURNING id")
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id",
            sealer.seal(json.dumps({"chat_thread_id": int(tid), "wake": {"trusted_input": True}})),
        )
        t1 = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="user_chat", prompt="首轮", run_id=rid,
            context={"chat_thread_id": int(tid), "wake": {"trusted_input": True}},
        )

    await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-card")
    done1 = await nijika_bridge.complete_task(
        pool, sealer, None,
        {"task_id": t1, "run_id": rid, "worker_boot_id": "b-card", "status": "done", "reply": "第一轮完成。", "unconsumed_steer": "帮我出个二选一"},
    )
    fu_tid, fu_rid = done1["steer_followup_task_id"], done1["steer_followup_run_id"]
    await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-card")

    async with pool.acquire() as c:
        await c.execute(
            "UPDATE butler_runs SET request_context=$2 WHERE id=$1",
            fu_rid,
            sealer.seal(json.dumps({"chat_thread_id": int(tid), "inline_cards": [{"id": "c-fu-1", "type": "widget", "prompt": "选一个", "state": "open", "options": ["A", "B"]}]}, ensure_ascii=False)),
        )
    await nijika_bridge.complete_task(
        pool, sealer, None,
        {"task_id": fu_tid, "run_id": fu_rid, "worker_boot_id": "b-card", "status": "done", "reply": "", "end_turn_reason": "awaiting_user_selection"},
    )
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT parts, speaker, status FROM chat_messages WHERE thread_id=$1 AND run_id=$2", tid, fu_rid)
    assert row is not None and row["speaker"] == "nijika" and row["status"] == "done"
    parts = plain_chat._parts(sealer, row["parts"])
    assert any(p.get("type") == "widget" and p.get("id") == "c-fu-1" for p in parts)


@pytest.mark.asyncio(loop_scope="session")
async def test_reap_orphan_schedule_run_refunds_budget_with_matching_error(pool, clean):
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO butler_schedule(job, last_slot, try_slot, attempts) VALUES ('evening_test', 'old', 'new', 2)"
            " ON CONFLICT (job) DO UPDATE SET last_slot='old', try_slot='new', attempts=2"
        )
        rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('evening_test', 'schedule', 'hermes-nijika', 'running') RETURNING id")
        await c.execute("INSERT INTO nijika_inbox(sender, project, content, task_kind, run_id, job, bridge_status) VALUES ('schedule', '', 'x', 'scheduled_job', $1, 'evening_test', 'error')", rid)

    await bridge_lease.reap_expired_tasks(pool, None, startup_orphan_cleanup=False)
    async with pool.acquire() as c:
        r_st = await c.fetchrow("SELECT status, error FROM butler_runs WHERE id=$1", rid)
        attempts = await c.fetchval("SELECT attempts FROM butler_schedule WHERE job='evening_test'")
    assert r_st["status"] == "failed" and r_st["error"] == "执行过程中与小夏书房失联，没有完成"
    assert attempts == 1
