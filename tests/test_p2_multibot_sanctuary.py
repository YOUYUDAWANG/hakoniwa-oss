"""Phase 2 regressions: multi-bot stop gate, thread isolation, workspace ledger hiding, parallel slots & sanctuary retirement."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from hakoniwa import (
    agent_ui,
    bg_control,
    chat_main,
    http_core,
    nijika_bridge as bridge,
    nijika_mcp,
    persona_cards,
    plain_chat,
    workspaces,
)
from test_bg_control import HER, _claim, _dispatch, _owner_turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_p0_1_cancel_probe_sees_background_cancel_and_steer(pool, chat_clean, settings, monkeypatch):
    """P0-1: strict cancel_probe must read payload.control.cancel_requested & pending_steer for run_id=None bg tasks."""
    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state
        async with pool.acquire() as c:
            _, rid, qid = await _owner_turn(c, st.sealer)
        bid = await _dispatch(st, monkeypatch, rid, qid, "多步核对经营报表")
        assert (await _claim(pool, st.sealer))["task_id"] == bid

        # Before stop/amend: cancel_probe is clean.
        p0 = await bridge.apply_progress(pool, None, {"task_id": bid, "cancel_probe": True, "steer_ack_mode": True})
        assert p0["cancel_requested"] is False and not p0.get("steer_text")

        # After amend: cancel_probe reads pending_steer without consuming it.
        async with pool.acquire() as c, c.transaction():
            assert (await bg_control.amend(c, bid, "顺便核对运费"))["ok"]
        p1 = await bridge.apply_progress(pool, None, {"task_id": bid, "cancel_probe": True, "steer_ack_mode": True})
        assert p1["cancel_requested"] is False and p1.get("steer_text") == "顺便核对运费"
        p1_again = await bridge.apply_progress(pool, None, {"task_id": bid, "cancel_probe": True, "steer_ack_mode": True})
        assert p1_again.get("steer_text") == "顺便核对运费"

        # After stop: strict cancel_probe MUST immediately return cancel_requested=True so exit_gate blocks next tool!
        async with pool.acquire() as c, c.transaction():
            assert (await bg_control.stop(c, bid))["state"] == "stopping"
        p2 = await bridge.apply_progress(pool, None, {"task_id": bid, "cancel_probe": True, "steer_ack_mode": True})
        assert p2["cancel_requested"] is True


async def test_p0_2_http_stop_enforces_thread_ownership_and_honest_states(pool, chat_clean, settings, monkeypatch):
    """P0-2: POST /api/chat/background-tasks/{id}/stop enforces same-thread origin and returns honest 200/202/404/409."""
    async with running(settings, monkeypatch, Gateway()) as ac:
        st = http_core.state
        tid_a = await new_thread(ac)
        tid_b = await new_thread(ac)
        async with pool.acquire() as c:
            _, rid_a, qid_a = await _owner(c, st, tid_a, "查一下月度账单")

        # Pending task: wrong thread is rejected; right thread cancels honestly with 200 not_started.
        b_pending = await _dispatch(st, monkeypatch, rid_a, qid_a, "排队查账单")
        wrong = await ac.post(f"/api/chat/background-tasks/{b_pending}/stop", json={"thread_id": tid_b})
        assert wrong.status_code == 404 and wrong.json()["stopped"] is False

        ok_pending = await ac.post(f"/api/chat/background-tasks/{b_pending}/stop", json={"thread_id": tid_a})
        assert ok_pending.status_code == 200
        body0 = ok_pending.json()
        assert body0["ok"] is True and body0["stopped"] is True and body0["state"] == "not_started"

        # Claimed running task: right thread returns 202 stopping (NEVER claims stopped=True).
        b_running = await _dispatch(st, monkeypatch, rid_a, qid_a, "核对月度明细")
        assert (await _claim(pool, st.sealer))["task_id"] == b_running
        ok_running = await ac.post(f"/api/chat/background-tasks/{b_running}/stop", json={"thread_id": tid_a})
        assert ok_running.status_code == 202
        body1 = ok_running.json()
        assert body1["ok"] is True and body1["stopped"] is False and body1["state"] == "stopping" and body1["cancel_requested"] is True

        # Strict cancel_probe reflects the HTTP stop immediately.
        probe = await bridge.apply_progress(pool, None, {"task_id": b_running, "cancel_probe": True})
        assert probe["cancel_requested"] is True

        # Once completed, stopping again returns 409 honestly.
        await bridge.complete_task(pool, st.sealer, None, {"task_id": b_running, "status": "done", "reply": "已完成"})
        late = await ac.post(f"/api/chat/background-tasks/{b_running}/stop", json={"thread_id": tid_a})
        assert late.status_code == 409 and late.json()["stopped"] is False


async def test_p0_3_side_tasks_are_thread_isolated_and_show_domain_and_failures(pool, chat_clean, settings, monkeypatch):
    """P0-3 & A4: /api/chat/side never leaks other threads' subconscious tasks, exposes workspace labels & recent errors."""
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    async with running(settings, monkeypatch, Gateway()) as ac:
        st = http_core.state
        async with pool.acquire() as c:
            main_tid = await chat_main.ensure_main_thread(c, st.sealer)
            mid_a = await c.fetchval(
                "INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES($1,'user','user',$2,'done') RETURNING id",
                main_tid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": "并行查一下"}]),
            )
            rid_a = await c.fetchval(
                "INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id) VALUES('ask','owner','hermes-nijika',$1,'running',$2,$3) RETURNING id",
                st.sealer.seal("并行查一下"), main_tid, mid_a,
            )
            qid_a = await bridge.enqueue_task(
                c, st.sealer, sender="owner", task_kind="user_chat", priority="urgent", run_id=rid_a,
                job="ask", prompt="并行查一下",
                context={"chat_thread_id": main_tid, "origin_message_id": mid_a, "main_thread": True, "actor": "owner:test", "wake": {"trusted_input": True}},
            )
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", qid_a)
            other_tid = await new_thread(ac)

        # Dispatch all 7 workspaces in main_tid so we prove cap doesn't hide active stoppable specialists!
        token = bridge.set_mcp_turn_meta({"run_id": rid_a, "task_id": qid_a, "lane": "chat", "session_id": "s-main"})
        task_ids = {}
        try:
            for ws in workspaces.LABELS:
                res = await nijika_mcp.nijika_subconscious_op(st, HER, task=f"核对 {ws} 专项数据", workspace=ws)
                assert res["ok"]
                task_ids[ws] = res["task_id"]
        finally:
            bridge.reset_mcp_turn_meta(token)

        # Other thread MUST NOT receive ANY of main_tid's subconscious tasks in HTTP response!
        other_side = (await ac.get(f"/api/chat/side?thread={other_tid}")).json()
        assert not any(t.get("kind") == "subconscious" for t in other_side["tasks"])

        # Main thread receives all 7 active specialists with workspace labels & stoppable=True!
        main_side = (await ac.get(f"/api/chat/side?thread={main_tid}")).json()
        sub_tasks = [t for t in main_side["tasks"] if t.get("kind") == "subconscious"]
        assert len(sub_tasks) == 7
        assert all(t["stoppable"] is True and t["workspace"] in workspaces.LABELS and t["workspace_label"] for t in sub_tasks)

        # Simulate a silent background failure with empty control: must persist receipt AND appear in side tasks + receipts!
        claimed = await bridge.claim_task(pool, st.sealer, lane="delegated")
        assert claimed is not None
        await bridge.complete_task(pool, st.sealer, None, {"task_id": claimed["task_id"], "status": "error", "error": "上游超时"})
        after_err = (await ac.get(f"/api/chat/side?thread={main_tid}&collaboration=1")).json()
        err_task = next(t for t in after_err["tasks"] if t["id"] == f"subconscious:{claimed['task_id']}")
        assert err_task["phase"] == "failed" and err_task["stoppable"] is False
        assert any(r["id"] == f"receipt:{claimed['task_id']}" and r["outcome"] == "unknown" for r in after_err["collaboration_receipts"])


async def test_a3_workspace_ledger_threads_hidden_even_after_archive_and_recreate(pool, chat_clean, settings, monkeypatch):
    """A3: internal xia.workspace.* threads never pollute /api/chat/threads, search_threads, or unread_count even after archive."""
    async with running(settings, monkeypatch, Gateway()) as ac:
        st = http_core.state
        async with pool.acquire() as c:
            ws_tid1 = await workspaces.thread(c, st.sealer, "mercari", create=True)
            await c.execute("UPDATE chat_threads SET unread_at=now() WHERE id=$1", ws_tid1)
            assert await persona_cards.unread_count(c) == 0

            # Archive old workspace thread & recreate -> old thread MUST still stay hidden!
            await c.execute("UPDATE chat_threads SET archived=true WHERE id=$1", ws_tid1)
            ws_tid2 = await workspaces.thread(c, st.sealer, "mercari", create=True)
            assert ws_tid2 != ws_tid1
            assert await workspaces.for_thread(c, ws_tid1) == "mercari"
            assert await workspaces.for_thread(c, ws_tid2) == "mercari"

        listed = (await ac.get("/api/chat/threads")).json()["threads"]
        assert not any(t["id"] in (ws_tid1, ws_tid2) for t in listed)
        archived_listed = (await ac.get("/api/chat/threads?archived=1")).json()["threads"]
        assert not any(t["id"] in (ws_tid1, ws_tid2) for t in archived_listed)
        searched = (await ac.get("/api/chat/threads?q=煤炉")).json()["threads"]
        assert not any(t["id"] in (ws_tid1, ws_tid2) for t in searched)


async def test_a1_a2_runtime_policy_and_honest_bridge_client_interrupt():
    """A1/A2/P0-4: delegated_2 gets bg tools, send_interrupt never returns True on EOF, transport error != cancelled."""
    import sys

    rt_dir = str(Path(__file__).parents[1] / "deploy" / "runtime")
    if rt_dir not in sys.path:
        sys.path.insert(0, rt_dir)
    import tool_disclosure_policy as tdp
    import nijika_turn_blocks as tb

    assert tdp.resolve_eager_tools(lane="delegated_2") == tdp.resolve_eager_tools(lane="delegated")
    assert "mcp__alife__hakoniwa_subconscious" not in tdp.resolve_eager_tools(lane="delegated_2")
    assert "单步快查" in tb.USER_CHAT_AUTONOMY_RULE and "单步快查" in workspaces.HINT
    for area in workspaces.LABELS:
        assert area in ("mercari", "ebay", "finance", "mail", "engineering", "research", "ops")

    # Track B: agent_ui no longer generates dead '自留地' mention chips from prose.
    assert not any(m.get("page") == "sanctuary" for m in agent_ui.page_mentions("我去自留地看了一眼", []))
    assert not any(p == "sanctuary" for p in agent_ui.user_requested_pages("帮我打开自留地看看"))


async def test_p0_4_and_a2_bridge_eof_interrupt_and_parallel_delegated_slots():
    """P0-4 & A2: send_interrupt returns False on EOF; delegated & delegated_2 run concurrently with isolated interrupt."""
    import json
    import sys
    import tempfile

    rt_dir = str(Path(__file__).parents[1] / "deploy" / "runtime")
    if rt_dir not in sys.path:
        sys.path.insert(0, rt_dir)
    import nijika_bridge_client as bc
    import nijika_hermes_daemon as hd

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="hkp2_") as td:
        tmp_dir = Path(td)
        # 1) EOF on interrupt socket MUST return False (never fabricate interrupt success).
        eof_sock = tmp_dir / "eof.sock"

        async def _eof_handler(reader, writer):
            await reader.readline()
            writer.close()
            await writer.wait_closed()

        eof_srv = await asyncio.start_unix_server(_eof_handler, path=str(eof_sock))
        try:
            client = bc.NijikaBridgeClient(http_client=None, sock_path=eof_sock)
            assert await client.send_interrupt(42) is False
        finally:
            eof_srv.close()
            await eof_srv.wait_closed()

        # 2) delegated + delegated_2 execute truly in parallel with independent locks & per-task interrupt isolation.
        entered = {1: asyncio.Event(), 2: asyncio.Event()}
        release = {1: asyncio.Event(), 2: asyncio.Event()}
        interrupted_tags: list[str] = []

        class _FakeWorkerAgent:
            def __init__(self, tag: str, slot_num: int):
                self.tag = tag
                self.slot_num = slot_num
                self.model = "mock-deep"
                self.session_id = f"local-{tag}-1"
                self._interrupted = False

            def clear_interrupt(self):
                self._interrupted = False

            def interrupt(self):
                self._interrupted = True
                interrupted_tags.append(self.tag)
                release[self.slot_num].set()

            def run_conversation(self, user_message, conversation_history=None, **_kw):
                entered[self.slot_num].set()
                fut = asyncio.run_coroutine_threadsafe(release[self.slot_num].wait(), loop)
                fut.result(timeout=5)
                return {
                    "final_response": f"done-{self.tag}",
                    "messages": [],
                    "interrupted": self._interrupted,
                }

        loop = asyncio.get_running_loop()
        daemon = hd.NijikaHermesDaemon(
            agent=_FakeWorkerAgent("main", 1),
            bg_agent=_FakeWorkerAgent("bg", 1),
            subconscious_agent=_FakeWorkerAgent("sub", 1),
            workspace_agents={"delegated": _FakeWorkerAgent("delegated", 1), "delegated_2": _FakeWorkerAgent("delegated_2", 2)},
            session_db=None,
            initial_session_id="main-1",
            sock_path=tmp_dir / "h.sock",
            main_session_file=tmp_dir / "main_sid.txt",
        )

        class _DummyWriter:
            def __init__(self) -> None:
                self.events: list[dict] = []

            def write(self, data: bytes) -> None:
                for line in data.decode("utf-8").splitlines():
                    if line.strip():
                        self.events.append(json.loads(line))

            async def drain(self) -> None:
                pass

        w1, w2, wi = _DummyWriter(), _DummyWriter(), _DummyWriter()
        t1 = asyncio.create_task(daemon._handle_run_turn(w1, {
            "task_id": 101, "run_id": None, "kind": "agent_note", "job": "subconscious",
            "prompt": "task-101", "persist_history": False,
            "context": {"user_origin": True, "_worker_lane": "delegated", "workspace": "mercari"},
        }))
        t2 = asyncio.create_task(daemon._handle_run_turn(w2, {
            "task_id": 102, "run_id": None, "kind": "agent_note", "job": "subconscious",
            "prompt": "task-102", "persist_history": False,
            "context": {"user_origin": True, "_worker_lane": "delegated_2", "workspace": "finance"},
        }))
        # Both delegated slots MUST enter run_conversation concurrently!
        await asyncio.wait_for(asyncio.gather(entered[1].wait(), entered[2].wait()), timeout=5)
        # Interrupt ONLY task 101; task 102 must finish cleanly undisturbed.
        await daemon._handle_interrupt(wi, {"task_id": 101})
        assert wi.events[-1]["ok"] is True and wi.events[-1]["matched"] is True
        release[2].set()
        await asyncio.wait_for(asyncio.gather(t1, t2), timeout=5)
        res1 = next(e for e in w1.events if e.get("event") == "done")
        res2 = next(e for e in w2.events if e.get("event") == "done")
        assert interrupted_tags == ["delegated"]
        assert res1.get("status") == "cancelled"
        assert res2.get("status") == "done" and res2.get("reply") == "done-delegated_2"


async def test_r2_p0_1_lease_lost_after_stop_stays_unknown_never_not_started(pool, chat_clean, settings, monkeypatch):
    """Round 2 P0-1: dead-lease recovery of a claimed bg task with cancel_requested MUST be error/unknown, never not_started."""
    from hakoniwa import bridge_lease

    async with running(settings, monkeypatch, Gateway()):
        st = http_core.state
        async with pool.acquire() as c:
            tid = await chat_main.ensure_main_thread(c, st.sealer)
            _, rid, qid = await _owner(c, st, tid, "核对海外订单")
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,main_thread}','true') WHERE id=$1", qid)
        bid = await _dispatch(st, monkeypatch, rid, qid, "核对海外订单", workspace="ebay")
        assert (await _claim(pool, st.sealer))["task_id"] == bid
        async with pool.acquire() as c, c.transaction():
            assert (await bg_control.stop(c, bid))["state"] == "stopping"
            row = await c.fetchrow("SELECT * FROM nijika_inbox WHERE id=$1 FOR UPDATE", bid)
            outcome, _, _ = await bridge_lease._recover_dead_row(c, None, row, reason="lease_expired")
            assert outcome == "error"
            saved = await c.fetchrow("SELECT bridge_status, payload #> '{control,receipt}' AS rec FROM nijika_inbox WHERE id=$1", bid)
        import json as _json

        rec = _json.loads(saved["rec"]) if isinstance(saved["rec"], str) else saved["rec"]
        assert saved["bridge_status"] == "error"
        assert rec["state"] == "unknown" and rec["stop_requested"] is True
        assert "已取消，未执行" not in rec["meaning"]
        assert "不会自动重试" in rec["meaning"]


async def test_r2_p0_2_exit_gate_probe_unreachable_blocks_side_effects_only():
    """Round 2 P0-2: when cancel probe returns None/raises, bg lane blocks write/external tools but allows read-only tools."""
    import sys

    rt_dir = str(Path(__file__).parents[1] / "deploy" / "runtime")
    if rt_dir not in sys.path:
        sys.path.insert(0, rt_dir)
    import exit_gate as eg

    prev_reader = eg._CANCEL_READER
    eg.set_cancel_reader(lambda _tid, _rid: None)
    try:
        with eg.wake_guard_context({"trusted_input": True}, task_id=888, lane="subconscious", session_id="s-probe"):
            # Side-effect tools MUST fail closed when probe is unreachable
            for tool, args in (
                ("terminal", {"command": "echo hi"}),
                ("write_file", {"path": "/tmp/a", "content": "x"}),
                ("mcp__alife__hakoniwa_nijika_t3", {"op": "start"}),
                ("browser_navigate", {"url": "https://example.com"}),
            ):
                verdict = eg.check_tool_call(tool, args, task_id="888", session_id="s-probe")
                assert isinstance(verdict, dict) and verdict.get("action") == "block", (tool, verdict)
                assert "撤回核验未通" in verdict.get("message", "")
            # Read-only lookup stays allowed
            ro = eg.check_tool_call("mcp__alife__hakoniwa_list", {"type": "transactions"}, task_id="888", session_id="s-probe")
            assert ro is None
    finally:
        eg.set_cancel_reader(prev_reader)


async def test_r2_p0_3_and_p1_mixed_tasks_keep_all_active_sub_and_sanitize_details(pool, chat_clean, settings, monkeypatch):
    """Round 2 P0-3 & P1-2: 7 active stoppable sub tasks + 2 needs_owner tasks keep ALL 9; details never leak raw tool/error."""
    from hakoniwa import chat_side_tasks, t3_dispatch

    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    async with running(settings, monkeypatch, Gateway()) as ac:
        st = http_core.state
        async with pool.acquire() as c:
            main_tid = await chat_main.ensure_main_thread(c, st.sealer)
            _, rid, qid = await _owner(c, st, main_tid, "并行核对七个领域")
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,main_thread}','true') WHERE id=$1", qid)
            for idx in (1, 2):
                await c.execute(
                    """INSERT INTO dev_deliverables(event_id, project, branch, title, coder_hand, state)
                       VALUES ($1, 'hakoniwa', 'feat/x', $2, 'codex', 'ready')""",
                    f"ev-r2-{idx}", f"待确认交付 {idx}",
                )

        token = bridge.set_mcp_turn_meta({"run_id": rid, "task_id": qid, "lane": "chat", "session_id": "s-r2"})
        ids = []
        try:
            for ws in workspaces.LABELS:
                r = await nijika_mcp.nijika_subconscious_op(st, HER, task=f"核对 {ws}", workspace=ws)
                assert r["ok"]
                ids.append(r["task_id"])
        finally:
            bridge.reset_mcp_turn_meta(token)

        # Simulate internal tool_start & failed tool_done on one claimed task
        first = await bridge.claim_task(pool, st.sealer, lane="delegated")
        await bridge.apply_progress(pool, None, {"task_id": first["task_id"], "tool_start": {"tool": "mcp__alife__secret_internal_tool"}})
        await bridge.apply_progress(pool, None, {"task_id": first["task_id"], "tool_done": {"id": "t1", "tool": "mcp__alife__secret_internal_tool", "ok": False}})

        side = (await ac.get(f"/api/chat/side?thread={main_tid}")).json()
        active_subs = [t for t in side["tasks"] if t["kind"] == "subconscious" and t["phase"] != "failed"]
        needs_owner = [t for t in side["tasks"] if t.get("needs_owner")]
        assert len(active_subs) == 7, f"expected all 7 active stoppable subs kept, got {len(active_subs)}"
        assert len(needs_owner) == 2
        first_card = next(t for t in active_subs if t["task_id"] == first["task_id"])
        assert "secret_internal_tool" not in first_card["detail"]
        assert "步骤回执" in first_card["detail"]

        # Public receipt from HTTP stop never leaks internal fields like done_tools/artifact_refs.
        pending_id = next(i for i in ids if i != first["task_id"])
        stop_resp = await ac.post(f"/api/chat/background-tasks/{pending_id}/stop", json={"thread_id": main_tid})
        assert stop_resp.status_code == 200
        rec = stop_resp.json().get("receipt") or {}
        assert set(rec) <= {"state", "outcome", "meaning", "finished_at"}

    # Round 2 P0-4: returnToParent must remain defined in space-shell.js for workshop -> projects navigation!
    shell_src = (Path(__file__).parents[1] / "hakoniwa" / "static" / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "function returnToParent(" in shell_src
