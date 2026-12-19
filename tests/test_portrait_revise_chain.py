"""场景 C：两次纠正后，再提到原话里的旧材料。只验合成本轮的输入。"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import butler_http, chat_main, clock, context_builder, nijika_bridge, persona_runtime, portrait, server
from hakoniwa.seal import Sealer
from test_butler import FakeLLM, make_brain
from test_context_builder import _daemon

DAY = date(2026, 12, 12)
FIRST = "水彩练习先铺普鲁士蓝冷底"
SECOND = "现在先试赭石暖底，再画一层树枝。"
CURRENT = "改成周末用铅笔速写，不再铺底色。"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("question", "withdraw", "expect"), [
    pytest.param("普鲁士蓝还照旧吗？", False, True, id="original"),
    pytest.param("赭石还照旧吗？", False, True, id="previous"),
    pytest.param("周末铅笔速写还照旧吗？", False, True, id="current"),
    pytest.param("普鲁士蓝还照旧吗？", True, False, id="withdrawn"),
    pytest.param("普鲁士历史怎么入门？", False, False, id="overlap"),
    pytest.param("中午公交票去哪里报销？", False, False, id="unrelated"),
])
async def test_correct_twice_then_refer_to_original(pool, clean, settings, monkeypatch, question, withdraw, expect):
    seal = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(butler_http, "now", lambda: datetime(2026, 12, 12, 20, tzinfo=ZoneInfo("Asia/Tokyo")))
    async with pool.acquire() as c:
        await context_builder.set_mode(c, "inject")
        tid = await chat_main.ensure_main_thread(c, seal)
        pid = await c.fetchval(
            """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
               VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id""", seal.seal(FIRST), seal.seal("[]"), DAY,
        )
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as tc:
        for words in (SECOND, CURRENT):
            assert tc.post(f"/api/portrait/{pid}", json={"verdict": "correct", "words": words}).status_code == 200
            child, = tc.get("/api/portrait").json()["items"]
            assert child["text"] == words
            pid = child["id"]
        if withdraw:
            assert tc.post(f"/api/portrait/{pid}", json={"verdict": "drop"}).status_code == 200
            assert not tc.get("/api/portrait").json()["items"]

    tomorrow = DAY + timedelta(days=1)
    monkeypatch.setattr(clock, "today", lambda: tomorrow)
    gw = FakeLLM()
    brain, _ = await make_brain(pool, settings, gw, today=tomorrow)
    _, _, queued = await brain._begin_full(
        "ask", "owner", question, None, "fast",
        {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]},
    )
    task = (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="chat"))["task"]
    assert task["task_id"] == queued and not gw.requests
    ctx = task["context"]
    prompt = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=ctx)
    refs = ctx.get("portrait_refs", [])
    assert (CURRENT in prompt, refs) == (expect, [f"portrait:{pid}"] if expect else [])
    if expect:
        assert "不要沿用旧判断" in prompt
        if "普鲁士蓝" in question:
            assert FIRST not in prompt and SECOND not in prompt
    else:
        assert FIRST not in prompt and SECOND not in prompt


@pytest.mark.asyncio(loop_scope="session")
async def test_only_live_unambiguous_owner_chain_is_searchable(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = clock.today()
    async with pool.acquire() as c:
        await context_builder.set_mode(c, "inject")
        ctx = {"chat_thread_id": await chat_main.ensure_main_thread(c, sealer), "main_thread": True}
        question = "普鲁士蓝还照旧吗？"

        async def seed(words):
            return await c.fetchval(
                """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
                   VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id""", sealer.seal(words), sealer.seal("[]"), today,
            )

        async def change(pid, words):
            return (await portrait.decide(c, sealer, pid, "correct", words, today, "owner"))["replaced_by"]

        async def refs(**extra):
            return [it["ref"] for it in await context_builder.current_main_portrait(c, sealer, {**ctx, **extra}, question)]

        a = await seed(FIRST)
        b = await change(a, SECOND)
        d = await change(await change(b, "这周先画些海边的速写。"), CURRENT)
        await c.execute("UPDATE portrait_items SET share=true WHERE id=$1", d)
        assert await refs() == [f"portrait:{d}"]
        assert await refs(no_observe=True) == []
        assert await persona_runtime.shared_facts_for_persona(c, sealer, question) == []
        shared = await persona_runtime.shared_facts_for_persona(c, sealer, "铅笔速写")
        assert [s["text"] for s in shared] == [CURRENT]

        # 损坏、中断、不同类、分叉的旧关联不能当索引。
        for assignment in ("corrects_id=NULL", "status='dropped'", "facet='people'"):
            tx = c.transaction()
            await tx.start()
            try:
                await c.execute(f"UPDATE portrait_items SET {assignment} WHERE id=$1", b)
                assert await refs() == []
            finally:
                await tx.rollback()
        other = await seed("今天想练几笔山水。")
        await c.execute("UPDATE portrait_items SET corrects_id=$1, status='dropped' WHERE id=$2", a, other)
        assert await refs() == []
        await c.execute("UPDATE portrait_items SET corrects_id=NULL WHERE id=$1", other)
        assert await refs() == [f"portrait:{d}"]

        # 当前明确命中优先；只有两个旧别名都能关联时也不替用户猜。
        second_a = await seed("普鲁士蓝是旧封面专色。")
        assert await refs() == [f"portrait:{second_a}"]
        await change(await change(second_a, "封面改印成米黄色。"), "现在用浅绿色。")
        assert await refs() == []

        # 一次回溯至多 12 个链接，超过预算宁可缺证。
        tip = await seed("白桦树林里练长焦摄影")
        question = "白桦树林还照旧吗？"
        for i in range(12):
            tip = await change(tip, f"改在海边画第{i}张风景吧。")
        assert await refs() == [f"portrait:{tip}"]
        await change(tip, "改成画天空。")
        assert await refs() == []
