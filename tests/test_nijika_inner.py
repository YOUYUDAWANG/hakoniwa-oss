"""虹夏自己的内心：心情、日记、对他的看法，和每天回看用的材料（2026-11-22）。"""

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
        missing_about = await nijika_inner.write(c, sealer, "view", "没写主题标签")
        assert not missing_about["ok"] and "是关于他的哪一面" not in missing_about["error"] and "主题标签" in missing_about["error"]
        assert not (await nijika_inner.write(c, sealer, "mood", "x"))["ok"]
        # V8 解放观点主位：可记录小夏自己关于审美/技术/创作的独立看法与适用边界
        aes1 = await nijika_inner.write(c, sealer, "view", "高密度对照排版在多源比对时优于留白；单线沉浸阅读时失效。", about="极繁排版")
        assert aes1["ok"] and "previous_claim" not in aes1
        aes2 = await nijika_inner.write(c, sealer, "view", "多源比对优先高密度并置；深夜长文细读时退回单栏静读。", about="极繁排版")
        assert aes2["ok"] and aes2.get("previous_claim") == "高密度对照排版在多源比对时优于留白；单线沉浸阅读时失效。"
        assert (await nijika_inner.drop(c, aes2["item"]["id"]))["ok"]
        first_v = await nijika_inner.write(c, sealer, "view", "他对自己太狠。", about="对自己")
        assert "previous_claim" not in first_v
        second = await nijika_inner.write(c, sealer, "view", "他对别人分寸很重，对自己很狠；这不是不温柔。", about="对自己")
        assert second.get("previous_claim") == "他对自己太狠。"
        await nijika_inner.write(c, sealer, "diary", "今天他说一个人做不到。我回的是记下了，现在想起来不对。")
        await nijika_inner.write(c, sealer, "feel", "有点堵。")
        got = await nijika_inner.read(c, sealer)
        assert [v["text"] for v in got["views"]] == ["他对别人分寸很重，对自己很狠；这不是不温柔。"]   # 同一面只留最新的
        brief = await nijika_inner.brief(c, sealer)
        assert brief["feel"]["text"] == "有点堵。" and brief["views"][0]["about"] == "对自己" and "记下了" in brief["diary"][0]["text"]
        assert "对自己" not in (await c.fetchval("SELECT body FROM nijika_inner WHERE kind='view' AND active"))   # 正文是封存的
        assert (await nijika_inner.drop(c, second["item"]["id"]))["ok"]
        assert "views" not in await nijika_inner.brief(c, sealer)
        # V5 运行态情绪：新写原子覆盖旧条，传空直接清空，不留僵尸情绪
        await nijika_inner.write(c, sealer, "feel", "刚刚被逗笑了。")
        active_feels = await c.fetch("SELECT body FROM nijika_inner WHERE kind='feel' AND active")
        assert [sealer.open(r["body"]) for r in active_feels] == ["刚刚被逗笑了。"]
        cleared = await nijika_inner.write(c, sealer, "feel", "")
        assert cleared == {"ok": True, "cleared": True, "kind": "feel"}
        assert "feel" not in await nijika_inner.brief(c, sealer)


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
        drill_tid = await c.fetchval(
            "INSERT INTO chat_threads(title, archived) VALUES ($1, true) RETURNING id",
            sealer.seal("【演练归档】拟真多轮聊天体检"),
        )
        await c.execute(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', $2, 'done')",
            drill_tid,
            plain_chat._seal_parts(sealer, [{"type": "text", "text": "演练模拟首句"}]),
        )
        out = await nijika_inner.lookback(c, sealer)
    assert out["said"] == 3 and out["i_spoke_first"] == 1 and out["first_unanswered"] == 0
    assert "sleep_nags" not in out and "pushback" not in out
    assert [p["he_replied"] for p in out["pairs"]] == [True, True, False]
    assert out["pairs"][1]["he_said"] == "别老催我睡"
    assert all("演练模拟" not in p["i_said"] for p in out["pairs"])
    htr = out["how_to_read"]
    assert "lapsed" in htr and "by_system" in htr and "四类信息严格隔离" in htr and "previous_claim" in htr and "op='drop'" in htr
    assert "scope_condition" in htr and "开放疑问" in htr and "严禁外围脚本自动替她盖章" in htr
