"""iPhone 阅读 100 分后端底座回归测试（2026-12-09）。

覆盖：
1. 分端排版偏好隔离（ios / web 物理参数互不覆盖，语义参数跨端共享）；
2. 跨端离线进度冲突防倒退（旧 client_updated_at 保留阅读时长但不倒退位置，返回 position_conflict + remote_state）；
3. 书架元数据编辑、自定义封面上传、多维度排序；
4. 整本离线助读包（严格遵守防剧透围栏）；
5. 跨书全局笔记搜索、Markdown 导出与阅读统计；
6. Fish Audio TTS（经 HG 网关免费模型 s3-pro-free + 磁盘缓存命中 + 付费模型拒绝 + 声线收藏）；
7. 手机端离线词典 gzip 打包与 ETag 304；
8. FB2 章节文本提取。
"""

from __future__ import annotations

import gzip
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from starlette.testclient import TestClient

from hakoniwa import books, reading_dict, reading_extras, reading_tts, server
from hakoniwa.seal import Sealer

ORIGIN = "http://testserver"


def _make_epub(path: Path, title: str = "测试书") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>",
        )
        z.writestr(
            "OEBPS/content.opf",
            f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title>'
            f'<dc:identifier id="uid">urn:test:m100</dc:identifier><dc:language>ja</dc:language></metadata>'
            f'<manifest><item id="c0" href="c0.xhtml" media-type="application/xhtml+xml"/>'
            f'<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            f'<spine page-progression-direction="rtl"><itemref idref="c0"/><itemref idref="c1"/></spine></package>',
        )
        z.writestr(
            "OEBPS/c0.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>権力者の媚びを帯びた微笑を見て、私は遠慮なく立ち去った。</p></body></html>',
        )
        z.writestr(
            "OEBPS/c1.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>第二章では意外な真犯人が姿を現す。</p></body></html>',
        )
    return path


@pytest_asyncio.fixture(loop_scope="session")
async def clean_m100(pool, clean):
    async with pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE book_downloads, cognitive_lexicon_items, cognitive_grammar_items, "
            "cognitive_concepts, cognitive_observations RESTART IDENTITY CASCADE"
        )
        await conn.execute("DELETE FROM settings WHERE key IN ('books.tts_voices', 'books.tts_defaults', 'books.tts_pronunciations', 'llm.base_url', 'llm.api_key', 'llm.enabled') OR key LIKE 'books.tts_cast.%'")


@pytest.mark.asyncio(loop_scope="session")
async def test_client_split_prefs_and_progress_conflict_guard(pool, clean_m100, settings, tmp_path):
    s = settings.model_copy(update={"books_dir": str(tmp_path / "books"), "dev_owner": True})
    ep = _make_epub(tmp_path / "split.epub", "分端测试")
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            up = await books.import_upload(conn, fh, "split.epub", actor="owner", settings=s)
        bid = up["book"]["id"]
        t1 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        t2 = t1 + timedelta(minutes=10)

        # Web 先读到 45%，字号 120%，暖黑主题
        await books.save_reading(
            conn, bid, cfi="epubcfi(/6/4!/4/2)", fraction=0.45, chapter_title="第二章",
            session_seconds=120, client="web",
            prefs={"theme": "night", "font": 120, "margin": "wide", "furiganaMode": "smart"},
            client_updated_at=t2, now=t2,
        )
        # iOS 用更早的离线时间戳（t1）补传进度 10% + 60 秒 + 手机物理偏好 font=95/narrow
        res = await books.save_reading(
            conn, bid, cfi="epubcfi(/6/2!/4/2)", fraction=0.10, chapter_title="第一章",
            session_seconds=60, client="ios",
            prefs={"theme": "night", "font": 95, "margin": "narrow", "pageTransition": "curl"},
            client_updated_at=t1, now=t2 + timedelta(seconds=5),
        )
        assert res["position_conflict"] is True
        assert res["remote_state"]["cfi"] == "epubcfi(/6/4!/4/2)"
        assert res["state"]["cfi"] == "epubcfi(/6/4!/4/2)"  # 未被旧进度倒退覆盖
        assert res["state"]["total_seconds"] == 180          # 但离线阅读时长照常累加

        ios_read = await books.get_reading(conn, bid, client="ios")
        web_read = await books.get_reading(conn, bid, client="web")
        assert ios_read["state"]["prefs"]["font"] == 95
        assert ios_read["state"]["prefs"]["margin"] == "narrow"
        assert ios_read["state"]["prefs"]["theme"] == "night"
        assert web_read["state"]["prefs"]["font"] == 120
        assert web_read["state"]["prefs"]["margin"] == "wide"

        # 显式 force_position=True 时可主动覆盖
        forced = await books.save_reading(
            conn, bid, cfi="epubcfi(/6/2!/4/2)", fraction=0.10, chapter_title="第一章",
            client="ios", client_updated_at=t1, force_position=True, now=t2 + timedelta(seconds=10),
        )
        assert forced["position_conflict"] is False
        assert forced["state"]["cfi"] == "epubcfi(/6/2!/4/2)"


@pytest.mark.asyncio(loop_scope="session")
async def test_short_interval_base_cfi_conflict_and_highlight_idempotency(pool, clean_m100, settings, tmp_path):
    """批次 C：短间隔（<30s）/ 时钟偏差下靠 base_cfi 拦下静默覆盖；划线重复补传幂等不造重复条。"""
    s = settings.model_copy(update={"books_dir": str(tmp_path / "books_batch_c"), "dev_owner": True})
    ep = _make_epub(tmp_path / "batch_c.epub", "批次C测试")
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            up = await books.import_upload(conn, fh, "batch_c.epub", actor="owner", settings=s)
        bid = up["book"]["id"]
        t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)

        # 初始两端都在 A
        await books.save_reading(
            conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.10, chapter_title="第一章",
            session_seconds=30, client="ios", client_updated_at=t0, now=t0,
        )
        # iPhone 推进到 B
        await books.save_reading(
            conn, bid, cfi="epubcfi(/6/4!/4/2/1:12)", fraction=0.55, chapter_title="第二章",
            session_seconds=20, client="ios", base_cfi="epubcfi(/6/2!/4/2/1:0)",
            client_updated_at=t0 + timedelta(seconds=5), now=t0 + timedelta(seconds=5),
        )
        # Mac 仅 2 秒后（甚至设备时钟偏快 5 分钟）拿着旧基线 A 上报 C -> 必须触发 position_conflict，且累加本次时长
        conflict = await books.save_reading(
            conn, bid, cfi="epubcfi(/6/2!/4/2/1:40)", fraction=0.20, chapter_title="第一章",
            session_seconds=15, client="mac", base_cfi="epubcfi(/6/2!/4/2/1:0)",
            client_updated_at=t0 + timedelta(minutes=5), now=t0 + timedelta(seconds=7),
        )
        assert conflict["position_conflict"] is True
        assert conflict["remote_state"]["cfi"] == "epubcfi(/6/4!/4/2/1:12)"
        assert conflict["state"]["cfi"] == "epubcfi(/6/4!/4/2/1:12)"
        assert conflict["state"]["total_seconds"] == 65

        # 显式 force_position=True 时可主动覆盖
        forced = await books.save_reading(
            conn, bid, cfi="epubcfi(/6/2!/4/2/1:40)", fraction=0.20, chapter_title="第一章",
            session_seconds=5, client="mac", base_cfi="epubcfi(/6/2!/4/2/1:0)",
            force_position=True, client_updated_at=t0 + timedelta(seconds=9), now=t0 + timedelta(seconds=9),
        )
        assert forced["position_conflict"] is False
        assert forced["state"]["cfi"] == "epubcfi(/6/2!/4/2/1:40)"
        assert forced["state"]["total_seconds"] == 70

        # 离线重试重复提交同一划线：返回同一个 id，数据库仍只有一条，且不覆盖后写上的想法
        h1 = await books.add_highlight(
            conn, bid, cfi="epubcfi(/6/2!/4/2,/1:0,/1:6)", quote="権力者の媚び",
            chapter_title="第一章", color="amber",
        )
        assert h1["created"] is True
        await books.update_highlight(conn, bid, h1["highlight"]["id"], note="离线后补的想法")
        h2 = await books.add_highlight(
            conn, bid, cfi="epubcfi(/6/2!/4/2,/1:0,/1:6)", quote="権力者の媚び",
            note="", chapter_title="第一章", color="amber",
        )
        assert h2["created"] is False
        assert h2["highlight"]["id"] == h1["highlight"]["id"]
        assert h2["highlight"]["note"] == "离线后补的想法"
        reading = await books.get_reading(conn, bid, client="mac")
        assert len(reading["highlights"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_shelf_meta_cover_notes_stats_bundle_and_fb2(pool, clean_m100, settings, tmp_path):
    s = settings.model_copy(update={"books_dir": str(tmp_path / "books2"), "dev_owner": True})
    ep = _make_epub(tmp_path / "kinkaku.epub", "原书名")
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            up = await books.import_upload(conn, fh, "kinkaku.epub", actor="owner", settings=s)
        bid = up["book"]["id"]

        meta = await reading_extras.update_book_metadata(
            conn, bid, title="金閣寺（精校版）", authors="三島由紀夫", reading_status="reading", tags=["日本文学", "重读"],
        )
        assert meta["book"]["title"] == "金閣寺（精校版）"
        assert meta["book"]["reading_status"] == "reading"
        assert meta["book"]["shelf_tags"] == ["日本文学", "重读"]

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        cov = await reading_extras.save_custom_cover(conn, bid, png_bytes, settings=s)
        assert cov["media_type"] == "image/png"
        cov_path, cov_mime = await books.book_cover(conn, bid, settings=s)
        assert cov_path.is_file() and cov_mime == "image/png"

        await books.add_highlight(conn, bid, cfi="epubcfi(/6/2!/4/2,/1:0,/1:6)", quote="権力者の媚び", note="注意施事方向", chapter_title="第一章")
        await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2)", fraction=0.25, session_seconds=300, client="ios")

        notes = await reading_extras.list_all_notes(conn, query="施事")
        assert notes["count"] == 1
        md = reading_extras.render_notes_markdown(notes["notes"])
        assert "《金閣寺（精校版）》" in md and "注意施事方向" in md

        stats = await reading_extras.reading_stats(conn, days=14)
        assert stats["total_seconds"] >= 300
        assert stats["streak_days"] >= 1
        assert len(stats["daily"]) == 14

        bundle = await reading_extras.build_book_enhancement_bundle(conn, bid, settings=s)
        assert bundle["ok"] is True and bundle["chapter_count"] >= 2

    fb2_path = tmp_path / "sample.fb2"
    fb2_path.write_text(
        '<?xml version="1.0" encoding="utf-8"?><FictionBook><body>'
        '<section><title><p>序章</p></title><p>这是一段用于校验 FB2 提取的中文测试段落。</p></section>'
        '</body></FictionBook>',
        encoding="utf-8",
    )
    ext_res = books.extract_book_chapters(fb2_path, ext="fb2", title="FB2样例")
    assert len(ext_res["chapters"]) == 1
    assert "序章" in ext_res["chapters"][0]["chapter_title"]


@pytest.mark.asyncio(loop_scope="session")
async def test_fish_audio_tts_cache_and_mobile_dict_gzip(pool, clean_m100, settings, tmp_path):
    dict_dir = tmp_path / "dicts"
    dict_dir.mkdir(parents=True, exist_ok=True)
    fake_db = dict_dir / reading_dict.DICT_DB_FILENAME
    reading_dict.set_dicts_dir_override(dict_dir)
    try:
        s = settings.model_copy(update={"books_dir": str(tmp_path / "books3"), "reading_dicts_dir": str(dict_dir), "dev_owner": True})
        sealer = Sealer(s.seal_key.get_secret_value())
        calls: list[dict] = []

        def fake_gateway(req: httpx.Request) -> httpx.Response:
            assert req.url.path.endswith("/v1/audio/speech")
            body = json.loads(req.content)
            calls.append(body)
            return httpx.Response(200, content=b"ID3" + b"\xff\xfb\x90\x00" * 100, headers={"content-type": "audio/mpeg"})

        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO settings(key, value, updated_by) VALUES ('llm.base_url', 'https://service.example.com/v1', 'test'), "
                "('llm.api_key', $1, 'test') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                sealer.seal("sk-test-hg-key"),
            )
            p1, mime1, hit1 = await reading_tts.synthesize_book_tts(
                conn, sealer, text="金閣は美しい。", model="s3-pro-free", voice="ref_abc",
                settings=s, transport=httpx.MockTransport(fake_gateway),
            )
            assert hit1 is False and mime1 == "audio/mpeg" and p1.is_file()
            assert len(calls) == 1 and calls[0]["model"] == "s3-pro-free" and calls[0]["reference_id"] == "ref_abc"
            assert calls[0]["temperature"] == 0.45 and calls[0]["condition_on_previous_chunks"] is True

            p2, _, hit2 = await reading_tts.synthesize_book_tts(
                conn, sealer, text="金閣は美しい。", model="s3-pro-free", voice="ref_abc",
                settings=s, transport=httpx.MockTransport(fake_gateway),
            )
            assert hit2 is True and p2 == p1 and len(calls) == 1  # 二次必命中磁盘缓存

            # 整段微软极稳播音（edge-neural）含精确 SentenceBoundary 句级时间轴 + 二次缓存命中保留 timings
            edge_calls: list[tuple[str, str]] = []

            async def fake_edge(text: str, voice: str):
                edge_calls.append((text, voice))
                return b"ID3" + b"\xff\xfb\x90\x00" * 120, [
                    (100, 1900, "幼時から父は、私によく金閣のことを語った。"),
                    (1950, 4200, "京都の秋は静かだった。"),
                    (4250, 6400, "池の水面に楼閣が映る。"),
                ]

            sents = ["幼時から父は、私によく金閣のことを語った。", "京都の秋は静かだった。", "池の水面に楼閣が映る。"]
            er1 = await reading_tts.synthesize_book_tts_chunk(
                conn, sealer, text="\n".join(sents), sentences=sents,
                model="edge-neural", voice="ja-JP-NanamiNeural",
                settings=s, edge_synthesizer=fake_edge,
            )
            assert er1.provider == "edge-neural" and er1.cache_hit is False and len(er1.timings) == 3
            assert er1.timings[0][0] == 0 and abs(er1.timings[0][1] - 1900) <= 60
            assert er1.timings[0][1] == er1.timings[1][0] and er1.timings[1][1] == er1.timings[2][0]
            assert er1.timings[2][1] == er1.duration_ms and er1.duration_ms >= 6400

            er2 = await reading_tts.synthesize_book_tts_chunk(
                conn, sealer, text="\n".join(sents), sentences=sents,
                model="edge-neural", voice="ja-JP-NanamiNeural",
                settings=s, edge_synthesizer=fake_edge,
            )
            assert er2.cache_hit is True and er2.timings == er1.timings and len(edge_calls) == 1

            prev = await reading_tts.synthesize_voice_preview(
                model="edge-neural", voice="zh-CN-XiaoxiaoNeural", settings=s, edge_synthesizer=fake_edge,
            )
            assert prev.provider == "edge-neural" and prev.path.is_file()

            with pytest.raises(reading_tts.BookTTSError):
                await reading_tts.synthesize_book_tts(conn, sealer, text="测试", model="s1-paid", settings=s)

            v_list = await reading_tts.list_tts_voices(conn)
            assert "edge-neural" in v_list["models"]
            assert len(v_list["edge_voices"]) >= 6
            assert all(v["sample_audio"].startswith("/api/books/tts/preview") for v in v_list["edge_voices"])

            v_added = await reading_tts.save_tts_voice(
                conn,
                action="add",
                voice_id="https://fish.audio/m/abcdef0123456789abcdef0123456789/",
                name="日文朗读女声",
                lang="ja",
            )
            matched = [v for v in v_added["voices"] if v["reference_id"] == "abcdef0123456789abcdef0123456789"]
            assert len(matched) == 1 and matched[0]["id"] == matched[0]["reference_id"]
            assert any(v["builtin"] and v["reference_id"] for v in v_added["voices"])
            v_del = await reading_tts.save_tts_voice(conn, action="delete", voice_id="abcdef0123456789abcdef0123456789")
            assert not any(v["reference_id"] == "abcdef0123456789abcdef0123456789" for v in v_del["voices"])

            def fake_catalog(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json={"items": [{
                    "_id": "11112222333344445555666677778888",
                    "title": "落ち着いた朗読",
                    "description": "gentle narrator", "tags": ["Calm", "narration"],
                    "languages": ["ja"],
                    "samples": [{"audio": "https://platform.r2.fish.audio/task/sample.mp3"}],
                }]})

            cat = await reading_tts.search_tts_catalog(query="", lang="ja", transport=httpx.MockTransport(fake_catalog))
            assert cat["ok"] is True
            assert cat["voices"][0]["tags"] == ["calm", "narration"]
            assert cat["voices"][0]["reference_id"] == "11112222333344445555666677778888"
            assert cat["voices"][0]["sample_audio"].endswith("sample.mp3")

        # The gzip fixture is opaque bytes, not a dictionary for the speech tokenizer.
        fake_db.write_bytes(b"SQLite format 3\x00" + b"test-dict-payload" * 512)
        gz = await reading_extras.ensure_mobile_dict_gzip(s)
        assert gz.is_file()
        assert gzip.decompress(gz.read_bytes()) == fake_db.read_bytes()
    finally:
        reading_dict.set_dicts_dir_override(None)


def test_audio_pause_valley_alignment_snaps_to_real_breath():
    """PyAV 能量包络应能将句间切点捕捉到真实气口停顿谷值，并保证严格单调覆盖全长。"""
    import io
    import math
    import struct
    import wave

    sr = 8000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        # 0..800ms 语音、800..1150ms 真实停顿、1150..2200ms 第二句语音
        for i in range(int(sr * 2.2)):
            t = i / sr
            amp = 0 if 0.80 <= t <= 1.15 else int(12000 * math.sin(2 * math.pi * 240 * t))
            frames.extend(struct.pack("<h", amp))
        wf.writeframes(bytes(frames))
    dur_ms, timings = reading_tts._align_audio_timings(
        buf.getvalue(),
        ["第一句内容稍微长一点以便对比对齐效果。", "第二句紧接着出现并且继续朗读完整段落。"],
    )
    assert 2150 <= dur_ms <= 2250
    assert len(timings) == 2
    assert timings[0][0] == 0 and timings[1][1] == dur_ms
    assert timings[0][1] == timings[1][0]
    assert 780 <= timings[0][1] <= 1170


def test_books_core_speech_sanitization_strips_footnotes_and_academic_glosses():
    """books-core.js 听书文本净化必须剔除脚标、卷页码夹注与中文书内纯外文原词夹注，同时保留正常语义括号与英文书。"""
    import subprocess
    from pathlib import Path

    core_js = Path(__file__).resolve().parents[1] / "hakoniwa" / "static" / "space" / "books-core.js"
    script = (
        f"import assert from 'node:assert/strict';\n"
        f"import {{ sanitizeTextForSpeech }} from {json.dumps(str(core_js))};\n"
        "const cases = [\n"
        "  ['简直说也说不清。（I.170）[1]', '简直说也说不清。'],\n"
        "  ['自然人[6]，而这与其说是上帝的恩典。', '自然人，而这与其说是上帝的恩典。'],\n"
        "  ['孤独者渴望他的社会①，也渴望自由②。', '孤独者渴望他的社会，也渴望自由。'],\n"
        "  ['破绽百出（I.212, 215, 221）。', '破绽百出。'],\n"
        "  ['礼拜五（I.211, II.28，比较I.232-4）。', '礼拜五。'],\n"
        "  ['内心的巨大舒适（Comfort within, I.129，比较I.189）。', '内心的巨大舒适。'],\n"
        "  ['“绝望之岛”（Island of despair）。', '“绝望之岛”。'],\n"
        "  ['鲁滨逊并没有（也不想）成为野蛮人。', '鲁滨逊并没有（也不想）成为野蛮人。'],\n"
        "  ['乔治·奥威尔在（1984）中描绘了极权世界。', '乔治·奥威尔在（1984）中描绘了极权世界。'],\n"
        "  ['（“拯救他的灵魂。”I.220）', '（“拯救他的灵魂。”）'],\n"
        "  ['（参见II.23-25：“饥饿不认识亲戚朋友”）', '（“饥饿不认识亲戚朋友”）'],\n"
        "  ['He walked quietly to the harbor (near the old pier) at dawn.', 'He walked quietly to the harbor (near the old pier) at dawn.'],\n"
        "  ['***', ''],\n"
        "];\n"
        "for (const [inp, exp] of cases) assert.equal(sanitizeTextForSpeech(inp), exp);\n"
    )
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_http_routes_smoke_with_testclient(settings, tmp_path):
    """确认所有新增路由在 Starlette 正确挂载且权限闸门生效。"""
    s = settings.model_copy(update={"books_dir": str(tmp_path / "books_http"), "dev_owner": True})
    app = server.build_app(s)
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    for expected in (
        "/api/books/notes",
        "/api/books/stats",
        "/api/books/dict/status",
        "/api/books/dict/mobile",
        "/api/books/tts/voices",
        "/api/books/tts/catalog",
        "/api/books/tts/preview",
        "/api/books/tts/defaults",
        "/api/books/tts/pronunciations",
        "/api/books/{book_id:int}/tts/synthesize",
        "/api/books/{book_id:int}/tts/script",
        "/api/books/{book_id:int}/tts/cast",
        "/api/books/{book_id:int}/tts/chapter",
        "/api/books/{book_id:int}/enhancements/bundle",
    ):
        assert expected in paths


def test_curated_voice_presets_and_cast_allocator():
    """核验 57 款实测 Fish 声线与 8 款微软声线结构完整、不带会过期的 R2 签名，且多角色配音不撞声线。"""
    from hakoniwa import reading_tts_presets

    fish = reading_tts_presets.DEFAULT_VOICE_PRESETS
    edge = reading_tts_presets.EDGE_VOICE_PRESETS
    non_default = [v for v in fish if v["reference_id"]]
    assert len(non_default) == 57
    assert len({v["reference_id"] for v in non_default}) == 57
    assert len(edge) == 8
    for v in non_default:
        assert v["sample_audio"] == f"/api/books/tts/preview?model=fish-audio&voice={v['reference_id']}"
        assert "X-Amz-Expires" not in v["sample_audio"]
        assert v["category"] in ("anime", "narration", "supporting")
        assert v["gender"] in ("female", "male", "neutral")

    narrator = "0089dce5fefb4c6ba9b9f2f0debe1ddc"  # 落ち着いた女性
    assigned = reading_tts_presets.assign_cast_voices(
        speakers=[
            {"name": "ボッコちゃん", "gender": "female", "archetype": "female_calm"},
            {"name": "マスター", "gender": "male", "archetype": "male_mature"},
            {"name": "若い客", "gender": "male", "archetype": "male_young"},
        ],
        lang="ja",
        engine="fish-audio",
        narrator_voice=narrator,
        existing_cast={"マスター": "d738c70d206149e69f8e3b6fc8af9d96"},
        preferred_pool=["5a7a3dec0d9c415db57e9a7ce2ecee51"],
    )
    assert assigned["マスター"] == "d738c70d206149e69f8e3b6fc8af9d96"
    assert assigned["ボッコちゃん"] == "5a7a3dec0d9c415db57e9a7ce2ecee51"
    assert assigned["若い客"] not in {narrator, assigned["マスター"], assigned["ボッコちゃん"]}
    assert len(set(assigned.values())) == 3
    natural = reading_tts_presets.assign_cast_voices(
        [{"name": "娘", "gender": "female", "archetype": "female_gentle", "natural": True}],
        narrator_voice=narrator)
    assert next(v["category"] for v in fish if v["id"] == natural["娘"]) == "narration"


@pytest.mark.asyncio
async def test_fish_voice_preview_fetches_and_caches(settings, tmp_path):
    """Fish 音色试听通过服务端拉取最新样音并永久落盘缓存，二次命中零外网请求。"""
    s = settings.model_copy(update={"books_dir": str(tmp_path / "books_prev")})
    calls = {"meta": 0, "audio": 0}
    vid = "ccdb58867c584a329a38a7bf44243b73"
    fake_mp3 = b"ID3" + b"\x00" * 400

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.fish.audio":
            calls["meta"] += 1
            return httpx.Response(200, json={"samples": [{"audio": "https://r2.example/sample.mp3"}]})
        calls["audio"] += 1
        return httpx.Response(200, content=fake_mp3, headers={"content-type": "audio/mpeg"})

    transport = httpx.MockTransport(handler)
    r1 = await reading_tts.synthesize_voice_preview(model="fish-audio", voice=vid, settings=s, transport=transport)
    assert r1.cache_hit is False
    assert r1.path.read_bytes() == fake_mp3
    assert calls == {"meta": 1, "audio": 1}

    r2 = await reading_tts.synthesize_voice_preview(model="fish-audio", voice=vid, settings=s, transport=transport)
    assert r2.cache_hit is True
    assert calls == {"meta": 1, "audio": 1}


@pytest.mark.asyncio(loop_scope="session")
async def test_chapter_tts_script_cast_persistence_and_defaults(pool, clean_m100, settings, tmp_path):
    """覆盖单章分角 LLM + 磁盘缓存 + 跨章配音表覆盖 + 纯旁白零开销 + 语种默认方案。"""
    from hakoniwa import reading_tts_script

    s = settings.model_copy(update={"books_dir": str(tmp_path / "books_script")})
    ep = _make_epub(tmp_path / "bokko.epub", "ボッコちゃん")
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            up = await books.import_upload(
                conn,
                fh,
                "bokko.epub",
                actor="owner",
                settings=s,
            )
        bid = up["book"]["id"]

        # 1) 纯旁白章节零 LLM 消耗直接返回
        narr_only = await reading_tts_script.analyze_chapter_tts_script(
            conn,
            None,
            book_id=bid,
            chapter_index=0,
            sentences=[{"id": 0, "p_idx": 0, "text": "バーの片隅はいつも静かだった。", "is_dialogue": False}],
            lang="ja",
            model="s3-pro-free",
            settings=s,
        )
        assert narr_only["mode"] == "narration_only"
        assert narr_only["speakers"] == []

        # 2) 配置模拟 LLM 网关测试单章分角 + 跨章记忆 + 磁盘缓存命中
        sealer = Sealer(s.seal_key.get_secret_value())
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ('llm.kind', 'openai', 't'), ('llm.base_url', 'https://mock.llm/v1', 't'),
               ('llm.api_key', $1, 't'), ('llm.enabled', 'true', 't'),
               ('llm.model_fast', 'grok-fast-test', 't')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            sealer.seal("sk-test"),
        )
        dlg_sents = [
            {"id": 0, "p_idx": 0, "text": "バーテンはグラスを拭いた。", "is_dialogue": False},
            {"id": 1, "p_idx": 1, "text": "「今夜も冷えるね」", "is_dialogue": True},
            {"id": 2, "p_idx": 2, "text": "「ええ、そうですね」", "is_dialogue": True},
        ]
        llm_calls = {"n": 0}

        def fake_llm_http(request: httpx.Request) -> httpx.Response:
            llm_calls["n"] += 1
            body = json.dumps({
                "speakers": [
                    {"name": "マスター", "gender": "male", "archetype": "male_mature", "trait": "沉稳店长"},
                    {"name": "ボッコちゃん", "gender": "female", "archetype": "female_calm", "trait": "淡静机器人"},
                ],
                "lines": [
                    {"id": 1, "speaker": "マスター"},
                    {"id": 2, "speaker": "ボッコちゃん"},
                ],
            }, ensure_ascii=False)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": body}, "finish_reason": "stop"}]},
            )

        transport = httpx.MockTransport(fake_llm_http)
        r1 = await reading_tts_script.analyze_chapter_tts_script(
            conn,
            sealer,
            book_id=bid,
            chapter_index=1,
            sentences=dlg_sents,
            lang="ja",
            model="s3-pro-free",
            settings=s,
            transport=transport,
        )
        assert r1["mode"] == "llm"
        assert r1["cache_hit"] is False
        assert llm_calls["n"] == 1
        assert r1["assignments"]["1"] == "マスター"
        assert r1["assignments"]["2"] == "ボッコちゃん"
        assert r1["cast"]["マスター"] != r1["cast"]["ボッコちゃん"]

        # 3) 再次请求直接命中磁盘缓存，不再调 LLM
        r2 = await reading_tts_script.analyze_chapter_tts_script(
            conn,
            sealer,
            book_id=bid,
            chapter_index=1,
            sentences=dlg_sents,
            lang="ja",
            model="s3-pro-free",
            settings=s,
            transport=transport,
        )
        assert r2["cache_hit"] is True
        assert llm_calls["n"] == 1

        # 4) 用户手动改配「ボッコちゃん」为芙莉莲后持久记忆
        upd = await reading_tts_script.update_book_tts_cast(
            conn,
            book_id=bid,
            model="s3-pro-free",
            speaker="ボッコちゃん",
            voice_id="5a7a3dec0d9c415db57e9a7ce2ecee51",
        )
        assert upd["cast"]["ボッコちゃん"] == "5a7a3dec0d9c415db57e9a7ce2ecee51"

        # 5) 语种默认方案保存与读取
        saved_def = await reading_tts_script.save_tts_defaults(
            conn,
            lang="ja",
            profile={"model": "s3-pro-free", "voice": "0089dce5fefb4c6ba9b9f2f0debe1ddc", "rate": 1.1, "multi_voice": True},
            cast_pool=["ccdb58867c584a329a38a7bf44243b73", "5a7a3dec0d9c415db57e9a7ce2ecee51"],
        )
        assert saved_def["ja"]["rate"] == 1.1
        assert "ccdb58867c584a329a38a7bf44243b73" in saved_def["cast_pool"]
        voices_env = await reading_tts.list_tts_voices(conn)
        assert voices_env["defaults"]["ja"]["voice"] == "0089dce5fefb4c6ba9b9f2f0debe1ddc"

        # 6) 服务端按章提取朗读句子（供锁屏/后台跨章连播脱离 WebKit 使用）
        ch_env = await reading_tts_script.get_chapter_tts_sentences(conn, book_id=bid, chapter_index=0, settings=s)
        assert ch_env["ok"] is True
        assert len(ch_env["sentences"]) >= 1


def test_books_core_inline_dialogue_splitting():
    """books-core.js 应拆离独立对话，不硬切嵌入句中的日语引用，且破折号按中日文分用「、」与「，」。"""
    import subprocess
    from pathlib import Path

    core_js = Path(__file__).resolve().parents[1] / "hakoniwa" / "static" / "space" / "books-core.js"
    script = (
        f"import assert from 'node:assert/strict';\n"
        f"import {{ splitParagraphDialogueSpans, sanitizeTextForSpeech, filterOriginalRubySpansForSpeech }} from {json.dumps(str(core_js))};\n"
        "const s1 = splitParagraphDialogueSpans('「やあ」と彼は言った。');\n"
        "assert.equal(s1.length, 2);\n"
        "assert.equal(s1[0].isDialogue, true);\n"
        "assert.equal(s1[1].isDialogue, false);\n"
        "const s2 = splitParagraphDialogueSpans('彼は「自然」という言葉を論じた。');\n"
        "assert.equal(s2.length, 1);\n"
        "assert.equal(s2[0].isDialogue, false);\n"
        # 回归：第 12 章首句中嵌入的「ピンポンしよう」绝不能在助词「が」后硬切三段
        "const s3 = splitParagraphDialogueSpans('一緒に授業をサボっている安達が「ピンポンしよう」と言い出したことが、わたしたちの間に密やかな卓球ブームを生むことになった。');\n"
        "assert.equal(s3.length, 1);\n"
        "assert.equal(s3[0].isDialogue, false);\n"
        # 句末后的独立对话与中文引语照常切分
        "const s4 = splitParagraphDialogueSpans('安達が振り向いた。「ピンポンしよう！」');\n"
        "assert.equal(s4.length, 2);\n"
        "assert.equal(s4[0].isDialogue, false);\n"
        "assert.equal(s4[1].isDialogue, true);\n"
        "const s5 = splitParagraphDialogueSpans('他笑道，“明天见。”');\n"
        "assert.equal(s5.length, 2);\n"
        "assert.equal(s5[1].isDialogue, true);\n"
        # 日语长破折号改「、」，中文长破折号改「，」
        "assert.equal(sanitizeTextForSpeech('安達としまむら――秋の体育館'), '安達としまむら、秋の体育館');\n"
        "assert.equal(sanitizeTextForSpeech('这里——那里'), '这里，那里');\n"
        # 文库本並字ルビ（全章零小假名）必须过滤 いつしよ/たつきゆう/かつて，保留正常 あだち/ころもがえ；现代小假名ルビ原样保留
        "const bigBook = filterOriginalRubySpansForSpeech([[{start:0,end:2,rt:'いつしよ'},{start:5,end:7,rt:'あだち'},{start:10,end:12,rt:'たつきゆう'},{start:14,end:16,rt:'かつて'}]]);\n"
        "assert.deepEqual(bigBook[0].map((x) => x.rt), ['あだち']);\n"
        "const modernBook = filterOriginalRubySpansForSpeech([[{start:0,end:2,rt:'いっしょ'},{start:5,end:7,rt:'じゆう'}]]);\n"
        "assert.deepEqual(modernBook[0].map((x) => x.rt), ['いっしょ', 'じゆう']);\n"
    )
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def _make_sine_mp3(*, sr: int = 24000, head_sil_ms: int = 0, speech_ms: int = 1200, tail_sil_ms: int = 0, amp: int = 1200) -> bytes:
    import array
    import io
    import math
    import av

    n_head = int(sr * head_sil_ms / 1000)
    n_speech = int(sr * speech_ms / 1000)
    n_tail = int(sr * tail_sil_ms / 1000)
    pcm = array.array("h", [0] * (n_head + n_speech + n_tail))
    for i in range(n_speech):
        pcm[n_head + i] = int(amp * math.sin(2 * math.pi * 440 * i / sr))
    buf = io.BytesIO()
    c = av.open(buf, mode="w", format="mp3")
    st = c.add_stream("libmp3lame", rate=sr, layout="mono")
    st.bit_rate = 128000
    enc_res = av.AudioResampler(format=st.codec_context.format.name, layout="mono", rate=sr)
    raw = pcm.tobytes()
    for off in range(0, len(pcm), 1152):
        cnt = min(1152, len(pcm) - off)
        fr = av.AudioFrame(format="s16", layout="mono", samples=cnt)
        fr.sample_rate = sr
        fr.pts = off
        fr.planes[0].update(raw[off * 2 : (off + cnt) * 2])
        for rf in enc_res.resample(fr):
            for pkt in st.encode(rf):
                c.mux(pkt)
    for rf in enc_res.resample(None):
        for pkt in st.encode(rf):
            c.mux(pkt)
    for pkt in st.encode(None):
        c.mux(pkt)
    c.close()
    return buf.getvalue()


def test_tts_audio_mastering_loudness_trim_and_anomaly_guard():
    """验证同棚响度均衡、头尾静音裁切、零帧对齐破音（440Hz 纯波形无断崖跳变）、控制标签剥离与坏音质检。"""
    import array
    import io
    import av
    from hakoniwa import reading_tts

    # 1) 安静语音 + 600ms 头部静音 + 600ms 尾部静音 -> 裁切并拉齐响度，且绝不掺入 FFmpeg plane 对齐填充零洞
    quiet_mp3 = _make_sine_mp3(head_sil_ms=600, speech_ms=1000, tail_sil_ms=600, amp=1200)
    _, raw_env = reading_tts._decode_audio_envelope_ms(quiet_mp3)
    raw_peak_rms = max((r for _, r in raw_env), default=0.0)
    mastered, dur_ms, env, trim_head_ms = reading_tts._master_tts_audio(quiet_mp3, fmt="mp3")
    assert len(mastered) > 256
    assert 900 <= dur_ms <= 1400, f"expected trimmed duration ~1.1s, got {dur_ms}ms"
    assert trim_head_ms >= 400
    peak_rms = max((r for _, r in env), default=0.0)
    assert peak_rms >= raw_peak_rms * 2.5, f"expected loudness boost from {raw_peak_rms:.1f}, got {peak_rms:.1f}"

    # 回归防破音契约：解码母带后的纯 440Hz 正弦波绝不能有周期性断崖跳变（此前 plane 对齐脏字节曾导致 82 处 >5000 跳变）
    ic = av.open(io.BytesIO(mastered))
    ist = next(s for s in ic.streams if s.type == "audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=24000)
    dec_pcm = bytearray()
    for f in ic.decode(ist):
        for of in res.resample(f):
            dec_pcm.extend(bytes(of.planes[0])[: of.samples * 2])
    for of in res.resample(None):
        dec_pcm.extend(bytes(of.planes[0])[: of.samples * 2])
    ic.close()
    dec_samples = array.array("h")
    dec_samples.frombytes(dec_pcm[: (len(dec_pcm) // 2) * 2])
    big_jumps = sum(1 for i in range(1, len(dec_samples)) if abs(dec_samples[i] - dec_samples[i - 1]) > 1800)
    assert big_jumps == 0, f"mastered audio contains {big_jumps} glitch discontinuities!"

    # 2) 发音词典替换：本书优先、最长词优先、跳过 [whispering] 控制标签
    rules = [
        {"id": "g1", "source": "東雲", "reading": "とううん", "scope": "global"},
        {"id": "b1", "source": "東雲", "reading": "しののめ", "scope": "book"},
        {"id": "b2", "source": "whispering", "reading": "误伤", "scope": "book"},
    ]
    out = reading_tts.apply_tts_pronunciations("[whispering] 東雲は静かに笑った。", rules)
    assert out == "[whispering] しののめは静かに笑った。"

    # 3) 坏音质检：截断与复读拖尾拦截，正常音频放行（[whispering] 不计入有效字数）
    long_line = "[whispering] 彼は静かにグラスを置いて、今夜の雨について長く語り始めた。"
    assert reading_tts._is_anomalous_tts_audio(long_line, 400) is True
    assert reading_tts._is_anomalous_tts_audio(long_line, 3600) is False
    assert reading_tts._is_anomalous_tts_audio("今日はいい天気ですね。", 15000) is True

    # 4) 首屏快窗在开头全是旁白时自动向后延伸覆盖首批对白
    from hakoniwa import reading_tts_script
    lead_nar = [{"id": i, "p_idx": i, "text": f"旁白{i}。", "is_dialogue": False} for i in range(34)]
    lead_nar += [{"id": 34 + i, "p_idx": 34 + i, "text": f"「对白{i}」", "is_dialogue": True} for i in range(16)]
    win = reading_tts_script._slice_focus_window(lead_nar, 0)
    assert any(s["is_dialogue"] for s in win)
    assert len(win) <= 64


@pytest.mark.asyncio(loop_scope="session")
async def test_tts_round2_pronunciation_retry_emotions_window_and_bg_progress(pool, clean_m100, settings, tmp_path):
    """集成验证：发音词典生效、Fish 坏音自动重试、情绪标签 + 2-Stage 首屏快分角、后台跨章进度同步。"""
    from hakoniwa import reading_tts_script

    s = settings.model_copy(update={"books_dir": str(tmp_path / "books_r2")})
    ep = _make_epub(tmp_path / "bokko_r2.epub", "ボッコちゃん")
    sealer = Sealer(s.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ('llm.kind', 'openai', 't'), ('llm.base_url', 'https://mock.hg/v1', 't'),
               ('llm.model_fast', 'gemini-fast', 't'), ('llm.enabled', 'true', 't'),
               ('llm.api_key', $1, 't')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            sealer.seal("sk-test-key"),
        )
        with ep.open("rb") as fh:
            uploaded = await books.import_upload(conn, fh, "bokko_r2.epub", actor="owner", settings=s)
        bid = uploaded["book"]["id"]

        # 1) 发音词典 CRUD 与合成前替换
        saved_p = await reading_tts.save_tts_pronunciation(
            conn, action="add", source="東雲", reading="しののめ", scope="book", book_id=bid, lang="ja"
        )
        assert any(r["source"] == "東雲" and r["reading"] == "しののめ" for r in saved_p["rules"])
        await reading_tts.save_tts_pronunciation(
            conn, action="add", source="静か", reading="mismatched", lang="zh", scope="global")

        # 2) Fish 异常音频质检自动重试：第 1 次截断(240ms)，第 2 次正常(2400ms)
        short_mp3 = _make_sine_mp3(speech_ms=240, amp=3500)
        good_mp3 = _make_sine_mp3(speech_ms=2400, amp=3500)
        seen_inputs: list[str] = []
        seen_temps: list[float] = []

        def fake_fish_http(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_inputs.append(body.get("input", ""))
            seen_temps.append(float(body.get("temperature", 0)))
            audio = short_mp3 if len(seen_inputs) == 1 else good_mp3
            return httpx.Response(200, content=audio, headers={"Content-Type": "audio/mpeg"})

        res = await reading_tts.synthesize_book_tts_chunk(
            conn,
            sealer,
            book_id=bid,
            text="東雲は静かにグラスを傾けて、長い夜について語った。",
            model="s3-pro-free",
            voice="0089dce5fefb4c6ba9b9f2f0debe1ddc",
            settings=s,
            transport=httpx.MockTransport(fake_fish_http),
        )
        assert len(seen_inputs) == 2
        assert "しののめ" in seen_inputs[0] and "mismatched" not in seen_inputs[0]
        assert seen_temps[1] < seen_temps[0]
        assert res.duration_ms >= 1800

        # 3) 2-Stage 首屏快窗分角 + 情绪白名单过滤（不覆盖全章缓存）
        long_sents = [
            {"id": i, "p_idx": i, "text": f"「台词{i}」" if i % 2 == 1 else f"旁白{i}。", "is_dialogue": i % 2 == 1}
            for i in range(44)
        ]
        llm_calls = {"n": 0}

        def fake_script_http(request: httpx.Request) -> httpx.Response:
            llm_calls["n"] += 1
            body = json.dumps({
                "speakers": [{"name": "ボッコちゃん", "gender": "female", "archetype": "female_calm", "trait": "淡静"}],
                "lines": {"1": "ボッコちゃん", "3": "ボッコちゃん"},
                "emotions": {"0": "soft", "1": "whispering", "3": "invalid_tag_xyz", "9999": "angry"},
            }, ensure_ascii=False)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": body}, "finish_reason": "stop"}]},
            )

        script_transport = httpx.MockTransport(fake_script_http)
        fast_res = await reading_tts_script.analyze_chapter_tts_script(
            conn, sealer, book_id=bid, chapter_index=1, sentences=long_sents,
            lang="ja", model="s3-pro-free", window_only=True, focus_start_id=0,
            settings=s, transport=script_transport,
        )
        assert fast_res["partial"] is True
        assert fast_res["emotions"].get("1") == "whispering"
        assert fast_res["emotions"]["0"] == "soft" and "9999" not in fast_res["emotions"]
        assert "3" not in fast_res["emotions"]

        full_res = await reading_tts_script.analyze_chapter_tts_script(
            conn, sealer, book_id=bid, chapter_index=1, sentences=long_sents,
            lang="ja", model="s3-pro-free", window_only=False,
            settings=s, transport=script_transport,
        )
        assert full_res["partial"] is False
        assert full_res["cache_hit"] is False
        calls_after_full = llm_calls["n"]

        # 全章缓存落盘后，即使再发 window_only=True 也直接秒命全章缓存
        cached_res = await reading_tts_script.analyze_chapter_tts_script(
            conn, sealer, book_id=bid, chapter_index=1, sentences=long_sents,
            lang="ja", model="s3-pro-free", window_only=True, focus_start_id=0,
            settings=s, transport=script_transport,
        )
        assert cached_res["cache_hit"] is True
        assert cached_res["partial"] is False
        assert llm_calls["n"] == calls_after_full

        # 4) 后台听书进度同步：同章保留精细 CFI，跨章自动推进至目标章起始 CFI 并累计时长
        await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/10)", fraction=0.2, chapter_title="一", chapter_index=0, session_seconds=30, client="ios")
        same_ch = await books.save_reading(conn, bid, cfi="", fraction=0.35, chapter_title="一", chapter_index=0, session_seconds=40, client="ios")
        assert same_ch["state"]["cfi"] == "epubcfi(/6/2!/4/10)"
        assert same_ch["state"]["total_seconds"] == 70
        next_ch = await books.save_reading(conn, bid, cfi="", fraction=0.55, chapter_title="二", chapter_index=1, session_seconds=35, client="ios")
        assert next_ch["state"]["cfi"] == "epubcfi(/6/4)"
        assert next_ch["state"]["current_chapter_index"] == 1
        assert next_ch["state"]["total_seconds"] == 105


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_books_tts_config_batch_write_read_and_readonly_guard(pool, clean_m100, settings, tmp_path):
    """验证 hakoniwa_nijika_books(op='tts_config') 一键批量写入声线、默认方案、角色配音、发音词典与听书偏好，且不破坏阅读位置/排版偏好并守住只读闸门。"""
    from types import SimpleNamespace
    from hakoniwa import auth, reading_partner, reading_tts_script, viewer

    s = settings.model_copy(update={"books_dir": str(tmp_path / "books_cfg")})
    ep1 = _make_epub(tmp_path / "adachi1.epub", "安達としまむら")
    ep2 = _make_epub(tmp_path / "adachi2.epub", "安達としまむら 2")
    async with pool.acquire() as conn:
        with ep1.open("rb") as fh:
            b1 = (await books.import_upload(conn, fh, "adachi1.epub", actor="owner", settings=s))["book"]["id"]
        with ep2.open("rb") as fh:
            b2 = (await books.import_upload(conn, fh, "adachi2.epub", actor="owner", settings=s))["book"]["id"]
        # 预置第 1 卷的进度与字号，确认一键写听书配置绝不覆盖它们
        await books.save_reading(
            conn, b1, cfi="epubcfi(/6/2!/4/2)", fraction=0.12, chapter_title="第一章",
            client="ios", prefs={"theme": "warm", "font": 105},
        )

    st = SimpleNamespace(pool=pool, settings=s, sealer=Sealer(s.seal_key.get_secret_value()))
    who = auth.Principal("key", "test-agent", frozenset({"read", "write"}))

    written = await reading_partner.nijika_books_extended_op(
        st,
        who,
        op="tts_config",
        tts_config={
            "voices": [{
                "reference_id": "14967515a93a405598b043c8d216cd51",
                "name": "中野三玖 · 伊藤美来",
                "lang": "ja",
                "description": "岛村原作声优",
            }],
            "defaults": {
                "ja": {
                    "model": "s3-pro-free",
                    "voice": "5da7f24e9e274f91b2b677669c818ce9",
                    "rate": 1.0,
                    "dual_voice": True,
                    "multi_voice": True,
                    "dialogue_voice": "5379e4a6a06e4ddebfb534b7008624cf",
                    "emotion_tags": True,
                }
            },
            "book_ids": [b1, b2],
            "cast": {
                "安達": "5379e4a6a06e4ddebfb534b7008624cf",
                "しまむら": "14967515a93a405598b043c8d216cd51",
            },
            "pronunciations": [
                {"source": "抱月", "reading": "ほうげつ", "scope": "global", "lang": "ja"},
                {"source": "安達", "reading": "あだち", "scope": "book", "lang": "ja"},
            ],
            "book_prefs": {
                "ttsModel": "s3-pro-free",
                "ttsVoice": "5da7f24e9e274f91b2b677669c818ce9",
                "ttsRate": 1.0,
                "ttsMultiVoice": True,
                "ttsEmotionTags": True,
                "font": 999,  # 非听书白名单键必须被忽略
            },
        },
    )
    assert written["ok"] is True
    assert written["mode"] == "write"
    assert any(v["id"] == "14967515a93a405598b043c8d216cd51" for v in written["custom_voices"])
    assert written["defaults"]["ja"]["voice"] == "5da7f24e9e274f91b2b677669c818ce9"
    assert any(r["source"] == "抱月" and r["reading"] == "ほうげつ" for r in written["global_pronunciations"])
    assert len(written["books"]) == 2
    for snap in written["books"]:
        assert snap["cast"]["安達"] == "5379e4a6a06e4ddebfb534b7008624cf"
        assert snap["cast"]["しまむら"] == "14967515a93a405598b043c8d216cd51"
        assert any(r["source"] == "安達" and r["reading"] == "あだち" for r in snap["pronunciations"])
        assert snap["prefs"]["ttsVoice"] == "5da7f24e9e274f91b2b677669c818ce9"
        assert "font" not in snap["prefs"]

    # 验证第 1 卷原有进度与排版字号未被篡改，第 2 卷未读态未被误标已读
    async with pool.acquire() as conn:
        r1 = await books.get_reading(conn, b1, client="ios")
        r2 = await books.get_reading(conn, b2, client="ios")
        assert r1["state"]["cfi"] == "epubcfi(/6/2!/4/2)"
        assert r1["state"]["prefs"]["font"] == 105
        assert r1["state"]["prefs"]["theme"] == "warm"
        assert r1["state"]["prefs"]["ttsVoice"] == "5da7f24e9e274f91b2b677669c818ce9"
        assert r2["state"]["last_read_at"] is None
        assert r2["state"]["prefs"]["ttsVoice"] == "5da7f24e9e274f91b2b677669c818ce9"

    # 纯读模式回读正常
    read_back = await reading_partner.nijika_books_extended_op(st, who, op="tts_config", book_id=b1)
    assert read_back["mode"] == "read"
    assert read_back["books"][0]["cast"]["しまむら"] == "14967515a93a405598b043c8d216cd51"

    # 只读旁观模式下写配置必须被拦截
    tok = viewer.READ_ONLY.set(True)
    try:
        with pytest.raises(books.BooksError, match="只读旁观"):
            await reading_partner.nijika_books_extended_op(
                st, who, op="tts_config", book_id=b1, tts_config={"cast": {"安達": "x"}},
            )
    finally:
        viewer.READ_ONLY.reset(tok)

    # 第一人称分角提示词回归检查
    import inspect
    src = inspect.getsource(reading_tts_script._llm_tag_chapter_speakers)
    assert "第一人称" in src and "不要直接标成「私」或「我」" in src


@pytest.mark.asyncio
async def test_tts_ja_kanji_readings_ruby_preservation_and_language_forwarding(tmp_path: Path, monkeypatch):
    """验证原书 <ruby> 振假名在服务端不丢失、句中引用不误切、日语难词/纯汉字短台词注音安全及 Fish payload 透传 language。"""
    import httpx
    from types import SimpleNamespace
    from hakoniwa import books, reading_nlp, reading_tts, reading_tts_script

    # 1) _SpineHTMLParser 保留原书 <ruby> 假名读音到 spoken_text，忽略傍点并防护文库本並字大假名
    parser = books._SpineHTMLParser()
    parser.feed(
        "<p><ruby>一緒<rt>いつしよ</rt></ruby>に授業をサボっている<ruby>安達<rt>あだち</rt></ruby>が「ピンポンしよう」と言い出した。</p>"
        "<p><ruby>密<rt>・・</rt></ruby>やかな<ruby>衣替え<rt>ころもがえ</rt></ruby>の季節――<ruby>勝手<rt>かつて</rt></ruby>に<ruby>卓球<rt>たつきゆう</rt></ruby>。</p>"
    )
    parser.close()
    paras = parser.finalize()
    assert len(paras) == 2
    assert paras[0]["text"] == "一緒に授業をサボっている安達が「ピンポンしよう」と言い出した。"
    assert paras[0]["spoken_text"] == "一緒に授業をサボっているあだちが「ピンポンしよう」と言い出した。"
    assert paras[1]["spoken_text"] == "密やかなころもがえの季節――勝手に卓球。"

    # 现代小假名 <ruby> 章节不应误滤（如 自由=じゆう、一緒=いっしょ 全部保留）
    parser_modern = books._SpineHTMLParser()
    parser_modern.feed("<p><ruby>一緒<rt>いっしょ</rt></ruby>に<ruby>自由<rt>じゆう</rt></ruby>へ。</p>")
    parser_modern.close()
    assert parser_modern.finalize()[0]["spoken_text"] == "いっしょにじゆうへ。"

    # 2) 服务端 _split_para_for_tts 不硬切句中嵌入引用，且保留 spoken_text 并把日语破折号改「、」
    s0 = reading_tts_script._split_para_for_tts(0, paras[0]["text"], 0, spoken_text=paras[0]["spoken_text"])
    assert len(s0) == 1
    assert s0[0]["is_dialogue"] is False
    assert "あだち" in s0[0]["spoken_text"]
    assert "いつしよ" not in s0[0]["spoken_text"]
    s1 = reading_tts_script._split_para_for_tts(1, paras[1]["text"], 1, spoken_text=paras[1]["spoken_text"])
    assert len(s1) == 1
    assert "ころもがえ" in s1[0]["spoken_text"]
    assert "季節、勝手に卓球。" in s1[0]["spoken_text"]

    # 3) 日语难词与纯汉字短台词注音：保护 [whispering]、数词+量词、同形多音词与专有名词
    class _FakeMorph:
        def __init__(self, surf, rd, pos, oov=False, lemma=None):
            self._surf, self._rd, self._pos, self._oov = surf, rd, pos, oov
            self._lemma = lemma or surf
        def surface(self): return self._surf
        def reading_form(self): return self._rd
        def part_of_speech(self): return self._pos
        def is_oov(self): return self._oov
        def dictionary_form(self): return self._lemma

    class _FakeTokenizer:
        def tokenize(self, text, mode):
            lead = []
            body = text
            if body.startswith(" "):
                lead = [_FakeMorph(" ", " ", ("空白", "*"))]
                body = body[1:]
            if body == "他人事のように辛い一階で永藤が笑った":
                return lead + [
                    _FakeMorph("他人事", "ヒトゴト", ("名詞", "普通名詞")),
                    _FakeMorph("のように", "ノヨウニ", ("助詞", "*")),
                    _FakeMorph("辛い", "ツライ", ("形容詞", "一般")),
                    _FakeMorph("一", "イチ", ("名詞", "数詞"), oov=True),
                    _FakeMorph("階", "カイ", ("名詞", "普通名詞")),
                    _FakeMorph("で", "デ", ("助詞", "*")),
                    _FakeMorph("永藤", "エイトウ", ("名詞", "固有名詞")),
                    _FakeMorph("が", "ガ", ("助詞", "*")),
                    _FakeMorph("笑った", "ワラッタ", ("動詞", "一般")),
                ]
            if body == "「大丈夫」":
                return lead + [
                    _FakeMorph("「", "「", ("補助記号", "*")),
                    _FakeMorph("大丈夫", "ダイジョウブ", ("形状詞", "一般")),
                    _FakeMorph("」", "」", ("補助記号", "*")),
                ]
            return lead + [_FakeMorph(body, body, ("名詞", "普通名詞"))]

    monkeypatch.setattr(reading_nlp, "_get_sudachi", lambda: _FakeTokenizer())
    monkeypatch.setattr(reading_nlp, "_SudachiSplitMode", SimpleNamespace(C="C"))

    out_mix = reading_tts.apply_ja_kanji_readings("[whispering] 他人事のように辛い一階で永藤が笑った", lang="ja")
    assert out_mix.startswith("[whispering] ")
    assert "ひとごと" in out_mix
    assert "辛い" in out_mix      # 同形多音词不盲改
    assert "一階" in out_mix      # 数词+量词不拆成 いちかい
    assert "永藤" in out_mix      # 专有名词留给用户发音词典，不乱改成 えいとう

    out_short = reading_tts.apply_ja_kanji_readings("[soft] 「大丈夫」", lang="ja")
    assert out_short == "[soft] 「だいじょうぶ」"

    # 4) synthesize_book_tts_chunk 透传 language="ja" 到 Fish 网关
    captured: list[dict] = []

    async def _fake_handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, content=b"ID3" + b"\x00" * 400, headers={"content-type": "audio/mpeg"})

    async def _fake_creds(conn, sealer):
        return "http://hg.local/v1/audio/speech", "k-test"

    async def _fake_prons(conn, book_id=None):
        return []

    monkeypatch.setattr(reading_tts, "_load_gateway_creds", _fake_creds)
    monkeypatch.setattr(reading_tts, "load_tts_pronunciations", _fake_prons)
    s = SimpleNamespace(books_dir=str(tmp_path / "books"))
    res = await reading_tts.synthesize_book_tts_chunk(
        object(),
        None,
        text="「大丈夫」",
        sentences=["「大丈夫」"],
        book_id=6,
        lang="ja",
        model="s3-pro-free",
        voice="v1",
        settings=s,
        transport=httpx.MockTransport(_fake_handler),
    )
    assert res.cache_hit is False
    assert captured and captured[0]["language"] == "ja"
    assert captured[0]["input"] == "「だいじょうぶ」"

@pytest.mark.asyncio(loop_scope="session")
async def test_late_background_listening_without_cfi_keeps_newer_reader_position(pool, clean_m100, settings, tmp_path):
    """iOS lock-screen listening reports a chapter and fraction, but no page CFI."""
    s = settings.model_copy(update={"books_dir": str(tmp_path / "books")})
    ep = _make_epub(tmp_path / "listen-before-read.epub", "跨设备合成读物")
    arrived = datetime(2026, 12, 9, 10, 10, tzinfo=timezone.utc)
    async with pool.acquire() as browser, pool.acquire() as phone:
        with ep.open("rb") as fh:
            bid = (await books.import_upload(browser, fh, ep.name, actor="owner", settings=s))["book"]["id"]
        await books.save_reading(browser, bid, cfi="epubcfi(/6/4!/4/2)", fraction=0.72,
                                 chapter_index=1, chapter_title="网页第二章", client="web",
                                 client_updated_at=arrived, now=arrived)
        late = await books.save_reading(phone, bid, cfi="", fraction=0.19, chapter_index=0,
                                      chapter_title="手机第一章", session_seconds=30, client="ios",
                                      client_updated_at=arrived-timedelta(minutes=2), now=arrived+timedelta(seconds=5))
        assert late["position_conflict"] is True, late["state"]
        assert late["counted_seconds"] == 30
        assert late["remote_state"]["chapter_title"] == "网页第二章"
        current = (await books.get_reading(browser, bid, client="web"))["state"]
        assert (current["cfi"], current["fraction"], current["chapter_title"], current["total_seconds"]) == (
            "epubcfi(/6/4!/4/2)", 0.72, "网页第二章", 30)
        assert await phone.fetchval("SELECT client_updated_at FROM book_reading_state WHERE book_id=$1", bid) == arrived
        old_session = await phone.fetchrow(
            "SELECT duration_seconds,end_fraction FROM book_reading_sessions WHERE book_id=$1 AND client='ios'", bid)
        assert (old_session["duration_seconds"], old_session["end_fraction"]) == (30, 0.19)


        # The same chapter-only shape remains supported when it really is newer.
        new = await books.save_reading(phone, bid, cfi="", fraction=0.24, chapter_index=0,
                                      chapter_title="听书第一章", session_seconds=10, client="ios",
                                      client_updated_at=arrived+timedelta(seconds=10), now=arrived+timedelta(seconds=11))
        assert not new["position_conflict"]
        assert (new["state"]["cfi"], new["state"]["fraction"], new["state"]["total_seconds"]) == (
            "epubcfi(/6/2)", 0.24, 40)

@pytest.mark.asyncio(loop_scope="session")
async def test_stale_listening_write_does_not_recentre_reading_preparation(pool, clean_m100, settings, tmp_path, monkeypatch):
    from hakoniwa import reading_compile
    from test_oauth import _owner_session

    s = settings.model_copy(update={"books_dir": str(tmp_path / "books"), "dev_owner": False})
    browser_session = await _owner_session(pool, s)
    phone_session = await _owner_session(pool, s)
    ep = _make_epub(tmp_path / "two-devices.epub", "双端请求")
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            bid = (await books.import_upload(conn, fh, ep.name, actor="owner", settings=s))["book"]["id"]
    centred = []

    async def prepare(conn, book_id, chapter_index):
        centred.append((book_id, chapter_index))

    monkeypatch.setattr(reading_compile, "reprioritize_around_chapter", prepare)
    monkeypatch.setattr(reading_compile, "kick_book_worker", lambda *args: None)
    at = datetime.now(timezone.utc)
    with TestClient(server.build_app(s), cookies={"hk_session": browser_session}) as web:
        path = f"/api/books/{bid}/reading"
        new = web.put(path, headers={"Origin": s.origin}, json={
            "client":"web", "cfi":"epubcfi(/6/4!/4/2)", "chapter_index":1, "chapter_title":"第二章",
            "fraction":0.6, "client_updated_at":at.isoformat()})
        assert new.status_code == 200 and not new.json()["position_conflict"], new.text
        web.cookies.set("hk_session", phone_session)
        old = web.put(path, headers={"Origin":s.origin}, json={
            "client":"ios", "cfi":"", "chapter_index":0, "chapter_title":"第一章", "fraction":0.1,
            "client_updated_at":(at-timedelta(minutes=2)).isoformat(), "session_seconds":25})
        assert old.status_code == 200 and old.json()["position_conflict"], old.text
        state = web.get(path).json()["state"]
        assert state["chapter_title"] == "第二章" and state["total_seconds"] == 25
    assert centred == [(bid,1)]


@pytest.mark.asyncio(loop_scope="session")
async def test_series_cast_uses_credits_named_history_and_manual_choices(pool, clean_m100, settings, tmp_path, monkeypatch):
    from hakoniwa import reading_tts_script as script
    cfg = settings.model_copy(update={"books_dir": str(tmp_path / "series")})
    async with pool.acquire() as conn:
        ids = []
        for volume in range(1, 4):
            title = f"変態王子と笑わない猫。 {volume}"
            with _make_epub(tmp_path / f"{volume}.epub", title).open("rb") as fh:
                up = await books.import_upload(conn, fh, f"{volume}.epub", actor="owner", settings=cfg)
            ids.append(up["book"]["id"])
            await conn.execute("UPDATE book_downloads SET authors=$2, title=$3 WHERE id=$1",
                               ids[-1], "さがら総、カントク" if volume < 3 else "他人", title)
        actor = "c2268d46ea674250a4af4d018bc081cc"
        await reading_tts.save_tts_voice(conn, action="add", name="長夜月 · 小倉唯", lang="ja", voice_id=actor)
        async def tag(*args, **kwargs):
            names = ["月子", "筒隠月子", "佐藤", "店員"]
            return ([{"name": n, "gender": "female", "named": n == "佐藤"} for n in names],
                    {str(i): n for i, n in enumerate(names)}, {})
        monkeypatch.setattr(script, "_llm_tag_chapter_speakers", tag)
        async def analyze(bid):
            return await script.analyze_chapter_tts_script(
                conn, None, book_id=bid, chapter_index=1, lang="ja", model="s3-pro-free", settings=cfg,
                sentences=[{"id": i, "text": "「はい」", "is_dialogue": True} for i in range(4)])
        first = await analyze(ids[0])
        assert first["assignments"]["0"] == first["assignments"]["1"] == "筒隠月子"
        assert first["cast"]["筒隠月子"] == actor
        assert len(first["speakers"]) == 3
        # A stale title from an earlier live guess must not reserve the credited voice.
        store = await script.load_book_cast_store(conn, ids[0])
        store["fish-audio"].update({"部長": actor, "筒隠月子": "old-guess"})
        await script._write_book_cast_store(conn, ids[0], store)
        lines = [{"id": i, "text": "「はい」", "is_dialogue": True} for i in range(4)]
        async def prepared_chapter(*args, **kwargs):
            return {"sentences": lines}
        monkeypatch.setattr(script, "get_chapter_tts_sentences", prepared_chapter)
        await script.save_prepared_script(conn, ids[0], 1, {
            "roles": ["筒隠月子"] * 4, "digest": script._script_digest(lines),
        }, actor="owner", settings=cfg)
        assert (await analyze(ids[0]))["cast"]["筒隠月子"] == actor
        prior = await script._previous_cast(conn, await books.get_library_record(conn, ids[1]), "fish-audio")
        assert prior == {"筒隠月子": actor, "佐藤": first["cast"]["佐藤"]}
        assert not await script._previous_cast(conn, await books.get_library_record(conn, ids[2]), "fish-audio")
        assert not await script._previous_cast(conn, await books.get_library_record(conn, ids[1]), "edge-neural")
        await script.update_book_tts_cast(conn, ids[0], speaker="筒隠月子", voice_id="prev-choice")
        assert (await analyze(ids[0]))["cast"]["筒隠月子"] == "prev-choice"
        assert (await analyze(ids[1]))["cast"]["筒隠月子"] == "prev-choice"
        await script.update_book_tts_cast(conn, ids[1], speaker="筒隠月子", voice_id="my-choice")
        assert (await analyze(ids[1]))["cast"]["筒隠月子"] == "my-choice"


@pytest.mark.asyncio(loop_scope="session")
async def test_prepared_script_keeps_long_tail_and_webkit_ids(pool, clean_m100, settings, tmp_path, monkeypatch):
    from hakoniwa import reading_tts_script as script

    cfg = settings.model_copy(update={"books_dir": str(tmp_path / "prepared")})
    ep = _make_epub(tmp_path / "cast.epub")
    lines = [dict(id=i, text="「はい。」", is_dialogue=True) for i in range(1205)]
    lines[3]["text"] = "「…」"
    roles = ["旁白"] * len(lines)
    roles[4] = roles[-1] = "鈴木"

    async def chapter(*args, **kwargs):
        return {"sentences": lines}

    async def no_inference(*args, **kwargs):
        pytest.fail("预标台本不应临场推理")

    monkeypatch.setattr(script, "get_chapter_tts_sentences", chapter)
    monkeypatch.setattr(script, "_llm_tag_chapter_speakers", no_inference)
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            bid = (await books.import_upload(conn, fh, ep.name, actor="owner", settings=cfg))["book"]["id"]
        data = dict(roles=roles, digest=script._script_digest(lines), uncertain=[4])
        for invalid in (dict(data, roles=roles[:-1]), dict(data, digest="stale")):
            with pytest.raises(books.BooksError):
                await script.save_prepared_script(conn, bid, 0, invalid, actor="owner", settings=cfg)
        await script.save_prepared_script(conn, bid, 0, data, actor="owner", settings=cfg)
        web = [dict(s, id=i) for i,s in enumerate(lines[:3] + lines[4:])]
        for payload, n, pos in [([],1205,4), (web,1204,3), (web[:1200],1204,3)]:
            out = await script.analyze_chapter_tts_script(
                conn, None, book_id=bid, chapter_index=0, sentences=payload, window_only=True, settings=cfg)
            assert out["mode"] == "prepared" and not out["partial"]
            assert len(out["assignments"]) == n and out["assignments"][str(n-1)] == "鈴木"
            assert out["assignments"][str(pos)] == "鈴木" and out["uncertain"] == [pos]


@pytest.mark.asyncio(loop_scope="session")
async def test_mac_and_ios_device_prefs_are_independent_while_sharing_cfi(pool, clean_m100, settings, tmp_path):
    cfg = settings.model_copy(update={"books_dir": str(tmp_path / "mac_ios_prefs")})
    ep = _make_epub(tmp_path / "cross_device.epub")
    async with pool.acquire() as conn:
        with ep.open("rb") as fh:
            bid = (await books.import_upload(conn, fh, ep.name, actor="owner", settings=cfg))["book"]["id"]
        # iPhone 先读到某一句并设小字号/窄边距
        await books.save_reading(
            conn, bid,
            cfi="epubcfi(/6/4!/4/2/1:18)",
            fraction=0.35,
            chapter_title="第一章",
            chapter_index=0,
            session_seconds=45,
            client="ios",
            prefs={"font": 95, "margin": "narrow", "theme": "paper"},
        )
        # Mac 读回：共享位置与共享主题，随后写 Mac 自己的字号与版心，再推进到新句
        mac_open = await books.get_reading(conn, bid, client="mac")
        assert mac_open["state"]["cfi"] == "epubcfi(/6/4!/4/2/1:18)"
        assert mac_open["state"]["prefs"].get("theme") == "paper"
        assert "font" not in mac_open["state"]["prefs"]

        await books.save_reading(
            conn, bid,
            cfi="epubcfi(/6/6!/4/2/1:42)",
            fraction=0.62,
            chapter_title="第二章",
            chapter_index=1,
            session_seconds=90,
            client="mac",
            prefs={"font": 130, "margin": "wide", "lineHeight": 2.0, "theme": "night"},
        )
        # 验证 Mac 与 iOS 设备偏好互不覆盖，但位置同步到 iPhone
        mac_after = await books.get_reading(conn, bid, client="mac")
        ios_after = await books.get_reading(conn, bid, client="ios")
        assert mac_after["state"]["cfi"] == "epubcfi(/6/6!/4/2/1:42)"
        assert ios_after["state"]["cfi"] == "epubcfi(/6/6!/4/2/1:42)"
        assert mac_after["state"]["prefs"]["font"] == 130
        assert mac_after["state"]["prefs"]["margin"] == "wide"
        assert ios_after["state"]["prefs"]["font"] == 95
        assert ios_after["state"]["prefs"]["margin"] == "narrow"
