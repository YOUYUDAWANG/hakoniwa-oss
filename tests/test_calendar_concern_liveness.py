"""Synthetic owner-thread turns up to request selection. No live runner or models."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, clock, context_builder as cb, heart, nijika_bridge as bridge, plain_chat, server
from test_context_builder import _daemon
from test_plain_chat import Gateway, bubble, chat_clean, done_message, newest_job, read, running, say, until


OLD = "2027-04-13 合唱排练这一次只排早上"
NOW = "这次改成下午，早上不必去。"
GENERAL = "合唱排练通常我选晚上，提前留出路程。"
KEEP = "2027-04-13 合唱排练带上乐谱"
DAY = "2027-04-13"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", ["correct", "precorrect", "mute", "same"])
async def test_scoped_calendar_recheck(pool, chat_clean, settings, monkeypatch, change):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    daemon, gw = _daemon(), Gateway()
    agent = SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda messages, **kw: messages))
    previous = None
    async with running(settings, monkeypatch, gw) as ac:
        seal, brain = server.state.sealer, server.state.brain
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            await cb.set_mode(c, "inject")
            tid = await chat_main.ensure_main_thread(c, seal)

            await c.execute(
                """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
                   VALUES ('want',$1,$2,'confirmed',$3,$3)""",
                seal.seal(GENERAL), seal.seal("[]"), clock.today(),
            )

        response = await ac.post("/api/heart/concerns", json={"title": OLD})
        assert response.status_code == 200, response.text
        cid = response.json()["id"]
        assert cid
        async with pool.acquire() as c:
            assert await heart.add(c, seal, "user", "user:extra", KEEP)

        async def mark():
            response = await ac.post(f"/api/heart/concerns/{cid}",
                                     json={"mark": "mute" if change == "mute" else "correct", "text": NOW})
            assert response.status_code == 200, response.text

        async def ask(text, day=None):
            nonlocal previous
            if day:
                action = bubble(ac, text, thread_id=tid, focus={"app_label": "箱庭空间 · 日历", "title": "日历 · " + day},
                                scope={"area": "calendar", "object": "date:" + day})
            else:
                action = say(ac, tid, text, parent=previous)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id != previous, timeout=10)
            if day and change in ("mute", "correct"):
                await mark()
            claim = (await bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
            ctx = claim["context"]
            assert ctx["main_thread"] and claim["prompt"].startswith(text)
            prompt = daemon.format_turn_prompt(kind="user_chat", job="ask", prompt=claim["prompt"], context=ctx)
            prompt = daemon._tb.attach_recent_block_to_turn_context(prompt, ctx)
            incoming = {"role": "user", "content": text}
            with daemon._tb.request_context(agent, prompt):
                current = agent.context_compressor.select_context(
                    [incoming], conversation_messages=[incoming], incoming_message=incoming, budget_tokens=0,
                )[-1]["content"]
            await bridge.complete_task(pool, seal, brain, {"task_id": claim["task_id"], "run_id": claim["run_id"],
                                                           "status": "done", "reply": "收到"})
            previous = done_message(await read(action))["id"]
            pack = str(ctx.get("memory_pack", {}).get("items", []))
            return current, pack

        if change == "precorrect":
            await mark()
        current, pack = await ask("这天有哪些要注意的？", DAY)
        _, small_talk = await ask("今天天气真好。")
        assert not any(s in small_talk for s in (OLD, NOW, GENERAL, KEEP))
        main, evidence = await ask("2027-04-13 合唱排练安排是什么？")
        assert not gw.calls
        assert KEEP in current and KEEP in pack
        assert GENERAL not in current and GENERAL in main
        assert NOW not in current and NOW not in pack
        assert (OLD in pack) == (change == "same")
        assert (OLD in current) == (change == "same")
        assert KEEP in main and KEEP in evidence
        assert (NOW in main) == (change in ("correct", "precorrect"))
        assert (OLD in evidence) == (change == "same")
