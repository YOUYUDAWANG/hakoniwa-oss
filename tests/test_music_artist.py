"""音乐人页（music_artist，2026-11-18）：曲库加网易云、QQ、酷我、YouTube Music 四家去重后合成一份全集。纯逻辑，不要库。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict

import pytest

from hakoniwa import music_artist as A
from hakoniwa import music_match, music_online


def lib_song(sid, title, dur, plays=0, starred=False, album="", year=None):
    return {"id": sid, "title": title, "artist": "鹿乃", "album": album, "duration": dur, "playCount": plays, "starred": starred, "year": year}


def net(sid, title, dur, provider="netease", artist="鹿乃", date="", hot=None):
    t = {"id": f"online:{provider}:{sid}", "provider": provider, "title": title, "artist": artist, "duration": dur, "releaseDate": date}
    if hot is not None:
        t["_hot"] = hot
    return t


def test_four_sources_and_the_library_become_one_list_with_each_song_once():
    library = [
        lib_song("L1", "心做し", 270, plays=12, album="メリー"),
        lib_song("L1b", "心做し", 270, plays=1, album="three"),          # 同一首在曲库里两份：并成一条，算两份的播放
        lib_song("L2", "アイロニ", 250, plays=4),
    ]
    online = {
        "netease": [net(1, "心做し", 269.7, date="2015-12-31", hot=0), net(2, "Hiraeth", 230, date="2025-07-02", hot=1)],
        "qq": [net("q2", "Hiraeth", 230.4, provider="qq", date="2025-07-02")],
        "kuwo": [net(3, "アイロニ", 0, provider="kuwo")],
        "youtube": [net("v1", "Hiraeth (Official Audio)", 231, provider="youtube")],
    }
    songs = A.merge_songs(library, online, None)
    titles = [s["title"] for s in songs]
    assert titles == ["心做し", "アイロニ", "Hiraeth"]
    kokoro, ironi, hiraeth = songs
    assert kokoro["id"] == "L1" and kokoro["plays"] == 13 and kokoro["inLibrary"] and kokoro["hot"] == 0
    assert kokoro["releaseDate"] == "2015-12-31" and kokoro["sources"] == ["local", "netease"]
    assert [v["id"] for v in kokoro["_variants"]] == ["L1", "L1b", "online:netease:1"]
    assert ironi["sources"] == ["local", "kuwo"]
    assert not hiraeth["inLibrary"] and hiraeth["sources"] == ["netease", "qq", "youtube"] and hiraeth["hot"] == 1
    assert "_hot" not in hiraeth and all("_hot" not in v for v in hiraeth["_variants"])


def test_a_song_filed_under_another_artist_name_in_the_library_counts_as_owned():
    """网上那首在曲库里挂在罗马字的歌手名下（同一张专辑）：也是曲库已有，用曲库那首。"""
    idx = music_match.Index([{"id": "R1", "title": "Agitato", "artist": "Hatsuboshi Gakuen", "duration": 233, "play_count": 3, "album": "Campus mode!!"}])
    songs = A.merge_songs([], {"netease": [net(9, "Agitato", 233.2, artist="初星学園", date="2025-01-01") | {"album": "Campus mode!!"}]}, idx)
    assert len(songs) == 1 and songs[0]["id"] == "R1" and songs[0]["inLibrary"] and songs[0]["onlineId"] == "online:netease:9"
    assert songs[0]["sources"] == ["local", "netease"] and songs[0]["plays"] == 3


def test_an_online_copy_of_the_artists_own_library_song_keeps_its_source_and_rank():
    """线上 2026-11-18：网上那首换成曲库那首以后，和曲库原有那条编号一样，去重时丢掉了它带的「哪家有」「热门第几」「发行日期」，
    来源筛选里 YT Music 一首都没有、热门排不出来。"""
    library = [lib_song("L1", "心做し", 270, plays=5)]
    idx = music_match.Index([{"id": "L1", "title": "心做し", "artist": "鹿乃", "duration": 270, "play_count": 5}])
    online = {"netease": [net(1, "心做し", 270, date="2015-12-31", hot=3)], "youtube": [net("v", "心做し", 270.5, provider="youtube")]}
    [e] = A.merge_songs(library, online, idx)
    assert e["id"] == "L1" and e["sources"] == ["local", "netease", "youtube"] and e["hot"] == 3 and e["releaseDate"] == "2015-12-31"
    assert e["plays"] == 5 and e["_variants"] is None          # 只有曲库那一份：不用切


def test_albums_from_the_library_pick_up_the_online_date_and_type():
    library = [{"id": "al1", "name": "メリー", "songCount": 10, "year": None}, {"id": "al2", "name": "SAKURA [单曲归档]", "songCount": 1}]
    online = [
        {"id": "100", "title": "メリー", "releaseDate": "2015-12-31", "kind": "专辑", "songCount": 10, "provider": "netease"},
        {"id": "q100", "title": "メリー", "releaseDate": "2015-12-31", "kind": "专辑", "provider": "qq"},
        {"id": "101", "title": "Hiraeth", "releaseDate": "2025-07-02", "kind": "EP/Single", "songCount": 1, "provider": "netease"},
        {"id": "102", "title": "rye", "releaseDate": "2016-08-31", "kind": "EP/Single", "songCount": 5, "provider": "netease"},
    ]
    albums = A.merge_albums(library, online)
    by = {a.get("name") or a.get("title"): a for a in albums}
    assert [a.get("name") or a.get("title") for a in albums][:3] == ["Hiraeth", "rye", "メリー"]     # 新的在前，没日期的最后
    assert by["メリー"]["inLibrary"] and by["メリー"]["releaseDate"] == "2015-12-31" and by["メリー"]["sources"] == ["local", "netease", "qq"]
    assert by["Hiraeth"]["kind"] == "单曲" and by["rye"]["kind"] == "EP" and by["SAKURA [单曲归档]"]["kind"] == "单曲"
    assert len(albums) == 4


def test_the_online_artist_must_match_by_name_or_alias():
    cands = [{"id": "1", "name": "鹿乃樱树"}, {"id": "2", "name": "Kano", "aliases": ["鹿乃"]}, {"id": "3", "name": "鹿乃"}]
    assert A.pick_online_artist("鹿乃", cands)["id"] == "2"
    assert A.pick_online_artist("ＫＡＮＯ", [{"id": "9", "name": "kano"}])["id"] == "9"
    assert A.pick_online_artist("鹿乃", [{"id": "1", "name": "鹿乃樱树"}]) is None        # 宁可不关联，也不挂错人


def test_search_results_keep_only_songs_this_artist_sings():
    found = [net(1, "心做し", 270, provider="kuwo"), net(2, "心做し", 260, provider="kuwo", artist="花譜"),
             net(3, "コネクト", 260, provider="kuwo", artist="鹿乃、ClariS")]
    assert [t["id"] for t in A.by_artist(found, "鹿乃")] == ["online:kuwo:1", "online:kuwo:3"]


@pytest.mark.asyncio
async def test_catalog_works_fetches_first_screen_pages_concurrently(monkeypatch):
    """deep=False 首屏的 hot / time / artist-albums 三个请求通过 _Gate 并发拉取，且局部失败标记 partial。"""
    monkeypatch.setattr(A, "_ONLINE", {})
    monkeypatch.setattr(A, "_GATES", {})
    monkeypatch.setattr(A, "CATALOG_GATE", (2, 0.01))

    active = 0
    peak = 0
    seen: list[tuple[str, str]] = []

    class FakeOnline:
        async def browse(self, kind: str, params: dict[str, str]):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            seen.append((kind, params.get("order", "")))
            try:
                await asyncio.sleep(0.05)
                if kind == "artist-songs" and params.get("order") == "hot":
                    return {"tracks": [net(1, "热门曲", 210)]}
                if kind == "artist-songs" and params.get("order") == "time":
                    return {"tracks": [net(2, "新曲", 220)], "nextOffset": 30}
                return {"albums": [{"id": "al1", "title": "首张专辑"}], "artist": {"imageId": "img1", "description": "简介"}, "nextOffset": 20}
            finally:
                active -= 1

    res = await A.catalog_works(FakeOnline(), "netease", "artist-42", deep=False)
    assert peak >= 2
    assert set(seen) == {("artist-songs", "hot"), ("artist-songs", "time"), ("artist-albums", "")}
    assert [s["title"] for s in res["songs"]] == ["热门曲", "新曲"]
    assert res["songs"][0]["_hot"] == 0 and res["albums"][0]["provider"] == "netease"
    assert res["photo"] == "img1" and res["bio"] == "简介" and res["next"] == {"songs": 30, "albums": 20} and res["more"] is True
    assert res["partial"] is False

    # 局部请求失败时保留另外两页结果并标记 partial=True
    class PartialFailOnline(FakeOnline):
        async def browse(self, kind: str, params: dict[str, str]):
            if kind == "artist-albums":
                raise music_online.OnlineMusicError("upstream error", 502)
            return await super().browse(kind, params)

    res2 = await A.catalog_works(PartialFailOnline(), "netease", "artist-43", deep=False)
    assert res2["partial"] is True and [s["title"] for s in res2["songs"]] == ["热门曲", "新曲"] and res2["albums"] == []


@pytest.mark.asyncio
async def test_catalog_works_more_pages_and_cache_invalidation(monkeypatch):
    """支持 more_pages 从上次 nextOffset 继续向后翻页，以及改绑歌手后主动清缓存。"""
    monkeypatch.setattr(A, "_ONLINE", {})
    monkeypatch.setattr(A, "_GATES", {})
    monkeypatch.setattr(A, "CATALOG_GATE", (4, 0.0))
    monkeypatch.setattr(A, "SONG_PAGES", {"netease": 2, "qq": 2})
    monkeypatch.setattr(A, "ALBUM_PAGES", 1)

    class PagedOnline:
        async def browse(self, kind: str, params: dict[str, str]):
            off = int(params.get("offset") or 0)
            if kind == "artist-songs" and params.get("order") == "hot":
                return {"tracks": [net(1, "热一", 200)]}
            if kind == "artist-songs":
                if off == 0:
                    return {"tracks": [net(2, "第一页", 200)], "nextOffset": 30}
                if off == 30:
                    return {"tracks": [net(3, "第二页", 200)], "nextOffset": 60}
                if off == 60:
                    return {"tracks": [net(4, "第三页", 200)], "nextOffset": None}
            return {"albums": [], "artist": {}, "nextOffset": None}

    first_deep = await A.catalog_works(PagedOnline(), "netease", "a99", deep=True)
    assert [s["title"] for s in first_deep["songs"]] == ["热一", "第一页", "第二页"]
    assert first_deep["more"] is True and first_deep["next"]["songs"] == 60

    loaded_more = await A.catalog_works(PagedOnline(), "netease", "a99", deep=True, more_pages=4)
    assert [s["title"] for s in loaded_more["songs"]] == ["热一", "第一页", "第二页", "第三页"]
    assert loaded_more["more"] is False

    A.invalidate_online_cache("netease", "a99")
    assert A._cached(("netease", "a99", "deep")) is None


def test_merge_songs_normalizes_hot_rank_across_sources():
    """跨源热门按各自榜单长度归一化，并给双源共认热歌加权，避免不同量级绝对名次硬混比。"""
    ne = [net(i, f"网易热{i}", 200) | {"_hot": i} for i in range(10)]
    qq = [
        net(100, "QQ独有第1", 200, provider="qq") | {"_hot": 0},
        net(101, "网易热1", 200, provider="qq") | {"_hot": 1},
    ]
    merged = A.merge_songs([], {"netease": ne, "qq": qq}, None)
    titles = [m["title"] for m in merged]
    assert titles[0] == "网易热0"                  # 网易 10 首第 1 (0.10) 不被 QQ 2 首第 1 (0.50) 压掉
    assert titles.index("网易热1") < titles.index("网易热2")
    assert titles.index("网易热0") < titles.index("QQ独有第1")
    assert titles.index("网易热3") < titles.index("QQ独有第1")


@pytest.mark.asyncio
async def test_youtube_takes_the_artists_channel_songs_and_uploaded_cover_videos(monkeypatch):
    """YouTube Music 走同名歌手的频道：翻唱 MV 只以视频发、频道名还可能是罗马字，按名字搜歌会漏；找不到频道时退回按名字搜。"""
    monkeypatch.setattr(A, "_ONLINE", OrderedDict())
    monkeypatch.setattr(A, "_GATES", {})
    calls: list[tuple[str, dict[str, str]]] = []

    class FakeOnline:
        channel = True

        async def browse(self, kind, params):
            calls.append((kind, params))
            if kind == "ytm-artist-find":
                return {"artists": [{"id": "ytm:UCother", "name": "Kano"}, {"id": "ytm:UCkano", "name": "鹿乃"}] if self.channel else []}
            assert kind == "ytm-artist-works" and params["id"] == "ytm:UCkano"
            return {"tracks": [net("a1", "ハロ／ハワユ", 299, provider="youtube"),
                               net("v1", "創聖のアクエリオン（AKINO） - 鹿乃まほろ cover.", 280, provider="youtube")]}

        async def search(self, q, *, kind="all", sources="all", offset=0):
            calls.append(("search", {"q": q}))
            return {"tracks": [net("s1", "ハロ／ハワユ", 299, provider="youtube")]}

    oc = FakeOnline()
    works = await A.name_works(oc, "youtube", "鹿乃")
    assert [t["id"] for t in works["songs"]] == ["online:youtube:a1", "online:youtube:v1"]
    assert not any(k == "search" for k, _ in calls)

    oc.channel = False
    calls.clear()
    works = await A.name_works(oc, "youtube", "花譜")
    assert [t["id"] for t in works["songs"]] == []  # 搜来的歌手对不上「花譜」，照旧滤掉
    assert [k for k, _ in calls] == ["ytm-artist-find", "search"]


def test_work_form_and_non_music_videos_from_an_artist_channel():
    from hakoniwa import music_title_clean as C
    assert C.work_form("ハロ/ハワユ 歌いました【鹿乃】", "MUSIC_VIDEO_TYPE_OMV") == "cover"
    assert C.work_form("Letters To Me - 鹿乃まほろ cover.", "MUSIC_VIDEO_TYPE_OMV") == "cover"
    assert C.work_form("ワールズエンド・ダンスホール (World's End Dancehall)  鹿乃cover.", "MUSIC_VIDEO_TYPE_OMV") == "cover"
    assert C.work_form("水星記 coverd by 鹿乃", "MUSIC_VIDEO_TYPE_OMV") == "cover"
    assert music_online.normalize_track({"id": "online:youtube:abcdefghijk", "source": "youtube", "name": "水星記 coverd by 鹿乃",
                                         "artist": "鹿乃", "duration": 320})["title"] == "水星記 (Cover)"
    assert C.work_form("Discovery", "MUSIC_VIDEO_TYPE_ATV") == "song"
    assert C.work_form("【MV】鹿乃「HOPE」【OFFICIAL】", "MUSIC_VIDEO_TYPE_OMV") == "mv"
    assert C.work_form("ステレオフォニック", "MUSIC_VIDEO_TYPE_OMV") == "mv"
    assert C.work_form("ステレオフォニック", "MUSIC_VIDEO_TYPE_ATV") == "song"
    assert C.work_form("Hiraeth (Live at 武道館)") == "live"
    assert not C.is_music_video("鹿乃1stボカロアルバム「blue」 XFD", 270)
    assert not C.is_music_video("告知です", 200) and not C.is_music_video("歌枠アーカイブ", 3 * 3600)
    assert C.is_music_video("鹿乃/KANO 2020remix", 589)


def test_one_song_keeps_its_cover_mv_as_a_switchable_form():
    """正式音频和翻唱 MV 各带自己的 form（并不并成一条由 music_match 定），forms 汇总进每条，页面按它分栏；并成一条时在那一栏换成那一份放。"""
    a = music_online.normalize_track({"id": "online:youtube:atvAAAAAAA1", "source": "youtube", "name": "ハロ／ハワユ", "artist": "鹿乃", "duration": 299,
                                       "extra": '{"video_type": "MUSIC_VIDEO_TYPE_ATV"}'})
    v = music_online.normalize_track({"id": "online:youtube:omvAAAAAAA1", "source": "youtube", "name": "ハロ/ハワユ 歌いました【鹿乃】", "artist": "鹿乃", "duration": 289,
                                       "extra": '{"video_type": "MUSIC_VIDEO_TYPE_OMV"}'})
    assert (a["form"], v["form"]) == ("song", "cover")
    entries = A.merge_songs([], {"youtube": [a, v]}, None)
    forms = sorted(f for e in entries for f in e["forms"])
    assert forms == ["cover", "song"]
    variants = [x for e in entries for x in (e["_variants"] or [e])]
    assert {x["id"]: x["form"] for x in variants} == {"online:youtube:atvAAAAAAA1": "song", "online:youtube:omvAAAAAAA1": "cover"}


def test_library_copy_of_a_cover_video_keeps_the_cover_form_and_upload_date():
    """曲库里已有的翻唱（从 YT 视频入库，歌名不带 cover）：顶替 YT 那份后仍归「翻唱」，并带上视频的发布日期，按最新能排上来。"""
    lib = lib_song("L9", "回る空うさぎ", 185, plays=2)

    class Index:
        def find_track(self, t):
            return lib if "oXXX" in t["id"] else None

    yt = net("oXXXusagi01", "回る空うさぎ (Cover)", 185, provider="youtube", date="2026-11-22") | {"form": "cover"}
    entries = A.merge_songs([lib], {"youtube": [yt]}, Index())
    e = next(x for x in entries if x["id"] == "L9")
    assert "cover" in e["forms"] and e["releaseDate"] == "2026-11-22" and e["sources"] == ["local", "youtube"]


def test_library_match_keeps_covers_apart_from_the_original_everywhere():
    """统一查重（歌单、搜索、歌手页共用）：翻唱只认同一位歌手唱的那首；原唱照旧能认作曲库已有。"""
    idx = music_match.Index([("AK", "創聖のアクエリオン", "AKINO", 283, ""), ("KC", "創聖のアクエリオン (Cover)", "鹿乃", 280, "")])
    cover = {"id": "online:youtube:aquarion001", "provider": "youtube", "title": "創聖のアクエリオン (Cover)", "artist": "鹿乃", "duration": 280, "form": "cover"}
    assert idx.find_track(cover)["id"] == "KC"
    only_original = music_match.Index([("AK", "創聖のアクエリオン", "AKINO", 283, "")])
    assert only_original.find_track(cover) is None
    assert only_original.find_track({"id": "online:netease:1", "provider": "netease", "title": "創聖のアクエリオン", "artist": "AKINO", "duration": 283, "form": "song"})["id"] == "AK"


@pytest.mark.asyncio
async def test_same_name_artists_merged_by_youtube_music_are_dropped(monkeypatch):
    monkeypatch.setattr(A, "_ONLINE", OrderedDict())
    monkeypatch.setattr(A, "_GATES", {})

    class FakeOnline:
        async def browse(self, kind, params):
            if kind == "ytm-artist-find":
                return {"artists": [{"id": "ytm:UCkano", "name": "鹿乃"}]}
            return {"tracks": [net("a1", "ハロ／ハワユ", 299, provider="youtube"),
                               net("a2", "数え切れないくらいの", 366, provider="youtube", artist="Bank of Innovation, Inc.、鹿乃"),
                               net("x1", "Hustler (Remix)", 250, provider="youtube", artist="Lazee、Kano"),
                               net("x2", "カレイドスコープ", 240, provider="youtube", artist="かの")]}

    works = await A.ytm_works(FakeOnline(), "鹿乃")
    assert [t["id"] for t in works["songs"]] == ["online:youtube:a1", "online:youtube:a2"]
