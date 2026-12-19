"""Synthetic main-chat delegation through the actual admission, claim and delivery paths."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control, chat_main, growth, nijika_bridge as bridge, nijika_inner, nijika_mcp, plain_chat, workspaces
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def owner(st, tid, text, *, main=True):
    async with st.pool.acquire() as c:
        _, run, task = await _owner(c, st, tid, text)
        if main:
            await c.execute(
                """UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,main_thread}','true') WHERE id=$1""",
                task,
            )
    return {"run_id": run, "task_id": task, "lane": "chat", "session_id": "original"}


async def dispatch(st, meta, area, text="核算当前方案", **kwargs):
    token = bridge.set_mcp_turn_meta(meta)
    try:
        return await nijika_mcp.nijika_subconscious_op(st, HER, task=text, workspace=area, **kwargs)
    finally:
        bridge.reset_mcp_turn_meta(token)


async def test_delegation_all_areas(pool, clean, settings, monkeypatch):
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(sealer=seal, pool=pool, settings=settings)
    pushes = AsyncMock()
    monkeypatch.setattr(bridge, "_push_told", pushes)
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, seal)
    first = await owner(st, tid, "分析一下煤炉利润")
    jobs = {}
    for area in workspaces.LABELS:
        result = await dispatch(st, first, area)
        assert result["ok"] and result["workspace"] == area and result["tell_thread"] == tid
        assert result["state"] == "queued" and workspaces.LABELS[area] in result["note"]
        assert "核算当前方案" not in str(result)
        jobs[area] = result["task_id"]
    assert len(set(jobs.values())) == 7
    reused = await dispatch(st, first, "mercari")
    assert reused["deduplicated"] and reused["workspace"] == "mercari" and "state" not in reused
    follow = await owner(st, tid, "那涨价5%呢？")
    extra = await dispatch(st, follow, "mercari", "算涨价5%")

    async def claim(lane):
        return await bridge.claim_task(pool, seal, lane=lane)

    async def finish(job, reply):
        return await bridge.complete_task(
            pool, seal, None, {"task_id": job["task_id"], "status": "done", "reply": reply}
        )

    pair = await asyncio.gather(claim("delegated"), claim("subconscious"))
    assert {j["task_id"] for j in pair} == set(list(jobs.values())[:2])
    current = next(j for j in pair if j["task_id"] == jobs["mercari"])
    assert "mercari-review" in current["prompt"]
    assert "workspace_goal" not in current["context"]
    assert not current["persist_history"]
    assert not set(current["context"]) & {
        "pulse_header",
        "standing_notes",
        "memory_pack",
        "subconscious_session_id",
    }

    async def memo(job, text):
        token = bridge.set_mcp_turn_meta({"lane": "subconscious", "task_id": job["task_id"]})
        try:
            return await workspaces.record(st, text)
        finally:
            bridge.reset_mcp_turn_meta(token)

    assert (await memo(current, "仅煤炉底稿123"))["ok"]
    assert "仅煤炉底稿123" not in str(
        await pool.fetchval("select payload from nijika_inbox where id=$1", current["task_id"])
    )
    other = next(j for j in pair if j is not current)
    await memo(other, "仅eBay底稿789")
    await finish(other, "海外结论")
    for key in list(jobs)[2:]:
        job = await claim("delegated")
        assert job["task_id"] == jobs[key]
        assert "底稿789" not in job["prompt"] and "底稿123" not in job["prompt"]
        await finish(job, "结论" + key)
    # A second worker can't overtake the first calculation for the same area.
    assert await claim("subconscious") is None and await claim("delegated") is None
    await finish(current, "本次利润")
    await finish(current, "本次利润")
    with pytest.raises(PermissionError):
        await memo(current, "晚到笔记")
    second = await claim("delegated")
    assert second["task_id"] == extra["task_id"]
    assert all(x in second["prompt"] for x in ("本次利润", "仅煤炉底稿123", "涨价5%"))
    assert not any(x in second["prompt"] for x in ("海外结论", "仅eBay底稿789"))
    await finish(second, "调整后利润")
    assert pushes.await_count == 8
    async with pool.acquire() as c:
        data = await workspaces.recent(c, seal, "mercari")
        assert len(data["recent"]) == 2 and data["thread_id"] != tid
        assert await c.fetchval("select unread_at is null from chat_threads where id=$1", data["thread_id"])
        posted = "\n".join(
            seal.open(r["parts"])
            for r in await c.fetch("select parts from chat_messages where thread_id=$1", tid)
        )
        assert "底稿" not in posted and posted.count("本次利润") == 1 and "调整后利润" in posted
        assert await c.fetchval("select count(*) from chat_threads where pin_key is not null") == 1
    third = await owner(st, tid, "那如果再降一点？")
    async with pool.acquire() as c:
        hint = await workspaces.hint(c, third["run_id"])
        assert "上一轮委派领域为mercari。" in hint and "底稿" not in hint


async def test_personal_boundary(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(sealer=seal, pool=pool, settings=settings)
    async with pool.acquire() as c:
        main = await chat_main.ensure_main_thread(c, seal)
        side = await c.fetchval("insert into chat_threads default values returning id")
    meta = await owner(st, side, "只在这里说", main=False)
    assert not (await dispatch(st, meta, "mail"))["ok"]
    meta = await owner(st, main, "不要外传")
    assert not (await dispatch(st, dict(meta, lane="subconscious"), "finance"))["ok"]
    with pytest.raises(ValueError):
        await dispatch(st, meta, "private-other")
    with pytest.raises(PermissionError):
        await workspaces.record(st, "不允许")
    await pool.execute(
        """UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') where id=$1""",
        meta["task_id"],
    )
    assert not (await dispatch(st, meta, "research"))["ok"]
    assert not await pool.fetchval("select 1 from nijika_inbox where sender='subconscious'")


async def test_delegation_uses_only_current_same_area_experience(pool, clean, settings, monkeypatch):
    from hakoniwa import context_builder, growth

    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(sealer=seal, pool=pool, settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    async with pool.acquire() as c:
        main = await chat_main.ensure_main_thread(c, seal)
    goal = "请核对卖家回复并备好草稿"
    key = "lesson:mail:reply"
    method = "按卖家与会话核对回复，草稿要看保存结果。"
    for name, summary in ((key, method), ("lesson:finance:reply", "卖家回复草稿的财务经验")):
        assert (await nijika_mcp.nijika_dispatch_op(
            st, HER, op="learn", run_id=0, key=name, title="卖家", summary=summary, evidence="留在原件的详情",
        ))["ok"]

    async def run(area="mail", text=goal, amendment=""):
        meta = await owner(st, main, goal)
        job = await dispatch(st, meta, area, text)
        if amendment:
            async with pool.acquire() as c, c.transaction():
                assert (await bg_control.amend(c, job["task_id"], amendment))["ok"]
        item = await bridge.claim_task(pool, seal, lane="delegated")
        assert item["task_id"] == job["task_id"]
        assert "留在原件的详情" not in str(item) and "财务经验" not in str(item)
        assert "memory_pack" not in item["context"] and "workspace_goal" not in item["context"]
        await bridge.complete_task(pool, seal, None, {"task_id": item["task_id"], "status": "done", "reply": "已核对"})
        saved = await pool.fetchrow("SELECT payload::text, content FROM nijika_inbox WHERE id=$1", item["task_id"])
        assert method not in str(saved) and method not in seal.open(saved["content"])
        return item["prompt"]

    assert method in await run()
    mid = await pool.fetchval("SELECT max(id) FROM chat_messages WHERE thread_id=$1", main)
    async with pool.acquire() as c:
        assert await growth.set_mark(c, mid, "missed")
        mark = (await growth.recent_marks(c, seal))[0]
        assert mark["lesson_at_claim"] == key
        assert "留在原件" not in str(mark)
        assert (await growth.marks_block(c, seal))["not_landed"][0]["lesson_at_claim"] == key
        # 一句没懂不能归罪于某条经验。记录供复盘，绝不自己造出验收结论。
        assert not await c.fetchval("SELECT 1 FROM lesson_outcomes WHERE lesson_key=$1", key)
    assert method not in await run("engineering")
    assert method not in await run(text="查物流时效")
    assert method in await run(text="核实卖家那边的情况")
    assert method not in await run(amendment="不用管卖家了，查另一封信")
    for result, expected in (("failed", False), ("done", True), ("unclear", False)):
        await pool.execute("INSERT INTO lesson_outcomes(lesson_key, outcome) VALUES($1,$2)", key, result)
        assert (method in await run()) is expected
    await pool.execute("UPDATE butler_notes SET updated_at=now() WHERE key=$1", key)
    assert method in await run()
    async with pool.acquire() as c:
        prev = await c.fetchval("SELECT body FROM butler_notes WHERE key=$1", key)
        await c.execute("UPDATE butler_notes SET body=$1 WHERE key=$2", seal.seal(seal.open(prev) + "已换版"), key)
        assert "lesson_at_claim" not in (await growth.recent_marks(c, seal))[0]
        await context_builder.set_mode(c, "shadow")
    assert method not in await run()


async def test_feedback_uses_original_request_when_background_reply_arrives_late(pool, clean, settings, monkeypatch):
    """后台结果晚到时，成长复盘仍回看发起这项委托的原话。"""
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(sealer=seal, pool=pool, settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    async with pool.acquire() as c:
        main = await chat_main.ensure_main_thread(c, seal)
    goal = "请核对卖家回复并备好草稿"
    meta = await owner(st, main, goal)
    result = await dispatch(st, meta, "mail", goal)
    job = await bridge.claim_task(pool, seal, lane="delegated")
    # 用户在后台完成前又说了别的，结果消息会接在这句后面。
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1,'user','user',$2,'done')",
            main, plain_chat._seal_parts(seal, [{"type": "text", "text": "先记着，别现在发出去"}]),
        )
    await bridge.complete_task(pool, seal, None, {"task_id": job["task_id"], "status": "done", "reply": "卖家回了，草稿已保存。"})
    async with pool.acquire() as c:
        mid = await c.fetchval(
            "SELECT id FROM chat_messages WHERE thread_id=$1 AND role='assistant' AND id > (SELECT max(id) FROM chat_messages WHERE thread_id=$1 AND role='user') ORDER BY id LIMIT 1",
            main,
        )
        assert mid
        assert await growth.set_mark(c, mid, "missed")
        mark = (await growth.recent_marks(c, seal))[0]
    assert mark["he_said"] == goal
    review = await nijika_inner.lookback(pool, seal)
    assert any(p["message_id"] == mid and p["he_said"] == goal and p["he_replied"] for p in review["pairs"])

async def test_follow_up_after_amendment(pool, clean, settings, monkeypatch):
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(sealer=seal, pool=pool, settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    async with pool.acquire() as c:
        main = await chat_main.ensure_main_thread(c, seal)
    meta = await owner(st, main, "按10%算")
    first = await dispatch(st, meta, "finance", "按10%算")
    job = await bridge.claim_task(pool, seal, lane="delegated")
    token = bridge.set_mcp_turn_meta({"task_id": job["task_id"], "lane": "subconscious"})
    try:
        await workspaces.record(st, "旧版底稿")
    finally:
        bridge.reset_mcp_turn_meta(token)
    async with pool.acquire() as c, c.transaction():
        assert (await bg_control.amend(c, first["task_id"], "改按20%算"))["ok"]
    await bridge.complete_task(
        pool,
        seal,
        None,
        {"task_id": job["task_id"], "status": "done", "reply": "结果200", "acked_steer": "改按20%算"},
    )
    follow = await owner(st, main, "那下一期呢")
    await dispatch(st, follow, "finance", "下一期")
    job = await bridge.claim_task(pool, seal, lane="subconscious")
    assert "改按20%算" in job["prompt"] and "结果200" in job["prompt"] and "旧版底稿" not in job["prompt"]
    async with pool.acquire() as c, c.transaction():
        await bg_control.amend(c, job["task_id"], "改用下个月")
    await bridge.complete_task(
        pool, seal, None, {"task_id": job["task_id"], "status": "done", "reply": "未按新目标计算"}
    )
    async with pool.acquire() as c:
        assert len((await workspaces.recent(c, seal, "finance"))["recent"]) == 1


async def test_busy_page_does_not_block_main_but_each_history_is_fifo(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, seal)

        async def send(root, page=False):
            return await bridge.enqueue_task(
                c, seal, task_kind="user_chat", prompt="同一主对话",
                context={"chat_thread_id": tid, "conversation_root": root, "main_thread": True,
                         **({"chat_scope": {"area": "workshop"}} if page else {})},
            )

        page1, page2 = await send(100, True), await send(100, True)
        ordinary, next_one = await send(101), await send(102)

    async def take():
        return await bridge.claim_task(pool, seal, lane="chat")

    first = await take()
    assert first["task_id"] == page1
    second = await take()
    assert second["task_id"] == ordinary
    assert not await take()
    for task, expected in ((ordinary, next_one), (page1, page2)):
        await bridge.complete_task(pool, seal, None, {"task_id": task, "status": "done", "reply": "好了"})
        assert (await take())["task_id"] == expected
