"""ref: source 只限定来源，不能代替原话；失效的前台回合也不能退回旧版裸编号读取。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from hakoniwa import http_core, mcp_tools, nijika_bridge as bridge, t3_chat_bridge as launch
from test_bg_control import HER
from test_desk_dispatch_access import _ask, _state
from test_dispatch_recall import _turn
from test_plain_chat import Gateway, new_thread, running
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_source_is_not_an_anchor(pool, clean, settings, monkeypatch):
    gateway = Gateway()
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac:
        tid, other = await new_thread(ac), await new_thread(ac)
        st = SimpleNamespace(pool=pool, sealer=http_core.state.sealer, settings=settings)
        monkeypatch.setattr(mcp_tools, "_state", st)
        async with pool.acquire() as c:
            async def synthetic_bg(thread):
                mid, run = await _turn(c, st.sealer, thread, "同名研究，后台")
                task = await bridge.enqueue_task(
                    c, st.sealer, task_kind="agent_note", sender="subconscious", job="subconscious",
                    prompt="查清或办妥：\n同名研究", context={
                        "user_origin": True, "tell_thread": thread, "origin_run_id": run,
                        "origin_message_id": mid, "_caller_scopes": ["sealed"]})
                await c.execute("UPDATE nijika_inbox SET bridge_status='done',reply=$2 WHERE id=$1",
                                task, st.sealer.seal("合成研究回报"))
                return mid, task

            bm, bid = await synthetic_bg(tid)
            fm, fid = await synthetic_bg(other)
            wm, _, origin = await _owner(c, st, tid, "同名研究，工坊")
            await launch.reserve_start_receipt(st, origin, "attempt", "dev", "离线", "同名研究",
                                               watch={"origin": "chat", "tell_thread": tid})
            await launch.record_start_receipt(st, origin, "attempt", {"outcome": "failed"})
            await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", origin)
            selected = await c.fetchval("""INSERT INTO butler_items(key, kind, mode, title, status)
                VALUES ('pending','叩问','suggested',$1,'open') RETURNING id""", st.sealer.seal("同名研究"))
            with monkeypatch.context() as turn:
                ask, task = await _ask(c, st, tid, selected, turn)
            request = Request({"type": "http", "state": {"principal": HER}, "headers": []})
            ctx = SimpleNamespace(request_context=SimpleNamespace(request=request, meta={
                "bridge_task_id": task, "bridge_run_id": ask, "bridge_lane": "chat"}))

            async def status(**kwargs):
                token = bridge.set_mcp_turn_meta(None)
                try:
                    return await mcp_tools.hakoniwa_subconscious(ctx, op="status", **kwargs)
                finally:
                    bridge.reset_mcp_turn_meta(token)

            before = await _state(c)
            for src, mid in [("background", bm), ("workshop", wm)]:
                for title in ("", "同名研究"):
                    assert (await status(source=src, task=title))["match"] == "not_found"
                chosen = await status(source=src, origin_message_id=mid)
                assert chosen["match"] == "unique" and chosen["origin"]["origin_message_id"] == mid
            assert (await status(task_id=bid))["match"] == "unique"
            assert (await status(task_id=fid))["match"] == "not_found"
            assert (await status(source="background", origin_message_id=fm))["match"] == "not_found"
            await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                               WHERE id=ANY($1::bigint[])""", [bid, origin])
            for args in ({"task_id": bid}, {"source": "background", "origin_message_id": bm},
                         {"source": "workshop", "origin_message_id": wm}):
                assert (await status(**args))["match"] == "not_found"
            # 原会话还在，但提问轮已取消。不能退回按旧编号直读，尤其不能带出另一会话的摘要。
            assert await st.brain.cancel(ask)
            for stale in (bid, fid):
                result = await status(task_id=stale)
                assert not result.get("ok") or result.get("match") == "not_found"
                assert not {"kept_summary", "receipt", "origin"}.intersection(result)
            assert await _state(c) == before and not gateway.calls
            bridge._push_told.assert_not_awaited()
            bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
