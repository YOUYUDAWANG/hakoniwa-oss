"""放映厅（2026-11-16）：接同机 Emby。浏览器能不能直接放的判断、跳转链要带浏览器自己的 UA、key 不出服务端、进度写回 Emby。"""

from __future__ import annotations

import json
import urllib.parse as U

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import cinema, nenrin, server

from fakes import FakeNenrin

KEY = "emby-key-for-hakoniwa-0123456789"
CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.10 Safari/537.36"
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


# ---------- 接口（要库） ----------

class FakeEmby:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict]] = []
        self.userdata: dict[str, dict] = {"ep1": {"PlaybackPositionTicks": 600 * cinema.TICKS, "Played": False}}
        self.played: set[str] = set()

    def episode(self, iid, idx, sources):
        return {"Id": iid, "Type": "Episode", "Name": f"第{idx}话", "SeriesName": "示例乐队", "SeriesId": "se1", "SeasonId": "sn1",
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
        if path == "/Users":
            return httpx.Response(200, json=[{"Id": "u-old", "Name": "hajimi", "LastActivityDate": "2026-09-05T07:06:05Z"},
                                             {"Id": "1a2b3c", "Name": "Minato", "LastActivityDate": "2026-11-08T12:27:53Z"}])
        if path == "/Users/1a2b3c/Views":
            return httpx.Response(200, json={"Items": [{"Id": "v1", "Name": "动画剧集", "CollectionType": "tvshows"},
                                                       {"Id": "v9", "Name": "音乐", "CollectionType": "music"}]})
        if path == "/Users/1a2b3c/Items/Resume":
            return httpx.Response(200, json={"Items": [ep1]})
        if path == "/Shows/NextUp":
            return httpx.Response(200, json={"Items": [ep1]})
        if path == "/Users/1a2b3c/Items/Latest":
            return httpx.Response(200, json=[{"Id": "se1", "Type": "Series", "Name": "示例乐队", "ImageTags": {"Primary": "tag-se1"}, "UserData": {"UnplayedItemCount": 11}}])
        if path in ("/Users/1a2b3c/Items/ep1", "/Users/1a2b3c/Items/ep2"):
            return httpx.Response(200, json=ep1 if path.endswith("ep1") else ep2)
        if path == "/Shows/se1/Episodes":
            return httpx.Response(200, json={"Items": [ep1, ep2]})
        if path == "/videos/ep1/stream.mkv":
            assert q.get("Static") == "true" and q.get("MediaSourceId") == "ms1"
            return httpx.Response(302, headers={"location": STRM})
        if path == "/Videos/ep1/ms1/Subtitles/10/Stream.vtt":
            return httpx.Response(200, content="WEBVTT\n\n00:01.000 --> 00:02.000\n示例乐队\n".encode())
        if path == "/Videos/ep1/ms1/Subtitles/10/Stream.ass":
            return httpx.Response(200, content="[Script Info]\nTitle: 示例乐队\n".encode())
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
def client(pool, clean, settings, monkeypatch, tmp_path):
    emby = FakeEmby()
    key_file = tmp_path / "emby.key"
    key_file.write_text(KEY)
    cinema._USER.update(key="", at=0.0, id="", name="")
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
    assert j["next"] == {"id": "ep2", "label": "示例乐队 S01E02 第2话"}
    j2 = client.get("/api/cinema/play/ep2").json()
    assert j2["playable"] is False and "DTS" in j2["why"] and j2["next"] is None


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
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/vtt") and "示例乐队" in r.text
    ass = client.get("/api/cinema/sub/ep1/ms1/10.ass")                         # Mac 应用里的 mpv 要原样的 ASS（保留特效）
    assert ass.status_code == 200 and ass.headers["content-type"].startswith("text/x-ssa") and "[Script Info]" in ass.text
    assert client.get("/api/cinema/sub/ep1/ms1/10.exe").status_code == 502
    img = client.get("/api/cinema/img/se1/Primary", params={"w": 360, "tag": "tag-se1"})
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and "immutable" in img.headers["cache-control"]
    assert client.get("/api/cinema/img/se1/Evil").status_code == 502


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
    """2026-11-16 用户看过线上的放映厅后：「挂进顶栏吧」。紧挨看图，不占数字键；地址 #/space/cinema 认得。"""
    from pathlib import Path
    static = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space"
    shell = (static / "space-shell.js").read_text(encoding="utf-8")
    stay = (static / "space-stay.js").read_text(encoding="utf-8")
    assert "['cinema', '', '放映厅', 'film', 'with']" in shell
    assert shell.index("['gallery', ''") < shell.index("['cinema', ''")
    assert "'cinema'" in stay and "space-cinema.css" in shell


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


# ---------- 观看记录（2026-11-16 需求说明：「做吧」——看过的片子记进箱庭，助手知道在看什么） ----------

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
    assert (w["title"], w["episode_label"], w["kind"], w["player"]) == ("示例乐队", "S01E01 第1话", "Episode", "browser")
    assert w["watched"] == 812 and w["finished"] is True and w["duration"] == 1440 and w["series_id"] == "se1"
    # 没带 watch 的（不满 30 秒）只写 Emby 进度，不记观看
    client.post("/api/cinema/progress", json={"id": "ep2", "seconds": 12}, headers=client.h)
    assert client.post("/api/cinema/progress", json={"id": "ep2", "seconds": 40, "watch": wid, "watched": 40}, headers=client.h).status_code == 502   # 编号和片子对不上
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM cinema_watches") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_hand_off_to_iina_is_recorded(client, pool):
    r = client.post("/api/cinema/opened", json={"id": "ep2", "watch": "hand0001abcd", "player": "iina"}, headers=client.h)
    assert r.status_code == 200
    assert client.post("/api/cinema/opened", json={"id": "ep2", "watch": "hand0002abcd", "player": "vlc"}, headers=client.h).status_code == 502
    async with pool.acquire() as c:
        w = await c.fetchrow("SELECT title, episode_label, player, watched FROM cinema_watches")
    assert (w["title"], w["episode_label"], w["player"], w["watched"]) == ("示例乐队", "S01E02 第2话", "iina", 0)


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
        await cinema.record_watch(c, "owner", "w-example_band-001", "102", await brief("示例乐队", "S01E05 第5话"), watched=900, position=900)
        assert await cinema.watching_now(c, now) == "正在看：《示例乐队》S01E05 第5话"
        await c.execute("UPDATE cinema_watches SET updated_at = now() - interval '30 minutes'")
        assert await cinema.watching_now(c, now) == "近2h看过：《示例乐队》S01E05 第5话（看了 15 分钟）"
        await c.execute("UPDATE cinema_watches SET updated_at = now() - interval '3 hours'")
        assert await cinema.watching_now(c, now) == ""
        day = await cinema.day_watches(c, now - timedelta(hours=12), now + timedelta(minutes=1))
        assert day == ["《沙丘》（交给 IINA 放的，看了多久不知道）", "《示例乐队》S01E05 第5话（看了 15 分钟）"]
        out = await sense_distill.recall(c, None, query="孤独", domains=["cinema"], use_semantic=False, nenrin=FakeNenrin())
    assert [h["domain"] for h in out["hits"]] == ["cinema"] and "S01E05" in out["hits"][0]["excerpt"]
    assert "cinema" in sense_distill.ALL_DOMAINS


@pytest.mark.asyncio(loop_scope="session")
async def test_pulse_header_includes_cinema_watching(pool, clean, settings):
    """整体性：看片记进 cinema_watches 后，助手 [实时脉搏] 要能念出「正在看」（#3465③ / ）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from hakoniwa import nijika_bridge
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 16, 20, 10, tzinfo=ZoneInfo("Asia/Tokyo"))

    async def brief():
        return {"kind": "Episode", "title": "示例乐队", "episode_label": "S01E03 第3话",
                "series_id": "se1", "year": 2022, "duration": 1440.0}

    async with pool.acquire() as c:
        await cinema.record_watch(c, "owner", "w-pulse-00001", "ep99", brief, watched=120, position=120)
        pulse = await nijika_bridge._build_pulse_header(c, sealer, now_dt=now)
    assert "正在看：《示例乐队》S01E03 第3话" in pulse
