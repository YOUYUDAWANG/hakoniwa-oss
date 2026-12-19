"""An owner steer is not part of the original quote, even after the frontend acknowledges it."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, nijika_bridge as bridge, nijika_mcp, plain_chat, server
from test_bg_control import HER, _claim, _ctl
from test_plain_chat import Gateway, chat_clean, newest_job, read, running, say, until


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("stage", ["pending", "delivered", "acked", "legacy", "butler_legacy", "prior", "unrelated"])
async def test_same_turn_steer_is_not_a_new_background_order(pool, chat_clean, settings, monkeypatch, stage):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        st = server.state
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            tid = await chat_main.ensure_main_thread(c, st.sealer)
        task = "核对纸船彩稿"
        action = say(ac, tid, "请后台核对纸船彩稿。")
        await until(lambda: plain_chat._jobs and newest_job().run_id)
        job = newest_job()
        turn = (await bridge.poll_and_claim(pool, st.sealer, host="lab", wait_sec=0, lane="chat"))["task"]
        assert turn["run_id"] == job.run_id and turn["context"]["main_thread"]
        ids = {"task_id": turn["task_id"], "run_id": job.run_id}
        monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: {**ids, "lane": "chat"})

        async def submit(goal=task):
            return await nijika_mcp.nijika_subconscious_op(st, HER, task=goal)

        async def jobs():
            return await pool.fetch("SELECT * FROM nijika_inbox WHERE sender='subconscious' AND origin_run_id=$1",
                                    job.run_id)

        if stage == "unrelated":
            # Neither another turn nor failed, older or external receipts are evidence of this owner's steer.
            await pool.execute("""INSERT INTO audit_log(at,actor,action,params,result,ok)
                SELECT ts,actor,'chat_steer',jsonb_build_object('run',rid),'{"ok":true}',ok FROM (VALUES
                    (now(),'owner:dev',$1::bigint+1,true),(now(),'owner:dev',$1,false),
                    (now(),'key:other',$1,true),(now()-interval '1 day','owner:dev',$1,true)) AS x(ts,actor,rid,ok)""",
                job.run_id)
            assert (await submit())["ok"] and (await submit())["deduplicated"]
            assert len(await jobs()) == 1
        else:
            if stage == "prior":
                previous = await submit()
                assert previous["ok"]
            tail = "先停下。" if stage == "delivered" else "只看黑白稿，不要发出去。"
            url = (f"/api/butler/runs/{job.run_id}/steer" if stage == "butler_legacy"
                   else f"/api/chat/messages/{job.message_id}/steer")
            assert (await ac.post(url, json={"text": tail})).status_code == 200
            if stage != "pending":
                reply = await bridge.apply_progress(pool, st.brain, {
                    **ids, "steer_ack_mode": not stage.endswith("legacy"), "tool_start": {"tool": "fixture"}})
                assert reply["steer_text"] == tail
                if stage in ("acked", "prior"):
                    ack = await bridge.apply_progress(pool, st.brain, {
                        **ids, "steer_ack_mode": True, "acked_steer": tail, "tool_done": {"tool": "fixture"}})
                    assert not ack.get("steer_text")
            pending = await pool.fetchval("SELECT pending_steer FROM butler_runs WHERE id=$1", job.run_id)
            assert pending == ("" if stage.endswith("legacy") else tail)
            if pending:
                await pool.execute("DELETE FROM audit_log WHERE action='chat_steer' AND params->'run'=to_jsonb($1::bigint)",
                                   job.run_id)  # The locked run alone must suffice, even before a receipt is written.
            before = await jobs()
            refused = await submit()
            assert not refused["ok"] and not refused["created"] and refused["reason"] == "turn_steered"
            assert "task_id" not in refused and tail not in str(refused)
            assert not (await submit("不同的摘要"))["ok"] and await jobs() == before
            if stage == "prior":
                assert refused["existing_task_id"] == previous["task_id"]
                assert (await _ctl(st, "amend", previous["task_id"], tail))["goal_rev"] == 2
                leased = await _claim(pool, st.sealer)
                assert leased["task_id"] == previous["task_id"] and tail in leased["prompt"]
            else:
                assert not before and await _claim(pool, st.sealer) is None
        await bridge.complete_task(pool, st.sealer, st.brain, {**ids, "status": "done", "reply": "合成对照。"})
        await read(action)
        assert not gw.calls
