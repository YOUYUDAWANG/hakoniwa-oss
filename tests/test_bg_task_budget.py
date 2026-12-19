"""An authored task can carry conditions absent from the current one-line follow-up."""
from unittest.mock import AsyncMock, Mock

import pytest

from hakoniwa import nijika_bridge as bridge
from test_bg_answer_handoff import _main
from test_plain_chat import chat_clean, done_message, read


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("size", [59, 5999, 6000, 6001, 6200])
async def test_task_budget_preserves_conditions_or_blocks(pool, chat_clean, settings, monkeypatch, size):
    async with _main(pool, settings, monkeypatch) as (st, _, tid, _, tool, send, finish):
        original, limit = "请拟一份叶脉展的开幕小卡。", "只要草稿，不对外发送"
        idle, condition = "晚饭换成鸡蛋卷。", "控制在三行内。"
        mid = None
        for line in (original + limit, idle):
            stream, turn = await send(line, mid)
            await finish(turn, "收到。")
            mid = done_message(await read(stream))["id"]
        stream, turn = await send(condition, mid)
        task = original + "🍃" * (size - len(original + limit)) + limit
        # Stop at the preparation boundary; never insert or claim a background job.
        with monkeypatch.context() as mp:
            capture = AsyncMock(return_value=451)
            mp.setattr(bridge, "enqueue_task", capture)
            mp.setattr(bridge, "notify_inbox_wakeup", Mock())
            result = await tool("subconscious", turn, task=" \n" + task + "　")
            if size <= 6000:
                assert result["ok"]
                capture.assert_awaited_once()
                prepared = capture.await_args.kwargs
                assert task in prepared["prompt"] and condition in prepared["prompt"] and idle not in prepared["prompt"]
                assert prepared["context"]["origin_message_id"] == turn["context"]["origin_message_id"]
                if size == 6000:
                    # Simulate an existing completed row keyed on the legacy 6000-character prefix.
                    prior = await pool.fetchval("""
                        INSERT INTO nijika_inbox(sender,content,task_kind,bridge_status,job,payload)
                        VALUES ('subconscious',$1,'agent_note','done','subconscious',$2) RETURNING id""",
                        st.sealer.seal("合成旧记录"), {"context": prepared["context"]})
                    repeat = await tool("subconscious", turn, task=task)
                    assert repeat["deduplicated"] and repeat["task_id"] == prior
                    clash = await tool("subconscious", turn, task=task + "改")
                    assert not clash["ok"] and "task_id" not in clash and "先核对" in clash["error"]
                    assert await pool.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", prior) == "done"
                    capture.assert_awaited_once()
            else:
                assert not result["ok"] and "task_id" not in result
                assert "6000" in result["error"] and "未新建" in result["error"] and original not in str(result)
                capture.assert_not_awaited()
        await finish(turn, "收到。")
        await read(stream)
        assert not await pool.fetchval(
            "SELECT EXISTS (SELECT FROM nijika_inbox WHERE sender='subconscious' AND bridge_status<>'done')")
