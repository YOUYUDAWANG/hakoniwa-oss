"""听歌历史和口味摘要（2026-11-10，方案「虹夏音乐与选项」第 1 步）。"""

from __future__ import annotations

import shutil
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import music_history as mh
from hakoniwa.auth import create_key

from test_music import PASSWORD, client  # noqa: F401  假网关 + 本人登录的测试客户端

TOKYO = ZoneInfo("Asia/Tokyo")


def test_classify_finished_skipped_partial():
    assert mh.classify(200, 140, 140, "ended") == "partial"
    assert mh.classify(200, 195, 200, "ended") == "finished"
    assert mh.classify(200, 150, 192, "changed") == "finished"        # 离结尾 10 秒以内换歌也算听完
    assert mh.classify(200, 5, 195, "changed") == "skipped"           # 拖到结尾再换：实际只听了 5 秒
    assert mh.classify(200, 20, 20, "changed") == "skipped"           # 不到 30 秒
    assert mh.classify(600, 240, 240, "changed") == "skipped"         # 过了 30 秒但不到一半
    assert mh.classify(200, 120, 120, "changed") == "partial"         # 听了一多半没到结尾：只记时长
    assert mh.classify(200, 10, 10, "closed") == "partial"            # 关页面不算切掉
    assert mh.classify(200, 10, 110, "changed", resumed=True) == "partial"   # 从中间接着放的不算切掉
    assert mh.classify(25, 25, 25, "ended") == "finished"             # 很短的歌放完算听完
    assert mh.classify(0, 12, 12, "changed") == "skipped" and mh.classify(0, 90, 90, "ended") == "finished"   # 不知道全长


def play(song="so1", **kw):
    body = {"play_id": str(uuid.uuid4()), "song": {"id": song, "title": "青春コンプレックス", "artist": "結束バンド", "album": "結束バンド",
                                                    "albumId": "al1", "duration": 204},
            "listened": 200, "position": 204, "duration": 204, "reason": "ended", "resumed": False,
            "queued_by": "user", "started_by": "user", "started_ms": datetime.now(timezone.utc).timestamp() * 1000 - 204000}
    return body | kw


@pytest.mark.asyncio(loop_scope="session")
async def test_plays_are_recorded_once_and_judged_by_the_server(client, pool):
    first = play()
    r = client.post("/api/music/plays", json=first, headers=client.h)
    assert r.status_code == 200 and r.json() == {"ok": True, "recorded": True, "outcome": "finished"}
    assert client.post("/api/music/plays", json=first, headers=client.h).json()["recorded"] is False          # 重发不重记
    cut = play("so2", listened=12, position=12, reason="changed", queued_by="nijika", started_by="auto", outcome="finished")
    assert client.post("/api/music/plays", json=cut, headers=client.h).json()["outcome"] == "skipped"          # 浏览器说了不算
    rows = client.get("/api/music/plays").json()["plays"]
    assert [(p["song_id"], p["outcome"], p["queued_by"], p["started_by"]) for p in rows] == [
        ("so2", "skipped", "nijika", "auto"), ("so1", "finished", "user", "user")]
    assert rows[1]["title"] == "青春コンプレックス" and rows[1]["listened"] == 200 and rows[1]["client"] == "web"
    for bad in (play(play_id="x"), play(song={"id": "so1&u=admin"}), play(reason="whatever"), {"song": "so1"}):
        assert client.post("/api/music/plays", json=bad, headers=client.h).status_code == 400
    # 浏览器的钟离谱时不采信，数字越界时收住
    odd = play("so3", started_ms=1, listened=10 ** 9, queued_by="someone")
    assert client.post("/api/music/plays", json=odd, headers=client.h).status_code == 200
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT * FROM music_plays WHERE song_id='so3'")
    assert row["listened"] == 86400 and row["queued_by"] == "user" and row["started_at"] > datetime.now(timezone.utc) - timedelta(days=2)


@pytest.mark.asyncio(loop_scope="session")
async def test_history_is_owner_only(client, pool):
    async with pool.acquire() as c:
        writer = await create_key(c, "writer", ["read", "write", "sealed"])
    k = {"Authorization": f"Bearer {writer}"}
    assert client.post("/api/music/plays", json=play(), headers=k).status_code == 403
    assert client.get("/api/music/plays", headers=k).status_code == 403
    assert client.get("/api/music/taste", headers=k).status_code == 403


async def add(conn, artist, title, outcome, listened, at, queued_by="user", song_id=None):
    await conn.execute(
        """INSERT INTO music_plays(owner, play_id, song_id, title, artist, duration, listened, position, reason, outcome, queued_by, started_at)
           VALUES ('owner:t', $1, $2, $3, $4, 200, $5, $5, 'changed', $6, $7, $8)""",
        str(uuid.uuid4()), song_id or title, title, artist, listened, outcome, queued_by, at)


@pytest.mark.asyncio(loop_scope="session")
async def test_taste_summary_is_computed_from_plays(pool, clean):
    now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)                  # 东京 21:00
    evening, morning = now - timedelta(hours=1), now - timedelta(hours=13)    # 东京 20:00、08:00
    async with pool.acquire() as c:
        empty = await mh.summary(c, "owner:t", TOKYO, now=now)
        assert empty["since"] is None and empty["counts"]["plays"] == 0 and empty["top_artists"] == [] and empty["by_time"] == {}
        for _ in range(3):
            await add(c, "結束バンド", "星座になれたら", "finished", 200, evening)
        await add(c, "結束バンド", "あのバンド", "finished", 200, evening - timedelta(days=10))
        await add(c, "ヨルシカ", "晴る", "finished", 200, morning)
        await add(c, "ヨルシカ", "晴る", "partial", 120, morning)
        for i in range(3):
            await add(c, "某乐队", f"歌{i}", "skipped", 8, evening, song_id="sk1" if i < 2 else "sk2")
        await add(c, "ヨルシカ", "春泥棒", "skipped", 5, evening, queued_by="nijika")
        await add(c, "老歌手", "旧歌", "finished", 200, now - timedelta(days=45))    # 30 天以前的不进摘要
        s = await mh.summary(c, "owner:t", TOKYO, now=now)
        assert await mh.summary(c, "owner:other", TOKYO, now=now) == empty | {"since": None}
    assert s["since"] == "2026-09-26" and s["counts"] == {"plays": 10, "finished": 5, "skipped": 4, "partial": 1,
                                                          "started_by": {"user": 10, "nijika": 0, "auto": 0}}
    assert [(a["artist"], a["minutes"]) for a in s["top_artists"]] == [("結束バンド", 13), ("ヨルシカ", 5)]   # 只听了几秒的歌手不算常听
    assert s["on_repeat"] == [{"song_id": "星座になれたら", "title": "星座になれたら", "artist": "結束バンド", "finished": 3}]
    assert s["often_skipped"]["artists"] == [{"artist": "某乐队", "skipped": 3, "plays": 3}]
    assert s["often_skipped"]["songs"] == [{"song_id": "sk1", "title": "歌0", "artist": "某乐队", "skipped": 2}]
    assert s["by_time"] == {"早上": ["ヨルシカ"], "晚上": ["結束バンド"]}                                    # 切掉的不算这个时段爱听
    assert s["nijika_picks"] == {"plays": 1, "finished": 0, "skipped": 1}
    assert "箱庭网页" in s["coverage"]


@pytest.mark.asyncio(loop_scope="session")
async def test_taste_endpoint_adds_library_counts_when_connected(client):
    t = client.get("/api/music/taste").json()
    assert t["library"] is None and t["counts"]["plays"] == 0                 # 没连曲库：只有箱庭自己的记录
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    client.post("/api/music/plays", json=play(), headers=client.h)
    t = client.get("/api/music/taste").json()
    assert t["counts"]["finished"] == 1 and t["library"]["recent_albums"][0] == {"name": "結束バンド", "artist": "結束バンド"}
    assert "path" not in str(t) and PASSWORD not in str(t)


def test_library_signal_sums_play_counts_by_artist():
    sig = mh.library_signal([{"name": "A", "artist": "X", "playCount": 5}, {"name": "B", "artist": "X", "playCount": 2},
                             {"name": "C", "artist": "Y", "playCount": 3}, {"name": "D", "artist": "Z", "playCount": 0}], [])
    assert sig["frequent_artists"] == [{"artist": "X", "plays": 7}, {"artist": "Y", "plays": 3}]


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_engine_reports_each_play():
    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_engine.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "play history reports passed" in r.stdout, r.stdout + r.stderr


def test_footprints_merge_hakoniwa_plays_with_other_devices(tmp_path):
    """听歌足迹（2026-11-12）：箱庭自己的播放记录和曲库里所有设备的播放明细并成一条时间线。
    曲库那边也有箱庭自己报上去的：同一首歌、时间挨着的不重复列；别的设备的只有哪首、什么时候。"""
    import sqlite3
    from datetime import datetime, timezone

    from hakoniwa import music_history as mh

    db_path = tmp_path / "navidrome.db"
    db = sqlite3.connect(db_path)
    db.executescript("""CREATE TABLE user (id TEXT PRIMARY KEY, user_name TEXT);
        CREATE TABLE media_file (id TEXT PRIMARY KEY, title TEXT, artist TEXT, album TEXT, album_id TEXT, duration REAL);
        CREATE TABLE scrobbles (media_file_id TEXT, user_id TEXT, submission_time INTEGER);
        INSERT INTO user VALUES ('u1', 'demo_user'), ('u2', 'someone');
        INSERT INTO media_file VALUES ('so1', '在箱庭放的', '甲', '专辑一', 'al1', 200), ('so2', '手机上放的', '乙', '专辑二', 'al2', 180);""")
    ts = lambda s: int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())
    db.executemany("INSERT INTO scrobbles VALUES (?, ?, ?)", [
        ("so1", "u1", ts("2026-11-12T09:01:40")),      # 箱庭 09:00 开始放的那次，曲库记在放了一半的时候：同一次，不重复列
        ("so2", "u1", ts("2026-11-12T08:00:00")),      # 手机上放的
        ("so1", "u1", ts("2026-11-11T22:00:00")),      # 同一首歌，但是前一天晚上在别的设备放的：要列
        ("so2", "u2", ts("2026-11-12T08:30:00")),      # 别人的：不算
    ])
    db.commit()
    db.close()
    others = mh.other_device_plays(str(db_path), "demo_user")
    assert [(o["song_id"], o["title"]) for o in others] == [("so1", "在箱庭放的"), ("so2", "手机上放的"), ("so1", "在箱庭放的")]
    # 只取某个时间之后的：两处记录要看同一段时间，不然更早那段里箱庭自己放的会被当成别的设备的（线上实测踩到）
    recent_only = mh.other_device_plays(str(db_path), "demo_user", since=datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc))
    assert [o["song_id"] for o in recent_only] == ["so1", "so2"]
    assert mh.other_device_plays(str(db_path), "nobody") is None and mh.other_device_plays("", "demo_user") is None
    assert mh.other_device_plays(str(tmp_path / "missing.db"), "demo_user") is None
    here = [{"song_id": "so1", "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1", "duration": 200.0, "outcome": "finished", "queued_by": "nijika",
             "started_at": "2026-11-12T09:00:00+00:00", "ended_at": "2026-11-12T09:03:20+00:00"}]
    line = mh.merge_footprints(here, others)
    assert [(e["id"], e["where"], e["at"][:16]) for e in line] == [("so1", "here", "2026-11-12T09:00"), ("so2", "other", "2026-11-12T08:00"), ("so1", "other", "2026-11-11T22:00")]
    assert line[0]["outcome"] == "finished" and line[0]["queued_by"] == "nijika" and line[1]["albumId"] == "al2" and line[1]["outcome"] == ""
    assert [e["where"] for e in mh.merge_footprints(here, None)] == ["here"]                # 读不到曲库：只有箱庭的
    # 别的设备上听了什么的摘要（给虹夏挑歌用）：扣掉箱庭自己的；只有常听谁、反复听哪首、什么时段，没有切歌
    from zoneinfo import ZoneInfo
    many = others + [{"song_id": "so2", "at": float(ts("2026-11-10T23:00:00") + i * 3600), "title": "手机上放的", "artist": "乙", "album": "专辑二", "album_id": "al2", "duration": 180.0} for i in range(3)]
    es = mh.elsewhere_summary(here, many, ZoneInfo("Asia/Tokyo"))
    assert es["plays"] == 5 and es["top_artists"] == [{"artist": "乙", "plays": 4}, {"artist": "甲", "plays": 1}]
    assert es["often"] == [{"song_id": "so2", "title": "手机上放的", "artist": "乙", "plays": 4}]
    assert es["songs"][0] | {"played": ""} == {"id": "so2", "title": "手机上放的", "artist": "乙", "album": "专辑二", "albumId": "al2", "coverArt": "al-al2", "duration": 180.0, "playCount": 4, "played": ""}
    assert "早上" in es["by_time"] and mh.elsewhere_summary(here, None, ZoneInfo("Asia/Tokyo")) is None
    # 跨设备去重窗口缩小为 ±90s，单曲循环（如 4 分钟后再听一遍）不会被误吞
    repeat_other = [{"song_id": "so1", "at": float(ts("2026-11-12T09:07:30")), "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1", "duration": 200.0}]
    merged_repeat = mh.merge_footprints(here, repeat_other)
    assert len(merged_repeat) == 2 and mh.FOOTPRINT_DEDUP_SECONDS == 90
    # 回归（ref 第 6 项 + #12-一.2）：网页 2 秒切掉（skipped）、2 秒关页面（reason='closed' -> partial）
    # 与断点续播 2 秒换歌（resumed=True -> partial）均未达网页 scrobble 阈值，绝不得抹掉手机端完整播放记录
    web_skip = [
        {"song_id": "so1", "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1", "duration": 200.0, "listened": 2.0, "outcome": "skipped", "queued_by": "user",
         "started_at": "2026-11-12T10:00:00+00:00", "ended_at": "2026-11-12T10:00:02+00:00"},
        {"song_id": "so1", "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1", "duration": 200.0, "listened": 2.0, "outcome": "partial", "queued_by": "user",
         "started_at": "2026-11-12T10:00:10+00:00", "ended_at": "2026-11-12T10:00:12+00:00"},
        {"song_id": "so2", "title": "手机上放的", "artist": "乙", "album": "专辑二", "album_id": "al2", "duration": 180.0, "listened": 3.0, "outcome": "partial", "queued_by": "user",
         "started_at": "2026-11-12T10:00:20+00:00", "ended_at": "2026-11-12T10:00:23+00:00"},
    ]
    phone_play = [
        {"song_id": "so1", "at": float(ts("2026-11-12T10:00:30")), "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1", "duration": 200.0},
        {"song_id": "so2", "at": float(ts("2026-11-12T10:00:40")), "title": "手机上放的", "artist": "乙", "album": "专辑二", "album_id": "al2", "duration": 180.0},
    ]
    merged_skip = mh.merge_footprints(web_skip, phone_play)
    assert [(e["id"], e["where"]) for e in merged_skip if e["where"] == "other"] == [("so2", "other"), ("so1", "other")]
    # 而真正听了超过一半（120s > min(200/2, 240)）触发了网页 scrobble 的 partial 记录，照常与曲库去重不列两遍
    web_scrobbled_partial = [{
        "song_id": "so1", "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1",
        "duration": 200.0, "listened": 120.0, "outcome": "partial", "queued_by": "user",
        "started_at": "2026-11-12T11:00:00+00:00", "ended_at": "2026-11-12T11:02:00+00:00",
    }]
    same_scrobble = [{"song_id": "so1", "at": float(ts("2026-11-12T11:01:45")), "title": "在箱庭放的", "artist": "甲", "album": "专辑一", "album_id": "al1", "duration": 200.0}]
    assert [e["where"] for e in mh.merge_footprints(web_scrobbled_partial, same_scrobble)] == ["here"]
    # 合唱拆分与 music_recs 对齐，music_sessions 活跃超时常量统一
    assert [disp for _, disp in mh._split_artists("花譜、理芽 feat. ヰ世界情緒")] == ["花譜", "理芽", "ヰ世界情緒"]
    from hakoniwa import music_talk
    assert music_talk.FRESH_SECONDS == mh.SESSION_ACTIVE_SECONDS == 30 and mh.CLOCK_SKEW_SECONDS == 30


# ---------- 这一次是从哪儿来的、属于哪一批推荐（迁移 208） ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_play_source_and_rec_batch_are_checked_before_they_are_stored(client, pool):
    for source in ("search", "library", "playlist", "album", "artist", "radio", "foryou_daily", "foryou_fresh", "nijika", "online", "external"):
        assert client.post("/api/music/plays", json=play(f"src-{source}", play_source=source, rec_batch="b-1"), headers=client.h).status_code == 200
    odd_cases = [{"play_source": "不知道的来处", "rec_batch": "ok-batch"}, {"play_source": 123, "rec_batch": "ok-batch"},      # 来路认不出 → 留空
                 {"play_source": "search", "rec_batch": ["不是字符串"]}, {"play_source": "search", "rec_batch": 42},            # 批次不是文字 → 留空
                 {"play_source": None, "rec_batch": None}]
    for i, odd in enumerate(odd_cases):
        assert client.post("/api/music/plays", json=play(f"odd-{i}", **odd), headers=client.h).status_code == 200
    long = play("src-long", play_source="search", rec_batch="x" * 200)
    assert client.post("/api/music/plays", json=long, headers=client.h).status_code == 200
    legacy = play("src-legacy")        # 老版本网页：这两项都没带
    assert client.post("/api/music/plays", json=legacy, headers=client.h).status_code == 200
    async with pool.acquire() as c:
        rows = {r["song_id"]: (r["play_source"], r["rec_batch"]) for r in await c.fetch("SELECT song_id, play_source, rec_batch FROM music_plays")}
    assert rows["src-search"] == ("search", "b-1") and rows["src-external"] == ("external", "b-1")
    assert rows["src-long"] == ("search", "x" * mh.REC_BATCH_MAX)
    assert rows["src-legacy"] == ("", "")
    assert [rows[f"odd-{i}"] for i in range(5)] == [("", "ok-batch"), ("", "ok-batch"), ("search", ""), ("search", ""), ("", "")]   # 认不出的留空，不报错也不乱记


@pytest.mark.asyncio(loop_scope="session")
async def test_summary_keeps_each_origin_apart_instead_of_one_blended_skip_rate(pool, clean):
    now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    at = now - timedelta(hours=1)

    async def add_from(conn, song, source, outcome, *, started_by="user", queued_by="user", batch=""):
        await conn.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, duration, listened, position, reason, outcome, queued_by, started_by, started_at, play_source, rec_batch)
               VALUES ('owner:t', $1, $2, $2, '某人', 200, $3, $3, 'changed', $4, $5, $6, $7, $8, $9)""",
            str(uuid.uuid4()), song, 200 if outcome == "finished" else 8, outcome, queued_by, started_by, at, source, batch)

    async with pool.acquire() as c:
        for i in range(4):     # 他自己搜出来点的：几乎都听完
            await add_from(c, f"search-{i}", "search", "finished")
        for i in range(4):     # 电台自动接的：一半被切掉
            await add_from(c, f"radio-{i}", "radio", "skipped" if i % 2 else "finished", started_by="auto")
        for i in range(2):     # 她推荐、他点开听的：都切了
            await add_from(c, f"rec-{i}", "foryou_daily", "skipped", queued_by="nijika")
        await add_from(c, "old-1", "", "skipped")                  # 老版本网页报的：不知道来路
        s = await mh.summary(c, "owner:t", TOKYO, now=now)
        recent = await mh.recent(c, "owner:t", 50)
        since = await mh.plays_since(c, "owner:t", now - timedelta(days=1))
    by = {(o["play_source"], o["started_by"], o["queued_by"]): o for o in s["by_origin"]}
    assert by[("search", "user", "user")] == {"play_source": "search", "started_by": "user", "queued_by": "user",
                                              "plays": 4, "finished": 4, "skipped": 0, "partial": 0, "skip_rate": 0.0}
    assert by[("radio", "auto", "user")]["skip_rate"] == 0.5 and by[("radio", "auto", "user")]["plays"] == 4
    assert by[("foryou_daily", "user", "nijika")]["skip_rate"] == 1.0 and by[("foryou_daily", "user", "nijika")]["plays"] == 2
    assert by[("", "user", "user")]["plays"] == 1                                  # 没记来路的老记录单独一层，不混进任何一种
    # 混在一起算是 11 次里切了 5 次；分开以后才看得出：他自己挑的听完率 100%，是她推荐的和电台的被切
    assert s["counts"]["plays"] == 11 and s["counts"]["skipped"] == 5
    assert sum(o["plays"] for o in s["by_origin"]) == 11
    assert s["nijika_picks"] == {"plays": 2, "finished": 0, "skipped": 2}        # 原有口径不变
    # 读出来的播放明细带得上来路和批次
    assert all("play_source" in p and "rec_batch" in p for p in recent + since)
    assert {p["play_source"] for p in recent} == {"search", "radio", "foryou_daily", ""}
