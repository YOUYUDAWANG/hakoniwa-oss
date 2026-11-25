"""助手听歌时开口、提议记录和节制（2026-11-10，方案「助手音乐与选项」第 3 步）。
说什么、给什么选项由模型定；程序只判断值不值得去问她、把关、记下后来怎么样。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import music_history, music_say, offers, server
from hakoniwa.auth import create_key

from test_music import PASSWORD, client  # noqa: F401
from test_music_history import add, play
from test_music_picks import Model

O = "owner:t"
NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


async def offered(conn, kind, outcome="shown", at=NOW, song=""):
    return await conn.fetchval("INSERT INTO nijika_offers(owner, kind, song_id, line, outcome, shown_at) VALUES ($1,$2,$3,'x',$4,$5) RETURNING id", O, kind, song, outcome, at)


@pytest.mark.asyncio(loop_scope="session")
async def test_program_decides_whether_it_is_worth_asking_her(pool, clean):
    # 这条测试里的「现在」用真实的现在：choose 里「这一周说过没有」按数据库的 now() 算，下面的记录也按真实时间插。
    # 原来传固定的 NOW（2026-11-10 12:00），而「两天前说过」那条是按真实时间插的：真实时间过了 11-12 11:50（UTC）以后，
    # 那条记录就落进 NOW 之前十分钟以内，最后一条断言从此永远失败（2026-11-12 晚发现）。
    recent = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        assert await music_say.choose(c, O, "about", "s1", None, recent) == ("music.about", "", {})            # 用户要的随时可以
        assert (await music_say.choose(c, O, "skips", "s1", None, recent))[1] == "没有连着切三首"
        assert (await music_say.choose(c, O, "song", "old", {"playCount": 4}, recent))[1] == "这首没什么特别的"
        assert (await music_say.choose(c, O, "song", "old", {"playCount": 40}, recent))[0] == "music.many"           # 曲库里听了很多次（2026-11-11 新增的时机）
        assert (await music_say.choose(c, O, "song", "new", {"playCount": 0}, recent))[0] == "music.first"       # 箱庭没放过、曲库也没播过
        for _ in range(3):
            await add(c, "某人", "反复听的", "finished", 200, recent, song_id="rep")
        kind, _, facts = await music_say.choose(c, O, "song", "rep", {"playCount": 9}, recent)
        assert kind == "music.repeat" and facts == {"这首最近七天听完": "3 次"}
        await c.execute("INSERT INTO nijika_offers(owner, kind, song_id, line, shown_at) VALUES ($1,'music.repeat','rep','x', now() - interval '2 days')", O)
        # repeat 命中 7 天静默锁时，若同时达到 many 且 30 天内没说过，优雅降级到 music.many
        assert (await music_say.choose(c, O, "song", "rep", {"playCount": 9}, recent))[0] == "music.many"
        # 不满足 many 时才返回这周已说过
        assert (await music_say.choose(c, O, "song", "rep", {"playCount": 3}, recent))[1] == "这首歌这一周已经说过了"
        # 在线新歌（library_song is None）也能触发 music.first
        assert (await music_say.choose(c, O, "song", "online:youtube:brandnew", None, recent))[0] == "music.first"
        for i in range(3):
            await add(c, "某乐队", f"切{i}", "skipped", 5, recent)
        assert (await music_say.choose(c, O, "skips", "s1", None, recent))[0] == "music.skips"
        with pytest.raises(ValueError):
            await music_say.choose(c, O, "whatever", "s1", None, recent)


@pytest.mark.asyncio(loop_scope="session")
async def test_quiet_rules_respect_explicit_mute_without_lockout(pool, clean):
    async with pool.acquire() as c:
        assert await offers.quiet(c, O, "music.first", NOW) == ""
        assert await offers.quiet(c, O, "music.about", NOW) == "" and await offers.quiet(c, O, "music.continue", NOW) == ""
        # 阶段 2 解绑：10 分钟硬冷却、连续 3 次忽略封 7 天、跨模块单槽互斥均已移除
        await offered(c, "music.skips", "adopted", NOW - timedelta(minutes=3))
        assert await offers.quiet(c, O, "music.first", NOW) == ""
        for i in range(3):
            await offered(c, "music.repeat", "ignored", NOW - timedelta(hours=5 + i))
        assert await offers.quiet(c, O, "music.repeat", NOW) == ""
        # 用户显式点「别再提这个」仍然立即生效
        await offers.mute(c, "music.many", True, O)
        assert "别再提" in await offers.quiet(c, O, "music.many", NOW)
        await offers.mute(c, "music.many", False, O)
        assert await offers.quiet(c, O, "music.many", NOW) == ""
        await offers.mute(c, "music.skips", True, O)
        assert await offers.quiet(c, O, "music.skips", NOW) == "需求说明过别再提这个"
        with pytest.raises(ValueError):
            await offers.mute(c, "music.continue", True, O)
        # 采纳率
        st = await offers.stats(c, O, days=3650)
    by = {k["kind"]: k for k in st["kinds"]}
    assert st["muted"] == ["music.skips"] and by["music.skips"]["shown"] == 1 and by["music.skips"]["adoption"] == 1.0


def test_gate_keeps_only_actions_allowed_for_this_kind():
    raw = json.dumps({"line": "想换个方向吗？", "options": [{"label": "安静点", "action": "music.steer", "arg": "安静的女声"}, {"label": "没写方向", "action": "music.steer"},
                                                    {"label": "收藏", "action": "music.star"}, {"label": "暂停", "action": "music.pause"},
                                                    {"label": "来点许巍", "action": "music.steer", "arg": "再来几首许巍" + "很长" * 50}]}, ensure_ascii=False)
    o = music_say.parse("好的：" + raw, "music.skips")
    assert [(x["label"], x["action"], len(x["arg"])) for x in o["options"]] == [("安静点", "music.steer", 5), ("来点许巍", "music.steer", max(offers.ARG_MAX, 80))]
    assert music_say.parse(raw, "music.about")["options"] == []                                           # 「说说这首」不给按钮
    assert music_say.parse(raw, "music.first")["options"] == [] and music_say.parse(raw, "music.many")["options"] == []   # 她只是说一句的两类也不给按钮（2026-11-12）
    assert music_say.parse('{"line": "", "options": []}', "music.first") is None                         # 她觉得不用说
    # offers.offer 放宽到 300 字，不再把 240 字的话硬腰斩到 200 字
    long230 = "这是一句挺有温度的话。" * 20
    assert len(long230) == 220
    assert music_say.parse(json.dumps({"line": long230}), "music.about")["line"] == long230
    assert len(music_say.parse(json.dumps({"line": "长" * 300}), "music.about")["line"]) <= music_say.LINE_MAX + 1
    # music.star 已接通到 music.repeat
    rep_offer = music_say.parse(json.dumps({"line": "单曲循环好几遍啦", "options": [{"label": "收藏", "action": "music.star"}]}), "music.repeat")
    assert rep_offer["options"] == [{"label": "收藏", "action": "music.star"}]
    with pytest.raises(music_say.PickError):
        music_say.parse("我觉得这首不错", "music.about")


@pytest.mark.asyncio
async def test_say_prompt_omits_options_when_allowed_empty_and_avoids_duplicate_context():
    from hakoniwa.brain.llm import Config
    seen = {}

    def answer(prompt):
        seen["prompt"] = prompt
        return {"line": "这首歌氛围很棒。"}

    cfg = Config("openai", "https://gw.test/v1", "sk", "m-deep", "m-fast", True)
    await music_say.say(
        cfg, "music.about", taste={"counts": {}}, library=None, recent=[],
        song={"title": "夜航星", "artist": "示例乐队", "album": "示例乐队", "playCount": 3},
        lyrics=["第一行歌词"], facts={}, about_user="",
        local_now=datetime(2026, 11, 23, 21, 0, tzinfo=ZoneInfo("Asia/Tokyo")),
        transport=httpx.MockTransport(Model(answer).handler),
        song_context="正在放：《夜航星》示例乐队（专辑《示例乐队》）\n歌词（曲库缓存，只供你理解这首歌，不要大段引用）：\n第一行歌词",
    )
    prompt = seen["prompt"]
    assert "选项是他可以直接点的按钮" not in prompt and '"options"' not in prompt
    assert "这首歌的资料：" not in prompt and "完整歌词（曲库里的）：" not in prompt


@pytest.mark.asyncio
async def test_choose_online_first_and_repeat_fallback_to_many_without_db():
    """纯单测覆盖：在线新歌（library_song=None）触发 music.first；repeat 7天锁命中时优雅降级到 music.many。"""
    class FakeConn:
        def __init__(self, *, plays=0, finished_week=0, recent_kinds=()):
            self.plays = plays
            self.finished_week = finished_week
            self.recent_kinds = set(recent_kinds)

        async def fetchrow(self, sql, *args):
            return {"plays": self.plays, "finished_week": self.finished_week}

        async def fetchval(self, sql, *args):
            if "FROM nijika_offers" in sql:
                return 1 if args[1] in self.recent_kinds else None
            return None

    now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    # 1. 在线新歌（library_song=None）触发 music.first
    kind, why, _ = await music_say.choose(FakeConn(plays=0, finished_week=0), O, "song", "online:youtube:new1", None, now)
    assert kind == "music.first" and why == ""
    # 2. repeat 命中 7 天静默锁，但 playCount 满足 many 且 many 未静默 -> 降级到 music.many
    kind2, why2, facts2 = await music_say.choose(
        FakeConn(plays=3, finished_week=3, recent_kinds={"music.repeat"}), O, "song", "s1", {"playCount": 10}, now,
    )
    assert kind2 == "music.many" and why2 == "" and "曲库里所有设备合计播放" in facts2
    # 3. repeat 命中 7 天静默锁且不满足 many -> 返回已说过
    kind3, why3, _ = await music_say.choose(
        FakeConn(plays=3, finished_week=3, recent_kinds={"music.repeat"}), O, "song", "s1", {"playCount": 3}, now,
    )
    assert kind3 == "" and why3 == "这首歌这一周已经说过了"


@pytest.mark.asyncio(loop_scope="session")
async def test_say_endpoint_model_speaks_and_outcomes_are_logged(client, pool, monkeypatch):
    script = [{"line": "我印象里这是动画的片头曲，鼓点很冲。", "options": []},
              {"line": "连着切了三首，想换个方向吗？", "options": [{"label": "安静点", "action": "music.steer", "arg": "安静的女声"}, {"label": "收藏", "action": "music.star"}]},
              {"line": "", "options": []}]
    model = Model(lambda prompt: script.pop(0))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "chaoyi", "password": PASSWORD}, headers=client.h)
    say = lambda trigger, sid="so1": client.post("/api/music/say", json={"trigger": trigger, "song_id": sid}, headers=client.h)
    assert say("about").json()["reason"].startswith("管家的模型还没开") and model.requests == []
    client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h)
    assert say("whatever").status_code == 400 and say("about", "bad id").status_code == 400
    # 说说这首：用户要的，直接问她
    a = say("about").json()["offer"]
    assert a["kind"] == "music.about" and a["line"].startswith("我印象里") and a["options"] == [] and a["mutable"] is False and a["id"]
    prompt = model.requests[-1]["messages"][-1]["content"]
    for must in ("他点了「说说这首」", "正在放：《青春コンプレックス》 示例乐队", "专辑《示例乐队》", "完整歌词", "一行", "要说明是你的印象", "把 line 留空"):
        assert must in prompt, must
    assert "可用动作：\n" not in prompt and "箱庭助手" in model.requests[-1]["messages"][0]["content"]
    # 连切三首：记录播放的回包里带提示；她给的选项里不属于这一类的丢掉
    assert say("skips").json() == {"offer": None, "reason": "没有连着切三首"}
    n = len(model.requests)
    hints = [client.post("/api/music/plays", json=play(f"sk{i}", listened=4, position=4, reason="changed") | {"song": {"id": f"sk{i}", "title": f"切歌{i}", "artist": "示例乐队", "album": "示例乐队", "albumId": "al1", "duration": 204}}, headers=client.h).json().get("hint") for i in range(3)]
    assert hints == [None, None, "skips"] and len(model.requests) == n                                      # 提示本身不调模型
    s = say("skips").json()["offer"]
    assert s["kind"] == "music.skips" and s["mutable"] is True and s["options"] == [{"label": "安静点", "action": "music.steer", "arg": "安静的女声"}]
    assert "music.steer" in model.requests[-1]["messages"][-1]["content"] and "music.star：" not in model.requests[-1]["messages"][-1]["content"]
    # 阶段 2 解绑：取消 10 分钟硬冷却，直接问她，她自己判断不用说即返回不记提议
    assert say("song", "brandnew").json() == {"offer": None, "reason": "她觉得这会儿不用说"}
    client.post("/api/music/plays", json=play("so1"), headers=client.h)                                       # 放过一次、曲库没记录：不是第一次，也没听很多次
    assert say("song", "so1").json()["reason"] == "这首没什么特别的"
    # 后来怎么样：点了方向（采纳）；只认第一次；别再提这个
    out = lambda oid, **body: client.post(f"/api/offers/{oid}", json=body, headers=client.h)
    assert out(s["id"], outcome="adopted", action="music.steer").json() == {"ok": True}
    assert out(s["id"], outcome="ignored").json() == {"ok": False}
    assert out(a["id"], outcome="whatever").status_code == 400 and out(a["id"], outcome="adopted", action="music.pause").status_code == 400
    assert out(a["id"], outcome="ignored").json() == {"ok": True}
    assert out(s["id"], outcome="rejected", action="mute", mute=True).json() == {"ok": False}             # 已经定过了，但「别再提」照样生效
    st = client.get("/api/offers/stats").json()
    assert st["muted"] == ["music.skips"] and {k["kind"]: (k["shown"], k["adopted"], k["ignored"]) for k in st["kinds"]} == {"music.about": (1, 0, 1), "music.skips": (1, 1, 0)}
    assert client.post("/api/offers/mute", json={"kind": "music.skips", "on": False}, headers=client.h).json()["muted"] == []
    async with pool.acquire() as c:
        assert [r["ok"] for r in await c.fetch("SELECT ok FROM audit_log WHERE action='music_say' ORDER BY id")] == [False, True, True, True]
        writer = await create_key(c, "writer", ["read", "write", "sealed"])
    k = {"Authorization": f"Bearer {writer}"}
    assert client.post("/api/music/say", json={"trigger": "about", "song_id": "so1"}, headers=k).status_code == 403
    assert client.post(f"/api/offers/{a['id']}", json={"outcome": "adopted"}, headers=k).status_code == 403 and client.get("/api/offers/stats", headers=k).status_code == 403


@pytest.mark.asyncio(loop_scope="session")
async def test_continue_offer_is_logged_and_direction_reaches_her(client, pool, monkeypatch):
    model = Model(lambda prompt: {"picks": [{"n": 1}], "line": "换成安静的了。", "options": [{"label": "撤掉", "action": "music.undo_picks"}, {"label": "收藏", "action": "music.star"}]})
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "chaoyi", "password": PASSWORD}, headers=client.h)
    client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h)
    r = client.post("/api/music/continue", json={"queue": ["so1"], "direction": "安静的女声"}, headers=client.h).json()
    assert r["offer"]["id"] and r["offer"]["mutable"] is False and r["offer"]["options"] == [{"label": "撤掉", "action": "music.undo_picks"}]
    assert "他点了你给的选项：「安静的女声」" in model.requests[-1]["messages"][-1]["content"]
    # 接歌后播放器照常继续；没有按按钮，不记成他的态度。
    assert client.post(f"/api/offers/{r['offer']['id']}", json={"outcome": "ignored"}, headers=client.h).json() == {"ok": True}
    async with pool.acquire() as c:
        assert tuple(await c.fetchrow("SELECT outcome, action FROM nijika_offers WHERE id=$1", r["offer"]["id"])) == ("ignored", "")


@pytest.mark.asyncio(loop_scope="session")
async def test_listening_block_for_everyday_chat(pool, clean):
    tz = ZoneInfo("Asia/Tokyo")
    async with pool.acquire() as c:
        assert await music_history.block(c, tz) == ""
        at = datetime.now(timezone.utc) - timedelta(hours=1)
        for _ in range(3):
            await add(c, "許巍", "蓝莲花", "finished", 240, at)
        await add(c, "某乐队", "吵的歌", "skipped", 5, at, queued_by="nijika")
        text = await music_history.block(c, tz)
    assert "共 4 次播放，听完 3，切掉 1" in text and "許巍（12 分钟）" in text and "这周反复听：《蓝莲花》許巍（听完 3 次）" in text
    assert "你排的歌他放了 1 次，听完 0，切掉 1" in text and "最近几首：" in text and at.astimezone(tz).strftime("%m-%d %H:%M") in text
    async with pool.acquire() as c:
        sid = "11111111-2222-3333-4444-555555555555"
        from hakoniwa import music_control
        await music_control.heartbeat(c, sid, O, {"revision": 1, "status": "playing", "song": {"id": "so9", "title": "夜航星", "artist": "示例乐队", "by": "nijika", "why": "深夜适合安静吉他"}}, True)
        await offers.log(c, O, offers.offer("music.about", "这段前奏的木吉他很干净。"), song_id="so9")
        live_text = await music_history.block(c, tz)
        # 阶段 2 解绑：角落挂着「等你定」不再跨模块硬封锁音乐开口
        say_row = await offers.log(c, O, {"kind": offers.SAY, "line": "有 1 件事等你定", "options": []})
        assert await offers.quiet(c, O, "music.repeat", datetime.now(timezone.utc)) == ""
        await offers.decide(c, O, say_row["id"], "ignored")
    assert "正在放：《夜航星》示例乐队（你排进队列的，当时理由：深夜适合安静吉他）" in live_text
    assert "这段前奏的木吉他很干净。" in live_text and "刚挂在音乐旁" in live_text
