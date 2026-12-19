"""统一音乐推荐与无限流电台引擎单元测试（2026-11-27）。"""

from __future__ import annotations

import random
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import music_radio, music_recs
from test_music import client  # noqa: F401


class FakeLibraryClient:
    def __init__(self):
        self._starred = [
            {"id": "s1", "title": "シリウスの心臓", "artist": "ヰ世界情緒", "albumId": "al1", "duration": 240, "playCount": 12, "played": "2026-08-01T00:00:00Z", "starred": True},
            {"id": "s2", "title": "食虫植物", "artist": "理芽", "albumId": "al2", "duration": 210, "playCount": 10, "played": "2026-11-01T00:00:00Z", "starred": True},
            {"id": "s3", "title": "青春コンプレックス", "artist": "結束バンド", "albumId": "al3", "duration": 203, "playCount": 8, "played": "2026-11-10T00:00:00Z", "starred": True},
            {"id": "s4", "title": "小さな恋のうた", "artist": "椎名真昼（CV.石見舞菜香）", "albumId": "al4", "duration": 250, "playCount": 9, "played": "2026-11-12T00:00:00Z", "starred": True},
        ]

    async def starred_songs(self):
        return list(self._starred)

    async def artist_songs(self, name: str):
        return [
            {"id": f"ar_{name}_1", "title": f"{name}の歌1", "artist": name, "albumId": f"al_{name}", "duration": 220, "playCount": 2},
            {"id": f"ar_{name}_2", "title": f"{name}の歌2", "artist": name, "albumId": f"al_{name}", "duration": 230, "playCount": 0},
        ]

    async def random_songs(self, n: int = 80):
        return [
            {"id": f"rnd{i}", "title": f"曲库随机{i}", "artist": f"歌手{i}", "albumId": f"alr{i}", "duration": 200, "playCount": 0}
            for i in range(12)
        ]

    async def song(self, sid: str):
        return None


class FakeOnlineClient:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def browse(self, kind: str, params: dict):
        self.calls.append((kind, dict(params)))
        if kind == "ytm-related":
            return {
                "tracks": [
                    {"id": "online:youtube:rel1", "title": "浴槽とネオンテトラ", "artist": "REISAI", "duration": 215, "provider": "youtube"},
                    {"id": "online:youtube:rel2", "title": "食虫植物 (Cover)", "artist": "ダズビー", "duration": 205, "provider": "youtube"},
                ],
                "artists": [{"id": "ytm:UCsim1", "name": "春猿火", "title": "春猿火"}],
            }
        if kind == "ytm-artist-top":
            return {
                "tracks": [
                    {"id": "online:youtube:exp1", "title": "逆転", "artist": "春猿火", "duration": 210, "provider": "youtube"},
                ],
            }
        if kind == "heart":
            return {
                "tracks": [
                    {"id": "online:netease:h1", "title": "星屑の夜", "artist": "茶太", "duration": 245, "provider": "netease"},
                ],
            }
        if kind == "fm":
            return {
                "tracks": [
                    {"id": "online:netease:fm1", "title": "歳月-雲流れ-", "artist": "鹿乃", "duration": 230, "provider": "netease"},
                    {"id": "online:netease:fm2", "title": "夏夜のマジック", "artist": "Indigo la End", "duration": 240, "provider": "netease"},
                ],
            }
        if kind == "daily":
            return {"tracks": [{"id": "online:netease:d1", "title": "日推1", "artist": "Aimer", "duration": 250, "provider": "netease"}]}
        if kind in ("ytm-radio", "ytm-mix", "ytm-home"):
            return {
                "tracks": [
                    {"id": f"online:youtube:{kind}_1", "title": f"{kind}曲1", "artist": "花譜", "duration": 220, "provider": "youtube"},
                    {"id": f"online:youtube:{kind}_2", "title": f"{kind}曲2", "artist": "明透", "duration": 218, "provider": "youtube"},
                ],
            }
        return {"tracks": []}

    async def search(self, q: str, *, kind: str = "song", sources: str = "all", offset: int = 0):
        self.calls.append(("search", {"q": q, "kind": kind}))
        return {
            "tracks": [
                {"id": "online:youtube:ps1", "title": "雨夜の旋律", "artist": "やなぎなぎ", "duration": 260, "provider": "youtube"},
            ],
        }


def test_build_stations_clusters_kamitsubaki_and_promotes_night():
    taste = {
        "top_artists": [
            {"artist": "ヰ世界情緒", "minutes": 300},
            {"artist": "花譜", "minutes": 200},
            {"artist": "理芽", "minutes": 180},
            {"artist": "結束バンド", "minutes": 90},
            {"artist": "椎名真昼（CV.石見舞菜香）", "minutes": 80},
        ],
    }
    starred = [
        {"id": "s1", "artist": "ヰ世界情緒", "albumId": "al1"},
        {"id": "s2", "artist": "花譜", "albumId": "al2"},
        {"id": "s3", "artist": "結束バンド", "albumId": "al3"},
        {"id": "s4", "artist": "椎名真昼（CV.石見舞菜香）", "albumId": "al4"},
    ]
    tz = ZoneInfo("Asia/Tokyo")
    day_stations = music_radio.build_stations(taste, None, starred, [], datetime(2026, 11, 27, 14, 0, tzinfo=tz))
    ids_day = [s["id"] for s in day_stations]
    assert ids_day[0] == "personal"
    core = next(s for s in day_stations if s["id"] == "core")
    assert core["title"] == "神椿与翻唱巡航"
    assert len(core["covers"]) == 4

    night_stations = music_radio.build_stations(taste, None, starred, [], datetime(2026, 11, 27, 23, 30, tzinfo=tz))
    assert night_stations[0]["id"] == "personal"
    assert night_stations[1]["id"] == "night"


def test_interleave_diverse_separates_same_artist_and_same_title():
    songs = [
        {"id": "1", "title": "食虫植物", "artist": "理芽", "score": 5.0},
        {"id": "2", "title": "食虫植物 (Cover)", "artist": "ダズビー", "score": 4.9},
        {"id": "3", "title": "狂えない", "artist": "理芽", "score": 4.8},
        {"id": "4", "title": "シリウスの心臓", "artist": "ヰ世界情緒", "score": 4.7},
        {"id": "5", "title": "過去を喰らう", "artist": "花譜", "score": 4.6},
        {"id": "6", "title": "青春コンプレックス", "artist": "結束バンド", "score": 4.5},
        {"id": "7", "title": "星屑の夜", "artist": "茶太", "score": 4.4},
    ]
    out = music_recs.interleave_diverse(songs, min_artist_gap=3, min_title_gap=4)
    # 两首《食虫植物》不会紧挨着，两位理芽也不会紧挨着
    idx_r1 = [s["id"] for s in out].index("1")
    idx_r2 = [s["id"] for s in out].index("3")
    idx_cov = [s["id"] for s in out].index("2")
    assert abs(idx_r2 - idx_r1) >= 3
    assert abs(idx_cov - idx_r1) >= 4


@pytest.mark.asyncio
async def test_next_batch_uses_related_heart_fm_and_respects_session_skip():
    music_recs._CACHE.clear()
    lib = FakeLibraryClient()
    online = FakeOnlineClient()
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 11, 27, 20, 0, tzinfo=tz)
    taste = {"top_artists": [{"artist": "理芽", "minutes": 100}, {"artist": "ヰ世界情緒", "minutes": 90}]}
    stations = music_radio.build_stations(taste, None, await lib.starred_songs(), [], now_dt)

    res = await music_radio.next_batch(
        lib,
        station_id="mix",            # 箱庭自己挑的那套（私人电台 2026-12-06 起改由 YTM 原生电台供歌）
        stations=stations,
        taste=taste,
        library=None,
        plays=[],
        recent=[{"song_id": "s2", "title": "食虫植物", "artist": "理芽", "outcome": "finished"}],
        avoid=set(),
        heard=set(),
        avoided=[],
        local_now=now_dt,
        style="balanced",
        online=online,
        now_playing={"id": "online:youtube:seed1", "title": "食虫植物", "artist": "理芽"},
        session_skipped=[{"id": "online:youtube:rel1", "title": "浴槽とネオンテトラ", "artist": "REISAI"}],
        count=12,
        bypass_cache=True,
        rng=random.Random(42),
    )
    called_kinds = {k for k, _ in online.calls}
    assert {"ytm-related", "ytm-artist-top", "heart", "fm"} <= called_kinds
    # 确认网易云 fm 传了 batches=4
    fm_calls = [p for k, p in online.calls if k == "fm"]
    assert any(p.get("batches") == "4" for p in fm_calls)
    # 确认被本会话跳过的歌曲不会再出现在结果里
    ids = {s["id"] for s in res["songs"]}
    assert "online:youtube:rel1" not in ids
    assert res["songs"] and all(s.get("reasonTag") for s in res["songs"])
    # 网易云心动/漫游以及相似歌手扩圈都能进入结果
    assert ids & {"online:netease:h1", "online:netease:fm1", "online:netease:fm2", "online:youtube:exp1"}


def test_rule_tune_fallback_parses_night_prompt():
    spec = music_radio._rule_tune("今晚想听安静的雨夜日系女声翻唱，多来点新歌")
    assert spec["style"] == "explore"
    assert spec["ne_submode"] == "NIGHT_EMO"
    assert spec["queries"] == ["今晚想听安静的雨夜日系女声翻唱，多来点新歌"]


@pytest.mark.asyncio(loop_scope="session")
async def test_radio_http_endpoints_and_dislike_avoid(client, pool):
    from test_music import PASSWORD
    from hakoniwa import music_foryou

    music_recs._CACHE.clear()
    music_foryou._FRESH.clear()
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)

    st = client.get("/api/music/radio/stations").json()
    assert st["configured"] is True
    assert any(s["id"] == "personal" for s in st["stations"])
    assert any(s["kind"] == "theme" for s in st["stations"])

    nxt = client.post("/api/music/radio/next", json={"station": "personal", "count": 6}, headers=client.h).json()
    assert nxt["station"]["id"] == "personal"
    assert len(nxt["songs"]) > 0
    first = nxt["songs"][0]

    # 点不喜欢：写入 music_avoid 并返回不含该曲的新一批曲目
    fb = client.post("/api/music/radio/feedback", json={
        "action": "dislike",
        "station": "personal",
        "song": {"id": first["id"], "title": first["title"], "artist": first.get("artist", "")},
    }, headers=client.h).json()
    assert fb["ok"] is True
    assert first["id"] not in {s["id"] for s in fb["songs"]}
    async with pool.acquire() as conn:
        avoided_ids = [r["song_id"] for r in await conn.fetch("SELECT song_id FROM music_avoid")]
    assert first["id"] in avoided_ids

    # fast 今日精选秒出 + 新发现 refresh=1 穿透缓存（这两张表和设置由测试夹具在每则测试前清掉）
    daily = client.post("/api/music/foryou/daily", json={"fast": True}, headers=client.h).json()["daily"]
    assert daily and len(daily["songs"]) > 0
    f1 = client.get("/api/music/foryou").json()["fresh"]["songs"]
    f2 = client.get("/api/music/foryou?refresh=1").json()["fresh"]["songs"]
    assert isinstance(f1, list) and isinstance(f2, list)


def test_mix_novel_and_familiar_keeps_novel_share_in_top_batch():
    ranked = [
        {"id": f"f{i}", "title": f"熟歌{i}", "artist": f"熟歌手{i}", "novel": False, "score": 3.0 - i * 0.05}
        for i in range(15)
    ] + [
        {"id": f"n{i}", "title": f"新歌{i}", "artist": f"新歌手{i}", "novel": True, "score": 1.5 - i * 0.05}
        for i in range(15)
    ]
    mixed = music_radio._mix_novel_and_familiar(ranked, 10, 0.4)
    assert len(mixed) == 10
    novel_cnt = sum(1 for s in mixed if s["novel"])
    assert novel_cnt == 4
    assert mixed[0]["novel"] is False  # balanced 模式下首曲先给熟歌抓耳，新歌均匀穿插在后面


@pytest.mark.asyncio
async def test_next_batch_dedups_same_song_different_ids_via_exclude_songs():
    class DupLib(FakeLibraryClient):
        async def starred_songs(self):
            return [
                {"id": "dup_a", "title": "プレイス・オブ・ピリオド", "artist": "諫山実生", "duration": 220, "playCount": 5},
                {"id": "dup_b", "title": "プレイス・オブ・ピリオド (Album Ver.)", "artist": "諫山実生", "duration": 225, "playCount": 1},
                {"id": "fresh_c", "title": "全く別の曲", "artist": "花譜", "duration": 210, "playCount": 0},
            ]

        async def artist_songs(self, name: str):
            return await self.starred_songs()

        async def random_songs(self, n: int = 80):
            return await self.starred_songs()

    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 11, 28, 3, 0, tzinfo=tz)
    taste = {"top_artists": [{"artist": "諫山実生", "minutes": 60}]}
    lib = DupLib()
    stations = music_radio.build_stations(taste, None, await lib.starred_songs(), [], now_dt)
    res = await music_radio.next_batch(
        lib,
        station_id="mix",            # 箱庭自己挑的那套（私人电台 2026-12-06 起改由 YTM 原生电台供歌）
        stations=stations,
        taste=taste,
        library=None,
        plays=[],
        recent=[],
        avoid={"dup_a"},
        heard=set(),
        avoided=[],
        local_now=now_dt,
        style="balanced",
        exclude_songs=[{"id": "dup_a", "title": "プレイス・オブ・ピリオド", "artist": "諫山実生"}],
        count=5,
        rng=random.Random(1),
    )
    ids = {s["id"] for s in res["songs"]}
    assert "dup_a" not in ids
    assert "dup_b" not in ids
    assert "fresh_c" in ids


@pytest.mark.asyncio
async def test_next_batch_merges_recent_db_skips_when_client_session_skipped_empty():
    """刷新页面或换一批时客户端 session_skipped 为空，服务端仍应合并近 2 小时内刚切掉的曲目与歌手降权。"""
    music_recs._CACHE.clear()
    lib = FakeLibraryClient()
    online = FakeOnlineClient()
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 11, 27, 20, 0, tzinfo=tz)
    taste = {"top_artists": [{"artist": "理芽", "minutes": 100}, {"artist": "ヰ世界情緒", "minutes": 90}]}
    stations = music_radio.build_stations(taste, None, await lib.starred_songs(), [], now_dt)

    recent = [
        {
            "song_id": "online:youtube:rel1",
            "title": "浴槽とネオンテトラ",
            "artist": "REISAI",
            "outcome": "skipped",
            "started_at": "2026-11-27T19:50:00+09:00",
        },
        {
            "song_id": "online:youtube:exp1",
            "title": "逆転",
            "artist": "春猿火",
            "outcome": "skipped",
            "started_at": "2026-11-27T10:00:00+09:00",  # 超出 2 小时窗口，不按本会话拦截
        },
    ]
    res = await music_radio.next_batch(
        lib,
        station_id="mix",            # 箱庭自己挑的那套（私人电台 2026-12-06 起改由 YTM 原生电台供歌）
        stations=stations,
        taste=taste,
        library=None,
        plays=[],
        recent=recent,
        avoid=set(),
        heard=set(),
        avoided=[],
        local_now=now_dt,
        style="balanced",
        online=online,
        now_playing={"id": "online:youtube:seed1", "title": "食虫植物", "artist": "理芽"},
        session_skipped=[],
        count=15,
        bypass_cache=True,
        rng=random.Random(42),
    )
    ids = {s["id"] for s in res["songs"]}
    assert "online:youtube:rel1" not in ids


@pytest.mark.asyncio(loop_scope="session")
async def test_every_entry_point_logs_its_own_batch_and_plays_reported_back_match_it(client, pool):
    """电台、点了不喜欢后的重排、新发现、今日精选各记一批，写明从哪儿来；歌上带着批次号交给网页；
    网页放完一首按批次报回来，就能分开算出每个入口推得准不准。"""
    from test_music import PASSWORD
    from hakoniwa import music_foryou, music_history

    music_recs._CACHE.clear()
    music_foryou._FRESH.clear()
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)

    def tagged(songs, surface):
        assert songs and all(s.get("recBatch") and s.get("recSurface") == surface for s in songs), surface
        return {s["recBatch"] for s in songs}

    nxt = client.post("/api/music/radio/next", json={"station": "radar", "count": 6}, headers=client.h).json()
    radio_batches = tagged(nxt["songs"], "radio")
    fb = client.post("/api/music/radio/feedback", json={"action": "dislike", "station": "radar",
                                                        "song": {"id": nxt["songs"][0]["id"], "title": nxt["songs"][0]["title"]}}, headers=client.h).json()
    feedback_batches = tagged(fb["songs"], "radio_feedback")
    daily = client.post("/api/music/foryou/daily", json={"fast": True}, headers=client.h).json()["daily"]
    daily_batches = tagged(daily["songs"], "foryou_daily")
    fresh = client.get("/api/music/foryou?refresh=1", headers=client.h).json()["fresh"]["songs"]
    fresh_batches = tagged(fresh, "foryou_fresh")
    assert client.get("/api/music/foryou", headers=client.h).json()["fresh"]["songs"] == fresh      # 缓存的那一份原样再给一次，不另记一批
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT batch, surface, station, slot FROM music_rec_picks ORDER BY id")
        n_picks = len(rows)
    by_surface = {}
    for r in rows:
        by_surface.setdefault(r["surface"], set()).add(r["batch"])
    assert by_surface == {"radio": radio_batches, "radio_feedback": feedback_batches, "foryou_daily": daily_batches, "foryou_fresh": fresh_batches}
    assert {r["station"] for r in rows if r["surface"] == "radio"} == {"radar"}
    assert {r["station"] for r in rows if r["surface"] == "radio_feedback"} == {"radar"}
    assert {r["station"] for r in rows if r["surface"].startswith("foryou")} == {""}
    async with pool.acquire() as conn:
        assert (await conn.fetchval("SELECT count(*) FROM music_rec_picks")) == n_picks

    # 网页放完了今日精选的前两首（一听完一切掉），按歌上的批次报回来
    for song, listened in ((daily["songs"][0], 200), (daily["songs"][1], 8)):
        body = {"play_id": str(uuid.uuid4()), "song": {"id": song["id"], "title": song["title"], "duration": 200},
                "listened": listened, "position": listened, "duration": 200, "reason": "ended" if listened == 200 else "changed",
                "queued_by": "user", "started_by": "user", "play_source": "foryou_daily", "rec_batch": song["recBatch"]}
        assert client.post("/api/music/plays", json=body, headers=client.h).status_code == 200
    async with pool.acquire() as conn:
        owner = await conn.fetchval("SELECT owner FROM music_rec_picks ORDER BY id LIMIT 1")
        got = await music_recs.surface_stats(conn, owner)
        stored = [tuple(r) for r in await conn.fetch("SELECT play_source, rec_batch FROM music_plays WHERE rec_batch <> '' ORDER BY id")]
    assert got["foryou_daily"]["picked"] == len(daily["songs"]) and got["foryou_daily"]["played"] == 2
    assert got["foryou_daily"]["finished"] == 1 and got["foryou_daily"]["skipped"] == 1
    assert got["radio"]["played"] == 0 and got["radio"]["picked"] == len(nxt["songs"])       # 推了还没放：不当作不爱听
    assert stored == [("foryou_daily", daily["songs"][0]["recBatch"]), ("foryou_daily", daily["songs"][1]["recBatch"])]
    async with pool.acquire() as conn:
        s = await music_history.summary(conn, owner, ZoneInfo("Asia/Tokyo"))
    assert [o for o in s["by_origin"] if o["play_source"] == "foryou_daily"][0]["skip_rate"] == 0.5


class FakeYtmRadio:
    """YTM 原生电台：为你混合、按歌起电台，各给一页。"""
    def __init__(self, pages=None, fail=False):
        self.calls: list[tuple[str, dict]] = []
        self.pages = pages or {}
        self.fail = fail

    async def browse(self, kind: str, params: dict):
        self.calls.append((kind, dict(params)))
        if self.fail:
            raise RuntimeError("ytm 没登录")
        key = params.get("id") or params.get("q") or kind
        return {"tracks": [{"id": f"online:youtube:{v}", "title": t, "artist": a, "duration": 86400 if v.startswith("live") else 200, "provider": "youtube"}
                           for v, t, a in self.pages.get(key, [])]}


def _yt(v, t, a="花譜"):
    return (v, t, a)


@pytest.mark.asyncio
async def test_personal_radio_is_native_ytm_and_continues_from_the_last_youtube_song():
    """私人电台 = YTM 自己的电台：开播用「为你混合」，续流从队列里最后一首 YouTube 的歌接着起电台；
    已在队列里、点过不喜欢、同一首换了编号的都不再放。YTM 一页不够就再往下接。"""
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 12, 6, 20, 0, tzinfo=tz)
    stations = music_radio.build_stations({}, None, [], [], now_dt)
    assert [s["id"] for s in stations][:2] == ["personal", "mix"]
    ytm = FakeYtmRadio({
        "ytm-mix": [_yt("live0000001", "🎵24H 音樂時光機 Playlist"), _yt("m0000000001", "一"), _yt("m0000000002", "二")],
        "q0000000009": [_yt("q0000000009", "已在队列"), _yt("bad00000001", "不喜欢的"), _yt("r0000000001", "三"), _yt("r0000000002", "一", "花譜")],
        "r0000000002": [_yt("r0000000003", "四")],
    })
    base = dict(stations=stations, taste={}, library=None, plays=[], recent=[], heard=set(), avoided=[],
                local_now=now_dt, online=ytm, count=3)
    start = await music_radio.next_batch(FakeLibraryClient(), station_id="personal", avoid=set(), **base)
    assert ytm.calls[0] == ("ytm-mix", {})
    assert start["station"]["id"] == "personal" and [s["id"] for s in start["songs"]] == ["online:youtube:m0000000001", "online:youtube:m0000000002"]
    assert all(s["radioStation"] == "personal" and s["radioTag"] == "YouTube Music" for s in start["songs"])

    ytm.calls.clear()
    queue = ["online:youtube:m0000000001", "s1", "online:youtube:q0000000009", "s2"]
    more = await music_radio.next_batch(FakeLibraryClient(), station_id="personal", avoid=set(queue) | {"online:youtube:bad00000001"},
                                        exclude_songs=[{"title": "一", "artist": "花譜"}], queue_ids=queue, **base)
    assert ytm.calls == [("ytm-radio", {"id": "q0000000009", "mix": "1"}), ("ytm-radio", {"id": "r0000000002", "mix": "1"}),
                         ("ytm-radio", {"id": "r0000000003", "mix": "1"})]
    assert [s["id"] for s in more["songs"]] == ["online:youtube:r0000000001", "online:youtube:r0000000003"]


@pytest.mark.asyncio
async def test_song_radio_from_a_library_song_asks_ytm_by_name():
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 12, 6, 20, 0, tzinfo=tz)
    stations = music_radio.build_stations({}, None, [], [], now_dt)
    seed = {"id": "s1", "title": "シリウスの心臓", "artist": "ヰ世界情緒"}
    ytm = FakeYtmRadio({"シリウスの心臓 ヰ世界情緒": [_yt("y0000000001", "シリウスの心臓", "ヰ世界情緒"), _yt("y0000000002", "メロウ")]})
    res = await music_radio.next_batch(FakeLibraryClient(), station_id="song:s1", stations=stations, taste={}, library=None, plays=[], recent=[],
                                       avoid={"s1"}, heard=set(), avoided=[], local_now=now_dt, online=ytm, seed_song=seed,
                                       exclude_songs=[seed], queue_ids=["s1"], count=1)
    assert ytm.calls == [("ytm-radio", {"q": "シリウスの心臓 ヰ世界情緒"})]
    assert [s["id"] for s in res["songs"]] == ["online:youtube:y0000000002"]       # 同一首换了编号的不再放
    assert res["station"]["id"] == "song:s1"


@pytest.mark.asyncio
async def test_personal_radio_keeps_playing_from_hakoniwa_when_ytm_is_unavailable():
    music_recs._CACHE.clear()
    lib = FakeLibraryClient()
    tz = ZoneInfo("Asia/Tokyo")
    now_dt = datetime(2026, 12, 6, 20, 0, tzinfo=tz)
    taste = {"top_artists": [{"artist": "理芽", "minutes": 100}]}
    stations = music_radio.build_stations(taste, None, await lib.starred_songs(), [], now_dt)
    res = await music_radio.next_batch(lib, station_id="personal", stations=stations, taste=taste, library=None, plays=[], recent=[],
                                       avoid=set(), heard=set(), avoided=[], local_now=now_dt, online=FakeYtmRadio(fail=True),
                                       count=6, rng=random.Random(1))
    assert res["songs"] and res["station"]["id"] == "personal"
    assert res["source"] == "hakoniwa" and res["fallback"] == "RuntimeError"
    assert res["station"]["tag"] == "箱庭混合"
    assert all(s["radioStation"] == "personal" and s["radioTag"] == "箱庭混合" for s in res["songs"])


@pytest.mark.asyncio
async def test_legacy_auto_and_skipped_anchors_never_switch_to_personal_or_seed_the_rejection():
    now_dt = datetime.now(ZoneInfo("Asia/Tokyo"))
    ytm = FakeYtmRadio({"good": [_yt("alias", "斥けた曲"), _yt("ok", "別の歌")]})
    bad = {"id": "online:youtube:bad", "title": "斥けた曲", "artist": "花譜"}
    result = await music_radio.next_batch(
        FakeLibraryClient(), station_id="auto", stations=music_radio.build_stations({}, None, [], [], now_dt),
        taste={}, library=None, plays=[], recent=[], heard=set(), avoided=[bad], avoid={bad["id"]},
        seed_song=bad, queue_ids=["online:youtube:good", bad["id"]], online=ytm, count=1, local_now=now_dt)
    assert ytm.calls == [("ytm-radio", {"id": "good"})]
    assert result["station"]["id"] == "auto"
    assert [s["id"] for s in result["songs"]] == ["online:youtube:ok"]
    assert "radioStation" not in result["songs"][0]


@pytest.mark.asyncio(loop_scope="session")
async def test_feedback_ignores_exclude_as_seed_and_honors_recent_and_queue_aliases(client, pool, monkeypatch):
    from hakoniwa import music_http, music_online
    from test_music import PASSWORD

    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    ytm = FakeYtmRadio({"prev": [_yt("repeat", "剛才"), _yt("alias", "待播"), _yt("fine", "別の歌")]})
    async def close():
        pass
    ytm.aclose = close
    monkeypatch.setattr(music_online.OnlineClient, "from_settings", classmethod(lambda cls, *a, **k: ytm))
    real_load = music_http._load_radio_env

    async def with_recent(owner, conf):
        env = await real_load(owner, conf)
        env[0]["recent_ids"].add("online:youtube:repeat")
        return env

    monkeypatch.setattr(music_http, "_load_radio_env", with_recent)
    bad = {"id": "online:youtube:bad", "title": "不要", "artist": "花譜"}
    fb = client.post("/api/music/radio/feedback", json={
        "action": "skip", "station": "personal", "song": bad, "anchor": dict(bad, id="online:youtube:bad-alias"),
        "session_liked": [{"id": "online:youtube:prev", "title": "前一首"}],
        "exclude": ["online:youtube:queued", bad["id"]],
        "exclude_songs": [{"id": "online:youtube:queued", "title": "待播", "artist": "花譜"}],
    }, headers=client.h).json()
    assert ytm.calls[0] == ("ytm-radio", {"id": "prev", "mix": "1"})
    assert [s["id"] for s in fb["songs"]] == ["online:youtube:fine"]
    assert fb["source"] == "ytm_native" and "routes" not in fb["songs"][0]
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT routes, station FROM music_rec_picks WHERE batch=$1", fb["songs"][0]["recBatch"])
    assert row["routes"] == ["ytm_native"] and row["station"] == "personal"


@pytest.mark.asyncio
async def test_mix_uses_different_artists_for_audio_and_observes_previous_batch(monkeypatch):
    now_dt = datetime.now(ZoneInfo("Asia/Tokyo"))
    seeds = []

    async def capture_audio(*args, seed_ids, **kwargs):
        seeds.extend(seed_ids)
        return [], {}

    monkeypatch.setattr(music_radio, "_audio_recall", capture_audio)
    previous = [{"id": f"tail{i}", "title": f"歌{i} (Cover)", "artist": "熟悉歌手"} for i in range(5)]
    recent = [dict(s, song_id=s["id"], outcome="finished", started_by="auto") for s in previous]
    recent.append({"song_id": "picked", "title": "自己点的", "artist": "另一位", "outcome": "finished", "started_by": "user"})
    ranked = [
        {"id": "same", "title": "同一歌手", "artist": "熟悉歌手", "novel": True, "score": 2.35},
        {"id": "cover", "title": "翻唱 (Cover)", "artist": "新面孔", "novel": True, "score": 2.2},
        {"id": "similar", "title": "同频新曲", "artist": "未听过的人", "novel": True,
         "score": 2.0, "new_artist": True, "_audio_sim": 0.96, "routes": ["lib_audio_sim"]},
    ]

    async def candidates(*args, **kwargs):
        return [dict(s) for s in ranked]

    monkeypatch.setattr(music_recs, "build", candidates)

    async def run(station, count):
        return await music_radio.next_batch(
            FakeLibraryClient(), station_id=station, stations=music_radio.build_stations({}, None, [], [], now_dt),
            taste={}, library=None, plays=[], recent=recent, heard=set(), avoided=[], avoid={s["id"] for s in previous},
            exclude_songs=previous, local_now=now_dt, style="explore", count=count)
    result = await run("mix", 1)
    assert result["songs"][0]["id"] == "similar"
    assert "picked" in seeds and sum(s.startswith("tail") for s in seeds) == 1
    assert (await run("comfort", 1))["songs"][0]["id"] == "same"
    assert {s["id"] for s in (await run("mix", 4))["songs"]} == {"same", "cover", "similar"}
