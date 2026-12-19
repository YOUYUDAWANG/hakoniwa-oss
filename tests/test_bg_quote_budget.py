"""A partial quote cannot stand for the owner's request. Synthetic handoffs only."""
from types import SimpleNamespace

import pytest

from hakoniwa import nijika_bridge as bridge, nijika_mcp
from hakoniwa.seal import Sealer
from test_bg_control import HER, _claim
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("size,tail", [
    (799, "只看附件，不许发出去。"),
    (800, "最后改口：只核对清晨版。"),
    (801, "不许改原稿。"),
    (850, "只是想知道能否做到，不要派给后台。"),
    (900, "最后改口：只核对清晨版。"),
])
async def test_complete_quote_or_no_new_job(pool, clean, settings, monkeypatch, size, tail):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    task = "核对纸船海报"
    quote = task + "🗒" * (size - len(task) - len(tail)) + tail
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, front = await _owner(c, st, tid, quote)
    monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: {"run_id": rid, "task_id": front, "lane": "chat"})

    async def submit():
        return await nijika_mcp.nijika_subconscious_op(st, HER, task=task)

    first, again = await submit(), await submit()
    jobs = await pool.fetch("SELECT * FROM nijika_inbox WHERE sender='subconscious'")
    if size > 800:
        assert not jobs and first == again and not first["ok"] and "task_id" not in first
        assert "未新建" in first["error"] and "完整交接" in first["error"] and tail not in str(first)
        assert await _claim(pool, st.sealer) is None
        assert st.sealer.open(await pool.fetchval("SELECT input FROM butler_runs WHERE id=$1", rid)) == quote
        return

    assert len(jobs) == 1 and again["deduplicated"] and again["task_id"] == first["task_id"]
    job = await _claim(pool, st.sealer)
    assert job["task_id"] == first["task_id"] and f"「{quote}」" in job["prompt"]
    assert job["context"]["origin_message_id"] == mid and job["context"]["origin_run_id"] == rid
    if size == 800:
        # Reconstruct a legacy job containing only the first 800 chars of a longer input.
        before = await pool.fetchrow("SELECT * FROM nijika_inbox WHERE id=$1", job["task_id"])
        await pool.execute("UPDATE butler_runs SET input=$2 WHERE id=$1", rid, st.sealer.seal(quote + "改成夜景。"))
        retry = await submit()
        assert not retry["ok"] and "已有同一任务" in retry["error"] and "不能确认" in retry["error"]
        assert "改成夜景" not in str(retry)
        assert await pool.fetch("SELECT * FROM nijika_inbox WHERE sender='subconscious'") == [before]
