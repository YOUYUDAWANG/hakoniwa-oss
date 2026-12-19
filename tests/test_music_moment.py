"""暂时听腻了 / 还想继续听：只衰减排序，不碰红心、少放和外站。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from hakoniwa import music_moment, music_recs

from test_music import client  # noqa: F401  假网关 + 本人登录的测试客户端
from test_music_recs import LONG_AGO, lib

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


def test_cool_recovers_across_18_days_and_more_fades_in_six_hours():
    created = NOW
    assert music_moment.remaining("cool", created, NOW) == 1
    assert music_moment.remaining("cool", created, NOW + timedelta(days=9)) == pytest.approx(0.5)
    assert music_moment.remaining("cool", created, NOW + timedelta(days=18)) == 0
    assert music_moment.remaining("more", created, NOW + timedelta(hours=3)) == pytest.approx(0.5)
    assert music_moment.remaining("more", created, NOW + timedelta(hours=6)) == 0
    with pytest.raises(ValueError):
        music_moment.remaining("cool", created.replace(tzinfo=None), NOW)


def test_rank_delta_cools_only_that_song_and_more_only_nudges_the_same_artist():
    cooled = {"id": "a1", "title": "甲", "artist": "歌手甲"}
    sibling = {"id": "a2", "title": "乙", "artist": "歌手甲"}
    other = {"id": "b1", "title": "丙", "artist": "歌手乙"}
    cool = [{"song_id": "a1", "kind": "cool", "artist": "歌手甲", "remaining": 1}]
    assert music_moment.rank_delta(cooled, cool) == pytest.approx(-music_moment.COOL_PENALTY)
    assert music_moment.rank_delta(sibling, cool) == 0
    more = [{"song_id": "a1", "kind": "more", "artist": "歌手甲", "remaining": 1}]
    assert music_moment.rank_delta(cooled, more) == pytest.approx(music_moment.MORE_SONG)
    assert music_moment.rank_delta(sibling, more) == pytest.approx(music_moment.MORE_ARTIST)
    assert music_moment.rank_delta(other, more) == 0
    assert music_moment.rank_delta(cooled, [{"song_id": "a1", "kind": "cool", "artist": "歌手甲", "remaining": 0}]) == 0


@pytest.mark.asyncio
async def test_build_downranks_a_cooled_song_without_touching_love_or_dropping_it():
    sig = music_recs.signals([])
    love_before = music_recs.affinity(sig, "歌手甲")
    pool = await music_recs.build(
        [lib("a1", "甲", "歌手甲", starred=True), lib("b1", "乙", "歌手乙", starred=True)],
        {},
        sig=sig, avoid=set(), heard=set(), long_ago=LONG_AGO, now=NOW,
        moments=[{"song_id": "a1", "kind": "cool", "artist": "歌手甲", "remaining": 1}],
    )
    by_id = {s["id"]: s for s in pool}
    assert set(by_id) == {"a1", "b1"}
    assert by_id["a1"]["score"] < by_id["b1"]["score"]
    assert by_id["a1"]["starred"] is True
    assert music_recs.affinity(sig, "歌手甲") == love_before


@pytest.mark.asyncio
async def test_build_more_lifts_the_song_above_a_same_artist_sibling():
    pool = await music_recs.build(
        [lib("a1", "甲", "歌手甲"), lib("a2", "乙", "歌手甲"), lib("b1", "丙", "歌手乙")],
        {},
        sig=music_recs.signals([]), avoid=set(), heard=set(), long_ago=LONG_AGO, now=NOW,
        moments=[{"song_id": "a1", "kind": "more", "artist": "歌手甲", "remaining": 1}],
    )
    by_id = {s["id"]: s for s in pool}
    assert by_id["a1"]["score"] > by_id["a2"]["score"] > by_id["b1"]["score"]
    assert by_id["a1"].get("starred") is not True


def _body(src: str, name: str) -> str:
    start = src.index(f"async def {name}")
    rest = src[start:]
    cuts = [rest.find(mark, 1) for mark in ("\nasync def ", "\ndef ")]
    cuts = [c for c in cuts if c > 0]
    return rest[: min(cuts)] if cuts else rest


def test_moment_route_does_not_unheart_avoid_or_blacklist_and_skip_does_not_write_one():
    http = (ROOT / "hakoniwa/music_http.py").read_text(encoding="utf-8")
    setter = _body(http, "api_music_moment_set")
    for banned in ("avoid_on_platform", "avoid_set", "like_ingest", "music_avoid"):
        assert banned not in setter
    play = _body(http, "api_music_play")
    assert "music_moment" not in play
    radio = _body(http, "api_music_radio_feedback")
    assert "music_moment.set_moment" not in radio
    menu = (ROOT / "hakoniwa/static/space/music-parts.js").read_text(encoding="utf-8")
    radio_view = (ROOT / "hakoniwa/static/space/music-radio-view.js").read_text(encoding="utf-8")
    assert "暂时听腻了" in menu and "还想继续听" in menu
    assert "暂时听腻了" in radio_view and "还想继续听" in radio_view
    assert "dislikeCurrent" not in menu.split("暂时听腻了")[1][:400]


@pytest.mark.asyncio(loop_scope="session")
async def test_moment_row_replaces_itself_and_never_writes_avoid(pool, clean):
    del clean
    async with pool.acquire() as conn:
        avoid_before = await conn.fetchval("SELECT count(*) FROM music_avoid")
        await music_moment.set_moment(conn, "owner", "song-1", "cool", title="甲", artist="歌手甲", now=NOW)
        await music_moment.set_moment(conn, "owner", "song-1", "more", title="甲", artist="歌手甲", now=NOW)
        rows = await conn.fetch("SELECT kind FROM music_moment WHERE owner=$1", "owner")
        assert [r["kind"] for r in rows] == ["more"]
        assert await conn.fetchval("SELECT count(*) FROM music_avoid") == avoid_before
        live = await music_moment.active(conn, "owner", NOW + timedelta(hours=3))
        assert live[0]["remaining"] == pytest.approx(0.5)
        assert await music_moment.active(conn, "owner", NOW + timedelta(hours=6)) == []
        assert await conn.fetchval("SELECT count(*) FROM music_moment WHERE owner=$1", "owner") == 0
        await conn.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, reason, outcome, started_at)
               VALUES ('owner', 'play-skip-1', 'song-9', '丙', '歌手乙', 'changed', 'skipped', $1)""",
            NOW,
        )
        assert await conn.fetchval("SELECT count(*) FROM music_moment WHERE owner=$1", "owner") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_moment_and_avoid_clicks_leave_an_audit_trail(client, pool, clean):
    """点了暂时听腻、改成还想听、取消；以后少放、取消少放 —— 每一下都记下点的是哪首、做了什么，以后查得到。"""
    song = {"song_id": "tr1", "title": "青春コンプレックス", "artist": "結束バンド"}
    assert client.post("/api/music/moment", json=song | {"kind": "cool"}, headers=client.h).status_code == 200
    assert client.post("/api/music/moment", json=song | {"kind": "more"}, headers=client.h).status_code == 200
    assert client.post("/api/music/moment", json=song | {"kind": "off"}, headers=client.h).status_code == 200
    assert client.post("/api/music/avoid", json=song, headers=client.h).status_code == 200
    assert client.post("/api/music/avoid", json=song | {"on": False}, headers=client.h).status_code == 200
    async with pool.acquire() as conn:
        rows = await conn.fetch("""SELECT action, params, result FROM audit_log
                                   WHERE action IN ('music_moment_set', 'music_avoid_set') ORDER BY id""")
    assert [(r["action"], dict(r["params"]), dict(r["result"])) for r in rows] == [
        ("music_moment_set", {"kind": "cool"}, {"id": "tr1", "title": "青春コンプレックス", "artist": "結束バンド"}),
        ("music_moment_set", {"kind": "more"}, {"id": "tr1", "title": "青春コンプレックス", "artist": "結束バンド"}),
        ("music_moment_set", {"kind": "off"}, {"id": "tr1", "title": "青春コンプレックス", "artist": "結束バンド"}),
        ("music_avoid_set", {"on": True}, {"id": "tr1", "title": "青春コンプレックス", "artist": "結束バンド"}),
        ("music_avoid_set", {"on": False}, {"id": "tr1", "title": "青春コンプレックス", "artist": "結束バンド"}),
    ]
