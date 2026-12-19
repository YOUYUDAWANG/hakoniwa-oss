"""AMLL 社区逐字库与 PetitLyrics 词源的单元测试及聚合集成测试。"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import httpx
import pytest

from hakoniwa import music_lyrics_extra as extra
from hakoniwa import music_media as mm


SAMPLE_TTML_JP = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata" xmlns:itunes="http://music.apple.com/lyric-ttml-internal" xmlns:amll="http://www.example.com/ns/amll">
<head><metadata><amll:meta key="musicName" value="シリウスの心臓"/><amll:meta key="artists" value="ヰ世界情緒"/></metadata></head>
<body dur="04:50.864"><div begin="00:01.078" end="04:50.864">
<p begin="00:01.078" end="00:07.239" ttm:agent="v1"><span begin="00:01.078" end="00:02.000">歌を</span><span begin="00:02.000" end="00:04.000">歌うのは</span><span begin="00:04.500" end="00:07.239">寂しいから</span><span ttm:role="x-translation" xml:lang="zh-CN">唱着歌儿是因为感到寂寞</span><span ttm:role="x-roman">uta wo utau no wa sabishii kara</span></p>
<p begin="00:08.000" end="00:12.000" ttm:agent="v1"><span begin="00:08.000" end="00:10.000">目を</span><span begin="00:10.000" end="00:12.000">閉じて</span><span ttm:role="x-bg"><span begin="00:10.500" end="00:11.500">(背景和声)</span></span><span ttm:role="x-translation" xml:lang="zh-CN">闭上双眼</span></p>
</div></body></tt>"""

SAMPLE_TTML_EN = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
<body dur="2:54.523"><div begin="7.101" end="2:54.523">
<p begin="7.101" end="8.724"><span begin="7.101" end="7.366">Moon's</span> <span begin="7.366" end="7.550">up</span> <span begin="7.550" end="8.000">hi</span><span begin="8.000" end="8.724">ding</span><span ttm:role="x-translation" xml:lang="zh-CN">明月高悬</span></p>
<p begin="9.000" end="11.000"><span begin="9.000" end="10.000">Counting</span> <span begin="10.000" end="11.000">sheep</span><span ttm:role="x-translation" xml:lang="zh-CN">数绵羊</span></p>
</div></body></tt>"""

SAMPLE_WSY = """<wsy><linenum>6</linenum>
<line><linestring>私といるより楽しまないで</linestring><wordnum>2</wordnum><word><starttime>1200</starttime><endtime>2400</endtime><wordstring>私といるより</wordstring></word><word><starttime>2400</starttime><endtime>4000</endtime><wordstring>楽しまないで</wordstring></word></line>
<line><linestring>心に傷を負った君がいい</linestring><wordnum>2</wordnum><word><starttime>5200</starttime><endtime>6500</endtime><wordstring>心に傷を</wordstring></word><word><starttime>6500</starttime><endtime>8000</endtime><wordstring>負った君がいい</wordstring></word></line>
<line><linestring>不安にさせるの得意だよね</linestring><wordnum>2</wordnum><word><starttime>9300</starttime><endtime>11000</endtime><wordstring>不安にさせるの</wordstring></word><word><starttime>11000</starttime><endtime>12500</endtime><wordstring>得意だよね</wordstring></word></line>
<line><linestring>口下手な好きが欲しいの</linestring><wordnum>2</wordnum><word><starttime>13500</starttime><endtime>15000</endtime><wordstring>口下手な</wordstring></word><word><starttime>15000</starttime><endtime>16500</endtime><wordstring>好きが欲しいの</wordstring></word></line>
<line><linestring>こなれないで</linestring><wordnum>2</wordnum><word><starttime>17000</starttime><endtime>18000</endtime><wordstring>こなれ</wordstring></word><word><starttime>18000</starttime><endtime>19200</endtime><wordstring>ないで</wordstring></word></line>
<line><linestring>離れないで</linestring><wordnum>2</wordnum><word><starttime>20000</starttime><endtime>21000</endtime><wordstring>離れ</wordstring></word><word><starttime>21000</starttime><endtime>22200</endtime><wordstring>ないで</wordstring></word></line>
</wsy>"""


def test_parse_ttml_time_variants() -> None:
    assert extra.parse_ttml_time("01:02:03.456") == 3_723_456
    assert extra.parse_ttml_time("04:50.864") == 290_864
    assert extra.parse_ttml_time("3:05.430") == 185_430
    assert extra.parse_ttml_time("1.080") == 1_080
    assert extra.parse_ttml_time("2.5s") == 2_500
    assert extra.parse_ttml_time("750ms") == 750
    assert extra.parse_ttml_time("") is None


def test_parse_amll_ttml_jp_and_en_spaces() -> None:
    jp, dur_jp = extra.parse_amll_ttml(SAMPLE_TTML_JP, norm_fn=mm.norm, meaningful_fn=mm._is_meaningful_lyrics)
    assert jp is not None and jp["synced"] is True
    assert abs(dur_jp - 290.864) < 0.01
    assert len(jp["lines"]) == 2
    ln0 = jp["lines"][0]
    assert ln0["text"] == "歌を歌うのは寂しいから"
    assert ln0["sub"] == "唱着歌儿是因为感到寂寞"
    assert ln0["w"] == [[0, 922, "歌を"], [922, 2000, "歌うのは"], [3422, 2739, "寂しいから"]]
    assert "(背景和声)" not in jp["lines"][1]["text"]
    assert jp["lines"][1]["bg"] == [{"t": 10500, "d": 1000, "text": "(背景和声)"}]
    assert "duet" not in jp["lines"][0] and "duet" not in jp["lines"][1]

    en, dur_en = extra.parse_amll_ttml(SAMPLE_TTML_EN, norm_fn=mm.norm, meaningful_fn=mm._is_meaningful_lyrics)
    assert en is not None and abs(dur_en - 174.523) < 0.01
    assert en["lines"][0]["text"] == "Moon's up hiding"
    assert [w[2] for w in en["lines"][0]["w"]] == ["Moon's ", "up ", "hi", "ding"]
    assert en["lines"][0]["sub"] == "明月高悬"


def test_parse_amll_ttml_duet_agents_and_bg_vocals() -> None:
    """双人对唱（v1/v2）标 duet=True，齐唱（group/v1000）归主轴不右对齐；行内与紧邻独立 x-bg 均保留逐字与译文。"""
    duet_xml = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
<head><metadata>
  <ttm:agent type="person" xml:id="v1"/>
  <ttm:agent type="other" xml:id="v2"/>
  <ttm:agent type="group" xml:id="v1000"/>
</metadata></head>
<body dur="00:25.000"><div begin="00:01.000" end="00:25.000">
<p begin="00:01.000" end="00:05.000" ttm:agent="v1">
  <span begin="00:01.000" end="00:02.500">窓辺に</span><span begin="00:02.500" end="00:05.000">光が揺れる</span>
  <span ttm:role="x-bg"><span begin="00:03.000" end="00:03.800">(そっと、</span><span begin="00:03.800" end="00:04.800">まだ)</span><span ttm:role="x-translation" xml:lang="zh-CN">（轻轻地，仍在）</span></span>
  <span ttm:role="x-translation" xml:lang="zh-CN">窗边微光摇曳</span>
</p>
<p begin="00:04.200" end="00:08.000" ttm:agent="v2">
  <span begin="00:04.200" end="00:06.000">君の声が</span><span begin="00:06.000" end="00:08.000">そばにある</span>
  <span ttm:role="x-translation" xml:lang="zh-CN">你的声音就在身旁</span>
</p>
<p begin="00:07.600" end="00:09.000" ttm:role="x-bg">
  <span begin="00:07.600" end="00:08.200">(響い</span><span begin="00:08.200" end="00:09.000">て)</span>
</p>
<p begin="00:10.000" end="00:13.000" ttm:agent="v1000">
  <span begin="00:10.000" end="00:11.500">夜を</span><span begin="00:11.500" end="00:13.000">越えて</span>
</p>
</div></body></tt>"""
    parsed, dur = extra.parse_amll_ttml(duet_xml, norm_fn=mm.norm, meaningful_fn=mm._is_meaningful_lyrics)
    assert parsed is not None and abs(dur - 25.0) < 0.01
    lines = parsed["lines"]
    assert len(lines) == 3
    # v1 主唱（左）带行内逐字背景和声与和声译文
    assert "duet" not in lines[0]
    assert lines[0]["text"] == "窓辺に光が揺れる"
    assert lines[0]["bg"] == [{
        "t": 3000,
        "d": 1800,
        "text": "(そっと、まだ)",
        "w": [[0, 800, "(そっと、"], [800, 1000, "まだ)"]],
        "sub": "（轻轻地，仍在）",
    }]
    # v2 副唱（右）带紧邻独立 <p ttm:role="x-bg"> 归入的和声
    assert lines[1]["duet"] is True
    assert lines[1]["bg"] == [{
        "t": 7600,
        "d": 1400,
        "text": "(響いて)",
        "w": [[0, 600, "(響い"], [600, 800, "て)"]],
    }]
    # v1000 齐唱归主轴，不标 duet
    assert "duet" not in lines[2]

    # 整首只有单一 v2 时不应误判为对唱
    solo_v2 = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
<body dur="00:10.000"><div>
<p begin="00:01.000" end="00:04.000" ttm:agent="v2"><span begin="00:01.000" end="00:02.500">ひとり</span><span begin="00:02.500" end="00:04.000">歌う</span></p>
<p begin="00:05.000" end="00:08.000" ttm:agent="v2"><span begin="00:05.000" end="00:06.500">静かな</span><span begin="00:06.500" end="00:08.000">夜に</span></p>
</div></body></tt>"""
    solo_parsed, _ = extra.parse_amll_ttml(solo_v2, norm_fn=mm.norm, meaningful_fn=mm._is_meaningful_lyrics)
    assert solo_parsed is not None
    assert all("duet" not in ln for ln in solo_parsed["lines"])


def test_parse_petitlyrics_wsy_word_timing() -> None:
    parsed = extra.parse_petitlyrics_wsy(SAMPLE_WSY, meaningful_fn=mm._is_meaningful_lyrics)
    assert parsed is not None and parsed["synced"] is True
    assert len(parsed["lines"]) == 6
    assert parsed["lines"][0]["t"] == 1200
    assert parsed["lines"][0]["d"] == 2800
    assert parsed["lines"][0]["text"] == "私といるより楽しまないで"
    assert parsed["lines"][0]["w"] == [[0, 1200, "私といるより"], [1200, 1600, "楽しまないで"]]
    assert extra.parse_petitlyrics_wsy("MHDROBJT binary", meaningful_fn=mm._is_meaningful_lyrics) is None


@pytest.mark.asyncio
async def test_fetch_amll_matches_and_rejects_duration_mismatch() -> None:
    idx_line = json.dumps({
        "metadata": [
            ["musicName", ["シリウスの心臓"]],
            ["artists", ["Isekaijoucho", "ヰ世界情緒"]],
            ["ncmMusicId", ["1907751320"]],
        ],
        "rawLyricFile": "sirius.ttml",
    })

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/raw-lyrics-index.jsonl"):
            return httpx.Response(200, text=idx_line)
        if req.url.path.endswith("/sirius.ttml"):
            return httpx.Response(200, text=SAMPLE_TTML_JP)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        ok_track = {"id": "mf-1", "title": "シリウスの心臓", "artist": "ヰ世界情緒", "duration": 295.0}
        doc, rank, failed = await extra.fetch_amll_lyrics(
            http, ok_track, user_agent="test", use_cache=False,
            norm_fn=mm.norm, extract_title_fn=mm.extract_title_info,
            title_matches_fn=mm._track_title_matches, version_conflict_fn=mm._track_version_conflict,
            artists_match_fn=mm.artists_match, compatible_fn=mm.compatible_lyric_candidate,
            meaningful_fn=mm._is_meaningful_lyrics, quality_fn=mm._lyric_quality,
        )
        assert not failed and rank == 2 and doc is not None and doc["source"] == "amll"
        assert doc["lines"][0]["sub"] == "唱着歌儿是因为感到寂寞"

        # TV Size 曲目（90 秒）不应命中 290 秒完整版 TTML
        short_track = {"id": "mf-2", "title": "シリウスの心臓", "artist": "ヰ世界情緒", "duration": 90.0}
        doc2, _, _ = await extra.fetch_amll_lyrics(
            http, short_track, user_agent="test", use_cache=False,
            norm_fn=mm.norm, extract_title_fn=mm.extract_title_info,
            title_matches_fn=mm._track_title_matches, version_conflict_fn=mm._track_version_conflict,
            artists_match_fn=mm.artists_match, compatible_fn=mm.compatible_lyric_candidate,
            meaningful_fn=mm._is_meaningful_lyrics, quality_fn=mm._lyric_quality,
        )
        assert doc2 is None


@pytest.mark.asyncio
async def test_fetch_petitlyrics_accepts_wsy_and_skips_encrypted_type2() -> None:
    b64_wsy = base64.b64encode(SAMPLE_WSY.encode()).decode()
    b64_bin = base64.b64encode(b"MHDROBJT binary").decode()
    resp_xml = (
        f"<response><songs>"
        f"<song><title>サターン</title><artist>ずっと真夜中でいいのに。</artist><duration>250000</duration><lyricsType>2</lyricsType><lyricsData>{b64_bin}</lyricsData></song>"
        f"<song><title>サターン</title><artist>ずっと真夜中でいいのに。</artist><duration>250000</duration><lyricsType>3</lyricsType><lyricsData>{b64_wsy}</lyricsData></song>"
        f"</songs></response>"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "p1.petitlyrics.com":
            return httpx.Response(200, text=resp_xml)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        track = {"id": "mf-sat", "title": "サターン", "artist": "ずっと真夜中でいいのに。", "duration": 250.0}
        doc, rank, failed = await extra.fetch_petitlyrics(
            http, track,
            extract_title_fn=mm.extract_title_info, split_artists_fn=mm.split_artists,
            artist_aliases_fn=mm.artist_aliases_for, compatible_fn=mm.compatible_lyric_candidate,
            meaningful_fn=mm._is_meaningful_lyrics, quality_fn=mm._lyric_quality,
        )
        assert not failed and rank == 2 and doc is not None and doc["source"] == "petitlyrics"
        assert all(ln.get("w") for ln in doc["lines"])


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_lyrics_combines_petitlyrics_words_with_netease_subs(pool, clean, settings) -> None:
    """PetitLyrics 提供逐字时间轴、网易云提供逐行中文译文时：自动合成「逐字+中译」，且双源严格一致不误判。"""
    b64_wsy = base64.b64encode(SAMPLE_WSY.encode()).decode()
    petit_xml = (
        f"<response><songs><song><title>サターン</title><artist>ずっと真夜中でいいのに。</artist>"
        f"<duration>250000</duration><lyricsType>3</lyricsType><lyricsData>{b64_wsy}</lyricsData></song></songs></response>"
    )
    ne_lrc = "\n".join([
        "[00:01.20]私といるより楽しまないで",
        "[00:05.20]心に傷を負った君がいい",
        "[00:09.30]不安にさせるの得意だよね",
        "[00:13.50]口下手な好きが欲しいの",
        "[00:17.00]こなれないで",
        "[00:20.00]離れないで",
    ])
    ne_tr = "\n".join([
        "[00:01.20]希望你和我在一起才最开心",
        "[00:05.20]即使你心怀伤痛也无所谓",
        "[00:09.30]让你不安是我的拿手好戏",
        "[00:13.50]我想要笨嘴拙舌的喜欢",
        "[00:17.00]不要变得圆滑",
        "[00:20.00]不要离开",
    ])

    class FakeClient:
        async def lyrics(self, _sid: str) -> dict:
            return {"synced": False, "lines": []}

        async def song(self, sid: str) -> dict:
            return {"id": sid, "title": "サターン", "artist": "ずっと真夜中でいいのに。", "album": "正しい偽りからの起床", "duration": 250}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "p1.petitlyrics.com":
            return httpx.Response(200, text=petit_xml)
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            return httpx.Response(200, json={"result": {"songs": [{"id": 88801, "name": "サターン", "ar": [{"name": "ずっと真夜中でいいのに。"}], "dt": 250_000}]}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"lrc": {"lyric": ne_lrc}, "tlyric": {"lyric": ne_tr}})
        return httpx.Response(404)

    res = await mm.resolve_lyrics(
        pool,
        FakeClient(),
        "mf-petit-combine",
        settings=settings,
        media_transport=httpx.MockTransport(handler),
    )
    assert res["synced"] is True
    assert res["source"] == "petitlyrics"
    assert all(ln.get("w") for ln in res["lines"])
    assert res["lines"][0].get("sub") == "希望你和我在一起才最开心"
    assert res["lines"][5].get("sub") == "不要离开"


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_lyrics_prefers_amll_curated_over_scraped_tie(pool, clean, settings) -> None:
    """同等严格命中、均有逐字与中译时，AMLL 社区精校逐字库优先于自动抓取源。"""
    idx_line = json.dumps({
        "metadata": [["musicName", ["シリウスの心臓"]], ["artists", ["ヰ世界情緒"]]],
        "rawLyricFile": "sirius.ttml",
    })
    ne_yrc = (
        "[1078,6161](1078,1000,0)歌を(2078,2000,0)歌うのは(4078,3161,0)寂しいから\n"
        "[8000,4000](8000,2000,0)目を(10000,2000,0)閉じて"
    )
    ne_tr = "[00:01.07]唱着歌是因为寂寞\n[00:08.00]闭上眼睛"

    class FakeClient:
        async def lyrics(self, _sid: str) -> dict:
            return {"synced": False, "lines": []}

        async def song(self, sid: str) -> dict:
            return {"id": sid, "title": "シリウスの心臓", "artist": "ヰ世界情緒", "album": "創生", "duration": 291}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/raw-lyrics-index.jsonl"):
            return httpx.Response(200, text=idx_line)
        if req.url.path.endswith("/sirius.ttml"):
            return httpx.Response(200, text=SAMPLE_TTML_JP)
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            return httpx.Response(200, json={"result": {"songs": [{"id": 88802, "name": "シリウスの心臓", "ar": [{"name": "ヰ世界情緒"}], "dt": 291_000}]}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"yrc": {"lyric": ne_yrc}, "tlyric": {"lyric": ne_tr}})
        return httpx.Response(404)

    res = await mm.resolve_lyrics(
        pool,
        FakeClient(),
        "mf-amll-pref",
        settings=settings,
        media_transport=httpx.MockTransport(handler),
    )
    assert res["synced"] is True
    assert res["source"] == "amll"
    assert res["lines"][0]["sub"] == "唱着歌儿是因为感到寂寞"
