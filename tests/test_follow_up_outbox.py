"""Scheduled owner reminders already in chat, not yet at the phone. Local ASGI & APNs sink only."""
import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import apns, growth, http_core, nijika_bridge as bridge, nijika_mcp, plain_chat
from hakoniwa.brain import schedule
from test_follow_up import _chat_turn, HER, NOW
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["mute", "retry", "sibling", "sent", "renew", "clear", "mixed", "missing", "fresh", "resolved",
                                  "late_mute", "late_other"])
async def test_queued_follow_up_after_owner_mark(pool, chat_clean, settings, monkeypatch, case):
    now = NOW
    gateway, wire = Gateway(), []
    monkeypatch.setattr(apns.clock, "now", lambda *args, **kwargs: now)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", False)

    def capture(request):
        wire.append(json.loads(request.content))
        return httpx.Response(503 if case == "retry" and len(wire) == 1 else 200)

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway, owner=False) as ac:
        st = http_core.state
        monkeypatch.setattr(st.brain, "now_fn", lambda: now)
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        ac.headers["Origin"] = st.settings.origin
        tid, front = await _chat_turn(pool, st.sealer, "稍后看一下合成展签")
        ids = []
        for i in (1, 2):
            out = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", origin="user", key=f"paper:{i}",
                    title="合成展签", next_look="20m" if i == 2 and case == "fresh" else f"{5*i}m")
            ids.append(out["concern"]["id"])
        cid, sibling = ids
        async with pool.acquire() as c:
            await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", front)
            await c.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL WHERE id=1")
            await apns.register_endpoint(c, st.sealer, installation_id="offline", token="d" * 64,
                                         token_kind="device", environment="sandbox")

        async def wake(item, text):
            nonlocal now
            now += timedelta(minutes=5)
            [(due, rid)] = await schedule.follow_ups(st.brain, now)
            assert due == item
            task = (await bridge.poll_and_claim(pool, st.sealer, host="lab", lane="bg", wait_sec=0))["task"]
            assert task["run_id"] == rid and task["context"]["concern_id"] == item
            if case == "renew":
                token = bridge.set_mcp_turn_meta({"task_id": task["task_id"], "run_id": rid, "lane": "bg"})
                try:
                    assert (await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=item, next_look="1d"))["ok"]
                finally:
                    bridge.reset_mcp_turn_meta(token)
            result = await bridge.complete_task(pool, st.sealer, st.brain, {
                "task_id": task["task_id"], "run_id": rid, "status": "done", "reply": text})
            assert result["ok"]
            row = await pool.fetchrow(
                """SELECT m.id, l.subject_key, l.delivery_key, d.status
                   FROM her_reach_log l JOIN chat_messages m ON l.message_id=m.id
                   JOIN push_deliveries d ON d.dedupe_key='her:'||m.id::text||':'||d.endpoint_id::text
                   WHERE m.thread_id=$1 AND m.run_id=$2 AND l.held=''""", tid, rid)
            assert row and row["status"] == "pending" and row["subject_key"] == f"concern:{item}"
            assert row["delivery_key"] == "sched:follow_up:" + task["context"]["slot"]
            return row["id"]

        async def send():
            return await apns.process_outbox(pool, st.sealer, settings, transport=httpx.MockTransport(capture))

        text = "合成展签待复核。"
        mid = await wake(cid, text)
        if case == "mixed":
            async with pool.acquire() as c:
                await growth.log_reach(c, st.sealer, message_id=mid, held="", tell_class="event", sources=[], text="")
        if case == "missing":
            await pool.execute("UPDATE her_reach_log SET subject_key='' WHERE message_id=$1", mid)
        if case in ("retry", "sent"):
            assert (await send())["retry" if case == "retry" else "sent"] == 1
            now += timedelta(seconds=30)
        sending = None
        async with httpx.AsyncClient(transport=ac._transport, base_url=ac.base_url, headers={"Origin": ac.headers["Origin"]},
                                     cookies={"hk_session": await _owner_session(pool, settings)}) as owner:
            if case in ("late_mute", "late_other"):
                # Suspend the presence read after the outbox lease. A second session
                # commits a mute while transport is still provably untouched.
                async with asyncio.timeout(10), asyncio.TaskGroup() as group, pool.acquire() as blocker, blocker.transaction():
                    await blocker.execute("LOCK TABLE space_presence IN ACCESS EXCLUSIVE MODE")
                    sending = group.create_task(send())
                    while not await blocker.fetchval(
                            """SELECT EXISTS (SELECT 1 FROM pg_locks WHERE relation='space_presence'::regclass
                               AND NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"""):
                        assert not sending.done()
                    await blocker.execute(
                        """INSERT INTO space_presence(id, posture, updated_at) VALUES (1,'talk',$1)
                           ON CONFLICT (id) DO UPDATE SET posture='talk',updated_at=$1""", now)
                    target = cid if case == "late_mute" else sibling
                    res = await owner.post(f"/api/heart/concerns/{target}", json={"mark": "mute"})
                    assert res.status_code == 200 and res.json()["user_mark"] == "mute"
                    assert not wire and await blocker.fetchval(
                        "SELECT count(*) FROM push_deliveries WHERE status='pending' AND lease_until IS NOT NULL") == 1
            elif case == "resolved":
                assert (await nijika_mcp.nijika_concern_op(st, HER, op="resolve", concern_id=cid))["ok"]
            elif case != "renew":
                for mark in (("mute", "clear") if case == "clear" else ("mute",)):
                    res = await owner.post(f"/api/heart/concerns/{cid}", json={"mark": mark})
                    assert res.status_code == 200 and res.json()["user_mark"] == ("mute" if mark == "mute" else "")
        newer = await wake(sibling, text) if case == "sibling" else None
        desk = (await ac.post("/api/say/her", json={})).json()["offer"]
        result = sending.result() if sending else await send()
        if case == "late_other":
            assert wire[0]["aps"]["interruption-level"] == "passive" and "sound" not in wire[0]["aps"]
        assert not gateway.calls and not (await send())["claimed"]
        raw = await pool.fetchval("SELECT parts FROM chat_messages WHERE id=$1 AND thread_id=$2", mid, tid)
        assert plain_chat._plain(plain_chat._parts(st.sealer, raw)) == text
        assert await pool.fetchval("SELECT unread_at IS NOT NULL FROM chat_threads WHERE id=$1", tid)
        record = await pool.fetchrow(
            """SELECT status, last_status, last_error, attempts FROM push_deliveries
               WHERE dedupe_key='her:'||$1::bigint::text||':'||endpoint_id::text""", mid)
        if case in ("mute", "retry", "sibling", "fresh", "late_mute"):
            assert result["dropped"] == 1 and record["status"] == "dropped"
            assert record["last_error"] == "owner_muted_follow_up" and record["attempts"] == int(case == "retry")
            assert [a["message_id"] for a in wire] == ([newer] if newer else [mid] if case == "retry" else [])
            assert (desk is None) == (not newer)
        else:
            assert [a["message_id"] for a in wire] == [mid]
            assert record["status"] == "sent" and record["last_status"] == 200
            assert (desk is None) == (case == "sent")
        if case == "fresh":
            clear = await ac.post(f"/api/heart/concerns/{cid}", json={"mark": "clear"})
            assert clear.status_code == 200
            changed = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=cid, next_look="5m",
                                                       view="新的合成展签已经到达")
            assert changed["ok"]
            new = await wake(cid, "新展签到了，尺寸有变化。")
            assert (await send())["sent"] == 1 and [a["message_id"] for a in wire] == [new]
            assert (await ac.post("/api/say/her", json={})).json()["offer"]["line"] == "新展签到了，尺寸有变化。"
            assert not (await send())["claimed"]
