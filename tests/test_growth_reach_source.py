"""同一条发言在成长页和主动搭话偏好中不能有两种来源。"""
import pytest

from hakoniwa import growth, http_core, interrupt_bandit, plain_chat
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_growth_owner_outcome_uses_delivered_sources_and_explicit_marks(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = http_core.state.sealer
        async with pool.acquire() as c:
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")

        async def say(*sources, user=False):
            async with pool.acquire() as c:
                role, speaker, text = ("user", "user", "聊点别的") if user else ("assistant", "nijika", "合成同句")
                mid = await c.fetchval(
                    "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1,$2,$3,$4,'done') RETURNING id",
                    tid, role, speaker, plain_chat._seal_parts(sealer, [{"type": "text", "text": text}]))
                for kind in sources:
                    await growth.log_reach(c, sealer, message_id=mid, held="", tell_class=kind, sources=[], text=text)
                return mid

        async def reach():
            page = await ac.get("/api/growth")
            assert page.status_code == 200
            row = next(o for o in page.json()["outcomes"] if o["key"] == "reach")
            return row["n"], row["d"], row["ratio"]

        for sources in [("reply_back",), (), ("event", "reply_back")]:
            mid = await say(*sources)
            assert (await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "got"})).status_code == 200
        await say(user=True)
        async with pool.acquire() as c:
            _, meta = await interrupt_bandit.extract_context(c, sealer)
            assert meta["accept_rate"] == .5
        unknown = await reach()

        # 主动事件紧随用户，用户又换了话题。相邻关系不能改变消息来源或当成认同。
        event = await say("event")
        await say(user=True)
        unmarked = await reach()
        assert (await ac.put(f"/api/chat/messages/{event}/mark", json={"verdict": "got"})).status_code == 200
        got = await reach()
        assert (await ac.put(f"/api/chat/messages/{event}/mark", json={"verdict": "dont"})).status_code == 200
        refused = await reach()
        assert unknown == unmarked == (0, 0, None)
        assert got == (1, 1, 1)
        assert refused == (0, 1, 0)


@pytest.mark.asyncio(loop_scope="session")
async def test_entrusted_feedback_is_not_rendered_as_proactive(pool, chat_clean, settings, monkeypatch):
    from deploy.runtime.nijika_turn_blocks import format_fermi_examples_block

    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = http_core.state.sealer
        async with pool.acquire() as c:
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1,'assistant','nijika',$2,'done') RETURNING id",
                tid, plain_chat._seal_parts(sealer, [{"type": "text", "text": "合成工作回执"}]))
            await growth.log_reach(c, sealer, message_id=mid, held="", tell_class="reply_back", sources=[], text="合成工作回执")
        assert (await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "dont"})).status_code == 200
        async with pool.acquire() as c:
            examples = await growth.fermi_examples(c, sealer)
            assert "proactive" not in examples["negatives"][0]
            block = format_fermi_examples_block(examples)
            assert "合成工作回执" in block
            assert "主动开口" not in block
