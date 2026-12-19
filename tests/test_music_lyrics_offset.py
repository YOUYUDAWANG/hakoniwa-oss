"""歌词时间偏移修复回归测试（2026-11-30）：
1. LRC / YRC 头部 [offset:±ms] 解析与应用；
2. 多源合并 combine_words_and_subs 对齐回同源/时长更贴合基准轴（含背景和声 bg）；
3. Mac mini 人声偏移估计算法（1D RANSAC 共识簇、抗离群值、低置信度安全跳过）；
4. PostgreSQL 持久化（music_lyrics_offset：人工校准优先级、自动对齐不覆盖人工、换词清除、pending 队列与 HTTP 路由）。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from hakoniwa import music, music_audio, music_lyrics_offset, music_media, server
from test_music import client  # noqa: F401


def _load_align_module():
    path = Path(__file__).resolve().parents[1] / "deploy" / "mac" / "music-lyrics-align.py"
    spec = importlib.util.spec_from_file_location("music_lyrics_align_mod", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_lrc_offset_header_applied_and_clamped():
    # 正 offset = 歌词提前显示，时间戳减 offset；负数 = 延后显示，时间戳加 |offset|
    raw_pos = "[ti:Test]\n[offset:+600]\n[00:00.40]前奏首句\n[00:10.00]第二句\n[00:20.50]第三句"
    parsed_pos = music.parse_lrc_text([raw_pos])
    assert parsed_pos["synced"] is True
    assert [ln["t"] for ln in parsed_pos["lines"]] == [0, 9400, 19900]

    raw_neg = "[OFFSET: -850]\n[00:05.00]第一句\n[00:12.00]第二句"
    parsed_neg = music.parse_lrc_text([raw_neg])
    assert parsed_neg["synced"] is True
    assert [ln["t"] for ln in parsed_neg["lines"]] == [5850, 12850]

    # 极端非法大偏移被安全钳制在 60s 内
    raw_huge = "[offset:-999999]\n[00:01.00]A\n[00:02.00]B"
    parsed_huge = music.parse_lrc_text([raw_huge])
    assert [ln["t"] for ln in parsed_huge["lines"]] == [61000, 62000]


def test_yrc_offset_header_applied():
    raw = "[offset:+500]\n[10000,2000](10000,1000,0)君(11000,1000,0)へ\n[15000,2000](15000,1000,0)届く(16000,1000,0)よ"
    parsed = music_media.parse_yrc_text(raw)
    assert parsed is not None
    assert [ln["t"] for ln in parsed["lines"]] == [9500, 14500]
    # 行内逐字相对偏移保持不变
    assert parsed["lines"][0]["w"] == [[0, 1000, "君"], [1000, 1000, "へ"]]


def test_combine_words_aligns_to_same_provider_or_better_duration_fit():
    # 同源网易云歌词（基准时间轴，无逐字） vs 跨母带 AMLL 逐字歌词（整体晚 700ms，含背景和声）
    best_netease = {
        "synced": True,
        "source": "netease",
        "same_provider": True,
        "dur_diff": 0.0,
        "lines": [
            {"t": 10000, "text": "夜空に星が降る"},
            {"t": 15000, "text": "君の名前を呼ぶ"},
            {"t": 20000, "text": "風が頬をなでる"},
            {"t": 25000, "text": "明日へ歩いてく"},
        ],
    }
    amll_words = {
        "synced": True,
        "source": "amll",
        "dur_diff": 0.8,
        "lines": [
            {
                "t": 10700, "d": 3000, "text": "夜空に星が降る",
                "w": [[0, 1500, "夜空に"], [1500, 1500, "星が降る"]],
                "bg": [{"t": 12700, "d": 1000, "text": "(降る)"}],
            },
            {"t": 15700, "d": 3000, "text": "君の名前を呼ぶ", "w": [[0, 1500, "君の名前を"], [1500, 1500, "呼ぶ"]]},
            {"t": 20700, "d": 3000, "text": "風が頬をなでる", "w": [[0, 1500, "風が頬を"], [1500, 1500, "なでる"]]},
            {"t": 25700, "d": 3000, "text": "明日へ歩いてく", "w": [[0, 1500, "明日へ"], [1500, 1500, "歩いてく"]]},
        ],
    }
    merged = music_media.combine_words_and_subs(best_netease, [best_netease, amll_words])
    assert merged["source"] == "amll"
    # 既保留了逐字，又把时间轴与背景和声整体平移 -700ms 对齐回了同源网易云时间轴
    assert [ln["t"] for ln in merged["lines"]] == [10000, 15000, 20000, 25000]
    assert merged["lines"][0]["bg"][0]["t"] == 12000
    assert merged["lines"][0]["w"] == [[0, 1500, "夜空に"], [1500, 1500, "星が降る"]]


def test_align_estimator_consensus_and_outlier_rejection():
    mod = _load_align_module()
    # 歌词时间比真实歌声晚了 750ms（应估出约 +750ms，即歌词需提前 0.75 秒）
    lines = [
        {"t": 10750, "text": "hello world tonight"},
        {"t": 15750, "text": "walking down the street"},
        {"t": 20750, "text": "waiting for the morning light"},
        {"t": 25750, "text": "singing out our melody"},
        {"t": 30750, "text": "dreams will never fade away"},
    ]
    # 构造带真实偏移 -750ms 的词流，并故意把第 3 句弄歪 3 秒模拟误识别离群点
    words = [
        (10000, 10400, "hello"), (10400, 10800, "world"), (10800, 11400, "tonight"),
        (15020, 15400, "walking"), (15400, 15700, "down"), (15700, 16000, "the"), (16000, 16500, "street"),
        (17100, 17500, "waiting"), (17500, 17800, "for"), (17800, 18100, "the"), (18100, 18600, "morning"), (18600, 19000, "light"),
        (24990, 25400, "singing"), (25400, 25700, "out"), (25700, 26000, "our"), (26000, 26500, "melody"),
        (30010, 30400, "dreams"), (30400, 30700, "will"), (30700, 31000, "never"), (31000, 31400, "fade"), (31400, 31800, "away"),
    ]
    res = mod.estimate_offset_from_words(lines, words, lang="en")
    assert res["status"] == "ok"
    assert abs(res["offset_ms"] - 750) <= 40
    assert res["matched_lines"] == 4
    assert res["confidence"] >= 0.7

    # 杂乱无章的不同版本应安全跳过，不瞎写偏移
    chaotic = [
        (10000, 10800, "hello world tonight"),
        (18500, 19500, "walking down the street"),
        (21100, 22100, "singing out our melody"),
        (35200, 36200, "dreams will never fade away"),
    ]
    bad = mod.estimate_offset_from_words(lines, chaotic, lang="en")
    assert bad["status"] == "skip"


@pytest.mark.asyncio(loop_scope="session")
async def test_lyrics_offset_db_precedence_and_pending(pool):
    lines = [{"t": 1000 * i, "text": f"测试歌词第{i}句内容"} for i in range(1, 7)]
    cid = music_media.lyric_id({"lines": lines})
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id='s-align-1'")
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
               VALUES ('s-align-1', true, $1::jsonb, 'amll', '', now(), now() + interval '10 days', 7)
               ON CONFLICT (song_id) DO UPDATE SET lines=EXCLUDED.lines, synced=true""",
            lines,
        )
    try:
        catalog = [{"id": "s-align-1", "title": "测试歌", "artist": "歌手", "duration": 200, "size": 123456, "suffix": "flac", "starred": True, "playCount": 12}]

        await music_lyrics_offset.record_playback_lyrics(pool, "s-align-1", {"synced": True, "lines": lines, "source": "amll"}, cid)

        # 1. 初始状态应进入待对齐队列
        pend1 = await music_lyrics_offset.pending_align(pool, catalog, limit=10)
        assert pend1["left"] == 1
        assert pend1["items"][0]["id"] == "s-align-1"
        assert pend1["items"][0]["cid"] == cid

        # 2. 自动对齐写入后生效，且不再出现在 pending 中
        saved_auto = await music_lyrics_offset.save_auto_offset(
            pool, "s-align-1", cid=cid, audio_size=123456, offset_ms=650, confidence=0.91, matched_lines=5, model="faster-whisper-small-v2", status="ok",
        )
        assert saved_auto["applied"] is True
        got = await music_lyrics_offset.get_offset(pool, "s-align-1", cid=cid)
        assert got == {"offset_ms": 650, "offset_source": "auto", "offset_confidence": 0.91}
        # 换了 cid 后旧自动对齐失效
        assert (await music_lyrics_offset.get_offset(pool, "s-align-1", cid="other-cid"))["offset_source"] == ""
        pend2 = await music_lyrics_offset.pending_align(pool, catalog, limit=10)
        assert pend2["left"] == 0 and pend2["done"] == 1

        # 3. 用户手动校准优先级最高，自动对齐不能覆盖用户校准（即使用户复位为 0）
        await music_lyrics_offset.set_user_offset(pool, "s-align-1", 0, cid=cid)
        got_user = await music_lyrics_offset.get_offset(pool, "s-align-1", cid=cid)
        assert got_user == {"offset_ms": 0, "offset_source": "user", "offset_confidence": 1.0}
        blocked = await music_lyrics_offset.save_auto_offset(
            pool, "s-align-1", cid=cid, audio_size=123456, offset_ms=900, confidence=0.95, matched_lines=6, model="faster-whisper-small-v2", status="ok",
        )
        assert blocked["applied"] is False
        assert (await music_lyrics_offset.get_offset(pool, "s-align-1", cid=cid))["offset_ms"] == 0
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id='s-align-1'")
            await conn.execute("DELETE FROM music_lyrics_cache WHERE song_id='s-align-1'")
            await conn.execute("DELETE FROM music_lyrics_playback WHERE song_id='s-align-1'")


@pytest.mark.asyncio(loop_scope="session")
async def test_pending_align_counts_cached_songs_and_prefers_playback_version(pool):
    cached = [
        {"t": 1000 * i, "text": f"缓存歌词第{i}句", "w": [[0, 300, "缓存"]]} for i in range(6)
    ]
    played = [{"t": 1700 * i, "text": f"实际歌词第{i}句"} for i in range(6)]
    cached_cid = music_media.lyric_id({"lines": cached})
    played_cid = music_media.lyric_id({"lines": played})
    cached_ids = [f"align-cache-only-{i}" for i in range(64)]
    played_id = "align-cache-with-playback"
    song_ids = cached_ids + [played_id]
    calibrated = cached_ids[:24] + [played_id]
    catalog = [{"id": sid, "size": 200} for sid in song_ids]

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id,synced,lines,source,note,checked_at,expires_at,fmt)
               SELECT song_id, true, $2, 'amll', '', now()-interval '2 days', now()-interval '1 day', 1
                 FROM unnest($1::text[]) AS songs(song_id)""", song_ids, cached,
        )
        await conn.execute(
            """INSERT INTO music_lyrics_offset(song_id,source,lyrics_cid,audio_size,model,status)
               SELECT song_id, 'auto', $2, 200, 'faster-whisper-small-v2', 'ok' FROM unnest($1::text[]) AS songs(song_id)""",
            calibrated, cached_cid,
        )
    try:
        await music_lyrics_offset.record_playback_lyrics(
            pool, played_id, {"synced": True, "lines": played, "source": "navidrome"}, played_cid,
        )
        pending = await music_lyrics_offset.pending_align(pool, catalog, boost_map={played_id: 1}, limit=6)

        assert (pending["total"], pending["done"], pending["left"]) == (65, 24, 41)
        played_item, *cache_items = pending["items"]
        assert len(cache_items) == 5
        assert (played_item["id"], played_item["cid"], played_item["lines"]) == (played_id, played_cid, played)
        for item in cache_items:
            assert item["id"] in cached_ids[24:]
            assert item["cid"] == cached_cid
            assert item["lines"] == [{"t": line["t"], "text": line["text"]} for line in cached]
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_lyrics_playback WHERE song_id = $1", played_id)
            await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id = ANY($1::text[])", calibrated)
            await conn.execute("DELETE FROM music_lyrics_cache WHERE song_id = ANY($1::text[])", song_ids)


@pytest.mark.asyncio(loop_scope="session")
async def test_lyrics_offset_http_routes(client, pool):
    try:
        r = client.post("/api/music/lyrics/s-http-1/offset", json={"offset_ms": 400, "cid": "cid-1"}, headers=client.h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["offset_ms"] == 400 and body["offset_source"] == "user"

        # 坏参数报 400
        bad = client.post("/api/music/lyrics/s-http-1/offset", json={"offset_ms": "nope"}, headers=client.h)
        assert bad.status_code == 400

        # align/put 校验
        r2 = client.put("/api/music/lyrics/align/s-http-2", json={
            "cid": "cid-2", "audio_size": 999, "offset_ms": -350, "confidence": 0.88, "matched_lines": 5, "model": "test-v2", "status": "ok",
        }, headers=client.h)
        assert r2.status_code == 200, r2.text
        assert r2.json()["applied"] is True and r2.json()["offset_ms"] == -350

        # pending 正常返回结构
        rp = client.get("/api/music/lyrics/align/pending?urls=0&limit=5", headers=client.h)
        assert rp.status_code == 200, rp.text
        assert "songs" in rp.json() and "left" in rp.json()
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id IN ('s-http-1', 's-http-2')")


def test_audio_credentials_are_used_by_python_and_not_passed_to_ffmpeg(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace

    mod = _load_align_module()
    raw = b"the local audio"
    key = "test-collector-key"
    url = "https://hakoniwa.test/api/music/lyrics/align/song/audio"
    requests = []

    def fetch(req, *, timeout):
        requests.append(req)
        return io.BytesIO(raw)

    def ffmpeg(args, **kwargs):
        assert key not in " ".join(args)
        source = Path(args[args.index("-i") + 1])
        assert source.is_file() and source.read_bytes() == raw
        Path(args[-1]).write_bytes(b"\0" * 16_000)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(mod.urllib.request, "urlopen", fetch)
    monkeypatch.setattr(mod.subprocess, "run", ffmpeg)
    mod.extract_clip_wav(url, "test-agent", 15.0, 55.0, str(tmp_path / "clip.wav"), auth_key=key)
    assert len(requests) == 1 and requests[0].full_url == url
    assert requests[0].get_header("Authorization") == f"Bearer {key}"
    assert "Authorization" not in requests[0].headers  # urllib 不把这类头带到重定向


@pytest.mark.asyncio(loop_scope="session")
async def test_calibration_uses_the_lines_actually_served_to_the_player(client, pool, monkeypatch):
    import httpx
    from test_music import PASSWORD

    sid = "local-playback-cid"
    cached = [{"t": 1000 * i, "text": f"缓存歌词第{i}句"} for i in range(6)]
    local = [{"t": 1700 * i, "text": f"曲库歌词第{i}句"} for i in range(6)]
    old_cid = music_media.lyric_id({"lines": cached})
    assert client.post("/api/music/config", json={
        "url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD,
    }, headers=client.h).status_code == 200

    lyric_reads = []

    def navidrome(req):
        if req.url.path.endswith("/getLyricsBySongId"):
            lyric_reads.append(req.url.params["id"])
            return client.gw.ok(lyricsList={"structuredLyrics": [{
                "synced": True, "line": [{"start": ln["t"], "value": ln["text"]} for ln in local],
            }]})
        return client.gw.handler(req)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(navidrome))
    monkeypatch.setattr(server.state, "settings", server.state.settings.model_copy(update={"navidrome_db": "test.db"}))
    monkeypatch.setattr(music_audio, "library_catalog", lambda *_: [{"id": sid, "size": 200}])
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id,synced,lines,source,note,checked_at,expires_at,fmt)
               VALUES($1,true,$2,'amll','',now(),now()+interval '1 day',$3)""", sid, cached, music_media.LYRICS_FMT,
        )
    try:
        await music_lyrics_offset.save_auto_offset(
            pool, sid, cid=old_cid, audio_size=200, offset_ms=500, model="faster-whisper-small-v2",
        )
        cached_pending = client.get("/api/music/lyrics/align/pending?urls=0", headers=client.h).json()
        assert (cached_pending["total"], cached_pending["done"], cached_pending["left"]) == (1, 1, 0)
        assert lyric_reads == []

        played = client.get(f"/api/music/lyrics/{sid}").json()
        assert played["source"] == "navidrome" and played["cid"] != old_cid and played["offset_ms"] == 0

        pending = client.get("/api/music/lyrics/align/pending?urls=0", headers=client.h).json()
        assert (pending["total"], pending["done"], pending["left"]) == (1, 0, 1)
        [item] = pending["songs"]
        assert item["cid"] == played["cid"] and item["lines"] == local
        assert lyric_reads == [sid]

        saved = client.put(f"/api/music/lyrics/align/{sid}", headers=client.h, json={
            "cid": item["cid"], "audio_size": 200, "offset_ms": 420, "confidence": 0.9, "matched_lines": 6,
            "model": "faster-whisper-small-v2",
        }).json()
        assert saved["applied"] is True
        assert client.get(f"/api/music/lyrics/{sid}").json()["offset_ms"] == 420
        assert client.get("/api/music/lyrics/align/pending?urls=0", headers=client.h).json()["done"] == 1
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id=$1", sid)
            await conn.execute("DELETE FROM music_lyrics_playback WHERE song_id=$1", sid)


@pytest.mark.asyncio
@pytest.mark.parametrize("offset,expected", [(600, 400), (-200, 1200)])
async def test_structured_lyrics_offset_applies_to_start_and_end(offset, expected):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    payload = {"lyricsList": {"structuredLyrics": [{"offset": offset, "synced": True,
               "line": [{"start": 1000, "end": 2250, "value": "歌声"}]}]}}
    out = await music.Client.lyrics(SimpleNamespace(call=AsyncMock(return_value=payload)), "song")
    assert out["lines"] == [{"t": expected, "d": 1250, "text": "歌声"}]


def test_yrc_offset_at_end_applies_to_whole_document():
    out = music_media.parse_yrc_text("[1000,400](1000,200,0)第(1200,200,0)一\n[2000,400]第二\n[offset:500]")
    assert [line["t"] for line in out["lines"]] == [500, 1500]
    assert out["lines"][0]["w"][1][0] == 200


@pytest.mark.asyncio
async def test_short_edit_cannot_follow_full_recording_even_on_cache_hit(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    doc = {"source": "lrclib", "synced": True, "lines": [
        {"t": 18000, "text": "第一句"}, {"t": 195000, "text": "副歌", "sub": "译文"},
        {"t": 222000, "text": "最后一行", "d": 1900}]}
    monkeypatch.setattr(music_media, "_resolve_lyrics_impl", AsyncMock(return_value=doc))
    monkeypatch.setattr(music, "song_file_info", lambda *a: SimpleNamespace(duration=127))
    async def get():
        return await music_media.resolve_lyrics(None, None, "short", settings=SimpleNamespace(navidrome_db="db"))
    result = await get()
    assert not result["synced"] and result["lines"][1]["sub"] == "译文"
    assert all(line["t"] is None and "d" not in line for line in result["lines"])
    doc["source"] = "user"
    assert (await get())["synced"]
    doc["source"] = "lrclib"
    doc["lines"][1]["text"] = ""
    doc["lines"][2]["text"] = "-END-"
    assert (await get())["synced"]


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_v1_auto_offset_ignored_and_requeued(pool):
    lines = [{"t": 1000 * i, "text": f"旧偏移测试第{i}句", "d": 800} for i in range(1, 7)]
    cid = music_media.lyric_id({"lines": lines})
    s_auto, s_user = "s-legacy-v1-auto", "s-legacy-v1-user"
    catalog = [
        {"id": s_auto, "title": "旧自动偏移", "album": "翻唱专辑 (Cover)", "size": 300},
        {"id": s_user, "title": "手调偏移", "album": "正式专辑", "size": 400},
    ]
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id = ANY($1::text[])", [s_auto, s_user])
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
               VALUES ($1, true, $3::jsonb, 'netease', '原唱词', now(), now() + interval '10 days', 7),
                      ($2, true, $3::jsonb, 'petitlyrics', '', now(), now() + interval '10 days', 7)
               ON CONFLICT (song_id) DO UPDATE SET lines=EXCLUDED.lines, synced=true, note=EXCLUDED.note""",
            s_auto, s_user, lines,
        )
    try:
        await music_lyrics_offset.save_auto_offset(
            pool, s_auto, cid=cid, audio_size=300, offset_ms=1870, confidence=0.74, matched_lines=3,
            model="faster-whisper-small", status="ok",
        )
        await music_lyrics_offset.set_user_offset(pool, s_user, 570, cid=cid)
        async with pool.acquire() as conn:
            await conn.execute("UPDATE music_lyrics_offset SET model='faster-whisper-small' WHERE song_id=$1", s_user)

        assert await music_lyrics_offset.get_offset(pool, s_auto, cid=cid) == {
            "offset_ms": 0, "offset_source": "", "offset_confidence": 0.0,
        }
        assert await music_lyrics_offset.get_offset(pool, s_user, cid=cid) == {
            "offset_ms": 570, "offset_source": "user", "offset_confidence": 1.0,
        }
        pend = await music_lyrics_offset.pending_align(pool, catalog, limit=10)
        assert (pend["total"], pend["done"], pend["left"]) == (2, 1, 1)
        assert len(pend["items"]) == 1 and pend["items"][0]["id"] == s_auto
        assert pend["items"][0]["album"] == "翻唱专辑 (Cover)"
        assert pend["items"][0]["note"] == "原唱词"
        assert pend["items"][0]["has_words"] is True
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_lyrics_offset WHERE song_id = ANY($1::text[])", [s_auto, s_user])
            await conn.execute("DELETE FROM music_lyrics_cache WHERE song_id = ANY($1::text[])", [s_auto, s_user])


def test_align_refines_pre_onset_stretch_and_protects_strict_studio_tracks():
    import numpy as np

    mod = _load_align_module()
    # 1) 模拟《愛属性》前导静音（8.4s..8.98s 静音，9.00s 开口）+ Whisper 首字向前虚拉吞入静音
    sr = 16000
    pcm = np.full(sr * 24, 0.004, dtype=np.float32)
    t_axis = np.arange(sr * 24, dtype=np.float32) / sr
    voice_mask = (
        ((t_axis >= 9.00) & (t_axis <= 10.60))
        | ((t_axis >= 11.40) & (t_axis <= 12.80))
        | ((t_axis >= 13.80) & (t_axis <= 15.20))
        | ((t_axis >= 16.20) & (t_axis <= 17.60))
        | ((t_axis >= 18.60) & (t_axis <= 20.10))
    )
    pcm[voice_mask] = 0.25 * np.sin(2 * np.pi * 440.0 * t_axis[voice_mask])

    lines_cover = [
        {"t": 10430, "text": "alpha bravo charlie"},
        {"t": 12830, "text": "delta echo foxtrot"},
        {"t": 15230, "text": "golf hotel india"},
        {"t": 17630, "text": "juliet kilo lima"},
        {"t": 20030, "text": "mike november oscar"},
    ]
    raw_words = [
        # 首字被向前虚拉 440ms（真实声学起音在 9000ms，偏移应约 +1430ms，而非旧版 +1870ms）
        (8560, 9420, "alpha"), (9420, 9950, "bravo"), (9950, 10580, "charlie"),
        (10960, 11820, "delta"), (11820, 12300, "echo"), (12300, 12780, "foxtrot"),
        (13360, 14220, "golf"), (14220, 14700, "hotel"), (14700, 15180, "india"),
        (15760, 16620, "juliet"), (16620, 17100, "kilo"), (17100, 17580, "lima"),
        (18160, 19020, "mike"), (19020, 19500, "november"), (19500, 20050, "oscar"),
    ]
    refined = mod.refine_word_timings(raw_words, pcm=pcm, base_ms=0, lang="en")
    assert refined[0][0] >= 8900, f"应剪掉前导静音虚拉：{refined[0]}"
    est_cover = mod.estimate_offset_from_words(lines_cover, refined, lang="en")
    assert est_cover["status"] == "ok"
    assert 1300 <= est_cover["offset_ms"] <= 1520, f"起音纠偏后应贴近真实母带差 +1430ms：{est_cover}"

    # 2) 模拟严格同版逐字歌（如《ロマンチックウェディング》）：首字被 Whisper 前拉 370ms，应受保护归零 0ms
    lines_studio = [
        {"t": 10000, "d": 3200, "text": "hello world tonight"},
        {"t": 15000, "d": 3200, "text": "walking down the street"},
        {"t": 20000, "d": 3200, "text": "waiting for the light"},
        {"t": 25000, "d": 3200, "text": "singing out melody"},
        {"t": 30000, "d": 3200, "text": "dreams will never fade"},
    ]
    words_studio = [
        (9630, 10650, "hello"), (10750, 11700, "world"), (11800, 13000, "tonight"),
        (14630, 15700, "walking"), (15700, 16400, "down"), (16400, 17000, "the"), (17000, 18100, "street"),
        (19630, 20700, "waiting"), (20700, 21400, "for"), (21400, 22000, "the"), (22000, 23100, "light"),
        (24630, 25750, "singing"), (25750, 26700, "out"), (26700, 28100, "melody"),
        (29630, 30700, "dreams"), (30700, 31400, "will"), (31400, 32200, "never"), (32200, 33100, "fade"),
    ]
    refined_studio = mod.refine_word_timings(words_studio, lang="en")
    est_studio = mod.estimate_offset_from_words(
        lines_studio, refined_studio, lang="en", strict_same_version=True, has_words=True,
    )
    assert est_studio["status"] == "ok" and est_studio["offset_ms"] == 0, f"严格同版逐字歌不应受 ASR 首字前拉污染：{est_studio}"
