"""ref: 未派卡不授权猜测；明确另查时，原话也不等于唯一委托。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from hakoniwa import hands, http_core, mcp_tools, nijika_bridge as bridge, workshop_state
from test_bg_control import HER
from test_desk_dispatch_access import _ask, _state
from test_dispatch_recall import _item
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("twins", [False, True])
async def test_switch_from_open_card_to_a_shared_owner_message(pool, chat_clean, settings, monkeypatch, twins):
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    gateway = Gateway()
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac, pool.acquire() as c:
        tid = await new_thread(ac)
        st = SimpleNamespace(pool=pool, sealer=http_core.state.sealer, settings=settings)
        monkeypatch.setattr(mcp_tools, "_state", st)
        seal = st.sealer
        mid, run, front = await _owner(c, st, tid, "复核蓝色原稿")
        await workshop_state.register_nijika_watch(st, env_id="lab", thread_id="blue", title="同名研究",
                                              tell_thread=tid, owner_task_id=front, sent="started")
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", front)
        await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", run)
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        items = {await _item(c, seal, run, "blue")}
        if twins:
            items.add(await _item(c, seal, run, "twin"))
        raw = b"synthetic blue original"
        await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                           VALUES('blue-doc',$1,'text/plain',$2,$3,'bridge_upload')""",
                        seal.seal("原稿.txt"), len(raw), seal.seal_bytes(raw))
        await hands.save_report(c, seal, "blue", "合成内部记录")
        post = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
        await bridge.complete_task(pool, seal, None, {"task_id": post["task_id"], "status": "done",
                                                      "reply": "合成稿：[查看](/api/chat/files/blue-doc)"})
        selected = await c.fetchval("""INSERT INTO butler_items(key,kind,mode,title,status)
                 VALUES ('waiting','叩问','suggested',$1,'open') RETURNING id""", seal.seal("同名研究"))
        with monkeypatch.context() as turn:
            ask, task = await _ask(c, st, tid, selected, turn, focus=selected)
        request = Request({"type": "http", "state": {"principal": HER}, "headers": []})
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=request, meta={
            "bridge_task_id": task, "bridge_run_id": ask, "bridge_lane": "chat"}))

        async def lookup(**kwargs):
            token = bridge.set_mcp_turn_meta(None)
            try:
                return await mcp_tools.hakoniwa_subconscious(ctx, op="status", **kwargs)
            finally:
                bridge.reset_mcp_turn_meta(token)

        before = await _state(c)
        for args in ({}, {"task": "同名研究"}, {"source": "workshop"}):
            assert (await lookup(**args))["match"] == "not_found"
        both = await lookup(origin_message_id=mid)
        assert both["match"] == "ambiguous" and not both["more"], both
        assert {r["source"] for r in both["choices"]} == {"workshop", "dispatch"}
        assert {r["item_id"] for r in both["choices"] if r["source"] == "dispatch"} == items
        assert "blue-doc" not in str(both)
        chosen = await lookup(origin_message_id=mid, source="dispatch")
        if twins:
            assert chosen["match"] == "ambiguous" and not chosen["more"]
            assert {r["item_id"] for r in chosen["choices"]} == items
            assert "blue-doc" not in str(chosen)
        else:
            assert chosen["match"] == "unique" and chosen["item_id"] in items
            file, = chosen["artifacts"]
            assert chosen["delivery_message_id"] and (await ac.get(file["url"])).content == raw
        assert (await lookup(source="workshop", origin_message_id=mid))["match"] == "unique"
        await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", front)
        for source in ("", "dispatch", "workshop"):
            blocked = await lookup(source=source, origin_message_id=mid)
            assert blocked["match"] == "not_found" and "blue-doc" not in str(blocked)
        assert await _state(c) == before and not gateway.calls
