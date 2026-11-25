"""听歌页的「为你」：今日一批（她挑的，一天一份）和新发现（没听过的，程序合的）。"""

from __future__ import annotations

import json
from datetime import datetime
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
                    "note": "YT Music 首页推荐、网易云每日推荐"}


@pytest.mark.asyncio(loop_scope="session")
async def test_foryou_gives_new_songs_at_once_and_her_daily_batch_once_a_day(client, pool, monkeypatch):
    music_recs._CACHE.clear()
    music_foryou._FRESH.clear()
    model = Model(pick_first(3))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    monkeypatch.setattr(server.state, "music_foryou_busy", None, raising=False)
    empty = client.get("/api/music/foryou").json()
    assert empty["daily"] is None and empty["fresh"] is None                     # 没连曲库：两样都没有
    client.post("/api/music/config", json={"user": "chaoyi", "password": PASSWORD}, headers=client.h)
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
    """当天还没有今日一批时，首页那张卡的四宫格不拿「新发现」的歌来填，下面也不把新发现的歌当成这一批。"""
    src = (Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space" / "music-library.js").read_text(encoding="utf-8")
    paint = src.split("const paint = (fy) => {", 1)[1].split("loadForYou().then", 1)[0]
    assert "尚未生成', []" in paint
    assert "尚未生成', fresh" not in paint
    assert "daily.length ? daily : fresh" not in paint
    assert "...daily.slice(0, 8).map((x, i) => songCard(x, i, daily))" in paint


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
