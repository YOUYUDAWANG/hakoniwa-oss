"""云音乐多源聚合、在线播控、歌词封面补齐与完整入库工作台测试（2026-11-17）。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import urllib.parse as U

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import music, music_control, music_match, music_online, nenrin, server
from hakoniwa.auth import create_key

from fakes import FakeNenrin
from test_music import FakeGateway, PASSWORD


class FakeOnlineGateway:
    """模拟 18383 在线音乐网关与入库桥接服务。"""

    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.resolve_calls: dict[str, int] = {}
        self.ticket_seq = 0
        self.expire_first_stream = False
        self.audio_bytes = b"ID3" + b"\xff" * 2048
        self.cover_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        self.logged_in = {"netease": True, "qq": False}
        self.ytm_logged_in = False
        self.ytm_browser_has_login = False
        self.jobs = [
            {
                "jobId": "b1:k1",
                "batch": "b1",
                "key": "k1",
                "title": "群青",
                "artist": "YOASOBI",
                "album": "",
                "source": "kuwo",
                "sourceLabel": "酷我音乐",
                "originalSource": "netease",
                "sourceMutated": True,
                "status": "needs_metadata",
                "rawStatus": "needs_metadata",
                "libraryId": "",
                "error": "缺少专辑名称",
                "stages": {"download": 2.4},
                "canRetry": True,
                "canEditMetadata": True,
            }
        ]

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        q = dict(U.parse_qsl(req.url.query.decode()))
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        self.calls.append((req.method, path, body or q))

        if path == "/providers":
            return httpx.Response(200, json={"providers": [{"id": k, "label": v} for k, v in music_online.PROVIDERS]})
        if path == "/cloud-account":
            return httpx.Response(200, json={"loggedIn": self.logged_in["netease"], "nickname": "listener" if self.logged_in["netease"] else ""})
        if path == "/qq-account":
            return httpx.Response(200, json={"loggedIn": self.logged_in["qq"], "nickname": ""})
        if path == "/ytm-account":
            return httpx.Response(200, json={"loggedIn": self.ytm_logged_in, "nickname": "yt-listener" if self.ytm_logged_in else "", "browser": False})
        if path == "/ytm-login":
            act = (body or {}).get("action")
            if act == "sync":
                if not self.ytm_browser_has_login:
                    return httpx.Response(409, json={"error": "登录浏览器里还没有 YouTube 的登录信息"})
                self.ytm_logged_in = True
                return httpx.Response(200, json={"loggedIn": True, "nickname": "yt-listener", "browser": False})
            if act == "logout":
                self.ytm_logged_in = False
                return httpx.Response(200, json={"loggedIn": False, "nickname": "", "browser": False})
            return httpx.Response(400, json={"error": "bad action"})
        if path == "/ytm-like":
            if not self.ytm_logged_in:
                return httpx.Response(401, json={"error": "需要先连接 YouTube Music"})
            return httpx.Response(200, json={"ok": True, "liked": bool((body or {}).get("liked"))})
        if path == "/ytm-history":
            if not self.ytm_logged_in:
                return httpx.Response(401, json={"error": "需要先连接 YouTube Music"})
            return httpx.Response(200, json={"ok": True, "recorded": True})
        if path == "/ytm":
            if not self.ytm_logged_in:
                return httpx.Response(401, json={"error": "需要先连接 YouTube Music"})
            if q.get("kind") in ("mix", "radio"):
                return httpx.Response(200, json={"title": "曲のミックス", "tracks": [
                    {"id": "online:youtube:PXkHAlskFAM", "provider": "youtube", "sourceLabel": "YouTube", "sourceId": "PXkHAlskFAM",
                     "title": "晴る", "artist": "ヨルシカ", "album": "二人称", "durationMs": 273000, "imageId": "online:youtube:PXkHAlskFAM", "liked": True},
                    {"id": "online:youtube:vvt4lfjFxWM", "provider": "youtube", "sourceId": "vvt4lfjFxWM", "title": "過去を喰らう", "artist": "花譜", "durationMs": 243000}]})
            if q.get("kind") == "home":
                return httpx.Response(200, json={"sections": [
                    {"title": "曲のミックス", "tracks": [{"id": "online:youtube:PXkHAlskFAM", "provider": "youtube", "sourceId": "PXkHAlskFAM", "title": "晴る", "artist": "ヨルシカ", "durationMs": 0}]},
                    {"title": "花譜", "items": [{"id": "ytm:PLabc123", "type": "playlist", "provider": "youtube", "title": "歌ってみた / Covers"},
                                             {"id": "ytm:MPREb_abc", "type": "album", "provider": "youtube", "title": "寓話γ", "subtitle": "花譜"}]},
                    {"title": "空栏", "tracks": [], "items": []}]})
            if q.get("kind") in ("playlist", "album"):
                return httpx.Response(200, json={"title": "寓話γ", "tracks": [
                    {"id": "online:youtube:vvt4lfjFxWM", "provider": "youtube", "sourceId": "vvt4lfjFxWM", "title": "過去を喰らう", "artist": "花譜", "durationMs": 243000}]})
            return httpx.Response(200, json={"tracks": [], "items": []})
        if path == "/cloud-login":
            act = (body or {}).get("action")
            if act == "create":
                return httpx.Response(200, json={"challenge": "ch-ne-1", "image": "data:image/png;base64,AAA", "status": "waiting"})
            if act == "check":
                self.logged_in["netease"] = True
                return httpx.Response(200, json={"status": "connected", "loggedIn": True, "nickname": "listener"})
            if act == "logout":
                self.logged_in["netease"] = False
                return httpx.Response(200, json={"loggedIn": False})
        if path == "/search" and q.get("q") == "結束バンド":          # 音乐人页按歌手名搜酷我、YouTube Music
            src = q.get("sources")
            return httpx.Response(200, json={"tracks": [
                {"id": f"online:{src}:k1", "provider": src, "title": "ギターと孤独と蒼い惑星", "artist": "結束バンド", "durationMs": 0},
                {"id": f"online:{src}:k2", "provider": src, "title": "あのバンド", "artist": "結束バンド", "durationMs": 211000},
                {"id": f"online:{src}:k3", "provider": src, "title": "あのバンド", "artist": "別のバンド", "durationMs": 180000},
            ], "nextOffset": None})
        if path == "/search":
            return httpx.Response(200, json={
                "pending": ["youtube", "not-a-source"] if req.url.params.get("q") == "慢音源" else [],
                "tracks": [
                    {"id": "online:kuwo:268650423", "provider": "kuwo", "sourceLabel": "酷我音乐", "sourceId": "268650423",
                     "title": "アイドル", "artist": "YOASOBI", "album": "THE BOOK 3", "durationMs": 213000, "imageId": "online:kuwo:268650423"},
                    {"id": "online:netease:1901371647", "provider": "netease", "sourceLabel": "网易云音乐", "sourceId": "1901371647",
                     "title": "アイドル", "artist": "YOASOBI", "album": "Single", "durationMs": 213000, "imageId": "online:netease:1901371647"},
                ],
                "nextOffset": None,
                "total": 2,
                "warnings": [],
            })
        if path == "/cloud":
            kind = q.get("kind")
            if kind == "daily" and not self.logged_in["netease"]:
                return httpx.Response(401, json={"error": "请先登录网易云"})
            if kind == "search":
                return httpx.Response(200, json={"items": [{"id": "al-99", "title": "THE BOOK 3", "subtitle": "YOASOBI", "type": "album", "imageId": "online:netease-album:99"}]})
            return httpx.Response(200, json={"tracks": [{"id": "online:netease:1901371647", "provider": "netease", "sourceLabel": "网易云音乐", "sourceId": "1901371647", "title": "孤勇者", "artist": "陈奕迅", "album": "Single", "durationMs": 256000}], "items": []})
        if path == "/artists":
            if q.get("q") == "結束バンド" and q.get("source") == "qq":       # 网关限流：不能当成 QQ 上没有这位
                return httpx.Response(429, json={"error": "加载过于频繁，请稍后重试"})
            if q.get("q") == "結束バンド" and q.get("source") == "netease":
                return httpx.Response(200, json={"artists": [{"id": "777", "name": "結束バンド", "aliases": ["Kessoku Band"], "albumCount": 2}]})
            return httpx.Response(200, json={"artists": []})
        if path == "/artist-songs" and q.get("id") == "777":
            return httpx.Response(200, json={"tracks": [
                {"id": "online:netease:5001", "provider": "netease", "title": "青春コンプレックス", "artist": "結束バンド", "durationMs": 204000, "releaseDate": "2022-10-09"},
                {"id": "online:netease:5002", "provider": "netease", "title": "ドッペルゲンガー", "artist": "結束バンド", "durationMs": 230000, "releaseDate": "2023-05-01"},
            ], "nextOffset": None})
        if path == "/artist-albums" and q.get("id") == "777":
            return httpx.Response(200, json={"albums": [
                {"id": "900", "title": "結束バンド", "releaseDate": "2022-12-28", "kind": "专辑", "songCount": 14},
                {"id": "901", "title": "We will", "releaseDate": "2023-08-23", "kind": "EP/Single", "songCount": 3},
            ], "artist": {"id": "777", "name": "結束バンド", "imageId": "online:netease-artist:777", "description": "四人乐队"}, "nextOffset": None})
        if path == "/cloud-like":
            return httpx.Response(200, json={"liked": bool((body or {}).get("liked"))})
        if path == "/cloud-lyrics":
            return httpx.Response(200, json={"lrc": {"lyric": "[00:00.00]第一句歌词\n[00:02.00]第二句歌词"}})
        if path == "/candidate-meta":
            ref = q.get("ref", "")
            return httpx.Response(200, json={"ref": ref, "provider": ref.split(":")[0], "title": "アイドル", "artist": "YOASOBI", "album": "THE BOOK 3", "duration": 213.0})
        if path == "/cover":
            return httpx.Response(200, content=self.cover_png, headers={"content-type": "image/png"})
        if path == "/resolve":
            ref = (body or {}).get("ref", "")
            self.resolve_calls[ref] = self.resolve_calls.get(ref, 0) + 1
            self.ticket_seq += 1
            return httpx.Response(200, json={"ticket": f"tk-{self.ticket_seq}", "expires": 9999999999, "resolver": "haitangw", "codec": "mp3", "bitrate": 320})
        if path == "/stream":
            tk = q.get("ticket", "")
            if self.expire_first_stream and tk == "tk-1":
                return httpx.Response(404, json={"error": "expired"})
            rng = req.headers.get("Range")
            if rng == "bytes=0-15":
                return httpx.Response(206, content=self.audio_bytes[:16], headers={"content-type": "audio/mpeg", "content-range": f"bytes 0-15/{len(self.audio_bytes)}", "accept-ranges": "bytes"})
            return httpx.Response(200, content=self.audio_bytes, headers={"content-type": "audio/mpeg", "accept-ranges": "bytes"})
        if path == "/youtube-plan":
            return httpx.Response(200, json={"ref": "youtube:dQw4w9WgXcQ", "source": "youtube", "id": "dQw4w9WgXcQ", "name": "アイドル (Cover)", "artist": "Tester", "album": "", "duration": 200.0})
        if path == "/workflow-jobs":
            if self.jobs is None:
                return httpx.Response(500, json={"error": "入库服务挂了"})
            return httpx.Response(200, json={"summary": {"total": len(self.jobs), "attention": 1}, "jobs": self.jobs})
        if path == "/workflow-submit":
            return httpx.Response(200, json={"queued": 1, "skipped": 0, "batch": "b-new"})
        if path == "/workflow-control":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/workflow-retry":
            return httpx.Response(200, json={"status": "queued"})
        return httpx.Response(404, json={"error": "not found"})


def test_online_id_and_normalization_rules():
    for good in (
        "online:netease:1901371647",
        "online:kuwo:268650423",
        "online:migu:600930000006123875|2|HQ",
        "online:bilibili:BV1Wj411b7cw|1285799022",
        "online:joox:bjnGxvxqhorI7l_9be6hYA==",
    ):
        assert music.is_online_id(good)
        assert music.check_song_id(good) == good
        assert music.check_cover_id(good) == good
        assert music_control.player_song({"id": good, "title": "歌", "provider": "kuwo", "sourceLabel": "酷我"})["online"] is True

    for bad in ("online:kuwo:../etc/passwd", "online:netease:123/456", "online:a:bad?x=1", "online:netease:"):
        assert not music.is_online_id(bad)
        with pytest.raises(music.MusicError):
            music.check_song_id(bad)
        assert music_control.player_song({"id": bad, "title": "bad"}) is None

    assert music.check_cover_id("online:netease-album:12345") == "online:netease-album:12345"
    with pytest.raises(music.MusicError):
        music.check_cover_id("online:netease-album:..bad")

    cov = music_online.register_cover_url("https://img2.kuwo.cn/star/albumcover/300/1.jpg")
    assert cov.startswith("online:cover:")
    assert music_online.lookup_cover_url(cov) == "https://img2.kuwo.cn/star/albumcover/300/1.jpg"


@pytest.mark.asyncio
async def test_online_client_stream_ticket_cache_and_refresh():
    music_online._TICKETS.clear()
    gw = FakeOnlineGateway()
    oc = music_online.OnlineClient("http://online.test", "", "secret", "alice", transport=httpx.MockTransport(gw.handler))
    try:
        r1 = await oc.stream_response("online:kuwo:268650423", "bytes=0-15")
        assert r1.status_code == 206
        chunks = [c async for c in r1.body_iterator]
        assert b"".join(chunks) == gw.audio_bytes[:16]
        assert gw.resolve_calls["kuwo:268650423"] == 1

        # 第二次拖进度直接复用缓存票据，不重打 /resolve
        r2 = await oc.stream_response("online:kuwo:268650423", "bytes=0-15")
        assert r2.status_code == 206
        _ = [c async for c in r2.body_iterator]
        assert gw.resolve_calls["kuwo:268650423"] == 1

        # 票据在上游过期（返回 403 / 404 / 410）时自动清缓存重取票据恢复
        gw.expire_first_stream = True
        r3 = await oc.stream_response("online:kuwo:268650423", "bytes=0-15")
        assert r3.status_code == 206
        assert b"".join([c async for c in r3.body_iterator]) == gw.audio_bytes[:16]
        assert gw.resolve_calls["kuwo:268650423"] == 2
    finally:
        await oc.aclose()


@pytest.mark.asyncio
async def test_online_providers_only_four_and_stream_refreshes_on_403_410():
    """音源只保留四家（删净 5 个废弃源）；流代理遇到 403/410 过期链接时清票据重试。"""
    assert [k for k, _ in music_online.PROVIDERS] == ["netease", "qq", "kuwo", "youtube"]
    music_online._TICKETS.clear()
    music_online._RESOLVED.clear()
    resolves = 0
    stream_codes = [403, 206, 410, 206]

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal resolves
        if req.url.path == "/providers":
            return httpx.Response(200, json={"providers": [
                {"id": "netease", "label": "网易云"},
                {"id": "kugou", "label": "酷狗"},
                {"id": "youtube", "label": "YouTube Music"},
            ]})
        if req.url.path == "/resolve":
            resolves += 1
            return httpx.Response(200, json={"ticket": f"tk-{resolves}", "expires": 9999999999})
        if req.url.path == "/stream":
            code = stream_codes.pop(0)
            if code in (403, 410):
                return httpx.Response(code, text="expired")
            return httpx.Response(206, content=b"AUDIO", headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    oc = music_online.OnlineClient("http://online.test", "", "secret", "alice", transport=httpx.MockTransport(handler))
    try:
        provs = await oc.providers()
        assert [p["id"] for p in provs] == ["netease", "youtube"]
        r1 = await oc.stream_response("online:kuwo:1", "bytes=0-4")
        assert r1.status_code == 206 and resolves == 2
        _ = [c async for c in r1.body_iterator]
        r2 = await oc.stream_response("online:kuwo:1", "bytes=0-4")
        assert r2.status_code == 206 and resolves == 3
        _ = [c async for c in r2.body_iterator]
    finally:
        await oc.aclose()


@pytest.fixture
def online_client(pool, clean, settings, monkeypatch, tmp_path):
    music_online._TICKETS.clear()
    sub = FakeGateway()
    on = FakeOnlineGateway()
    fake_nr = FakeNenrin()
    real_nr = nenrin.NenrinClient
    nd_db = tmp_path / "navidrome.db"
    con = sqlite3.connect(nd_db)
    con.execute("CREATE TABLE media_file (id TEXT PRIMARY KEY, title TEXT, artist TEXT, missing BOOL)")
    con.execute("INSERT INTO media_file VALUES ('lib-dup-1', 'アイドル', 'YOASOBI', 0)")
    con.commit()
    con.close()

    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nr(s, transport=httpx.MockTransport(fake_nr.handler)))
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(sub.handler), raising=False)
    monkeypatch.setattr(server.state, "online_transport", httpx.MockTransport(on.handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(lambda req: httpx.Response(404)), raising=False)
    key_file = tmp_path / "gateway.key"
    key_file.write_text("gw-test-key", encoding="utf-8")

    with TestClient(
        server.build_app(
            settings.model_copy(
                update={
                    "dev_owner": True,
                    "navidrome_db": str(nd_db),
                    "cover_cache_dir": str(tmp_path / "cover-cache"),
                    "music_online_url": "http://online.test",
                    "music_online_key_file": str(key_file),
                }
            )
        ),
        client=("127.0.0.1", 5000),
    ) as tc:
        tc.gw = sub
        tc.on = on
        tc.h = {"Origin": settings.origin}
        tc.nd_db = nd_db
        yield tc
    music_match.forget()


@pytest.mark.asyncio(loop_scope="session")
async def test_library_views_and_local_search(online_client, monkeypatch):
    async def unexpected_index(ctx):
        raise AssertionError("local search cannot depend on the cross-provider index")

    config = {"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}
    assert online_client.post("/api/music/config", json=config, headers=online_client.h).status_code == 200
    monkeypatch.setattr(music_online, "library_index", unexpected_index)
    sr = online_client.get("/api/music/online/search", params={"q": "アイドル", "sources": "local"})
    assert sr.status_code == 200 and sr.json()["online"]["tracks"] == []
    library = online_client.get("/api/music?view=library").json()["home"]
    assert "recent" in library and "playlists" in library and "starred_songs" not in library
    assert set(online_client.get("/api/music?view=liked").json()["home"]) == {"starred_songs"}


@pytest.mark.asyncio(loop_scope="session")
async def test_online_search_browse_stream_lyrics_cover_and_history(online_client, pool):
    st = online_client.get("/api/music/online/status").json()
    assert st["available"] is True and len(st["providers"]) == 4 and st["accounts"]["netease"]["loggedIn"] is True

    sr = online_client.get("/api/music/online/search", params={"q": "アイドル", "type": "all", "sources": "all"}).json()
    assert any(t["id"] == "online:netease:1901371647" for t in sr["online"]["tracks"])
    assert any(t.get("libraryId") == "lib-dup-1" for t in sr["online"]["tracks"])

    # 网关没等到的慢音源照样报给页面（页面据此过一会儿再取），不认识的名字丢掉
    assert sr["online"]["pending"] == []
    for kind in ("all", "song"):
        slow = online_client.get("/api/music/online/search", params={"q": "慢音源", "type": kind, "sources": "all", "local": "0"}).json()
        assert slow["online"]["pending"] == ["youtube"] and slow["online"]["tracks"]

    # 页面先单独取曲库结果、再取全网：local=0 时不重复搜曲库；sources=local 时不打网关
    gw_before = len(online_client.on.calls)
    only_local = online_client.get("/api/music/online/search", params={"q": "アイドル", "type": "all", "sources": "local"}).json()
    assert only_local["online"]["tracks"] == [] and len(online_client.on.calls) == gw_before
    sub_before = len(online_client.gw.calls) if hasattr(online_client.gw, "calls") else None
    no_local = online_client.get("/api/music/online/search", params={"q": "アイドル", "type": "all", "sources": "all", "local": "0"}).json()
    assert no_local["local"] == {"songs": [], "albums": [], "artists": []} and no_local["online"]["tracks"]
    if sub_before is not None:
        assert len(online_client.gw.calls) == sub_before

    st_resp = online_client.get("/api/music/stream/online:netease:1901371647", headers={"Range": "bytes=0-15"})
    assert st_resp.status_code == 206 and st_resp.content == online_client.on.audio_bytes[:16]

    cov = online_client.get("/api/music/cover/online:kuwo:268650423", params={"size": 300})
    assert cov.status_code == 200 and cov.content == online_client.on.cover_png

    lyr = online_client.get("/api/music/lyrics/online:netease:1901371647").json()
    assert lyr["synced"] is True and lyr["lines"][0]["text"] == "第一句歌词"

    # 在线的歌点红心：网易云在那边同步喜欢；哪个音源的都送去入库（2026-11-18 起，原来别的音源要先手动「加入曲库」）
    liked = online_client.post("/api/music/star/online:netease:1901371647", json={"on": True, "title": "孤勇者", "artist": "陈奕迅"}, headers=online_client.h).json()
    assert liked == {"ok": True, "starred": True, "ingest": {"state": "submitted"}}
    assert [c for c in online_client.on.calls if c[1] in ("/cloud-like", "/workflow-submit")][-2:] == [
        ("POST", "/cloud-like", {"id": "1901371647", "liked": True}), ("POST", "/workflow-submit", {"ref": "netease:1901371647", "force": False})]
    other = online_client.post("/api/music/star/online:kuwo:268650423", json={"on": True}, headers=online_client.h).json()      # 没带歌名：向入库服务问
    assert other["starred"] is True and other["ingest"] == {"state": "submitted"}
    off = online_client.post("/api/music/star/online:kuwo:268650423", json={"on": False}, headers=online_client.h).json()
    assert off == {"ok": True, "starred": False, "ingest": {"state": "cancelled"}}

    # 在线播放可记入听歌足迹
    play = online_client.post("/api/music/plays", json={
        "play_id": "11111111-1111-4111-8111-111111111111",
        "song": {"id": "online:kuwo:268650423", "title": "アイドル", "artist": "YOASOBI", "album": "THE BOOK 3", "duration": 213},
        "duration": 213, "listened": 210, "position": 210, "reason": "ended",
    }, headers=online_client.h)
    assert play.status_code == 200 and play.json()["outcome"] == "finished"


@pytest.mark.asyncio(loop_scope="session")
async def test_online_lists_use_the_library_copy_and_liking_it_does_not_ingest_again(online_client):
    """2026-11-18：网上列表里曲库已有的歌显示成网上的，点红心会再入库一份重复的。
    网上的列表（这里是日推）里曲库已经有的那首换成曲库那首；就算从搜索这类还标着网上编号的地方点红心，也点在曲库那首上，不再送去入库。
    同一演唱者用相同歌手名；仅时长相同不再视为同一录音（翻唱也可能同长）。"""
    con = sqlite3.connect(online_client.nd_db)
    con.execute("ALTER TABLE media_file ADD COLUMN duration REAL")
    con.execute("INSERT INTO media_file VALUES ('lib-gyz', '孤勇者', '陈奕迅', 0, 256.2)")
    con.commit()
    con.close()
    music_match.forget()
    assert online_client.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers=online_client.h).status_code == 200
    daily = online_client.get("/api/music/online/browse", params={"kind": "daily"}).json()
    song = daily["tracks"][0]
    assert song["id"] == "lib-gyz" and song["onlineId"] == "online:netease:1901371647" and song["onlineProvider"] == "netease"
    before = len(online_client.on.calls)
    liked = online_client.post("/api/music/star/online:netease:1901371647", json={"on": True, "title": "孤勇者", "artist": "陈奕迅", "duration": 256},
                               headers=online_client.h).json()
    assert liked["ingest"] == {"state": "in_library", "libraryId": "lib-gyz"}
    assert not [c for c in online_client.on.calls[before:] if c[1] == "/workflow-submit"]
    assert ("star", "lib-gyz") in [(m, q.get("id")) for m, q in online_client.gw.calls]
    # 搜索结果：网上那首标上曲库编号，页面据此和曲库那首并成一条
    sr = online_client.get("/api/music/online/search", params={"q": "アイドル", "type": "song", "sources": "all", "local": "0"}).json()
    assert {t.get("libraryId") for t in sr["online"]["tracks"]} == {"lib-dup-1"}
    # 搜歌只问四家
    assert [c[2].get("sources") for c in online_client.on.calls if c[1] == "/search"][-1] == "netease,qq,kuwo,youtube"


@pytest.mark.asyncio(loop_scope="session")
async def test_artist_page_merges_the_library_and_four_sources_into_one_full_list(online_client, pool):
    """音乐人页（2026-11-18）：曲库先出；网易云、QQ 按名字自动对上；酷我、YT Music 按名字搜再挑出他唱的；同一首只出一条。"""
    oc = online_client
    assert oc.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers=oc.h).status_code == 200
    page = oc.get("/api/music/artist-page/ar1").json()
    assert page["artist"]["name"] == "結束バンド" and [s["id"] for s in page["songs"]] == ["so1", "so2"]
    assert page["stats"] == {"songs": 2, "inLibrary": 2, "plays": 0, "albums": 1} and page["links"] == {}

    full = oc.get("/api/music/artist-online", params={"library": "ar1"}).json()
    by = {s["title"]: s for s in full["songs"]}
    assert set(by) == {"青春コンプレックス", "ギターと孤独と蒼い惑星", "ドッペルゲンガー", "あのバンド"}       # 別のバンド 的不算
    assert by["青春コンプレックス"]["id"] == "so1" and by["青春コンプレックス"]["sources"] == ["local", "netease"]
    assert by["ギターと孤独と蒼い惑星"]["id"] == "so2" and by["ギターと孤独と蒼い惑星"]["sources"] == ["local", "kuwo", "youtube"]
    assert by["ドッペルゲンガー"]["inLibrary"] is False and by["あのバンド"]["sources"] == ["kuwo", "youtube"]
    assert full["stats"]["inLibrary"] == 2 and full["links"]["netease"]["id"] == "777" and full["links"]["netease"]["by"] == "auto"
    assert "qq" not in full["links"] and full["photo"] == "online:netease-artist:777" and full["bio"] == "四人乐队"
    albums = {a.get("name") or a.get("title"): a for a in full["albums"]}
    assert albums["結束バンド"]["inLibrary"] and albums["結束バンド"]["releaseDate"] == "2022-12-28"
    assert albums["We will"]["kind"] == "EP" and full["latest"]["title"] == "We will"
    async with pool.acquire() as conn:
        rows = {r["provider"]: (r["ref"], r["chosen_by"]) for r in await conn.fetch("SELECT provider, ref, chosen_by FROM music_artist_links WHERE library_id='ar1'")}
    assert rows == {"netease": ("777", "auto")}       # QQ 那次被限流：不记成「没有同名的」，下次再找

    # 只要网易云和 QQ（页面先画这一步）
    first = oc.get("/api/music/artist-online", params={"library": "ar1", "sources": "netease,qq"}).json()
    assert {s["title"] for s in first["songs"]} == {"青春コンプレックス", "ギターと孤独と蒼い惑星", "ドッペルゲンガー"}

    # 网易云这一家不关联：只剩曲库和按名字搜来的
    assert oc.post("/api/music/artist-link", json={"library": "ar1", "provider": "netease", "off": True}, headers=oc.h).json()["ok"]
    off = oc.get("/api/music/artist-online", params={"library": "ar1"}).json()
    assert "netease" not in off["links"] and "ドッペルゲンガー" not in {s["title"] for s in off["songs"]}
    # 他指定一位
    pick = oc.post("/api/music/artist-link", json={"library": "ar1", "provider": "netease", "id": "777", "online_name": "結束バンド"}, headers=oc.h).json()
    assert pick["link"]["by"] == "user"

    # 按名字找：曲库里有就给曲库那位
    assert oc.get("/api/music/artist-lookup", params={"name": "結束バンド"}).json()["library"]["id"] == "ar1"
    # 收藏歌手
    assert oc.post("/api/music/star/ar1", json={"on": True, "kind": "artist"}, headers=oc.h).json()["starred"] is True
    assert ("star", "ar1") in [(m, c.get("artistId")) for m, c in oc.gw.calls]


def test_online_search_model_js():
    """同曲合并（含翻页追加）、按音源筛、限流判断、缓存、输入法组字不触发搜索：纯逻辑在 node 里跑。"""
    import subprocess
    from pathlib import Path

    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_online_model.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_shrink_cover_keeps_small_and_unknown_images():
    from hakoniwa import music_media

    big = _big_cover_png(900)
    data, ctype = music_media.shrink_cover(big, "image/png", 160)
    assert ctype == "image/jpeg" and len(data) < len(big) / 20
    again, ctype2 = music_media.shrink_cover(data, ctype, 160)
    assert again == data and ctype2 == "image/jpeg"            # 已经够小：原样
    junk = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    assert music_media.shrink_cover(junk, "image/png", 160) == (junk, "image/png")   # 认不出：原样


def _big_cover_png(side: int = 1200) -> bytes:
    import io
    import random

    from PIL import Image

    rnd = random.Random(7)
    im = Image.frombytes("RGB", (side, side), bytes(rnd.getrandbits(8) for _ in range(side * side * 3)))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


@pytest.mark.asyncio(loop_scope="session")
async def test_online_cover_is_downscaled_per_size_bucket(online_client, pool):
    """回归：网关给的封面是原图，列表 80px 的缩略图也整张原图往下传（线上量到单张 68KB–1.4MB）。"""
    import io

    from PIL import Image

    big = _big_cover_png()
    online_client.on.cover_png = big
    small = online_client.get("/api/music/cover/online:kuwo:268650423", params={"size": 80})
    assert small.status_code == 200 and small.headers["content-type"] == "image/jpeg"
    assert max(Image.open(io.BytesIO(small.content)).size) <= 160
    assert len(small.content) < len(big) / 20

    large = online_client.get("/api/music/cover/online:kuwo:268650423", params={"size": 600})
    assert large.status_code == 200 and max(Image.open(io.BytesIO(large.content)).size) == 600
    assert len(small.content) < len(large.content) < len(big)

    # 两档各自缓存：再要小图不再回网关，也不会拿到大图那一档
    before = len([c for c in online_client.on.calls if c[1] == "/cover"])
    again = online_client.get("/api/music/cover/online:kuwo:268650423", params={"size": 80})
    assert again.content == small.content
    assert len([c for c in online_client.on.calls if c[1] == "/cover"]) == before


@pytest.mark.asyncio(loop_scope="session")
async def test_online_prewarm_resolves_ticket_once(online_client, pool):
    """预取下一首：先取好播放票据，随后真正要流时不再现场解析；并发同曲 resolve 共享单飞且流带 X-Accel-Buffering: no。"""
    sid = "online:kuwo:268650423"
    assert online_client.get(f"/api/music/online/prewarm/{sid}").json() == {"ok": True}
    resolves = len([c for c in online_client.on.calls if c[1] == "/resolve"])
    assert resolves == 1
    st = online_client.get(f"/api/music/stream/{sid}", headers={"Range": "bytes=0-15"})
    assert st.status_code == 206
    assert st.headers.get("x-accel-buffering") == "no"
    assert len([c for c in online_client.on.calls if c[1] == "/resolve"]) == resolves
    assert online_client.get("/api/music/online/prewarm/local-song-1").json()["ok"] is False

    # 并发单飞校验：同一未缓存曲目同时发起两次 resolve_stream，仅向网关发 1 次 /resolve
    oc = music_online.OnlineClient("http://online.test", "", "secret-key", "demo_user", transport=httpx.MockTransport(online_client.on.handler))
    try:
        before_conc = len([c for c in online_client.on.calls if c[1] == "/resolve"])
        r1, r2 = await asyncio.gather(
            oc.resolve_stream("netease:99887766"),
            oc.resolve_stream("netease:99887766"),
        )
        assert r1["ticket"] == r2["ticket"]
        assert len([c for c in online_client.on.calls if c[1] == "/resolve"]) == before_conc + 1
    finally:
        await oc.aclose()

    # 音频流显式带 Accept-Encoding: identity；覆盖 gzip 200 去长、字节对齐 206 与违规 gzip 206 自动回退全量 200
    import gzip as _gzip
    seen_reqs: list[tuple[str, str]] = []
    raw_pcm = b"DECODED_AUDIO_PAYLOAD_1234567890"
    gz_pcm = _gzip.compress(raw_pcm)

    class _LazyGzSlice(httpx.AsyncByteStream):
        def __init__(self, chunk: bytes) -> None:
            self._chunk = chunk
            self.iterated = False
            self.closed = False

        async def __aiter__(self):
            self.iterated = True
            yield self._chunk

        async def aclose(self) -> None:
            self.closed = True

    lazy_206_streams: list[_LazyGzSlice] = []

    def gz_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/resolve":
            body_json = json.loads(req.content.decode("utf-8") or "{}")
            return httpx.Response(200, json={"ticket": body_json.get("ref", "tk-gz"), "expires": 9999999999})
        if req.url.path == "/stream":
            ae = req.headers.get("accept-encoding", "")
            rng = req.headers.get("range", "")
            seen_reqs.append((ae, rng))
            tk = req.url.params.get("ticket", "")
            if tk == "netease:206ok" and rng == "bytes=8-15":
                part = raw_pcm[8:16]
                return httpx.Response(
                    206,
                    content=part,
                    headers={
                        "Content-Type": "audio/mpeg",
                        "Content-Range": f"bytes 8-15/{len(raw_pcm)}",
                        "Content-Length": str(len(part)),
                        "Accept-Ranges": "bytes",
                    },
                )
            if tk == "netease:206gz" and rng:
                st_slice = _LazyGzSlice(gz_pcm[4:12])
                lazy_206_streams.append(st_slice)
                return httpx.Response(
                    206,
                    stream=st_slice,
                    headers={
                        "Content-Type": "audio/mpeg",
                        "Content-Encoding": "gzip",
                        "Content-Range": f"bytes 4-11/{len(gz_pcm)}",
                        "Content-Length": "8",
                    },
                )
            return httpx.Response(
                200,
                content=gz_pcm,
                headers={
                    "Content-Type": "audio/mpeg",
                    "Content-Encoding": "gzip",
                    "Content-Length": str(len(gz_pcm)),
                    "Accept-Ranges": "bytes",
                },
            )
        return httpx.Response(404)

    oc_gz = music_online.OnlineClient("http://online.test", "", "secret-key", "gz-user", transport=httpx.MockTransport(gz_handler))
    try:
        # 1) 带编码和长度的 200：剥离压缩前 Content-Length 与 Accept-Ranges，完整解码不截断
        sr = await oc_gz.stream_response("online:netease:777")
        assert seen_reqs[-1] == ("identity", "")
        hdr_keys = {k.lower() for k in sr.headers.keys()}
        assert "content-length" not in hdr_keys and "accept-ranges" not in hdr_keys
        assert b"".join([c async for c in sr.body_iterator]) == raw_pcm

        # 2) 字节对齐的 206：遵守 identity 时保留 206、Content-Range 与 Content-Length
        sr_206 = await oc_gz.stream_response("online:netease:206ok", "bytes=8-15")
        assert seen_reqs[-1] == ("identity", "bytes=8-15")
        assert sr_206.status_code == 206
        assert sr_206.headers.get("content-range") == f"bytes 8-15/{len(raw_pcm)}"
        assert sr_206.headers.get("content-length") == "8"
        assert b"".join([c async for c in sr_206.body_iterator]) == raw_pcm[8:16]

        # 3) 上游违规对 Range 返回 gzip 206 切片：第一次响应未读即关闭，第二次不带 Range 重拉全量 200
        sr_fb = await oc_gz.stream_response("online:netease:206gz", "bytes=4-11")
        assert len(lazy_206_streams) == 1
        assert lazy_206_streams[0].iterated is False and lazy_206_streams[0].closed is True
        assert seen_reqs[-2:] == [("identity", "bytes=4-11"), ("identity", "")]
        assert sr_fb.status_code == 200
        fb_keys = {k.lower() for k in sr_fb.headers.keys()}
        assert "content-length" not in fb_keys and "content-range" not in fb_keys
        assert b"".join([c async for c in sr_fb.body_iterator]) == raw_pcm
    finally:
        await oc_gz.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_workbench_and_owner_gate(online_client, pool):
    jobs = online_client.get("/api/music/ingest/jobs").json()
    assert jobs["available"] is True and jobs["jobs"][0]["status"] == "needs_metadata" and jobs["jobs"][0]["sourceMutated"] is True

    yt = online_client.get("/api/music/ingest/youtube-plan", params={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}).json()
    assert yt["ok"] is True and yt["plan"]["id"] == "dQw4w9WgXcQ"

    # 本地曲库已有同名同歌手时，默认拦截提示；传 force=True 放行提交
    dup = online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:kuwo:268650423", "title": "アイドル", "artist": "YOASOBI"}, headers=online_client.h).json()
    assert dup["ok"] is False and dup["duplicate"] is True
    ok = online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:kuwo:268650423", "title": "アイドル", "artist": "YOASOBI", "force": True}, headers=online_client.h).json()
    assert ok["ok"] is True and ok["queued"] == 1

    # 控制与修订重试（含 reset_source 透传）
    assert online_client.post("/api/music/ingest/control", json={"job_id": "b1:k1", "action": "pause"}, headers=online_client.h).json()["ok"] is True
    assert online_client.post("/api/music/ingest/retry", json={"job_id": "b1:k1", "reset_source": True, "metadata": {"title": "群青", "artist": "YOASOBI", "album": "THE BOOK 2"}}, headers=online_client.h).json()["ok"] is True
    retry_call = [c for c in online_client.on.calls if c[1] == "/workflow-retry"][-1][2]
    assert retry_call["reset_source"] is True and retry_call["metadata"]["album"] == "THE BOOK 2"

    # 权限门禁：普通 API Key 不能调用本人专属的入库写操作
    async with pool.acquire() as c:
        key = await create_key(c, "helper", ["read", "write"], "test")
    assert online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:kuwo:268650423"}, headers={"Authorization": f"Bearer {key}"}).status_code == 403


@pytest.mark.asyncio(loop_scope="session")
async def test_online_song_into_playlist_waits_for_ingest_then_lands(online_client, pool):
    """网上搜到的歌直接「加入歌单」：库里已有的直接给曲库编号；没有的送去入库并记下要去哪张歌单，入完打开歌单时就在里面了。"""
    assert online_client.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers=online_client.h).status_code == 200
    made = online_client.post("/api/music/playlists", json={"name": "等入库"}, headers=online_client.h)
    assert made.status_code == 200, made.text
    pid = made.json()["playlist"]["id"]

    # 曲库里已有同名同歌手：不入库，交回曲库编号（页面拿它直接加）
    dup = online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:kuwo:268650423", "title": "アイドル", "artist": "YOASOBI",
                                                               "playlist_id": pid}, headers=online_client.h).json()
    assert dup["duplicate"] is True and dup["libraryId"] == "lib-dup-1"

    # 曲库里没有：送去入库，记下这首入完要进这张歌单
    sent = online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:netease:1901371647", "title": "孤勇者", "artist": "陈奕迅",
                                                                "playlist_id": pid}, headers=online_client.h).json()
    assert sent["ok"] is True and sent["wait"]
    submitted = [c for c in online_client.on.calls if c[1] == "/workflow-submit"][-1][2]
    assert submitted["ref"] == "netease:1901371647" and "playlist_id" not in submitted     # 歌单是箱庭自己记的，不交给入库服务

    # 还在入库：歌单里没有它，waiting 里列着
    got = online_client.get(f"/api/music/playlist/{pid}").json()
    assert [w["title"] for w in got["waiting"]] == ["孤勇者"] and got["waiting"][0]["status"] == "waiting"
    assert got["songs"] == []

    # 要核对标签：还在等，写清卡在哪
    online_client.on.jobs = [{"jobId": "b9:k9", "batch": "b9", "key": "k9", "ref": "netease:1901371647", "title": "孤勇者", "artist": "陈奕迅",
                              "status": "needs_metadata", "libraryId": ""}]
    got = online_client.get(f"/api/music/playlist/{pid}").json()
    assert got["waiting"][0]["status"] == "waiting" and "核对标签" in got["waiting"][0]["message"]

    # 入完了：打开歌单时加进去，waiting 里不再有
    online_client.on.jobs = [{"jobId": "b9:k9", "batch": "b9", "key": "k9", "ref": "netease:1901371647", "title": "孤勇者", "artist": "陈奕迅",
                              "status": "complete", "libraryId": "so-landed"}]
    got = online_client.get(f"/api/music/playlist/{pid}").json()
    assert got["waiting"] == [] and [s["id"] for s in got["songs"]] == ["so-landed"]
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT status, library_id FROM music_playlist_waits WHERE playlist_id=$1", pid)
    assert (row["status"], row["library_id"]) == ("added", "so-landed")

    # 入库失败：列成没入成、带原因；点「不加了」就不再列
    online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:qq:004TUd9V1uFckA", "title": "夜に駆ける", "artist": "YOASOBI",
                                                         "playlist_id": pid}, headers=online_client.h)
    online_client.on.jobs = [{"jobId": "b8:k8", "batch": "b8", "key": "k8", "ref": "qq:004TUd9V1uFckA", "title": "夜に駆ける", "artist": "YOASOBI",
                              "status": "failed", "error": "音源都下不到", "libraryId": ""}]
    got = online_client.get(f"/api/music/playlist/{pid}").json()
    failed = got["waiting"][0]
    assert failed["status"] == "failed" and failed["message"] == "音源都下不到"
    assert online_client.post(f"/api/music/playlist/{pid}/waits/{failed['id']}/cancel", headers=online_client.h).json()["ok"] is True
    assert online_client.get(f"/api/music/playlist/{pid}").json()["waiting"] == []

    # 入库服务连不上：打开歌单照常，不报错
    online_client.post("/api/music/ingest/submit", json={"kind": "track", "ref": "online:kugou:E8FF", "title": "群青", "artist": "YOASOBI2",
                                                         "playlist_id": pid}, headers=online_client.h)
    online_client.on.jobs = None   # 让 /workflow-jobs 回 500
    got = online_client.get(f"/api/music/playlist/{pid}")
    assert got.status_code == 200 and [w["title"] for w in got.json()["waiting"]] == ["群青"]

    # 删了歌单：还在等的不再往里加
    assert online_client.delete(f"/api/music/playlist/{pid}", headers=online_client.h).json()["ok"] is True
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_playlist_waits WHERE playlist_id=$1 AND status='waiting'", pid) == 0


@pytest.mark.asyncio
async def test_starred_songs_not_capped_at_100():
    many = [{"id": f"s-{i}", "title": f"Song {i}", "artist": "Artist", "album": "Album", "albumId": "al-1", "duration": 200, "starred": "2026-11-17T00:00:00Z"} for i in range(250)]

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        calls.append(method)
        if method == "getStarred2":
            return httpx.Response(200, json={"subsonic-response": {"status": "ok", "starred2": {"song": many, "album": []}}})
        if method == "getPlaylists":
            return httpx.Response(200, json={"subsonic-response": {"status": "ok", "playlists": {"playlist": []}}})
        if method == "getAlbumList2":
            return httpx.Response(200, json={"subsonic-response": {"status": "ok", "albumList2": {"album": []}}})
        return httpx.Response(200, json={"subsonic-response": {"status": "ok"}})

    conf = music.Conf(url="http://music.test", user="alice", password="pw")
    async with music.Client(conf, transport=httpx.MockTransport(handler)) as mc:
        await mc.home(library=True)
        assert sorted(calls) == ["getAlbumList2"] * 3 + ["getPlaylists"]
        home = await mc.home()
        starred = await mc.starred_songs()
    assert len(home["starred_songs"]) == 250
    assert len(starred) == 250


@pytest.mark.asyncio(loop_scope="session")
async def test_ytmusic_account_sync_browse_and_logout(online_client):
    """YouTube Music：没有扫码，只有「同步登录信息 / 断开」；登录后能取「为你混合」和按歌起电台。"""
    gw = online_client.on
    gw.ytm_logged_in = False
    gw.ytm_browser_has_login = False
    try:
        st = online_client.get("/api/music/online/status").json()
        assert st["accounts"]["ytmusic"]["loggedIn"] is False

        # 没登录：个人内容提示去连接，而不是报错或提示网易云
        need = online_client.get("/api/music/online/browse", params={"kind": "ytm-mix"}).json()
        assert need["requiresLogin"] == "ytmusic" and need["tracks"] == []

        # 登录浏览器里还没登录：同步被拒，不算连接成功
        early = online_client.post("/api/music/online/login", json={"provider": "ytmusic", "op": "sync"}, headers=online_client.h)
        assert early.status_code >= 400
        # 扫码那一套操作对 YouTube Music 不适用
        assert online_client.post("/api/music/online/login", json={"provider": "ytmusic", "op": "start"}, headers=online_client.h).status_code == 400

        gw.ytm_browser_has_login = True
        ok = online_client.post("/api/music/online/login", json={"provider": "ytmusic", "op": "sync"}, headers=online_client.h).json()
        assert ok["loggedIn"] is True and ok["nickname"] == "yt-listener"
        assert online_client.get("/api/music/online/home").json()["accounts"]["ytmusic"]["loggedIn"] is True

        mix = online_client.get("/api/music/online/browse", params={"kind": "ytm-mix"}).json()
        assert [(t["id"], t["title"], t["artist"], t["provider"], t["duration"]) for t in mix["tracks"]][:1] == [("online:youtube:PXkHAlskFAM", "晴る", "ヨルシカ", "youtube", 273.0)]
        # 回归：点过赞的歌刷新后红心是空的。网关标了 liked 的要带 starred，没标的不带
        assert [t.get("starred") for t in mix["tracks"]] == [True, None]
        radio = online_client.get("/api/music/online/browse", params={"kind": "ytm-radio", "id": "PXkHAlskFAM"}).json()
        assert radio["tracks"] and ("GET", "/ytm", {"kind": "radio", "id": "PXkHAlskFAM"}) in gw.calls

        # 推荐用 YouTube Music 的首页栏；栏里的歌单、专辑卡片点进去走同一个网关；曲库的歌按「歌名 歌手」起电台
        home = online_client.get("/api/music/online/browse", params={"kind": "ytm-home"}).json()
        assert [(s["title"], len(s["tracks"]), [c["id"] for c in s["items"]]) for s in home["sections"]] == [
            ("曲のミックス", 1, []), ("花譜", 0, ["ytm:PLabc123", "ytm:MPREb_abc"])]
        album = online_client.get("/api/music/online/browse", params={"kind": "album", "provider": "youtube", "id": "ytm:MPREb_abc"}).json()
        assert album["tracks"][0]["title"] == "過去を喰らう" and ("GET", "/ytm", {"kind": "album", "id": "ytm:MPREb_abc"}) in gw.calls
        online_client.get("/api/music/online/browse", params={"kind": "playlist", "id": "ytm:PLabc123"})
        assert ("GET", "/ytm", {"kind": "playlist", "id": "ytm:PLabc123"}) in gw.calls
        by_name = online_client.get("/api/music/online/browse", params={"kind": "ytm-radio", "q": "晴る  ヨルシカ"}).json()
        assert by_name["tracks"] and ("GET", "/ytm", {"kind": "radio", "q": "晴る ヨルシカ"}) in gw.calls

        # 回归（2026-11-17）：YouTube Music 来源的歌点红心一律报「没改成」；现在红心就是在 YouTube Music 点赞
        liked = online_client.post("/api/music/star/online:youtube:PXkHAlskFAM", json={"on": True}, headers=online_client.h)
        assert liked.status_code == 200 and liked.json() == {"ok": True, "starred": True, "ingest": {"state": "submitted"}}
        assert ("POST", "/ytm-like", {"id": "PXkHAlskFAM", "liked": True}) in gw.calls
        assert gw.calls[-1][:2] == ("POST", "/workflow-submit") and gw.calls[-1][2]["ref"] == "youtube:PXkHAlskFAM"      # 点了红心顺手送去入库
        assert online_client.post("/api/music/star/online:youtube:PXkHAlskFAM", json={"on": False}, headers=online_client.h).json()["starred"] is False

        # 听过的歌回写到账号的 YouTube Music 收听记录（后台做）：YTM 来源直接记；别的音源不知道歌名就不去找
        import time
        from hakoniwa import music_feedback

        def _wait_bg(timeout: float = 3.0) -> None:
            deadline = time.monotonic() + timeout
            while music_feedback._TASKS and time.monotonic() < deadline:
                time.sleep(0.02)

        before = len(gw.calls)
        assert online_client.post("/api/music/scrobble/online:youtube:PXkHAlskFAM", headers=online_client.h).json() == {"ok": True}
        _wait_bg()
        assert gw.calls[before:] == [("POST", "/ytm-history", {"id": "PXkHAlskFAM"})]
        assert online_client.post("/api/music/scrobble/online:kuwo:268650423", headers=online_client.h).json() == {"ok": True}
        _wait_bg()
        assert len(gw.calls) == before + 1

        out = online_client.post("/api/music/online/login", json={"provider": "ytmusic", "op": "logout"}, headers=online_client.h).json()
        assert out["loggedIn"] is False
        logged_out = online_client.post("/api/music/star/online:youtube:PXkHAlskFAM", json={"on": True}, headers=online_client.h)
        assert logged_out.status_code == 409 and "连接 YouTube Music" in logged_out.json()["detail"]
        assert online_client.get("/api/music/online/status").json()["accounts"]["ytmusic"]["loggedIn"] is False
    finally:
        gw.ytm_logged_in = False
        gw.ytm_browser_has_login = False


@pytest.mark.asyncio(loop_scope="session")
async def test_library_song_star_syncs_to_ytm_in_background(online_client, pool):
    """2026-12-02：曲库单曲点红心和取消红心时顺手同步到 YouTube Music 点赞/撤回，不阻塞本地点红心；歌手收藏不同步。"""
    import time
    from hakoniwa import music_feedback

    def _wait_bg(timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while music_feedback._TASKS and time.monotonic() < deadline:
            time.sleep(0.02)

    assert online_client.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers=online_client.h).status_code == 200
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_platform_map(library_id, provider, ref, title, artist)
               VALUES ('so1', 'youtube', 'PXkHAlskFAM', '青春コンプレックス', '結束バンド')
               ON CONFLICT (library_id, provider) DO UPDATE SET ref=EXCLUDED.ref, checked_at=now()"""
        )
    gw = online_client.on
    gw.ytm_logged_in = True
    try:
        before = len(gw.calls)
        r_on = online_client.post("/api/music/star/so1", json={"on": True}, headers=online_client.h)
        assert r_on.status_code == 200 and r_on.json() == {"ok": True, "starred": True}
        _wait_bg()
        assert ("POST", "/ytm-like", {"id": "PXkHAlskFAM", "liked": True}) in gw.calls[before:]

        before_off = len(gw.calls)
        r_off = online_client.post("/api/music/star/so1", json={"on": False}, headers=online_client.h)
        assert r_off.status_code == 200 and r_off.json() == {"ok": True, "starred": False}
        _wait_bg()
        assert ("POST", "/ytm-like", {"id": "PXkHAlskFAM", "liked": False}) in gw.calls[before_off:]

        before_art = len(gw.calls)
        r_art = online_client.post("/api/music/star/ar1", json={"on": True, "kind": "artist"}, headers=online_client.h)
        assert r_art.status_code == 200 and r_art.json()["starred"] is True
        _wait_bg()
        assert not [c for c in gw.calls[before_art:] if c[1] == "/ytm-like"]
    finally:
        gw.ytm_logged_in = False


def test_normalize_track_and_prefer_library_keep_online_album_and_cover():
    """在线曲目的 album-id 映射为 onlineAlbumId，且与本地曲库合并后保留 onlineAlbumId / onlineCover 供前端跳专辑与封面兜底。"""
    norm = music_online.normalize_track({
        "id": "online:qq:002vkZ042y99zP",
        "provider": "qq",
        "title": "Thank you, FRIENDS!!",
        "artist": "Aqours",
        "album": "Thank you, FRIENDS!!",
        "album-id": "001abcXYZ",
        "imageId": "online:qq:002vkZ042y99zP",
        "durationMs": 383000,
    })
    assert norm["onlineAlbumId"] == "001abcXYZ"
    assert norm["coverArt"] == "online:qq:002vkZ042y99zP"

    idx = music_match.Index([
        {"id": "lib-1", "title": "Thank you, FRIENDS!!", "artist": "Aqours", "album": "Thank you, FRIENDS!!", "duration": 383}
    ])
    merged = music_match.prefer_library([norm], idx)
    assert len(merged) == 1
    assert merged[0]["id"] == "lib-1"
    assert merged[0]["onlineAlbumId"] == "001abcXYZ"
    assert merged[0]["onlineCover"] == "online:qq:002vkZ042y99zP"


def test_youtube_video_without_album_keeps_album_empty_and_album_ids_pass_through() -> None:
    """没进专辑的 YouTube 视频不拿歌名冒充专辑；有专辑的带上专辑号，播放条点专辑名能打开专辑页。"""
    video = music_online.normalize_track({"id": "online:youtube:YYQMvQwl6yg", "provider": "youtube", "title": "モニタリング / 鹿乃 cover",
                                          "artist": "鹿乃", "album": "", "durationMs": 182000})
    assert video["album"] == "" and "onlineAlbumId" not in video
    song = music_online.normalize_track({"id": "online:youtube:PXkHAlskFAM", "provider": "youtube", "title": "晴る", "artist": "ヨルシカ",
                                         "album": "晴る", "sourceAlbumId": "ytm:MPREb_abc", "durationMs": 273000})
    assert song["album"] == "晴る" and song["onlineAlbumId"] == "ytm:MPREb_abc"


@pytest.mark.asyncio
async def test_online_stream_zeroes_youtube_dash_fmp4_durations_across_ranges():
    """YouTube DASH fMP4 在流式透传时原地清零 moov 虚高时长；0-1 探针不污染缓存，冷启动从 offset 2 请求也能准确返回 206。"""
    import re
    from test_music_remux import make_dash_fmp4
    from hakoniwa import music_remux as mr

    fmp4 = make_dash_fmp4(version=0, dur=10_142_758)
    expected_spans = mr.fmp4_zero_duration_ranges(fmp4)
    assert len(expected_spans) == 4
    expected_patched = mr.apply_zero_ranges(fmp4, 0, expected_spans)
    seen_ranges: list[tuple[str, str | None]] = []

    class _ChunkedStream(httpx.AsyncByteStream):
        def __init__(self, payload: bytes, step: int = 37) -> None:
            self._payload = payload
            self._step = step

        async def __aiter__(self):
            for i in range(0, len(self._payload), self._step):
                yield self._payload[i:i + self._step]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/resolve":
            body = json.loads(req.content.decode("utf-8"))
            ref = body["ref"]
            return httpx.Response(200, json={"ticket": f"tk-{ref}", "expires": 9999999999})
        if req.url.path == "/stream":
            tk = req.url.params.get("ticket", "")
            rng = req.headers.get("range")
            seen_ranges.append((tk, rng))
            payload = fmp4 if tk != "tk-youtube:mp3" else (b"ID3" + b"\xff" * 400)
            ctype = "audio/mp4" if tk != "tk-youtube:mp3" else "application/octet-stream"
            total = len(payload)
            if rng:
                m = re.fullmatch(r"bytes=(\d+)-(\d*)", rng)
                lo = int(m.group(1))
                hi = min(int(m.group(2)) if m.group(2) else total - 1, total - 1)
                part = payload[lo:hi + 1]
                return httpx.Response(
                    206,
                    stream=_ChunkedStream(part),
                    headers={
                        "content-type": ctype,
                        "content-range": f"bytes {lo}-{hi}/{total}",
                        "content-length": str(len(part)),
                        "accept-ranges": "bytes",
                    },
                )
            return httpx.Response(
                200,
                stream=_ChunkedStream(payload),
                headers={"content-type": ctype, "content-length": str(total), "accept-ranges": "bytes"},
            )
        return httpx.Response(404)

    music_online._TICKETS.clear()
    music_online._RESOLVED.clear()
    music_online._FMP4_PATCHES.clear()
    oc = music_online.OnlineClient("http://online.test", "", "secret", "alice", transport=httpx.MockTransport(handler))
    try:
        # 1) 200 OK full stream
        r200 = await oc.stream_response("online:youtube:full200", None)
        assert r200.status_code == 200
        body200 = b"".join([c async for c in r200.body_iterator])
        assert body200 == expected_patched and len(body200) == len(fmp4)

        # 2) Range: bytes=0-1 short probe must NOT poison cache, then bytes=0-<end> patches
        r_probe = await oc.stream_response("online:youtube:probe01", "bytes=0-1")
        assert r_probe.status_code == 206
        probe_bytes = b"".join([c async for c in r_probe.body_iterator])
        assert probe_bytes == fmp4[:2]
        assert "tk-youtube:probe01" not in music_online._FMP4_PATCHES

        r_main = await oc.stream_response("online:youtube:probe01", f"bytes=0-{len(fmp4) - 1}")
        assert r_main.status_code == 206
        main_bytes = b"".join([c async for c in r_main.body_iterator])
        assert main_bytes == expected_patched
        assert music_online._FMP4_PATCHES["tk-youtube:probe01"] == expected_spans

        # 3) Hot mid-file range after moov passes untouched; range overlapping moov patches
        r_mid = await oc.stream_response("online:youtube:probe01", f"bytes=100-{len(fmp4) - 1}")
        assert b"".join([c async for c in r_mid.body_iterator]) == expected_patched[100:]
        tail_lo = expected_spans[-1][0] + expected_spans[-1][1] + 5
        r_tail = await oc.stream_response("online:youtube:probe01", f"bytes={tail_lo}-{len(fmp4) - 1}")
        assert b"".join([c async for c in r_tail.body_iterator]) == expected_patched[tail_lo:]

        # 4) Cold Range: bytes=2-<end> internally reads from 0, caches patches, and returns exact 206 slice
        r_cold = await oc.stream_response("online:youtube:cold2", f"bytes=2-{len(fmp4) - 1}")
        assert r_cold.status_code == 206
        assert r_cold.headers["content-range"] == f"bytes 2-{len(fmp4) - 1}/{len(fmp4)}"
        assert r_cold.headers["content-length"] == str(len(fmp4) - 2)
        cold_bytes = b"".join([c async for c in r_cold.body_iterator])
        assert cold_bytes == expected_patched[2:]
        assert music_online._FMP4_PATCHES["tk-youtube:cold2"] == expected_spans

        # 5) Non-fMP4 stream under application/octet-stream passes through untouched
        r_mp3 = await oc.stream_response("online:youtube:mp3", None)
        assert b"".join([c async for c in r_mp3.body_iterator]) == (b"ID3" + b"\xff" * 400)
        assert music_online._FMP4_PATCHES["tk-youtube:mp3"] == ()
    finally:
        await oc.aclose()


@pytest.mark.asyncio
async def test_online_home_and_browse_forward_refresh_and_include_netease_fm():
    """在线发现支持 refresh=1 透传穿缓存，且 home() 并行拉取网易云私人漫游 fm 保证随时有新歌。"""
    seen: list[tuple[str, dict[str, str]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        params = dict(req.url.params)
        seen.append((req.url.path, params))
        if req.url.path == "/providers":
            return httpx.Response(200, json={"providers": [{"id": "netease", "label": "网易云音乐"}, {"id": "youtube", "label": "YouTube Music"}]})
        if req.url.path == "/cloud-account":
            return httpx.Response(200, json={"loggedIn": True, "nickname": "nagarekumo"})
        if req.url.path == "/qq-account":
            return httpx.Response(200, json={"loggedIn": False})
        if req.url.path == "/ytm-account":
            return httpx.Response(200, json={"loggedIn": True, "nickname": "aris"})
        if req.url.path == "/cloud":
            kind = params.get("kind")
            if kind == "fm":
                return httpx.Response(200, json={"tracks": [{"id": "online:netease:9001", "provider": "netease", "title": "FM新推", "artist": "鎖那", "durationMs": 210000}]})
            if kind == "daily":
                return httpx.Response(200, json={"tracks": [{"id": "online:netease:9002", "provider": "netease", "title": "日推曲", "artist": "花譜", "durationMs": 200000}], "items": [{"id": "7001", "type": "playlist", "title": "私人雷达"}]})
            return httpx.Response(200, json={"tracks": [], "items": []})
        if req.url.path == "/ytm":
            return httpx.Response(200, json={"sections": [{"title": "毎日のおすすめ", "tracks": [{"id": "online:youtube:vid12345678", "provider": "youtube", "title": "夜と青", "artist": "supercell", "durationMs": 240000}]}]})
        return httpx.Response(404)

    async with music_online.OnlineClient("http://online.test", "", "secret", "alice", transport=httpx.MockTransport(handler)) as oc:
        home = await oc.home(refresh=True)
        assert [t["title"] for t in home["fm"]["tracks"]] == ["FM新推"]
        assert [c["title"] for c in home["daily"]["items"]] == ["私人雷达"]
        cloud_calls = [p for path, p in seen if path == "/cloud"]
        assert any(p.get("kind") == "daily" and p.get("refresh") == "1" for p in cloud_calls)
        assert any(p.get("kind") == "fm" and p.get("batches") == "2" for p in cloud_calls)

        ytm = await oc.browse("ytm-home", {"refresh": "1"})
        assert ytm["sections"][0]["title"] == "毎日のおすすめ"
        assert ("/ytm", {"kind": "home", "id": "", "refresh": "1"}) in seen


@pytest.mark.asyncio
async def test_online_client_retries_once_on_stale_keepalive(monkeypatch):
    """Mac mini 网关 30s 空闲断连后，共享连接池遇 RemoteProtocolError 应自动重置并重试一次。"""
    calls: list[str] = []

    class FlakyClient:
        is_closed = False

        async def request(self, method, path, **kw):
            calls.append(f"flaky:{method}:{path}")
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    class FreshClient:
        is_closed = False

        async def request(self, method, path, **kw):
            calls.append(f"fresh:{method}:{path}")
            return httpx.Response(200, json={"ticket": "tk-1", "expires": 9999999999.0})

    def fake_shared(url, proxy, key, user_hash, *, stream=False, reset=False):
        return FreshClient() if reset else FlakyClient()

    monkeypatch.setattr(music_online, "_shared_online_http", fake_shared)
    oc = music_online.OnlineClient("http://127.0.0.1:18383", "", "secret", "alice")
    res = await oc._call("POST", "/resolve", json={"ref": "youtube:abc", "refresh": False})
    assert res["ticket"] == "tk-1"
    assert calls == ["flaky:POST:/resolve", "fresh:POST:/resolve"]


