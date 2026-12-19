"""Scheduled follow-up and independent proactive message, same words. Synthetic and intercepted only."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, confirm_cards, hands, http_core, nijika_bridge as bridge, nijika_mcp
from hakoniwa.brain import schedule
from test_dispatch_recall import _item
from test_follow_up import _chat_turn, HER, NOW
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", ["none", "self", "revoked", "rescheduled", "mixed", "wrong_run", "wrong_concern",
                                    "wrong_slot", "revised", "stopped", "duplicate", "same_event", "new_slot"])
async def test_follow_up_cannot_inherit_another_message_check(pool, chat_clean, settings, monkeypatch, change):
    gateway, push = Gateway(), AsyncMock()
    event = AsyncMock(return_value={"event": "fixture", "routed": ["synthetic"]})
    monkeypatch.setattr(bridge, "_push_told", push)
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac, pool.acquire() as c:
        st = http_core.state
        monkeypatch.setattr(st.brain, "now_fn", lambda: NOW)
        monkeypatch.setattr(st.brain, "loop", SimpleNamespace(event=event))
        tid, front = await _chat_turn(pool, st.sealer, "稍后核对合成目录。")
        ids = []
        for i, origin in enumerate(("user", "self"), 1):
            out = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", key=f"paper:{origin}", origin=origin,
                                                      title="合成目录", next_look=f"{i * 5}m")
            ids.append(out["concern"]["id"])
        await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", front)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL WHERE id=1")

        mids = []
        for i, cid in enumerate(ids, 1):
            [(due, rid)] = await schedule.follow_ups(st.brain, NOW + timedelta(minutes=i * 5))
            task = (await bridge.poll_and_claim(pool, st.sealer, host="test", lane="bg", wait_sec=0))["task"]
            assert due == cid and task["context"]["concern_id"] == cid and task["run_id"] == rid
            if i == (2 if change == "self" else 1):
                tok = bridge.set_mcp_turn_meta({"task_id": task["task_id"], "lane": "bg", "run_id": rid})
                try:
                    dispatch = await nijika_mcp.nijika_dispatch_op(
                        st, HER, op="dispatch", project="合成", task="核对合成目录",
                        to="macmini-shop", mode="check",
                        title="合成目录", concern_key="paper:self" if change == "self" else "paper:user")
                    assert dispatch["ok"] and dispatch["run_id"] == rid, dispatch
                    iid = dispatch["item"]
                finally:
                    bridge.reset_mcp_turn_meta(tok)
            await bridge.complete_task(pool, st.sealer, st.brain,
                {"task_id": task["task_id"], "run_id": rid, "status": "done", "reply": "核对动作已结束。"})
            row = await c.fetchrow("""SELECT m.id,l.tell_class,l.subject_key
                FROM chat_messages m JOIN her_reach_log l ON l.message_id=m.id WHERE m.run_id=$1 AND m.thread_id=$2""", rid, tid)
            assert row["tell_class"] == ("reply_back" if i == 1 else "follow_up")
            mids.append(row["id"])
            assert row["subject_key"] == f"concern:{cid}"
        assert (await ac.put(f"/api/chat/messages/{mids[0]}/mark", json={"verdict": "got"})).is_success
        raw = await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", mids[0])

        async def reopen():
            messages = (await ac.get(f"/api/chat/threads/{tid}?limit=20")).json()["messages"]
            pair = [m for m in messages if m["id"] in mids]
            assert len(pair) == 2 and all(m["parts"][0]["text"] == "核对动作已结束。" for m in pair)
            assert "dispatch_check" not in pair[1] and "private_fixture" not in str(pair)
            assert pair[0]["mark"] == "got" and not pair[1].get("mark")
            return pair[0].get("dispatch_check")

        assert event.await_count == 1
        before = await reopen()
        assert await hands.save_report(c, st.sealer, event.await_args.kwargs["id"], "执行动作已结束。") == iid
        pending = await reopen()
        await c.execute("CREATE TEMP TABLE check_fixture (item_id bigint PRIMARY KEY)")
        await confirm_cards.attach_verify_spec(c, iid, [
            {"type": "sql_scalar", "name": "private_fixture", "op": "eq", "expected": 1,
             "sql": "SELECT count(*) FROM check_fixture WHERE item_id=$1", "params": [iid]}])
        assert not (await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid))["ok"]
        failed = await reopen()
        await c.execute("INSERT INTO check_fixture VALUES ($1)", iid)
        assert (await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid))["ok"]
        passed = await reopen()
        assert not gateway.calls and push.await_count == 2
        if change == "self":
            assert before is pending is failed is passed is None
            return
        assert "还没收到执行报告" in (before or "")
        assert "待核实" in (pending or "")
        assert "核验未通过" in (failed or "")
        assert "核验通过" in (passed or "")
        if change == "revoked":
            await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                               WHERE run_id=$1""", dispatch["run_id"])
        elif change == "rescheduled":
            await c.execute("UPDATE concerns SET next_look=now() + interval '1 day' WHERE id=$1", ids[0])
        elif change == "duplicate":
            await _item(c, st.sealer, dispatch["run_id"], "independent")
        elif change == "same_event":
            await _item(c, st.sealer, front, event.await_args.kwargs["id"])
        elif change == "new_slot":
            await c.execute("UPDATE concerns SET updated_at=now(), next_look=NULL WHERE id=$1", ids[0])
        elif change == "mixed":
            await c.execute("INSERT INTO hand_reports(item_id,hand,mode,body) VALUES ($1,'other','check',$2)",
                            iid, st.sealer.seal("另一份合成报告"))
        elif change == "wrong_run":
            await c.execute("UPDATE butler_items SET run_id=$2 WHERE id=$1", iid, front)
        elif change == "wrong_concern":
            await c.execute("UPDATE butler_items SET concern_key='paper:self' WHERE id=$1", iid)
        elif change == "wrong_slot":
            await c.execute("UPDATE her_reach_log SET delivery_key=delivery_key||'9' WHERE message_id=$1", mids[0])
        elif change == "revised":
            await c.execute("UPDATE butler_items SET exec=exec||jsonb_build_object('revise_count',1) WHERE id=$1", iid)
        elif change == "stopped":
            await c.execute("UPDATE concerns SET status='dropped',user_mark='mute' WHERE id=$1", ids[0])
        assert await reopen() == (passed if change == "none" else None)
        assert await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", mids[0]) == raw
        assert not gateway.calls and push.await_count == 2 and event.await_count == 1
