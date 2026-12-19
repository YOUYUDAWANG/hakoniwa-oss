"""An inbox launch is evidence of an attempt, not of a task or user delivery."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control_tool, commission_recall, nijika_bridge, t3_chat_bridge as receipt, workshop_recall, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner
from test_bg_control import HER

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_launch_attempt_without_thread_is_not_delivery(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, _, task = await _owner(c, st, tid, "补画合成封面")
        cur, run, front = await _owner(c, st, tid, "后来呢")
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta",
                            lambda: {"run_id": run, "task_id": front, "lane": "chat"})
        watch = {"origin": "chat", "tell_thread": tid}

        async def read():
            async with c.transaction(readonly=True):
                return await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=cur,
                                                    query="合成封面")

        await receipt.reserve_start_receipt(st, task, "z", "dev", "项目", "封面", watch=watch)
        await receipt.record_start_receipt(st, task, "z", {"environment": "", "fallback": True, "outcome": "failed"})
        assert await receipt.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE job='start_receipt'")
        got = await read()
        assert got["match"] == "unique" and got["origin"]["origin_message_id"] == mid
        assert got["status"] == "launch_failed" and got["launch_scope"] == "attempt"
        assert not got["artifacts"] and not got["delivery_message_id"] and not got["release_verified"]
        assert got["verification"] == "missing" and not got["origin"]["workshop_thread_id"]
        assert got["notice_delivery"] == "unconfirmed" and not got["origin"]["environment"]
        by_origin = await bg_control_tool.control_op(st, HER, op="status", task_id=0, origin_message_id=mid)
        # An explicit original is already disambiguated. The free-text lookup
        # must still warn against using its result for another request.
        assert {k: v for k, v in by_origin.items() if k != "guidance"} == {k: v for k, v in got.items() if k != "guidance"}
        assert "不证明另一句同名请求已接手" in got["guidance"]
        assert "不证明另一句同名请求已接手" not in by_origin["guidance"]
        assert "不等于用户已读" in by_origin["guidance"]
        # Reconciliation updates the same reservation, not every item from this owner turn.
        await receipt.record_start_receipt(st, task, "z", {"environment": "dev", "thread_id": "resolved"})
        bound = await read()
        assert bound["origin"]["workshop_thread_id"] == "resolved" and bound["status"] == "unconfirmed"
        assert await receipt.register_start_watch(st, task, "z", env_id="dev", thread_id="resolved",
                                                  title="封面", **watch)
        registered = (await workshop_state._load_nijika_watches(c))["dev:resolved"]
        callback = dict(env_id="dev", env_label="隔离", thread_id="resolved", project="项目", title="封面",
                        status="completed", summary="合成自述", detail_excerpt="合成自述", watch=registered,
                        sig="completed:one", run_id="run-one")
        assert await receipt.wake_nijika_for_t3_watch(st, **callback)
        assert not await receipt.wake_nijika_for_t3_watch(st, **callback)
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='t3_watch_update'") == 1
        completed = await read()
        assert completed["status"] == "completed" and completed["verification"] == "missing"
        assert not completed["artifacts"] and not completed["delivery_message_id"]
        assert not (await workshop_recall.read_candidate(c, st.sealer, got["origin"], thread_id=tid))["ok"]
        await receipt.reserve_start_receipt(st, task, "parallel", "dev", "另一个项目", "音效", watch=watch)
        assert (await read())["match"] == "ambiguous"
        other = await bg_control_tool.control_op(st, HER, op="status", task_id=0, query="音效")
        assert other["status"] == "launch_unconfirmed" and not other["artifacts"]
