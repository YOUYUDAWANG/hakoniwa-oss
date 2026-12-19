"""听歌页的「为你」：今日一批（她挑的，一天一份）和新发现（没听过的，程序合的）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import music_foryou, music_recs, server
from hakoniwa.http_core import today

from test_music import PASSWORD, client  # noqa: F401
from test_music_picks import Model


def pick_first(n, line="今天先从熟的起，中间夹几首新的。"):
    def answer(prompt):
        rows = prompt.split("候选（只能从这里挑）：\n")[1].split("\n\n")[0].split("\n")
        return {"picks": [{"n": r.split(" | ")[0], "why": "顺"} for r in rows[:n]], "line": line, "options": []}
    return answer


def test_song_view_keeps_what_the_player_needs_and_names_the_sources():
    from hakoniwa import music_picks
    assert music_foryou.LINE_MAX == music_picks.LINE_MAX
    view = music_foryou.song_view({"id": "online:youtube:a", "title": "夜の歌", "artist": "甲歌手", "duration": 200, "online": True, "provider": "youtube",
                                   "routes": ["ytm_home", "ne_daily", "不认识的路"], "score": 2.1, "path": "/secret", "playCount": 3, "why": "顺", "novel": True, "album": ""})
    assert view == {"id": "online:youtube:a", "title": "夜の歌", "artist": "甲歌手", "duration": 200, "online": True, "provider": "youtube", "why": "顺", "novel": True,
                    "reasonTag": "网易云漫游", "note": "YT Music 首页推荐、网易云每日推荐"}

    lib_view = music_foryou.song_view({
        "id": "lib-flac-1", "title": "サンクチュアリ", "artist": "鹿乃", "artistId": "ar-1",
        "album": "nowhere", "albumId": "al-1", "coverArt": "al-al-1", "duration": 236,
        "suffix": "flac", "bitRate": 1072, "size": 31648163,
        "trackGain": -4.2, "trackPeak": 0.98, "albumGain": -3.9, "albumPeak": 1.0,
        "path": "/secret/sanctuary.flac", "playCount": 12,
    })
    assert lib_view == {
        "id": "lib-flac-1", "title": "サンクチュアリ", "artist": "鹿乃", "artistId": "ar-1",
        "album": "nowhere", "albumId": "al-1", "coverArt": "al-al-1", "duration": 236,
        "suffix": "flac", "bitRate": 1072, "size": 31648163,
        "trackGain": -4.2, "trackPeak": 0.98, "albumGain": -3.9, "albumPeak": 1.0,
    }


@pytest.mark.asyncio(loop_scope="session")
async def test_foryou_gives_new_songs_at_once_and_her_daily_batch_once_a_day(client, pool, monkeypatch):
    music_recs._CACHE.clear()
    music_foryou._FRESH.clear()
    model = Model(pick_first(3))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    monkeypatch.setattr(server.state, "music_foryou_busy", None, raising=False)
    empty = client.get("/api/music/foryou").json()
    assert empty["daily"] is None and empty["fresh"] is None                     # 没连曲库：两样都没有
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    assert client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h).status_code == 200

    first = client.get("/api/music/foryou").json()
    assert first["daily"] is None and model.requests == []                       # 读接口不顺手调模型
    fresh = first["fresh"]["songs"]
    assert fresh and all(s["novel"] for s in fresh) and all("path" not in s and "score" not in s for s in fresh)
    assert {"rnd0", "rnd2"} <= {s["id"] for s in fresh} and not {s["id"] for s in fresh} & {"rnd1", "rnd3", "rnd5", "rnd7"}      # 假曲库里放过的那几首不在里面

    made = client.post("/api/music/foryou/daily", json={}, headers=client.h).json()["daily"]
    assert len(made["songs"]) == 3 and made["line"] == "今天先从熟的起，中间夹几首新的。" and made["songs"][0]["why"] == "顺"
    prompt = model.requests[-1]["messages"][-1]["content"]
    assert "今日一批" in prompt and "挑 20 首" in prompt and "可用动作：" not in prompt
    assert client.get("/api/music/foryou").json()["daily"]["songs"] == made["songs"]
    n = len(model.requests)
    assert client.post("/api/music/foryou/daily", json={}, headers=client.h).json()["daily"]["songs"] == made["songs"] and len(model.requests) == n      # 当天有了就不再挑

    model.answer = pick_first(2, line="换一批：这次轻一点。")
    again = client.post("/api/music/foryou/daily", json={"again": True}, headers=client.h).json()["daily"]
    assert len(again["songs"]) == 2 and again["line"] == "换一批：这次轻一点。" and len(model.requests) == n + 1
    assert "他刚点了「换一批」" in model.requests[-1]["messages"][-1]["content"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_foryou") == 1          # 一天一份，换一批是盖掉
        assert [r["ok"] for r in await c.fetch("SELECT ok FROM audit_log WHERE action='music_foryou_daily' ORDER BY id")] == [True, True]

    # 切推荐风格：记住；新发现按新风格重合；今天挑好的那一批不动
    assert client.get("/api/music/foryou").json()["style"] == "balanced"
    assert client.post("/api/music/rec-style", json={"style": "explore"}, headers=client.h).json() == {"ok": True, "style": "explore"}
    assert client.post("/api/music/rec-style", json={"style": "wild"}, headers=client.h).status_code == 400
    after = client.get("/api/music/foryou").json()
    assert after["style"] == "explore" and [x["id"] for x in after["styles"]] == ["familiar", "balanced", "explore"] and after["daily"]["songs"] == again["songs"]
    client.post("/api/music/foryou/daily", json={"again": True}, headers=client.h)
    assert "调成了「探索」" in model.requests[-1]["messages"][-1]["content"]
    again = client.get("/api/music/foryou").json()["daily"]

    # 模型没挑成：留着原来那份，照实说原因
    model.answer = lambda prompt: "我不知道"
    bad = client.post("/api/music/foryou/daily", json={"again": True}, headers=client.h).json()
    assert bad["daily"]["songs"] == again["songs"] and "没按格式" in bad["reason"]


def test_empty_daily_card_does_not_borrow_fresh_covers():
    """当天还没有今日精选时，首页双主舞台不拿「新发现」的歌来冒充今日精选封面。"""
    src = (Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space" / "music-radio-view.js").read_text(encoding="utf-8")
    assert "const dailyCovers = dailySongs.slice(0, 4)" in src
    assert "dailySongs.length ? dailySongs : freshSongs" not in src


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_batch_is_the_same_one_whichever_device_asks(client, pool):
    """2026-11-24：Mac · Chrome 00:11 写下的那一批，换一台（这里是本机开发身份 owner:dev）来读仍是这一份，不再插第二行。"""
    day = today()
    mac = "owner:passkey:Mac · Chrome"
    kept = [{"id": "online:youtube:kept", "title": "夜の歌", "artist": "甲歌手", "coverArt": "al-kept", "why": "顺"}]
    nxt = [{"id": "online:youtube:next", "title": "另一首", "artist": "乙", "coverArt": "al-next", "why": "换"}]
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_foryou WHERE day=$1", day)
        await c.execute(
            "INSERT INTO music_foryou(owner, day, songs, line, created_at) VALUES ($1, $2, $3::jsonb, $4, $5)",
            mac, day, json.dumps(kept, ensure_ascii=False), "已经挑好了",
            datetime(day.year, day.month, day.day, 0, 11, tzinfo=ZoneInfo("Asia/Tokyo")))
    try:
        got = client.get("/api/music/foryou").json()
        assert got["day"] == day.isoformat() and got["daily"]["songs"] == kept and got["daily"]["line"] == "已经挑好了"
        asked = client.post("/api/music/foryou/daily", json={}, headers=client.h).json()
        assert asked["daily"]["songs"] == kept
        async with pool.acquire() as c:
            assert [r["owner"] for r in await c.fetch("SELECT owner FROM music_foryou WHERE day=$1 ORDER BY owner", day)] == [mac]
            saved = await music_foryou.save_daily(c, "owner:passkey:Android · Chrome", day, nxt, "换过", {})
            rows = await c.fetch("SELECT owner, songs FROM music_foryou WHERE day=$1 ORDER BY owner", day)
        stored = rows[0]["songs"]
        stored = stored if isinstance(stored, list) else json.loads(stored)
        assert saved["songs"] == nxt and len(rows) == 1 and rows[0]["owner"] == mac and stored == nxt
        async with pool.acquire() as c:
            await c.execute("DELETE FROM music_foryou WHERE day=$1", day)
            await music_foryou.save_daily(c, "owner:passkey:Android · Chrome", day, kept, "这台先写", {})
            await music_foryou.save_daily(c, mac, day, nxt, "另一台盖掉", {})
            owners = [r["owner"] for r in await c.fetch("SELECT owner FROM music_foryou WHERE day=$1", day)]
        assert owners == ["owner:passkey:Android · Chrome"]
    finally:
        async with pool.acquire() as c:
            await c.execute("DELETE FROM music_foryou WHERE day=$1", day)


class FakeYtm:
    """YouTube Music 首页的两张 mix：每日推荐、新歌混合。after 给了就从那首往下接。"""
    def __init__(self, pages):
        self.pages, self.calls, self.closed = pages, [], False

    async def browse(self, kind, params):
        self.calls.append((kind, dict(params)))
        key = (kind, params.get("after", ""))
        return {"title": {"ytm-daily-mix": "毎日のおすすめ", "ytm-new-mix": "ニューリリースミックス"}.get(kind, ""),
                "tracks": [{"id": f"online:youtube:{v}", "title": t, "artist": a, "duration": d, "provider": "youtube"} for v, t, a, d in self.pages.get(key, [])]}

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio(loop_scope="session")
async def test_ytm_mix_drops_disliked_streams_and_duplicates_and_continues_when_short():
    ytm = FakeYtm({
        ("ytm-new-mix", ""): [("a0000000001", "夜の歌", "甲歌手", 200), ("b0000000001", "🎵24H Playlist", "某频道", 86400),
                              ("c0000000001", "夜の歌", "甲歌手", 201), ("d0000000001", "不喜欢的", "乙", 200)],
        ("ytm-new-mix", "a0000000001"): [("e0000000001", "朝の歌", "丙", 210)],
    })
    songs, title = await music_foryou.ytm_mix(ytm, "new", avoid={"online:youtube:d0000000001"}, after="a0000000001")
    assert title == "ニューリリースミックス"
    assert [s["id"] for s in songs] == ["online:youtube:e0000000001", "online:youtube:a0000000001"]
    assert ytm.calls == [("ytm-new-mix", {"after": "a0000000001"}), ("ytm-new-mix", {})]

    ytm.calls.clear()
    await music_foryou.ytm_mix(ytm, "new", avoid=set(), after="a0000000001", refresh=True)
    assert ytm.calls == [("ytm-new-mix", {"after": "a0000000001", "refresh": "1"}), ("ytm-new-mix", {"refresh": "1"})]


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_and_fresh_come_from_youtube_music_when_it_is_connected(client, pool, monkeypatch):
    """2026-12-06 需求：「今日精选和新发现也换成ytm的」。今日精选 = 毎日のおすすめ，新发现 = ニューリリースミックス，不再让模型挑。"""
    from hakoniwa import music_online
    music_recs._CACHE.clear()
    music_foryou._FRESH.clear()
    monkeypatch.setattr(server.state, "music_foryou_busy", None, raising=False)
    model = Model(pick_first(3))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    pages = {("ytm-daily-mix", ""): [(f"day{i:08d}", f"日{i}", "花譜", 200) for i in range(40)],
             ("ytm-new-mix", ""): [(f"new{i:08d}", f"新{i}", "理芽", 200) for i in range(40)],
             ("ytm-daily-mix", "day00000039"): [(f"more{i:07d}", f"续{i}", "明透", 200) for i in range(20)]}
    made: list[FakeYtm] = []
    monkeypatch.setattr(music_online.OnlineClient, "from_settings", classmethod(lambda cls, *a, **k: made.append(FakeYtm(pages)) or made[-1]))
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)

    fresh = client.get("/api/music/foryou").json()["fresh"]["songs"]
    assert len(fresh) == music_foryou.FRESH_COUNT and fresh[0]["id"] == "online:youtube:new00000000"
    daily = client.post("/api/music/foryou/daily", json={}, headers=client.h).json()["daily"]
    assert len(daily["songs"]) == 40 and daily["songs"][0]["id"] == "online:youtube:day00000000"
    assert daily["line"] == "YouTube Music · 毎日のおすすめ" and model.requests == []
    again = client.post("/api/music/foryou/daily", json={"again": True}, headers=client.h).json()["daily"]
    assert [s["id"] for s in again["songs"]][:2] == ["online:youtube:more0000000", "online:youtube:more0000001"] and len(again["songs"]) == 20
    assert all(o.closed for o in made)


@pytest.mark.asyncio(loop_scope="session")
async def test_three_batches_follow_ytm_even_after_losing_the_cache(client, pool, monkeypatch):
    from hakoniwa import music_online

    music_foryou._FRESH.clear()
    monkeypatch.setattr(server.state, "music_foryou_busy", None, raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    pages = {}
    for which, size in [("new", 30), ("daily", 50)]:
        tracks = [(f"v{(i * 37) % 163:010}", f"歌{i}", "同じ歌手", 201) for i in range(160)]
        for i in (0, size, size * 2):
            cursor = tracks[i - 1][0] if i else ""
            alias = [("a0000000000", "歌0", "同じ歌手", 201)] if i else []
            pages[(f"ytm-{which}-mix", cursor)] = alias + tracks[i:i + 50]
    ytm = FakeYtm(pages)
    monkeypatch.setattr(music_online.OnlineClient, "from_settings", classmethod(lambda cls, *a, **k: ytm))
    for i in range(3):
        if i == 2:
            music_foryou._FRESH.clear()
        fresh = client.get("/api/music/foryou" + ("?refresh=1" if i else "")).json()["fresh"]["songs"]
        daily = client.post("/api/music/foryou/daily", json={"again": bool(i)}, headers=client.h).json()["daily"]["songs"]
        for batch, size in [(fresh, 30), (daily, 50)]:
            assert [s["title"] for s in batch] == [f"歌{j}" for j in range(i * size, (i + 1) * size)]
        assert client.get("/api/music/foryou").json()["fresh"]["songs"] == fresh
    assert len(ytm.calls) == 6


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_and_fresh_advance_across_days_when_ytm_mix_only_updates_weekly(client, pool, monkeypatch):
    """回归（2026-12-18）：YTM 的「おすすめのミックス」（每周三更新）与「ニューリリースミックス」（每周五更新）
    在一周内首页返回同一批歌。新的一天首次生成（again=False / 无 refresh）也必须排除近 7 天已推并续接游标。"""
    from hakoniwa import music_online

    music_foryou._FRESH.clear()
    monkeypatch.setattr(server.state, "music_foryou_busy", None, raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)

    day = today()
    yesterday = day - timedelta(days=1)
    yesterday_ts = datetime(yesterday.year, yesterday.month, yesterday.day, 9, 0, tzinfo=ZoneInfo("Asia/Tokyo"))

    daily_page1 = [(f"d1_{i:08d}", f"旧日{i}", "花譜", 200) for i in range(50)]
    daily_page2 = [(f"d2_{i:08d}", f"新日{i}", "理芽", 200) for i in range(50)]
    fresh_page1 = [(f"f1_{i:08d}", f"旧新{i}", "明透", 200) for i in range(30)]
    fresh_page2 = [(f"f2_{i:08d}", f"新新{i}", "幸祜", 200) for i in range(30)]
    pages = {
        ("ytm-daily-mix", ""): daily_page1,
        ("ytm-daily-mix", daily_page1[-1][0]): daily_page1 + daily_page2,
        ("ytm-new-mix", ""): fresh_page1,
        ("ytm-new-mix", fresh_page1[-1][0]): fresh_page1 + fresh_page2,
    }
    ytm = FakeYtm(pages)
    monkeypatch.setattr(music_online.OnlineClient, "from_settings", classmethod(lambda cls, *a, **k: ytm))

    yesterday_daily = [{"id": f"online:youtube:{v}", "title": t, "artist": a, "duration": d} for v, t, a, d in daily_page1]
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_foryou WHERE day IN ($1, $2)", yesterday, day)
        await c.execute("DELETE FROM music_rec_picks WHERE surface IN ('foryou_daily', 'foryou_fresh')")
        await c.execute(
            "INSERT INTO music_foryou(owner, day, songs, line, created_at) VALUES ($1, $2, $3::jsonb, $4, $5)",
            "owner", yesterday, json.dumps(yesterday_daily, ensure_ascii=False), "YouTube Music · 毎日のおすすめ", yesterday_ts,
        )
        for v, t, a, _ in fresh_page1:
            await c.execute(
                """INSERT INTO music_rec_picks(owner, batch, surface, song_id, title, artist, created_at)
                   VALUES ($1, $2, 'foryou_fresh', $3, $4, $5, $6)""",
                "owner", "yday-fresh", f"online:youtube:{v}", t, a, yesterday_ts,
            )

    try:
        fresh = client.get("/api/music/foryou").json()["fresh"]["songs"]
        assert len(fresh) == 30
        assert {s["id"] for s in fresh}.isdisjoint({f"online:youtube:{v}" for v, *_ in fresh_page1})
        assert fresh[0]["id"] == f"online:youtube:{fresh_page2[0][0]}"

        daily = client.post("/api/music/foryou/daily", json={}, headers=client.h).json()["daily"]["songs"]
        assert len(daily) == 50
        assert {s["id"] for s in daily}.isdisjoint({s["id"] for s in yesterday_daily})
        assert daily[0]["id"] == f"online:youtube:{daily_page2[0][0]}"
    finally:
        async with pool.acquire() as c:
            await c.execute("DELETE FROM music_foryou WHERE day IN ($1, $2)", yesterday, day)
            await c.execute("DELETE FROM music_rec_picks WHERE surface IN ('foryou_daily', 'foryou_fresh')")


def test_ytm_home_rotates_across_days_and_refresh_and_demotes_recent():
    """ytm-home 同一天稳定、跨天自然轮换、点 refresh=1 跳过刚展示的头部、近期听过的放后面、不喜欢的过滤掉。"""
    from hakoniwa import music_online

    def make_page():
        return {"sections": [{"title": "曲のミックス", "tracks": [
            {"id": f"online:youtube:t{i:010d}", "title": f"曲{i}", "artist": f"歌手{i}"} for i in range(18)
        ]}]}

    p1 = make_page()
    h1 = music_online._rotate_ytm_home_sections(p1, day_key="2026-12-18", bump=0)
    p1_again = make_page()
    music_online._rotate_ytm_home_sections(p1_again, day_key="2026-12-18", bump=0)
    assert [t["id"] for t in p1["sections"][0]["tracks"]] == [t["id"] for t in p1_again["sections"][0]["tracks"]]

    p_next_day = make_page()
    music_online._rotate_ytm_home_sections(p_next_day, day_key="2026-12-19", bump=0)
    assert [t["id"] for t in p1["sections"][0]["tracks"][:6]] != [t["id"] for t in p_next_day["sections"][0]["tracks"][:6]]

    p_refresh = make_page()
    music_online._rotate_ytm_home_sections(p_refresh, day_key="2026-12-18", bump=1, seen_head_ids=h1)
    assert set(t["id"] for t in p_refresh["sections"][0]["tracks"][:6]).isdisjoint(h1)

    p_filtered = make_page()
    music_online._rotate_ytm_home_sections(
        p_filtered, day_key="2026-12-18", bump=0,
        recent_ids={"online:youtube:t0000000000", "online:youtube:t0000000001"},
        avoided_ids={"online:youtube:t0000000002"},
    )
    ids = [t["id"] for t in p_filtered["sections"][0]["tracks"]]
    assert "online:youtube:t0000000002" not in ids
    assert set(ids[-2:]) == {"online:youtube:t0000000000", "online:youtube:t0000000001"}


def test_fresh_cache_expires_across_day_and_ytm_home_state_survives_non_refresh_reads():
    """对抗回归：1) _FRESH 跨午夜立即失效；2) ytm-home 换批后普通读请求不抹掉已排除头部。"""
    from hakoniwa import music_online

    d1, d2 = today() - timedelta(days=1), today()
    music_foryou.clear_fresh("owner")
    music_foryou.keep_fresh("owner", [{"id": "s1"}], "balanced", day=d1)
    assert music_foryou.fresh_cached("owner", "balanced", day=d1) == [{"id": "s1"}]
    assert music_foryou.fresh_cached("owner", "balanced", day=d2) is None
    music_foryou.clear_fresh("owner")

    # 模拟 ytm-home 状态机：首开 -> refresh 换批 -> 普通读不回退 -> 跨天重置
    st = None
    b0, ex0 = music_online._advance_ytm_home_state(st, day_key="2026-12-18", is_refresh=False)
    assert (b0, ex0) == (0, set())
    st = ("2026-12-18", b0, ex0, {"a1", "a2"})

    b1, ex1 = music_online._advance_ytm_home_state(st, day_key="2026-12-18", is_refresh=True)
    assert b1 == 1 and ex1 == {"a1", "a2"}
    st = ("2026-12-18", b1, ex1, {"b1", "b2"})

    b1_read, ex1_read = music_online._advance_ytm_home_state(st, day_key="2026-12-18", is_refresh=False)
    assert b1_read == 1 and ex1_read == {"a1", "a2"}

    b2, ex2 = music_online._advance_ytm_home_state(st, day_key="2026-12-18", is_refresh=True)
    assert b2 == 2 and ex2 == {"a1", "a2", "b1", "b2"}

    b_next, ex_next = music_online._advance_ytm_home_state(st, day_key="2026-12-19", is_refresh=False)
    assert (b_next, ex_next) == (0, set())


@pytest.mark.asyncio(loop_scope="session")
async def test_recent_daily_songs_ytm_only_skips_fallback_days_for_cursor(pool):
    """对抗回归：若昨天回退到了箱庭自选（mode=fast），ytm_only 游标跳过昨天而继续取前天真正的 YTM Discover Mix 末首。"""
    day = today()
    d_fast = day - timedelta(days=1)
    d_ytm = day - timedelta(days=2)
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_foryou WHERE day IN ($1, $2)", d_fast, d_ytm)
        await c.execute(
            "INSERT INTO music_foryou(owner, day, songs, line, usage) VALUES ($1, $2, $3::jsonb, $4, $5::jsonb)",
            "owner", d_ytm, json.dumps([{"id": "online:youtube:ytm_tail_01", "title": "YTM歌", "artist": "A"}]),
            "YouTube Music · 毎日のおすすめ", json.dumps({"mode": "ytm", "candidates": 1}),
        )
        await c.execute(
            "INSERT INTO music_foryou(owner, day, songs, line, usage) VALUES ($1, $2, $3::jsonb, $4, $5::jsonb)",
            "owner", d_fast, json.dumps([{"id": "online:youtube:non_mix_001", "title": "回退歌", "artist": "B"}]),
            "按「探索」口味合出的今日 20 首", json.dumps({"mode": "fast", "candidates": 1}),
        )
        try:
            all_prev = await music_foryou.recent_daily_songs(c, day, days=7)
            ytm_prev = await music_foryou.recent_daily_songs(c, day, days=7, ytm_only=True)
            assert {s["id"] for s in all_prev} == {"online:youtube:ytm_tail_01", "online:youtube:non_mix_001"}
            assert music_foryou.last_video(ytm_prev) == "ytm_tail_01"
        finally:
            await c.execute("DELETE FROM music_foryou WHERE day IN ($1, $2)", d_fast, d_ytm)


def test_handoff_ignores_cross_device_idle_zero_overwrite():
    """回归（2026-12-18）：未播过歌的标签页/冷启动残留（paused @ 0:00）不得跨设备覆盖另一台设备真实听到的歌。"""
    from hakoniwa import music_control

    now_dt = datetime(2026, 12, 18, 9, 10, tzinfo=ZoneInfo("Asia/Tokyo"))
    existing = {
        "device": "demo_usernomacbook-air-3 · f8f5",
        "song": {"id": "s-real", "title": "転がる岩、君に朝が降る"},
        "position": 149.8,
        "status": "paused",
        "updated_at": "2026-12-18T09:06:15+09:00",
    }
    idle_web = {"device": "web", "song": {"id": "s-stale", "title": "サマースクール"}, "position": 0.0, "status": "paused"}
    active_phone = {"device": "iPhone18,1 · a1b2", "song": {"id": "s-phone", "title": "怪獣"}, "position": 0.0, "status": "playing"}
    resumed_phone = {"device": "iPhone18,1 · a1b2", "song": {"id": "s-phone", "title": "怪獣"}, "position": 42.0, "status": "paused"}
    same_mac = {"device": "demo_usernomacbook-air-3 · f8f5", "song": {"id": "s-new", "title": "新歌"}, "position": 0.0, "status": "paused"}

    assert music_control._should_ignore_idle_handoff_overwrite(existing, idle_web, now_dt=now_dt) is True
    assert music_control._should_ignore_idle_handoff_overwrite(existing, active_phone, now_dt=now_dt) is False
    assert music_control._should_ignore_idle_handoff_overwrite(existing, resumed_phone, now_dt=now_dt) is False
    assert music_control._should_ignore_idle_handoff_overwrite(existing, same_mac, now_dt=now_dt) is False
