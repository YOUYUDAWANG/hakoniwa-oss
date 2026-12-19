"""箱庭听书本地 5070 Ti Irodori-TTS v5 路由、标签翻译、声库合并与自动回落 Fish Audio 回归测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import reading_tts, reading_tts_irodori
from hakoniwa.config import Settings


def _fake_mp3_bytes() -> bytes:
    return b"ID3" + b"\x00" * 512


@pytest.fixture(autouse=True)
def _reset_irodori_state(monkeypatch: pytest.MonkeyPatch) -> None:
    reading_tts_irodori.reset_runtime_state()
    monkeypatch.setenv("HAKONIWA_IRODORI_TTS_URL", "http://irodori.local:7999")


def test_prepare_irodori_text_maps_tags_and_adds_default_narration() -> None:
    t1, s1 = reading_tts_irodori.prepare_irodori_text("安達がわたしの名前を口にする。")
    assert t1.startswith("[calm, measured narration]")
    assert "安達がわたしの名前を口にする。" in t1
    assert s1

    t2, s2 = reading_tts_irodori.prepare_irodori_text("[whispering]しまむら、傘。")
    assert t2 == "<whisper>[hushed, breathy]しまむら、傘。</whisper>"
    assert s2

    t3, _ = reading_tts_irodori.prepare_irodori_text("[soft]また明日ね。")
    assert t3 == "<soft>[gentle, soft]また明日ね。</soft>"


@pytest.mark.asyncio
async def test_irodori_japanese_synthesis_cache_and_kanji_preserved(tmp_path: Path) -> None:
    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/synthesize":
            calls.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    settings = Settings(books_dir=str(tmp_path))
    transport = httpx.MockTransport(handler)
    res1 = await reading_tts.synthesize_book_tts_chunk(
        None,
        None,
        text="停車場のブリッジを上って降りる。",
        sentences=["停車場のブリッジを上って降りる。"],
        lang="ja",
        model="irodori-v5",
        voice="irodori:adachi_sakura",
        settings=settings,
        irodori_transport=transport,
    )
    assert res1.provider == "irodori-v5"
    assert res1.cache_hit is False
    assert len(calls) == 1
    assert calls[0]["voice"] == "adachi_sakura"
    # Irodori 分支必须保留原书汉字，不做强转假名破坏 ModernBERT-ja 语境读音
    assert "停車場" in calls[0]["text"]

    # 第二次命中磁盘缓存，零重复请求
    res2 = await reading_tts.synthesize_book_tts_chunk(
        None,
        None,
        text="停車場のブリッジを上って降りる。",
        sentences=["停車場のブリッジを上って降りる。"],
        lang="ja",
        model="irodori-v5",
        voice="irodori:adachi_sakura",
        settings=settings,
        irodori_transport=transport,
    )
    assert res2.cache_hit is True
    assert res2.provider == "irodori-v5"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_irodori_non_ja_and_503_fallback_to_fish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HAKONIWA_TTS_BASE_URL", "http://hg.local")
    monkeypatch.setenv("HAKONIWA_TTS_API_KEY", "test-key")
    fish_calls: list[dict] = []
    irodori_calls: list[dict] = []

    def fish_handler(req: httpx.Request) -> httpx.Response:
        fish_calls.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})

    def irodori_busy_handler(req: httpx.Request) -> httpx.Response:
        irodori_calls.append({"path": req.url.path})
        return httpx.Response(503, json={"error": "gpu_busy"})

    fake_conn = AsyncMock()
    fake_conn.fetchrow.return_value = None
    settings = Settings(books_dir=str(tmp_path))

    # 1. 中文文本即使传 model=irodori-v5 也绝不打家里 5070 Ti，直接走 Fish
    res_zh = await reading_tts.synthesize_book_tts_chunk(
        fake_conn,
        None,
        text="窗外的秋风轻轻拂过书页。",
        lang="zh",
        model="irodori-v5",
        voice="14967515a93a405598b043c8d216cd51",
        settings=settings,
        transport=httpx.MockTransport(fish_handler),
        irodori_transport=httpx.MockTransport(irodori_busy_handler),
    )
    assert res_zh.provider == "fish-audio"
    assert len(irodori_calls) == 0
    assert len(fish_calls) == 1

    # 2. 日语文本遇到家里 503 gpu_busy 自动无缝回落 Fish，且把 irodori: 前缀替换成合法 Fish 声线
    res_ja = await reading_tts.synthesize_book_tts_chunk(
        fake_conn,
        None,
        text="しまむらとは変なとこで気があうね。",
        lang="ja",
        model="irodori-v5",
        voice="irodori:adachi_sakura",
        settings=settings,
        transport=httpx.MockTransport(fish_handler),
        irodori_transport=httpx.MockTransport(irodori_busy_handler),
    )
    assert res_ja.provider == "fish-audio"
    assert len(irodori_calls) == 1
    assert len(fish_calls) == 2
    assert not str(fish_calls[-1].get("reference_id") or "").startswith("irodori:")


@pytest.mark.asyncio
async def test_irodori_list_voices_and_preview_cache(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/voices":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "voices": [
                        {"id": "adachi_sakura", "name": "安達桜", "work": "安達としまむら", "cv": "鬼頭明里", "duration_s": 42.1},
                        {"id": "fish_14967515a93a405598b043c8d216cd51", "name": "internal_bridge"},
                    ],
                },
            )
        if req.url.path == "/voices/adachi_sakura/preview":
            return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    fake_conn = AsyncMock()
    fake_conn.fetchrow.return_value = None
    transport = httpx.MockTransport(handler)

    vlist = await reading_tts.list_tts_voices(fake_conn, irodori_transport=transport)
    assert "irodori-v5" in vlist["models"]
    ids = [v["id"] for v in vlist["voices"]]
    assert "irodori:adachi_sakura" in ids
    assert "irodori:fish_14967515a93a405598b043c8d216cd51" not in ids

    settings = Settings(books_dir=str(tmp_path))
    p1 = await reading_tts.synthesize_voice_preview(
        model="irodori-v5",
        voice="irodori:adachi_sakura",
        settings=settings,
        irodori_transport=transport,
    )
    assert p1.provider == "irodori-v5" and p1.cache_hit is False and p1.path.is_file()
    p2 = await reading_tts.synthesize_voice_preview(
        model="irodori-v5",
        voice="irodori:adachi_sakura",
        settings=settings,
        irodori_transport=transport,
    )
    assert p2.cache_hit is True


def test_director_sanitize_irodori_line_preserves_text_and_fixes_tags() -> None:
    from hakoniwa import reading_tts_director

    orig = "いやー、しまむらとは変なとこで気があうね。"
    # 合法精细标签与范围标签完整保留
    ok = reading_tts_director.sanitize_irodori_line(
        "<soft>[playful, teasing]いやー、[soft breathy chuckle]しまむらとは変なとこで気があうね。</soft>",
        orig,
    )
    assert ok == "<soft>[playful, teasing]いやー、[soft breathy chuckle]しまむらとは変なとこで気があうね。</soft>"

    # 非法日文标签、圆括号、未闭合 <whisper> 自动修复
    fixed = reading_tts_director.sanitize_irodori_line(
        "<whisper>[shy, breathy](laughs)[笑い]いやー、しまむらとは変なとこで気があうね。",
        orig,
    )
    assert "(laughs)" not in fixed and "[笑い]" not in fixed
    assert fixed.startswith("<whisper>[shy, breathy]") and fixed.endswith("</whisper>")

    # 若模型擅自篡改原句文字，安全回落保留前缀标签并还原原文
    guarded = reading_tts_director.sanitize_irodori_line(
        "[flustered, sharp]勝手に書き換えた別の台詞。",
        orig,
    )
    assert orig in guarded and "勝手に書き換えた" not in guarded


@pytest.mark.asyncio
async def test_irodori_director_style_continuation_and_fish_fallback_strips_irodori_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HAKONIWA_TTS_BASE_URL", "http://hg.local")
    monkeypatch.setenv("HAKONIWA_TTS_API_KEY", "test-key")
    iro_calls: list[dict] = []
    fish_calls: list[dict] = []

    def iro_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/synthesize":
            iro_calls.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    def iro_down(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "gpu_busy"})

    def fish_handler(req: httpx.Request) -> httpx.Response:
        fish_calls.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})

    settings = Settings(books_dir=str(tmp_path))
    t_iro = httpx.MockTransport(iro_handler)

    # 第一段：透传导演精细标签 + 日语 style_caption（不被 prepare_irodori_text 重复加默认头）
    await reading_tts.synthesize_book_tts_chunk(
        None,
        None,
        book_id=27,
        text="[dry, amused narration]変態王子と笑わない猫の物語が始まる。",
        lang="ja",
        model="irodori-v5",
        voice="irodori:yokodera_youto",
        style_caption="軽快で少し呆れた一人称のツッコミ調",
        settings=settings,
        irodori_transport=t_iro,
    )
    assert len(iro_calls) == 1
    assert iro_calls[0]["text"] == "[dry, amused narration]変態王子と笑わない猫の物語が始まる。"
    assert iro_calls[0]["style_caption"].startswith("軽快で少し呆れた一人称のツッコミ調")
    assert iro_calls[0].get("duration_scale", 1.0) > 1.0
    assert "continuation_audio_b64" not in iro_calls[0]

    # 同书同角色第二段传入 continuation_text 时自动附带前段缓存音频做续写
    await reading_tts.synthesize_book_tts_chunk(
        None,
        None,
        book_id=27,
        text="[calm, reflective narration]そして俺は猫像の前に立っていた。",
        lang="ja",
        model="irodori-v5",
        voice="irodori:yokodera_youto",
        style_caption="落ち着いた語り口",
        continuation_text="変態王子と笑わない猫の物語が始まる。",
        settings=settings,
        irodori_transport=t_iro,
    )
    assert len(iro_calls) == 2
    assert iro_calls[1].get("continuation_audio_b64")
    assert iro_calls[1].get("original_text") == "変態王子と笑わない猫の物語が始まる。"

    # 家里 5070 Ti 不可用回落 Fish 时，必须自动剥离 Irodori 专属 <soft> / [playful, teasing] 防念出英文标签
    fake_conn = AsyncMock()
    fake_conn.fetchrow.return_value = None
    res_fb = await reading_tts.synthesize_book_tts_chunk(
        fake_conn,
        None,
        book_id=27,
        text="<soft>[playful, teasing]横寺さん、[soft breathy chuckle]変態ですね。</soft>",
        lang="ja",
        model="irodori-v5",
        voice="irodori:tsutsukakushi_tsukiko",
        settings=settings,
        transport=httpx.MockTransport(fish_handler),
        irodori_transport=httpx.MockTransport(iro_down),
    )
    assert res_fb.provider == "fish-audio"
    assert len(fish_calls) == 1
    sent_text = str(fish_calls[0].get("input") or fish_calls[0].get("text") or "")
    assert "<soft>" not in sent_text and "[playful, teasing]" not in sent_text and "[soft breathy chuckle]" not in sent_text
    assert "横寺さん" in sent_text and ("変態ですね" in sent_text or "へんたいですね" in sent_text)


def test_director_rich_ratio_and_weak_chapter_threshold() -> None:
    from hakoniwa import reading_tts_director

    lines_good = [
        "[playful, teasing]おはよう！",
        "<soft>[gentle, breathy]また明日ね。</soft>",
        "[dry, amused narration]やれやれ。",
        "[calm, measured narration]普通の文。",
    ]
    assert reading_tts_director._compute_rich_ratio(lines_good) == 0.75
    assert reading_tts_director._compute_rich_ratio(lines_good) >= reading_tts_director.MIN_RICH_RATIO

    lines_weak = [
        "[calm, measured narration]普通の文一。",
        "[conversational, natural]普通の会話。",
        "[calm, measured narration]普通の文二。",
        "[playful, teasing]唯一の演技。",
    ]
    assert reading_tts_director._compute_rich_ratio(lines_weak) == 0.25
    assert reading_tts_director._compute_rich_ratio(lines_weak) < reading_tts_director.MIN_RICH_RATIO


def test_prepare_irodori_text_respects_four_acting_levels() -> None:
    rich = "[flustered, sharp][sharp gasp]<forceful>ち、違うよ！</forceful>"
    t0, s0 = reading_tts_irodori.prepare_irodori_text(rich, style_caption="激しいツッコミ", acting_level=0)
    assert t0 == "[calm, neutral reading]ち、違うよ！" and "ニュートラル" in s0

    t1, s1 = reading_tts_irodori.prepare_irodori_text(rich, style_caption="激しいツッコミ", acting_level=1)
    assert t1 == "[calm, gentle, restrained narration]ち、違うよ！" and "控えめ" in s1

    t2, _ = reading_tts_irodori.prepare_irodori_text(rich, style_caption="自然な会話", acting_level=2)
    assert "<forceful>" not in t2 and "[sharp gasp]" not in t2 and "[flustered, sharp]" in t2

    t3, s3 = reading_tts_irodori.prepare_irodori_text(rich, style_caption="激しいツッコミ", acting_level=3)
    assert t3 == rich and s3 == "激しいツッコミ"


def test_director_rejects_placeholder_roles() -> None:
    from hakoniwa import reading_tts_director

    for bad in ("角色A", "角色B", "角色C", "角色", "未知"):
        assert bad in reading_tts_director._PLACEHOLDER_ROLES
    assert "安達" not in reading_tts_director._PLACEHOLDER_ROLES
    assert "しまむら" not in reading_tts_director._PLACEHOLDER_ROLES


def test_irodori_narration_pacing_dedups_tags_and_adds_breath_pauses() -> None:
    short_src = (
        "[calm, measured narration]一文目です。"
        "[dry, amused narration]二文目です。"
        "[calm, flat narration]三文目です。"
    )
    out_short, style = reading_tts_irodori.prepare_irodori_text(short_src, acting_level=2, role="narration")
    assert out_short.count("narration]") == 1
    # 短句连读不逐句强插 [pause]，保留模型对句号的顺滑自然停顿
    assert "[pause]" not in out_short
    assert "テンポ" in style or "間" in style

    long_para = (
        "[calm, measured narration]一緒に授業をサボっている安達がピンポンしようと言い出したことが、わたしたちの始まりだった。"
        "体育館の二階は少し埃っぽくて、午後の光が斜めに差し込んでいて、窓の外には夏の雲がいつまでも浮かんでいた。"
        "窓際の古びた卓球台のそばに、二人の長い影が静かに伸びていたのだった。\n"
        "少し歩いただけで息が切れるくらい、季節が動いていた。"
    )
    out_long, _ = reading_tts_irodori.prepare_irodori_text(long_para, acting_level=2, role="narration")
    assert "[soft inhalation]" in out_long
    assert "[pause]\n" in out_long


@pytest.mark.asyncio
async def test_tts_bugfix_regressions_zh_middot_tags_routing_cast_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hakoniwa import reading_tts_presets, reading_tts_script

    # 1. 中文译名间隔号「・」不得触发日语误判，且默认空声线回落固定中文旁白
    assert reading_tts._infer_tts_language("弗里德里希・尼采写于巴塞尔。", hint="zh") == "zh"
    assert reading_tts._default_edge_voice_for_text("弗里德里希・尼采") == "zh-CN-XiaoxiaoNeural"
    assert reading_tts_presets.fallback_fish_voice("", "zh") == "faccba1a8ac54016bcfc02761285e67f"

    # 2. Edge 剥离 [whispering]，Fish 保留 [HP -500] / [sic] 并按角色性别稳定哈希分流
    fish_f = reading_tts_presets.fallback_fish_voice("irodori:adachi_sakura", "ja")
    fish_m = reading_tts_presets.fallback_fish_voice("irodori:mono_araragi_koyomi", "ja")
    assert len(fish_f) == 32 and len(fish_m) == 32 and fish_f != fish_m
    assert reading_tts._IRODORI_CONTROL_TAG_RE.sub("", "主角[HP -500]与注脚[sic]仍在") == "主角[HP -500]与注脚[sic]仍在"
    assert reading_tts._TTS_CONTROL_TAG_RE.sub("", "[whispering] <soft>静かだね</soft>").strip() == "静かだね"

    # 3. 显式 s3-pro-free 不被全局 defaults.ja=irodori-v5 劫持，503 gpu_busy 不触发 45s 熔断
    monkeypatch.setenv("HAKONIWA_TTS_BASE_URL", "http://hg.local")
    monkeypatch.setenv("HAKONIWA_TTS_API_KEY", "test-key")
    monkeypatch.setenv("HAKONIWA_IRODORI_TTS_URL", "http://irodori.local")
    reading_tts_irodori.reset_runtime_state()
    iro_calls: list[str] = []
    fish_calls: list[dict] = []

    def _iro(req: httpx.Request) -> httpx.Response:
        iro_calls.append(req.url.path)
        return httpx.Response(503, json={"error": "gpu_busy: lock held"})

    def _fish(req: httpx.Request) -> httpx.Response:
        fish_calls.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})

    conn = AsyncMock()
    conn.fetchrow.side_effect = lambda q, *a: (
        {"value": json.dumps({"ja": {"model": "irodori-v5", "voice": "irodori:aris"}})}
        if "books.tts_defaults" in str(a)
        else None
    )
    res_fish = await reading_tts.synthesize_book_tts_chunk(
        conn,
        None,
        book_id=6,
        text="今日は[HP -500]晴天だ。",
        lang="ja",
        model="s3-pro-free",
        voice="",
        settings=Settings(books_dir=str(tmp_path)),
        transport=httpx.MockTransport(_fish),
        irodori_transport=httpx.MockTransport(_iro),
    )
    assert res_fish.provider == "fish-audio" and not iro_calls
    assert "[HP -500]" in fish_calls[0]["input"]

    # 503 gpu_busy 不触发 _in_cooldown
    res_busy = await reading_tts_irodori.synthesize_via_irodori(
        "おやすみ。", voice="irodori:aris", transport=httpx.MockTransport(_iro),
    )
    assert res_busy is None and not reading_tts_irodori._in_cooldown(None)

    # 4. 垃圾句子残片过滤与前后端 >240 字切句及括号外文夹注净化对齐
    for bad in ("で", "わたし", "だけど日野と永藤", "角色A", "旁白"):
        assert not reading_tts_script.is_valid_speaker_name(bad)
    for good in ("安達", "しまむら", "阿良々木暦", "筒隠月子"):
        assert reading_tts_script.is_valid_speaker_name(good)

    long_para = "、".join(["这是用来测试长句二级切分是否与前端完全一致的一小段话"] * 12) + "。"
    split_lines = reading_tts_script._split_para_for_tts(0, long_para + "还有（Island of despair）的对照[1]。", 0)
    assert len(split_lines) >= 2
    assert all("Island" not in ln["text"] and "[1]" not in ln["text"] for ln in split_lines)

    # 5. _match_prepared_variant 对略微差异句表容错匹配，不轻易报废顶配台本
    prepared_payload = {
        "variants": {
            "deadbeef": {
                "roles": ["旁白", "安達"],
                "uncertain": [],
                "emotions": ["soft", "excited"],
                "irodori_lines": ["[soft] 今日ね。", "[excited] 「行こう！」"],
                "style_captions": ["優しい朗読", "元気よく"],
                "norm_texts": ["今日ね", "行こう"],
            }
        }
    }
    matched = reading_tts_script._match_prepared_variant(
        prepared_payload,
        [{"id": 0, "text": "今日ね"}, {"id": 1, "text": "行こ"}, {"id": 2, "text": "う"}],
    )
    assert matched is not None and matched["roles"] == ["旁白", "安達", "安達"]
    assert matched["irodori_lines"][1] == "[excited] 「行こう！」" and matched["irodori_lines"][2] == ""


def test_director_model_uses_hakoniwa_slots_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from hakoniwa import reading_tts_director

    monkeypatch.delenv("HAKONIWA_TTS_DIRECTOR_MODEL", raising=False)
    monkeypatch.setattr(reading_tts_director, "DEFAULT_DIRECTOR_MODEL", "")

    cfg = SimpleNamespace(model_fast="slot/hakoniwa-fast", model_deep="slot/hakoniwa-deep")
    assert reading_tts_director._director_model(cfg, high_accuracy=False) == "slot/hakoniwa-fast"
    assert reading_tts_director._director_model(cfg, high_accuracy=True) == "slot/hakoniwa-deep"

    empty_cfg = SimpleNamespace()
    assert reading_tts_director._director_model(empty_cfg, high_accuracy=False) == "slot/hakoniwa-fast"
    assert reading_tts_director._director_model(empty_cfg, high_accuracy=True) == "slot/hakoniwa-deep"

    monkeypatch.setenv("HAKONIWA_TTS_DIRECTOR_MODEL", "custom-override-model")
    assert reading_tts_director._director_model(cfg, high_accuracy=False) == "custom-override-model"
    assert reading_tts_director._director_model(cfg, high_accuracy=True) == "custom-override-model"


def test_polish_all_delivery_tag_dedup_and_supporting_voice_pool() -> None:
    from hakoniwa import reading_tts_director, reading_tts_presets

    # 1. 全类型 Delivery Tag 去重（涵盖非 narration 结尾标签），并在跨段/长句保留温和气口
    narr_src = (
        "[deadpan, flat, calm]体育館の二階はいつも少し埃っぽくて、午後の光が窓から斜めに差し込んでいて、夏の匂いがしていた。"
        "[melancholic, soft]だから私はラケットを握り直した。"
        "[hesitant, nervous]\n少し歩いただけで息が切れるくらいだった。"
    )
    narr_out, _ = reading_tts_irodori.prepare_irodori_text(narr_src, acting_level=3, role="narration")
    assert "[deadpan, flat, calm]" in narr_out
    assert "[melancholic, soft]" not in narr_out
    assert "[hesitant, nervous]" not in narr_out
    assert "[pause]\n" in narr_out and "[soft inhalation]" not in narr_out

    dlg_src = (
        "[playful, teasing]おはよう！[soft breathy chuckle]"
        "[playful, animated]今日も元気だね。"
        "[flustered, sharp]えっ、嘘でしょ！"
        "[stern, forceful]黙りなさい！"
    )
    dlg_out, _ = reading_tts_irodori.prepare_irodori_text(dlg_src, acting_level=3, role="dialogue")
    assert "[playful, teasing]" in dlg_out
    assert "[soft breathy chuckle]" in dlg_out
    assert "[playful, animated]" not in dlg_out
    assert "[flustered, sharp]" in dlg_out
    assert "[stern, forceful]" not in dlg_out

    # 2. 8 档原生通用配角池按性别与年龄画像精准匹配（不乱撞性别、不落到随机 Fish 预设）
    cast = reading_tts_presets.assign_cast_voices(
        speakers=[
            {"name": "しまむら妹", "gender": "neutral", "archetype": ""},
            {"name": "しまむら母", "gender": "neutral", "archetype": ""},
            {"name": "校長", "gender": "neutral", "archetype": ""},
            {"name": "数学教師", "gender": "neutral", "archetype": ""},
            {"name": "男子生徒", "gender": "neutral", "archetype": ""},
        ],
        lang="ja",
        engine="fish-audio",
        narrator_voice="irodori:shimamura_hougetsu",
        prefer_irodori_supporting=True,
    )
    assert cast["しまむら妹"] == "irodori:sup_child_girl"
    assert cast["しまむら母"] == "irodori:sup_female_mature"
    assert cast["校長"] == "irodori:sup_male_elder"
    assert cast["数学教師"] == "irodori:sup_male_mature"
    assert cast["男子生徒"] == "irodori:sup_male_teen"

    # 离线回落 Fish 时，通用配角池同样按性别严格分流
    fb_m = reading_tts_presets.fallback_fish_voice("irodori:sup_male_mature", "ja")
    fb_f = reading_tts_presets.fallback_fish_voice("irodori:sup_child_girl", "ja")
    assert fb_m in reading_tts_presets._JA_FISH_MALE_IDS
    assert fb_f in reading_tts_presets._JA_FISH_FEMALE_IDS

    # 3. 规范别名归一、去重已知角色与精准精标率口径
    alias_map, known = reading_tts_director.build_series_alias_map(
        "安達としまむら",
        series_meta={
            "characters": [
                {"name": "島村抱月", "aliases": ["しまむら", "島村"]},
                {"name": "安達桜", "aliases": ["安達"]},
            ]
        },
        cast_map={
            "しまむら": "irodori:shimamura_hougetsu",
            "島村": "irodori:shimamura_hougetsu",
            "島村抱月": "irodori:shimamura_hougetsu",
            "安達": "irodori:adachi_sakura",
            "安達桜": "irodori:adachi_sakura",
        },
    )
    assert alias_map["島村抱月"] == "しまむら"
    assert alias_map["島村"] == "しまむら"
    assert alias_map["安達桜"] == "安達"
    assert "しまむら" in known and "島村抱月" not in known and "島村" not in known

    payload = {
        "director_version": reading_tts_director.DIRECTOR_VERSION,
        "speakers": [
            {"name": "しまむら", "gender": "female", "named": True, "trait": ""},
            {"name": "島村抱月", "gender": "female", "named": True, "trait": ""},
            {"name": "島村の妹", "gender": "neutral", "named": False, "trait": ""},
            {"name": "しまむらの妹", "gender": "neutral", "named": False, "trait": ""},
        ],
        "variants": {
            "d1": {
                "roles": ["しまむら", "島村抱月", "島村の妹", "しまむらの妹", "安達の母親"],
                "irodori_lines": [
                    "[calm, measured narration]一文目。",
                    "[calm, measured narration]二文目。",
                    "[cheerful, lively]お姉ちゃん！",
                    "[calm, measured narration]三文目。",
                    "[warm, calm]おかえり。",
                ],
                "style_captions": [
                    "穏やかに回想を開く、ゆったりした語り",
                    "落ち着いた自然な朗読調",
                    "明るく無邪気な会話口調",
                    "蒸し暑さを含みつつ淡々と情景を置く",
                    "温かく落ち着いた母親の語り口",
                ],
            }
        },
    }
    cleaned, changed = reading_tts_director.clean_prepared_chapter_payload(payload, alias_map)
    assert changed is True
    assert cleaned["variants"]["d1"]["roles"] == ["しまむら", "しまむら", "しまむら妹", "しまむら妹", "安達母"]
    # 5 句中 4 句有精细标签或 AI 定制日语演出指导，仅第 2 句是默认兜底 -> 0.8
    assert cleaned["rich_ratio"] == 0.8
    sp_by_name = {s["name"]: s for s in cleaned["speakers"]}
    assert set(sp_by_name.keys()) == {"しまむら", "しまむら妹", "安達母"}
    assert sp_by_name["しまむら妹"]["archetype"] == "child"
    assert sp_by_name["安達母"]["archetype"] == "female_mature"


@pytest.mark.asyncio
async def test_irodori_continuation_requires_exact_prior_hash(tmp_path: Path) -> None:
    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/synthesize":
            calls.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    settings = Settings(books_dir=str(tmp_path))
    transport = httpx.MockTransport(handler)
    reading_tts._RECENT_IRODORI_AUDIO.clear()

    # 第 1 块完成合成并记录精确哈希
    await reading_tts.synthesize_book_tts_chunk(
        None,
        None,
        book_id=99,
        text="[calm, measured narration]体育館の二階はいつも静かだった。",
        lang="ja",
        model="irodori-v5",
        voice="irodori:shimamura_hougetsu",
        settings=settings,
        irodori_transport=transport,
    )
    # 乱序请求传入尚未合成的第 2 块文本作为 continuation_text：必须严格拒接旧的第 1 块音频，绝不图文错配
    await reading_tts.synthesize_book_tts_chunk(
        None,
        None,
        book_id=99,
        text="[calm, measured narration]だから私は階段を上った。",
        lang="ja",
        model="irodori-v5",
        voice="irodori:shimamura_hougetsu",
        continuation_text="これはまだ合成されていない二番目のチャンクです。",
        settings=settings,
        irodori_transport=transport,
    )
    assert len(calls) == 2
    assert "continuation_audio_b64" not in calls[1]


@pytest.mark.asyncio
async def test_irodori_synthesize_uses_35s_timeout_for_cold_load(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_timeouts: list[httpx.Timeout] = []
    real_async_client = httpx.AsyncClient

    def _recording_client(*args, **kwargs):
        if isinstance(kwargs.get("timeout"), httpx.Timeout):
            seen_timeouts.append(kwargs["timeout"])
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(reading_tts_irodori.httpx, "AsyncClient", _recording_client)
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=_fake_mp3_bytes(), headers={"content-type": "audio/mpeg"})
    )

    out = await reading_tts_irodori.synthesize_via_irodori(
        "夜の風が静かに窓を揺らす。",
        voice="irodori:shimamura_hougetsu",
        transport=transport,
    )
    assert out is not None
    assert len(seen_timeouts) == 1
    assert seen_timeouts[0].read == 35.0
    assert seen_timeouts[0].connect == 2.5


@pytest.mark.asyncio
async def test_director_chat_with_fallback_prefers_multi_model_pool() -> None:
    from hakoniwa import reading_tts_director
    from hakoniwa.brain.llm import LLMError

    called: list[str] = []

    class _FakeLLM:
        async def chat(self, model, sys_prompt, messages, tools, max_tokens=4096):
            called.append(model)
            if model == "swe-2-1":
                raise LLMError("503 忙")
            return type("R", (), {"text": '{"ok": true}'})()

    cfg = type("Cfg", (), {"model_fast": "slot/hakoniwa-fast", "model_deep": "slot/hakoniwa-deep"})()
    text = await reading_tts_director._chat_with_fallback(
        _FakeLLM(),
        cfg,
        "sys",
        "user",
        preferred_models=["swe-2-1", "grok-4.7"],
    )
    assert text == '{"ok": true}'
    assert called[0] == "swe-2-1"
    assert "grok-4.7" in called
    assert "slot/hakoniwa-fast" not in called


@pytest.mark.asyncio
async def test_director_book_script_queue_limits_concurrent_books(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from hakoniwa import reading_tts_director

    monkeypatch.setattr(reading_tts_director, "_BOOK_SCRIPT_SEM", asyncio.Semaphore(2))
    queued_books: list[int] = []
    active = 0
    peak = 0

    class _DummyCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    class _DummyPool:
        def acquire(self):
            return _DummyCtx()

    async def _fake_save(conn, bid, patch, actor="owner"):
        if patch.get("script_status") == "queued":
            queued_books.append(bid)

    async def _fake_locked(pool, sealer, book_id, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return {"ok": True, "book_id": book_id}

    monkeypatch.setattr(reading_tts_director, "_save_prep_state", _fake_save)
    monkeypatch.setattr(reading_tts_director, "_direct_book_chapters_locked", _fake_locked)

    results = await asyncio.gather(
        *(reading_tts_director.direct_book_chapters(_DummyPool(), object(), bid) for bid in range(1, 6))
    )
    assert len(results) == 5
    assert all(r["ok"] for r in results)
    assert peak == 2
    assert len(queued_books) == 3




