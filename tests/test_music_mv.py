"""听歌页的 MV（2026-11-16）：按曲库里的歌去 YouTube 找 MV，挑官方的，翻唱、歌词版、剪辑版不当 MV；换一个、放不了换下一个。"""

from __future__ import annotations

import json
import urllib.parse as U

import httpx
import pytest

from hakoniwa import music_mv as mv, server

from test_music import PASSWORD, client  # noqa: F401

SONG = {"id": "so1", "title": "食虫植物", "artist": "理芽", "album": "", "duration": 168}
# 2026-11-16 在线上的入库服务真搜「理芽 食虫植物 MV」回来的前几条（标题原样）
REAL = [("F9eCSWEJYjk", "理芽 - 食虫植物 / RIM - Carnivorous Plant (Official Music Video)｜from 神椿", 171),
        ("XLP-maQNahg", "笹川真生 - 食虫植物 / Mao Sasagawa - Carnivorous Plant", 185),
        ("SYVyfY-NkDg", "【original mv】理 芽 様 - 食虫植物(cover.cocone。)", 163),
        ("KN_Hi9y0fes", "食虫植物 / covered by 椎名唯華 × 星導ショウ", 161),
        ("Ae1BV8Suk0A", "食虫植物 /轟はじめ【歌ってみた】", 158),
        ("WFc70F7fA0g", "【MV】食虫植物 -理芽 | あずさ【＃歌ってみた】【Vtuber】", 163)]


def vids(rows):
    return [{"id": a, "title": b, "duration": c} for a, b, c in rows]


def test_official_mv_wins_and_covers_are_not_mvs():
    out = mv.rank(SONG, vids(REAL))
    assert out[0]["id"] == "F9eCSWEJYjk"
    assert not {"SYVyfY-NkDg", "KN_Hi9y0fes", "Ae1BV8Suk0A", "WFc70F7fA0g"} & {r["id"] for r in out}     # 翻唱、歌ってみた 不当 MV
    # 作曲者自己唱的那版：曲库里是他的歌时，他的视频排第一
    assert mv.rank(SONG | {"artist": "笹川真生", "duration": 185}, vids(REAL))[0]["id"] == "XLP-maQNahg"


def test_titles_lyric_videos_short_cuts_and_cover_songs():
    rows = [("aaaaaaaaaaa", "理芽 - 光るとき (Lyric Video)", 240), ("bbbbbbbbbbb", "理芽 - 光るとき MV", 60),
            ("ccccccccccc", "ヨルシカ - 晴る", 240), ("ddddddddddd", "【歌ってみた】光るとき / 理芽", 238)]
    cover = {"id": "x", "title": "光るとき (Cover)", "artist": "理芽", "album": "", "duration": 236}
    out = mv.rank(cover, vids(rows))
    assert [r["id"] for r in out][:1] == ["ddddddddddd"]                    # 曲库里这首本身是翻唱：歌ってみた 不扣分
    assert "ccccccccccc" not in {r["id"] for r in out}                       # 标题里连歌名都没有的不算
    plain = cover | {"title": "光るとき"}
    # 短一大截的剪辑版、无关歌、翻唱仍不当原曲 MV；官方 Lyric Video 降权而非一刀切踢空
    assert [r["id"] for r in mv.rank(plain, vids(rows))] == ["aaaaaaaaaaa"]
    assert mv.rank(plain, vids([("eeeeeeeeeee", "光るとき", 240), ("bad id", "光るとき", 240)])) == []   # 编号不对的丢掉
    assert mv.query(cover) == "理芽 光るとき MV"


def test_audio_only_uploads_are_not_mvs():
    """用户 2026-11-16「好，排掉」：线上《Hurt》的候选里混进了「MP3 Audio」，只有声音的上传不当 MV。"""
    hurt = {"id": "x", "title": "Hurt", "artist": "NewJeans", "album": "", "duration": 178}
    rows = [("tVIXY14aJms", "NewJeans (뉴진스) 'Hurt' Official MV", 182), ("QnB4_D636WE", "NewJeans - Hurt [MP3 Audio] [1st Mini Album]", 179),
            ("aaaaaaaaaaa", "NewJeans 'Hurt' (Official Audio)", 178), ("bbbbbbbbbbb", "NewJeans - Hurt (Visualizer)", 178)]
    assert [r["id"] for r in mv.rank(hurt, vids(rows))] == ["tVIXY14aJms"]


class Adapter:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def handler(self, req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        assert req.url.path == "/youtube-search"
        self.queries.append(q["q"])
        return httpx.Response(200, json={"tracks": [{"ref": f"youtube:{a}", "title": b, "channel": "", "durationMs": c * 1000, "verified": False, "views": 0}
                                                    for a, b, c in self.rows]})


@pytest.mark.asyncio(loop_scope="session")
async def test_find_choose_and_broken_flow(client, pool, monkeypatch):
    rows = [("F9eCSWEJYjk", "結束バンド - 青春コンプレックス (Official Music Video)", 210),
            ("G0aaaaaaaaa", "結束バンド「青春コンプレックス」MV フル", 206),
            ("H0aaaaaaaaa", "青春コンプレックス 歌ってみた", 200)]
    adapter = Adapter(rows)
    monkeypatch.setattr(server.state, "online_transport", httpx.MockTransport(adapter.handler), raising=False)
    get = lambda: client.get("/api/music/mv/so1", headers=client.h)
    post = lambda **body: client.post("/api/music/mv/so1", json=body, headers=client.h)
    assert get().status_code == 409                                          # 没连曲库
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    r = get().json()
    assert r["available"] and r["searched"] and r["video"]["id"] == "F9eCSWEJYjk"
    assert [c["id"] for c in r["candidates"]] == ["F9eCSWEJYjk", "G0aaaaaaaaa"] and adapter.queries == ["結束バンド 青春コンプレックス MV"]
    assert get().json()["searched"] is False and len(adapter.queries) == 1   # 找过的存着，不再搜
    # 规则改过以后，存着的候选按现在的规则再筛一遍（不重新搜）
    async with pool.acquire() as conn:
        await conn.execute("""UPDATE music_mv SET candidates = candidates || '[{"id": "Q0aaaaaaaaa", "title": "結束バンド - 青春コンプレックス [MP3 Audio]", "duration": 204, "score": 5}]'::jsonb""")
    assert [c["id"] for c in get().json()["candidates"]] == ["F9eCSWEJYjk", "G0aaaaaaaaa"] and len(adapter.queries) == 1
    async with pool.acquire() as conn:                                       # 存的是数组，不是 JSON 字符串
        assert await conn.fetchval("SELECT jsonb_typeof(candidates) FROM music_mv WHERE song_id='so1'") == "array"
        # 11-16 第一版存成了 JSON 字符串：照样能读，查一次就改写回数组
        await conn.execute("UPDATE music_mv SET candidates = to_jsonb(candidates::text)")
    assert get().json()["video"]["id"] == "F9eCSWEJYjk"
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT jsonb_typeof(candidates) FROM music_mv WHERE song_id='so1'") == "array"
    # 换一个：候选内可直接选，非法 ID 仍报 400
    assert post(video_id="G0aaaaaaaaa").json()["video"]["id"] == "G0aaaaaaaaa"
    assert post(video_id="bad").status_code == 400
    # 放不了：记下来，换下一个；都放不了就当没有
    after = post(broken="G0aaaaaaaaa").json()
    assert after["video"]["id"] == "F9eCSWEJYjk" and [c["id"] for c in after["candidates"]] == ["F9eCSWEJYjk"]
    assert post(broken="F9eCSWEJYjk").json()["video"] is None
    # 预期「这首没有 MV」之后不再自动去搜
    post(video_id=None)
    assert get().json() == {"video": None, "candidates": [], "picked_by": "user", "searched": False, "available": True}
    assert len(adapter.queries) == 1
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT bad, picked_by FROM music_mv WHERE song_id='so1'")
    assert sorted(row["bad"]) == ["F9eCSWEJYjk", "G0aaaaaaaaa"] and row["picked_by"] == "user"
    # 也支持手动指定候选外的合法 11 位 YouTube ID
    assert post(video_id="H0aaaaaaaaa").json()["video"]["id"] == "H0aaaaaaaaa"


@pytest.mark.asyncio(loop_scope="session")
async def test_not_found_retries_later_and_service_down_is_said(client, pool, monkeypatch):
    adapter = Adapter([("Z0aaaaaaaaa", "别的歌", 200)])
    monkeypatch.setattr(server.state, "online_transport", httpx.MockTransport(adapter.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    r = client.get("/api/music/mv/so1", headers=client.h).json()
    assert r["video"] is None and r["searched"] and r["available"]
    client.get("/api/music/mv/so1", headers=client.h)
    assert len(adapter.queries) == 1                                          # 没找到的 14 天内不再搜
    async with pool.acquire() as conn:
        await conn.execute("UPDATE music_mv SET checked_at = now() - interval '15 days'")
    client.get("/api/music/mv/so1", headers=client.h)
    assert len(adapter.queries) == 2
    async with pool.acquire() as conn:
        await conn.execute("UPDATE music_mv SET checked_at = now() - interval '15 days'")
    down = httpx.MockTransport(lambda req: httpx.Response(502, json={"error": "上游挂了"}))
    monkeypatch.setattr(server.state, "online_transport", down, raising=False)
    r = client.get("/api/music/mv/so1", headers=client.h).json()
    assert r["available"] is False and r["video"] is None and "上游挂了" in r["error"]
    assert json.dumps(r, ensure_ascii=False)


def test_cover_mv_with_romaji_title_and_stream_clips():
    """用户 2026-11-16：「アイネクライネ」 - 音乃瀬奏（Acoustic Arrange cover）这首明明有 MV，但找到的只有切片。
    真 MV 的标题是英文和罗马字，标题里没有「アイネクライネ」也没有「音乃瀬奏」；歌枠切り抜き、带日期的直播存档、别人唱的同名 MV 都不算。"""
    song = {"id": "x", "title": "アイネクライネ", "artist": "音乃瀬奏", "album": "アイネクライネ (Acoustic Cover)", "duration": 284}
    assert mv.queries(song) == ["音乃瀬奏 アイネクライネ acoustic cover", "音乃瀬奏 アイネクライネ MV"]   # 带版本的先搜
    v = [("JiuTyDdtedo", '"Eine Kleine" - Kanade Otonose (Acoustic Arrange cover)', 285, 0),
         ("Ad0ElDFTK9A", "【音乃瀬奏】アイネクライネ / 米津玄師 (Eine Kleine / Kenshi Yonezu) 2023/09/20", 298, 1),
         ("8EPliPy6eR0", "【音乃瀬奏】アイネクライネ / 米津玄師【歌枠切り抜き】", 299, 2),
         ("CVuket8-1YI", "アイネクライネ (米津玄師) acoustic arrange ver.／ダズビー COVER", 280, 3),
         ("riVapeTMVxx", "リヴァペト MV 「アイネクライネ」", 297, 2)]
    out = mv.rank(song, [{"id": a, "title": b, "duration": c, "rank": r} for a, b, c, r in v])
    assert [r["id"] for r in out] == ["JiuTyDdtedo"]
    # 时长对不上、或排得太后的英文标题不认，免得随便捡一个
    assert mv.rank(song, [{"id": "JiuTyDdtedo", "title": '"Eine Kleine" - Kanade Otonose (Acoustic Arrange cover)', "duration": 300, "rank": 0}]) == []
    assert mv.rank(song, [{"id": "JiuTyDdtedo", "title": '"Eine Kleine" - Kanade Otonose (Acoustic Arrange cover)', "duration": 285, "rank": 5}]) == []
    # 用户 2026-11-16 说点开 MV 进度条跳到一百多分钟：比歌长出一大截的（整场直播、合集）不算
    s2 = {"id": "y", "title": "愛属性", "artist": "ヰ世界情緒", "album": "愛属性 (Cover)", "duration": 181}
    assert [r["id"] for r in mv.rank(s2, [{"id": "iPBlXbtgYm0", "title": "【歌ってみた】愛属性 / covered by ヰ世界情緒", "duration": 182},
                                         {"id": "L0ngStream0", "title": "ヰ世界情緒 愛属性 MV ほか", "duration": 7200}])] == ["iPBlXbtgYm0"]


@pytest.mark.asyncio(loop_scope="session")
async def test_old_rows_are_searched_again_and_research_on_demand(client, pool, monkeypatch):
    rows = [("F9eCSWEJYjk", "結束バンド - 青春コンプレックス (Official Music Video)", 210)]
    adapter = Adapter(rows)
    monkeypatch.setattr(server.state, "online_transport", httpx.MockTransport(adapter.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    assert client.get("/api/music/mv/so1", headers=client.h).json()["searched"] is True
    # 旧规则（第 1 版）找过、用户手选了一个切片：再查时按新规则重新搜；他选的那个不在新候选里就换成新的第一名
    async with pool.acquire() as conn:
        await conn.execute("""UPDATE music_mv SET rules=1, picked_by='user', video_id='CL1pCL1pCL1', candidates=$1""",
                           [{"id": "CL1pCL1pCL1", "title": "結束バンド 青春コンプレックス【切り抜き】", "duration": 205, "score": 4}])
    r = client.get("/api/music/mv/so1", headers=client.h).json()
    assert r["searched"] and r["video"]["id"] == "F9eCSWEJYjk" and r["picked_by"] == "auto" and len(adapter.queries) == 2
    assert client.get("/api/music/mv/so1", headers=client.h).json()["searched"] is False      # 按新规则找过了，不再搜
    # 「重新找」：不管存着的，现在去搜；他选过、新候选里还有的那个留着
    client.post("/api/music/mv/so1", json={"video_id": "F9eCSWEJYjk"}, headers=client.h)
    r = client.post("/api/music/mv/so1", json={"research": True}, headers=client.h).json()
    assert r["searched"] is True and r["picked_by"] == "user" and len(adapter.queries) == 3
    # 说过「这首没有 MV」的，规则改了也不再自动去搜
    client.post("/api/music/mv/so1", json={"video_id": None}, headers=client.h)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE music_mv SET rules=1")
    assert client.get("/api/music/mv/so1", headers=client.h).json()["video"] is None and len(adapter.queries) == 3


def test_mv_subtitles_as_lyrics_pick_parse_and_merge():
    """用户 2026-11-16：直接把 MV 的字幕当歌词来加载，这样就不怕没对齐了。只用上传者做的字幕，原文 + 中文译文。"""
    # 原文看曲库歌词的文字（MV 标的语言常不对：《How Sweet》标英语，歌词大半是韩语）
    assert mv.guess_lang("그동안 맨날 Always up and down 생각 또 생각") == "ko"
    assert mv.guess_lang("悲しくて 君を思う") == "ja" and mv.guess_lang("Hurt NewJeans") == "en" and mv.guess_lang("") is None
    langs = ["zh", "en", "ja", "ko", "es", "live_chat"]
    assert mv.pick_langs(langs, "en", "ko") == ("ko", "zh")
    assert mv.pick_langs(langs, "en", None) == ("en", "zh")                 # 没有曲库歌词：照视频标的语言
    assert mv.pick_langs(["zh-Hans", "ja"], None, None) == ("ja", "zh-Hans")
    assert mv.pick_langs(["zh-Hans"], None, "zh") == ("zh-Hans", None)    # 原文就是中文：不另配译文
    assert mv.pick_langs(["live_chat"], None, None) == (None, None)
    ko = mv.parse_json3({"events": [{"tStartMs": 0, "dDurationMs": 500}, {"tStartMs": 100, "segs": [{"utf8": "[音楽]"}]},
                                    {"tStartMs": 25191, "dDurationMs": 2378, "segs": [{"utf8": "Always up and down"}, {"utf8": "\n(No more)"}]},
                                    {"tStartMs": 27569, "dDurationMs": 1460, "segs": [{"utf8": "생각 또 생각"}]}]})
    assert ko == [{"t": 25191, "d": 2378, "text": "Always up and down (No more)"}, {"t": 27569, "d": 1460, "text": "생각 또 생각"}]
    zh = [{"t": 25191, "d": 2378, "text": "Always up and down (No more)"}, {"t": 27800, "d": 1400, "text": "思来想去"}]
    assert mv.merge(ko, zh) == [ko[0], ko[1] | {"sub": "思来想去"}]           # 一样的英文那行不重复挂；差 0.4 秒内算同一句


@pytest.mark.asyncio(loop_scope="session")
async def test_mv_subs_endpoint_caches_and_says_when_it_failed(client, pool, monkeypatch):
    calls = []

    async def fake(video_id, hint):
        calls.append((video_id, hint))
        if video_id == "BrokenVid01":
            raise RuntimeError("429")
        if video_id == "NoSubsVid01":
            return {"lang": None, "sub_lang": None, "lines": []}
        return {"lang": "ja", "sub_lang": "zh", "lines": [{"t": 1000, "d": 900, "text": "一行", "sub": "第一行"}]}

    monkeypatch.setattr(server.state, "mv_subs_fetch", fake, raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    r = client.get("/api/music/mv-subs/Q3K0TOvTOno?song=so1", headers=client.h).json()
    assert r["synced"] and r["lang"] == "ja" and r["lines"][0]["sub"] == "第一行"
    assert calls == [("Q3K0TOvTOno", "zh")]                                  # 按曲库这首的歌词猜原文（假曲库的歌词是「一行」「二行」）
    client.get("/api/music/mv-subs/Q3K0TOvTOno?song=so1", headers=client.h)
    assert len(calls) == 1                                                    # 取过的存着
    assert client.get("/api/music/mv-subs/NoSubsVid01", headers=client.h).json() == {"lang": None, "sub_lang": None, "lines": [], "synced": False}
    client.get("/api/music/mv-subs/NoSubsVid01", headers=client.h)
    assert len(calls) == 2                                                    # 没有字幕的也记着，7 天内不再问
    bad = client.get("/api/music/mv-subs/BrokenVid01", headers=client.h).json()
    assert bad["lines"] == [] and "取字幕没成" in bad["error"]
    client.get("/api/music/mv-subs/BrokenVid01", headers=client.h)
    assert len(calls) == 4                                                    # 取失败的不存，下次再试
    assert client.get("/api/music/mv-subs/bad", headers=client.h).status_code == 400


def test_youtube_online_mv_shortcut_returns_public_video_shape():
    """YouTube Music 在线歌快捷返回必须与 music_mv.public() 同构（带 video 对象），否则前端 MV 按钮永不显示。"""
    from pathlib import Path
    src = (Path(__file__).parent.parent / "hakoniwa" / "music_http.py").read_text(encoding="utf-8")
    idx = src.index('if sid.startswith("online:youtube:"):')
    block = src[idx:idx + 800]
    assert '"video": entry' in block and '"candidates": [entry]' in block
    assert '"video_id": yt_id' not in block


@pytest.mark.asyncio(loop_scope="session")
async def test_readonly_viewer_mv_lookup_does_not_write_or_500(client, pool, monkeypatch):
    """只读访客态查询未缓存曲目的 MV 时，不得因 PostgreSQL 只读事务拦截报 500，应直接返回搜到的结果且不落库。"""
    from hakoniwa import viewer

    rows = [("F9eCSWEJYjk", "結束バンド - 青春コンプレックス (Official Music Video)", 210)]
    adapter = Adapter(rows)
    monkeypatch.setattr(server.state, "online_transport", httpx.MockTransport(adapter.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_mv WHERE song_id='so1'")
        token = await viewer.create(conn, "mv-readonly-check", days=1)
    try:
        r = client.get("/api/music/mv/so1", cookies={viewer.COOKIE: token})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["available"] is True and data["searched"] is True
        assert data["video"]["id"] == "F9eCSWEJYjk"
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM music_mv WHERE song_id='so1'") == 0
    finally:
        async with pool.acquire() as conn:
            await viewer.revoke(conn, "mv-readonly-check")
