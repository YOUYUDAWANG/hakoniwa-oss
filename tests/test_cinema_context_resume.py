"""Synthetic turns through real chat, claim and daemon with an in-memory runner."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_main, context_builder as cb, nijika_bridge as bridge, plain_chat, server
from test_context_builder import _daemon
from test_plain_chat import Gateway, bubble, chat_clean, done_message, newest_job, read, running, say, until

A, B = "渡り鳥航路", "渡り鳥航路 続篇"
ASK = "《渡り鳥航路》第一季第3到5集缺的都补齐。"
FIX = "改口：只要第3和5集，第4集不要动。"
SOCIAL = "街角的向日葵开了。"
OTHER = "《渡り鳥航路 続篇》只看第二季第9集的介绍。"
CONTINUE = "把剩下的接着办。"
LONG = ASK + "先按播放顺序核对字幕和音轨，对照标题排除同名，查到准确状态后再告诉我。" * 6 + FIX


class Writer:
    def __init__(self):
        self.events = []

    def write(self, data):
        self.events.append(json.loads(data))

    async def drain(self):
        pass


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("mode", ["main", "page", "long", "changed", "before", "after", "overnight", "expired"])
async def test_owner_adjusts_episode_scope(pool, chat_clean, settings, monkeypatch, tmp_path, mode):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    gw = Gateway()
    answer_tail = "这些只是候选，没有核实入库。"
    recap = "找到了一些候选。" * 55 + answer_tail
    seen = []
    class Agent:
        model = "synthetic"
        def __init__(self, sid):
            self.session_id = sid
            self.context_compressor = SimpleNamespace(select_context=lambda messages, **kw: messages)
        def run_conversation(self, *, user_message, conversation_history, task_id, **kw):
            inc = {"role":"user", "content":user_message}
            msgs = [*conversation_history, inc]
            chosen = self.context_compressor.select_context(
                [dict(m) for m in msgs], conversation_messages=msgs, incoming_message=inc, budget_tokens=0)
            seen.append(chosen)
            return {"final_response":"收到", "messages":[*msgs, {"role":"assistant","content":"收到"}]}

    mod = _daemon()
    monkeypatch.setattr(mod._tb, "prepare_chat_compaction", lambda *a, **kw: None)
    daemon = mod.NijikaHermesDaemon(
        agent=Agent("test"), session_db=None, initial_session_id="test",
        chat_agent_factory=Agent, main_session_file=tmp_path / "session.json", image_dir=tmp_path / "images",
    )
    previous = None
    async with running(settings, monkeypatch, gw) as ac:
        seal, brain = server.state.sealer, server.state.brain
        async with pool.acquire() as c:
            await bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            await cb.set_mode(c, "inject")
            tid = await chat_main.ensure_main_thread(c, seal)

        async def ask(text, work=None):
            nonlocal previous
            if work:
                action = bubble(ac, text, thread_id=tid, focus={"app_label":"放映厅", "title":work},
                                scope={"area":"cinema","object":"40" if work==A else "401"})
            else:
                action = say(ac, tid, text, parent=previous)
            await until(lambda: plain_chat._jobs and newest_job().run_id and newest_job().message_id != previous, timeout=10)
            task = (await bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
            assert task["prompt"].startswith(text)
            writer = Writer()
            await daemon._handle_run_turn(writer, task)
            assert writer.events[-1]["status"] == "done", writer.events[-1]
            await bridge.complete_task(pool, seal, brain, {"task_id": task["task_id"], "run_id": task["run_id"],
                                                           "status": "done", "reply": recap if text == LONG else "收到"})
            previous = done_message(await read(action))["id"]
            return str(seen[-1]), task["prompt"]

        page = None if mode == "main" else A
        if mode in {"before", "after", "overnight", "expired"}:
            # Page history is projected alongside the incoming message, not at its original position.
            await ask("今天想整理一下书架。")
            await ask("格子里有纸笔。")
            if mode == "before":
                await ask(FIX)
            await ask(ASK, A)
            if mode == "overnight":
                await ask(OTHER, B)
                async with pool.acquire() as c:
                    await c.execute("""UPDATE chat_messages SET created_at=created_at-interval '1 day',
                                       finished_at=finished_at-interval '1 day' WHERE thread_id=$1""", tid)
                    await c.execute("""UPDATE butler_runs SET started_at=started_at-interval '1 day',
                                       finished_at=finished_at-interval '1 day' WHERE id IN
                                       (SELECT run_id FROM chat_messages WHERE thread_id=$1)""", tid)
            if mode != "before":
                await ask(FIX)
            if mode == "expired":
                await ask("刚才起风了。")
                await ask("今天不骑车。")
        elif mode == "long":
            await ask(LONG, A)
        else:
            await ask(ASK, page)
            await ask(FIX, page)
        if mode == "changed":
            await ask(OTHER, B)
        await ask(SOCIAL)
        all_input, prompt = await ask(CONTINUE)
        assert not gw.calls
        if mode == "expired":
            assert ASK not in prompt and ASK not in all_input
            assert FIX in all_input and "此后又聊了" not in all_input
            return
        if mode in {"before", "after", "overnight"}:
            gap = 1 if mode == "before" else 2
            label = f"放映厅 · {B if mode == 'overnight' else A}（此后又聊了{gap}轮）"
            assert label in prompt and label in all_input
            assert FIX not in prompt and all_input.index(FIX) < all_input.index(SOCIAL) < all_input.index(CONTINUE)
            if mode == "overnight":
                assert prompt.index(ASK) < prompt.index(label) < prompt.index(OTHER)
        assert ASK in all_input and FIX in all_input and SOCIAL in all_input
        assert (OTHER in all_input) == (mode in {"changed", "overnight"})
        if mode == "long":
            assert FIX in prompt and answer_tail in prompt and answer_tail in all_input
            assert prompt.count("中段省略") == 2
            assert LONG not in all_input and recap not in all_input
        if mode == "changed":
            assert prompt.index(ASK) < prompt.index(FIX) < prompt.index(OTHER)
            assert "放映厅 · " + B in prompt


@pytest.mark.parametrize("limit", [200, 400])
def test_page_quote_keeps_its_budget(limit):
    exact = "甲" * limit
    assert plain_chat.page_excerpt(exact, limit) == exact
    excerpt = plain_chat.page_excerpt(exact + "尾", limit)
    assert len(excerpt) == limit and excerpt.startswith("甲") and excerpt.endswith("尾")
    assert "中段省略" in excerpt


def test_page_turn_order_needs_complete_chat_pairs():
    row = {"id": 11, "role": "assistant"}
    user = {"id": 12, "parent_id": 11, "role": "user", "speaker": "user", "status": "done"}
    reply = {"id": 13, "parent_id": 12, "role": "assistant", "speaker": "nijika", "status": "done", "run_job": "ask"}
    assert plain_chat.page_turn_label(A, [row, user, reply], 0, 1) == A + "（此后又聊了1轮）"
    for pair in ([user, reply | {"status": "stopped"}], [user | {"parent_id": 9}, reply],
                 [user, reply | {"run_job": "follow_up"}], [reply], [user | {"speaker": "agent"}, reply]):
        assert plain_chat.page_turn_label(A, [row, *pair], 0, 1) == A
