"""Synthetic simultaneous owner corrections at the pre-model request boundary."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, cinema, clock, context_builder as cb, heart, nijika_bridge as bridge, plain_chat, server
from test_context_builder import _daemon
from test_plain_chat import Gateway, bubble, chat_clean, done_message, newest_job, read, running, say, until


A = "《天空色》"
B = "《天空色续篇》"
OLD = "第二季第八集字幕还缺两条"
PREF = "我看动画通常只要日语字幕。"
FIX_A = "这个昨天已经补齐。"
FIX_B = "这部还没到，只要先找入口。"


@pytest.mark.asyncio(loop_scope="session")
async def test_two_work_corrections_keep_their_subject(pool, chat_clean, settings, monkeypatch):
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
                seal.seal(PREF), seal.seal("[]"), clock.today(),
            )
            a = await heart.add(c, seal, "user", "cinema:40", A + OLD)
            b = await heart.add(c, seal, "user", "cinema:401", B + OLD)

            async def brief():
                return {"kind": "Episode", "title": "天空色", "episode_label": "S02E08", "series_id": "seed", "year": 2023, "duration": 1200.0}

            await cinema.record_watch(c, "owner", "watch-synthetic01", "40", brief, watched=900, position=900)

        async def mark(cid, words):
            r = await ac.post(f"/api/heart/concerns/{cid}", json={"mark": "correct", "text": words} if words else {"mark": "mute"})
            assert r.status_code == 200

        async def ask(text, page=False):
            nonlocal previous
            if page:
                action = bubble(ac, text, thread_id=tid, focus={"app_label": "放映厅", "title": "天空色续篇"},
                                scope={"area": "cinema", "object": "401"})
            else:
                action = say(ac, tid, text, parent=previous)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id != previous, timeout=10)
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
            corrs = [line for line in current.splitlines() if "本人纠正时说" in line]
            return current, corrs

        page, _ = await ask("这集有字幕了吗？", True)
        await mark(a, FIX_A)
        await mark(b, FIX_B)
        other, _ = await ask("换个话题，花开了。")
        single, one = await ask(f"{B}第二季第八集的字幕呢？")
        both, ab = await ask(f"{A}和{B}第二季第八集的字幕分别怎么样了？")
        _, ba = await ask(f"{B}和{A}第二季第八集字幕各自的结果呢？")
        _, plain_ab = await ask("天空色和天空色续篇第二季第八集字幕各自的结果呢？")
        _, plain_ba = await ask("天空色续篇、天空色，第二季第八集字幕各自怎样？")
        _, repeated = await ask("天空色续篇，天空色续篇第二季第八集的字幕呢？")
        assert len(repeated) == 1 and FIX_B in repeated[0]
        async with pool.acquire() as c:
            c_id = await heart.add(c, seal, "user", "cinema:51", "《天空岛》" + OLD)
        await mark(c_id, "这部改看原版。")
        _, bare = await ask("天空岛和天空色续篇的第二季第八集字幕呢？")
        await mark(a, "")
        muted, remaining = await ask(f"{A}和{B}第二季第八集的字幕呢？")
        async with pool.acquire() as c:
            twin = await heart.add(c, seal, "user", "cinema:402", B + OLD)
        await mark(twin, "这个版本还在等。")
        _, ambiguous = await ask(f"{B}第二季第八集字幕怎么样了？")
        assert len(ambiguous) == 2 and all("同名待辨" in line for line in ambiguous)
        assert not gw.calls
        assert B + OLD in page and A + OLD not in page and PREF not in page
        assert not any(t in other for t in (FIX_A, FIX_B, PREF))
        assert FIX_B in single and PREF in single and FIX_A not in single
        assert len(one) == len(remaining) == 1 and B in one[0] and B in remaining[0]
        assert "近2h看过：" + A in single and "正在看：" + A not in single
        assert PREF in both and OLD not in both and FIX_A not in muted and FIX_B in muted
        assert not any(PREF in line or OLD in line for line in ab + ba + one + remaining + ambiguous)
        for lines in (ab, ba, plain_ab, plain_ba):
            assert len(lines) == 2
            assert any(A in line and FIX_A in line and B not in line for line in lines)
            assert any(B in line and FIX_B in line and A not in line for line in lines)
        assert len(bare) == 2
        assert any("《天空岛》" in line and "这部改看原版。" in line for line in bare)
        assert any(B in line and FIX_B in line for line in bare)


def test_only_independent_complete_title_mentions_count():
    labels = {"a": "《风铃》", "b": "《风铃夜话》", "c": "《风铃》"}
    assert cb._named_concern_matches("风铃夜话的字幕呢？", labels) == {"b": False}
    assert cb._named_concern_matches("风铃夜话和风铃", labels) == {"a": True, "b": False, "c": True}
    assert cb._named_concern_matches("风铃和风铃夜话", labels) == {"a": True, "b": False, "c": True}
    labels = {"a": "《Up》", "b": "《Up Hill》"}
    assert cb._named_concern_matches("Up Hill, backup", labels) == {"b": False}
    assert cb._named_concern_matches("Up Hill, Up", labels) == {"a": False, "b": False}
