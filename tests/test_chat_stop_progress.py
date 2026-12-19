"""原话和聊天浮条读同一条停止请求；仅合成查办，不启动模型和通知。"""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import http_core, nijika_bridge as bridge
from test_bg_control import _claim, _ctl, _direct_status, _dispatch
from test_dispatch_recall import _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("final,outcome", [("cancelled", "partial"), ("done", "completed_before_stop"),
                                           ("done", "previous_goal")])
async def test_background_stop_progress_until_receipt(pool, settings, monkeypatch, chat_clean, final, outcome):
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    async with running(settings, monkeypatch, Gateway()) as ac:
        st = http_core.state
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            mid, rid = await _turn(c, st.sealer, tid, "查一下蓝图配色")
            await c.execute("UPDATE butler_runs SET status='running' WHERE id=$1", rid)
            qid = await bridge.enqueue_task(
                c, st.sealer, sender="owner", task_kind="user_chat", priority="urgent", run_id=rid,
                job="ask", prompt="查一下蓝图配色", context={"chat_thread_id": tid, "origin_message_id": mid, "actor": "owner:test"})
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", qid)
        bid = await _dispatch(st, monkeypatch, rid, qid, "合成配色")
        assert (await _claim(pool, st.sealer))["task_id"] == bid
        await bridge.apply_progress(pool, None, {"task_id": bid, "tool_done": {"id": "one", "tool": "synthetic"}})
        side_url = f"/api/chat/side?thread={tid}&collaboration=1"
        progress_url = f"/api/chat/threads/{tid}/messages/{mid}/progress"

        async def side_task():
            data = (await ac.get(side_url)).json()
            return next(t for t in data["tasks"] if t["id"] == f"subconscious:{bid}")

        assert (await side_task())["phase"] == "running"
        if outcome == "previous_goal":
            assert (await _ctl(st, "amend", bid, "改成红版"))["goal_rev"] == 2
        assert (await _ctl(st, "stop", bid))["state"] == "stopping"
        task = await side_task()
        progress = (await ac.get(progress_url)).json()["line"]
        assert "已要求停止" in progress
        assert task["status_text"] == progress and task["phase"] in ("waiting", "queued")

        await bridge.complete_task(pool, st.sealer, None, {"task_id": bid, "status": final, "reply": "留存合成配色。"})
        side = (await ac.get(side_url)).json()
        assert not any(t["id"] == task["id"] for t in side["tasks"])
        card = next(r for r in side["collaboration_receipts"] if r["id"] == f"receipt:{bid}")
        assert card["outcome"] == outcome
        assert card.get("stale_stop_requested") is (True if outcome == "previous_goal" else None)
        result = (await ac.get(progress_url)).json()
        if outcome == "previous_goal":
            rec = (await _direct_status(st, monkeypatch, bid))["receipt"]
            assert rec["latest_goal"] == "not_met_by_this_run" and rec["unconsumed_amend"] == "改成红版"
            for text in (result["line"], result["reply"], rec["meaning"]):
                assert "已记录叫停" in text and "不是停止确认" in text
                assert "旧" in text or "改目标之前" in text
            # Neither another completion nor a late cancellation can replace the first receipt.
            for status in ("done", "cancelled"):
                duplicate = await bridge.complete_task(pool, st.sealer, None, {
                    "task_id": bid, "status": status, "reply": "迟到的不同版本。"})
                assert duplicate["already_complete"] and (await ac.get(progress_url)).json() == result
        else:
            assert ("中途停下" if final == "cancelled" else "没能停下") in result["line"]
            assert "不是停止确认" not in result["reply"]
