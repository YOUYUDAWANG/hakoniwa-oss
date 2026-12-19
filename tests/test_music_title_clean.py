"""歌名歌手清洗：视频标题拆成歌名、演唱者、原唱，给歌词查找用（2026-11-18）。"""
import pytest

from hakoniwa import music_media
from hakoniwa import music_title_clean as tc

CASES = [
    # 回归：这首在听歌页查不到歌词（用户 2026-11-18 截图）
    ("【歌ってみた】Whisper Whisper Whisper by 花譜", "花譜", "Whisper Whisper Whisper (Cover)", "花譜"),
    ("【歌ってみた】ファタール / covered by ヰ世界情緒 × 夜乃くろむ", "ヰ世界情緒", "ファタール (Cover)", "ヰ世界情緒 × 夜乃くろむ"),
    ("Prema - 藤井風 Covered by 理芽 / RIM｜from 神椿【歌ってみた】", "理芽", "Prema (原唱: 藤井風) (Cover)", "理芽 / RIM"),
    ("天国 - Mrs. GREEN APPLE / 町田ちま(Cover)", "町田ちま", "天国 (原唱: Mrs. GREEN APPLE) (Cover)", "町田ちま"),
    ("IRIS OUT - 米津玄師 / AZKi (cover)", "AZKi", "IRIS OUT (原唱: 米津玄師) (Cover)", "AZKi"),
    ("花譜 # 125「邂逅」【オリジナルMV】", "花譜", "邂逅", "花譜"),
]


@pytest.mark.parametrize("title,artist,want,performer", CASES)
def test_rule_clean_video_titles(title, artist, want, performer):
    got = tc.rule_clean(title, artist)
    assert got and tc.search_title(got) == want and got["performer"] == performer
    # 洗出来的写法 music_media 认：剥掉后缀就是纯歌名，原唱进了原唱列表
    base, _feats, origins = music_media.extract_title_info(tc.search_title(got))
    assert base == got["title"] and origins == ([got["origin"]] if got["origin"] else [])


@pytest.mark.parametrize("title", ["過去を喰らう", "Re:Re: (Live Cover)", "晴る (Live)", "ビビビビ (Cover Live)", "夜に駆ける", "光 / Hikari", "A / B"])
def test_clean_titles_are_left_alone(title):
    assert not tc.looks_dirty(title) and tc.rule_clean(title, "花譜") is None


def test_bilingual_slash_titles_are_never_turned_into_covers():
    """回归：双语标题含 ' / ' 绝不能被误拆成翻唱歌手并标 cover=True。"""
    assert tc.rule_clean("光 / Hikari", "宇多田ヒカル") is None
    assert tc.rule_clean("A / B", "Someone") is None
    mv = tc.rule_clean("【MV】光 / Hikari", "宇多田ヒカル")
    assert mv == {"title": "光 / Hikari", "performer": "宇多田ヒカル", "origin": "", "cover": False, "by": "rule"}
    # 右侧正好是上传者名时可拆歌手，但仍不标 cover
    mv_artist = tc.rule_clean("【MV】夜に駆ける / YOASOBI", "YOASOBI Official")
    assert mv_artist == {"title": "夜に駆ける", "performer": "YOASOBI", "origin": "", "cover": False, "by": "rule"}
    # 全链路统一翻唱格式
    assert tc.format_cover_title("なんでもないや", origin="RADWIMPS") == "なんでもないや (原唱: RADWIMPS) (Cover)"
    assert tc.format_cover_title("夜の歌", cover=True) == "夜の歌 (Cover)"
    assert "不要改写" not in tc.SYSTEM and "规范化" in tc.SYSTEM


def test_model_reply_accepts_normalization_and_rejects_non_json():
    raw = "【歌ってみた】Whisper Whisper Whisper by 花譜"
    ok = tc.parse_reply('好的 {"title": "Whisper Whisper Whisper", "performer": "花譜", "original_artist": "ピノキオピー", "cover": true}', raw, "花譜")
    assert ok == {"title": "Whisper Whisper Whisper", "performer": "花譜", "origin": "ピノキオピー", "cover": True, "by": "model"}
    # W3-9：模型规范化/译名不再被严格子串校验丢弃
    norm = tc.parse_reply('{"title": "ウィスパー", "performer": "花譜", "cover": true}', raw, "花譜")
    assert norm == {"title": "ウィスパー", "performer": "花譜", "origin": "", "cover": True, "by": "model"}
    assert tc.parse_reply("没法判断", raw, "花譜") is None


class _Checker:
    ready = True


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_asks_model_once_and_remembers(pool, clean, monkeypatch):
    raw, calls = "【歌ってみた】Whisper Whisper Whisper by 花譜", []

    async def fake(checker, title, artist):
        calls.append(title)
        return {"title": "Whisper Whisper Whisper", "performer": "花譜", "origin": "ピノキオピー", "cover": True, "by": "model"}

    monkeypatch.setattr(tc, "ask_model", fake)
    assert (await tc.resolve(pool, raw, "花譜"))["by"] == "rule"                    # 没模型的那一趟：规则的先用着，不记
    first = await tc.resolve(pool, raw, "花譜", _Checker())
    assert tc.search_title(first) == "Whisper Whisper Whisper (原唱: ピノキオピー) (Cover)"
    assert (await tc.resolve(pool, raw, "花譜"))["by"] == "model" and calls == [raw]  # 记下了：以后没模型也用它，不再问
    assert await tc.resolve(pool, "過去を喰らう", "花譜", _Checker()) is None and calls == [raw]


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_does_not_permanently_cache_model_failure(pool, clean, monkeypatch):
    raw, calls = "【MV】謎のタイトル / よくわからない", []

    async def fake(checker, title, artist):
        calls.append(title)
        return None

    monkeypatch.setattr(tc, "ask_model", fake)
    await tc.resolve(pool, raw, "誰か", _Checker())
    await tc.resolve(pool, raw, "誰か", _Checker())
    assert calls == [raw, raw]                                                        # W3-9：模型这次失败不永久缓存空结果，下次还能重试


def test_video_titles_are_shown_clean_in_lists():
    """回归（2026-11-18）：清洗只接了找歌词，听歌页上显示的还是「歌名 / 谁 cover」这种视频标题。"""
    from hakoniwa import music_online

    raw = "おやすみ泣き声、さよなら歌姫 / 柘榴シロ cover"
    t = music_online.normalize_track({"id": "online:youtube:aaaaaaaaaaa", "provider": "youtube", "title": raw, "artist": "柘榴シロ", "album": raw, "durationMs": 200000})
    assert (t["title"], t["artist"], t["album"]) == ("おやすみ泣き声、さよなら歌姫 (Cover)", "柘榴シロ", "おやすみ泣き声、さよなら歌姫 (Cover)")
    t = music_online.normalize_track({"id": "online:youtube:bbbbbbbbbbb", "provider": "youtube", "title": "【歌ってみた】Whisper Whisper Whisper by 花譜", "artist": "YouTube Music", "album": "観測"})
    assert (t["title"], t["artist"], t["album"]) == ("Whisper Whisper Whisper (Cover)", "花譜", "観測")
    # 本来就干净的、别的音源的，不动
    t = music_online.normalize_track({"id": "online:youtube:ccccccccccc", "provider": "youtube", "title": "過去を喰らう", "artist": "花譜", "album": "観測"})
    assert (t["title"], t["album"]) == ("過去を喰らう", "観測")
    t = music_online.normalize_track({"id": "online:netease:123", "provider": "netease", "title": "A / B cover", "artist": "X"})
    assert t["title"] == "A / B cover"


def test_channel_names_are_cleaned_as_artists():
    from hakoniwa import music_online

    assert tc.clean_artist("城瀬いすみ / Shirose Isumi【にじさんじ】") == "城瀬いすみ / Shirose Isumi"
    assert tc.clean_artist("花譜 -KAF- Official Channel") == "花譜 -KAF-"
    assert tc.clean_artist("ヨルシカ - Topic") == "ヨルシカ" and tc.clean_artist("【公式】") == "【公式】" and tc.clean_artist("花譜") == "花譜"
    t = music_online.normalize_track({"id": "online:youtube:ddddddddddd", "provider": "youtube", "title": "乙女解剖", "artist": "城瀬いすみ【にじさんじ】、ヨルシカ - Topic"})
    assert t["artist"] == "城瀬いすみ、ヨルシカ"


def test_live_event_names_are_never_treated_as_song_title_or_origin():
    """回归（2026-11-28）：明透《Surges - サンライトLIVE (Cover)》等曲目曾把演唱会名当歌名或原唱。"""
    for raw, want_title in [
        ("First Love - サンライトLIVE 2 (Cover)", "First Love"),
        ("Surges - サンライトLIVE (Cover)", "Surges"),
        ("真夜中のメリーゴーランド - サンライトLIVE (Cover)", "真夜中のメリーゴーランド"),
        ("銀河 at I SCREAM LIVE (Cover)", "銀河"),
    ]:
        got = tc.rule_clean(raw, "明透")
        assert got and got["title"] == want_title and got["origin"] == "" and got["cover"] is True

    # 模型若幻觉把演唱会名当歌名、把歌名当原唱：直接拒绝；若把演唱会名写进原唱：清空原唱
    assert tc.parse_reply('{"title": "サンライトLIVE", "performer": "明透", "original_artist": "Surges", "cover": true}',
                          "Surges - サンライトLIVE (Cover)", "明透") is None
    cleaned = tc.parse_reply('{"title": "真夜中のメリーゴーランド", "performer": "明透", "original_artist": "サンライトLIVE", "cover": true}',
                             "真夜中のメリーゴーランド - サンライトLIVE (Cover)", "明透")
    assert cleaned == {"title": "真夜中のメリーゴーランド", "performer": "明透", "origin": "", "cover": True, "by": "model"}

