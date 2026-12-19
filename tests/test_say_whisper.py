"""2026-11-10 角落的一句话（hakoniwa/say.py）：用户不在虹夏窗口里时只挂一句「有 N 件事等你定」。
程序拼的、不调模型；同一时间只挂一句，说过三小时内不再说，看过以后没有新的事不再说，连着三次不理停一周，「别再提这个」之后不再出现。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from hakoniwa import offers, say, server
from hakoniwa import confirm_cards as items

from test_butler import FakeLLM, make_brain

OWNER = "owner:test"


async def _item(c, sealer, key, title, **kw):
    return await items.create(c, sealer, run_id=None, key=key, mode="suggested", kind=kw.pop("kind", "整理"), title=title, why="",
                              action=kw.pop("action", {"type": "none"}), status="open", **kw)


async def _age(c, hours):
    """把已经记下的「出现」和已有的事项一起往前挪，等于时间过去了这么久。"""
    await c.execute("UPDATE nijika_offers SET shown_at = shown_at - make_interval(hours => $1)", hours)
    await c.execute("UPDATE butler_items SET created_at = created_at - make_interval(hours => $1)", hours)


@pytest.mark.asyncio(loop_scope="session")
async def test_whisper_says_one_line_from_pending_items_and_keeps_titles_out_of_the_log(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        assert (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"] is None        # 没有等你定的事：不说
        await _item(c, env.sealer, "renew:icloud", "iCloud+ 快续费了", kind="提醒")                 # 提醒在今天里，不算
        await _item(c, env.sealer, "mail-todo:school", "学校来信要回", kind="提醒")
        assert (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"] is None
        await _item(c, env.sealer, "diary:dup", "两篇重复的日记，建议留完整那篇")
        one = (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"]
        assert one["line"] == "有 1 件事等你定：两篇重复的日记，建议留完整那篇。" and one["kind"] == "say.pending" and one["mutable"] is True
        assert [o["label"] for o in one["options"]] == ["看看", "晚点"]
        row = await c.fetchrow("SELECT kind, line, outcome FROM nijika_offers WHERE id=$1", one["id"])
        assert row["line"] == "有 1 件事等你定" and "日记" not in row["line"] and row["outcome"] == "shown"   # 标题是封存的，不进这张表
        again = await say.whisper(c, env.sealer, OWNER, env.today, now)                           # 同一时间只挂一句：刚说过还挂着时不叠加
        assert again["offer"] is None and "只挂一句" in again["quiet"]
        assert await c.fetchval("SELECT count(*) FROM nijika_offers") == 1
        # 有期限的排在最前，说的是它
        await _item(c, env.sealer, "ask:meet", "导师问周四下午能不能见面，你还没回", kind="叩问", action={"type": "inquire", "options": ["能，三点见"]}, due=env.today + timedelta(days=2))
        await offers.decide(c, OWNER, one["id"], "rejected", "say.later")                         # 点了「晚点」
        await _age(c, 4)
        two = (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"]
        assert two["line"] == "有 2 件事等你定。最急的是：导师问周四下午能不能见面，你还没回。" and two["count"] == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_whisper_stops_after_look_until_something_new_and_pauses_a_week_after_three_ignores(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await _item(c, env.sealer, "diary:dup", "两篇重复的日记，建议留完整那篇")
        first = (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"]
        assert await offers.decide(c, OWNER, first["id"], "adopted", "say.open")                  # 点了「看看」
        await _age(c, 5)
        seen = await say.whisper(c, env.sealer, OWNER, env.today, now)                            # 看过了，又没有新的事：不再说
        assert seen["offer"] is None and "没有新的事" in seen["quiet"]
        await _item(c, env.sealer, "keys:loose", "十个密钥文件别人也读得到，建议先处理两个")           # 来了新的：可以再说
        ids = [(await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"]["id"]]
        for _ in range(2):                                                                        # 连着三次没人理
            await offers.decide(c, OWNER, ids[-1], "ignored")
            await _age(c, 4)
            ids.append((await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"]["id"])
        await offers.decide(c, OWNER, ids[-1], "ignored")
        await _age(c, 4)
        # 2026-11-23 阶段 2 解绑：不再因连着 3 次忽略硬静默一整周，仍可正常提醒；显式 mute 才彻底关闭
        assert (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"] is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_whisper_yields_to_her_other_line_and_never_calls_the_model(pool, clean, settings):
    llm = FakeLLM()
    brain, _ = await make_brain(pool, settings, llm)
    env = brain.env()
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await _item(c, env.sealer, "diary:dup", "两篇重复的日记，建议留完整那篇")
        music = await offers.log(c, OWNER, offers.offer("music.skips", "连切了三首，换个方向？"))       # 音乐上她刚说的一句还挂着
        held = await say.whisper(c, env.sealer, OWNER, env.today, now)
        assert held["offer"] is None and "只挂一句" in held["quiet"]
        await offers.decide(c, OWNER, music["id"], "ignored")
        cont = await offers.log(c, OWNER, offers.offer("music.continue", "我接了几首慢歌。"))           # 自动接歌那句正挂着时也不撞车
        assert (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"] is None
        await offers.decide(c, OWNER, cont["id"], "ignored")
        assert (await say.whisper(c, env.sealer, OWNER, env.today, now))["offer"] is not None
    assert llm.requests == []                                                                     # 这一句是程序拼的，不调模型，也不经心跳


@pytest.mark.asyncio(loop_scope="session")
async def test_whisper_endpoint_outcome_and_mute(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        await _item(c, brain.env().sealer, "diary:dup", "两篇重复的日记，建议留完整那篇")
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.post("/api/say/whisper", json={}, headers=h)
        assert r.status_code == 200, r.text
        o = r.json()["offer"]
        assert o["line"].startswith("有 1 件事等你定：") and o["options"][0] == {"label": "看看", "action": "say.open"}
        assert tc.post(f"/api/offers/{o['id']}", json={"outcome": "rejected", "action": "say.later"}, headers=h).json() == {"ok": True}
        async_stats = tc.get("/api/offers/stats", headers=h).json()
        # say.later 在 nijika_offer_signals 视图里计为 later（不计为 rejected）
        assert [k["kind"] for k in async_stats["kinds"]] == ["say.pending"] and async_stats["kinds"][0]["shown"] == 1 and async_stats["kinds"][0]["rejected"] == 0
        # 「别再提这个」：这一类关掉，之后不再出现
        assert tc.post(f"/api/offers/{o['id']}", json={"outcome": "rejected", "action": "mute", "mute": True}, headers=h).status_code == 200
        assert "say.pending" in tc.get("/api/offers/stats", headers=h).json()["muted"]
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_offers SET shown_at = shown_at - interval '5 hours'")
        muted = await say.whisper(c, brain.env().sealer, "owner:dev", brain.env().today, datetime.now(timezone.utc))
        assert muted["offer"] is None and "别再提" in muted["quiet"]
