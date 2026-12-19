"""推荐管线（music_recs）：各家候选并成一份、过滤、按听歌记录打分、配一批；每一路的权重按结果调。"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from hakoniwa import music_picks, music_recs

from test_music_picks import CFG, NOW, Library, Model

LONG_AGO = "2026-09-01T00:00:00+00:00"


def lib(sid, title, artist, route="lib_artist", plays=3, **kw):
    return {"id": sid, "title": title, "artist": artist, "album": "专辑", "duration": 200, "playCount": plays, "played": "2099-01-01T00:00:00Z", "route": route} | kw


def on(sid, title, artist, dur=210.0, **kw):
    return {"id": f"online:{sid}", "title": title, "artist": artist, "album": "", "duration": dur, "provider": sid.split(":")[0],
            "sourceLabel": "YT Music", "online": True, "coverArt": f"online:{sid}"} | kw


def plays(*rows):
    return [{"song_id": f"p{i}", "title": t, "artist": a, "outcome": o} for i, (t, a, o) in enumerate(rows)]


def test_titles_and_artists_are_normalised_for_merging():
    assert music_recs.loose_title("夜の歌 (Cover)") == music_recs.loose_title("夜の歌") == music_recs.loose_title("夜の歌 -Live ver.-")
    assert music_recs.loose_title("夜の歌 feat. 某人") == music_recs.loose_title("夜の歌")
    assert music_recs.song_key("【歌ってみた】夜の歌 covered by 甲歌手", "甲歌手 Official") == music_recs.song_key("夜の歌 (Cover)", "甲歌手")
    assert music_recs.artist_keys("甲歌手, 乙歌手 feat. 丙歌手") == ["甲歌手", "乙歌手", "丙歌手"]
    assert music_recs.artist_keys("甲歌手（CV.某声优）") == ["甲歌手"]
    assert music_recs.artist_keys("甲歌手 - Topic") == ["甲歌手"]


@pytest.mark.parametrize("title", ["夜の歌 (Instrumental)", "夜の歌 (オリジナル・カラオケ)", "夜の歌 -off vocal-", "公演OPトーク", "作業用BGM メドレー"])
def test_backing_tracks_and_talk_are_junk(title):
    assert music_recs.is_junk(title)


@pytest.mark.parametrize("title", ["夜の歌", "ドラマツルギー", "ガールズトーク", "Talking to the Moon", "夜の歌 (Live)"])
def test_real_songs_are_not_junk(title):
    assert not music_recs.is_junk(title)


@pytest.mark.asyncio
async def test_same_song_from_several_routes_becomes_one_entry_and_ranks_higher():
    sig = music_recs.signals(plays(("别的歌", "甲歌手", "finished")))
    pool = await music_recs.build(
        [], {"ytm_home": [on("youtube:aaa", "夜の歌", "甲歌手"), on("youtube:bbb", "朝の歌", "甲歌手")],
             "ne_daily": [on("netease:111", "夜の歌", "甲歌手")]},
        sig=sig, avoid=set(), heard=set(), long_ago=LONG_AGO)
    assert [s["title"] for s in pool] == ["夜の歌", "朝の歌"]
    assert pool[0]["routes"] == ["ytm_home", "ne_daily"] and pool[0]["score"] > pool[1]["score"]
    assert "YT Music 首页推荐、网易云每日推荐" in pool[0]["source"] and "在线，不在曲库" in pool[0]["source"]
    assert pool[0]["novel"] and pool[0]["status"] == "没听过"


@pytest.mark.asyncio
async def test_online_song_already_in_library_is_swapped_for_the_library_copy():
    lookup = music_recs.library_lookup([("L1", "夜の歌 (Cover)", "甲歌手"), ("L2", "夜の歌 (Instrumental)", "甲歌手")])
    asked = []

    async def fetch(sid):
        asked.append(sid)
        return lib(sid, "夜の歌 (Cover)", "甲歌手", route="")

    pool = await music_recs.build([], {"ytm_mix": [on("youtube:aaa", "【歌ってみた】夜の歌 covered by 甲歌手", "甲歌手 Official")]},
                                  sig=music_recs.signals([]), avoid=set(), heard={"L1"}, long_ago=LONG_AGO, lookup=lookup, fetch_song=fetch)
    assert asked == ["L1"]
    assert [(s["id"], s["routes"], s["online"]) for s in pool] == [("L1", ["ytm_mix"], False)]
    assert "在线" not in pool[0]["source"]


@pytest.mark.asyncio
async def test_in_library_respects_version_tags_and_does_not_cross_substitute():
    """统一走 music_match.Index：Live / Instrumental / Remix / Acoustic / TV size 不能与曲库原版互相误替，同版本仍正常替换，且不再设 12 首截断。"""
    orig_lookup = music_recs.library_lookup([("L_ORIG", "夜の歌", "甲歌手"), ("L_LIVE", "朝の歌 (Live)", "甲歌手")])
    for online_title in ("夜の歌 (Live)", "夜の歌 (Instrumental)", "夜の歌 (Remix)", "夜の歌 (Acoustic)", "夜の歌 (TV size)"):
        assert orig_lookup.find(online_title, "甲歌手") is None

    # 曲库只有 Live 版时，在线原版不能被替换成 Live 版；在线也是 Live 版时才匹配
    assert orig_lookup.find("朝の歌", "甲歌手") is None
    assert orig_lookup.find("朝の歌 (Live)", "甲歌手")["id"] == "L_LIVE"

    asked: list[str] = []

    async def fetch(sid):
        asked.append(sid)
        return lib(sid, "朝の歌 (Live)" if sid == "L_LIVE" else "夜の歌", "甲歌手", route="")

    pool = await music_recs.build(
        [],
        {"ytm_home": [on("youtube:v_live", "夜の歌 (Live)", "甲歌手"), on("youtube:m_live", "朝の歌 (Live)", "甲歌手")]},
        sig=music_recs.signals([]), avoid=set(), heard=set(), long_ago=LONG_AGO, lookup=orig_lookup, fetch_song=fetch,
    )
    assert asked == ["L_LIVE"]
    by_id = {s["id"]: s for s in pool}
    assert "online:youtube:v_live" in by_id and by_id["online:youtube:v_live"]["online"] is True
    assert "L_LIVE" in by_id and by_id["L_LIVE"]["online"] is False

    # 删掉 LIB_MATCH_MAX=12 截断：15 首命中曲库的好歌全部换成曲库版，不再第 13 首起蒸发
    many_lookup = music_recs.library_lookup([(f"L{i}", f"曲目{i}", f"歌手{i}") for i in range(15)])
    fetched_many: list[str] = []

    async def fetch_many(sid):
        fetched_many.append(sid)
        i = sid[1:]
        return lib(sid, f"曲目{i}", f"歌手{i}", route="")

    many_pool = await music_recs.build(
        [], {"ytm_home": [on(f"youtube:m{i}", f"曲目{i}", f"歌手{i}") for i in range(15)]},
        sig=music_recs.signals([]), avoid=set(), heard=set(), long_ago=LONG_AGO, lookup=many_lookup, fetch_song=fetch_many,
    )
    assert len(fetched_many) == 15 and len(many_pool) == 15


@pytest.mark.asyncio
async def test_junk_avoided_and_queued_songs_are_left_out_while_missing_dur_tv_size_and_long_songs_pass():
    pool = await music_recs.build(
        [lib("k1", "夜の歌 (オリジナル・カラオケ)", "甲歌手", plays=0),
         lib("mc_hot", "MC2", "ヰ世界情緒", album="CANDY LIVE", plays=8),
         lib("mc_live", "MC12I SCREAM LIVE", "花譜", album="I SCREAM LIVE", plays=5),
         lib("drama_hot", "ボーナスドラマ", "THE IDOLM@STER", plays=4),
         lib("ok", "夜の歌", "甲歌手"),
         lib("banned_alt", "少放的歌 (Cover)", "丙歌手")],
        {"ytm_home": [on("youtube:nodur", "没时长", "乙歌手", dur=0), on("youtube:long", "两小时合集", "乙歌手", dur=7200),
                      on("youtube:tv", "青春 (TV Size)", "乙歌手", dur=89), on("youtube:epic", "十五分钟长曲", "乙歌手", dur=900),
                      on("youtube:inst", "朝の歌 (Instrumental)", "乙歌手"), on("youtube:queued", "队列里的", "乙歌手"),
                      on("youtube:banned", "少放的歌", "丙歌手"), on("youtube:good", "昼の歌", "乙歌手")]},
        sig=music_recs.signals([]), avoid={"online:youtube:queued"}, heard=set(), long_ago=LONG_AGO,
        avoided=[{"title": "少放的歌", "artist": "丙歌手"}])
    # 没时长、TV Size、15分钟正规长曲全部放行；纯伴奏、高频播过的整专 MC/广播剧、2小时合集、队列已有、拉黑曲全部滤掉
    assert sorted(s["id"] for s in pool) == ["ok", "online:youtube:epic", "online:youtube:good", "online:youtube:nodur", "online:youtube:tv"]


@pytest.mark.asyncio
async def test_score_follows_what_he_finished_and_skipped():
    sig = music_recs.signals(plays(*[("歌", "甲歌手", "finished")] * 9, *[("歌", "丙歌手", "skipped")] * 3, ("歌", "丙歌手", "finished")))
    assert music_recs.affinity(sig, "甲歌手") == 1.0
    assert music_recs.affinity(sig, "丙歌手") == -0.5
    assert music_recs.affinity(sig, "某频道", "【歌ってみた】昼の歌 / 甲歌手") > 0        # 歌手写在视频标题里
    pool = await music_recs.build([], {"ytm_home": [on("youtube:c", "新歌一", "丙歌手"), on("youtube:x", "新歌二", "没听过的人"), on("youtube:a", "新歌三", "甲歌手")]},
                                  sig=sig, avoid=set(), heard=set(), long_ago=LONG_AGO)
    assert [s["artist"] for s in pool] == ["甲歌手", "没听过的人", "丙歌手"]


@pytest.mark.asyncio
async def test_batch_keeps_room_for_new_songs_and_caps_one_artist():
    library = [lib(f"f{i}", f"熟歌{i}", f"熟人{i % 12}") for i in range(60)]
    online = {"ytm_home": [on(f"youtube:s{i}", f"独占{i}", "同一个人") for i in range(15)] + [on(f"youtube:n{i}", f"新歌{i}", f"新人{i % 10}") for i in range(30)]}
    pool = await music_recs.build(library, online, sig=music_recs.signals([]), avoid=set(), heard={f"f{i}" for i in range(60)}, long_ago=LONG_AGO, limit=40)
    assert len(pool) == 40
    assert sum(s["novel"] for s in pool) == 16          # 四成留给没听过的
    assert sum(s["artist"] == "同一个人" for s in pool) == music_recs.PER_ARTIST
    assert pool[:20] == sorted(pool[:20], key=lambda s: -s["score"])


def test_route_weights_move_with_results_and_stay_put_on_thin_data():
    assert music_recs.route_weights({"ytm_home": {"picked": 5, "played": 4, "finished": 4, "skipped": 0}}) == {}
    w = music_recs.route_weights({"ytm_home": {"picked": 40, "played": 30, "finished": 27, "skipped": 1},
                                  "ne_daily": {"picked": 40, "played": 30, "finished": 6, "skipped": 20},
                                  "lib_random": {"picked": 2, "played": 1, "finished": 0, "skipped": 1}})
    assert w["ytm_home"] > 1.0 > w["ne_daily"] >= 0.6
    assert 0.85 < w["lib_random"] <= 1.0             # 只放过一首：几乎不动


class Online:
    """假的在线音乐客户端：记下被要了什么；每日推荐那一路坏着。"""

    def __init__(self):
        self.calls: list[tuple] = []

    async def browse(self, kind, params):
        self.calls.append((kind, dict(params)))
        if kind == "daily":
            raise RuntimeError("没登录")
        if kind == "ytm-home":
            return {"tracks": [], "sections": [{"title": "为你推荐", "tracks": [on("youtube:h1", "首页的歌", "乙歌手")]}]}
        if kind == "ytm-radio":
            return {"tracks": [on("youtube:r1", "电台的歌", "乙歌手")]}
        return {"tracks": []}

    async def search(self, q, *, kind="all", sources="all", offset=0):
        self.calls.append(("search", q, kind, sources))
        return {"tracks": [on("youtube:s1", f"{q}的新歌", q), on("youtube:s2", "同名的别人的歌", "路人")]}


@pytest.mark.asyncio
async def test_each_platform_is_asked_and_one_failing_route_costs_only_itself():
    music_recs._CACHE.clear()
    oc = Online()
    got = await music_recs.online_candidates(oc, {"id": "online:youtube:seed1", "title": "正在放", "artist": "甲歌手"}, ["甲歌手"], random.Random(1))
    assert ("ytm-radio", {"id": "seed1"}) in oc.calls and ("search", "甲歌手", "song", "netease,qq,kuwo,youtube") in oc.calls
    assert [t["title"] for t in got["ytm_home"]] == ["首页的歌"] and [t["title"] for t in got["ytm_radio"]] == ["电台的歌"]
    assert got["ne_daily"] == []
    assert [t["title"] for t in got["artist_new"]] == ["甲歌手的新歌"]      # 搜歌手带出来的别人的歌不要
    before = len(oc.calls)
    await music_recs.online_candidates(oc, {"title": "曲库里的歌", "artist": "甲歌手"}, [], random.Random(1))
    kinds = [c[0] for c in oc.calls[before:]]
    assert "ytm-home" not in kinds and "daily" in kinds            # 取到过的用存着的；没取到的下次再试
    assert ("ytm-radio", {"q": "曲库里的歌 甲歌手"}) in oc.calls[before:]


@pytest.mark.asyncio
async def test_she_can_pick_an_online_song_and_the_player_gets_its_source():
    music_recs._CACHE.clear()

    def answer(prompt):
        line = next(ln for ln in prompt.splitlines() if "首页的歌" in ln)
        assert "YT Music 首页推荐" in line and "在线，不在曲库" in line and "曲库播放" not in line
        return {"picks": [{"n": line.split(" | ")[0], "why": "平台也在推"}], "line": "塞了一首新的", "options": []}

    model = Model(answer)
    out = await music_picks.propose(
        CFG, Library(), taste={"top_artists": [{"artist": "甲歌手", "minutes": 60, "finished": 9, "skipped": 0}]}, library=None, recent=[],
        now_playing={"title": "正在放", "artist": "甲歌手"}, about_user="", avoid=set(), heard=set(), rejected=[], local_now=NOW,
        transport=httpx.MockTransport(model.handler), rng=random.Random(3), online=Online(), plays=[])
    song = out["songs"][0]
    assert song["id"] == "online:youtube:h1" and song["online"] is True and song["provider"] == "youtube"
    assert song["routes"] == ["ytm_home"] and song["novel"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_route_stats_count_what_happened_to_her_picks(pool, clean):
    async with pool.acquire() as conn:
        await music_recs.log_picks(conn, "owner", "b1", [
            {"id": "s1", "title": "一", "artist": "甲", "routes": ["ytm_home", "ne_daily"], "score": 1.5, "novel": True, "online": True},
            {"id": "s2", "title": "二", "artist": "乙", "routes": ["lib_artist", "不认识的路"], "score": 1.0},
            {"id": "s3", "title": "三", "artist": "丙", "routes": ["ytm_home"]}])
        soon = datetime.now(timezone.utc) + timedelta(minutes=5)
        for sid, outcome, by in (("s1", "finished", "nijika"), ("s2", "skipped", "nijika"), ("s3", "finished", "user")):      # 他自己点的不算她推的
            await conn.execute("""INSERT INTO music_plays(owner, play_id, song_id, reason, outcome, queued_by, started_at)
                                  VALUES ('owner', $1, $2, 'ended', $3, $4, $5)""", f"play-{sid}", sid, outcome, by, soon)
        stats = await music_recs.route_stats(conn, "owner")
    assert stats["ytm_home"] == {"picked": 2, "played": 1, "finished": 1, "skipped": 0}
    assert stats["ne_daily"] == {"picked": 1, "played": 1, "finished": 1, "skipped": 0}
    assert stats["lib_artist"] == {"picked": 1, "played": 1, "finished": 0, "skipped": 1}
    assert "不认识的路" not in stats
    assert json.dumps(stats)


@pytest.mark.asyncio
async def test_explore_style_puts_unheard_artists_first_and_familiar_keeps_to_the_known():
    sig = music_recs.signals(plays(*[("歌", "甲歌手", "finished")] * 9))
    library = [lib(f"f{i}", f"熟歌{i}", "甲歌手") for i in range(8)]
    online = {"ytm_home": [on("youtube:a1", "甲的新歌", "甲歌手"), on("youtube:n1", "生人的歌一", "生人一"), on("youtube:n2", "生人的歌二", "生人二"),
                           on("youtube:n3", "生人的歌三", "生人一"), on("youtube:n4", "生人的歌四", "生人一")]}
    args = dict(sig=sig, avoid=set(), heard={f"f{i}" for i in range(8)}, long_ago=LONG_AGO, limit=6)
    explore = await music_recs.build(library, online, style="explore", **args)
    assert [s["artist"] for s in explore[:2]] == ["生人一", "生人二"] or [s["artist"] for s in explore[:2]] == ["生人二", "生人一"]
    assert explore[0]["status"] == "没听过，歌手也没听过" and explore[0]["new_artist"] and explore[0]["novel"]
    assert sum(s["novel"] for s in explore) >= 4                                   # 没听过的占大头
    assert sum(s["artist"] == "生人一" for s in explore) <= music_recs.STYLES["explore"]["per_artist"]
    assert sum(s["artist"] == "甲歌手" for s in explore[:5]) <= 2                  # 探索时熟歌手不霸榜
    familiar = await music_recs.build(library, online, style="familiar", **args)
    assert sum(s["novel"] for s in familiar) == 1 and familiar[0]["artist"] == "甲歌手"
    assert [s["title"] for s in familiar if s["novel"]] == ["甲的新歌"]              # 带的那一首新歌也是熟人的
    balanced = await music_recs.build(library, online, **args)
    assert sum(s["novel"] for s in familiar) < sum(s["novel"] for s in balanced) < sum(s["novel"] for s in explore)


@pytest.mark.asyncio
async def test_explore_asks_platforms_for_adjacent_artists_instead_of_more_of_the_same():
    music_recs._CACHE.clear()
    oc = Online()
    seeds = [{"title": "听完的歌", "artist": "乙歌手", "outcome": "finished"}]
    await music_recs.online_candidates(oc, {"title": "正在放", "artist": "甲歌手"}, ["甲歌手"], random.Random(1), style="explore", seeds=seeds)
    assert [c for c in oc.calls if c[0] == "fm"] == [("fm", {"batches": "4"}), *[("fm", {"mode": "EXPLORE", "batches": "3"})] * music_recs.EXPLORE_FM_CALLS]
    assert ("ytm-radio", {"q": "听完的歌 乙歌手"}) in oc.calls and ("ytm-radio", {"q": "正在放 甲歌手"}) in oc.calls
    assert not [c for c in oc.calls if c[0] == "search"]                        # 探索时不去搜常听歌手的歌


@pytest.mark.asyncio
async def test_her_brief_says_which_style_he_chose():
    music_recs._CACHE.clear()
    seen = {}

    def answer(prompt):
        seen["prompt"] = prompt
        line = next(ln for ln in prompt.splitlines() if "首页的歌" in ln)
        return {"picks": [{"n": line.split(" | ")[0], "why": "新"}], "line": "带你出去转转", "options": []}

    args = dict(taste={"top_artists": []}, library=None, recent=[], now_playing=None, about_user="", avoid=set(), heard=set(), rejected=[], local_now=NOW,
                rng=random.Random(3), online=Online(), plays=[])
    await music_picks.propose(CFG, Library(), transport=httpx.MockTransport(Model(answer).handler), style="explore", **args)
    assert "调成了「探索」" in seen["prompt"] and "歌手也没听过" in seen["prompt"]
    music_recs._CACHE.clear()
    await music_picks.propose(CFG, Library(), transport=httpx.MockTransport(Model(answer).handler), **args)
    assert "推荐风格" not in seen["prompt"]                                        # 平衡不用多说


@pytest.mark.asyncio(loop_scope="session")
async def test_style_is_remembered_and_only_known_styles_are_taken(pool, clean):
    async with pool.acquire() as conn:
        assert await music_recs.get_style(conn) == "balanced"
        assert await music_recs.set_style(conn, "explore", "owner") == "explore" and await music_recs.get_style(conn) == "explore"
        with pytest.raises(ValueError):
            await music_recs.set_style(conn, "wild", "owner")
        assert await music_recs.get_style(conn) == "explore"


@pytest.mark.asyncio
async def test_recent_session_skips_demotes_skipped_artist_in_pool_for():
    """最近 2 小时内被切掉的歌与同歌手其他歌在 pool_for 候选打分里立刻降权，超出窗口的不受影响。"""
    music_recs._CACHE.clear()
    now_dt = datetime(2026, 11, 27, 6, 55, tzinfo=timezone.utc)
    recent = [
        {"song_id": "online:youtube:skip1", "title": "旧天地", "artist": "被切歌手", "outcome": "skipped", "started_at": "2026-11-27T06:45:00+00:00"},
        {"song_id": "online:youtube:old1", "title": "老切歌", "artist": "老歌手", "outcome": "skipped", "started_at": "2026-11-27T02:00:00+00:00"},
        {"song_id": "online:youtube:fin1", "title": "听完的歌", "artist": "好听歌手", "outcome": "finished", "started_at": "2026-11-27T06:50:00+00:00"},
    ]
    skips = music_recs.recent_session_skips(recent, now_dt)
    assert [x["id"] for x in skips] == ["online:youtube:skip1"]

    class MiniOnline:
        async def browse(self, kind, params):
            if kind == "ytm-home":
                return {"tracks": [
                    on("youtube:skip1", "旧天地", "被切歌手"),
                    on("youtube:skip2", "同歌手另一首", "被切歌手"),
                    on("youtube:fresh1", "全新好歌", "新歌手甲"),
                ]}
            return {"tracks": []}

        async def search(self, *a, **kw):
            return {"tracks": []}

    pool = await music_picks.pool_for(
        Library(),
        {"top_artists": []},
        None,
        set(),
        set(),
        random.Random(1),
        online=MiniOnline(),
        plays=[],
        style="explore",
        recent=recent,
        local_now=now_dt,
    )
    by_id = {s["id"]: s for s in pool}
    assert "online:youtube:skip1" not in by_id
    assert by_id["online:youtube:fresh1"]["score"] > by_id["online:youtube:skip2"]["score"]


@pytest.mark.asyncio
async def test_fsrs_rediscovery_lifts_dormant_favorite_above_recently_looped_song():
    now_dt = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    recent_played = (now_dt - timedelta(hours=6)).isoformat()
    dormant_played = (now_dt - timedelta(days=45)).isoformat()
    skipped_played = (now_dt - timedelta(days=20)).isoformat()

    # 边界保护：缺失/非法/未来时间均返回 0.0，不影响既有合成夹具
    assert music_recs.fsrs_rediscovery_delta({"playCount": 5}, 3, 0, now=now_dt) == 0.0
    assert music_recs.fsrs_rediscovery_delta({"played": "bad-ts"}, 3, 0, now=now_dt) == 0.0
    assert music_recs.fsrs_rediscovery_delta({"played": "2099-01-01T00:00:00Z"}, 3, 0, now=now_dt) == 0.0

    # FSRS 幂律遗忘提取单调性：久违佳曲 > 2–7天平滑期 > 近期刚听；切歌主导不触发重逢加分
    d45 = music_recs.fsrs_rediscovery_delta({"played": dormant_played, "playCount": 6, "starred": True}, 4, 0, now=now_dt)
    d14 = music_recs.fsrs_rediscovery_delta({"played": (now_dt - timedelta(days=14)).isoformat(), "playCount": 6, "starred": True}, 4, 0, now=now_dt)
    d3 = music_recs.fsrs_rediscovery_delta({"played": (now_dt - timedelta(days=3)).isoformat(), "playCount": 6, "starred": True}, 4, 0, now=now_dt)
    d6h = music_recs.fsrs_rediscovery_delta({"played": recent_played, "playCount": 6, "starred": True}, 4, 0, now=now_dt)
    d_skip = music_recs.fsrs_rediscovery_delta({"played": skipped_played, "playCount": 4, "starred": False}, 1, 3, now=now_dt)
    assert d45 > d14 > d3 > 0.0
    assert d6h < -0.2
    assert d_skip == 0.0

    sig = music_recs.signals(plays(
        *[("循环歌", "甲歌手", "finished")] * 4,
        *[("沉睡红心", "甲歌手", "finished")] * 4,
        ("切歌多", "甲歌手", "finished"),
        ("切歌多", "甲歌手", "skipped"),
        ("切歌多", "甲歌手", "skipped"),
        ("切歌多", "甲歌手", "skipped"),
    ))
    pool = await music_recs.build(
        [
            lib("L-recent", "循环歌", "甲歌手", plays=6, played=recent_played, starred=True),
            lib("L-dormant", "沉睡红心", "甲歌手", plays=6, played=dormant_played, starred=True),
            lib("L-skip", "切歌多", "甲歌手", plays=4, played=skipped_played, starred=False),
        ],
        {},
        sig=sig,
        avoid=set(),
        heard={"L-recent", "L-dormant", "L-skip"},
        long_ago=(now_dt - timedelta(days=30)).isoformat(),
        now=now_dt,
    )
    assert [s["id"] for s in pool] == ["L-dormant", "L-recent", "L-skip"]
    assert pool[0]["status"] == "很久没听"



# ---------- 推荐批次：记下从哪个入口推的，按批次和播放对上（迁移 208） ----------

async def _play(conn, pid, sid, outcome, *, batch="", by="user", started=None, source=""):
    await conn.execute("""INSERT INTO music_plays(owner, play_id, song_id, reason, outcome, queued_by, started_at, rec_batch, play_source)
                          VALUES ('owner', $1, $2, 'ended', $3, $4, $5, $6, $7)""",
                       pid, sid, outcome, by, started or datetime.now(timezone.utc), batch, source)


@pytest.mark.asyncio(loop_scope="session")
async def test_log_picks_records_where_the_batch_came_from_and_its_order(pool, clean):
    songs = [{"id": "s1", "title": "一", "artist": "甲", "routes": ["ytm_home"]},
             {"id": "s2", "title": "二", "artist": "乙", "routes": ["ne_daily"]},
             {"id": "", "title": "没有编号的不记"}]
    async with pool.acquire() as conn:
        await music_recs.log_picks(conn, "owner", "b-radio", songs, surface="radio", station="radar")
        await music_recs.log_picks(conn, "owner", "b-plain", songs)                       # 不说来处：还是原来的 pick
        await music_recs.log_picks(conn, "owner", "b-odd", songs, surface="不认识的来处")  # 来处不认识也退回 pick，不写脏值
        rows = await conn.fetch("SELECT batch, song_id, surface, station, slot FROM music_rec_picks ORDER BY id")
    assert [tuple(r) for r in rows] == [
        ("b-radio", "s1", "radio", "radar", 1), ("b-radio", "s2", "radio", "radar", 2),
        ("b-plain", "s1", "pick", "", 1), ("b-plain", "s2", "pick", "", 2),
        ("b-odd", "s1", "pick", "", 1), ("b-odd", "s2", "pick", "", 2),
    ]


def test_tag_batch_stamps_every_song_with_its_batch_and_surface():
    songs = [{"id": "s1", "title": "一"}, {"id": "s2", "title": "二"}]
    assert music_recs.tag_batch(songs, "b1", "radio") == [
        {"id": "s1", "title": "一", "recBatch": "b1", "recSurface": "radio"},
        {"id": "s2", "title": "二", "recBatch": "b1", "recSurface": "radio"},
    ]
    assert "recBatch" not in songs[0]      # 不改调用方手里的那一份


@pytest.mark.asyncio(loop_scope="session")
async def test_route_stats_match_plays_by_batch_and_fall_back_to_the_time_window_only_for_old_plays(pool, clean):
    async with pool.acquire() as conn:
        await music_recs.log_picks(conn, "owner", "new", [{"id": "s1", "title": "一", "artist": "甲", "routes": ["ytm_home"]}])
        await music_recs.log_picks(conn, "owner", "new2", [{"id": "s2", "title": "二", "artist": "乙", "routes": ["ne_daily"]}])
        await music_recs.log_picks(conn, "owner", "old", [{"id": "s3", "title": "三", "artist": "丙", "routes": ["lib_artist"]}])
        soon = datetime.now(timezone.utc) + timedelta(minutes=5)
        # s1：带批次的播放，就算是「用户」排的也认 —— 电台和新发现是他自己点的，不是她排进队列的
        await _play(conn, "p1", "s1", "finished", batch="new", by="user")
        # s2：推出去 12 小时内放过同一首，但那次播放属于别的批次：不算这一批推中的
        await _play(conn, "p2", "s2", "finished", batch="some-other-batch", by="nijika", started=soon)
        # s3：老的播放记录没带批次，还是按原来的办法认
        await _play(conn, "p3", "s3", "skipped", by="nijika", started=soon)
        stats = await music_recs.route_stats(conn, "owner")
    assert stats["ytm_home"] == {"picked": 1, "played": 1, "finished": 1, "skipped": 0}
    assert stats["ne_daily"] == {"picked": 1, "played": 0, "finished": 0, "skipped": 0}     # 推了还没放：不当作不爱听
    assert stats["lib_artist"] == {"picked": 1, "played": 1, "finished": 0, "skipped": 1}


@pytest.mark.asyncio(loop_scope="session")
async def test_surface_stats_separate_each_entry_point(pool, clean):
    async with pool.acquire() as conn:
        for surface in ("radio", "foryou_daily", "nijika"):
            await music_recs.log_picks(conn, "owner", f"b-{surface}", [
                {"id": f"{surface}-1", "title": "一", "artist": "甲", "routes": ["ytm_home"]},
                {"id": f"{surface}-2", "title": "二", "artist": "乙", "routes": ["ne_daily"]},
                {"id": f"{surface}-3", "title": "三", "artist": "丙", "routes": ["lib_artist"]}], surface=surface)
        await _play(conn, "r1", "radio-1", "finished", batch="b-radio", source="radio")
        await _play(conn, "r2", "radio-2", "skipped", batch="b-radio", source="radio")
        await _play(conn, "d1", "foryou_daily-1", "skipped", batch="b-foryou_daily", source="foryou_daily")
        await _play(conn, "n1", "nijika-1", "finished", batch="b-nijika", source="nijika")
        await _play(conn, "n2", "nijika-2", "finished", batch="b-nijika", source="nijika")
        await _play(conn, "n3", "nijika-3", "finished", batch="b-nijika", source="nijika")
        got = await music_recs.surface_stats(conn, "owner")
    assert got == {
        "radio": {"picked": 3, "generated": 3, "presented": 0, "chosen": 2, "batches": 1, "played": 2, "finished": 1, "skipped": 1},
        "foryou_daily": {"picked": 3, "generated": 3, "presented": 0, "chosen": 1, "batches": 1, "played": 1, "finished": 0, "skipped": 1},
        "nijika": {"picked": 3, "generated": 3, "presented": 0, "chosen": 3, "batches": 1, "played": 3, "finished": 3, "skipped": 0},
    }
