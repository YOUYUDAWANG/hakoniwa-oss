"""同一首歌的判定（music_match，2026-11-18）：网上的歌曲库里有没有、几份是不是同一首。纯逻辑，不要库。"""

from __future__ import annotations

from hakoniwa import music_match, music_online

M = music_match


def lib(*rows):
    return M.Index([dict(r) for r in rows])


def test_same_recording_is_found_even_when_the_artist_is_written_differently():
    """线上 2026-11-17：曲库里《Agitato》的歌手写的是罗马字 Hatsuboshi Gakuen，网上写 初星学園。原来两套规则都没认出来，
    点了红心又送去入库一份。时长差 8 秒内（跨母带容差）算同一个录音。"""
    idx = lib({"id": "BW", "title": "Agitato", "artist": "Hatsuboshi Gakuen, Ryo'LEFTY'Miyata", "duration": 233})
    assert idx.find("Agitato", "初星学園", 233.4)["id"] == "BW"
    assert idx.find("Agitato", "初星学園", 239.0)["id"] == "BW"      # 跨母带 6 秒容差
    # 时长不知道、歌手又对不上：不敢说是同一首
    assert idx.find("Agitato", "初星学園") is None
    # 时长差得多：不是同一个录音
    assert idx.find("Agitato", "初星学園", 251) is None


def test_is_non_song_blocks_only_inst_streams_and_talk_while_allowing_tv_size_and_long_tracks():
    # 纯伴奏：严谨词边界
    for bad in ("夜の歌 (Instrumental)", "夜の歌 Inst.", "夜の歌 (inst)", "夜の歌 -off vocal-", "夜の歌 カラオケ",
                "夜の歌 (伴奏)", "夜の歌 Minus One", "夜の歌 [Karaoke]"):
        assert M.is_non_song(bad) is True, bad
    for ok in ("Instagram", "Instinct", "Instant Crush"):
        assert M.is_non_song(ok) is False, ok

    # 一小时直播 / 超长合集
    for bad in ("【歌枠】週末夜に歌う", "作业用BGM", "作業用メドレー", "全曲集", "深夜直播唱歌", "【配信】弾き語り"):
        assert M.is_non_song(bad) is True, bad
    assert M.is_non_song("普通长直播", duration=3600) is True
    assert M.is_non_song("普通48分钟合集", duration=2900) is True
    assert M.is_non_song("交響曲第9番", duration=3000) is False          # 正规乐章 45~60min 放行
    assert M.is_non_song("夜の歌", album="配信限定シングル") is False     # 专辑标「配信限定」不误杀

    # MC / 谈话音轨
    for bad in ("MC", "MC1", "MC - 挨拶", "曲名 (MC)", "【MC】メンバー紹介", "公演OPトーク", "フリートーク",
                "Interlude Talk", "Talk Track 1", "ボイスドラマ 第1話", "Audio Drama", "广播剧 第一集",
                "声优语音留言", "ラジオ番組", "深夜雑談", "朗読劇", "メンバーコメント", "Skit #1"):
        assert M.is_non_song(bad) is True, bad
    # 正常歌不误杀
    for ok in ("ドラマツルギー", "ガールズトーク", "Talking to the Moon", "Drama"):
        assert M.is_non_song(ok) is False, ok
    assert M.is_non_song("U Can't Touch This", artist="MC Hammer") is False

    # 用户拍板：绝不挡 TV Size / Short Ver / 正规 10~25 分钟长曲 / 没带时长的歌
    for ok, dur in (("青春コンプレックス (TV Size)", 90), ("夜の歌 Short Ver.", 85),
                    ("交错长曲", 900), ("史诗后摇", 1500), ("首页没带时长的歌", 0)):
        assert M.is_non_song(ok, duration=dur) is False, (ok, dur)


def test_cover_tail_and_feat_do_not_split_a_song_but_live_and_studio_stay_apart():
    idx = lib(
        {"id": "AG", "title": "メクルメ", "artist": "ヰ世界情緒", "album": "メクルメ (Cover)", "duration": 230},
        {"id": "LV", "title": "レプリカ", "artist": "ヰ世界情緒", "album": "CANDY LIVE", "duration": 262},
    )
    assert idx.find("メクルメ (Cover)", "ヰ世界情緒", 229.6)["id"] == "AG"
    assert idx.find("メクルメ feat. 誰か", "ヰ世界情緒")["id"] == "AG"
    # 曲库里那份是现场（专辑名写着 LIVE），网上这份是录音室版：不是同一首
    assert idx.find("レプリカ", "ヰ世界情緒", 251, "レプリカ") is None
    # 网上也是那场现场：是同一首
    assert idx.find("レプリカ", "ヰ世界情緒", 262, "CANDY LIVE")["id"] == "LV"


def test_an_instrumental_with_the_same_length_is_not_the_song():
    """线上 2026-11-18：「Agitato [Instrumental]」和原唱一样长，靠时长被认成了曲库里的原唱。歌名里写明的版本不一样就不是同一首。"""
    idx = lib({"id": "BW", "title": "Agitato", "artist": "Hatsuboshi Gakuen", "duration": 233})
    assert idx.find("Agitato [Instrumental]", "初星学園", 233) is None
    assert idx.find("Agitato (Live)", "初星学園", 233) is None
    assert idx.find("Agitato - off vocal -", "Hatsuboshi Gakuen", 233) is None


def test_a_much_longer_or_shorter_cut_is_another_version():
    idx = lib({"id": "S", "title": "春泥棒", "artist": "ヨルシカ", "duration": 300})
    assert idx.find("春泥棒", "ヨルシカ", 301)["id"] == "S"
    assert idx.find("春泥棒", "ヨルシカ", 90) is None              # TV size 没写在标题里也分得开


def test_video_titles_are_split_before_matching():
    idx = lib({"id": "Y", "title": "夜の歌", "artist": "甲歌手", "duration": 200})
    tr = {"id": "online:youtube:vid1", "provider": "youtube", "title": "【歌ってみた】夜の歌 covered by 甲歌手", "artist": "甲歌手 Official", "duration": 201}
    assert idx.find_track(tr)["id"] == "Y"


def test_the_closest_library_copy_wins():
    idx = lib(
        {"id": "single", "title": "春泥棒", "artist": "ヨルシカ", "duration": 299, "play_count": 1},
        {"id": "album", "title": "春泥棒", "artist": "ヨルシカ", "duration": 300, "play_count": 9, "starred": 1},
        {"id": "inst", "title": "春泥棒 (Instrumental)", "artist": "ヨルシカ", "duration": 300},
    )
    assert idx.find("春泥棒", "ヨルシカ", 300)["id"] == "album"
    assert idx.find("春泥棒", "ヨルシカ")["id"] == "album"               # 不知道时长：点过红心、听得多的那份


def test_online_lists_swap_in_the_library_copy_and_search_marks_it():
    idx = lib({"id": "L1", "title": "アイドル", "artist": "YOASOBI", "album": "THE BOOK 3", "album_id": "al3", "duration": 213, "play_count": 4, "starred": 1})
    online = [
        {"id": "online:netease:1", "provider": "netease", "title": "アイドル", "artist": "YOASOBI", "duration": 213.4, "releaseDate": "2023-04-12"},
        {"id": "online:netease:2", "provider": "netease", "title": "群青", "artist": "YOASOBI", "duration": 250},
    ]
    out = M.prefer_library(online, idx)
    assert out[0]["id"] == "L1" and out[0]["starred"] is True and out[0]["playCount"] == 4
    assert out[0]["onlineId"] == "online:netease:1" and out[0]["releaseDate"] == "2023-04-12"
    assert out[1] is online[1]
    assert M.mark(online, idx) == 1 and online[0]["libraryId"] == "L1" and online[0]["library"]["id"] == "L1" and "libraryId" not in online[1]


def test_group_puts_copies_of_one_song_together():
    items = [M.Item.of(t, a, d, al) for t, a, d, al in [
        ("春泥棒", "ヨルシカ", 300, "春泥棒"), ("レプリカ", "ヰ世界情緒", 262, "CANDY LIVE"), ("春泥棒", "ヨルシカ", 300, "創作"),
        ("レプリカ (Cover)", "ヰ世界情緒", 250, "レプリカ (Cover)"), ("春泥棒", "ヨルシカ", 299, "春泥棒")]]
    groups = M.group(items)
    assert [len(g) for g in groups] == [3, 1, 1]


def test_search_only_asks_the_four_sources():
    """2026-11-18 起搜歌只问网易云、QQ、酷我、YouTube Music 四家。"""
    assert music_online.search_sources("all") == "netease,qq,kuwo,youtube"
    assert music_online.search_sources("") == "netease,qq,kuwo,youtube"
    assert music_online.search_sources("qq,kugou,QQ") == "qq"
    assert music_online.search_sources("bilibili") == "netease,qq,kuwo,youtube"


def test_cover_is_retried_when_the_gateway_is_busy():
    """网关同时只放 4 个封面，多了回 429。音乐人页一屏几十张专辑，原来八成成了占位图（2026-11-18 线上）。被拒要稍等再试。"""
    import asyncio

    import httpx

    calls = []

    def handler(req):
        calls.append(req.url.params.get("ref"))
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "封面加载中"})
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})

    async def run():
        oc = music_online.OnlineClient("http://online.test", "", "k", "u", transport=httpx.MockTransport(handler))
        async with oc:
            return await oc.cover_bytes("netease-album:1", 300)

    old = music_online.COVER_RETRY
    music_online.COVER_RETRY = (0.01, 0.01, 0.01)
    try:
        assert asyncio.run(run()) == (b"\x89PNG", "image/png") and len(calls) == 2
    finally:
        music_online.COVER_RETRY = old
