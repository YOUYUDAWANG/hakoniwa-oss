"""ref：台面未派单时，明确换题仍须从同一对话的有效原话取证。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control_tool, confirm_cards, dispatch_recall, nijika_bridge as bridge
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_desk_dispatch_access import _ask, _state
from test_dispatch_recall import _item, _turn


def _unavailable(reply):
    assert not reply.get("ok") or reply.get("match") == "not_found"
    assert not {"receipt", "origin", "choices", "summary", "artifacts", "kept_summary"}.intersection(reply)
    assert "原稿" not in str(reply)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("withdraw", ["cancel_ask", "private_source", "linked_elsewhere"])
async def test_explicit_origin_requires_live_read_authority(pool, clean, settings, monkeypatch, withdraw):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid, other = [await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id") for _ in range(2)]
        mid, origin = await _turn(c, st.sealer, tid, "复核蓝色原稿")
        item = await _item(c, st.sealer, origin, "old")
        outside, foreign = await _turn(c, st.sealer, other, "复核蓝色原稿")
        await _item(c, st.sealer, foreign, "elsewhere")
        private, hidden = await _turn(c, st.sealer, tid, "复核蓝色原稿", context='{"no_observe":true}')
        await _item(c, st.sealer, hidden, "hidden")
        later, follow = await _turn(c, st.sealer, tid, "收到")
        await c.execute("INSERT INTO butler_chat_items(run_id,item_id) VALUES($1,$2)", follow, item)
        if withdraw == "linked_elsewhere":
            _, linked = await _turn(c, st.sealer, tid, "另一张图")
            selected = await _item(c, st.sealer, linked, "separate")
        else:
            selected = await c.fetchval("""INSERT INTO butler_items(key,kind,mode,title,status)
                VALUES ('pending','叩问','suggested',$1,'open') RETURNING id""", st.sealer.seal("同名研究"))
        ask, _ = await _ask(c, st, tid, selected, monkeypatch)
        before = await _state(c)

        async def read(anchor=0, source="", query=""):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0,
                                                    origin_message_id=anchor, source=source, query=query)

        for source in ("", "dispatch"):
            for invalid in (outside, private, later):
                _unavailable(await read(invalid, source))
            for query in ("", "同名研究"):
                default = await read(source=source, query=query)
                if withdraw == "linked_elsewhere":
                    assert default["item_id"] == selected
                else:
                    _unavailable(default)
            reply = await read(mid, source)
            assert reply["match"] == "unique" and reply["item_id"] == item
            assert reply["thread_id"] == tid and reply["origin"]["origin_message_id"] == mid

        # 挂起真实查询的返回，用另一连接提交撤回，再放行；不能向调用方回传刚读到的原话。
        loaded, release = asyncio.Event(), asyncio.Event()
        original = dispatch_recall.read_candidate

        async def hold(*args, **kwargs):
            reply = await original(*args, **kwargs)
            assert reply["item_id"] == item
            loaded.set()
            await release.wait()
            return reply

        monkeypatch.setattr(dispatch_recall, "read_candidate", hold)
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            pending = group.create_task(read(mid))
            await loaded.wait()
            if withdraw == "cancel_ask":
                assert await st.brain.cancel(ask)
            else:
                await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1",
                                origin, st.sealer.seal('{"no_observe":true}'))
            release.set()
        _unavailable(pending.result())
        _unavailable(await read(mid, "dispatch"))
        assert before == await _state(c)
        bridge._push_told.assert_not_awaited()
        bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()


@pytest.mark.asyncio(loop_scope="session")
async def test_unreadable_selected_dispatch_cannot_turn_into_sibling_from_same_words(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, first = await _turn(c, st.sealer, tid, "复核蓝色原稿")
        selected = await _item(c, st.sealer, first, "first")
        # 重新生成回答保留同一个用户父消息；两次生成分别有自己的运行与派单。
        second = await c.fetchval("""INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id)
            SELECT job,trigger,model,input,status,origin_thread_id,origin_message_id FROM butler_runs
            WHERE id=$1 RETURNING id""", first)
        await c.execute("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id)
            SELECT thread_id,parent_id,role,speaker,parts,status,$2 FROM chat_messages WHERE run_id=$1""", first, second)
        sibling = await _item(c, st.sealer, second, "second")
        await _ask(c, st, tid, selected, monkeypatch)
        before = await _state(c)

        async def read(**kwargs):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0, **kwargs)

        assert (await read(origin_message_id=mid))["item_id"] == selected
        await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1",
                        first, st.sealer.seal('{"no_observe":true}'))
        choices, _ = await dispatch_recall.find_candidates(c, st.sealer, thread_id=tid,
                                                           current_message_id=0, origin_message_id=mid)
        assert [choice["item_id"] for choice in choices] == [sibling]
        _unavailable(await read(query="同名研究"))
        for source in ("", "dispatch"):
            _unavailable(await read(origin_message_id=mid, source=source))
        assert before == await _state(c)


@pytest.mark.asyncio(loop_scope="session")
async def test_same_origin_inquiry_is_not_its_dispatch_sibling(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, run = await _turn(c, st.sealer, tid, "复核蓝色原稿，另让我选图")
        await _item(c, st.sealer, run, "sibling")
        selected = await confirm_cards.create(
            c, st.sealer, run_id=run, key="ask:art", mode="suggested", kind="叩问", title="同名研究",
            why="", action={"type": "inquire", "options": ["纸月", "夜景"]}, status="open")
        old, origin = await _turn(c, st.sealer, tid, "另查红色原稿")
        other = await _item(c, st.sealer, origin, "other")
        await _ask(c, st, tid, selected, monkeypatch)
        before = await _state(c)

        async def status(anchor, source):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0,
                                                    origin_message_id=anchor, source=source)

        for source in ("", "dispatch"):
            # 选中项与派单来自同一条原话：重复这条消息号不是改问了另一个对象。
            _unavailable(await status(mid, source))
            assert (await status(old, source))["item_id"] == other
        assert await _state(c) == before
