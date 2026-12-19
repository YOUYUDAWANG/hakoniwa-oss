"""Question reply → owner turn → exact background receipt. All data and workers are synthetic."""
import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, chat_main, plain_chat, confirm_cards, http_core, nijika_bridge as bridge
from test_bg_control import _dispatch
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, new_thread, running, until_db  # noqa: F401
from test_workshop_origin_recall import _owner


@asynccontextmanager
async def _answer(pool, settings, monkeypatch, *, main=False):
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "enqueue_decide_sync", AsyncMock())
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway, owner=False) as client:
        st = http_core.state
        monkeypatch.setattr(st.brain, "_kick_chat_title", lambda *args: None)
        client.cookies.set("hk_session", await _owner_session(pool, settings))
        client.headers["Origin"] = st.settings.origin
        await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0)
        if main:
            async with pool.acquire() as c:
                tid = await chat_main.ensure_main_thread(c, st.sealer)
        else:
            tid = await new_thread(client)
            await pool.execute("UPDATE chat_threads SET title=$1 WHERE id=$2", st.sealer.seal("封面原对话"), tid)
        async with pool.acquire() as c:
            _, first, _ = await _owner(c, st, tid, "原始问题")
            await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE origin_thread_id=$1", tid)
            await c.execute("UPDATE butler_runs SET status='done' WHERE origin_thread_id=$1", tid)
            card = await confirm_cards.create(
                c, st.sealer, run_id=first, key="ask:synth", mode="suggested", kind="叩问", title="选哪张图？",
                why="只做一张封面", action={"type":"inquire", "options":["纸月", "夜景"]}, status="open")
        result = (await client.post(f"/api/butler/items/{card}/reply", json={"answer":"纸月"})).json()
        assert result["thread"] == tid
        run = result["run"]
        task = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
        assert task["run_id"] == run and "纸月" in task["prompt"] and "只做一张封面" in task["prompt"]
        yield st, client, result, task, first
        assert not gateway.calls


@pytest.mark.asyncio(loop_scope="session")
async def test_answer_receipt_follows_its_own_turn_without_repeating_or_dispatching(pool, chat_clean, settings, monkeypatch):
    async with _answer(pool, settings, monkeypatch) as (st, client, result, task, first):
        tid, card, run = result["thread"], result["item"]["id"], result["run"]
        bg = await _dispatch(st, monkeypatch, run, task["task_id"], "只做一张纸月封面")
        await bridge.complete_task(pool, st.sealer, None, {"task_id":task["task_id"], "run_id":run,
                                                         "status":"done", "reply":"回主聊再说一次。"})
        async with pool.acquire() as c:
            await until_db(c, "SELECT status='done' FROM chat_messages WHERE run_id=$1", run)
        async def history():
            messages = (await client.get(f"/api/chat/threads/{tid}?limit=20")).json()["messages"]
            assert all("card_followup" not in m for m in messages[:-1])
            assert {"type":"text", "text":"回主聊再说一次。"} in messages[-1]["parts"]
            return messages[-1].get("card_followup")

        count = await pool.fetchval("SELECT count(*) FROM nijika_inbox")
        async def read():
            data = (await client.get(f"/api/butler/runs/{run}")).json()
            assert data["answer"] == "回主聊再说一次。"
            return data.get("card_followup")
        assert await read() == {"item_id":card, "line":"还在排队。"}
        assert await history() == "还在排队。"
        await pool.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", bg)
        expected = {"item_id":card, "line":"已接手，还没收到结果。"}
        assert await read() == expected
        events = (await client.get(f"/api/butler/runs/{run}/events")).text
        data = next(json.loads(v.split("data: ",1)[1]) for v in events.split("\n\n") if v.startswith("event: run\n"))
        assert data["card_followup"] == expected
        # Invalidate the link on either side: no last-known positive state leaks through.
        for qid in (task["task_id"], bg):
            payload = await pool.fetchval("SELECT payload FROM nijika_inbox WHERE id=$1", qid)
            await pool.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                                  WHERE id=$1""", qid)
            assert await read() is None
            assert await history() is None
            await pool.execute("UPDATE nijika_inbox SET payload=$2 WHERE id=$1", qid, payload)
            assert await read() == expected
        for control, line in [
            ({"goal_rev":2}, "已记录改口。已接手，还没收到结果。"),
            ({"cancel_requested":True}, "已要求停止，还没收到停止回执。"),
        ]:
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{control}',$2) WHERE id=$1", bg, control)
            assert await history() == line
        for state, receipt, line in [
            ("done", {"state":"completed", "stop_requested":True}, "没能停下，这次执行已经结束，成果待核实。"),
            ("done", {"state":"completed"}, "执行已结束，成果待核实。原件尚未核对。"),
            ("done", {}, "执行已结束，成果待核实。原件尚未核对。"),
            ("cancelled", {"state":"not_started"}, "已取消，没有执行。"),
            ("done", {"state":"completed","stale":True}, "改口没赶上，这次交回的还是旧版。"),
            ("error", {}, "暂时无法确认结果。"),
        ]:
            await pool.execute("""UPDATE nijika_inbox SET bridge_status=$2,payload=jsonb_set(payload,'{control}',$3)
                                  WHERE id=$1""", bg, state, {"receipt":receipt})
            assert await read() == {"item_id":card, "line":line}
            assert await history() == line
        await pool.execute("UPDATE nijika_inbox SET origin_run_id=$2 WHERE id=$1", bg, first)
        assert await read() is None
        assert await history() is None
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox") == count


@pytest.mark.asyncio(loop_scope="session")
async def test_card_live_before_answer_finishes(pool, chat_clean, settings, monkeypatch, tmp_path):
    async with _answer(pool, settings, monkeypatch) as (st, client, reply, task, _):
        run, tid = reply["run"], reply["thread"]
        initial = (await client.get(f"/api/chat/threads/{tid}?limit=40")).json()
        last = initial["messages"][-1]
        assert last["status"] == "streaming" and "card_followup" not in last
        url = f"/api/chat/messages/{last['id']}/events?after=0"
        job = plain_chat._live_job(last["id"])
        stream = asyncio.create_task(client.get(url))
        async with asyncio.timeout(3):
            while not job.subscribers:
                await asyncio.sleep(.01)
        bg = await _dispatch(st, monkeypatch, run, task["task_id"], "只做一张纸月封面")
        await pool.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", bg)
        count = await pool.fetchval("SELECT count(*) FROM nijika_inbox")
        await bridge.complete_task(pool, st.sealer, None, {"task_id":task["task_id"], "run_id":run,
                                                         "status":"done", "reply":"请到主对话再说一遍。"})
        raw = (await asyncio.wait_for(stream, 5)).text
        events = (await client.get(f"/api/butler/runs/{run}/events")).text
        snap = next(json.loads(v.split("data: ",1)[1]) for v in events.split("\n\n") if v.startswith("event: run\n"))
        expected = snap["card_followup"]["line"]
        assert expected == "已接手，还没收到结果。"
        # For the network-denied browser harness: synthetic replies only, not a second thread fetch.
        (tmp_path / "live.json").write_text(json.dumps(dict(reply=reply, initial=initial, stream=raw, events=events)))

        def terminal(sse):
            frames = [json.loads(f.split("data: ", 1)[1])["message"] for f in sse.split("\n\n") if "event: done\n" in f]
            assert len(frames) == 1 and frames[0]["id"] == last["id"]
            assert {"type":"text","text":"请到主对话再说一遍。"} in frames[0]["parts"]
            return frames[0].get("card_followup")

        assert terminal(raw) == expected
        assert "card_followup" not in job.terminal[1]  # never cache a privileged projection
        await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", bg)
        assert terminal((await client.get(url)).text) is None
        await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','false') WHERE id=$1", bg)
        plain_chat._forget(job)
        assert terminal((await client.get(url)).text) == expected
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox") == count


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("state", ["done", "error", "cancelled"])
async def test_card_live_without_evidence_preserves_exact_terminal(pool, chat_clean, settings, monkeypatch, state):
    async with _answer(pool, settings, monkeypatch) as (st, client, reply, task, _):
        run = reply["run"]
        mid = await pool.fetchval("SELECT id FROM chat_messages WHERE run_id=$1", run)
        job = plain_chat._live_job(mid)
        await bridge.complete_task(pool, st.sealer, None, {"task_id":task["task_id"], "run_id":run, "status":state,
            "reply":"请说明另一张图的要求。" if state == "done" else "", "error":"" if state == "done" else "合成未完成"})
        await asyncio.wait_for(job.settled.wait(), 5)
        events = (await client.get(f"/api/chat/messages/{mid}/events")).text
        assert job.terminal[1] in events and "card_followup" not in events
