"""One owner dispatch with two reports: delivery should not roll back on slow callbacks."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import confirm_cards, dispatch_recall, hands, http_core, nijika_bridge
from test_butler import OWNER
from test_dispatch_recall import _item, _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["reverse", "equal_clock", "verified", "normal", "silent", "other", "failed"])
async def test_callback_does_not_resurface_superseded_report(pool, chat_clean, settings, monkeypatch, case):
    push = AsyncMock()
    monkeypatch.setattr(nijika_bridge, "_push_told", push)
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway) as ac, pool.acquire() as c:
        seal = http_core.state.sealer
        tid = await new_thread(ac)
        mid, rid = await _turn(c, seal, tid, "核对合成展签")
        iid = await _item(c, seal, rid, "first")
        second = await _item(c, seal, rid, "second") if case == "other" else iid
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")

        async def report(event, label):
            assert await hands.save_report(c, seal, event, label) == (second if event == "second" else iid)
            task = (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="bg"))["task"]
            return task["task_id"]

        async def finish(task, text, status="done"):
            args = {"task_id": task, "status": status, "reply": text}
            await nijika_bridge.complete_task(pool, seal, None, args)
            assert (await nijika_bridge.complete_task(pool, seal, None, args))["already_complete"]

        first = await report("first", "初版合成回报")
        if case == "normal":
            await finish(first, "初版")
        later = await report("second" if case == "other" else "first", "合成修正结果")
        if case == "equal_clock":
            await c.execute("UPDATE hand_reports SET created_at=now() WHERE item_id=$1", iid)
        if case == "verified":
            await confirm_cards.verify_dispatch(c, http_core.state.brain.env(), iid, "done", "以修正结果为准", OWNER)
        await finish(later, "（不打扰）" if case == "silent" else "修正结果", "error" if case == "failed" else "done")
        if case in ("reverse", "equal_clock", "verified"):
            response = await ac.get(f"/api/chat/threads/{tid}")
            assert "修正结果" in str(response.json()["messages"][-1])
            assert (await ac.get("/api/chat/unread")).json()["threads"] == 0
        if case != "normal":
            await finish(first, "初版")
        if case in ("reverse", "equal_clock", "verified"):
            assert (await ac.get("/api/chat/unread")).json()["threads"] == 0
        out = await dispatch_recall.read_candidate(c, seal, {"item_id": second, "origin_message_id": mid},
                                                   thread_id=tid)
        recent = await c.fetch("SELECT m.id FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id "
                               "WHERE m.thread_id=$1 AND l.tell_class='reply_back' ORDER BY m.id", tid)
        assert [call.args[3]["message_id"] for call in push.await_args_list] == [r["id"] for r in recent]
        assert not gateway.calls
        assert len(recent) == push.await_count == (2 if case in ("normal", "other") else 1)
        assert await c.fetchval("SELECT count(*) FROM hand_reports WHERE item_id=ANY($1::bigint[])", [iid, second]) == 2
        if case in ("silent", "failed"):
            assert not out["delivery_message_id"]
        else:
            assert out["delivery_message_id"] == recent[0 if case == "other" else -1]["id"]
