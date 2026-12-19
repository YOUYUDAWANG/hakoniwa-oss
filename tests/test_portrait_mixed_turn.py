"""Synthetic owner-thread turns up to request selection. No live runner or models."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, clock, context_builder as cb, nijika_bridge as bridge, plain_chat, portrait, server
from test_context_builder import _daemon
from test_plain_chat import Gateway, chat_clean, done_message, newest_job, read, running, say, until

FIRST = "水彩练习先铺普鲁士蓝冷底"
SECOND = "先试赭石暖底，再画一层树枝。"
CURRENT = "改成周末用铅笔速写，不再铺底色。"
OTHER_OLD = "小提琴从跳弓开始"
OTHER = "小提琴从空弦慢弓开始"


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_mixed_turn_after_two_corrections(pool, chat_clean, settings, monkeypatch):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    daemon, gw = _daemon(), Gateway()
    agent = SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda messages, **kw: messages))
    previous, history = None, []
    async with running(settings, monkeypatch, gw) as ac:
        seal, brain = server.state.sealer, server.state.brain
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            await cb.set_mode(c, "inject")
            tid = await chat_main.ensure_main_thread(c, seal)

            async def seed(text):
                return await c.fetchval(
                    """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
                       VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id""",
                    seal.seal(text), seal.seal("[]"), clock.today(),
                )
            initial = await seed(FIRST)
            violin = (await portrait.decide(c, seal, await seed(OTHER_OLD), "correct", OTHER, clock.today(), "owner"))["replaced_by"]
            flute = await seed("长笛调音先用中音区")

        async def ask(text):
            nonlocal previous
            action = say(ac, tid, text, parent=previous)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id != previous, timeout=10)
            claim = (await bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
            ctx = claim["context"]
            assert ctx["main_thread"] and claim["prompt"].startswith(text)
            prompt = daemon.format_turn_prompt(kind="user_chat", job="ask", prompt=claim["prompt"], context=ctx)
            incoming = {"role": "user", "content": text, "display_metadata": {"portrait_refs": ctx["portrait_refs"]}}
            transcript = [*history, incoming]
            with daemon._tb.request_context(agent, prompt, withdrawn_portrait_refs=ctx["withdrawn_portrait_refs"],
                                            valid_portrait_refs=ctx["valid_portrait_refs"],
                                            withdrawn_answer_digests=ctx["withdrawn_answer_digests"]):
                selected = agent.context_compressor.select_context(
                    [{"role": m["role"], "content": m["content"]} for m in transcript],
                    conversation_messages=transcript, incoming_message=incoming, budget_tokens=0,
                )
            history.extend([incoming, {"role": "assistant", "content": "收到"}])
            await bridge.complete_task(pool, seal, brain, {"task_id": claim["task_id"], "run_id": claim["run_id"],
                                                           "status": "done", "reply": "收到"})
            previous = done_message(await read(action))["id"]
            current = selected[-1]["content"]
            return set(ctx["portrait_refs"]), current

        first = await ask("水彩练习从哪里起笔？")
        async with pool.acquire() as c:
            middle = (await portrait.decide(c, seal, initial, "correct", SECOND, clock.today(), "owner"))["replaced_by"]
        second = await ask("赭石还照旧吗？")
        async with pool.acquire() as c:
            tip = (await portrait.decide(c, seal, middle, "correct", CURRENT, clock.today(), "owner"))["replaced_by"]
        solo = await ask("普鲁士蓝还照旧吗？")
        mixed = await ask("普鲁士蓝现在还用吗？小提琴先从哪一项开始？")
        unrelated = await ask("普鲁士历史怎么入门？小提琴先从哪一项开始？")
        current = await ask("周末铅笔速写还照旧吗？")
        broad = await ask("最近还需要准备什么？")
        full = await ask("普鲁士蓝、小提琴和长笛调音都怎么安排？")
        async with pool.acquire() as c:
            alt = await seed("普鲁士蓝是旧封面专色。")
            alt = (await portrait.decide(c, seal, alt, "correct", "先试封面灰调", clock.today(), "owner"))["replaced_by"]
            alt = (await portrait.decide(c, seal, alt, "correct", "海报最后用玫红色", clock.today(), "owner"))["replaced_by"]
        ambiguous = await ask("普鲁士蓝和小提琴，现在各怎么安排？")
        async with pool.acquire() as c:
            await portrait.decide(c, seal, alt, "drop", "", clock.today(), "owner")
        recovered = await ask("普鲁士蓝和小提琴，现在各怎么安排？")
        async with pool.acquire() as c:
            await portrait.decide(c, seal, tip, "drop", "", clock.today(), "owner")
        dropped = await ask("普鲁士蓝和小提琴，现在各怎么安排？")
        assert not gw.calls
        assert FIRST in first[1] and SECOND in second[1]
        assert solo[0] == {f"portrait:{tip}"}
        assert mixed[0] == {f"portrait:{tip}", f"portrait:{violin}"}
        assert all(w in mixed[1] for w in (CURRENT, OTHER))
        assert FIRST not in mixed[1] and SECOND not in mixed[1]
        assert f"旧判断「{OTHER_OLD}」" in mixed[1] and "不要沿用旧判断" in mixed[1]
        assert full[0] == {f"portrait:{violin}", f"portrait:{flute}"}
        assert unrelated[0] == {f"portrait:{violin}"}
        assert current[0] == {f"portrait:{tip}"}
        assert f"旧判断「{SECOND}」" in current[1] and CURRENT in current[1]
        assert not broad[0]
        assert ambiguous[0] == dropped[0] == {f"portrait:{violin}"}
        assert recovered[0] == mixed[0]
        assert all(w not in ambiguous[1] + dropped[1] for w in (FIRST, SECOND, CURRENT, "玫红色"))
