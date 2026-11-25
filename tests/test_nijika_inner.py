"""助手自己的内心：心情、日记、对他的看法，和每天回看用的材料（2026-11-22）。"""

from __future__ import annotations

import pytest

from hakoniwa import nijika_inner, plain_chat
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings):
    return Sealer(settings.seal_key.get_secret_value())


@pytest.mark.asyncio(loop_scope="session")
async def test_views_update_by_about_and_brief_carries_her_latest(pool, clean, sealer):
    async with pool.acquire() as c:
        assert not (await nijika_inner.write(c, sealer, "view", "没写是哪一面"))["ok"]
        assert not (await nijika_inner.write(c, sealer, "mood", "x"))["ok"]
        await nijika_inner.write(c, sealer, "view", "他对自己太狠。", about="对自己")
        second = await nijika_inner.write(c, sealer, "view", "他对别人分寸很重，对自己很狠；这不是不温柔。", about="对自己")
        await nijika_inner.write(c, sealer, "diary", "今天他说一个人做不到。我回的是记下了，现在想起来不对。")
        await nijika_inner.write(c, sealer, "feel", "有点堵。")
        got = await nijika_inner.read(c, sealer)
        assert [v["text"] for v in got["views"]] == ["他对别人分寸很重，对自己很狠；这不是不温柔。"]   # 同一面只留最新的
        brief = await nijika_inner.brief(c, sealer)
        assert brief["feel"]["text"] == "有点堵。" and brief["views"][0]["about"] == "对自己" and "记下了" in brief["diary"][0]["text"]
        assert "对自己" not in (await c.fetchval("SELECT body FROM nijika_inner WHERE kind='view' AND active"))   # 正文是封存的
        assert (await nijika_inner.drop(c, second["item"]["id"]))["ok"]
        assert "views" not in await nijika_inner.brief(c, sealer)


@pytest.mark.asyncio(loop_scope="session")
async def test_lookback_pairs_her_words_with_what_he_did_next(pool, clean, sealer):
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("t"))

        async def say(role: str, text: str) -> None:
            await c.execute("INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, $2, $3, $4, 'done')",
                            tid, role, "nijika" if role == "assistant" else "user", plain_chat._seal_parts(sealer, [{"type": "text", "text": text}]))

        await say("assistant", "你那个开包，现在自己还觉得好看吗？")          # 她先开口，他接了
        await say("user", "还行吧 卡面我挺满意的")
        await say("assistant", "记下了。都两点了，困了就去睡吧。")            # 结尾催睡，他顶回来
        await say("user", "别老催我睡")
        await say("assistant", "好，不催了。")                                # 没人回
        out = await nijika_inner.lookback(c, sealer)
    assert out["said"] == 3 and out["i_spoke_first"] == 1 and out["first_unanswered"] == 0
    assert "sleep_nags" not in out and "pushback" not in out
    assert [p["he_replied"] for p in out["pairs"]] == [True, True, False]
    assert out["pairs"][1]["he_said"] == "别老催我睡"
