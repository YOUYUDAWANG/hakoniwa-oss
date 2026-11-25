"""桥的忙碌标记（2026-11-15 审查第 6 条）。

nijika_bridge.complete_task 对已经结过案的任务提前返回，清 busy_run_id / busy_task_id 的代码在后面；
服务端判超时（brain/runner.py）只改 inbox 和 run，不清标记。桥后来再来结案时标记一直挂着，后面的对话都当她还在忙。
"""

from __future__ import annotations

import pytest

from hakoniwa import nijika_bridge
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_busy_marker_is_cleared_when_an_already_closed_task_completes(pool, clean, settings):
    """回归第 6 条：服务端判了超时（任务已经结案），桥后来再来结案时提前返回，忙碌标记一直挂着。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="在吗")
        await c.execute("UPDATE nijika_inbox SET bridge_status='error', error='超时' WHERE id=$1", tid)
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$1 WHERE id=1", tid)
    out = await nijika_bridge.complete_task(pool, sealer, None, {"task_id": tid, "status": "done", "reply": "来啦"})
    assert out["already_complete"] is True
    async with pool.acquire() as c:
        st = await c.fetchrow("SELECT busy_task_id, busy_run_id FROM nijika_bridge_state WHERE id=1")
        assert st["busy_task_id"] is None and st["busy_run_id"] is None
        # 指着别的任务的标记不动
        tid2 = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="还在吗")
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$1 WHERE id=1", tid2)
    await nijika_bridge.complete_task(pool, sealer, None, {"task_id": tid, "status": "done", "reply": "来啦"})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT busy_task_id FROM nijika_bridge_state WHERE id=1") == tid2


@pytest.mark.asyncio(loop_scope="session")
async def test_server_side_timeout_also_clears_the_busy_marker(pool, clean, settings, monkeypatch):
    """服务端判对话超时（brain/runner.py 的 _watch_bridge_task）时，也清掉还指着这一轮的忙碌标记：
    桥一直不来结案时，观测台不再一直显示「思考中」（2026-11-15 后端整改会话交过来的第 4 件）。"""
    from datetime import time

    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]), clock=time(10, 0))
    async with pool.acquire() as c:
        run = await c.fetchval("INSERT INTO butler_runs(job, trigger, status) VALUES ('ask', 'owner', 'running') RETURNING id")
        tid = await nijika_bridge.enqueue_task(c, brain.sealer, task_kind="user_chat", prompt="在吗", run_id=run)
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$1, busy_run_id=$2 WHERE id=1", tid, run)

    async def stalled(*_a, **_k):
        return "stalled"

    monkeypatch.setattr(nijika_bridge, "watch_task", stalled)
    await brain._watch_bridge_task(run, tid)
    async with pool.acquire() as c:
        st = await c.fetchrow("SELECT busy_task_id, busy_run_id FROM nijika_bridge_state WHERE id=1")
        assert st["busy_task_id"] is None and st["busy_run_id"] is None
        assert await c.fetchval("SELECT status FROM butler_runs WHERE id=$1", run) == "failed"
