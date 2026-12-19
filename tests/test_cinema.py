"""放映厅（2026-11-16）：接同机 Emby。浏览器能不能直接放的判断、跳转链要带浏览器自己的 UA、key 不出服务端、进度写回 Emby。"""

from __future__ import annotations

import json
import urllib.parse as U
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import cinema, nenrin, server

from fakes import FakeNenrin

KEY = "emby-key-for-hakoniwa-0123456789"
CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.1 Safari/537.36"
CDN = "https://cdnfhnfile.115cdn.net/abc/ep01.mkv?t=1&k=sig"
STRM = "https://emby.example.org/api/v1/plugin/P115StrmHelper/redirect_url?pickcode=e5cl"


def stream(kind, codec, **kw):
    return {"Type": kind, "Codec": codec, **kw}


def src(container="mkv", video="hevc", audios=("flac",), subs=(), path=STRM, sid="ms1"):
    streams = [stream("Video", video, Height=1080)] if video else []
    streams += [stream("Audio", a, Index=i + 1, IsDefault=i == 0, DisplayTitle=f"{a} 音轨") for i, a in enumerate(audios)]
    streams += [stream("Subtitle", c, Index=10 + i, **extra) for i, (c, extra) in enumerate(subs)]
    return {"Id": sid, "Container": container, "Path": path, "MediaStreams": streams}


# ---------- 判断（不要库） ----------

def test_overview_score_line_is_split_out_and_cards_carry_backdrop_and_logo():
    """影院布局（2026-11-16 用户选 B）：简介开头刮削塞的「【作品评分】…」单独拿出来；卡片带剧照和 Logo，剧集用剧的。"""
    body, score = cinema.split_overview("【作品评分】Bangumi 7.5 · AniList 71\n\n川村玲绪是个娇生惯养")
    assert (body, score) == ("川村玲绪是个娇生惯养", "Bangumi 7.5 · AniList 71")
    assert cinema.split_overview("普通简介") == ("普通简介", "")
    movie = cinema.card({"Id": "m1", "Type": "Movie", "Name": "沙丘", "Overview": "【作品评分】豆瓣 8.0\n香料", "Genres": ["科幻"],
                         "ImageTags": {"Primary": "p", "Logo": "l"}, "BackdropImageTags": ["b"]})
    assert movie["backdrop"].startswith("/api/cinema/img/m1/Backdrop?w=1600") and movie["logo"].startswith("/api/cinema/img/m1/Logo")
    assert movie["overview"] == "香料" and movie["score"] == "豆瓣 8.0" and movie["genres"] == ["科幻"]
    ep = cinema.card({"Id": "e1", "Type": "Episode", "SeriesId": "s1", "ParentBackdropItemId": "s1", "ParentBackdropImageTags": ["sb"],
                      "ParentLogoItemId": "s1", "ParentLogoImageTag": "sl", "ImageTags": {"Primary": "ep"}}, wide=True)
    assert ep["backdrop"].startswith("/api/cinema/img/s1/Backdrop") and ep["logo"].startswith("/api/cinema/img/s1/Logo")
    assert cinema.card({"Id": "x", "Type": "Movie"})["backdrop"] is None


def test_dolby_vision_profile_is_read_from_emby():
    """Profile 5 没有 HDR10 兼容层，Mac 应用里的 mpv 颜色会偏，网页据此建议交给 Infuse。"""
    def with_dv(sub):
        s = src()
        s["MediaStreams"][0]["ExtendedVideoSubType"] = sub
        return s
    assert cinema.dv_profile(with_dv("DoviProfile50")) == 5
    assert cinema.dv_profile(with_dv("DoviProfile81")) == 8
    assert cinema.dv_profile(src()) is None and cinema.dv_profile(None) is None


def test_compat_matches_what_chrome_on_mac_plays():
    assert cinema.compat(src())["ok"] is True                                    # 10-bit HEVC + FLAC 的 MKV：实测能放
    assert cinema.compat(src(video="h264", audios=("aac",)))["ok"] is True
    dts = cinema.compat(src(audios=("dts", "truehd")))
    assert dts["ok"] is False and "DTS" in dts["why"] and "TrueHD" in dts["why"]
    assert cinema.compat(src(audios=("ac3",)))["ok"] is False                    # Chrome 不认 AC3/EAC3
    assert cinema.compat(src(video="mpeg2video", audios=("aac",)))["ok"] is False
    assert cinema.compat(src(container="iso"))["ok"] is False
    # 默认音轨放不了、后面还有一条能放的：能放，但要说只能放哪条
    mixed = cinema.compat(src(audios=("dts", "aac")))
    assert mixed["ok"] is True and "aac 音轨" in mixed["why"]
    # Emby 还没探测过格式：不知道，先试
    assert cinema.compat({"Container": "strm", "MediaStreams": []})["ok"] is None
    assert cinema.compat(None)["ok"] is None


def test_subtitles_only_text_ones_chinese_first():
    s = src(subs=[("pgssub", {"Language": "chi"}), ("subrip", {"Language": "eng", "IsDefault": True}),
                  ("ass", {"Language": "chi", "Title": "简体中文", "IsExternal": True})])
    subs = cinema.subtitles(s)
    assert [x["codec"] for x in subs] == ["ass", "subrip"]                     # PGS 浏览器画不了，不给
    assert subs[0]["zh"] and subs[0]["label"] == "简体中文"
    assert cinema.image_subs_only(src(subs=[("pgssub", {}), ("dvdsub", {})]))
    assert not cinema.image_subs_only(s)


def test_pick_source_prefers_the_version_the_browser_can_play():
    item = {"MediaSources": [src(audios=("truehd",), sid="4k"), src(audios=("aac",), sid="1080")]}
    assert cinema.pick_source(item)["Id"] == "1080"
    assert cinema.pick_source(item, "4k")["Id"] == "4k"


def test_media_specs_versions_and_chapters():
    s = src(video="hevc", audios=("dts",), subs=[("ass", {"Language": "chi", "Title": "简中"}), ("srt", {"Language": "jpn"})], sid="v4k")
    s["MediaStreams"][0].update(Height=2160, Width=3840, VideoRange="HDR", VideoRangeType="HDR10")
    s["MediaStreams"][1]["Channels"] = 6
    s["Size"] = 12 * (1024 ** 3)
    sp = cinema.media_specs(s)
    assert sp["resolution"] == "4K" and sp["hdr"] == "HDR10" and sp["video"] == "HEVC"
    assert "DTS 5.1" in sp["audio"] and sp["subs"] == ["中文", "日语"] and sp["size_gb"] == 12.0
    vers = cinema.media_versions({"MediaSources": [s, src(sid="v1080")]}, "v4k")
    assert len(vers) == 2 and vers[0]["selected"] is True and "4K" in vers[0]["label"]
    chs = cinema.chapters({"Chapters": [
        {"Name": "OP", "StartPositionTicks": 90 * cinema.TICKS, "MarkerType": "IntroStart"},
        {"Name": "Prologue", "StartPositionTicks": 0, "MarkerType": "Chapter"},
    ]})
    assert [c["name"] for c in chs] == ["Prologue", "OP"] and chs[1]["start"] == 90.0 and chs[1]["marker"] == "IntroStart"


@pytest.mark.asyncio
async def test_remote_subtitle_search_and_download_validation(emby_acl):
    calls = []
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        p = req.url.path.removeprefix("/emby")
        if p == "/Items/ep1/RemoteSearch/Subtitles/jpn":
            return httpx.Response(200, json=[
                {"Id": "sub_abc-123=", "Name": "S01E01.jpn.ass", "ProviderName": "Jimaku", "Format": "ass", "ThreeLetterISOLanguageName": "jpn"},
            ])
        if p == "/Items/ep1/RemoteSearch/Subtitles/sub_abc-123=" and req.method == "POST":
            return httpx.Response(204)
        if p == "/Items/ep1/Refresh" and req.method == "POST":
            return httpx.Response(204)
        if p == "/Users":
            return httpx.Response(200, json=[{"Id": "u1", "Name": "Minato", "LastActivityDate": "2026-11-26T00:00:00Z"}])
        if p == "/path/to/user/Views":
            return httpx.Response(200, json={"Items": [{"Id": "v1", "CollectionType": "movies"}]})
        if p == "/Items/ep1/Ancestors":
            assert req.url.params["UserId"] == "u1"
            return httpx.Response(200, json=[{"Id": "v1"}])
        if p in ("/path/to/user/Items", "/path/to/user/Items/ep1"):
            item = {"Id": "ep1", "Type": "Movie", "Name": "片", "MediaSources": [src(subs=[("ass", {"Language": "jpn", "IsExternal": True})])]}
            return httpx.Response(200, json={"Items": [item]} if p.endswith("/Items") else item)
        return httpx.Response(404)
    cinema._USER.update(key="", at=0.0, id="", name="")
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(handler)) as c:
        found = await c.search_subtitles("ep1", "jpn")
        assert len(found) == 1 and found[0]["provider"] == "Jimaku" and found[0]["id"] == "sub_abc-123="
        dl = await c.download_subtitle("ep1", "sub_abc-123=")
        assert dl["ok"] is True and dl["subtitles"][0]["lang"] == "jpn"
        with pytest.raises(cinema.CinemaError):
            await c.download_subtitle("ep1", "../evil")


def test_external_url_is_the_public_strm_link_never_one_with_a_key():
    assert cinema.external_url(src()) == STRM
    assert cinema.external_url(src(path="https://emby.example/x?api_key=SECRET")) == ""
    assert cinema.external_url(src(path="/mnt/media/a.mkv")) == ""


def test_ids_are_checked_before_going_to_emby():
    for ok in ("22113", "mediasource_22113", "a1b2-c3"):
        assert cinema.check_id(ok) == ok
    for bad in ("", "../x", "a/b", "x" * 65, "1?api_key=y"):
        with pytest.raises(cinema.CinemaError):
            cinema.check_id(bad)


def test_load_reads_key_file(tmp_path):
    f = tmp_path / "emby.key"
    f.write_text(KEY + "\n")
    s = type("S", (), {"emby_key_file": str(f), "emby_url": "http://127.0.0.1:8091/", "emby_user": "", "emby_public_hosts": "emby.example.org, x.test"})()
    conf = cinema.load(s)
    assert conf.ready and conf.key == KEY and conf.url == "http://127.0.0.1:8091" and conf.public_hosts == ("emby.example.org", "x.test")
    s.emby_key_file = str(tmp_path / "missing")
    assert not cinema.load(s).ready


@pytest.mark.parametrize("operation", ["is_dir", "rglob"])
def test_staging_permission_error_replaces_expired_metadata_for_cache_ttl(monkeypatch, tmp_path, operation):
    staging = str(tmp_path / "staging")
    cache = {"dir": staging, "at": 699.0, "map": {"e5cl": "[ANi] stale.strm"}}
    monkeypatch.setattr(cinema, "_STAGING_CACHE", cache)
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(cinema, "time", Mock(monotonic=clock))
    root = Mock(spec=Path)
    root.is_dir.return_value = True
    denied = getattr(root, operation)
    denied.side_effect = PermissionError(13, "Permission denied")
    monkeypatch.setattr(cinema, "Path", Mock(return_value=root))

    source = {"Path": STRM}
    assert cinema.resolve_staging_release(source, staging) == ""
    assert cache == {"dir": staging, "at": 1000.0, "map": {}}
    denied.assert_called_once()

    clock.return_value = 1299.0
    assert cinema.resolve_staging_release(source, staging) == ""
    root.is_dir.assert_called_once_with()

    clock.return_value = 1301.0
    assert cinema.resolve_staging_release(source, staging) == ""
    assert denied.call_count == 2
    assert cache == {"dir": staging, "at": 1301.0, "map": {}}


# ---------- 接口（要库） ----------

class FakeEmby:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict]] = []
        self.userdata: dict[str, dict] = {"ep1": {"PlaybackPositionTicks": 600 * cinema.TICKS, "Played": False}}
        self.played: set[str] = set()
        self.lookup_items: dict[str, dict] = {}
        self.details: dict[str, dict] = {}
        self.ancestor_views = dict.fromkeys(("ep1", "ep2", "se1", "sn1", "foreign-season"), "v1")

    def episode(self, iid, idx, sources):
        return {"Id": iid, "Type": "Episode", "Name": f"第{idx}话", "SeriesName": "孤独摇滚", "SeriesId": "se1", "SeasonId": "sn1",
                "ParentIndexNumber": 1, "IndexNumber": idx, "RunTimeTicks": 1440 * cinema.TICKS,
                "ImageTags": {"Primary": f"tag-{iid}"}, "SeriesPrimaryImageTag": "tag-se1",
                "UserData": self.userdata.get(iid, {}), "MediaSources": sources}

    def handler(self, req: httpx.Request) -> httpx.Response:
        url = req.url
        q = dict(U.parse_qsl(url.query.decode()))
        self.calls.append((req.method, str(url), q, dict(req.headers)))
        host = url.host
        if host == "emby.example.org":                                          # P115StrmHelper：按来访的 UA 要 115 直链
            return httpx.Response(302, headers={"location": CDN + "&ua=" + U.quote(req.headers.get("user-agent", ""))})
        if host != "127.0.0.1":
            return httpx.Response(599)
        if req.headers.get("x-emby-token") != KEY:
            return httpx.Response(401)
        path = url.path.removeprefix("/emby")
        ep1 = self.episode("ep1", 1, [src(subs=[("ass", {"Language": "chi", "Title": "简中", "IsExternal": True})])])
        ep2 = self.episode("ep2", 2, [src(audios=("dts",), sid="ms2")])
        series = {"Id": "se1", "Type": "Series", "Name": "孤独摇滚", "OriginalTitle": "ぼっち・ざ・ろっく！",
                  "ImageTags": {"Primary": "tag-se1"}, "UserData": {"UnplayedItemCount": 11}}
        if path == "/Users":
            return httpx.Response(200, json=[{"Id": "u-old", "Name": "hajimi", "LastActivityDate": "2026-09-05T07:06:05Z"},
                                             {"Id": "1a2b3c", "Name": "Minato", "LastActivityDate": "2026-11-08T12:27:53Z"}])
        if path == "/Users/1a2b3c/Views":
            return httpx.Response(200, json={"Items": [{"Id": "v1", "Name": "动画剧集", "CollectionType": "tvshows"},
                                                       {"Id": "v9", "Name": "音乐", "CollectionType": "music"}]})
        if path.startswith("/Items/") and path.endswith("/Ancestors"):
            assert q["UserId"] == "1a2b3c"
            view = self.ancestor_views.get(path.split("/")[2])
            return httpx.Response(200, json=[{"Id": view}] if view else [])
        if path == "/Users/1a2b3c/Items/Resume":
            return httpx.Response(200, json={"Items": [ep1]})
        if path == "/Shows/NextUp":
            return httpx.Response(200, json={"Items": [ep1]})
        if path == "/Users/1a2b3c/Items/Latest":
            return httpx.Response(200, json=[series])
        if path in ("/Users/1a2b3c/Items/ep1", "/Users/1a2b3c/Items/ep2"):
            return httpx.Response(200, json=ep1 if path.endswith("ep1") else ep2)
        if path.startswith("/Users/1a2b3c/Items/") and (iid := path.rsplit("/", 1)[-1]) in self.details:
            return httpx.Response(200, json=self.details[iid])
        if path == "/Shows/se1/Episodes":
            return httpx.Response(200, json={"Items": [ep1, ep2]})
        if path == "/Genres":
            return httpx.Response(200, json={"Items": [{"Name": "动画"}, {"Name": "音乐"}]})
        if path == "/Users/1a2b3c/Items":
            if iid := q.get("Ids"):
                season = {"Id": "sn1", "Type": "Season", "SeriesId": "se1"}
                foreign_season = {"Id": "foreign-season", "Type": "Season", "SeriesId": "se2"}
                rows = [it for it in (ep1, ep2, series, season, foreign_season, *self.lookup_items.values()) if it["Id"] == iid]
                return httpx.Response(200, json={"Items": rows, "TotalRecordCount": len(rows)})
            if q.get("IncludeItemTypes") == "Series":
                return httpx.Response(200, json={"Items": [series], "TotalRecordCount": 1})
            return httpx.Response(200, json={"Items": [ep1], "TotalRecordCount": 1})
        if path == "/Items/ep1/RemoteSearch/Subtitles/chi":
            return httpx.Response(200, json=[{"Id": "th_1", "Name": "简中.ass", "ProviderName": "MeiamSub.Thunder", "Format": "ass", "ThreeLetterISOLanguageName": "chi"}])
        if path == "/Items/ep1/RemoteSearch/Subtitles/th_1" and req.method == "POST":
            return httpx.Response(204)
        if path == "/Items/ep1/Refresh" and req.method == "POST":
            return httpx.Response(204)
        if path == "/videos/ep1/stream.mkv":
            assert q.get("Static") == "true" and q.get("MediaSourceId") == "ms1"
            return httpx.Response(302, headers={"location": STRM})
        if path == "/Videos/ep1/ms1/Subtitles/10/Stream.vtt":
            return httpx.Response(200, content="WEBVTT\n\n00:01.000 --> 00:02.000\n结束乐队\n".encode())
        if path == "/Videos/ep1/ms1/Subtitles/10/Stream.ass":
            return httpx.Response(200, content="[Script Info]\nTitle: 结束乐队\n".encode())
        if path == "/Items/se1/Images/Primary":
            return httpx.Response(200, content=b"\x89PNG..", headers={"content-type": "image/png"})
        if path.startswith("/Users/1a2b3c/Items/") and path.endswith("/UserData") and req.method == "POST":
            iid = path.split("/")[4]
            self.userdata.setdefault(iid, {}).update(json.loads(req.content))
            return httpx.Response(204)
        if path.startswith("/Users/1a2b3c/PlayedItems/") and req.method == "POST":
            self.played.add(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"Played": True})
        if path.startswith("/Users/1a2b3c/PlayedItems/") and req.method == "DELETE":
            self.played.discard(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"Played": False})
        return httpx.Response(404)


@pytest.fixture
def emby_acl(monkeypatch):
    monkeypatch.setattr(cinema, "_USER", {"key": "", "at": 0.0, "id": "", "name": ""})
    monkeypatch.setattr(cinema, "_VIEW_VISIBILITY", OrderedDict())
    monkeypatch.setattr(cinema, "_IMAGE_VISIBILITY", OrderedDict())
    return FakeEmby()


@pytest.mark.asyncio
async def test_pinned_emby_user_ignores_more_recent_activity(emby_acl, monkeypatch):
    users = [
        {"Id": "u1", "Name": "Minato", "LastActivityDate": "2026-11-26T00:00:00Z"},
        {"Id": "u2", "Name": "Other", "LastActivityDate": "2026-11-28T00:00:00Z"},
    ]
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(cinema, "time", Mock(monotonic=clock))

    def handler(req):
        assert req.url.path == "/emby/Users"
        return httpx.Response(200, json=users)

    conf = cinema.Conf(url="http://emby.test", key=KEY, user="", public_hosts=())
    transport = httpx.MockTransport(handler)
    async with cinema.Client(conf, transport=transport) as unpinned:
        assert await unpinned.user_id() == "u2"
    async with cinema.Client(replace(conf, user="Minato"), transport=transport) as pinned:
        assert await pinned.user_id() == "u1"
        clock.return_value += 601
        assert await pinned.user_id() == "u1"
        users.pop(0)
        clock.return_value += 601
        with pytest.raises(cinema.CinemaError, match="影视库里没有用户 Minato"):
            await pinned.user_id()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "args", "kwargs"),
    [
        ("resolve", ("pid", "ms1", "mkv", CHROME), {}),
        ("subtitle", ("pid", "ms1", 10), {}),
        ("image", ("pid", "Primary", 360, ""), {}),
        ("search_subtitles_with_context", ("pid", "chi"), {}),
        ("download_subtitle", ("pid", "th_1"), {}),
        ("refresh_library", ("pid",), {}),
        ("item", ("pid",), {}),
        ("play_info", ("pid",), {}),
        ("brief", ("pid",), {}),
        ("save_progress", ("pid", 120), {}),
        ("save_progress", ("pid", 120), {"finished": True}),
        ("set_played", ("pid", True), {}),
        ("set_played", ("pid", False), {}),
        ("set_favorite", ("pid", True), {}),
        ("set_favorite", ("pid", False), {}),
        ("episodes", ("pid", "sn1"), {}),
    ],
)
async def test_invisible_item_is_denied_before_followup(emby_acl, operation, args, kwargs):
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(emby_acl.handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await getattr(c, operation)(*args, **kwargs)

    assert [(method, httpx.URL(url).path) for method, url, _, _ in emby_acl.calls] == [
        ("GET", "/emby/Users"), ("GET", "/emby/Users/1a2b3c/Items"),
    ]
    assert {"Ids": "pid", "Recursive": "true", "Limit": "1"}.items() <= emby_acl.calls[-1][2].items()


@pytest.mark.parametrize(
    ("operation", "args", "kwargs"),
    [
        ("visible_item", ("1a2b3c", "pid"), {}),
        ("resolve", ("pid", "ms1", "mkv", CHROME), {}),
        ("item", ("pid",), {}),
        ("play_info", ("pid",), {"source_id": "ms1"}),
        ("image", ("pid", "Primary", 360, ""), {}),
        ("subtitle", ("pid", "ms1", 10), {}),
    ],
)
async def test_ancestor_allowlist_denies_item_even_when_ids_query_leaks_it(emby_acl, operation, args, kwargs):
    emby_acl.lookup_items["pid"] = {"Id": "pid", "Type": "Movie", "MediaSources": [src()]}
    emby_acl.ancestor_views["pid"] = "view_private"
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(emby_acl.handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await getattr(c, operation)(*args, **kwargs)

    expected = [("GET", "/emby/Users")] if operation != "visible_item" else []
    expected += [
        ("GET", "/emby/Users/1a2b3c/Items"), ("GET", "/emby/Items/pid/Ancestors"),
        ("GET", "/emby/Users/1a2b3c/Views"),
    ]
    assert [(method, httpx.URL(url).path) for method, url, _, _ in emby_acl.calls] == expected


@pytest.mark.parametrize("view_id", ["view_private", "private-folder", "v9"])
async def test_library_and_genres_deny_views_outside_the_allowlist(emby_acl, view_id):
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(emby_acl.handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await c.library(view_id, "added", 0, 12)
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await c.genres(view_id)

    assert [(method, httpx.URL(url).path) for method, url, _, _ in emby_acl.calls] == [
        ("GET", "/emby/Users"), ("GET", "/emby/Users/1a2b3c/Views"),
    ]


async def test_views_are_rechecked_after_the_allowlist_cache_expires(emby_acl, monkeypatch):
    monotonic = Mock(return_value=1000.0)
    monkeypatch.setattr(cinema, "time", Mock(monotonic=monotonic))
    views = [{"Id": "v1", "CollectionType": "tvshows"}]
    requests = []

    def handler(req):
        requests.append(req.url.path)
        if req.url.path == "/emby/Users/1a2b3c/Views":
            return httpx.Response(200, json={"Items": views})
        return emby_acl.handler(req)

    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(handler)) as c:
        assert await c.genres("v1")
        assert await c.genres("v1")
        views.clear()
        monotonic.return_value += 31
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await c.genres("v1")

    assert requests == [
        "/emby/Users", "/emby/Users/1a2b3c/Views", "/emby/Genres", "/emby/Genres",
        "/emby/Users/1a2b3c/Views",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "args", "kwargs"),
    [
        ("resolve", ("ep1", "ms2", "mkv", CHROME), {}),
        ("subtitle", ("ep1", "ms2", 10), {}),
        ("play_info", ("ep1",), {"source_id": "ms2"}),
    ],
)
async def test_foreign_media_source_is_denied_before_followup(emby_acl, operation, args, kwargs):
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(emby_acl.handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await getattr(c, operation)(*args, **kwargs)

    assert [(method, httpx.URL(url).path) for method, url, _, _ in emby_acl.calls] == [
        ("GET", "/emby/Users"), ("GET", "/emby/Users/1a2b3c/Items"),
        ("GET", "/emby/Items/ep1/Ancestors"), ("GET", "/emby/Users/1a2b3c/Views"),
        ("GET", "/emby/Users/1a2b3c/Items/ep1"),
    ]
    query = emby_acl.calls[1][2]
    assert {"Ids": "ep1", "Recursive": "true", "Limit": "1"}.items() <= query.items()
    assert "MediaSources" in emby_acl.calls[-1][2]["Fields"].split(",")


@pytest.fixture
def merged_movie(emby_acl):
    primary = src(path="")
    alt = src(path="", sid="ms2") | {"ItemId": "movie-alt"}
    private = src(path="", sid="ms_cross_library") | {"ItemId": "movie-private"}
    movie = {"Id": "movie", "Type": "Movie", "MediaSources": [primary]}
    emby_acl.lookup_items.update({
        "movie": movie,
        "movie-alt": movie | {"Id": "movie-alt", "MediaSources": [alt]},
        "movie-private": movie | {"Id": "movie-private", "MediaSources": [private]},
    })
    emby_acl.details["movie"] = movie | {"MediaSources": [primary, alt, private]}
    emby_acl.ancestor_views.update({"movie": "v1", "movie-alt": "v1", "movie-private": "view_private"})
    return emby_acl


async def test_merged_alternate_from_detail_works_for_playback_stream_and_subtitle(merged_movie):
    downstream = []
    redirect = "https://cdn.example.test/video.mkv"
    vtt = b"WEBVTT\n\n"

    def handler(req):
        if req.url.path == "/emby/videos/movie/stream.mkv":
            assert req.url.params["MediaSourceId"] == "ms2"
            downstream.append("stream")
            return httpx.Response(302, headers={"location": redirect})
        if req.url.path == "/emby/Videos/movie/ms2/Subtitles/10/Stream.vtt":
            downstream.append("subtitle")
            return httpx.Response(200, content=vtt)
        return merged_movie.handler(req)

    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(handler)) as c:
        assert (await c.play_info("movie", source_id="ms2"))["source"] == "ms2"
        assert await c.resolve("movie", "ms2", "mkv", CHROME) == redirect
        assert await c.subtitle("movie", "ms2", 10) == vtt

    assert downstream == ["stream", "subtitle"]
    assert [q["Ids"] for _, _, q, _ in merged_movie.calls if "Ids" in q] == ["movie", "movie-alt"] * 3


@pytest.mark.parametrize("sid", ["ms_private", "ms_cross_library"])
@pytest.mark.parametrize("operation", ["play_info", "resolve", "subtitle"])
async def test_merged_movie_denies_foreign_and_private_sources_before_downstream(merged_movie, sid, operation):
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(merged_movie.handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            if operation == "play_info":
                await c.play_info("movie", source_id=sid)
            elif operation == "resolve":
                await c.resolve("movie", sid, "mkv", CHROME)
            else:
                await c.subtitle("movie", sid, 10)

    expected = [
        ("GET", "/emby/Users"), ("GET", "/emby/Users/1a2b3c/Items"),
        ("GET", "/emby/Items/movie/Ancestors"), ("GET", "/emby/Users/1a2b3c/Views"),
        ("GET", "/emby/Users/1a2b3c/Items/movie"),
    ]
    if sid == "ms_cross_library":
        expected += [("GET", "/emby/Users/1a2b3c/Items"), ("GET", "/emby/Items/movie-private/Ancestors")]
    assert [(method, httpx.URL(url).path) for method, url, _, _ in merged_movie.calls] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("season_id", ["private-season", "foreign-season"])
async def test_episodes_denies_a_private_season_or_one_from_another_series(emby_acl, season_id):
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(emby_acl.handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await c.episodes("se1", season_id)
    assert [(method, httpx.URL(url).path, q.get("Ids")) for method, url, q, _ in emby_acl.calls] == [
        ("GET", "/emby/Users", None),
        ("GET", "/emby/Users/1a2b3c/Items", "se1"),
        ("GET", "/emby/Items/se1/Ancestors", None),
        ("GET", "/emby/Users/1a2b3c/Views", None),
        ("GET", "/emby/Users/1a2b3c/Items", season_id),
        *([("GET", "/emby/Items/foreign-season/Ancestors", None)] if season_id == "foreign-season" else []),
    ]


@pytest.mark.asyncio
async def test_visibility_rejects_a_nonmatching_item(emby_acl):
    def handler(req):
        assert req.url.path == "/emby/path/to/user/Items"
        assert req.url.params["Ids"] == "ep1"
        return httpx.Response(200, json={"Items": [{"Id": "ep2", "MediaSources": [src()]}]})

    conf = cinema.Conf(url="http://emby.test", key=KEY, user="Minato", public_hosts=())
    async with cinema.Client(conf, transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await c.visible_item("u1", "ep1")


@pytest.mark.asyncio
async def test_image_visibility_cache_scopes_positives_and_rechecks_denials(emby_acl, monkeypatch):
    clock = Mock(return_value=1000.0)
    monkeypatch.setattr(cinema, "time", Mock(monotonic=clock))
    allowed = {("emby.test", "u1", "ep1")}
    checks = []
    images = []
    users = [{"Id": "u1", "Name": "Minato"}, {"Id": "u2", "Name": "Other"}]

    def handler(req):
        path = req.url.path
        if path == "/emby/Users":
            return httpx.Response(200, json=users)
        if path.endswith("/Items"):
            uid, iid = path.split("/")[3], req.url.params["Ids"]
            key = (req.url.host, uid, iid)
            checks.append(key)
            return httpx.Response(200, json={"Items": [{"Id": iid}] if key in allowed else []})
        if path.endswith("/Views"):
            return httpx.Response(200, json={"Items": [{"Id": "v1", "CollectionType": "tvshows"}]})
        if path.endswith("/Ancestors"):
            return httpx.Response(200, json=[{"Id": "v1"}])
        images.append((req.url.host, path))
        return httpx.Response(200, content=b"image", headers={"content-type": "image/png"})

    async def fetch(host, uid, iid):
        name = next(u["Name"] for u in users if u["Id"] == uid)
        conf = cinema.Conf(url=f"http://{host}", key=KEY, user=name, public_hosts=())
        async with cinema.Client(conf, transport=httpx.MockTransport(handler)) as c:
            return await c.image(iid, "Primary", 360, "")

    original = ("emby.test", "u1", "ep1")
    assert await fetch(*original) == await fetch(*original) == (b"image", "image/png")
    assert checks == [original]
    other_user = ("emby.test", "u2", "ep1")
    for key in (other_user, ("another-emby.test", "u1", "ep1"), ("emby.test", "u1", "ep2"), other_user):
        with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
            await fetch(*key)
        assert checks[-1] == key
    assert checks.count(other_user) == 2
    assert len(images) == 2

    allowed.add(other_user)
    assert await fetch(*other_user) == (b"image", "image/png")
    assert checks.count(other_user) == 3
    allowed.remove(original)
    clock.return_value += 61
    with pytest.raises(cinema.CinemaError, match="影视库里没有这一项"):
        await fetch(*original)
    assert checks.count(original) == 2
    assert len(images) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("play_info", {"id": "ep1", "playable": True, "start": 600.0, "source": "ms1", "external": STRM}),
        ("search_subtitles_with_context", {"lang": "chi", "video_cut": ""}),
    ],
)
async def test_client_requests_succeed_when_staging_is_inaccessible(emby_acl, monkeypatch, tmp_path, operation, expected):
    monkeypatch.setattr(cinema, "_STAGING_CACHE", {"dir": "", "at": 0.0, "map": {}})
    monkeypatch.setattr(cinema, "_USER", {"key": "", "at": 0.0, "id": "", "name": ""})
    staging = str(tmp_path / "staging")
    root = Mock(spec=Path)
    root.is_dir.side_effect = PermissionError(13, "Permission denied")
    path = Mock(return_value=root)
    monkeypatch.setattr(cinema, "Path", path)
    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="", public_hosts=(), staging_dir=staging)

    async with cinema.Client(conf, transport=httpx.MockTransport(emby_acl.handler)) as client:
        result = await getattr(client, operation)("ep1")

    assert {key: result[key] for key in expected} == expected
    if operation == "search_subtitles_with_context":
        assert [item["id"] for item in result["items"]] == ["th_1"]
    path.assert_called_once_with(staging)
    root.is_dir.assert_called_once_with()


@pytest.fixture
def client(pool, clean, settings, monkeypatch, tmp_path, emby_acl):
    emby = emby_acl
    key_file = tmp_path / "emby.key"
    key_file.write_text(KEY)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "cinema_transport", httpx.MockTransport(emby.handler), raising=False)
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "emby_key_file": str(key_file), "emby_url": "http://127.0.0.1:8091",
                                                              "emby_public_hosts": "emby.example.org"}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.emby = emby
        tc.key_file = key_file
        tc.h = {"Origin": settings.origin}
        yield tc


@pytest.mark.asyncio(loop_scope="session")
async def test_home_lists_continue_and_shelves_without_music(client):
    j = client.get("/api/cinema").json()
    assert j["connected"] is True and j["user"] == "Minato"                      # 没配用户：用最近活跃的那个
    assert [v["name"] for v in j["views"]] == ["动画剧集"]                        # 音乐库不在放映厅里
    assert [c["id"] for c in j["continue"]] == ["ep1"]                           # 继续看和下一集是同一集时不重复
    assert j["continue"][0]["progress"]["position"] == 600.0
    assert j["shelves"][0]["items"][0]["poster"].startswith("/api/cinema/img/se1/Primary?")
    assert KEY not in json.dumps(j)


@pytest.mark.asyncio(loop_scope="session")
async def test_home_says_not_connected_without_key(client):
    client.key_file.unlink()
    j = client.get("/api/cinema").json()
    assert j == {"connected": False, "detail": "还没接上影视库"}
    r = client.get("/api/cinema/play/ep1")
    assert r.status_code == 409 and r.json()["error"] == "cinema_off"


@pytest.mark.asyncio(loop_scope="session")
async def test_play_info_resume_subtitles_external_and_next(client):
    j = client.get("/api/cinema/play/ep1").json()
    assert j["playable"] is True and j["start"] == 600.0 and j["source"] == "ms1"
    assert j["subtitles"][0]["label"] == "简中" and j["external"] == STRM
    assert j["next"] == {"id": "ep2", "label": "孤独摇滚 S01E02 第2话"} and j["prev"] is None
    assert len(j["episodes"]) == 2 and j["series_id"] == "se1" and j["specs"]["resolution"] == "1080p"
    j2 = client.get("/api/cinema/play/ep2").json()
    assert j2["playable"] is False and "DTS" in j2["why"] and j2["next"] is None
    assert j2["prev"] == {"id": "ep1", "label": "孤独摇滚 S01E01 第1话"}
    # 在线字幕搜索/下载 + 库类型与筛选
    sr = client.get("/api/cinema/sub/search/ep1", params={"lang": "chi"}).json()
    assert sr["items"][0]["provider"] == "MeiamSub.Thunder"
    dl = client.post("/api/cinema/sub/download/ep1", json={"subtitle_id": "th_1"}, headers=client.h).json()
    assert dl["ok"] is True
    gs = client.get("/api/cinema/library/v1/genres").json()
    assert gs["genres"] == ["动画", "音乐"]
    lr = client.get("/api/cinema/library/v1", params={"sort": "random", "watched": "unplayed", "genre": "动画"}).json()
    assert lr["total"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_stream_follows_own_redirects_with_browser_ua_and_hands_cdn_to_browser(client):
    r = client.get("/api/cinema/stream/ep1/ms1", params={"c": "mkv"}, headers={"User-Agent": CHROME}, follow_redirects=False)
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith(CDN) and U.quote(CHROME) in loc                        # 115 直链是按浏览器自己的 UA 要的
    assert KEY not in loc and r.headers["cache-control"] == "no-store"
    hops = [c for c in client.emby.calls if "stream.mkv" in c[1] or "redirect_url" in c[1]]
    assert len(hops) == 2 and all(c[3].get("user-agent") == CHROME for c in hops)
    assert "x-emby-token" not in hops[1][3]                                       # key 只给自己机器上的 Emby，不带去公网那一跳


@pytest.mark.asyncio(loop_scope="session")
async def test_subtitle_and_image_are_proxied_same_origin(client):
    r = client.get("/api/cinema/sub/ep1/ms1/10.vtt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/vtt") and "结束乐队" in r.text
    ass = client.get("/api/cinema/sub/ep1/ms1/10.ass")                         # Mac 应用里的 mpv 要原样的 ASS（保留特效）
    assert ass.status_code == 200 and ass.headers["content-type"].startswith("text/x-ssa") and "[Script Info]" in ass.text
    assert client.get("/api/cinema/sub/ep1/ms1/10.exe").status_code == 502
    img = client.get("/api/cinema/img/se1/Primary", params={"w": 360, "tag": "tag-se1"})
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and "immutable" in img.headers["cache-control"]
    assert client.get("/api/cinema/img/se1/Evil").status_code == 502


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("params", [{}, {"q": "孤独摇滚", "source_key": "ss:43164"}])
async def test_danmaku_denies_invisible_item_before_fetching_sources(client, monkeypatch, params):
    danmaku = Mock(side_effect=AssertionError("不可见条目不应请求弹幕源"))
    monkeypatch.setattr(cinema.cinema_extras, "fetch_danmaku", danmaku)
    r = client.get("/api/cinema/danmaku/pid", params=params)
    assert r.status_code == 502 and r.json() == {"error": "cinema", "detail": "影视库里没有这一项"}
    assert [(method, httpx.URL(url).path) for method, url, _, _ in client.emby.calls] == [
        ("GET", "/emby/Users"), ("GET", "/emby/Users/1a2b3c/Items"),
    ]
    assert {"Ids": "pid", "Recursive": "true", "Limit": "1"}.items() <= client.emby.calls[-1][2].items()
    danmaku.assert_not_called()


@pytest.mark.asyncio(loop_scope="session")
async def test_progress_is_written_back_to_emby(client):
    r = client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 812.4}, headers=client.h)
    assert r.status_code == 200 and r.json()["position"] == 812.4
    assert client.emby.userdata["ep1"]["PlaybackPositionTicks"] == 8124000000
    assert client.emby.userdata["ep1"]["LastPlayedDate"].endswith("Z")
    done = client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 1430, "finished": True}, headers=client.h)
    assert done.json()["played"] is True and "ep1" in client.emby.played
    assert client.emby.userdata["ep1"]["PlaybackPositionTicks"] == 0
    assert client.post("/api/cinema/progress", json={"id": "ep1", "seconds": "x"}, headers=client.h).status_code == 400


@pytest.mark.asyncio(loop_scope="session")
async def test_mark_watched_and_take_out_of_continue(client):
    """放映厅里自己标看过 / 没看过，从「继续观看」里拿掉（只在箱庭里藏、Emby 进度不动），再放这一部就回来。"""
    assert client.post("/api/cinema/played", json={"id": "ep2", "played": True}, headers=client.h).json() == {"ok": True, "id": "ep2", "played": True}
    assert "ep2" in client.emby.played
    assert client.post("/api/cinema/played", json={"id": "ep2", "played": False}, headers=client.h).json()["played"] is False
    assert "ep2" not in client.emby.played

    assert [c["id"] for c in client.get("/api/cinema").json()["continue"]] == ["ep1"]
    hid = client.post("/api/cinema/continue/hide", json={"id": "ep1", "hide": True}, headers=client.h).json()
    assert hid == {"ok": True, "id": "ep1", "hidden": True}
    assert client.get("/api/cinema").json()["continue"] == []
    assert client.emby.userdata["ep1"]["PlaybackPositionTicks"] == 600 * cinema.TICKS          # Emby 里的进度没动
    # 撤销：放回来
    client.post("/api/cinema/continue/hide", json={"id": "ep1", "hide": False}, headers=client.h)
    assert [c["id"] for c in client.get("/api/cinema").json()["continue"]] == ["ep1"]
    # 拿掉以后又放了这一集：自动回到「继续观看」
    client.post("/api/cinema/continue/hide", json={"id": "ep1", "hide": True}, headers=client.h)
    assert client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 700}, headers=client.h).status_code == 200
    assert [c["id"] for c in client.get("/api/cinema").json()["continue"]] == ["ep1"]
    # 编号不对的不收（和别的影视接口一样报「编号不对」）
    bad = client.post("/api/cinema/continue/hide", json={"id": "../x", "hide": True}, headers=client.h)
    assert bad.status_code != 200 and [c["id"] for c in client.get("/api/cinema").json()["continue"]] == ["ep1"]


def test_cinema_is_in_the_top_bar():
    """2026-12-16 Wave 41：独立原生影厅 App 上线后，cinema 从主 App 顶栏收起至 RETIRED_CONSUMER_POSTURES，路由与样式仍可直达。"""
    from pathlib import Path
    static = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space"
    shell = (static / "space-shell.js").read_text(encoding="utf-8") + (static / "space-loader.js").read_text(encoding="utf-8")
    postures = (static / "space-postures.js").read_text(encoding="utf-8")
    assert "RETIRED_CONSUMER_POSTURES" in postures and "'cinema'" in postures
    assert "space-cinema.css" in shell


def test_cinema_empty_search_offers_one_click_download():
    """库里没有 → 去下载；接到 media API，不另造下载链。"""
    from pathlib import Path
    static = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space"
    view = (static / "cinema-view.js").read_text(encoding="utf-8")
    css = (static / "space-cinema.css").read_text(encoding="utf-8")
    icons = (static / "space-icons.js").read_text(encoding="utf-8")
    assert "库里没有" in view and "去下载" in view and "下这份" in view
    assert "/api/cinema/media/sources" in view
    assert "/api/cinema/media/save" in view
    assert "/api/cinema/media/jobs" in view
    assert "sp-cin-empty" in css and "sp-cin-src" in css
    assert "download:" in icons


class _FakeAliceMedia:
    def __init__(self):
        self.calls = []

    async def __call__(self, op, payload):
        self.calls.append((op, dict(payload)))
        if op == "find_sources":
            return {
                "query": payload.get("title"),
                "found": 2,
                "candidates": [
                    {"pick": 1, "kind": "115分享", "title": "不存在的片 4K", "size": "12 GB",
                     "date": "2026-11-01", "channel": "115分享:x", "url": "https://secret.example/share"},
                    {"pick": 2, "kind": "115离线(磁力)", "title": "Ghost Film", "size": "8 GB",
                     "magnet": "magnet:?xt=urn:btih:deadbeef"},
                ],
                "hint": "挑 pick",
            }
        if op == "save_source":
            assert "url" not in str(payload) and "magnet" not in str(payload).lower()
            return {
                "ok": True, "pick": int(payload.get("pick") or 1), "title": "不存在的片 4K",
                "kind": "115 分享转存", "path": "/云下载", "message": "转存成功", "hint": "ok",
            }
        if op == "offline_status":
            return {"tasks": [{"name": "不存在的片 4K", "status": "下载中", "percent": 42, "size": "12 GB",
                               "hash": "abcd", "url": "https://x"}]}
        if op == "library_check":
            return {"recognized": True, "title": payload.get("title"), "in_library": False, "strm_files": 0}
        return {"error": "Invalid request"}


@pytest.mark.asyncio(loop_scope="session")
async def test_media_sources_save_and_jobs_owner_api(client, pool, monkeypatch):
    """页面点播 API：复用 cinema_media，摘要不含裸链；本人可写 jobs。"""
    from hakoniwa import server
    fake = _FakeAliceMedia()
    monkeypatch.setattr(server.state, "cinema_media_transport", fake, raising=False)

    miss = client.get("/api/cinema/media/sources")
    assert miss.status_code == 400

    r = client.get("/api/cinema/media/sources", params={"q": "不存在的片"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["found"] == 2 and len(body["candidates"]) == 2
    blob = json.dumps(body, ensure_ascii=False)
    assert "magnet:" not in blob and "https://secret" not in blob and "url" not in body["candidates"][0]
    assert body["candidates"][0]["pick"] == 1 and body["candidates"][0]["kind"] == "115分享"

    saved = client.post("/api/cinema/media/save", json={"title": "不存在的片", "pick": 1}, headers=client.h)
    assert saved.status_code == 200
    out = saved.json()
    assert out["ok"] is True and out["status"] == "submitted" and out["job_id"]
    assert any(op == "save_source" for op, _ in fake.calls)

    jobs = client.get("/api/cinema/media/jobs", params={"refresh": "1"})
    assert jobs.status_code == 200
    j = jobs.json()
    assert j["ok"] is True and any(row["title"] == "不存在的片" for row in j["jobs"])
    assert j["offline_tasks"][0]["name"] == "不存在的片 4K"
    assert "hash" not in j["offline_tasks"][0] and "url" not in j["offline_tasks"][0]
    assert "magnet:" not in json.dumps(j)


# ---------- 观看记录（2026-11-16 需求：「做吧」——看过的片子记进箱庭，虹夏知道在看什么） ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_watch_is_recorded_with_names_from_emby_not_the_browser(client, pool):
    wid = "watch0001abcd"
    r = client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 640, "watch": wid, "watched": 45}, headers=client.h)
    assert r.status_code == 200 and r.json()["watch"] == {"recorded": True, "new": True}
    client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 1430, "watch": wid, "watched": 812, "finished": True}, headers=client.h)
    client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 20, "watch": wid, "watched": 10}, headers=client.h)   # 晚到的旧包不往回改
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT * FROM cinema_watches")
    assert len(rows) == 1
    w = rows[0]
    assert (w["title"], w["episode_label"], w["kind"], w["player"]) == ("孤独摇滚", "S01E01 第1话", "Episode", "browser")
    assert w["watched"] == 812 and w["position"] == 1430 and w["finished"] is True and w["duration"] == 1440 and w["series_id"] == "se1"
    # 没带 watch 的（不满 30 秒）只写 Emby 进度，不记观看
    client.post("/api/cinema/progress", json={"id": "ep2", "seconds": 12}, headers=client.h)
    assert client.post("/api/cinema/progress", json={"id": "ep2", "seconds": 40, "watch": wid, "watched": 40}, headers=client.h).status_code == 502   # 编号和片子对不上
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM cinema_watches") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_late_watch_packet_does_not_rewind_unfinished_position(client, pool):
    """未完播时乱序旧包不能把停止位置往回改；正常推进时仍随 watched 更新。"""
    wid = "watchlate001"
    client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 600, "watch": wid, "watched": 600}, headers=client.h)
    client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 20, "watch": wid, "watched": 10}, headers=client.h)
    async with pool.acquire() as c:
        w = await c.fetchrow("SELECT watched, position FROM cinema_watches WHERE watch_id=$1", wid)
    assert w["watched"] == 600 and w["position"] == 600

    client.post("/api/cinema/progress", json={"id": "ep1", "seconds": 120, "watch": wid, "watched": 620}, headers=client.h)
    async with pool.acquire() as c:
        w = await c.fetchrow("SELECT watched, position FROM cinema_watches WHERE watch_id=$1", wid)
    assert w["watched"] == 620 and w["position"] == 120


@pytest.mark.asyncio(loop_scope="session")
async def test_hand_off_to_iina_is_recorded(client, pool):
    r = client.post("/api/cinema/opened", json={"id": "ep2", "watch": "hand0001abcd", "player": "iina"}, headers=client.h)
    assert r.status_code == 200
    assert client.post("/api/cinema/opened", json={"id": "ep2", "watch": "hand0002abcd", "player": "vlc"}, headers=client.h).status_code == 502
    async with pool.acquire() as c:
        w = await c.fetchrow("SELECT title, episode_label, player, watched FROM cinema_watches")
    assert (w["title"], w["episode_label"], w["player"], w["watched"]) == ("孤独摇滚", "S01E02 第2话", "iina", 0)


async def _live_cinema_heartbeat(conn, item_id, *, owner="owner"):
    from hakoniwa import space_control
    await space_control.heartbeat(
        conn, "00000000-0000-4000-8000-010101010102", owner, "cinema",
        {"revision": 1, "playing": True, "paused": False, "item_id": item_id}, True,
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_she_knows_what_he_is_watching(pool, clean):
    from datetime import datetime, timedelta, timezone
    from hakoniwa import sense_distill
    from fakes import FakeNenrin

    now = datetime.now(timezone.utc)
    async def brief(title, ep="", dur=1440.0):
        async def f():
            return {"kind": "Episode" if ep else "Movie", "title": title, "episode_label": ep, "series_id": "", "year": None, "duration": dur}
        return f
    async with pool.acquire() as c:
        await cinema.record_watch(c, "owner", "w-movie-0001", "100", await brief("沙丘", dur=9300), player="iina")
        await cinema.record_watch(c, "owner", "w-peek-00001", "101", await brief("试一下的片子"), watched=12)     # 点开就关：不算看过
        await cinema.record_watch(c, "owner", "w-bocchi-001", "102", await brief("孤独摇滚", "S01E05 第5话"), watched=900, position=900)
        assert await cinema.watching_now(c, now) == "近2h看过：《孤独摇滚》S01E05 第5话（看了 15 分钟）"
        await _live_cinema_heartbeat(c, "102")
        assert await cinema.watching_now(c, now) == "正在看：《孤独摇滚》S01E05 第5话"
        await c.execute("UPDATE cinema_watches SET updated_at = now() - interval '30 minutes'")
        assert await cinema.watching_now(c, now) == "近2h看过：《孤独摇滚》S01E05 第5话（看了 15 分钟）"
        await c.execute("UPDATE cinema_watches SET updated_at = now() - interval '3 hours'")
        assert await cinema.watching_now(c, now) == ""
        day = await cinema.day_watches(c, now - timedelta(hours=12), now + timedelta(minutes=1))
        assert day == ["《沙丘》（交给 IINA 放的，看了多久不知道）", "《孤独摇滚》S01E05 第5话（看了 15 分钟）"]
        out = await sense_distill.recall(c, None, query="孤独", domains=["cinema"], use_semantic=False, nenrin=FakeNenrin())
    assert [h["domain"] for h in out["hits"]] == ["cinema"] and "S01E05" in out["hits"][0]["excerpt"]
    assert "cinema" in sense_distill.ALL_DOMAINS


@pytest.mark.asyncio(loop_scope="session")
async def test_pulse_header_includes_cinema_watching(pool, clean, settings):
    """整体性：看片记进 cinema_watches 后，虹夏 [实时脉搏] 要能念出「正在看」（#3465③ / ref）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from hakoniwa import nijika_bridge
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 16, 20, 10, tzinfo=ZoneInfo("Asia/Tokyo"))

    async def brief():
        return {"kind": "Episode", "title": "孤独摇滚", "episode_label": "S01E03 第3话",
                "series_id": "se1", "year": 2022, "duration": 1440.0}

    async with pool.acquire() as c:
        await cinema.record_watch(c, "owner", "w-pulse-00001", "ep99", brief, watched=120, position=120)
        await _live_cinema_heartbeat(c, "ep99")
        pulse = await nijika_bridge._build_pulse_header(c, sealer, now_dt=now)
    assert "正在看：《孤独摇滚》S01E03 第3话" in pulse


# ---------- Round 2: 弹幕聚合、自适应片头跳过、追番放送表 ----------

def test_intro_inference_and_merge():
    from hakoniwa import cinema_extras

    # Emby 原生标记优先
    emby_chs = [
        {"name": "Intro", "start": 12.0, "marker": "IntroStart"},
        {"name": "Main", "start": 102.0, "marker": "IntroEnd"},
        {"name": "Credits", "start": 1350.0, "marker": "CreditsStart"},
    ]
    res = cinema_extras.infer_intro_from_chapters(emby_chs, duration=1440.0)
    assert res == {"start": 12.0, "end": 102.0, "outro": 1350.0, "source": "emby"}

    # MKV 章节名 OP / ED 匹配
    mkv_chs = [
        {"name": "Avant", "start": 0.0},
        {"name": "OP", "start": 45.0},
        {"name": "Part A", "start": 135.0},
        {"name": "ED", "start": 1320.0},
    ]
    res2 = cinema_extras.infer_intro_from_chapters(mkv_chs, duration=1440.0)
    assert res2 == {"start": 45.0, "end": 135.0, "outro": 1320.0, "source": "chapter"}

    # 合并：章节缺片头时用 learned 兜底；章节已有片头时保留章节并补 outro
    merged_learned = cinema_extras.merge_intro(None, {"start": 10.0, "end": 98.5})
    assert merged_learned == {"start": 10.0, "end": 98.5, "outro": None, "source": "learned"}
    merged_keep = cinema_extras.merge_intro({"start": 45.0, "end": 135.0, "outro": None, "source": "chapter"},
                                            {"start": 0.0, "end": 90.0, "outro": 1340.0})
    assert merged_keep["end"] == 135.0 and merged_keep["outro"] == 1340.0


def test_parse_bilibili_danmaku_xml_plain_deflate_and_rejects_412_html():
    import zlib
    from hakoniwa import cinema_extras

    cinema_extras._DM_XML_CACHE.clear()
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><i>'
        '<d p="12.50,1,25,16777215,1700000000,0,abc,1">吉他英雄登场</d>'
        '<d p="5.20,5,25,16711680,1700000000,0,abc,2">前方高能</d>'
        '<d p="20.00,9,25,16777215,1700000000,0,abc,3">高级弹幕忽略</d>'
        '</i>'
    ).encode("utf-8")
    parsed = cinema_extras.parse_bilibili_danmaku_xml(xml)
    assert parsed is not None
    plain, total = parsed
    assert total == 2 and len(plain) == 2
    assert plain[0] == {"t": 5.2, "m": 5, "c": "#ff0000", "s": "前方高能"}
    assert plain[1] == {"t": 12.5, "m": 1, "c": "#ffffff", "s": "吉他英雄登场"}

    comp = zlib.compressobj(level=6, wbits=-zlib.MAX_WBITS)
    deflated = comp.compress(xml) + comp.flush()
    assert cinema_extras.parse_bilibili_danmaku_xml(deflated) == (plain, 2)

    # 412 风控 HTML 或残缺响应必须返回 None，绝不能伪装成 0 条成功弹幕
    assert cinema_extras.parse_bilibili_danmaku_xml(b"<html><body>412 Precondition Failed</body></html>") is None
    assert cinema_extras.parse_bilibili_danmaku_xml(b"") is None


@pytest.mark.asyncio
async def test_danmaku_302_redirect_412_buvid_retry_and_multipart_ugc_matching(tmp_path, monkeypatch):
    """覆盖真实翻车根因：bangumi-data 302 跳转、B 站 412 自动刷新 buvid 重试、未买正版新番分 P 合集匹配与防越界。"""
    from hakoniwa import cinema_extras

    monkeypatch.setattr(cinema_extras, "BGDATA_DISK_CACHE", tmp_path / "bgdata.json")
    cinema_extras._BGM_DATA_CACHE.update(at=0.0, items=[])
    cinema_extras._BUVID_CACHE.update(at=0.0, b3="", b4="")
    cinema_extras._ALIAS_CACHE.clear()
    cinema_extras._DM_XML_CACHE.clear()

    view_attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal view_attempts
        u = str(req.url)
        if "unpkg.com/bangumi-data@0.3/dist/data.json" in u:
            return httpx.Response(302, headers={"location": "https://unpkg.com/bangumi-data@0.3.150/dist/data.json"})
        if "bangumi-data@0.3.150" in u:
            return httpx.Response(200, json={"items": []})
        if "api.bgm.tv/v0/search/subjects" in u:
            return httpx.Response(200, json={"data": [{
                "name": "生徒会にも穴はある！",
                "name_cn": "学生会也有洞！",
                "infobox": [{"key": "别名", "value": [{"v": "脑洞学生会"}]}],
            }]})
        if "finger/spi" in u:
            return httpx.Response(200, json={"code": 0, "data": {"b_3": "buvid3_ok", "b_4": "buvid4_ok"}})
        if "search/type" in u:
            q = dict(U.parse_qsl(req.url.query.decode()))
            if q.get("search_type") in ("media_bangumi", "media_ft"):
                return httpx.Response(200, json={"code": 0, "data": {"result": []}})
            return httpx.Response(200, json={"code": 0, "data": {"result": [
                {"bvid": "BV1pvNoise00", "title": "学生会也有洞 PV 预告", "duration": "1:30", "danmaku": 999},
                {"bvid": "BV1yqp46GEdk", "title": "【4月】学生会也有洞！ 01-08话 合集", "duration": "192:00", "danmaku": 4200},
            ]}})
        if "x/web-interface/view" in u:
            view_attempts += 1
            if view_attempts == 1:
                return httpx.Response(412, text="<html>412 Precondition Failed</html>")
            assert "buvid3=buvid3_ok" in req.headers.get("cookie", "")
            return httpx.Response(200, json={"code": 0, "data": {
                "title": "【4月】学生会也有洞！ 01-08话 合集",
                "pages": [
                    {"cid": 42592174228, "page": 1, "part": "01", "duration": 1420},
                    {"cid": 42592174229, "page": 2, "part": "02", "duration": 1420},
                    {"cid": 42592174299, "page": 3, "part": "周更占位", "duration": 3587},
                ],
            }})
        if "dm/list.so" in u and "oid=42592174228" in u:
            xml = '<?xml version="1.0" encoding="UTF-8"?><i><d p="8.40,1,25,16777215,1,0,u,1">会长可爱</d></i>'
            return httpx.Response(200, content=xml.encode("utf-8"))
        return httpx.Response(404)

    tr = httpx.MockTransport(handler)
    res_ep1 = await cinema_extras.fetch_danmaku(queries=["学生会也有洞！"], season_num=1, episode_num=1, duration=1420.0, transport=tr)
    assert res_ep1["ok"] is True and res_ep1["cid"] == "42592174228" and res_ep1["total_count"] == 1
    assert res_ep1["source_key"] == "bv:BV1yqp46GEdk" and view_attempts == 2

    # 请求第 9 集而分 P 只有 1-2 正片 + 周更占位：绝不胡乱回退到最后一 P 导致串集！
    res_ep9 = await cinema_extras.fetch_danmaku(queries=["学生会也有洞！"], season_num=1, episode_num=9, duration=1420.0, transport=tr)
    assert res_ep9["ok"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_intro_prefs_danmaku_and_schedule_routes(client, pool, monkeypatch):
    from hakoniwa import cinema_extras, server

    # 1. 保存本剧片头区间与观影偏好（原子合并，互不覆盖）并确认 /play 自动合并返回
    r_save = client.post("/api/cinema/intro/se1", json={"start": 15.0, "end": 105.0}, headers=client.h)
    assert r_save.status_code == 200 and r_save.json()["ok"] is True
    p1 = client.post("/api/cinema/prefs/se1", json={"sub_lang": "jpn", "dm_offset": -1.5}, headers=client.h).json()
    p2 = client.post("/api/cinema/prefs/se1", json={"dm_on": True}, headers=client.h).json()
    assert p1["ok"] is True
    assert {k: p2["prefs"][k] for k in ("sub_lang", "dm_offset", "dm_on")} == {"sub_lang": "jpn", "dm_offset": -1.5, "dm_on": True}

    play_ep1 = client.get("/api/cinema/play/ep1").json()
    assert play_ep1["intro"]["start"] == 15.0 and play_ep1["intro"]["end"] == 105.0
    assert play_ep1["series_name"] == "孤独摇滚" and play_ep1["series_prefs"]["sub_lang"] == "jpn"

    # 2. 弹幕接口（显式切换 source_key 时自动记入本剧偏好，且不把单集小标题混进作品搜索词）
    seen_kwargs = {}
    async def fake_fetch_danmaku(**kwargs):
        seen_kwargs.update(kwargs)
        return {
            "ok": True,
            "matched_title": "孤独摇滚！",
            "episode_title": "第1话",
            "source_key": kwargs.get("source_key") or "ss:43164",
            "cid": "999",
            "count": 1,
            "total_count": 1,
            "items": [{"t": 3.0, "m": 1, "c": "#ffffff", "s": "波奇酱好可爱"}],
            "candidates": [{"source_key": "ss:43164", "source_tag": "B站番剧", "title": "孤独摇滚！"}],
        }
    monkeypatch.setattr(cinema_extras, "fetch_danmaku", fake_fetch_danmaku)
    dm = client.get("/api/cinema/danmaku/ep1", params={"source_key": "ss:43164"}).json()
    assert dm["ok"] is True and dm["matched_title"] == "孤独摇滚！" and dm["items"][0]["s"] == "波奇酱好可爱"
    assert "第1话" not in seen_kwargs["queries"]
    play_after = client.get("/api/cinema/play/ep1").json()
    assert play_after["series_prefs"]["dm_source"] == "ss:43164"

    # 3. 追番放送表（「我在追」聚合 + https 海报升级 + 防短名误撞）+ 一键订阅接口
    async def fake_calendar(**kwargs):
        return [{
            "id": 6, "label": "星期六",
            "items": [
                {"bgm_id": 1, "name": "孤独摇滚", "name_jp": "ぼっち・ざ・ろっく！", "air_date": "2022-10-08", "score": 8.4, "poster": "https://lain.bgm.tv/pic/cover/c/1.jpg", "url": ""},
                {"bgm_id": 2, "name": "未入库新番", "name_jp": "New Anime", "air_date": "2026-10-01", "score": 7.9, "poster": "", "url": ""},
                {"bgm_id": 3, "name": "孤独摇滚 总集篇剧场版", "name_jp": "劇場総集編", "air_date": "2026-10-02", "score": 8.1, "poster": "", "url": ""},
            ],
        }]
    monkeypatch.setattr(cinema_extras, "fetch_bangumi_calendar", fake_calendar)

    class _FakeSubAlice(_FakeAliceMedia):
        async def __call__(self, op, payload):
            if op == "subscribe_list":
                return {"subscriptions": [{"name": "未入库新番", "season": 1, "state": "R"}]}
            if op in ("subscribe", "subscribe_add"):
                return {"ok": True, "message": f"已订阅 {payload.get('title')}"}
            return await super().__call__(op, payload)

    monkeypatch.setattr(server.state, "cinema_media_transport", _FakeSubAlice(), raising=False)
    sched = client.get("/api/cinema/schedule", params={"refresh": "1"}).json()
    assert sched["ok"] is True
    day6 = sched["days"][0]["items"]
    assert day6[0]["in_library"] is True and day6[0]["emby_id"] == "se1"
    assert day6[1]["subscribed"] is True
    assert day6[2]["in_library"] is False                                         # 长度比门限拦截同名衍生剧场版误判入库
    assert [x["name"] for x in sched["following"]] == ["孤独摇滚", "未入库新番"]

    sub_add = client.post("/api/cinema/media/subscribe", json={"title": "未入库新番", "season": 1}, headers=client.h).json()
    assert sub_add["ok"] is True


def test_web_player_volume_and_native_bridge_guards():
    """防止 Number(null)===0 默认静音、防止 native_key 死循环复发、确保原生秒开字幕异步热挂载与网页字幕校准可用。"""
    import subprocess
    from pathlib import Path
    js_file = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space" / "cinema-view.js"
    view = js_file.read_text(encoding="utf-8")
    assert "readStoredNum('hk.cinema.vol', 0, 1, 1.0)" in view
    assert "native_key" not in view
    assert "action: 'add_subtitles'" in view
    assert "shiftTrackCues" in view and "adjustSubOffset" in view and "字号与时间轴校准" in view
    chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, chk.stderr


def test_subtitle_filter_blocks_ova_ep1_pollution_wrong_series_and_marks_tv_cut(tmp_path, monkeypatch):
    """复现线上三类真实错轴根因：S00E01 混入正片 01、同名局部词串入《妄想学生会》、AT-X TV(24:00) 配流媒体(23:40)字幕。"""
    staging = tmp_path / "staging"
    (staging / "sub").mkdir(parents=True)
    (staging / "sub" / "[NanakoRaws] Seitokai ni mo Ana wa Aru! - 05 (AT-X TV 1080p HEVC AAC).strm").write_text(
        "https://emby.example.org/api/v1/plugin/P115StrmHelper/redirect_url?pickcode=ctdykczkcs2pdd4q1\n",
        encoding="utf-8",
    )
    (staging / "sub" / "[VCB-Studio] Saikin Imouto [13(OVA)][1080p].strm").write_text(
        "https://emby.example.org/api/v1/plugin/P115StrmHelper/redirect_url?pickcode=e5cllkrxvtd51zfka\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cinema, "_STAGING_CACHE", {"dir": "", "at": 0.0, "map": {}})

    # 1) S00E01 (OVA 13) 搜出 12 条正片第 1 集字幕时必须全部拦截并给出人话说明，真 13(OVA) 则放行
    ova_src = {"Path": "https://emby.example.org/api/v1/plugin/P115StrmHelper/redirect_url?pickcode=e5cllkrxvtd51zfka"}
    ova_rel = cinema.resolve_staging_release(ova_src, str(staging))
    assert "13(OVA)" in ova_rel
    ova_bad_rows = [
        {"Id": "s1", "Name": "[MEIAMSUB] 最近，妹妹的样子有点怪？ 01.ass | 简体 | 迅雷", "ProviderName": "MeiamSub.Thunder", "Format": "ass"},
        {"Id": "s2", "Name": "[MEIAMSUB] [ReinForce] Saikin, Imouto no Yousu ga Chotto Okashiinda ga - 01 (BDRip 1920x1080).sc.ass | 简体 | 迅雷", "ProviderName": "MeiamSub.Thunder", "Format": "ass"},
        {"Id": "s3", "Name": "[MEIAMSUB] 最近妹妹样子有点怪01.ass | 简体 | 迅雷", "ProviderName": "MeiamSub.Thunder", "Format": "ass"},
    ]
    items_empty, hint_ova = cinema.filter_and_rank_subtitles(
        ova_bad_rows, item_type="Episode", titles=["最近，妹妹的样子有点怪？"],
        ep_name="萌亚的初恋记忆？", season=0, episode=1, staging_release=ova_rel,
    )
    assert items_empty == [] and "正片第 1 集" in hint_ova

    items_ova_ok, _ = cinema.filter_and_rank_subtitles(
        [*ova_bad_rows, {"Id": "s_ova", "Name": "[VCB-Studio] Saikin Imouto [13(OVA)].chs.ass", "ProviderName": "Jimaku", "Format": "ass"}],
        item_type="Episode", titles=["最近，妹妹的样子有点怪？"],
        ep_name="萌亚的初恋记忆？", season=0, episode=1, staging_release=ova_rel,
    )
    assert [x["id"] for x in items_ova_ok] == ["s_ova"]

    # 2)《学生会也有洞！》S01E04 拦截《妄想学生会》、错集 01、OVA 14 与无集号裸 SHA1，保留简繁/日文原名/罗马音简称
    e04_rows = [
        {"Id": "bad_ova", "Name": "[MEIAMSUB] [AGE-Moozzi2][Seitokai Yakuindomo][14(OVA)][BDRIP].ass | 简体 | 迅雷", "Format": "ass"},
        {"Id": "bad_s1", "Name": "[MEIAMSUB] 妄想学生会＊ 04.sc.ass | 简体 | 迅雷", "Format": "ass"},
        {"Id": "bad_ep1", "Name": "[MEIAMSUB] 妄想学生会＊ 01.sc.ass | 简体 | 迅雷", "Format": "ass"},
        {"Id": "bad_hex", "Name": "[MEIAMSUB] 6558072F803A35EB7B67E00C1DCE70A227EA67C2.ass | 简体 | 迅雷", "Format": "ass"},
        {"Id": "ok_cht", "Name": "[ANi] 學生會也有洞！ - 04 [1080P][Baha][WEB-DL].cht.srt", "Format": "srt"},
        {"Id": "ok_judas", "Name": "[Judas] Nama-Anaru - S01E04.jpn.ass", "Format": "ass"},
        {"Id": "ok_jp", "Name": "生徒会にも穴はある!.S01E04.WEBRip.Netflix.ja[cc].srt", "Format": "srt"},
    ]
    kept_e04, _ = cinema.filter_and_rank_subtitles(
        e04_rows, item_type="Episode", titles=["学生会也有洞！", "脑洞学生会", "生徒会にも穴はある！"],
        season=1, episode=4, video_cut="web",
    )
    assert {x["id"] for x in kept_e04} == {"ok_cht", "ok_judas", "ok_jp"}

    # 当 Emby 未刮出日文 OriginalTitle（仅中文剧名）时，绝不误杀日文假名原名字幕，但仍拦截中文异番《妄想学生会》
    kept_no_orig, _ = cinema.filter_and_rank_subtitles(
        e04_rows, item_type="Episode", titles=["学生会也有洞！"],
        season=1, episode=4, video_cut="web",
    )
    assert {x["id"] for x in kept_no_orig} == {"ok_cht", "ok_judas", "ok_jp"}

    # 3)《学生会也有洞！》S01E05 AT-X TV (1440.1s) 对比同季 (1420.0s) 检出 +20.1s 放送版差异并提示校准
    tv_src = {"Path": "https://emby.example.org/api/v1/plugin/P115StrmHelper/redirect_url?pickcode=ctdykczkcs2pdd4q1"}
    tv_rel = cinema.resolve_staging_release(tv_src, str(staging))
    v_cut, v_label, gap = cinema.detect_timing_cut(tv_rel, 1440.1, [1420.0, 1420.0, 1420.0, 1420.0, 1440.1])
    assert v_cut == "tv" and v_label == "TV放送版" and abs(gap - 20.1) < 0.2
    kept_e05, hint_e05 = cinema.filter_and_rank_subtitles(
        [{"Id": "web_zh", "Name": "生徒会にも穴はある!.S01E05.WEBRip.Netflix.srt", "ProviderName": "Jimaku", "Format": "srt"}],
        item_type="Episode", titles=["学生会也有洞！", "生徒会にも穴はある！"],
        season=1, episode=5, staging_release=tv_rel, video_cut=v_cut, gap_sec=gap,
    )
    assert len(kept_e05) == 1 and "20" in kept_e05[0]["match_note"] and "TV 放送版" in hint_e05


@pytest.mark.asyncio(loop_scope="session")
async def test_per_episode_subtitle_offset_prefs_isolated(client):
    """单集字幕时间轴校准按集持久化，不污染同剧其他正常流媒体集数，归零自动清理。"""
    r1 = client.post("/api/cinema/prefs/se1", json={"sub_offset_item": "ep1", "sub_offset": 10.5}, headers=client.h)
    assert r1.status_code == 200
    assert r1.json()["prefs"]["ep_sub_offsets"] == {"ep1": 10.5}

    r2 = client.post("/api/cinema/prefs/se1", json={"sub_offset_item": "ep2", "sub_offset": -1.5}, headers=client.h)
    assert r2.json()["prefs"]["ep_sub_offsets"] == {"ep1": 10.5, "ep2": -1.5}

    r_zero = client.post("/api/cinema/prefs/se1", json={"sub_offset_item": "ep1", "sub_offset": 0}, headers=client.h)
    assert r_zero.json()["prefs"]["ep_sub_offsets"] == {"ep2": -1.5}


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_progress_requires_live_playback_for_pulse(client, pool, settings):
    """保存进度不是当前在播。暂停和关闭也保存，需核对同一用户、同一条目的播放器心跳。"""
    from hakoniwa import chat_main, clock, nijika_bridge
    from hakoniwa.seal import Sealer
    from test_butler import FakeLLM, make_brain

    sealer = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
    sid = "00000000-0000-4000-8000-010101010101"
    progress = {"id": "ep1", "seconds": 640, "watch": "live-fixture-001", "watched": 120, "finished": False}

    async def probe(n, opened, paused, item, *, enabled=True):
        result = client.post("/api/cinema/progress", json=progress, headers=client.h)
        assert result.status_code == 200
        heartbeat = {"revision": n, "playing": opened, "paused": paused, "item_id": item,
                     "title": "浏览器自报标题不可信", "position": 640 if opened else 0, "duration": 1440 if opened else 0}
        result = client.post(f"/api/space/sessions/{sid}", headers=client.h,
                             json={"state": heartbeat, "surface": "cinema", "enabled": enabled})
        assert result.status_code == 200
        _, _, qid = await brain._begin_full("ask", "owner", "接下来呢？", None, "fast",
                                           {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]})
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        pulse = task["context"]["pulse_header"]
        assert "浏览器自报标题不可信" not in pulse
        await nijika_bridge.complete_task(pool, sealer, None, {"task_id": qid, "status": "done", "reply": "收到"})
        return "正在看：《孤独摇滚》S01E01" in pulse, "近2h看过：《孤独摇滚》S01E01" in pulse

    facts = {
        "play": await probe(1, True, False, "ep1"),
        "pause": await probe(2, True, True, "ep1"),
        "resume": await probe(3, True, False, "ep1"),
        "close": await probe(4, False, True, ""),
        "other": await probe(5, True, False, "ep2"),
        "disabled": await probe(6, True, False, "ep1", enabled=False),
    }
    async with pool.acquire() as conn:
        await _live_cinema_heartbeat(conn, "ep1", owner="different-owner")
        assert "近2h看过：" in await cinema.watching_now(conn, clock.now())
        await conn.execute("UPDATE space_sessions SET enabled=true, updated_at=now()-interval '16 seconds' WHERE id=$1", sid)
        assert "近2h看过：" in await cinema.watching_now(conn, clock.now())
        await conn.execute("UPDATE cinema_watches SET watched=35 WHERE watch_id=$1", progress["watch"])
        assert await cinema.watching_now(conn, clock.now()) == ""
    assert facts == {k: (k in ("play", "resume"), k not in ("play", "resume")) for k in facts}, facts


@pytest.mark.asyncio(loop_scope="session")
async def test_discover_caches_lists_and_saves_only_bound_season(client, pool, monkeypatch):
    calls = []

    async def backend(op, args):
        calls.append((op, args))
        if op == "browse":
            return {"items": [{"kind": "tv", "id": 835, "title": "海"}], "more": False}
        if op == "discover_title":
            return {"kind": "tv", "id": 835, "title": "海", "seasons": [{"number": 2, "count": 3}]}
        assert (op, args) == ("discover_save", {"kind": "tv", "tid": 835, "season": 2})
        return {"ok": True, "status": "submitted", "message": "4K 中字", "url": "secret"}

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    client.key_file.unlink()
    base = "/api/cinema/discover"
    assert client.get(base + "?kind=bad").status_code == 400
    for _ in range(2):
        assert client.get(base + "?kind=tv").json()["items"][0]["id"] == 835
    assert len(calls) == 1
    detail = base + "/tv/835"
    assert client.get(detail).json()["tmdb_id"] == 835
    body = {"season": 2, "action": "save", "target_kind": "tv", "tmdb_id": 835}
    for mismatch in ({"tmdb_id": 42}, {"season": 1}, {"target_kind": "movie"}):
        assert client.post(detail, json=body | mismatch, headers=client.h).json()["status"] == "unavailable"
    assert len(calls) == 2
    result = client.post(detail, json=body, headers=client.h).json()
    assert result["status"] == "queued" and len(calls) == 2
    assert client.post(detail, json=body, headers=client.h).json()["job_id"] == result["job_id"]
    assert client.get("/api/cinema/media/jobs?fast=1").json()["jobs"][0]["status"] == "queued"
    from hakoniwa import cinema_discovery, cinema_media
    assert await cinema_discovery.process_one(pool, cinema_media.Client(None, backend))
    assert not await cinema_discovery.process_one(pool, cinema_media.Client(None, backend))
    saved = await pool.fetchrow("SELECT status,message FROM cinema_media_jobs WHERE tmdb_id=835")
    assert saved["status"] == "submitted" and "secret" not in saved["message"]
    assert await pool.fetchval("SELECT title FROM cinema_media_jobs WHERE tmdb_id=835") == "海 第2季 全3集"


@pytest.mark.asyncio(loop_scope="session")
async def test_discover_facets(client, monkeypatch):
    calls = []

    async def backend(op, args):
        calls.append(args)
        return {"items": [], "more": False}

    def bgm(request):
        filters = json.loads(request.content)["filter"]
        assert filters["tag"] == ["科幻", "日本"]
        assert filters["air_date"] == [">=1990-01-01", "<2000-01-01"]
        return httpx.Response(200, json={"data": [], "total": 0})

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    monkeypatch.setattr(server.state, "cinema_extras_transport", httpx.MockTransport(bgm), raising=False)
    client.key_file.unlink()
    base = "/api/cinema/discover?decade=1990&country=JP"
    for genre in ("28", "35", "28"):
        assert client.get(base + "&genre=" + genre).status_code == 200
    assert [r["genre"] for r in calls] == ["28", "35"]
    assert calls[0]["country"] == "JP" and calls[0]["decade"] == 1990
    assert client.get(base + "&kind=tv&language=ja&animation=1").status_code == 200
    assert calls[-1]["language"] == "ja" and calls[-1]["animation"]
    assert client.get(base + "&language=JP").status_code == 400
    assert client.get(base + "&kind=anime&genre=科幻").status_code == 200
    for invalid in ("year=1992", "genre=bad", "kind=tv&genre=28"):
        assert client.get(base + "&" + invalid).status_code == 400


@pytest.mark.asyncio(loop_scope="session")
async def test_discover_previous_quarter_and_anime_credits(client, monkeypatch):
    def bgm(request):
        row = {"id": 45, "type": 2, "name_cn": "春天", "date": "2006-04-08", "rating": {"score": 8.1}}
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["filter"]["air_date"] == [">=2006-04-01", "<2006-07-01"]
            assert body["filter"]["rank"] == [">0"] and body["sort"] == "rank"
            return httpx.Response(200, json={"data": [row, dict(row, nsfw=True)], "total": 30})
        if request.url.path.endswith("/characters"):
            return httpx.Response(200, json=[{"name": "光", "actors": [{"name": "雪"}]}])
        if request.url.path.endswith("/episodes"):
            assert request.url.params["type"] == "0" and request.url.params["subject_id"] == "45"
            return httpx.Response(200, json={"total": 24})
        if request.url.path.endswith("/persons"):
            return httpx.Response(200, json=[{"name": "空", "relation": "导演"}])
        return httpx.Response(200, json=row)

    async def backend(op, args):
        assert op == "match_anime"
        assert args["subject"]["regular_count"] == 24
        return {"unmatched": True}

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    monkeypatch.setattr(server.state, "cinema_extras_transport", httpx.MockTransport(bgm), raising=False)
    base = "/api/cinema/discover"
    page = client.get(base + "?kind=anime&year=2006&quarter=2&sort=rated").json()
    assert len(page["items"]) == 1 and page["more"] and page["items"][0]["score"] == 8.1
    path = base + "/anime/45"
    d = client.get(path).json()
    assert [p["role"] for p in d["people"]] == ["导演", "配音 · 光"]
    assert "blocked" in d and not client.post(path, json={"action": "save", "season": 1}, headers=client.h).json()["ok"]


@pytest.mark.asyncio(loop_scope="session")
async def test_ongoing_series_follow_checks_receipt_and_skips_packs(client, pool, monkeypatch):
    calls = []

    async def backend(op, args):
        calls.append(op)
        if op == "discover_title":
            return {"kind": "tv", "id": 975, "title": "夜行", "seasons": [{"number": 1, "count": 12, "ongoing": True}]}
        assert op == "subscribe" and args == {"title": "夜行", "tmdb_id": 975, "season": 1}
        return dict(args, ok=True, subscribe_id=23, media_id="975")

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    client.key_file.unlink()
    path = "/api/cinema/discover/tv/975"
    body = {"action": "save", "season": 1, "tmdb_id": 975, "target_kind": "tv"}
    assert client.post(path, json=body, headers=client.h).json()["status"] == "unavailable"
    assert client.post(path, json=body | {"action": "follow"}, headers=client.h).json()["status"] == "following"
    assert calls == ["discover_title", "subscribe"]
    assert await pool.fetchval("SELECT subscribe_id FROM cinema_subscriptions WHERE tmdb_id=975 AND season=1") == 23


@pytest.mark.asyncio(loop_scope="session")
async def test_discovery_background_reconciles_timeout_without_resubmission(pool):
    import asyncio
    from hakoniwa import cinema_discovery, cinema_media
    calls = []

    async def backend(op, args):
        calls.append(op)
        if op == "discover_save":
            raise cinema_media.CinemaMediaError("timeout")
        assert op == "discover_status" and args == {"kind": "movie", "tid": 73, "season": 0, "count": 0}
        return {"present": len(calls) > 2, "submitted": True}

    media = cinema_media.Client(None, backend)
    cat = cinema_discovery.Catalogue(media)
    data = dict(title="夜行", date="2026-01-01", target_kind="movie", tmdb_id=73)
    results = await asyncio.gather(*(cat.act(data, 0, "save", pool, "owner") for _ in range(3)))
    assert len({r["job_id"] for r in results}) == 1
    assert not calls
    await asyncio.gather(*(cinema_discovery.process_one(pool, media) for _ in range(2)))
    assert calls == ["discover_save", "discover_status"]
    assert await pool.fetchval("SELECT status FROM cinema_media_jobs WHERE tmdb_id=73") == "submitted"
    await pool.execute("UPDATE cinema_media_jobs SET check_after=now() WHERE tmdb_id=73")
    await cinema_discovery.process_one(pool, media)
    assert calls == ["discover_save", "discover_status", "discover_status"]
    assert await pool.fetchval("SELECT status FROM cinema_media_jobs WHERE tmdb_id=73") == "in_library"


@pytest.mark.asyncio(loop_scope="session")
async def test_discovery_wait_then_cancel(client, pool):
    from hakoniwa import cinema_discovery, cinema_media

    async def no_match(op, args):
        assert op == "discover_save"
        return {"status": "waiting", "ok": False}

    media = cinema_media.Client(None, no_match)
    data = dict(title="夜行", date="2026-01-01", target_kind="movie", tmdb_id=73)
    result = await cinema_discovery.Catalogue(media).act(data, 0, "save", pool, "owner")
    assert await cinema_discovery.process_one(pool, media)
    assert not await cinema_discovery.process_one(pool, media)
    assert await pool.fetchval("SELECT status FROM cinema_media_jobs WHERE tmdb_id=73") == "waiting"
    client.key_file.unlink()
    url = f"/api/cinema/discover/cancel/{result['job_id']}"
    assert client.post(url, json={}, headers=client.h).json()["ok"]
    assert not client.post(url, json={}, headers=client.h).json()["ok"]
    assert await pool.fetchval("SELECT status FROM cinema_media_jobs WHERE tmdb_id=73") == "cancelled"


@pytest.mark.asyncio(loop_scope="session")
async def test_discovery_script_crash_surfaces_detail_instead_of_silent_wait(client, pool, caplog):
    import logging
    from hakoniwa import cinema_discovery, cinema_media

    async def crashing_save(op, args):
        if op == "discover_save":
            raise cinema_media.CinemaMediaError("找片脚本退出 1：NameError: name 'Path' is not defined")
        return {"present": False, "submitted": False, "pending": False}

    media = cinema_media.Client(None, crashing_save)
    data = dict(title="测试崩盘", date="2020-01-01", target_kind="movie", tmdb_id=987654)
    await cinema_discovery.Catalogue(media).act(data, 0, "save", pool, "owner")
    with caplog.at_level(logging.WARNING, logger="hakoniwa.cinema_discovery"):
        assert await cinema_discovery.process_one(pool, media)
    row = await pool.fetchrow("SELECT status, message FROM cinema_media_jobs WHERE tmdb_id=987654")
    assert row["status"] == "waiting"
    assert "查找脚本异常" in row["message"] and "NameError" in row["message"]
    assert any("NameError" in rec.message for rec in caplog.records)


@pytest.mark.asyncio(loop_scope="session")
async def test_drain_queue_bounds_concurrency(monkeypatch):
    import asyncio
    from hakoniwa import cinema_discovery
    active = 0
    peak = 0

    async def fake_process_one(pool, media):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return False

    monkeypatch.setattr(cinema_discovery, "process_one", fake_process_one)
    monkeypatch.setattr(cinema_discovery, "_drain_active", 0)
    await asyncio.gather(*(cinema_discovery.drain_queue(None, None) for _ in range(6)))
    assert peak == cinema_discovery._DRAIN_LIMIT
    assert cinema_discovery._drain_active == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_discovery_respects_custom_retry_after_for_unreleased_movies(client, pool):
    from hakoniwa import cinema_discovery, cinema_media

    async def gated_save(op, args):
        assert op == "discover_save"
        return {
            "ok": False,
            "status": "waiting",
            "retry_after": 7 * 86400,
            "message": "目前仅院线上映，尚无数字/蓝光发售日；每周核对发售信息，发售后自动开找",
        }

    media = cinema_media.Client(None, gated_save)
    data = dict(title="哥斯拉-0.0", date="2026-11-03", target_kind="movie", tmdb_id=1381071)
    await cinema_discovery.Catalogue(media).act(data, 0, "save", pool, "owner")
    assert await cinema_discovery.process_one(pool, media)
    row = await pool.fetchrow(
        "SELECT status, message, extract(epoch from (check_after - updated_at)) AS wait_s FROM cinema_media_jobs WHERE tmdb_id=1381071"
    )
    assert row["status"] == "waiting"
    assert "6 小时后" not in row["message"] and "发售后自动开找" in row["message"]
    assert 6.9 * 86400 <= row["wait_s"] <= 7.1 * 86400


@pytest.mark.asyncio(loop_scope="session")
async def test_imdb_matches_id_only_and_preserves_bangumi(client, monkeypatch):
    import io
    from hakoniwa import cinema_imdb, cinema
    source = io.BytesIO(b"tconst\taverageRating\tnumVotes\ntt1000000\t6.3\t140\ntt0000002\t8.5\t45000\n")
    out = io.BytesIO()
    cinema_imdb.build(source, out)
    monkeypatch.setattr(cinema_imdb, "_current", out.getvalue())
    assert cinema_imdb.lookup("tt0000002") == (8.5, 45000)
    assert cinema_imdb.lookup("tt0000003") is None
    assert cinema_imdb.lookup("tt1000001") is None
    item = {"ProviderIds": {"Imdb": "tt0000002"}, "Id": "77", "Type": "Movie",
            "Overview": "【作品评分】Bangumi 7.7 · IMDb 2.0"}
    assert cinema.card(item)["score"] == "IMDb 8.5（45,000 人） · Bangumi 7.7"

    async def backend(op, args):
        return {"kind": "tv", "id": 7894, "imdb_id": "tt1000000", "score": 8, "votes": 7}

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    client.key_file.unlink()
    row = client.get("/api/cinema/discover/tv/7894").json()
    assert row["imdb_score"] == 6.3 and row["imdb_votes"] == 140


@pytest.mark.asyncio(loop_scope="session")
async def test_douban_rating_is_bound_to_imdb(client, monkeypatch, tmp_path):
    from hakoniwa import cinema_ratings
    monkeypatch.setattr(cinema_ratings, "ROOT", tmp_path)
    calls = []

    async def backend(op, args):
        calls.append((op, args))
        return {"imdb_id": "tt0903747", "score": 9.2, "votes": 398331, "season": "第一季", "other": "omitted"}

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    client.key_file.unlink()
    path = "/api/cinema/douban/"
    assert client.get(path + "bad").status_code == 400
    for _ in range(2):
        assert client.get(path + "tt0903747").json() == {
            "imdb_id": "tt0903747", "score": 9.2, "votes": 398331, "season": "第一季"}
    assert calls == [("douban_rating", {"imdb": "tt0903747"})]
    assert client.get(path + "tt0000001").json() == {}


@pytest.mark.asyncio(loop_scope="session")
async def test_persisted_scores_do_not_wait_for_details(client, monkeypatch, tmp_path):
    from hakoniwa import cinema_ratings, cinema_imdb
    monkeypatch.setattr(cinema_ratings, "ROOT", tmp_path)
    monkeypatch.setattr(cinema_imdb, "lookup", lambda key: (8.7, 51) if key == "tt0133093" else None)
    calls = []

    async def backend(op, args):
        calls.append(op)
        if op == "browse":
            return {"items": [{"kind": "movie", "id": 603, "score": 8.2, "votes": 12}], "more": False}
        assert op == "rating_batch"
        db = {"imdb_id": "tt0133093", "score": 9.1, "votes": 21}
        return {"rows": {"movie:603": {"imdb_id": "tt0133093", "douban": db}}}

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    client.key_file.unlink()
    base = "/api/cinema/"
    assert client.get(base + "ratings?keys=movie:bad").status_code == 400
    assert client.get(base + "discover").json()["items"][0] == {"kind": "movie", "id": 603}
    for _ in range(2):
        assert client.get(base + "ratings?keys=movie:603").json()["rows"]["movie:603"]["imdb_score"] == 8.7
    item = client.get(base + "discover").json()["items"][0]
    assert item["douban"]["score"] == 9.1 and item["imdb_votes"] == 51
    assert client.get(base + "douban/tt0133093").json()["votes"] == 21
    assert calls == ["browse", "rating_batch"]
    assert not cinema_ratings.save("tt0000001", {"imdb_id": "tt0133093"})


@pytest.mark.asyncio(loop_scope="session")
async def test_person_filmography(client, monkeypatch):
    async def backend(op, args):
        assert op == "filmography"
        return {"id": 7, "works": [{"kind": "movie", "id": 4, "title": "月", "score": 6.1}]}

    def bgm(request):
        if request.url.path.endswith("/characters"):
            return httpx.Response(200, json=[dict(subject_id=4, subject_type=2, subject_name="月", name="光")])
        if request.url.path.endswith("/subjects"):
            return httpx.Response(200, json=[dict(id=4, type=2, name="月", staff="导演"), dict(id=5, type=3, name="歌")])
        return httpx.Response(200, json=dict(id=7, name="人"))

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    monkeypatch.setattr(server.state, "cinema_extras_transport", httpx.MockTransport(bgm), raising=False)
    base = "/api/cinema/discover/"
    assert "score" not in client.get(base + "person/7").json()["works"][0]
    assert client.get(base + "person/8").status_code == 502
    works = client.get(base + "voice/7").json()["works"]
    assert len(works) == 1 and works[0]["roles"] == ["配音", "导演"]


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_supplement(client, monkeypatch):
    async def backend(op, args):
        assert op == "discover_title" and args["extended"]
        return dict(kind="movie", id=9, supplement={"synopsis": "简介"}, score=8)

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    assert client.get("/api/cinema/discover/movie/9?info=1").json() == dict(
        kind="movie", id=9, supplement={"synopsis": "简介"})
    assert client.get("/api/cinema/discover/tv/9?info=1").status_code == 502


@pytest.mark.asyncio
async def test_library_sort_supports_rating_and_year_asc_desc(emby_acl):
    seen = []
    sample_items = [
        {"Id": "1", "Type": "Movie", "Name": "Unrated Movie", "SortName": "Unrated Movie", "CommunityRating": None, "ProductionYear": None},
        {"Id": "2", "Type": "Movie", "Name": "High IMDb", "SortName": "High IMDb", "Overview": "【作品评分】IMDb 9.1 · 豆瓣 9.3\n\nClassic", "CommunityRating": 6.5, "ProductionYear": 1994, "PremiereDate": "1994-09-23T00:00:00Z"},
        {"Id": "3", "Type": "Movie", "Name": "Low IMDb", "SortName": "Low IMDb", "Overview": "【作品评分】IMDb 7.2 · 豆瓣 7.4\n\nMid", "CommunityRating": 8.9, "ProductionYear": 2022, "PremiereDate": "2022-05-01T00:00:00Z"},
    ]

    def handler(req):
        if req.url.path.endswith("/Items") and req.url.params.get("ParentId") == "v1":
            seen.append((req.url.params.get("SortBy"), req.url.params.get("SortOrder")))
            return httpx.Response(200, json={"Items": sample_items, "TotalRecordCount": len(sample_items)})
        return emby_acl.handler(req)

    conf = cinema.Conf(url="http://127.0.0.1:8091", key=KEY, user="Minato", public_hosts=())
    results = {}
    async with cinema.Client(conf, transport=httpx.MockTransport(handler)) as c:
        for sort_key in ("rating", "rating_asc", "year", "year_asc", "added_asc", "name_desc"):
            results[sort_key] = await c.library("v1", sort_key, 0, 12)

    assert seen == [
        ("CommunityRating,SortName", "Descending"),
        ("CommunityRating,SortName", "Ascending"),
        ("PremiereDate,ProductionYear,SortName", "Descending"),
        ("PremiereDate,ProductionYear,SortName", "Ascending"),
        ("DateCreated,SortName", "Ascending"),
        ("SortName", "Descending"),
    ]
    # Rating sorts by displayed IMDb score (9.1 vs 7.2, NOT stale Emby CommunityRating 6.5 vs 8.9), NULL always last
    assert [x["id"] for x in results["rating"]["items"]] == ["2", "3", "1"]
    assert [x["id"] for x in results["rating_asc"]["items"]] == ["3", "2", "1"]
    # Year sorts by PremiereDate, undated NULL always last in both directions
    assert [x["id"] for x in results["year"]["items"]] == ["3", "2", "1"]
    assert [x["id"] for x in results["year_asc"]["items"]] == ["2", "3", "1"]


@pytest.mark.asyncio
async def test_discovery_cache_disk_persistence_and_swr(monkeypatch, tmp_path):
    import asyncio
    import time
    from hakoniwa import cinema_discovery

    monkeypatch.setattr(cinema_discovery, "_DISK_ROOT", tmp_path / "disc-v1")
    cinema_discovery._cache.clear()
    calls = 0

    async def fetch_v1():
        nonlocal calls
        calls += 1
        return {"v": calls}

    key = ("swr-test", 1)
    first = await cinema_discovery.cached(key, 60, fetch_v1, disk_key="swr-test|1", stale_ttl=3600)
    assert first == {"v": 1} and calls == 1

    # 模拟重启：清空内存缓存后仍应从磁盘 0 次上游调用直接命中
    cinema_discovery._cache.clear()
    from_disk = await cinema_discovery.cached(key, 60, fetch_v1, disk_key="swr-test|1", stale_ttl=3600)
    assert from_disk == {"v": 1} and calls == 1

    # 模拟超过 fresh TTL 但仍在 SWR 窗口：立即返回旧值并在后台单飞刷新
    cinema_discovery._cache[key] = (time.monotonic() - 120, {"v": 1})
    stale = await cinema_discovery.cached(key, 60, fetch_v1, disk_key="swr-test|1", stale_ttl=3600)
    assert stale == {"v": 1}
    await asyncio.sleep(0.05)
    assert calls == 2
    refreshed = await cinema_discovery.cached(key, 60, fetch_v1, disk_key="swr-test|1", stale_ttl=3600)
    assert refreshed == {"v": 2}


@pytest.mark.asyncio(loop_scope="session")
async def test_discover_forwards_native_rating_and_date_sorts(client, monkeypatch):
    seen = []

    async def backend(op, args):
        if op == "browse":
            seen.append((args["kind"], args["sort"]))
            return {"items": [{"kind": args["kind"], "id": 10, "title": "片"}], "more": False}
        raise AssertionError(op)

    monkeypatch.setattr(server.state, "cinema_media_transport", backend, raising=False)
    for sort_key in ("hot", "rated", "rating_asc", "date_desc", "date_asc"):
        resp = client.get(f"/api/cinema/discover?kind=movie&sort={sort_key}&page=1")
        assert resp.status_code == 200
    assert seen == [("movie", s) for s in ("hot", "rated", "rating_asc", "date_desc", "date_asc")]
    assert client.get("/api/cinema/discover?kind=movie&sort=bogus&page=1").status_code == 400


def test_resolve_original_language_covers_scripts_locations_and_coproductions():
    # 1. 假名 / 谚文 / 纯汉字日片 / 港片粤语 / 华语
    assert cinema.resolve_original_language({"OriginalTitle": "ぼっち・ざ・ろっく！", "ProductionLocations": ["Japan"]}) == "ja"
    assert cinema.resolve_original_language({"OriginalTitle": "기생충", "ProductionLocations": ["South Korea"]}) == "ko"
    assert cinema.resolve_original_language({"OriginalTitle": "乱", "ProductionLocations": ["Japan", "France"]}) == "ja"
    assert cinema.resolve_original_language({"OriginalTitle": "縱橫四海", "ProductionLocations": ["Hong Kong"]}) == "yue"
    assert cinema.resolve_original_language({"OriginalTitle": "霸王别姬", "ProductionLocations": ["China"]}) == "zh"

    # 2. 欧美大片（含 RuTor 33xRus + 5xEng 场景）
    rutor_src = {"MediaStreams": [
        {"Type": "Audio", "Language": "rus", "DisplayTitle": "Russian DTS-HD"},
        {"Type": "Audio", "Language": "eng", "DisplayTitle": "English TrueHD 5.1"},
    ]}
    assert cinema.resolve_original_language(
        {"OriginalTitle": "The Thing", "ProductionLocations": ["United States of America"]},
        src=rutor_src,
    ) == "en"
    assert cinema.resolve_original_language(
        {"OriginalTitle": "Blue Planet II", "ProductionLocations": ["英国"]},
        src=rutor_src,
    ) == "en"

    # 3. 英法合拍英语原声片（The Substance：法国+英国，片源只有 rus+eng 无 fre）
    assert cinema.resolve_original_language(
        {"OriginalTitle": "The Substance", "ProductionLocations": ["France", "United Kingdom"]},
        src=rutor_src,
    ) == "en"

    # 4. 剧集单集优先沿用 Series 元数据
    assert cinema.resolve_original_language(
        {"Name": "第 1 集", "OriginalTitle": "One Ocean"},
        series_item={"OriginalTitle": "Blue Planet II", "ProductionLocations": ["United Kingdom"]},
        src=rutor_src,
    ) == "en"

