"""音乐库「音栖」（2026-11-08）：桌面形态的内置音乐应用接 Navidrome（经 navidrome-cloud-gateway）。
密码只存服务端（加密），浏览器只拿到列表、封面和 115 直链跳转。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import urllib.parse as U
from datetime import datetime, timedelta, timezone

import jwt as pyjwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import httpx
import pytest
import pytest_asyncio
from starlette.testclient import TestClient

from pydantic import SecretStr

from hakoniwa import music, music_media, nenrin, server
from hakoniwa.auth import create_key

from fakes import FakeNenrin

pytestmark = pytest.mark.filterwarnings("ignore:The HMAC key is")   # Navidrome 自己的密钥就是 22 字节

PASSWORD = "nd-test-pass"
JWT_SECRET = b"nd-own-jwt-secret-22by"     # Navidrome 自己生成的签名密钥（真的也是 22 字节）


class FakeGateway:
    """按 Subsonic 协议回话；token 不对回 40。stream 像网关一样 302 到和 UA 绑定的 115 直链。"""

    LIBRARY_TOTAL = 250

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.files: dict[str, bytes] = {}   # 放在「115」上的原文件（编号 → 内容）；有的歌 getSong 报成 opus
        self.sizes: dict[str, int] = {}      # 曲库记的大小和实际文件不一样的（模拟下短了）
        # 歌单会记住（2026-11-12：新建、改名、删除、加歌、移出要能在测试里走通）。「虹夏带来的」保持原样不记，带歌的测试按「每次都新建」写的。
        self.playlists: dict[str, dict] = {"pl1": {"name": "夜里听", "entries": ["so1"]}}
        self._made = 0
        self.stuck_song_offset = False   # 真库有过的毛病：search3 不理 offset，每次都交回同一页

    def _library_song(self, i: int, song: dict, song2: dict) -> dict:
        if i == 0:
            return song | {"created": "2020-01-01T00:00:00Z", "playCount": 10}
        if i == 1:
            return song2 | {"created": "2021-03-01T00:00:00Z", "playCount": 3}
        if i == 50:
            return song | {"id": "so-hot", "title": "常听的一首", "track": 51, "created": "2019-01-01T00:00:00Z", "playCount": 900}
        if i == 180:
            return song | {"id": "so-new", "title": "新来的一首", "track": 181, "created": "2026-11-01T00:00:00Z", "playCount": 1}
        return song | {"id": f"so{i + 1}", "title": f"曲目{i + 1}", "track": (i % 12) + 1,
                       "created": f"2022-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}T00:00:00Z", "playCount": i % 9}

    @staticmethod
    def authed(q: dict) -> bool:
        if q.get("jwt"):   # 像 Navidrome 一样：验签，sub 要等于用户名
            try:
                claims = pyjwt.decode(q["jwt"], JWT_SECRET, algorithms=["HS256"])
            except pyjwt.PyJWTError:
                return False
            return claims.get("sub") == q.get("u") == "demo_user" and claims.get("iss") == "ND" and claims.get("uid") == "uid-demo_user"
        return q.get("u") == "demo_user" and q.get("t") == hashlib.md5((PASSWORD + q.get("s", "")).encode()).hexdigest()

    def ok(self, **body):
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", "version": "1.16.1", "type": "navidrome", "serverVersion": "0.63.2", **body}})

    def handler(self, req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if req.url.host.endswith("115cdn.net"):        # 115 直链本身：服务端给 Safari 内核换封装时会自己去下
            sid = method.split(".")[0]
            self.calls.append(("cdn", {"id": sid, "_ua": req.headers.get("user-agent", "")}))
            if sid in self.files:
                return httpx.Response(200, content=self.files[sid], headers={"content-type": "application/octet-stream"})
            return httpx.Response(404)
        if req.url.path == "/auth/login" and req.method == "POST":
            body = json.loads(req.content.decode() or "{}")
            if body.get("username") == "demo_user" and body.get("password") == PASSWORD:
                now = int(datetime.now(tz=timezone.utc).timestamp())
                token = pyjwt.encode({"iss": "ND", "sub": "demo_user", "uid": "uid-demo_user", "iat": now, "exp": now + 900}, JWT_SECRET, algorithm="HS256")
                return httpx.Response(200, json={"token": token, "id": "uid-demo_user", "username": "demo_user"})
            return httpx.Response(401, json={"error": "unauthorized"})
        parts = req.url.path.strip("/").split("/")
        if len(parts) == 5 and parts[:2] == ["api", "playlist"] and parts[3] == "tracks":
            _, _, pid, _, pos_text = parts
            auth = req.headers.get("x-nd-authorization", "")
            token = auth.removeprefix("Bearer ")
            try:
                claims = pyjwt.decode(token, JWT_SECRET, algorithms=["HS256"])
                native_ok = claims.get("sub") == "demo_user" and claims.get("iss") == "ND" and claims.get("uid") == "uid-demo_user"
            except pyjwt.PyJWTError:
                native_ok = False
            if not native_ok:
                return httpx.Response(401, json={"error": "Not authenticated"})
            if req.method == "PUT" and pid in self.playlists:
                try:
                    pos = int(pos_text)
                    insert_before = int(str(json.loads(req.content.decode() or "{}").get("insert_before") or ""))
                    entries = self.playlists[pid]["entries"]
                    if not (1 <= pos <= len(entries)) or not (1 <= insert_before <= len(entries)):
                        raise ValueError
                    item = entries.pop(pos - 1)
                    entries.insert(insert_before - 1, item)
                except (ValueError, TypeError, IndexError):
                    return httpx.Response(400, json={"error": "invalid reorder"})
                self.calls.append(("nativePlaylistMove", {"playlistId": pid, "from": pos, "insert_before": insert_before}))
                return httpx.Response(200, json={"id": str(pos)})
            return httpx.Response(404)
        self.calls.append((method, q | {"_ua": req.headers.get("user-agent", "")}))
        if not self.authed(q):
            return httpx.Response(200, json={"subsonic-response": {"status": "failed", "error": {"code": 40, "message": "Wrong username or password"}}})
        album = {"id": "al1", "name": "結束バンド", "artist": "結束バンド", "artistId": "ar1", "year": 2022, "songCount": 2, "duration": 480, "coverArt": "al-al1"}
        song = {"id": "so1", "title": "青春コンプレックス", "artist": "結束バンド", "artistId": "ar1", "album": "結束バンド", "albumId": "al1",
                "duration": 204, "track": 1, "coverArt": "al-al1", "suffix": "flac", "bitRate": 1000, "path": "/secret/should/not/leak.flac"}
        if method == "ping":
            return self.ok()
        song2 = song | {"id": "so2", "title": "ギターと孤独と蒼い惑星", "track": 2}
        if method == "getAlbumList2":
            return self.ok(albumList2={"album": [album] if int(q.get("offset") or 0) == 0 else []})
        if method == "getArtists":
            return self.ok(artists={"index": [{"name": "K", "artist": [{"id": "ar1", "name": "結束バンド", "albumCount": 1}]}]})
        if method == "getPlaylists":
            return self.ok(playlists={"playlist": [{"id": pid, "name": p["name"], "songCount": len(p["entries"]), "duration": 204 * len(p["entries"]), "coverArt": f"pl-{pid}"}
                                                   for pid, p in self.playlists.items()]})
        if method == "deletePlaylist":
            return self.ok() if self.playlists.pop(q.get("id"), None) else httpx.Response(200, json={"subsonic-response": {"status": "failed", "error": {"code": 70, "message": "not found"}}})
        if method == "getScanStatus":
            return self.ok(scanStatus={"scanning": False, "count": self.LIBRARY_TOTAL})
        if method == "search3" and not q.get("query"):                  # 查询词留空 = 全部歌曲（parse_qsl 会把空值丢掉）
            off = 0 if self.stuck_song_offset else int(q.get("songOffset") or 0)
            n = int(q.get("songCount") or 20)
            if self.stuck_song_offset:
                n = min(n, 100)
            if n <= 0 or off >= self.LIBRARY_TOTAL:
                batch = []
            else:
                batch = [self._library_song(i, song, song2) for i in range(off, min(self.LIBRARY_TOTAL, off + n))]
            return self.ok(searchResult3={"song": batch})
        if method == "getStarred2":
            return self.ok(starred2={"song": [song | {"starred": "2026-11-08T00:00:00Z"}], "album": []})
        if method == "search3":
            return self.ok(searchResult3={"artist": [{"id": "ar1", "name": "結束バンド", "albumCount": 1}], "album": [album], "song": [song]})
        if method == "createPlaylist" and q.get("name") != "虹夏带来的":
            self._made += 1
            pid = f"pl-new{self._made}"
            self.playlists[pid] = {"name": q.get("name", ""), "entries": [q["songId"]] if q.get("songId") else []}
            return self.ok(playlist={"id": pid, "name": q.get("name", "")})
        if method == "updatePlaylist" and q.get("playlistId") in self.playlists:
            p = self.playlists[q["playlistId"]]
            if q.get("name"):
                p["name"] = q["name"]
            if q.get("songIdToAdd"):
                p["entries"].append(q["songIdToAdd"])
            if q.get("songIndexToRemove") is not None:
                p["entries"].pop(int(q["songIndexToRemove"]))
            return self.ok()
        if method in ("createPlaylist", "updatePlaylist"):
            return self.ok(playlist={"id": "pl-brought", "name": q.get("name", "")})
        if method == "getSong":
            ogg = {"suffix": "opus", "size": self.sizes.get(q["id"], len(self.files[q["id"]]))} if q["id"] in self.files else {}
            return self.ok(song=song | {"id": q["id"], "year": 2022, "genre": "Rock", "playCount": 40 if q["id"] == "old" else 0} | ogg)
        if method == "getRandomSongs":
            if q.get("seed"):
                seed = int(q["seed"])
                n = max(1, min(12, int(q.get("size") or 8)))
                return self.ok(randomSongs={"song": [song | {"id": f"sh{seed}-{i}", "title": f"洗牌{seed}-{i}", "artist": "别的歌手", "playCount": 0} for i in range(n)]})
            return self.ok(randomSongs={"song": [song | {"id": f"rnd{i}", "title": f"随机{i}", "artist": "别的歌手", "playCount": i % 2} for i in range(8)]})
        if method == "getAlbum":
            return self.ok(album=album | {"song": [song, song | {"id": "so2", "title": "ギターと孤独と蒼い惑星", "track": 2}]})
        if method == "getPlaylist" and q.get("id") in self.playlists and q.get("id") != "pl1":
            p = self.playlists[q["id"]]
            return self.ok(playlist={"id": q["id"], "name": p["name"], "songCount": len(p["entries"]), "entry": [song2 if e == "so2" else song | {"id": e} for e in p["entries"]]})
        if method == "getPlaylist":
            return self.ok(playlist={"id": "pl1", "name": "夜里听", "entry": [song]})
        if method == "getArtist":
            return self.ok(artist={"id": "ar1", "name": "結束バンド", "album": [album]})
        if method == "getLyricsBySongId":
            return self.ok(lyricsList={"structuredLyrics": [{"synced": False, "line": [{"value": "plain"}]},
                                                            {"synced": True, "line": [{"start": 0, "value": "一行"}, {"start": 1500, "value": "二行"}]}]})
        if method in ("star", "unstar", "scrobble"):
            return self.ok()
        if method == "stream":
            return httpx.Response(302, headers={"Location": f"https://cdnfhnfdfs.115cdn.net/x/{q['id']}.flac?ua={U.quote(req.headers.get('user-agent', ''))}"})
        if method == "getCoverArt":
            if q["id"] == "al-nocover":
                return httpx.Response(404)
            return httpx.Response(200, content=b"\x89PNG fake", headers={"content-type": "image/png"})
        return httpx.Response(404)


def make_navidrome_db(path, key: str = music.ND_DEFAULT_ENCRYPTION_KEY) -> str:
    """和 Navidrome 0.63 一样存：property 表里 JWTSecret = base64(12 字节 nonce + AES-GCM 密文)，密钥 sha256(加密钥)。"""
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(hashlib.sha256(key.encode()).digest()).encrypt(nonce, JWT_SECRET, None)
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE property (id TEXT PRIMARY KEY, value TEXT);"
                     "CREATE TABLE user (id TEXT PRIMARY KEY, user_name TEXT, is_admin BOOL, created_at DATETIME, password TEXT);")
    db.execute("INSERT INTO property VALUES ('JWTSecret', ?)", (base64.b64encode(sealed).decode(),))
    db.execute("INSERT INTO user VALUES ('uid-guest', 'guest', 0, '2026-01-01', 'x')")
    db.execute("INSERT INTO user VALUES ('uid-demo_user', 'demo_user', 1, '2026-02-01', 'encrypted-login-password')")
    db.commit()
    db.close()
    return str(path)


@pytest.fixture
def client(pool, clean, settings, monkeypatch):
    gw = FakeGateway()
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw.handler), raising=False)
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.gw = gw
        tc.h = {"Origin": settings.origin}
        yield tc


@pytest.mark.asyncio(loop_scope="session")
async def test_music_connect_keeps_password_server_side(client, pool):
    j = client.get("/api/music").json()
    assert j["configured"] is False and j["url"] == music.DEFAULT_URL and "home" not in j     # 没连上：网页显示连接面板，不报错
    assert client.get("/api/music/search", params={"q": "x"}).status_code == 409             # 没连上时别的接口说清楚
    bad = client.post("/api/music/config", json={"user": "demo_user", "password": "wrong"}, headers=client.h)
    assert bad.status_code == 502 and "用户名或密码不对" in bad.json()["detail"]
    assert client.get("/api/music").json()["configured"] is False                              # 连不上就不存
    assert client.post("/api/music/config", json={"url": "http://evil.example.com", "user": "demo_user", "password": PASSWORD}, headers=client.h).status_code == 502
    r = client.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers=client.h)
    assert r.status_code == 200 and r.json()["configured"] is True and r.json()["server"]["server"] == "0.63.2"
    assert PASSWORD not in r.text
    async with pool.acquire() as c:
        stored = await c.fetchval("SELECT value FROM settings WHERE key='music.password'")
    assert stored and PASSWORD not in stored                                                   # 加密存的
    home = client.get("/api/music")
    assert PASSWORD not in home.text and "/secret/" not in home.text                           # 文件路径不外泄
    h = home.json()["home"]
    assert h["recent"][0]["name"] == "結束バンド" and h["playlists"][0]["name"] == "夜里听" and h["starred_songs"][0]["starred"] is True
    # 换用户名时不填密码沿用旧的
    assert client.post("/api/music/config", json={"user": "demo_user"}, headers=client.h).status_code == 200


@pytest.mark.asyncio(loop_scope="session")
async def test_music_browse_play_and_lyrics(client):
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    s = client.get("/api/music/search", params={"q": "結束"}).json()
    assert s["songs"][0]["id"] == "so1" and s["albums"][0]["id"] == "al1" and s["artists"][0]["name"] == "結束バンド"
    a = client.get("/api/music/album/al1").json()
    assert [x["track"] for x in a["songs"]] == [1, 2] and a["album"]["year"] == 2022
    assert client.get("/api/music/playlist/pl1").json()["songs"][0]["title"] == "青春コンプレックス"
    assert client.get("/api/music/artist/ar1").json()["albums"][0]["id"] == "al1"
    ly = client.get("/api/music/lyrics/so1").json()
    assert ly["synced"] is True and ly["lines"] == [{"t": 0, "text": "一行"}, {"t": 1500, "text": "二行"}]       # 有时间轴的那份优先
    # 播放：带着浏览器自己的 UA 向网关要跳转，原样交给浏览器（115 直链和 UA 绑定）
    r = client.get("/api/music/stream/so1", headers={"User-Agent": "Mozilla/5.0 TestBrowser"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("https://cdnfhnfdfs.115cdn.net/x/so1.flac")
    assert "TestBrowser" in r.headers["location"] and r.headers["cache-control"] == "no-store"
    assert [c for c in client.gw.calls if c[0] == "stream"][-1][1]["_ua"] == "Mozilla/5.0 TestBrowser"
    cov = client.get("/api/music/cover/al-al1", params={"size": 300})
    assert cov.status_code == 200 and cov.headers["content-type"] == "image/png" and "max-age" in cov.headers["cache-control"]
    assert client.post("/api/music/star/so1", json={"on": True}, headers=client.h).json() == {"ok": True, "starred": True}
    assert client.post("/api/music/scrobble/so1", headers=client.h).json() == {"ok": True}
    assert [c[0] for c in client.gw.calls][-2:] == ["star", "scrobble"]
    # 编号只认字母数字，挡掉拼接参数
    assert client.get("/api/music/album/al1&u=admin").status_code == 502


SAFARI_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"      # 箱庭 Mac App 的 WKWebView
CHROME_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.1 Safari/537.36"


@pytest.fixture
def webm_client(pool, clean, settings, monkeypatch, tmp_path):
    """旧 Subsonic 网关没有内容摘要契约；保留其内部认证与转换兼容覆盖。"""
    # The controlled 4535 gateway has separate SHA-1 contract tests. This fake
    # implements only the legacy protocol and must not impersonate that contract.
    monkeypatch.setattr(music, "DEFAULT_URL", "http://127.0.0.1:4536")
    gw = FakeGateway()
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw.handler), raising=False)
    db = make_navidrome_db(tmp_path / "navidrome.db")
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE media_file (id TEXT PRIMARY KEY, size INTEGER, title TEXT, suffix TEXT, missing BOOL, duration REAL);"
                      "CREATE TABLE annotation (user_id TEXT, item_id TEXT, item_type TEXT, play_count INTEGER);")
    con.commit()
    con.close()
    s = settings.model_copy(update={"dev_owner": True, "navidrome_db": db, "music_webm_cache_dir": str(tmp_path / "webm")})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        tc.gw = gw
        tc.cache_dir = tmp_path / "webm"
        tc.h = {"Origin": settings.origin}

        def add_ogg(sid: str, raw: bytes, duration: float, plays: int = 0) -> None:
            gw.files[sid] = raw
            with sqlite3.connect(db) as c:
                c.execute("INSERT INTO media_file VALUES (?, ?, ?, 'opus', 0, ?)", (sid, len(raw), f"歌{sid}", duration))
                c.execute("INSERT INTO annotation VALUES ('uid-demo_user', ?, 'media_file', ?)", (sid, plays))
        tc.add_ogg = add_ogg
        yield tc


def _opus_song(n: int = 300, trim: int = 500):
    from test_music_remux import make_ogg_opus
    return make_ogg_opus(n=n, pre_skip=312, trim=trim), (n * 960 - trim - 312) / 48000


@pytest.mark.asyncio(loop_scope="session")
async def test_music_stream_gives_safari_engine_webm_for_ogg(webm_client):
    """2026-11-16 需求：「很多歌的进度条是错的」「这个歌应该有五分多钟 还有有的几分钟的歌时长写了两小时」。
    Safari 内核放 Ogg 会把时长估错（提前收尾或放完不停）：缓存里有换好的 WebM 就给它；没有就照旧给 115 直链，OCI 自己不去下（太慢）。
    Chrome 和别的格式照旧走 115 直链。"""
    from hakoniwa import music_remux
    from test_music_remux import parse_webm
    c = webm_client
    raw, real = _opus_song()
    c.add_ogg("og1", raw, real)
    r = c.get("/api/music/stream/og1", headers={"User-Agent": SAFARI_UA}, follow_redirects=False)
    assert r.status_code == 302 and "115cdn.net" in r.headers["location"]                       # 还没换好：照旧给直链，不让人等
    assert not [m for m, _ in c.gw.calls if m == "cdn"] and not list(c.cache_dir.glob("*"))      # OCI 不自己去下 115
    assert c.put("/api/music/webm/og1", params={"size": len(raw)}, content=music_remux.ogg_to_webm(raw), headers=c.h).status_code == 200
    r = c.get("/api/music/stream/og1", headers={"User-Agent": SAFARI_UA}, follow_redirects=False)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/webm" and int(r.headers["content-length"]) == len(r.content)
    p = parse_webm(r.content)
    assert p["codec"] == "A_OPUS" and p["cues"] and p["duration"] == pytest.approx(real * 1000, abs=0.01)
    part = c.get("/api/music/stream/og1", headers={"User-Agent": SAFARI_UA, "Range": "bytes=0-1"})
    assert part.status_code == 206 and part.content == r.content[:2]                          # 能按字节范围取（随便拖）
    r = c.get("/api/music/stream/og1", headers={"User-Agent": CHROME_UA}, follow_redirects=False)
    assert r.status_code == 302 and "115cdn.net" in r.headers["location"]                       # Chrome 放 Ogg 本来就对
    assert c.get("/api/music/stream/so1", headers={"User-Agent": SAFARI_UA}, follow_redirects=False).status_code == 302   # 远端未知大小仍用直链


@pytest.mark.asyncio(loop_scope="session")
async def test_music_webm_pending_and_put_for_mac_mini(webm_client, pool):
    """Mac mini 每 5 分钟来问还没换的（带 115 直链和要用的 UA），下载换好再交回来；交回来的要核对过才收。用户 2026-11-16：「要，交给 Mac mini」。"""
    import urllib.parse as up
    from hakoniwa import music_remux
    c = webm_client
    async with pool.acquire() as conn:
        mini = {"Authorization": f"Bearer {await create_key(conn, 'mac-collector-test', ['write'])}"}
        reader = {"Authorization": f"Bearer {await create_key(conn, 'reader-test', ['read'])}"}
    raw1, real1 = _opus_song(350)
    raw2, real2 = _opus_song(200, trim=0)
    c.add_ogg("og1", raw1, real1, plays=1)
    c.add_ogg("og2", raw2, real2, plays=9)
    assert c.get("/api/music/webm/pending", headers=reader).status_code == 403                  # 要 write（拿得到 115 直链）
    j = c.get("/api/music/webm/pending", headers=mini).json()
    assert j["left"] == 2 and [s["id"] for s in j["songs"]] == ["og2", "og1"]                   # 常放的先换
    assert j["ua"] == music_remux.FETCH_UA and all(up.quote(j["ua"]) in s["url"] for s in j["songs"])   # 直链按这个 UA 要的
    assert j["songs"][0]["size"] == len(raw2) and "115cdn.net" in j["songs"][0]["url"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT value FROM settings WHERE key='heartbeat.music_webm'") == "还剩 2 首"   # 来问一次记一次心跳
    assert c.get("/api/music/webm/pending", params={"limit": 1}, headers=mini).json()["songs"][0]["id"] == "og2"
    # 交回来：核对过才收
    w1 = music_remux.ogg_to_webm(raw1)
    assert c.put("/api/music/webm/og1", params={"size": len(raw1) + 1}, content=w1, headers=mini).status_code == 409   # 原文件大小对不上
    assert c.put("/api/music/webm/og1", params={"size": len(raw1)}, content=b"not webm", headers=mini).status_code == 400
    assert c.put("/api/music/webm/og1", params={"size": len(raw2)}, content=music_remux.ogg_to_webm(raw2), headers=mini).status_code == 409
    assert c.put("/api/music/webm/og2", params={"size": len(raw2)}, content=w1, headers=mini).json()["error"] == "duration"   # 时长对不上（交错了文件）
    assert c.put("/api/music/webm/so1", params={"size": 1}, content=w1, headers=mini).status_code == 404   # 不是 Ogg 的歌
    assert c.put("/api/music/webm/og1", params={"size": len(raw1)}, content=w1, headers=reader).status_code == 403
    assert not list(c.cache_dir.glob("*.webm"))
    r = c.put("/api/music/webm/og1", params={"size": len(raw1)}, content=w1, headers=mini)
    assert r.status_code == 200 and r.json()["duration"] == pytest.approx(real1, abs=0.01)
    j = c.get("/api/music/webm/pending", headers=mini).json()
    assert j["left"] == 1 and [s["id"] for s in j["songs"]] == ["og2"]
    assert c.get("/api/music/stream/og1", headers={"User-Agent": SAFARI_UA}).headers["content-type"] == "audio/webm"


    # 网页催过的歌：下一批 pending 提到前面（ref 首次时长）
    c.add_ogg("og3", raw1, real1, plays=0)
    c.add_ogg("og4", raw2, real2, plays=0)
    assert c.post("/api/music/webm/need/og3", headers=mini).json()["ok"] is True
    j = c.get("/api/music/webm/pending", params={"limit": 2}, headers=mini).json()
    assert j["songs"][0]["id"] == "og3"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_needs_login_and_config_is_owner_only(client, pool):
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        writer = await create_key(c, "writer", ["read", "write", "sealed"])
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    assert client.get("/api/music", headers={"Authorization": "Bearer hk_nope"}).status_code == 401
    assert client.get("/api/music", headers={"Authorization": f"Bearer {reader}"}).status_code == 200
    k = {"Authorization": f"Bearer {writer}"}
    assert client.post("/api/music/config", json={"user": "x", "password": "y"}, headers=k).status_code == 403   # 只有本人能改连接
    assert client.post("/api/music/config", json={"forget": True}, headers=client.h).json()["configured"] is False


@pytest.fixture
def nd_db(tmp_path):
    return make_navidrome_db(tmp_path / "navidrome.db")


@pytest.mark.asyncio(loop_scope="session")
async def test_music_internal_mode_needs_no_password(pool, clean, settings, monkeypatch, nd_db):
    """2026-11-08 需求：「系统的内部打通，能不能就不要总要各种密钥」。同一台机器上直接用 Navidrome 自己的签名密钥签短期 JWT。"""
    gw = FakeGateway()
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw.handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": nd_db})), client=("127.0.0.1", 5000)) as tc:
        j = tc.get("/api/music").json()
        assert j["configured"] is True and j["mode"] == "internal" and j["user"] == "demo_user"   # 什么都没填就连上了，默认是第一个管理员
        assert j["home"]["recent"][0]["name"] == "結束バンド"
        assert JWT_SECRET.decode() not in json.dumps(j)
        r = tc.get("/api/music/stream/so1", headers={"User-Agent": "Mozilla/5.0 TestBrowser"}, follow_redirects=False)
        assert r.status_code == 302 and "115cdn.net" in r.headers["location"]
        q = [c for c in gw.calls if c[0] == "stream"][-1][1]
        assert q["u"] == "demo_user" and q["jwt"] and "t" not in q and "p" not in q                # 只带签名的短期令牌，不带任何密码
        claims = pyjwt.decode(q["jwt"], JWT_SECRET, algorithms=["HS256"])
        assert claims["exp"] - claims["iat"] <= 900
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key LIKE 'music.%'") == 0   # 什么都不存
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": nd_db})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin}).status_code == 200
        gw.calls.clear()
        j = tc.get("/api/music").json()
        assert j["mode"] == "internal" and all("jwt" in q and "t" not in q for _, q in gw.calls)   # 填过密码也优先内部直连，密码只兜底
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key LIKE 'music.%'") == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_music_internal_mode_falls_back_when_unusable(pool, clean, settings, monkeypatch, tmp_path):
    """库不在（本机开发、换了机器）或解不开（换了加密钥）：回到连接面板，不报错。"""
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    assert music.internal_identity(str(tmp_path / "nope.db")) is None
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    wrong = make_navidrome_db(tmp_path / "other.db", key="someone-set-a-custom-key")
    assert music.internal_identity(wrong) is None
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    assert music.internal_identity(wrong, encryption_key="someone-set-a-custom-key")[:2] == ("demo_user", "uid-demo_user")
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    assert music.internal_identity(wrong, user="guest", encryption_key="someone-set-a-custom-key")[:2] == ("guest", "uid-guest")


@pytest.mark.asyncio(loop_scope="session")
async def test_music_missing_cover_falls_back_to_record_art(client):
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    r = client.get("/api/music/cover/al-nocover", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/static/nijika/os_card_vinyl_deck.webp"   # 新入库没封面：不留破图


def test_parse_lrc_text_recovers_inline_timestamps_and_preserves_plain_text():
    out = music.parse_lrc_text(["[ti:翻唱]\n[00:12.34]第一句歌词\n[01:02.5]第二句歌词"])
    assert out == {"synced": True, "lines": [{"t": 12340, "text": "第一句歌词"}, {"t": 62500, "text": "第二句歌词"}]}
    plain = music.parse_lrc_text(["纯文本第一句", "纯文本第二句"])
    assert plain == {"synced": False, "lines": [{"t": None, "text": "纯文本第一句"}, {"t": None, "text": "纯文本第二句"}]}


@pytest.mark.asyncio(loop_scope="session")
async def test_music_cover_colon_ids_pending_retry_and_prefix_fallbacks(pool, clean, settings, monkeypatch):
    """回归（2026-11-11）：
    1. Navidrome 多碟封面编号带冒号（如 dc-3gSYEit2Bo8Jfkgu7RjzmO:1_0），原先被 ID_RE 拒掉变默认黑胶图；
    2. 网关首次异步拉图回 404 X-Music-Artwork: pending 时，服务端短暂等一下重试拿到真图；
    3. 曲库对象缺 coverArt 时补 al-/mf-/ar- 前缀，不拿裸编号撞网关 404。"""
    assert music._album({"id": "alb1", "name": "A"})["coverArt"] == "al-alb1"
    assert music._song({"id": "sng1", "albumId": "alb1"})["coverArt"] == "al-alb1"
    assert music._song({"id": "sng2"})["coverArt"] == "mf-sng2"
    assert music._artist({"id": "art1", "name": "K"})["coverArt"] == "ar-art1"

    attempts: dict[str, int] = {}
    gw = FakeGateway()
    orig_handler = gw.handler

    def custom_gw(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getCoverArt":
            cid = q["id"]
            attempts[cid] = attempts.get(cid, 0) + 1
            if cid == "dc-3gSYEit2Bo8Jfkgu7RjzmO:1_0":
                return httpx.Response(200, content=b"\xff\xd8\xff\xe0disc-jpeg", headers={"content-type": "image/jpeg"})
            if cid == "al-pending" and attempts[cid] == 1:
                return httpx.Response(404, headers={"X-Music-Artwork": "pending"})
            if cid == "al-pending":
                return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nready", headers={"content-type": "image/png"})
        return orig_handler(req)

    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(music.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(custom_gw), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        r_disc = tc.get("/api/music/cover/dc-3gSYEit2Bo8Jfkgu7RjzmO:1_0", params={"size": 300})
        assert r_disc.status_code == 200 and r_disc.headers["content-type"] == "image/jpeg"
        r_pend = tc.get("/api/music/cover/al-pending", params={"size": 300})
        assert r_pend.status_code == 200 and r_pend.content.startswith(b"\x89PNG") and attempts["al-pending"] == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_music_cover_multisource_fallback_cache_and_ssrf_guard(pool, clean, settings, monkeypatch, tmp_path):
    """回归（2026-11-11）：网关本地缺封面时：
    1. 单曲 mf-so-mz 先回退其专辑 al-al-mz，再读 navidrome.db 里的 Apple mzstatic 官方封面地址，验文件头后缓存进 Postgres；
    2. 库里连 large_image_url 都空的专辑（al-al-kessoku），走网易云/iTunes 官方封面核对专辑名与歌手后补齐并缓存；
    3. 非白名单域名或跳转到内网地址一律拦截，绝不发起内网请求。"""
    nd_path = make_navidrome_db(tmp_path / "nd_covers.db")
    db = sqlite3.connect(nd_path)
    db.executescript(
        "CREATE TABLE album (id TEXT PRIMARY KEY, name TEXT, album_artist TEXT, large_image_url TEXT, medium_image_url TEXT, missing BOOL DEFAULT 0);"
        "CREATE TABLE media_file (id TEXT PRIMARY KEY, album_id TEXT, title TEXT, artist TEXT, missing BOOL DEFAULT 0);"
    )
    db.execute(
        "INSERT INTO album VALUES ('al-mz', 'ココロノウタ', 'りりあ。', 'https://is1-ssl.mzstatic.com/image/thumb/Music116/v4/aa/1500x1500bb.jpg', '', 0)"
    )
    db.execute("INSERT INTO media_file VALUES ('so-mz', 'al-mz', '私じゃなかったんだね。', 'りりあ。', 0)")
    db.execute("INSERT INTO album VALUES ('al-kessoku', 'カラカラ', '結束バンド', '', '', 0)")
    db.execute("INSERT INTO album VALUES ('al-ssrf', 'Bad', 'Artist', 'http://127.0.0.1:9999/secret.jpg', '', 0)")
    db.execute("INSERT INTO album VALUES ('al-redir', 'Redir', 'Artist', 'https://is1-ssl.mzstatic.com/image/redir.jpg', '', 0)")
    db.commit()
    db.close()

    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_no_local_cover(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getCoverArt":
            return httpx.Response(404)
        if method == "getSong" and q.get("id") == "so-mz":
            return gw.ok(song={"id": "so-mz", "title": "私じゃなかったんだね。", "artist": "りりあ。", "album": "ココロノウタ", "albumId": "al-mz", "duration": 230})
        return orig_gw(req)

    ext_hits: list[str] = []

    def ext_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        ext_hits.append(url)
        if req.url.host == "is1-ssl.mzstatic.com" and "300x300bb.jpg" in url:
            return httpx.Response(200, content=b"\xff\xd8\xff\xe0mzstatic-300", headers={"content-type": "image/jpeg"})
        if req.url.host == "is1-ssl.mzstatic.com" and "redir.jpg" in url:
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            return httpx.Response(200, json={"result": {}})
        if req.url.host == "itunes.apple.com" and req.url.path == "/search":
            return httpx.Response(200, json={"results": [
                {"collectionName": "カラカラ", "artistName": "kessoku band", "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/Music122/v4/kk/100x100bb.jpg"},
            ]})
        return httpx.Response(404)

    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_no_local_cover), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": nd_path})), client=("127.0.0.1", 5000)) as tc:
        # 1) 单曲 mf-so-mz 回退 al-mz -> 拉取 mzstatic 300x300bb.jpg -> 缓存命中后不再打外网
        r1 = tc.get("/api/music/cover/mf-so-mz", params={"size": 200}, follow_redirects=False)
        assert r1.status_code == 200 and r1.content == b"\xff\xd8\xff\xe0mzstatic-300"
        count_after_first = len(ext_hits)
        r2 = tc.get("/api/music/cover/al-al-mz", params={"size": 200}, follow_redirects=False)
        assert r2.status_code == 200 and r2.content == b"\xff\xd8\xff\xe0mzstatic-300"
        assert len(ext_hits) == count_after_first, "同一张专辑封面已入 Postgres 缓存，第二次不应再请求外部图源"

        # 2) large_image_url 为空的专辑，经 iTunes 核对别名（結束バンド == kessoku band）拿到官方封面
        r_it = tc.get("/api/music/cover/al-al-kessoku", params={"size": 200}, follow_redirects=False)
        assert r_it.status_code == 200 and r_it.content == b"\xff\xd8\xff\xe0mzstatic-300"

        # 3) SSRF 防护：内网 URL 与恶意 302 跳转全部被拦下，回退黑胶占位图（短缓存 60s）
        r_ssrf = tc.get("/api/music/cover/al-al-ssrf", follow_redirects=False)
        assert r_ssrf.status_code == 302 and "max-age=60" in r_ssrf.headers["cache-control"]
        assert not any("127.0.0.1" in u or "169.254" in u for u in ext_hits)
        r_redir = tc.get("/api/music/cover/al-al-redir", follow_redirects=False)
        assert r_redir.status_code == 302
        assert not any("169.254" in u for u in ext_hits)


@pytest.mark.asyncio(loop_scope="session")
async def test_music_lyrics_multisource_yrc_translation_cover_and_cache(pool, clean, settings, monkeypatch):
    """回归（2026-11-11）：Navidrome 本地 structuredLyrics 为空（115 挂载音频无内嵌歌词）时：
    1. 走网易云解析 YRC 逐字时间轴并合并 tlyric 双语译文 sub，时长差超标的 TV Size 候选自动拒掉；
    2. 翻唱标题「春雷（原唱：米津玄師） (Cover)」剥出核心歌名与原唱核对 LRCLIB 同步歌词；
    3. 结果写入 music_lyrics_cache，再次打开零外网请求。"""
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_empty_lyrics(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong":
            if q["id"] == "so-rock":
                return gw.ok(song={"id": "so-rock", "title": "転がる岩、君に朝が降る", "artist": "結束バンド", "album": "結束バンド", "albumId": "al1", "duration": 271})
            if q["id"] == "so-cover":
                return gw.ok(song={"id": "so-cover", "title": "春雷（原唱：米津玄師） (Cover)", "artist": "鹿乃", "album": "歌ってみた", "albumId": "al2", "duration": 289})
        return orig_gw(req)

    ext_calls: list[str] = []

    def ext_lyrics_handler(req: httpx.Request) -> httpx.Response:
        ext_calls.append(f"{req.url.host}{req.url.path}")
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s = q.get("s", "")
            if "転がる岩" in s:
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 9001, "name": "転がる岩、君に朝が降る (TV Size)", "ar": [{"name": "結束バンド"}], "dt": 90_000},
                    {"id": 9002, "name": "転がる岩、君に朝が降る", "ar": [{"name": "kessoku band"}], "dt": 271_200},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            assert q.get("id") == "9002", "TV Size 候选应被版本与时长门禁直接筛掉"
            return httpx.Response(200, json={
                "yrc": {"lyric": "[0,4200](0,800,0)転がる(800,900,0)岩、(1700,2500,0)君に朝が降る\n[4500,3800](4500,1800,0)出来れば(6300,2000,0)世界を僕は塗り변えたい"},
                "tlyric": {"lyric": "[00:00.00]翻滚的岩石，晨光降临于你\n[00:04.50]可以的话我也想重新涂抹这世界"},
            })
        if req.url.host == "lrclib.net" and req.url.path == "/api/search":
            s = q.get("q", "")
            if "春雷" in s:
                return httpx.Response(200, json=[
                    {"trackName": "春雷", "artistName": "米津玄師", "duration": 288.5, "syncedLyrics": "[00:14.20]現れたそれは春の最中\n[00:20.80]あの日の影と重なる"},
                ])
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_empty_lyrics), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_lyrics_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        ly1 = tc.get("/api/music/lyrics/so-rock").json()
        assert ly1["synced"] is True and ly1["source"] == "netease"
        # 逐字时间轴原样留下（d = 这一行唱多久，w = [相对行首的毫秒, 这个字唱多久, 字]），界面按它逐字跟唱
        assert ly1["lines"][0] == {"t": 0, "text": "転がる岩、君に朝が降る", "sub": "翻滚的岩石，晨光降临于你", "d": 4200,
                                   "w": [[0, 800, "転がる"], [800, 900, "岩、"], [1700, 2500, "君に朝が降る"]]}
        before = len(ext_calls)
        ly1_cached = tc.get("/api/music/lyrics/so-rock").json()
        assert ly1_cached["lines"] == ly1["lines"] and len(ext_calls) == before, "缓存命中后不再访问外部歌词源"

        ly_cov = tc.get("/api/music/lyrics/so-cover").json()
        assert ly_cov["synced"] is True and ly_cov["source"] == "lrclib"
        assert ly_cov["lines"][0] == {"t": 14200, "text": "現れたそれは春の最中"}


@pytest.mark.asyncio(loop_scope="session")
async def test_music_lyrics_old_cache_refetched_once_for_word_timing(pool, clean, settings, monkeypatch):
    """2026-11-12 起歌词带逐字时间。之前缓存下来的同步歌词（fmt=1，三十天才过期）没有逐字时间：
    打开时重查一次补上；重查拿不到同样靠得住的，就原样留着、不再反复去查，也不能把原来有的词弄丢。"""
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong":
            title = {"so-up": "転がる岩、君に朝が降る", "so-keep": "どこにもない歌"}.get(q["id"])
            if title:
                return gw.ok(song={"id": q["id"], "title": title, "artist": "結束バンド", "album": "結束バンド", "albumId": "al1", "duration": 271})
        return orig_gw(req)

    ext_calls: list[str] = []

    def ext_handler(req: httpx.Request) -> httpx.Response:
        ext_calls.append(f"{req.url.host}{req.url.path}")
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            if "転がる岩" in q.get("s", ""):
                return httpx.Response(200, json={"result": {"songs": [{"id": 9002, "name": "転がる岩、君に朝が降る", "ar": [{"name": "結束バンド"}], "dt": 271_200}]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"yrc": {"lyric": "[0,4200](0,800,0)転がる(800,900,0)岩、(1700,2500,0)君に朝が降る\n[4500,3800](4500,1800,0)出来れば(6300,2000,0)世界を"}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    old_lines = [{"t": 0, "text": "旧缓存第一行"}, {"t": 4500, "text": "旧缓存第二行"}]
    for sid in ("so-up", "so-keep"):
        await pool.execute(
            "INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt) VALUES ($1, true, $2, 'netease', '', now(), now() + interval '20 days', 1)",
            sid, old_lines)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        up = tc.get("/api/music/lyrics/so-up").json()
        assert up["lines"][0]["text"] == "転がる岩、君に朝が降る" and up["lines"][0]["w"][0] == [0, 800, "転がる"], "旧格式的缓存重查后带上逐字时间"
        n = len(ext_calls)
        assert n > 0
        assert tc.get("/api/music/lyrics/so-up").json()["lines"] == up["lines"] and len(ext_calls) == n, "补过一次就不再重查"

        keep = tc.get("/api/music/lyrics/so-keep").json()
        assert keep["synced"] is True and keep["lines"] == old_lines, "重查没找到：原来的词原样留着"
        n = len(ext_calls)
        assert tc.get("/api/music/lyrics/so-keep").json()["lines"] == old_lines and len(ext_calls) == n, "没找到更好的也只查这一次"
    assert await pool.fetchval("SELECT fmt FROM music_lyrics_cache WHERE song_id='so-keep'") == music_media.LYRICS_FMT



@pytest.mark.asyncio(loop_scope="session")
async def test_music_lyrics_local_upgraded_by_external_only_when_checked(pool, clean, settings, monkeypatch):
    """2026-11-12 线上实测：曲库里的歌大多自带歌词，原来一有自带的就直接用，逐字时间和译文永远拿不到；
    自带的没有时间轴时也只能显示成一页静态的词。现在自带的词是底，外面那份核对得上才换：
    1. 自带的有时间轴、外面的带逐字时间：两边同样的行开始时间差得一致，就把外面那份挪到自带的时间上用；
    2. 自带的没有时间轴、外面的是同一份词而且有时间轴：用外面的；
    3. 外面那份不是同一份词：用自带的；
    4. 查过一次就进缓存，再打开不再访问外面。"""
    words = ["転がる岩に朝が降る", "出来れば世界を塗り変えたい", "戦争を無くすような大逸れたことじゃない", "だけどちょっと、それもあるよな",
             "俳優や映画スターには成れない", "それどころか君の前でさえも上手に笑えない", "そんな僕に術はないよな", "嗚呼……"]
    local_timed = [{"start": 1000 + i * 5000, "value": w} for i, w in enumerate(words)]
    yrc = "\n".join(f"[{1800 + i * 5000},4000]({1800 + i * 5000},2000,0){w[:3]}({3800 + i * 5000},2000,0){w[3:]}" for i, w in enumerate(words))   # 整体晚 0.8 秒
    other = "\n".join(f"[{1000 + i * 5000},4000]({1000 + i * 5000},2000,0)まったく({3000 + i * 5000},2000,0)別の歌の{i}行目です" for i in range(8))
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            if q["id"] == "so-plain":
                return gw.ok(lyricsList={"structuredLyrics": [{"synced": False, "line": [{"value": w} for w in words]}]})
            return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": local_timed}]})
        if method == "getSong" and q["id"] in ("so-timed", "so-plain", "so-other"):
            return gw.ok(song={"id": q["id"], "title": {"so-other": "別の歌"}.get(q["id"], "転がる岩、君に朝が降る"), "artist": "結束バンド", "album": "結束バンド", "albumId": "al1", "duration": 271})
        return orig_gw(req)

    ext_calls: list[str] = []

    def ext_handler(req: httpx.Request) -> httpx.Response:
        ext_calls.append(f"{req.url.host}{req.url.path}")
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s = q.get("s", "")
            if "転がる岩" in s:
                return httpx.Response(200, json={"result": {"songs": [{"id": 9002, "name": "転がる岩、君に朝が降る", "ar": [{"name": "結束バンド"}], "dt": 271_200}]}})
            if "別の歌" in s:
                return httpx.Response(200, json={"result": {"songs": [{"id": 9003, "name": "別の歌", "ar": [{"name": "結束バンド"}], "dt": 271_000}]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"yrc": {"lyric": yrc if q.get("id") == "9002" else other}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        timed = tc.get("/api/music/lyrics/so-timed").json()
        assert timed["source"] == "netease" and timed["synced"] is True
        assert [ln["t"] for ln in timed["lines"]] == [x["start"] for x in local_timed], "外面那份整体晚 0.8 秒：挪到曲库自带的时间上"
        assert timed["lines"][0]["w"] == [[0, 2000, "転がる"], [2000, 2000, "岩に朝が降る"]]

        plain = tc.get("/api/music/lyrics/so-plain").json()
        assert plain["synced"] is True and plain["source"] == "netease" and plain["lines"][0]["t"] == 1800, "自带的没有时间轴：用外面带时间轴的那份"

        kept = tc.get("/api/music/lyrics/so-other").json()
        assert kept["source"] == "navidrome" and kept["lines"][0] == {"t": 1000, "text": words[0]}, "外面那份不是同一份词：用自带的"

        n = len(ext_calls)
        assert n > 0
        for sid in ("so-timed", "so-plain", "so-other"):
            tc.get(f"/api/music/lyrics/{sid}")
        assert len(ext_calls) == n, "查过一次就不再访问外面"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_lyrics_word_timing_from_own_gateway_merged_with_translation(pool, clean, settings, monkeypatch):
    """2026-11-12 线上实测：从服务器直接请求网易拿不到逐字时间；同机自家的歌词网关（Apple Music 优先，
    协议 bilimusic-lddc-lyrics-v1）给得出，但没有译文。接上以后：
    1. 网关的逐字时间（绝对毫秒的起止）转成行里的 d、w；字里缺的空格按整行补回去；
    2. 网关的逐字 + 网易的译文拼成一份（网易那份整体晚 0.5 秒，译文按时间挪对再贴）；
    3. 字和整行对不上的那一行只有行时间，不带逐字；
    4. 没有时长的歌不向网关要求核对时长（那样网关会直接拒掉）。"""
    rows = [("突然降る夕立 あぁ傘もないや嫌", ["突然", "降る", "夕立", "あぁ", "傘も", "ないや", "嫌"], "突如其来的骤雨 啊没带伞真讨厌"),
            ("空のご機嫌なんか知らない", ["空の", "ご機嫌", "なんか", "知らない"], "天空的心情我才不管"),
            ("季節の変わり目の服は", ["季節の", "変わり目の", "服は"], "换季时候的衣服"),
            ("何着りゃいいんだろ", ["何", "着りゃ", "いいんだろ"], "到底该穿什么好"),
            ("春と秋 どこいっちゃったんだよ", ["春と", "秋", "どこ", "いっちゃったんだよ"], "春天和秋天都跑哪去了"),
            ("息も出来ない情報の圧力", ["息も", "出来ない", "情報の", "圧力"], "让人窒息的信息压力"),
            ("めまいの螺旋だ わたしはどこにいる", ["めまいの", "螺旋だ", "わたしは", "どこに", "いる"], "眩晕的螺旋 我究竟在哪里"),
            ("こんなに こんなに 息の音がするのに", ["こんなに", "こんなに", "息の", "音が", "違う字"], "明明呼吸声这么清楚")]

    def gw_line(i: int, text: str, words: list[str]) -> dict:
        start, n = 10_000 + i * 6000, len(words)
        return {"startMilliseconds": start, "endMilliseconds": start + 5000, "text": text,
                "words": [{"startMilliseconds": start + k * 5000 // n, "endMilliseconds": start + (k + 1) * 5000 // n, "text": w} for k, w in enumerate(words)]}

    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q["id"] in ("so-w", "so-nodur"):
            return gw.ok(song={"id": q["id"], "title": "ギターと孤独と蒼い惑星", "artist": "結束バンド", "album": "結束バンド", "albumId": "al1",
                               "duration": 229 if q["id"] == "so-w" else 0})
        return orig_gw(req)

    asked: list[dict] = []

    def ext_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "lyrics.test" and req.url.path == "/v1/lyrics/resolve":
            assert req.headers["authorization"] == "Bearer gateway-test-token"
            body = json.loads(req.content)
            asked.append(body)
            if body.get("requireDurationMatch") and "durationMilliseconds" not in body:
                return httpx.Response(422, json={"detail": "duration required"})
            return httpx.Response(200, json={"schema": "bilimusic-lddc-lyrics-v1", "requestID": body["requestID"], "candidates": [{
                "source": "applemusic", "id": "am1", "title": "ギターと孤独と蒼い惑星", "artist": "kessoku band", "durationSeconds": 229, "timingKind": "word",
                "lyricLines": [gw_line(i, text, words) for i, (text, words, _) in enumerate(rows)], "translationLines": [], "titleScore": 1, "artistScore": 1}]})
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            return httpx.Response(200, json={"result": {"songs": [{"id": 9100, "name": "ギターと孤独と蒼い惑星", "ar": [{"name": "結束バンド"}], "dt": 229_000}]}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            stamp = lambda ms: f"[{ms // 60000:02d}:{ms % 60000 / 1000:05.2f}]"
            return httpx.Response(200, json={
                "lrc": {"lyric": "\n".join(f"{stamp(10_500 + i * 6000)}{text}" for i, (text, _, _) in enumerate(rows))},
                "tlyric": {"lyric": "\n".join(f"{stamp(10_500 + i * 6000)}{zh}" for i, (_, _, zh) in enumerate(rows))}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={"dev_owner": True, "navidrome_db": "", "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token")})

    with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        doc = tc.get("/api/music/lyrics/so-w").json()
        assert doc["synced"] is True and doc["source"] == "nd-lyrics"
        first = doc["lines"][0]
        assert first["t"] == 10_000 and first["d"] == 5000 and first["sub"] == "突如其来的骤雨 啊没带伞真讨厌", "网关的时间做底，网易的译文挪过来贴上"
        assert "".join(w[2] for w in first["w"]) == first["text"] and first["w"][2][2] == "夕立 ", "字里缺的空格补到前一个字后面"
        assert first["w"][0][:2] == [0, 714] and first["w"][1][0] == 714
        assert [bool(ln.get("w")) for ln in doc["lines"]] == [True] * 7 + [False], "最后一行的字和整行对不上：只留行时间"
        assert doc["lines"][7]["sub"] == "明明呼吸声这么清楚"

        assert tc.get("/api/music/lyrics/so-nodur").json()["lines"], "没有时长的歌也查得到"
        assert asked[0]["requireDurationMatch"] is True and asked[0]["durationMilliseconds"] == 229_000
        assert asked[-1]["requireDurationMatch"] is False and "durationMilliseconds" not in asked[-1]


@pytest.mark.asyncio(loop_scope="session")
async def test_music_lyrics_sources_are_pooled_and_the_best_parts_are_combined(pool, clean, settings, monkeypatch):
    """2026-11-13 设计约定：「直接给他们做成聚合的吧 然后择优选歌词」。几个来源（两个自家网关、网易、LRCLIB）一起查，
    查到的放进一个池子择优：逐字时间覆盖最多的那份做底，译文从译文最全的那份借。这里的歌词都是编的句子。
    1. 一个网关一次给两份候选（一份带逐字没译文，一份有译文没逐字、整体晚 0.4 秒）：拼成一份，逐字和译文都有；
    2. 歌名对不上（罗马字歌名）但时长一致、带逐字的候选：和别的来源严格核对过的那份是同一份词才用；
    3. 这样的候选如果和严格核对过的那份不是同一份词：不用。"""
    from pydantic import SecretStr

    texts = [f"第{i}句测试用的歌词内容甲乙丙丁" for i in range(1, 9)]
    others = [f"另一首完全不同的歌第{i}行戊己庚辛" for i in range(1, 9)]

    def gw_lines(src: list[str], *, words: bool, shift: int = 0, half: bool = False) -> list[dict]:
        out = []
        for i, tx in enumerate(src):
            s = 1000 + i * 5000 + shift
            ln = {"startMilliseconds": s, "endMilliseconds": s + 4000, "text": tx}
            if words and not (half and i % 2):
                ln["words"] = [{"startMilliseconds": s, "endMilliseconds": s + 2000, "text": tx[:5]}, {"startMilliseconds": s + 2000, "endMilliseconds": s + 4000, "text": tx[5:]}]
            out.append(ln)
        return out

    def cand(title: str, lines: list[dict], kind: str, trans: list[dict] | None = None) -> dict:
        return {"source": "x", "id": "1", "title": title, "artist": "测试乐队", "album": "", "durationSeconds": 200, "timingKind": kind,
                "lyricLines": lines, "translationLines": trans or [], "romanizationLines": [], "titleScore": 1.0, "artistScore": 1.0}

    trans = [{"startMilliseconds": 1400 + i * 5000, "endMilliseconds": 5000 + i * 5000, "text": f"第{i + 1}句的译文"} for i in range(8)]
    lrc = lambda src, tr=False: "\n".join(f"[{(1000 + i * 5000) // 60000:02d}:{((1000 + i * 5000) % 60000) / 1000:05.2f}]{('译文' + str(i + 1)) if tr else tx}" for i, tx in enumerate(src))
    gw = FakeGateway()
    orig_gw = gw.handler
    titles = {"so-pool": "聚合测试曲", "so-roman": "罗马字测试曲", "so-wrong": "对不上测试曲"}

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q["id"] in titles:
            return gw.ok(song={"id": q["id"], "title": titles[q["id"]], "artist": "测试乐队", "album": "测试专辑", "albumId": "al1", "duration": 200})
        return orig_gw(req)

    calls: list[str] = []

    def ext_handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.url.host}{req.url.path}")
        if req.url.path == "/v1/lyrics/resolve":
            body = json.loads(req.content)
            assert req.headers["authorization"] == ("Bearer apple-token" if req.url.host == "lyrics.test" else "Bearer lddc-token")
            cands: list[dict] = []
            if req.url.host == "lddc.test" and body["title"] == "聚合测试曲":
                cands = [cand("聚合测试曲", gw_lines(texts, words=False, shift=400), "line", trans), cand("聚合测试曲", gw_lines(texts, words=True), "word")]
            if req.url.host == "lyrics.test" and body["title"] == "聚合测试曲":
                cands = [cand("聚合测试曲", gw_lines(texts, words=True, half=True), "word")]          # 只有一半的行带逐字：不该被选作底
            if req.url.host == "lyrics.test" and body["title"] == "罗马字测试曲":
                cands = [cand("Luomazi Ceshi Qu", gw_lines(texts, words=True), "word")]
            if req.url.host == "lyrics.test" and body["title"] == "对不上测试曲":
                cands = [cand("Duibushang Ceshi Qu", gw_lines(others, words=True), "word")]
            return httpx.Response(200, json={"schema": "bilimusic-lddc-lyrics-v1", "requestID": body["requestID"], "candidates": cands})
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            for i, name in enumerate(("罗马字测试曲", "对不上测试曲")):
                if name in q.get("s", ""):
                    return httpx.Response(200, json={"result": {"songs": [{"id": 7001 + i, "name": name, "ar": [{"name": "测试乐队"}], "dt": 200_000}]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"lrc": {"lyric": lrc(texts)}, "tlyric": {"lyric": lrc(texts, tr=True)}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={"dev_owner": True, "navidrome_db": "", "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("apple-token"),
                                       "music_lddc_url": "http://lddc.test", "music_lddc_token": SecretStr("lddc-token")})

    with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        pooled = tc.get("/api/music/lyrics/so-pool").json()
        assert pooled["synced"] is True and pooled["source"] == "lddc"
        assert all(ln.get("w") for ln in pooled["lines"]) and [ln["t"] for ln in pooled["lines"]] == [1000 + i * 5000 for i in range(8)], "逐字最全的那份做底"
        assert [ln.get("sub") for ln in pooled["lines"]] == [f"第{i}句的译文" for i in range(1, 9)], "译文从另一份候选借过来，按时间对上"
        assert {"lyrics.test/v1/lyrics/resolve", "lddc.test/v1/lyrics/resolve", "music.163.com/api/cloudsearch/pc"} <= set(calls), "几个来源都去查了"

        roman = tc.get("/api/music/lyrics/so-roman").json()
        assert roman["source"] == "nd-lyrics" and all(ln.get("w") for ln in roman["lines"]), "歌名是罗马字的候选：和网易严格核对过的那份是同一份词，用它的逐字"
        assert roman["lines"][0].get("sub") == "译文1"

        wrong = tc.get("/api/music/lyrics/so-wrong").json()
        assert wrong["source"] == "netease" and not any(ln.get("w") for ln in wrong["lines"]), "待核对的候选不是同一份词：不用"


def test_local_lyrics_vs_pooled_result_cases_measured_on_production():
    """2026-11-13 在线上用最近听的 60 首歌实测，曲库自带词的歌有四类该更好却没换（歌词用编的句子重现）：
    断行不同被当成不是同一份词；自带的只有 1 行垃圾；文字相同但时间对不上（另一个版本）什么都没拿；能对上的行不到 6 行就放弃。"""
    mm = music_media
    sents = [f"第{i}句测试歌词的内容甲乙丙丁戊" for i in range(1, 13)]
    ext = {"synced": True, "source": "lddc", "lines": [{"t": 1000 + i * 4000, "text": s, "sub": f"译文{i}", "d": 3000, "w": [[0, 1500, s[:6]], [1500, 1500, s[6:]]]} for i, s in enumerate(sents)]}
    # 1. 自带的没有时间轴，同样的字但两句并成一行：算同一份词，换成外面的
    merged = {"synced": False, "lines": [{"t": None, "text": sents[i] + " " + sents[i + 1]} for i in range(0, 12, 2)]}
    assert mm._same_lyrics(merged["lines"], ext["lines"]) and mm.upgrade_local_lyrics(merged, ext)["source"] == "lddc"
    # 不相干的两份词不算
    other = [{"t": None, "text": f"完全是另一首歌的第{i}行庚辛壬癸子丑"} for i in range(1, 13)]
    assert not mm._same_lyrics(other, ext["lines"]) and mm.upgrade_local_lyrics({"synced": False, "lines": other}, ext) is None
    # 2. 自带的只有 1 行：当垃圾，用外面的
    assert mm.upgrade_local_lyrics({"synced": False, "lines": [{"t": None, "text": "只有这一行不知道是什么的字"}]}, ext)["lines"] == ext["lines"]
    # 3. 自带的有时间轴、时间和外面的差得乱（另一个版本）：时间用自带的，只借译文
    live = {"synced": True, "source": "navidrome", "lines": [{"t": 500 + i * 4000 + (i % 4) * 2500, "text": s} for i, s in enumerate(sents)]}
    out = mm.upgrade_local_lyrics(live, ext)
    assert out["source"] == "navidrome" and [ln["t"] for ln in out["lines"]] == [ln["t"] for ln in live["lines"]]
    assert [ln.get("sub") for ln in out["lines"]] == [f"译文{i}" for i in range(12)] and not any(ln.get("w") for ln in out["lines"])
    # 4. 自带的断行不一样，只有 5 行和外面一字不差，但这 5 行的时间差得很一致（都晚 0.3 秒）：换，并挪到自带的时间上
    few = {"synced": True, "lines": [{"t": 1300 + i * 4000, "text": sents[i]} for i in range(5)] + [{"t": 21300 + j * 8000, "text": sents[5 + 2 * j] + sents[6 + 2 * j]} for j in range(3)]}
    out = mm.upgrade_local_lyrics(few, ext)
    assert out["source"] == "lddc" and out["lines"][0]["t"] == 1300 and out["lines"][0]["w"]

    # 5. 多数印证（60 首里有 4 首几家文字相同但时间互相对不上）：带逐字的那份如果时间和选中的那份明显对不上（另一个版本），
    #    不拿它做底；对得上才用它的逐字，再把译文借过来
    best = {"synced": True, "source": "netease", "lines": [{"t": 1000 + i * 4000, "text": s, "sub": f"译文{i}"} for i, s in enumerate(sents)]}
    wordy = lambda ts: {"synced": True, "source": "lddc", "lines": [{"t": t0, "text": s, "d": 3000, "w": [[0, 1500, s[:6]], [1500, 1500, s[6:]]]} for t0, s in zip(ts, sents)]}
    off = wordy([9000 + i * 5300 + (i % 3) * 2600 for i in range(12)])
    assert mm._time_relation(best["lines"], off["lines"]) == "differ" and mm.combine_words_and_subs(best, [best, off]) is best
    near = wordy([1400 + i * 4000 for i in range(12)])
    got = mm.combine_words_and_subs(best, [best, near])
    assert got["source"] == "lddc" and all(ln.get("w") and ln.get("sub") for ln in got["lines"])

    # 6. 自带的「歌词」其实是中文译文（150 首里见到 5 首，只显示中文）。用户 2026-11-13：「换成原文加译文」。原文用编的假名句子。
    kana = [f"これはてすとのうたの{chr(0x3042 + i)}ぎょうめのことばです" for i in range(12)]
    orig = {"synced": True, "source": "lddc", "lines": [{"t": 2000 + i * 4000, "text": k, "sub": f"外面那份自己的第{i}句译文", "d": 3000, "w": [[0, 1500, k[:8]], [1500, 1500, k[8:]]]} for i, k in enumerate(kana)]}
    zh = [f"这是自带的第{i}句中文翻译内容" for i in range(12)]
    # 6a. 译文的时间轴照着原文打的（整体早 0.7 秒）：用原文和它的逐字，时间挪到自带的上面，译文用自带的
    mine = {"synced": True, "source": "navidrome", "lines": [{"t": 1300 + i * 4000, "text": z} for i, z in enumerate(zh)]}
    out = mm.upgrade_local_lyrics(mine, orig)
    assert out["source"] == "lddc" and [ln["t"] for ln in out["lines"]] == [1300 + i * 4000 for i in range(12)]
    assert [ln["text"] for ln in out["lines"]] == kana and [ln["sub"] for ln in out["lines"]] == zh and all(ln.get("w") for ln in out["lines"])
    # 6b. 时间配不上（另一个版本），但自带的译文和外面那份带的译文是同一份：原文按译文配上去，时间仍用自带的，不带逐字
    same_tr = {"synced": True, "source": "lddc", "lines": [ln | {"sub": zh[i]} for i, ln in enumerate(orig["lines"])]}
    live_zh = {"synced": True, "source": "navidrome", "lines": [{"t": 30000 + i * 6100 + (i % 3) * 2700, "text": z} for i, z in enumerate(zh)]}
    out = mm.upgrade_local_lyrics(live_zh, same_tr)
    assert out["source"] == "navidrome" and [ln["t"] for ln in out["lines"]] == [ln["t"] for ln in live_zh["lines"]]
    assert [ln["text"] for ln in out["lines"]] == kana and [ln["sub"] for ln in out["lines"]] == zh and not any(ln.get("w") for ln in out["lines"])
    # 6c. 时间配不上、译文也不是同一份：不动，仍用自带的
    assert mm.upgrade_local_lyrics(live_zh, orig) is None
    # 6d. 自带的是中文、外面的也是中文但不是同一份词（重名的另一首歌）：不算「译文」，不动
    other_zh = {"synced": True, "source": "netease", "lines": [{"t": 1300 + i * 4000, "text": f"另一首中文歌的第{i}行歌词文字"} for i in range(12)]}
    assert mm.upgrade_local_lyrics(mine, other_zh) is None


def test_explicit_cover_keeps_strict_ahead_of_loose_title_and_self_last():
    """只检查 _rank_key 的档位：没有 basis 的严格命中在前，只凭歌名的原曲次之，basis=self 最后。
    这里的 own 故意不带 basis，不能代替来源解析。来源若先把严格命中标成 basis=self，排序函数补不回来；
    那条回归在 test_strict_self_cover_kept_through_sources_and_resolve。"""
    mm = music_media
    cover = {"title": "夏夜のマジック (Cover Live)", "artist": "春猿火", "album": "夏夜のマジック (Cover Live)", "duration": 348}
    original = {"synced": False, "lines": [{"t": None, "text": "原曲第一行"}], "basis": "title",
                "match_title": "夏夜のマジック", "match_artist": "indigo la End", "source": "netease"}
    own = {"synced": True, "lines": [{"t": 0, "text": "翻唱自己的错词"}], "match_title": "夏夜のマジック",
           "match_artist": "春猿火", "source": "netease"}
    assert mm._rank_key(cover, own, 2) > mm._rank_key(cover, original, 0)
    self_fb = own | {"basis": "self"}
    assert mm._rank_key(cover, original, 0) > mm._rank_key(cover, self_fb, 2)
    live = {"title": "アイネクライネ (Live)", "artist": "米津玄師", "album": "アイネクライネ (Live)", "duration": 290}
    strict = {"synced": True, "lines": [{"t": 0, "text": "录音室第一行"}], "match_title": "アイネクライネ",
              "match_artist": "米津玄師", "source": "netease"}
    loose = {"synced": True, "lines": [{"t": 0, "text": "别的乐队第一行"}], "basis": "title",
             "match_title": "アイネクライネ", "match_artist": "別のバンド", "source": "netease"}
    assert mm._explicit_cover(live) is False
    assert mm._rank_key(live, strict, 2) > mm._rank_key(live, loose, 0)


def test_loose_lyric_gate_cases_seen_on_production():
    """2026-11-12 线上实测 19 首里 14 首没找到词。把当时网易云给的候选原样拿来：严格核对都不过，退一档后该用的用、不该用的不用。"""
    from hakoniwa import music_media as mm
    T = lambda title, artist, album, d: {"title": title, "artist": artist, "album": album, "duration": d}
    cases = [
        (T("ありふれてたい", "花譜", "ありふれてたい", 188), ("ありふれてたい", "花譜", 170), "artist"),                # 同一位歌手，版本时长差 18 秒
        (T("晴る（原唱：ヨルシカ）", "理芽", "晴る（原唱：ヨルシカ） (Cover)", 277), ("晴る", "ヨルシカ", 273), "artist"),   # 歌名里写了原唱
        (T("異星にいこうね", "ヰ世界情緒 feat. 星界", "異星にいこうね (Cover)", 181), ("異星にいこうね", "いよわ / 星界", 168), "artist"),
        (T("光るとき", "理芽", "光るとき (Cover)", 360), ("光るとき", "羊文学", 352), "title"),                         # 翻唱没写原唱：专辑名带 Cover
        (T("me me she", "理芽", "CHOCOLATE LIVE", 258), ("me me she", "RADWIMPS", 281), ""),                           # 现场翻唱专辑：原唱不自动挂，只作明确区分的手选候选
        (T("君は恋人", "石見舞菜香", "キャラクターソング&スコアアルバム", 283), ("君は恋人", "オーイシマサヨシ", 217), ""),      # 看不出是翻唱，时长也差太多
        (T("夜空", "某人", "夜空 (Cover)", 200), ("夜空", "别人", 204), ""),                                              # 歌名太短，重名多
        (T("ありふれてたい", "花譜", "ありふれてたい", 188), ("ありふれてたい", "花譜", 95), ""),                          # 同一位歌手但短了一半：是短版
        (T("光るとき", "理芽", "光るとき (Cover)", 360), ("光るとき (Piano Ver.)", "Piano Echoes", 348), ""),            # 歌名不一样
        # 现场翻唱 (Cover Live) 不再自动挂原唱录音室版（改由手选候选明确区分）；非现场 (Cover) 仍按纯歌名认原曲。
        (T("夏夜のマジック (Cover Live)", "春猿火", "夏夜のマジック (Cover Live)", 348), ("夏夜のマジック", "indigo la End", 251), ""),
        (T("夏夜のマジック (Cover)", "春猿火", "单曲", 348), ("夏夜のマジック", "indigo la End", 251), "title"),
    ]
    for track, cand, want in cases:
        assert mm.compatible_lyric_candidate(track, *cand)[0] is False, (track["title"], cand)
        assert mm.loose_lyric_candidate(track, *cand)[0] == want, (track["title"], cand)
    assert mm.manual_lyric_candidate(T("me me she", "理芽", "CHOCOLATE LIVE", 258), "me me she", "RADWIMPS", 281)[0] == "original"
    assert mm.manual_lyric_candidate(T("夏夜のマジック (Cover Live)", "春猿火", "夏夜のマジック (Cover Live)", 348), "夏夜のマジック", "indigo la End", 251)[0] == "original"
    assert mm.fix_title("サ一カスナイト") == "サーカスナイト" and mm.fix_title("一番星") == "一番星" and mm.fix_title("me me she") == "me me she"
    assert mm.extract_title_info("夏夜のマジック (Cover Live)")[0] == "夏夜のマジック"
    assert mm.extract_title_info("夏夜のマジック（Cover Live）")[0] == "夏夜のマジック"
    assert mm.extract_title_info("春雷（原唱：米津玄師） (Cover)")[0] == "春雷"
    assert mm.title_matches("夏夜のマジック (Cover Live)", "夏夜のマジック") == (True, False)
    assert abs(348 - 251) > 348 * mm.LOOSE_TITLE_DURATION
    queries = mm.lyric_queries({"title": "夏夜のマジック (Cover Live)", "artist": "春猿火"})
    assert queries[0] == "夏夜のマジック 春猿火" and "夏夜のマジック" in queries
    # 纯 (Live) 不再把同歌手录音室版当严格同版自动挂上；同歌手现场版严格命中，录音室版只作为明确区分的手选候选。
    live = T("アイネクライネ (Live)", "米津玄師", "アイネクライネ (Live)", 290)
    assert mm.title_has_performance_suffix("アイネクライネ (Live)") is True
    assert mm.extract_title_info("アイネクライネ (Live)")[0] == "アイネクライネ"
    assert mm.compatible_lyric_candidate(live, "アイネクライネ", "米津玄師", 288)[0] is False
    assert mm.compatible_lyric_candidate(live, "アイネクライネ (Live)", "米津玄師", 288)[0] is True
    assert mm.manual_lyric_candidate(live, "アイネクライネ", "米津玄師", 288, cand_album="YANKEE")[0] == "other_version"
    assert mm._is_self_performance(live, "アイネクライネ", "米津玄師") is False
    assert mm.loose_lyric_candidate(live, "アイネクライネ", "別のバンド", 200)[0] == ""
    assert mm._explicit_cover(live) is False
    cover = T("夏夜のマジック (Cover Live)", "春猿火", "夏夜のマジック (Cover Live)", 348)
    assert mm._explicit_cover(cover) is True
    assert mm._is_self_performance(cover, "夏夜のマジック", "春猿火") is True
    assert mm._is_self_performance(T("春雷", "鹿乃", "歌ってみた", 289), "春雷", "鹿乃") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_nd_gateway_cover_self_lyrics_used_when_nothing_else_matches(pool, clean, settings, monkeypatch):
    """回归：自家网关只有演唱者自己的有效翻唱歌词、网易和 LRCLIB 都没有时，不能把这条丢掉变成无歌词。
    时长对不上、网易还能按纯歌名对上原曲时，原曲仍然优先，自己的那条只是兜底。
    时长对得上的严格命中不能被这次兜底拖下去，见 test_strict_self_cover_kept_through_sources_and_resolve。"""
    gw = FakeGateway()
    orig_gw = gw.handler
    songs = {
        "so-nd-only": {"title": "夏夜のマジック (Cover Live)", "artist": "春猿火", "album": "夏夜のマジック (Cover Live)", "duration": 348},
        "so-nd-both": {"title": "夏夜のマジック (Cover)", "artist": "春猿火", "album": "夏夜のマジック (Cover)", "duration": 348},
    }
    own_lines = [{"startMilliseconds": 12000 + i * 4000, "endMilliseconds": 15000 + i * 4000, "text": f"翻唱自己的第{i + 1}行歌词"} for i in range(6)]
    right = "\n".join(f"[00:{12 + i * 5:02d}.00]夏夜の原曲第{i + 1}行" for i in range(6))
    which = {"id": ""}

    def gw_empty(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") in songs:
            which["id"] = q["id"]
            return gw.ok(song={"id": q["id"], "albumId": "al-natsu"} | songs[q["id"]])
        return orig_gw(req)

    def ext(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/lyrics/resolve":
            body = json.loads(req.content)
            assert req.headers["authorization"] == "Bearer gateway-test-token"
            # so-nd-both（非现场翻唱）的时长故意对不上：严格核对失败，才允许原曲排在前面。对得上的不能走这条。
            is_both = "so-nd-both" in str(body.get("requestID") or "")
            own_dur = 420.0 if is_both else 348.0
            cand_title = "夏夜のマジック (Cover)" if is_both else "夏夜のマジック (Cover Live)"
            return httpx.Response(200, json={"schema": "bilimusic-lddc-lyrics-v1", "requestID": body.get("requestID"), "candidates": [{
                "source": "applemusic", "id": "am-self", "title": cand_title, "artist": "春猿火",
                "durationSeconds": own_dur, "timingKind": "line", "lyricLines": own_lines, "translationLines": [],
            }]})
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            if which["id"] == "so-nd-both" and "夏夜" in q.get("s", ""):
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 8002, "name": "夏夜のマジック", "ar": [{"name": "indigo la End"}], "dt": 251_000},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"lrc": {"lyric": right}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_empty), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={"dev_owner": True, "navidrome_db": "", "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token")})

    with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        only = tc.get("/api/music/lyrics/so-nd-only").json()
        assert only["synced"] is True and only["source"] == "nd-lyrics"
        assert [ln["text"] for ln in only["lines"]] == [f"翻唱自己的第{i + 1}行歌词" for i in range(6)]
        assert only["lines"][0]["t"] == 12000 and "不跟唱" not in only.get("note", "")

        both = tc.get("/api/music/lyrics/so-nd-both").json()
        assert both["source"] == "netease" and both["synced"] is True
        assert both["lines"][0] == {"t": 12000, "text": "夏夜の原曲第1行"}
        assert "翻唱自己的" not in json.dumps(both, ensure_ascii=False)
        assert "indigo la End" in both["note"] and "校准" in both["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_strict_self_cover_kept_through_sources_and_resolve(pool, clean, settings, monkeypatch):
    """回归：三个来源都先做严格核对。同一演唱者、时长对得上的翻唱保持严格命中，不标 basis=self，
    最终选择排在只凭歌名的原曲前面。严格核对失败的才是兜底，有原曲时用原曲；只有它自己时不能丢掉。
    手写一份不带 basis 的文档看不出上游已经降级，所以这里走来源解析，再走页面上的最终选择。"""
    mm = music_media
    strict_track = {"id": "so-self-strict", "title": "夏夜のマジック (Cover)", "artist": "春猿火", "album": "夏夜のマジック (Cover)", "duration": 348}
    loose_track = {"id": "so-self-loose", "title": "冬夜のマジック (Cover)", "artist": "春猿火", "album": "冬夜のマジック (Cover)", "duration": 348}
    solo_track = {"id": "so-self-solo", "title": "春の歌 (Cover)", "artist": "春猿火", "album": "春の歌 (Cover)", "duration": 348}
    songs = {row["id"]: {k: row[k] for k in ("title", "artist", "album", "duration")} for row in (strict_track, loose_track, solo_track)}

    def lrc(word: str) -> str:
        return "\n".join(f"[00:{12 + i * 5:02d}.00]{word}第{i + 1}行" for i in range(6))

    def nd_lines(word: str) -> list[dict]:
        return [{"startMilliseconds": 12000 + i * 5000, "endMilliseconds": 15000 + i * 5000, "text": f"{word}第{i + 1}行"} for i in range(6)]

    plans = {
        "so-self-strict": ("夏夜のマジック", 348.0, "严格命中翻唱", 8301, 8302),
        "so-self-loose": ("冬夜のマジック", 420.0, "兜底翻唱", 8303, 8304),
        "so-self-solo": ("春の歌", 420.0, "只有兜底", 8305, None),
    }
    lyric_by_id = {str(self_id): lrc(word) for _base, _dur, word, self_id, _orig in plans.values()}
    lyric_by_id.update({str(orig): lrc("只凭歌名原曲") for _base, _dur, _word, _self, orig in plans.values() if orig})

    def ext(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/lyrics/resolve":
            body = json.loads(req.content)
            assert req.headers["authorization"] == "Bearer gateway-test-token"
            rid = str(body.get("requestID") or "")
            base, dur, word, self_id, orig = next(plan for key, plan in plans.items() if key in rid)
            candidates = [{
                "source": "applemusic", "id": f"am-{self_id}", "title": f"{base} (Cover)", "artist": "春猿火",
                "durationSeconds": dur, "timingKind": "line", "lyricLines": nd_lines(word), "translationLines": [],
            }]
            if orig:
                candidates.append({
                    "source": "applemusic", "id": f"am-{orig}", "title": base, "artist": "indigo la End",
                    "durationSeconds": 251, "timingKind": "line", "lyricLines": nd_lines("只凭歌名原曲"), "translationLines": [],
                })
            return httpx.Response(200, json={"schema": "bilimusic-lddc-lyrics-v1", "requestID": body.get("requestID"), "candidates": candidates})
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            text = q.get("s", "")
            hits = []
            for base, dur, _word, self_id, orig in plans.values():
                if base in text:
                    hits = [{"id": self_id, "name": f"{base} (Cover)", "ar": [{"name": "春猿火"}], "dt": int(dur * 1000)}]
                    if orig:
                        hits.append({"id": orig, "name": base, "ar": [{"name": "indigo la End"}], "dt": 251_000})
                    break
            return httpx.Response(200, json={"result": {"songs": hits}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            lyric = lyric_by_id.get(str(q.get("id") or ""))
            if lyric is None:
                return httpx.Response(404)
            return httpx.Response(200, json={"lrc": {"lyric": lyric}})
        if req.url.host == "lrclib.net":
            text = q.get("q", "")
            rows = []
            for base, dur, word, _self, orig in plans.values():
                if base in text:
                    rows.append({"trackName": f"{base} (Cover)", "artistName": "春猿火", "duration": dur, "syncedLyrics": lrc(word), "plainLyrics": ""})
                    if orig:
                        rows.append({"trackName": base, "artistName": "indigo la End", "duration": 251, "syncedLyrics": lrc("只凭歌名原曲"), "plainLyrics": ""})
                    break
            return httpx.Response(200, json=rows)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(ext)) as http:
        nd_doc, nd_rank, nd_err = await mm._fetch_nd_lyrics(http, "http://lyrics.test", "gateway-test-token", strict_track)
        ne_doc, ne_rank, ne_err = await mm._fetch_netease_lyrics(http, strict_track)
        lr_doc, lr_rank, lr_err = await mm._fetch_lrclib_lyrics(http, strict_track)
        nd_loose, _nd_loose_rank, nd_loose_err = await mm._fetch_nd_lyrics(http, "http://lyrics.test", "gateway-test-token", loose_track)
        ne_loose, _ne_loose_rank, ne_loose_err = await mm._fetch_netease_lyrics(http, loose_track)
        lr_loose, _lr_loose_rank, lr_loose_err = await mm._fetch_lrclib_lyrics(http, loose_track)
        solos = [
            await mm._fetch_nd_lyrics(http, "http://lyrics.test", "gateway-test-token", solo_track),
            await mm._fetch_netease_lyrics(http, solo_track),
            await mm._fetch_lrclib_lyrics(http, solo_track),
        ]
    assert not any((nd_err, ne_err, lr_err, nd_loose_err, ne_loose_err, lr_loose_err))
    for doc, rank, source in ((nd_doc, nd_rank, "nd-lyrics"), (ne_doc, ne_rank, "netease"), (lr_doc, lr_rank, "lrclib")):
        assert doc and doc.get("source") == source and rank == 2, source
        assert not doc.get("basis") and "note" not in doc, source
        assert doc["synced"] is True and doc["match_artist"] == "春猿火" and doc["lines"][0]["text"] == "严格命中翻唱第1行", source
        assert "只凭歌名原曲" not in json.dumps(doc, ensure_ascii=False), source
    assert mm._rank_key(strict_track, nd_doc, nd_rank) > mm._rank_key(strict_track, ne_loose, 0)
    for doc, source in ((nd_loose, "nd-lyrics"),):
        assert doc and doc.get("basis") == "self" and doc["lines"][0]["text"] == "兜底翻唱第1行", source
    for doc, source in ((ne_loose, "netease"), (lr_loose, "lrclib")):
        assert doc and doc.get("basis") == "title" and doc["synced"] is True, source
        assert doc["lines"][0]["text"] == "只凭歌名原曲第1行" and doc["lines"][0]["t"] == 12000, source
        assert "原曲歌词" in doc["note"] and "校准" in doc["note"], source
        assert "兜底翻唱" not in json.dumps(doc, ensure_ascii=False), source
    assert mm._rank_key(loose_track, ne_loose, 0) > mm._rank_key(loose_track, nd_loose, 0)
    for doc, _rank, err in solos:
        assert err is False and doc and doc.get("basis") == "self" and doc["synced"] is True
        assert doc["lines"][0]["text"] == "只有兜底第1行" and "不跟唱" not in doc.get("note", "") and "差几秒" not in doc.get("note", "")

    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_empty(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") in songs:
            return gw.ok(song={"id": q["id"], "albumId": "al-self"} | songs[q["id"]])
        return orig_gw(req)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_empty), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={"dev_owner": True, "navidrome_db": "", "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token")})

    with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        chosen = tc.get("/api/music/lyrics/so-self-strict").json()
        assert chosen["synced"] is True and chosen["source"] in {"nd-lyrics", "netease", "lrclib"}
        assert chosen["lines"][0] == {"t": 12000, "text": "严格命中翻唱第1行"}
        assert "不跟唱" not in chosen.get("note", "") and "只凭歌名原曲" not in json.dumps(chosen, ensure_ascii=False)

        fallen = tc.get("/api/music/lyrics/so-self-loose").json()
        assert fallen["synced"] is True and fallen["source"] in {"netease", "lrclib"}
        assert fallen["lines"][0]["text"] == "只凭歌名原曲第1行" and fallen["lines"][0]["t"] == 12000
        assert "indigo la End" in fallen["note"] and "校准" in fallen["note"]
        assert "兜底翻唱" not in json.dumps(fallen, ensure_ascii=False)

        only = tc.get("/api/music/lyrics/so-self-solo").json()
        assert only["synced"] is True and only["source"] in {"nd-lyrics", "netease", "lrclib"}
        assert only["lines"][0]["text"] == "只有兜底第1行"
        assert "不跟唱" not in only.get("note", "") and "差几秒" not in only.get("note", "")


@pytest.mark.asyncio(loop_scope="session")
async def test_plain_live_keeps_same_artist_studio_over_unrelated_same_title():
    """回归：纯 (Live) 只有同歌手录音室版与别家同名歌时，不自动挂录音室或别家错词；
    手选列表（include_manual）可明确区分地给出本人录音室候选，且同歌手现场版存在时优先严格命中。"""
    from hakoniwa import music_media as mm

    track = {
        "id": "so-eine",
        "title": "アイネクライネ (Live)",
        "artist": "米津玄師",
        "album": "アイネクライネ (Live)",
        "duration": 290,
    }
    studio = "\n".join(f"[00:{i * 5 + 12:02d}.00]米津录音室第{i + 1}行" for i in range(6))
    live_lrc = "\n".join(f"[00:{i * 5 + 12:02d}.00]米津现场版第{i + 1}行" for i in range(6))
    other = "\n".join(f"[00:{i * 5 + 1:02d}.00]别的乐队第{i + 1}行" for i in range(6))
    with_live = {"on": False}
    fetched: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            if "アイネクライネ" in q.get("s", ""):
                rows = [
                    {"id": 9101, "name": "アイネクライネ", "ar": [{"name": "米津玄師"}], "al": {"name": "YANKEE"}, "dt": 288_000},
                    {"id": 9102, "name": "アイネクライネ", "ar": [{"name": "別のバンド"}], "al": {"name": "Other"}, "dt": 200_000},
                ]
                if with_live["on"]:
                    rows.append({"id": 9103, "name": "アイネクライネ (Live)", "ar": [{"name": "米津玄師"}], "al": {"name": "アイネクライネ (Live)"}, "dt": 289_000})
                return httpx.Response(200, json={"result": {"songs": rows}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            fetched.append(str(q.get("id")))
            lyric = live_lrc if q.get("id") == "9103" else (studio if q.get("id") == "9101" else other)
            return httpx.Response(200, json={"lrc": {"lyric": lyric}})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        auto_doc, auto_rank, failed = await mm._fetch_netease_lyrics(http, track)
        assert failed is False and auto_doc is None and auto_rank == 0 and fetched == []

        manual_doc, manual_rank, failed = await mm._fetch_netease_lyrics(http, track, include_manual=True)
        assert failed is False and manual_doc is not None and manual_rank == 0
        assert manual_doc["manual_only"] is True and manual_doc["match_artist"] == "米津玄師"
        assert manual_doc["version_match"] == "other_version" and "非本现场" in manual_doc["note"]

        with_live["on"] = True
        fetched.clear()
        doc, rank, failed = await mm._fetch_netease_lyrics(http, track)
    assert failed is False and doc is not None
    assert doc["synced"] is True and doc["source"] == "netease" and rank == 2
    assert doc.get("basis") in (None, "") and "note" not in doc
    assert doc["match_artist"] == "米津玄師" and doc["match_title"] == "アイネクライネ (Live)"
    assert doc["lines"][0]["text"] == "米津现场版第1行" and doc["lines"][0]["t"] == 12_000
    assert fetched == ["9103"]


@pytest.mark.asyncio(loop_scope="session")
async def test_music_lyrics_fall_back_to_other_version_or_original_and_can_be_refound(pool, clean, settings, monkeypatch):
    """严格核对没过时退一档（2026-11-12）：同一位歌手的另一个版本带时间轴用，并说明可能差几秒；翻唱按原曲给不跟唱的歌词并写明来自谁；
    片假名里的「一」按长音符号去找；别的歌手有同名歌而词不一样（重名的不同歌）就不用；太短的词不用；
    没找到的结果会缓存，带 refresh=1 才现在重查。歌词都是编的。"""
    gw = FakeGateway()
    orig_gw = gw.handler
    songs = {
        "so-ver": {"title": "窓辺の朝", "artist": "甲", "album": "窓辺の朝", "duration": 188},
        "so-cov": {"title": "灯りの歌", "artist": "乙", "album": "灯りの歌 (Cover)", "duration": 360},
        "so-typo": {"title": "サ一カスの夜", "artist": "乙", "album": "サ一カスの夜 (Cover)", "duration": 300},
        "so-none": {"title": "静かな海辺", "artist": "丙", "album": "キャラクターソング", "duration": 283},
        "so-amb": {"title": "あなたへの手紙", "artist": "乙", "album": "LIVE 2024", "duration": 240},
        "so-short": {"title": "みじかい歌", "artist": "乙", "album": "LIVE 2024", "duration": 200},
    }
    LRC = lambda word, n=6: "\n".join(f"[00:{i * 5 + 1:02d}.00]{word}第{i + 1}行歌词" for i in range(n))
    lyric_by_id = {"7002": LRC("甲"), "7004": LRC("灯"), "7005": LRC("夜"), "7006": LRC("海"), "7007": LRC("灯"),
                   "7010": LRC("信"), "7011": LRC("别的"), "7012": LRC("短", 2)}

    def gw_empty_lyrics(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q["id"] in songs:
            return gw.ok(song={"id": q["id"], "albumId": "al1"} | songs[q["id"]])
        return orig_gw(req)

    searches: list[str] = []
    found_later = {"on": False}

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s = q.get("s", "")
            searches.append(s)
            hits = []
            if "窓辺の朝" in s:
                hits = [{"id": 7001, "name": "窓辺の朝 (TVサイズ)", "ar": [{"name": "甲"}], "dt": 91_000}, {"id": 7002, "name": "窓辺の朝", "ar": [{"name": "甲"}], "dt": 170_000}]
            elif "灯りの歌" in s:
                hits = [{"id": 7003, "name": "灯りの歌 (Piano Ver.)", "ar": [{"name": "钢琴"}], "dt": 350_000}, {"id": 7004, "name": "灯りの歌", "ar": [{"name": "原唱乐队"}], "dt": 352_000},
                        {"id": 7007, "name": "灯りの歌", "ar": [{"name": "另一位翻唱"}], "dt": 364_000}]      # 时长更近的翻唱排在后面：用排在前面的；两边词一样
            elif "サーカスの夜" in s:
                hits = [{"id": 7005, "name": "サーカスの夜", "ar": [{"name": "旅人"}], "dt": 310_000}]
            elif "静かな海辺" in s:
                hits = [{"id": 7006, "name": "静かな海辺", "ar": [{"name": "丙" if found_later["on"] else "别人"}], "dt": 283_000 if found_later["on"] else 217_000}]
            elif "あなたへの手紙" in s:
                hits = [{"id": 7010, "name": "あなたへの手紙", "ar": [{"name": "歌手一"}], "dt": 247_000}, {"id": 7011, "name": "あなたへの手紙", "ar": [{"name": "歌手二"}], "dt": 180_000}]
            elif "みじかい歌" in s:
                hits = [{"id": 7012, "name": "みじかい歌", "ar": [{"name": "歌手三"}], "dt": 207_000}]
            return httpx.Response(200, json={"result": {"songs": hits}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            assert q.get("id") in lyric_by_id, q.get("id")
            return httpx.Response(200, json={"lrc": {"lyric": lyric_by_id[q["id"]]}, "tlyric": {"lyric": "[00:01.00]第一行的翻译\n[00:06.00]第二行的翻译"}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_empty_lyrics), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        ver = tc.get("/api/music/lyrics/so-ver").json()
        assert ver["synced"] is True and ver["source"] == "netease" and "另一个版本" in ver["note"] and "差几秒" in ver["note"]
        assert ver["lines"][0] == {"t": 1000, "text": "甲第1行歌词", "sub": "第一行的翻译"} and len(ver["lines"]) == 6

        cov = tc.get("/api/music/lyrics/so-cov").json()
        assert cov["synced"] is True and cov["note"] == "按歌名找到的原曲歌词（来自 原唱乐队《灯りの歌》），时间可能差几秒，点「校准」可提前或延后"
        assert cov["lines"][:2] == [{"t": 1000, "text": "灯第1行歌词", "sub": "第一行的翻译"}, {"t": 6000, "text": "灯第2行歌词", "sub": "第二行的翻译"}] and len(cov["lines"]) == 6
        assert tc.get("/api/music/lyrics/so-cov").json()["note"] == cov["note"], "说明要和歌词一起缓存"

        typo = tc.get("/api/music/lyrics/so-typo").json()
        assert typo["lines"] and any("サーカスの夜" in s for s in searches) and not any("サ一カス" in s for s in searches)

        amb = tc.get("/api/music/lyrics/so-amb").json()
        assert amb["lines"] == [], "别的歌手的同名歌词不一样：是重名的不同歌，不用"
        assert tc.get("/api/music/lyrics/so-short").json()["lines"] == [], "只有两行的词不用"

        none = tc.get("/api/music/lyrics/so-none").json()
        assert none["lines"] == [] and "note" not in none
        n = len(searches)
        assert tc.get("/api/music/lyrics/so-none").json()["lines"] == [] and len(searches) == n, "没找到的结果会缓存，不反复去问"
        found_later["on"] = True
        again = tc.get("/api/music/lyrics/so-none?refresh=1").json()
        assert len(searches) > n and again["synced"] is True and "note" not in again, "再找一次：现在就重查；严格对上的不带说明"
        n = len(searches)
        assert tc.get("/api/music/lyrics/so-none?refresh=1").json()["lines"] == again["lines"] and len(searches) == n, "严格对上的不因为 refresh 重查"
        assert tc.get("/api/music/lyrics/so-cov?refresh=1").json()["note"] == cov["note"] and len(searches) > n, "退一档拿到的可以再找一次"


def _mcp_call(tc: TestClient, key: str, tool: str, args: dict) -> tuple[str, dict]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    resp = tc.post("/mcp", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    res = resp.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    assert not res.get("isError"), text
    return "ok", res.get("structuredContent") or json.loads(text)


@pytest.mark.asyncio(loop_scope="session")
async def test_cover_live_matches_original_refresh_overwrites_and_nijika_can_set_lyrics(pool, clean, settings, monkeypatch):
    """春猿火《夏夜のマジック (Cover Live)》按纯歌名对上 indigo la End 的原曲，哪怕时长差超过旧阈值。
    退一档缓存里的错词，refresh=1 会重查并换成原曲。严格对上的不因刷新重查。
    虹夏可以用 set_lyrics 直接换上正确歌词，再找一次也不会被换回去。"""
    sid = "QbI39t13dPPxHfZ1GLvfmz"
    gw = FakeGateway()
    orig_gw = gw.handler
    song = {
        "id": sid,
        "title": "夏夜のマジック (Cover)",
        "artist": "春猿火",
        "album": "夏夜のマジック (Cover)",
        "albumId": "al-natsu",
        "duration": 348,
    }
    right = "\n".join(
        ["[00:12.00]夏の匂いを吸い込んで吐き出す"]
        + [f"[00:{20 + i * 5:02d}.00]夏夜の原曲第{i + 2}行" for i in range(6)]
    )
    wrong_live = "\n".join(f"[00:{i:02d}.00]错误的现场词第{i + 1}行" for i in range(6))
    fetched: list[str] = []

    def gw_empty(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song=song)
        return orig_gw(req)

    searches: list[str] = []

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            searches.append(q.get("s", ""))
            if "夏夜のマジック" in q.get("s", ""):
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 8001, "name": "夏夜のマジック (Cover)", "ar": [{"name": "春猿火"}], "dt": 420_000},  # 时长对不上，严格核对失败
                    {"id": 8002, "name": "夏夜のマジック", "ar": [{"name": "indigo la End"}], "dt": 251_000},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            fetched.append(str(q.get("id")))
            lyric = right if q.get("id") == "8002" else wrong_live
            return httpx.Response(200, json={"lrc": {"lyric": lyric}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_empty), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        nijika_key = await create_key(c, "nijika-lyrics", ["nijika"])
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ($1, true, $2, 'netease', '以前退一档拿到的错词', now() + interval '30 days', $3)""",
            sid,
            [{"t": 0, "text": "错误的歌词"}],
            music_media.LYRICS_FMT,
        )

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        cached = tc.get(f"/api/music/lyrics/{sid}").json()
        assert cached["lines"] == [{"t": 0, "text": "错误的歌词"}] and searches == [], "错词还在缓存里时不重查"

        got = tc.get(f"/api/music/lyrics/{sid}?refresh=1").json()
        assert got["synced"] is True and got["source"] == "netease"
        assert got["lines"][0] == {"t": 12000, "text": "夏の匂いを吸い込んで吐き出す"}
        assert got["note"] == "按歌名找到的原曲歌词（来自 indigo la End《夏夜のマジック》），时间可能差几秒，点「校准」可提前或延后"
        assert "错误的现场词" not in json.dumps(got, ensure_ascii=False)
        assert "8002" in fetched and "8001" not in fetched, "时长对不上的翻唱自己不能压过原曲"
        assert any(q == "夏夜のマジック" or q.startswith("夏夜のマジック ") for q in searches)
        n = len(searches)
        assert tc.get(f"/api/music/lyrics/{sid}").json()["lines"][0]["text"] == "夏の匂いを吸い込んで吐き出す"
        assert len(searches) == n, "覆盖进缓存之后，不再次去问"

        bad_id, bad = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "set_lyrics", "song_id": "bad id", "lyrics": "有字"})
        assert bad_id == "ok" and bad["ok"] is False
        empty, empty_out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "set_lyrics", "song_id": sid, "lyrics": "   "})
        assert empty_out["ok"] is False and "空" in empty_out["error"]
        unknown, unknown_out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "nope"})
        assert unknown_out["ok"] is False and "set_lyrics" in unknown_out["error"]

        manual = "夏の匂いを吸い込んで吐き出す\n第二行手工歌词\n第三行手工歌词"
        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics", "song_id": sid, "lyrics": manual, "note": "原唱 indigo la End",
        })
        assert st == "ok" and out["ok"] is True and out["source"] == "nijika" and out["song_id"] == sid
        assert out["lines"][0] == {"t": None, "text": "夏の匂いを吸い込んで吐き出す"}
        # 纯文本没有时间轴：写上时去外面找一轮带时间轴、对得上的版本（2026-11-16 起）；没对上就留着她写的
        assert len(searches) > n
        n = len(searches)
        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown["source"] == "nijika" and shown["note"] == "原唱 indigo la End"
        assert [ln["text"] for ln in shown["lines"]] == ["夏の匂いを吸い込んで吐き出す", "第二行手工歌词", "第三行手工歌词"]
        assert len(searches) == n, "换上的词走缓存，不再去外部找"

        st_alias, alias = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "refresh_lyrics",
            "song_id": sid,
            "lyrics": [{"t": 12000, "text": "夏の匂いを吸い込んで吐き出す"}, {"t": 18000, "text": "第二行带时间"}],
            "note": "按原曲时间轴换上",
        })
        assert st_alias == "ok" and alias["ok"] is True and alias["synced"] is True
        timed = tc.get(f"/api/music/lyrics/{sid}").json()
        assert timed["synced"] is True and timed["lines"][0] == {"t": 12000, "text": "夏の匂いを吸い込んで吐き出す"}
        assert timed["note"] == "按原曲时间轴换上" and len(searches) == n

    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT source, note, synced FROM music_lyrics_cache WHERE song_id=$1", sid)
    assert row["source"] == "nijika" and row["note"] == "按原曲时间轴换上" and row["synced"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_set_lyrics_overrides_wrong_library_lyrics(pool, clean, settings, monkeypatch):
    """曲库自带错词时，页面本来显示那份，自动缓存盖不过它。
    虹夏 set_lyrics 写入并返回成功之后，页面改显示写上的词；再找一次也不会把曲库的错词换回来。"""
    sid = "so-lib-wrong"
    gw = FakeGateway()
    orig_gw = gw.handler
    library_lines = [
        {"start": 0, "value": "曲库里的错词第一行"},
        {"start": 4000, "value": "曲库里的错词第二行"},
        {"start": 8000, "value": "曲库里的错词第三行"},
    ]
    searches: list[str] = []

    def gw_wrong_library(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId" and q.get("id") == sid:
            return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": library_lines}]})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song={"id": sid, "title": "夏夜のマジック (Cover Live)", "artist": "春猿火", "album": "夏夜のマジック (Cover Live)", "albumId": "al-natsu", "duration": 348})
        return orig_gw(req)

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            searches.append(q.get("s", ""))
            return httpx.Response(200, json={"result": {"songs": []}})
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_wrong_library), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        nijika_key = await create_key(c, "nijika-lyrics-lib", ["nijika"])
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ($1, false, $2, 'netease', '自动缓存', now() + interval '30 days', $3)""",
            sid,
            [{"t": None, "text": "自动缓存的另一份词"}, {"t": None, "text": "第二行"}, {"t": None, "text": "第三行"}],
            music_media.LYRICS_FMT,
        )

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown["source"] == "navidrome"
        assert [ln["text"] for ln in shown["lines"]] == ["曲库里的错词第一行", "曲库里的错词第二行", "曲库里的错词第三行"]
        assert searches == [], "曲库有词时不拿自动缓存，也不去外部找"

        manual = "夏の匂いを吸い込んで吐き出す\n正确的第二行\n正确的第三行"
        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics", "song_id": sid, "lyrics": manual, "note": "曲库这份是错的",
        })
        assert st == "ok" and out["ok"] is True and out["source"] == "nijika"
        assert [ln["text"] for ln in out["lines"]] == ["夏の匂いを吸い込んで吐き出す", "正确的第二行", "正确的第三行"]
        n = len(searches)   # 写纯文本时会去外面找一轮带时间轴的版本（没对上就留她写的）

        fixed = tc.get(f"/api/music/lyrics/{sid}").json()
        assert fixed["source"] == "nijika" and fixed["note"] == "曲库这份是错的"
        assert [ln["text"] for ln in fixed["lines"]] == ["夏の匂いを吸い込んで吐き出す", "正确的第二行", "正确的第三行"]
        assert "曲库里的错词" not in json.dumps(fixed, ensure_ascii=False)
        refreshed = tc.get(f"/api/music/lyrics/{sid}?refresh=1").json()
        assert refreshed["lines"] == fixed["lines"] and refreshed["source"] == "nijika"
        assert len(searches) == n, "再找一次也不把曲库的错词换回来，也不去外部重查"

    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT source, note FROM music_lyrics_cache WHERE song_id=$1", sid)
    assert row["source"] == "nijika" and row["note"] == "曲库这份是错的"


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_plain_lyrics_replaced_by_matching_synced_version(pool, clean, settings, monkeypatch):
    """2026-11-16 鹿乃《DAYBREAK FRONTLINE》：虹夏补全的纯文本（「原文 / 译文」一行）盖住了带时间轴的完整版，网页歌词不滚动。
    她写纯文本时，外面有一份带时间轴、句子都对得上的，就换成那份；那份缺了后半段（对不上）就留着她的纯文本。"""
    full = ["眠れないんだ夜明けまで", "風もなく茹だりそうな夜に", "君の声が耳元で揺らいだ", "感傷に浸ってばっか",
            "何も変わらない日々を", "笑えない日々を抜け出そう", "君を連れ飛び出した", "一生僕らは生きて征け"]
    songs = {"so-dawn": full, "so-half": full[:4]}

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            if q.get("id") == "so-dawn":    # 曲库自带的是另一首歌的中文词（线上就是这样）
                return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": [
                    {"start": 7950, "value": "我还记得我们相遇在一年前"}, {"start": 11410, "value": "我还记得我们牵起手的一瞬间"}]}]})
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") in songs:
            title = "DAYBREAK FRONTLINE" if q["id"] == "so-dawn" else "HALF FRONTLINE"
            return gw.ok(song={"id": q["id"], "title": title, "artist": "鹿乃", "album": "one", "albumId": "al-one", "duration": 233})
        return orig_gw(req)

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "lrclib.net" and req.url.path == "/api/search":
            text = songs["so-dawn"] if "DAYBREAK" in q.get("q", "") else songs["so-half"]
            title = "DAYBREAK FRONTLINE" if "DAYBREAK" in q.get("q", "") else "HALF FRONTLINE"
            lrc = "\n".join(f"[00:{10 + i * 5:02d}.00]{t}" for i, t in enumerate(text))
            return httpx.Response(200, json=[{"trackName": title, "artistName": "鹿乃", "duration": 233.0, "syncedLyrics": lrc}])
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}})
        return httpx.Response(404)

    gw = FakeGateway()
    orig_gw = gw.handler
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        nijika_key = await create_key(c, "nijika-lyrics-sync", ["nijika"])

    manual = "DAYBREAK FRONTLINE - 鹿乃\n词：Orangestar\n" + "\n".join(f"{t} / 中文译文{i}" for i, t in enumerate(full))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "set_lyrics", "song_id": "so-dawn", "lyrics": manual, "note": "补全"})
        assert st == "ok" and out["ok"] is True and out["synced"] is True and out["from"] == "lrclib" and out["replaced_by_synced"] is True
        shown = tc.get("/api/music/lyrics/so-dawn").json()
        # 仍记成她写的，压过曲库那份错词；再找一次也不换回去
        assert shown["synced"] is True and shown["source"] == "nijika"
        assert tc.get("/api/music/lyrics/so-dawn?refresh=1").json()["lines"] == shown["lines"]
        assert [ln["text"] for ln in shown["lines"] if ln.get("text")] == full
        assert all(ln["t"] is not None for ln in shown["lines"] if ln.get("text"))

        half_manual = "\n".join(f"{t} / 中文译文{i}" for i, t in enumerate(full))
        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "set_lyrics", "song_id": "so-half", "lyrics": half_manual, "note": "补全后半"})
        assert st == "ok" and out["ok"] is True and out["synced"] is False and out["source"] == "nijika"
        kept = tc.get("/api/music/lyrics/so-half").json()
        assert kept["source"] == "nijika" and kept["synced"] is False and len(kept["lines"]) == len(full)


@pytest.mark.asyncio(loop_scope="session")
async def test_user_picks_lyrics_from_candidates_and_pick_sticks(pool, clean, settings, monkeypatch):
    """2026-11-16 需求：「这个歌词的话 能不能让它那自己来选呢 那个现在的重新找歌词好像就是完全是一个摆设」。
    候选接口现在就去各来源查（改了歌名歌手就按改的查），列出每一份，含曲库自带的，不写缓存；
    挑中的记成 source=user，就算不是日文，再找一次、过期也不被自动来源或曲库换掉。"""
    sid = "so-pick"
    lrc_calls: list[str] = []
    wrong = [{"start": 1000, "value": "Wrong library line one here"}, {"start": 5000, "value": "Wrong library line two here"}]
    eng = ["I can see the morning light", "Running through the open field", "Never looking back again", "Singing till the end of time"]

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId" and q.get("id") == sid:
            return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": wrong}]})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song={"id": sid, "title": "Morning Field (Cover)", "artist": "Kano", "album": "one", "albumId": "al-one", "duration": 200})
        return orig_gw(req)

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "lrclib.net" and req.url.path == "/api/search":
            lrc_calls.append(q.get("q", ""))
            if "Original Singer" in q.get("q", ""):
                lrc = "\n".join(f"[00:{10 + i * 5:02d}.00]{t}" for i, t in enumerate(eng))
                return httpx.Response(200, json=[{"trackName": "Morning Field", "artistName": "Original Singer", "duration": 200.0, "syncedLyrics": lrc}])
            return httpx.Response(200, json=[])
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}})
        return httpx.Response(404)

    gw = FakeGateway()
    orig_gw = gw.handler
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        assert tc.get(f"/api/music/lyrics/{sid}").json()["source"] == "navidrome"

        plain = tc.get(f"/api/music/lyrics/{sid}/candidates").json()
        assert [c["source"] for c in plain["candidates"]] == ["navidrome"]      # 曲库那份也列出来
        assert plain["candidates"][0]["preview"][0] == "Wrong library line one here"

        n = len(lrc_calls)
        found = tc.get(f"/api/music/lyrics/{sid}/candidates", params={"title": "Morning Field", "artist": "Original Singer"}).json()
        assert len(lrc_calls) > n and any("Original Singer" in q for q in lrc_calls[n:]), "按改过的歌名歌手去找"
        pick = next(c for c in found["candidates"] if c["source"] == "lrclib")
        assert pick["synced"] is True and pick["lines"] == 4 and pick["preview"][0] == eng[0] and pick["current"] is False
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT source FROM music_lyrics_cache WHERE song_id=$1", sid) != "lrclib", "只查不写"

        bad = tc.post(f"/api/music/lyrics/{sid}/choose", json={"id": "nope"}, headers={"Origin": settings.origin})
        assert bad.status_code == 409
        chosen = tc.post(f"/api/music/lyrics/{sid}/choose", json={"id": pick["id"]}, headers={"Origin": settings.origin}).json()
        assert chosen["source"] == "user" and chosen["synced"] is True and chosen["from"] == "lrclib"

        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown["source"] == "user" and [ln["text"] for ln in shown["lines"]] == eng
        assert tc.get(f"/api/music/lyrics/{sid}?refresh=1").json()["lines"] == shown["lines"], "再找一次也不换掉用户挑的"
        again = tc.get(f"/api/music/lyrics/{sid}/candidates").json()
        assert again["candidates"][0]["current"] is True and again["candidates"][0]["preview"][0] == eng[0]

    # 自动写回挡在 SQL 里：用户挑的不被自动结果盖掉
    await music_media._save_auto_lyrics(pool, sid, {"synced": True, "lines": [{"t": 0, "text": "auto"}, {"t": 1, "text": "auto2"}]},
                                        "netease", datetime.now(timezone.utc), timedelta(days=1))
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT source FROM music_lyrics_cache WHERE song_id=$1", sid) == "user"


@pytest.mark.asyncio(loop_scope="session")
async def test_candidates_mark_the_lyrics_actually_shown_as_current(pool, clean, settings, monkeypatch):
    """2026-11-17 用户看着「换一份歌词」：「正在用的歌词 和实际显示的不一致」。线上《A Day at a Time》：曲库文件里带的是别的歌的词
    （有时间轴），外面找到的那份文字对不上，网页显示的是曲库那份；缓存里存的却是外面那份，「正在用」原来照缓存标，标在了没显示的那份上。
    现在「正在用」跟歌词接口走：候选里 current 的那一份，编号就是歌词接口交出去的 cid；他点了一份以后也一样。"""
    sid = "so-shown"
    other = ["When you hold me close tonight", "There is a place I always go", "It is a different kind of high", "Oh no I can not let it go",
             "Save my love for another day", "Keep it safe and far away"]
    real = ["I wanna drink from the clearest water", "I wanna eat the things I ought to", "I am just one I know",
            "But I feel strong you know", "Taking it a day at a time", "Only a day at a time"]

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId" and q.get("id") == sid:
            return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": [{"start": 2000 + i * 4000, "value": t} for i, t in enumerate(other)]}]})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song={"id": sid, "title": "A Day at a Time", "artist": "Ellie Goulding", "album": "one", "albumId": "al-one", "duration": 187})
        return orig_gw(req)

    def ext(req: httpx.Request) -> httpx.Response:
        if req.url.host == "lrclib.net" and req.url.path == "/api/search":
            lrc = "\n".join(f"[00:{10 + i * 5:02d}.00]{t}" for i, t in enumerate(real))
            return httpx.Response(200, json=[{"trackName": "A Day at a Time", "artistName": "Ellie Goulding", "duration": 187.0, "syncedLyrics": lrc}])
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}})
        return httpx.Response(404)

    gw = FakeGateway()
    orig_gw = gw.handler
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real_client = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_client(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown["source"] == "navidrome" and shown["lines"][0]["text"] == other[0], "文字对不上：显示的是曲库自带的那份"
        assert shown["cid"]
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT source FROM music_lyrics_cache WHERE song_id=$1", sid) == "lrclib", "缓存里存的是外面那份"

        cands = tc.get(f"/api/music/lyrics/{sid}/candidates").json()["candidates"]
        current = [c for c in cands if c["current"]]
        assert len(current) == 1 and cands[0]["current"] is True
        assert current[0]["id"] == shown["cid"] and current[0]["source"] == "navidrome" and current[0]["preview"][0] == other[0]
        ext_pick = next(c for c in cands if c["source"] == "lrclib")
        assert ext_pick["current"] is False and ext_pick["preview"][0] == real[0]

        chosen = tc.post(f"/api/music/lyrics/{sid}/choose", json={"id": ext_pick["id"]}, headers={"Origin": settings.origin}).json()
        after = tc.get(f"/api/music/lyrics/{sid}").json()
        assert after["source"] == "user" and after["lines"][0]["text"] == real[0]
        assert chosen["cid"] == after["cid"], "点完交回来的和之后歌词接口交的是同一份"
        again = tc.get(f"/api/music/lyrics/{sid}/candidates").json()["candidates"]
        assert [c["id"] for c in again if c["current"]] == [after["cid"]] and again[0]["preview"][0] == real[0]


def test_lyrics_shifted_onto_library_timing_is_not_listed_twice():
    """显示的是「外面那份整体挪到曲库时间上」的词时，它单独列成「正在用」；只差开始时间的原件不算另一份。"""
    mm = music_media
    ext_doc = {"lines": [{"t": 1000, "text": "一行", "sub": "译文", "w": [[0, 500, "一行"]]}, {"t": None, "text": "没时间的一行"}]}
    moved = {"lines": [{"t": 1400, "text": "一行", "sub": "译文", "w": [[0, 500, "一行"]]}, {"t": None, "text": "没时间的一行"}]}
    assert mm._same_but_time(ext_doc, moved) and mm._candidate_id(ext_doc) != mm._candidate_id(moved)
    assert not mm._same_but_time(ext_doc, {"lines": [{"t": 1000, "text": "一行"}, {"t": None, "text": "没时间的一行"}]}), "少了译文和逐字就是另一份"
    assert mm.lyric_id({"lines": []}) == "" and mm.lyric_id(None) == "" and mm.lyric_id(moved) == mm._candidate_id(moved)


def test_synced_covers_manual_accepts_original_song_lyrics_for_covers():
    """翻唱按原曲找到的带轴词（basis）文字和手写的对得上也换上；文字对不上、没有时间轴的不换。署名行不算进比对。"""
    mm = music_media
    text = [f"原曲の歌詞テスト第{i}行です" for i in range(6)]
    manual = [{"t": None, "text": "作詞：Orangestar"}] + [{"t": None, "text": f"{t} / 译文"} for t in text]
    orig = {"synced": True, "basis": "title", "lines": [{"t": 1000 * i, "text": t} for i, t in enumerate(text)]}
    assert mm.synced_covers_manual(manual, orig)
    assert not mm.synced_covers_manual(manual, orig | {"synced": False})
    other = {"synced": True, "lines": [{"t": 1000 * i, "text": f"別の歌の第{i}行目ですよ"} for i in range(6)]}
    assert not mm.synced_covers_manual(manual, other)


def test_handwritten_lyrics_stay_out_of_word_timing_selection():
    """同一份词里，自动来源逐字覆盖更多的那份仍做底。手写的那份不进这个池子，逐字再密也不换掉它。"""
    mm = music_media
    text = [f"涙色のテスト歌詞第{i}行甲乙丙丁戊" for i in range(8)]
    manual = {"synced": True, "source": "nijika", "lines": [{"t": 1000 + i * 4000, "text": s} for i, s in enumerate(text)]}
    dense = {"synced": True, "source": "lddc", "lines": [
        {"t": 1000 + i * 4000, "text": s, "d": 3000, "w": [[0, 1500, s[:6]], [1500, 1500, s[6:]]]} for i, s in enumerate(text)]}
    assert mm.combine_words_and_subs(manual, [manual, dense]) is manual
    assert all(not ln.get("w") for ln in manual["lines"])
    plain = {"synced": True, "source": "netease", "lines": [{"t": 1000 + i * 4000, "text": s} for i, s in enumerate(text)]}
    got = mm.combine_words_and_subs(plain, [plain, dense])
    assert got["source"] == "lddc" and all(ln.get("w") and ln.get("sub") is None for ln in got["lines"])
    assert [ln["text"] for ln in got["lines"]] == text


def test_long_word_timed_lyric_line_keeps_words_up_to_240():
    """逐字行上限放宽至 240 字：长英文/说唱句不再整行丢时间轴。"""
    mm = music_media
    words = [{"startMilliseconds": 1000 + i * 50, "endMilliseconds": 1040 + i * 50, "text": f"w{i}"} for i in range(120)]
    text = " ".join(w["text"] for w in words)
    parsed = mm._line_words(text, 1000, words)
    assert parsed is not None and len(parsed) == 120
    assert "".join(w[2] for w in parsed) == text


def test_protected_auto_mix_playlist_name_check():
    """仅保护「虹夏带来的」，不再因 🟠 符号误锁用户自建歌单。"""
    from hakoniwa import music_http

    assert music_http._is_protected_playlist("虹夏带来的")
    assert music_http._is_protected_playlist("🟠 最近常听") == ""
    assert music_http._is_protected_playlist("我的私藏") == ""


def test_plain_japanese_handwritten_beats_word_timed_auto_lyrics():
    """所有人工/虹夏录入歌词（不分日文、英文或罗马音）一律受保护，不被自动词按覆盖率盖掉。"""
    mm = music_media
    manual_lines = [
        {"t": None, "text": "月の果てまで逃げ切ってやる", "w": [[0, 400, "伪造"]]},
        {"t": None, "text": "共犯者の二行目だよ"},
        {"t": None, "text": "夜を越えてまだ走る"},
    ]
    shown = mm.manual_lyric_payload({"synced": True, "source": "nijika", "note": "手写", "lines": manual_lines})
    assert shown is not None and shown["synced"] is False and shown["note"] == "手写"
    assert shown["lines"][0] == {"t": None, "text": "月の果てまで逃げ切ってやる"}
    assert all(ln.get("t") is None and "w" not in ln and "d" not in ln for ln in shown["lines"])
    # 2026-11-23 Wave G：非日文（英文/罗马音）手写歌词同样受 manual_lyric_payload 保护
    en_manual = mm.manual_lyric_payload({"synced": False, "source": "nijika", "note": "罗马音", "lines": [
        {"t": None, "text": "tsuki no hate made nigekitte yaru"},
        {"t": None, "text": "romaji second line abcdef"},
    ]})
    assert en_manual is not None and en_manual["note"] == "罗马音"

    manual = {"synced": False, "source": "nijika", "lines": [{"t": None, "text": ln["text"]} for ln in manual_lines]}
    wrong = {"synced": True, "source": "lddc", "lines": [
        {"t": 1000 + i * 4000, "text": text, "d": 3000, "w": [[0, 1500, text[:3]], [1500, 1500, text[3:]]]}
        for i, text in enumerate(["午後9時半に", "ジュブナイルの二行目", "自動で付いた三行目", "自動で付いた四行目"])
    ]}
    got = mm.combine_words_and_subs(wrong, [wrong, manual])
    assert got is manual
    assert got["lines"][0]["text"] == "月の果てまで逃げ切ってやる"
    assert "午後9時半に" not in json.dumps(got, ensure_ascii=False)
    assert not any(ln.get("w") for ln in got["lines"])

    jp = {"synced": True, "source": "lddc", "lines": [
        {"t": 1000 + i * 4000, "text": f"涙色の自動詞第{i}行甲乙丙丁", "d": 3000,
         "w": [[0, 1500, f"涙色の自動詞第{i}"], [1500, 1500, "行甲乙丙丁"]]}
        for i in range(8)
    ]}
    roma = {"synced": True, "source": "nijika", "lines": [
        {"t": 1000 + i * 4000, "text": f"romaji handwritten line {i} abcdef"} for i in range(8)
    ]}
    # 2026-11-23 Wave G：不再按日文字符集区别对待，所有 source=nijika/user 的人工歌词均优先保留
    kept = mm.combine_words_and_subs(jp, [jp, roma])
    assert kept is roma and kept["source"] == "nijika"

    same = [f"romaji shared lyric line {i} abcdef" for i in range(8)]
    dense = {"synced": True, "source": "netease", "lines": [
        {"t": 1000 + i * 4000, "text": s, "d": 3000, "w": [[0, 1500, s[:8]], [1500, 1500, s[8:]]]} for i, s in enumerate(same)
    ]}
    plain = {"synced": True, "source": "lrclib", "lines": [{"t": 1000 + i * 4000, "text": s} for i, s in enumerate(same)]}
    still = mm.combine_words_and_subs(plain, [plain, dense])
    assert still["source"] == "netease" and all(ln.get("w") for ln in still["lines"])


def _hide_lyric_cache_reads_until(pool, song_id: str, seen_flight: dict):
    """查询已经出发之前，把这首歌词缓存的普通读取挡成「没有这一行」。
    库里的行一直都在。FOR UPDATE 和出发之后的读取走真连接，写回要能看见手写词。"""

    class Wrap:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        async def fetchrow(self, query, *args, timeout=None):
            if (
                not seen_flight["on"]
                and isinstance(query, str)
                and "music_lyrics_cache" in query
                and "FOR UPDATE" not in query
                and args
                and args[0] == song_id
            ):
                return None
            return await self._inner.fetchrow(query, *args, timeout=timeout)

    class CM:
        def __init__(self, inner):
            self._cm = inner

        async def __aenter__(self):
            return Wrap(await self._cm.__aenter__())

        async def __aexit__(self, exc_type, exc, tb):
            return await self._cm.__aexit__(exc_type, exc, tb)

    class Proxy:
        def __getattr__(self, name):
            return getattr(pool, name)

        def acquire(self, *args, **kwargs):
            return CM(pool.acquire(*args, **kwargs))

    return Proxy()


@pytest.mark.asyncio(loop_scope="session")
async def test_stored_kyouhansha_handwritten_survives_concurrent_refresh_and_writeback(pool, clean, settings, monkeypatch):
    """线上现状（2026-11-14）：理芽《共犯者》（SJZLAIUBpCxmphbKwge2Bm）的 nijika 手写词已经在库里，
    首句是「月の果てまで逃げ切ってやる」，没有逐字时间。本测试从这份正确手写词开始，
    不先种入「午後9時半に」，也不调用 set_lyrics 把错词改对。

    曲库自带词和外部歌词源同时返回另一首歌的高密度逐字错词，正文含「午後9時半に」。
    普通读取、听歌页、refresh=1 强制刷新和并发重查，resolve_lyrics 的开头始终是
    「月の果てまで逃げ切ってやる」，全文不出现「午後9時半に」。库里的 nijika 手写词不被覆盖、不被缩短。

    后台自动择优写回：正确手写词从头到尾都在库里。查询出发前的读取被挡开，只为逼它拿回错词并写回；
    写回和并发刷新都不能盖掉这份手写词。听歌页拿到的仍是纯文本结构。"""
    from datetime import datetime, timedelta, timezone

    sid = "SJZLAIUBpCxmphbKwge2Bm"
    opening = "月の果てまで逃げ切ってやる"
    wrong_mark = "午後9時半に"
    note = "虹夏写的整首"
    music_media._LYRIC_FLIGHTS.pop(sid, None)
    music_media._UPGRADE_RETRY_AT.pop(sid, None)

    stored = [
        {"t": None, "text": opening},
        {"t": None, "text": "君の細い手を導いて"},
        {"t": None, "text": "共犯者の三行目は手写のまま"},
        {"t": None, "text": "夜を越えてまだ走る"},
    ]
    wrong_texts = [wrong_mark, "ジュブナイルの二行目", "自動で付いた三行目", "自動で付いた四行目"]

    def dense(texts: list[str]) -> list[dict]:
        lines = []
        for i, tx in enumerate(texts):
            words = []
            cursor = 0
            for ch in tx:
                words.append([cursor, 180, ch])
                cursor += 180
            lines.append({"t": 1000 + i * 4000, "text": tx, "d": cursor, "w": words})
        return lines

    dense_wrong = dense(wrong_texts)
    assert dense_wrong[0]["text"] == wrong_mark
    assert all(ln.get("w") and len(ln["w"]) == len(ln["text"]) for ln in dense_wrong)

    hits = {"library": 0, "external": 0}
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_lines(src: list[str]) -> list[dict]:
        out = []
        for i, tx in enumerate(src):
            start = 1000 + i * 5000
            cursor = start
            words = []
            for ch in tx:
                words.append({"startMilliseconds": cursor, "endMilliseconds": cursor + 180, "text": ch})
                cursor += 180
            out.append({"startMilliseconds": start, "endMilliseconds": cursor, "text": tx, "words": words})
        return out

    def cand(lines: list[dict]) -> dict:
        return {
            "source": "x", "id": "1", "title": "共犯者", "artist": "理芽", "album": "CHOCOLATE LIVE4",
            "durationSeconds": 215, "timingKind": "word", "lyricLines": lines, "translationLines": [],
            "romanizationLines": [], "titleScore": 1.0, "artistScore": 1.0,
        }

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId" and q.get("id") == sid:
            hits["library"] += 1
            return gw.ok(lyricsList={"structuredLyrics": [{
                "synced": True,
                "line": [{"start": 1000 + i * 5000, "value": tx} for i, tx in enumerate(wrong_texts)],
            }]})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song={
                "id": sid, "title": "共犯者", "artist": "理芽", "album": "CHOCOLATE LIVE4",
                "albumId": "al-choco4", "duration": 215,
            })
        return orig_gw(req)

    def ext_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/lyrics/resolve":
            hits["external"] += 1
            body = json.loads(req.content)
            cands = [cand(gw_lines(wrong_texts))] if body.get("title") == "共犯者" else []
            return httpx.Response(200, json={
                "schema": "bilimusic-lddc-lyrics-v1", "requestID": body.get("requestID"), "candidates": cands,
            })
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}} if req.url.path == "/api/cloudsearch/pc" else {})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={
        "dev_owner": True, "navidrome_db": "",
        "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token"),
        "music_lddc_url": "http://lddc.test", "music_lddc_token": SecretStr("lddc-test-token"),
    })
    media = httpx.MockTransport(ext_handler)

    class Library:
        async def song(self, song_id):
            return {"id": song_id, "title": "共犯者", "artist": "理芽", "album": "CHOCOLATE LIVE4", "duration": 215}

        async def lyrics(self, _song_id):
            hits["library"] += 1
            return {"synced": True, "lines": dense_wrong}

    async with pool.acquire() as c:
        async with c.transaction():
            await c.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ($1, false, $2, 'nijika', $3, now() - interval '10 days', now() - interval '2 days', 1)""",
                sid, stored, note,
            )
            await c.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
                   VALUES ('so-other-stored-kyouhan', true, $1, 'netease', '别动', now() + interval '20 days', $2)""",
                [{"t": 1000, "text": "别的歌留着"}],
                music_media.LYRICS_FMT,
            )
        before = await c.fetchrow(
            "SELECT source, note, synced, lines, fmt, checked_at, expires_at FROM music_lyrics_cache WHERE song_id=$1",
            sid,
        )

    def assert_page(payload: dict) -> None:
        assert isinstance(payload, dict)
        assert payload["source"] == "nijika" and payload["synced"] is False and payload["note"] == note
        assert payload.get("hidden") is not True
        lines = payload["lines"]
        assert isinstance(lines, list) and [ln["text"] for ln in lines] == [ln["text"] for ln in stored]
        assert lines[0]["text"] == opening
        for ln in lines:
            assert isinstance(ln, dict) and isinstance(ln["text"], str) and ln["text"].strip()
            assert ln["t"] is None and "w" not in ln and "d" not in ln
        assert wrong_mark not in json.dumps(payload, ensure_ascii=False)

    async def assert_db_untouched() -> None:
        async with pool.acquire() as c:
            row = await c.fetchrow(
                "SELECT source, note, synced, lines, fmt, checked_at, expires_at FROM music_lyrics_cache WHERE song_id=$1",
                sid,
            )
            other = await c.fetchrow(
                "SELECT source, note, lines FROM music_lyrics_cache WHERE song_id='so-other-stored-kyouhan'",
            )
        assert row["source"] == "nijika" and row["note"] == note and row["synced"] is False and row["fmt"] == 1
        assert [ln["text"] for ln in row["lines"]] == [ln["text"] for ln in stored]
        assert all("w" not in ln and "d" not in ln for ln in row["lines"])
        assert row["checked_at"] == before["checked_at"] and row["expires_at"] == before["expires_at"]
        assert wrong_mark not in json.dumps(row["lines"], ensure_ascii=False)
        assert other["source"] == "netease" and other["note"] == "别动"
        assert other["lines"] == [{"t": 1000, "text": "别的歌留着"}]

    async def resolve(*, force: bool, recheck: bool = False, use_pool=pool):
        return await music_media.resolve_lyrics(
            use_pool, Library(), sid, settings=conf, media_transport=media,
            external_enabled=True, force=force, recheck=recheck,
        )

    release = asyncio.Event()
    flight: asyncio.Task | None = None
    try:
        with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
            tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
            plain = tc.get(f"/api/music/lyrics/{sid}")
            refreshed = tc.get(f"/api/music/lyrics/{sid}?refresh=1")
        assert plain.status_code == 200 and refreshed.status_code == 200
        assert_page(plain.json())
        assert_page(refreshed.json())
        assert refreshed.json() == plain.json()
        assert hits == {"library": 0, "external": 0}, "已有日文手写词时，普通读取和刷新都不去曲库或外部"

        concurrent = await asyncio.wait_for(asyncio.gather(
            resolve(force=False),
            resolve(force=True),
            resolve(force=True, recheck=True),
            resolve(force=True),
            resolve(force=False),
        ), timeout=5)
        for got in concurrent:
            assert_page(got)
        assert hits == {"library": 0, "external": 0}, "并发重查也不该去拿那份逐字错词"
        await assert_db_untouched()

        seen_flight = {"on": False}
        started = asyncio.Event()

        async def slow_wrong(*_a, **_k):
            hits["external"] += 1
            seen_flight["on"] = True
            started.set()
            await release.wait()
            return {"synced": True, "lines": dense_wrong, "source": "lddc"}, 3, False

        async def empty(*_a, **_k):
            return None, 0, False

        monkeypatch.setattr(music_media, "_fetch_nd_lyrics", slow_wrong)
        monkeypatch.setattr(music_media, "_fetch_netease_lyrics", empty)
        monkeypatch.setattr(music_media, "_fetch_lrclib_lyrics", empty)
        proxy = _hide_lyric_cache_reads_until(pool, sid, seen_flight)
        flight = asyncio.create_task(resolve(force=True, recheck=True, use_pool=proxy))
        await asyncio.wait_for(started.wait(), timeout=5)
        assert hits["library"] >= 1 and hits["external"] >= 1

        async def write_wrong_back():
            await music_media._save_auto_lyrics(
                pool, sid,
                {"synced": True, "lines": dense_wrong, "note": "自动错词"},
                "lddc", datetime.now(timezone.utc), timedelta(days=30),
            )

        beside = await asyncio.wait_for(asyncio.gather(
            resolve(force=False),
            resolve(force=True),
            resolve(force=True, recheck=True),
            write_wrong_back(),
        ), timeout=5)
        for got in beside[:3]:
            assert_page(got)
        await assert_db_untouched()

        release.set()
        written = await asyncio.wait_for(flight, timeout=5)
        assert_page(written)
        await assert_db_untouched()

        again = await asyncio.wait_for(resolve(force=True), timeout=5)
        assert_page(again)
        await assert_db_untouched()
    finally:
        release.set()
        if flight is not None and not flight.done():
            flight.cancel()
        if flight is not None:
            try:
                await flight
            except (asyncio.CancelledError, Exception):
                pass
        music_media._LYRIC_FLIGHTS.pop(sid, None)


@pytest.mark.asyncio(loop_scope="session")
async def test_romaji_handwritten_does_not_beat_japanese_word_timing(pool, clean, settings, monkeypatch):
    """手写的是罗马音、自动来源有同一首歌的日文逐字词：仍按原来的择优，罗马音不压过日文。
    自动来源没有可用的词时，罗马音还留着，不写成空结果。没有手写词的歌不进这条短路。"""
    from pydantic import SecretStr

    sid = "so-roma-hand"
    music_media._LYRIC_FLIGHTS.pop(sid, None)
    music_media._LYRIC_FLIGHTS.pop("so-roma-empty", None)
    roma = [
        {"t": None, "text": "namida iro no sora wo mite"},
        {"t": None, "text": "kimi no koe ga mada nokoru"},
        {"t": None, "text": "yozora ni ukabu tsuki akari"},
    ]
    jp = [
        "涙色の空を見上げて",
        "君の声がまだ残っている",
        "夜空に浮かぶ月の光",
        "一人で歩いたあの道",
    ]
    gw = FakeGateway()
    orig_gw = gw.handler
    songs = {
        sid: {"id": sid, "title": "Namidairo", "artist": "理芽", "album": "CHOCOLATE LIVE3", "albumId": "al-choco", "duration": 222},
        "so-roma-empty": {"id": "so-roma-empty", "title": "Emptyroma", "artist": "理芽", "album": "CHOCOLATE LIVE3", "albumId": "al-choco", "duration": 180},
    }

    def gw_lines(src: list[str]) -> list[dict]:
        out = []
        for i, tx in enumerate(src):
            start = 1000 + i * 5000
            mid = max(1, len(tx) // 2)
            out.append({
                "startMilliseconds": start,
                "endMilliseconds": start + 4000,
                "text": tx,
                "words": [
                    {"startMilliseconds": start, "endMilliseconds": start + 2000, "text": tx[:mid]},
                    {"startMilliseconds": start + 2000, "endMilliseconds": start + 4000, "text": tx[mid:]},
                ],
            })
        return out

    def cand(title: str, lines: list[dict], dur: int) -> dict:
        return {"source": "x", "id": "1", "title": title, "artist": "理芽", "album": "CHOCOLATE LIVE3",
                "durationSeconds": dur, "timingKind": "word", "lyricLines": lines, "translationLines": [],
                "romanizationLines": [], "titleScore": 1.0, "artistScore": 1.0}

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") in songs:
            return gw.ok(song=songs[q["id"]])
        return orig_gw(req)

    def ext_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/lyrics/resolve":
            body = json.loads(req.content)
            if body.get("title") == "Namidairo" and req.url.host == "lddc.test":
                cands = [cand("Namidairo", gw_lines(jp), 222)]
            else:
                cands = []
            return httpx.Response(200, json={"schema": "bilimusic-lddc-lyrics-v1", "requestID": body.get("requestID"), "candidates": cands})
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}} if req.url.path == "/api/cloudsearch/pc" else {})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={
        "dev_owner": True, "navidrome_db": "",
        "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token"),
        "music_lddc_url": "http://lddc.test", "music_lddc_token": SecretStr("lddc-test-token"),
    })
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ($1, false, $2, 'nijika', '罗马音', now() + interval '30 days', $3)""",
            sid, roma, music_media.LYRICS_FMT,
        )
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ('so-roma-empty', false, $1, 'nijika', '留着', now() + interval '30 days', $2)""",
            [{"t": None, "text": "empty romaji line one ab"}, {"t": None, "text": "empty romaji line two cd"}],
            music_media.LYRICS_FMT,
        )
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ('so-other-roma', true, $1, 'netease', '别动', now() + interval '20 days', $2)""",
            [{"t": 1, "text": "别的歌的缓存词"}],
            music_media.LYRICS_FMT,
        )

    with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        # 2026-11-23 Wave G：手写/虹夏写入的歌词一律受保护，不被自动词覆盖（不分日文/英文/罗马音）
        picked = tc.get(f"/api/music/lyrics/{sid}").json()
        assert picked["source"] == "nijika" and picked["note"] == "罗马音"
        assert "namida" in json.dumps(picked, ensure_ascii=False)

        kept = tc.get("/api/music/lyrics/so-roma-empty").json()
        assert kept["source"] == "nijika" and kept["note"] == "留着"
        assert [ln["text"] for ln in kept["lines"]] == ["empty romaji line one ab", "empty romaji line two cd"]

    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT source, lines FROM music_lyrics_cache WHERE song_id=$1", sid)
        empty = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id='so-roma-empty'")
        other = await c.fetchrow("SELECT source, lines, note FROM music_lyrics_cache WHERE song_id='so-other-roma'")
    assert row["source"] == "nijika"
    assert empty["source"] == "nijika" and empty["note"] == "留着"
    assert empty["lines"][0]["text"] == "empty romaji line one ab"
    assert other["source"] == "netease" and other["note"] == "别动" and other["lines"] == [{"t": 1, "text": "别的歌的缓存词"}]


@pytest.mark.asyncio(loop_scope="session")
async def test_lyrics_api_returns_handwritten_japanese_over_denser_romaji(pool, clean, settings, monkeypatch):
    """2026-11-14：理芽《Namidairo》自动匹配到罗马音逐字词。手写的日文（source=nijika）必须原样返回，
    不跟逐字更密的罗马音择优，刷新、过期、曲库里另有一份罗马音也不换。没有手写词时仍是逐字覆盖最多的那份。
    改掉或删掉手写词后，下一次取词立刻变，不等缓存过期。别的歌已经缓存的词不动。"""
    from pydantic import SecretStr

    sid = "so-namida"
    roma = [
        "namida iro no sora wo mite",
        "kimi no koe ga mada nokoru",
        "yozora ni ukabu tsuki akari",
        "hitori de aruita ano michi",
        "wasurenai yo ano yakusoku",
        "namida wo fuite mata aruku",
        "ashita e tsuzuku kono uta",
        "kimi to mita ano namidairo",
    ]
    jp = [
        {"t": 12000, "text": "涙色の空を見上げて"},
        {"t": 18000, "text": "君の声がまだ残っている"},
        {"t": 24000, "text": "夜空に浮かぶ月の光"},
        {"t": 30000, "text": "一人で歩いたあの道"},
        {"t": 36000, "text": "忘れないよあの約束"},
        {"t": 42000, "text": "涙を拭いてまた歩く"},
    ]

    def gw_lines(src: list[str], *, words: bool, shift: int = 0, half: bool = False) -> list[dict]:
        out = []
        for i, tx in enumerate(src):
            start = 1000 + i * 5000 + shift
            ln: dict = {"startMilliseconds": start, "endMilliseconds": start + 4000, "text": tx}
            if words and not (half and i % 2):
                ln["words"] = [
                    {"startMilliseconds": start, "endMilliseconds": start + 2000, "text": tx[:5]},
                    {"startMilliseconds": start + 2000, "endMilliseconds": start + 4000, "text": tx[5:]},
                ]
            out.append(ln)
        return out

    def cand(lines: list[dict], kind: str) -> dict:
        return {"source": "x", "id": "1", "title": "Namidairo", "artist": "理芽", "album": "CHOCOLATE LIVE3",
                "durationSeconds": 222, "timingKind": kind, "lyricLines": lines, "translationLines": [],
                "romanizationLines": [], "titleScore": 1.0, "artistScore": 1.0}

    library = {"on": False}
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            gw.calls.append((method, q))
            if library["on"] and q.get("id") == sid:
                return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": [{"start": 1000 + i * 5000, "value": tx} for i, tx in enumerate(roma)]}]})
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song={"id": sid, "title": "Namidairo", "artist": "理芽", "album": "CHOCOLATE LIVE3", "albumId": "al-choco", "duration": 222})
        return orig_gw(req)

    calls: list[str] = []

    def ext_handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.url.host}{req.url.path}")
        if req.url.path == "/v1/lyrics/resolve":
            body = json.loads(req.content)
            if req.url.host == "lddc.test":
                cands = [cand(gw_lines(roma, words=True), "word")]
            elif req.url.host == "lyrics.test":
                cands = [cand(gw_lines(roma, words=True, shift=400, half=True), "word")]
            else:
                cands = []
            return httpx.Response(200, json={"schema": "bilimusic-lddc-lyrics-v1", "requestID": body["requestID"], "candidates": cands})
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}} if req.url.path == "/api/cloudsearch/pc" else {})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext_handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    conf = settings.model_copy(update={
        "dev_owner": True, "navidrome_db": "",
        "music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token"),
        "music_lddc_url": "http://lddc.test", "music_lddc_token": SecretStr("lddc-test-token"),
    })
    async with pool.acquire() as c:
        nijika_key = await create_key(c, "nijika-namida", ["nijika"])
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ('so-other-lyric', true, $1, 'netease', '别动', now() + interval '20 days', $2)""",
            [{"t": 1, "text": "别的歌的缓存词"}],
            music_media.LYRICS_FMT,
        )

    with TestClient(server.build_app(conf), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        picked = tc.get(f"/api/music/lyrics/{sid}").json()
        assert picked["synced"] is True and picked["source"] == "lddc"
        assert [ln["text"] for ln in picked["lines"]] == roma
        assert all(ln.get("w") for ln in picked["lines"]), "没有手写词：同一份罗马音里逐字覆盖最多的那份做底"
        assert "涙" not in json.dumps(picked, ensure_ascii=False)
        n = len(calls)
        assert tc.get(f"/api/music/lyrics/{sid}").json()["lines"] == picked["lines"] and len(calls) == n, "自动结果仍走缓存"

        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics", "song_id": sid, "lyrics": jp, "note": "日文原词",
        })
        assert st == "ok" and out["ok"] is True and out["source"] == "nijika"
        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown["source"] == "nijika" and shown["note"] == "日文原词" and shown["synced"] is True
        assert shown["lines"] == out["lines"]
        assert [ln["text"] for ln in shown["lines"]] == [row["text"] for row in jp]
        assert not any(ln.get("w") for ln in shown["lines"])
        assert len(calls) == n, "手写词不触发自动来源"

        refreshed = tc.get(f"/api/music/lyrics/{sid}?refresh=1").json()
        assert refreshed["lines"] == shown["lines"] and refreshed["source"] == "nijika" and len(calls) == n

        jp2 = [dict(jp[0], text="涙色の空を、もう一度"), *jp[1:]]
        st2, out2 = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics", "song_id": sid, "lyrics": jp2, "note": "改过的日文",
        })
        assert st2 == "ok" and out2["lines"][0]["text"] == "涙色の空を、もう一度"
        updated = tc.get(f"/api/music/lyrics/{sid}").json()
        assert updated["source"] == "nijika" and updated["note"] == "改过的日文"
        assert updated["lines"] == out2["lines"] and len(calls) == n, "改完下一次取词就是新的，不等缓存过期"

        await pool.execute("UPDATE music_lyrics_cache SET expires_at = now() - interval '2 days' WHERE song_id=$1", sid)
        expired = tc.get(f"/api/music/lyrics/{sid}").json()
        assert expired["lines"][0]["text"] == "涙色の空を、もう一度" and expired["source"] == "nijika" and len(calls) == n, "手写词过期了也不放回择优"

        lib_before = sum(1 for method, _q in gw.calls if method == "getLyricsBySongId")
        library["on"] = True
        with_library = tc.get(f"/api/music/lyrics/{sid}?refresh=1").json()
        assert with_library["lines"] == updated["lines"] and with_library["source"] == "nijika"
        assert sum(1 for method, _q in gw.calls if method == "getLyricsBySongId") == lib_before
        assert len(calls) == n, "曲库里的罗马音也不能把日文换掉"

        await pool.execute("DELETE FROM music_lyrics_cache WHERE song_id=$1", sid)
        restored = tc.get(f"/api/music/lyrics/{sid}").json()
        assert restored["source"] == "lddc" and [ln["text"] for ln in restored["lines"]] == roma
        assert all(ln.get("w") for ln in restored["lines"])
        assert len(calls) > n, "删掉手写词后下一次立刻重新择优，不等原来的缓存过期"

    async with pool.acquire() as c:
        other = await c.fetchrow("SELECT source, lines, note, fmt FROM music_lyrics_cache WHERE song_id='so-other-lyric'")
    assert other["source"] == "netease" and other["note"] == "别动" and other["fmt"] == music_media.LYRICS_FMT
    assert other["lines"] == [{"t": 1, "text": "别的歌的缓存词"}]


@pytest.mark.asyncio(loop_scope="session")
async def test_inflight_lyric_resolve_keeps_then_drops_handwritten_japanese(pool, clean, settings, monkeypatch):
    """自动查询还在飞的时候写上日文，写回不能盖掉它；查询收尾就要读到最新一份。
    删掉之后，这次若还没写回，以及下一次取词，都立刻回到自动择优，不把刚删的日文再交出来。"""
    from pydantic import SecretStr

    sid = "so-namida-race"
    roma = [f"namida iro romaji line {i} abcdef" for i in range(8)]
    library_lines = [{"t": 1000 + i * 4000, "text": tx, "d": 3000, "w": [[0, 1500, tx[:8]], [1500, 1500, tx[8:]]]} for i, tx in enumerate(roma)]
    roma_doc = {"synced": True, "lines": library_lines, "source": "nd-lyrics"}
    jp_v1 = [{"t": 12000, "text": "涙色の第一版歌词甲乙丙"}, {"t": 18000, "text": "第二行还是日文"}]
    jp_v2 = [{"t": 12000, "text": "涙色の改过之后的一句"}, {"t": 18000, "text": "第二行还是日文"}]
    music_media._LYRIC_FLIGHTS.pop(sid, None)
    music_media._UPGRADE_RETRY_AT.pop(sid, None)
    release = asyncio.Event()
    started = asyncio.Event()
    fetches = {"n": 0}

    async def slow_nd(*_a, **_k):
        fetches["n"] += 1
        started.set()
        await release.wait()
        return roma_doc, 2, False

    async def empty(*_a, **_k):
        return None, 0, False

    class Client:
        async def song(self, song_id):
            return {"id": song_id, "title": "Namidairo", "artist": "理芽", "album": "CHOCOLATE LIVE3", "duration": 222}

        async def lyrics(self, _song_id):
            return {"synced": True, "lines": library_lines}

    monkeypatch.setattr(music_media, "_fetch_nd_lyrics", slow_nd)
    monkeypatch.setattr(music_media, "_fetch_netease_lyrics", empty)
    monkeypatch.setattr(music_media, "_fetch_lrclib_lyrics", empty)
    conf = settings.model_copy(update={"music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token")})
    await pool.execute(
        """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
           VALUES ('so-other-race', true, $1, 'netease', '别动', now() + interval '20 days', $2)""",
        [{"t": 1, "text": "另一首别动"}],
        music_media.LYRICS_FMT,
    )

    task = asyncio.create_task(music_media.resolve_lyrics(pool, Client(), sid, settings=conf, external_enabled=True))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        await music_media.set_cached_lyrics(pool, sid, jp_v1, note="第一版")
        await music_media.set_cached_lyrics(pool, sid, jp_v2, note="改过的日文")
        release.set()
        got = await asyncio.wait_for(task, timeout=5)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        music_media._LYRIC_FLIGHTS.pop(sid, None)

    assert fetches["n"] == 1
    assert got["source"] == "nijika" and got["note"] == "改过的日文"
    assert [ln["text"] for ln in got["lines"]] == ["涙色の改过之后的一句", "第二行还是日文"]
    assert not any(ln.get("w") for ln in got["lines"])
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id=$1", sid)
    assert row["source"] == "nijika" and row["note"] == "改过的日文"
    assert row["lines"][0]["text"] == "涙色の改过之后的一句"

    await pool.execute("DELETE FROM music_lyrics_cache WHERE song_id=$1", sid)
    release.clear()
    started.clear()
    task2 = asyncio.create_task(music_media.resolve_lyrics(pool, Client(), sid, settings=conf, external_enabled=True))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        await music_media.set_cached_lyrics(pool, sid, jp_v2, note="改过的日文")
        await pool.execute("DELETE FROM music_lyrics_cache WHERE song_id=$1", sid)
        release.set()
        dropped = await asyncio.wait_for(task2, timeout=5)
    finally:
        release.set()
        if not task2.done():
            task2.cancel()
            try:
                await task2
            except asyncio.CancelledError:
                pass
        music_media._LYRIC_FLIGHTS.pop(sid, None)

    assert fetches["n"] == 2
    assert dropped["source"] != "nijika"
    assert "涙" not in json.dumps(dropped, ensure_ascii=False)
    assert dropped["lines"][0]["text"] == roma[0]
    async with pool.acquire() as c:
        auto = await c.fetchrow("SELECT source, lines FROM music_lyrics_cache WHERE song_id=$1", sid)
        other = await c.fetchrow("SELECT source, lines, note FROM music_lyrics_cache WHERE song_id='so-other-race'")
    assert auto["source"] != "nijika" and auto["lines"][0]["text"] == roma[0]
    assert other["source"] == "netease" and other["note"] == "别动" and other["lines"] == [{"t": 1, "text": "另一首别动"}]


@pytest.mark.asyncio(loop_scope="session")
async def test_inflight_halfwidth_katakana_handwritten_is_not_overwritten(pool, clean, settings, monkeypatch):
    """仅含半角假名「ｷﾐ」的手写正文，读取时已经算日文。自动查询进行中写上它，写回不能盖掉。
    没有逐句时间就按纯文本交回去。"""
    from datetime import datetime, timedelta, timezone
    from pydantic import SecretStr

    sid = "so-hw-kana"
    music_media._LYRIC_FLIGHTS.pop(sid, None)
    music_media._UPGRADE_RETRY_AT.pop(sid, None)
    auto_lines = [{"t": 1000 + i * 4000, "text": f"自動で付いた第{i}行", "d": 3000, "w": [[0, 3000, f"自動で付いた第{i}行"]]} for i in range(4)]
    release = asyncio.Event()
    started = asyncio.Event()
    fetches = {"n": 0}

    async def slow_nd(*_a, **_k):
        fetches["n"] += 1
        started.set()
        await release.wait()
        return {"synced": True, "lines": auto_lines, "source": "nd-lyrics"}, 2, False

    async def empty(*_a, **_k):
        return None, 0, False

    class Client:
        async def song(self, song_id):
            return {"id": song_id, "title": "Kimi", "artist": "理芽", "album": "CHOCOLATE LIVE3", "duration": 180}

        async def lyrics(self, _song_id):
            return {"synced": True, "lines": auto_lines}

    monkeypatch.setattr(music_media, "_fetch_nd_lyrics", slow_nd)
    monkeypatch.setattr(music_media, "_fetch_netease_lyrics", empty)
    monkeypatch.setattr(music_media, "_fetch_lrclib_lyrics", empty)
    conf = settings.model_copy(update={"music_lyrics_url": "http://lyrics.test", "music_lyrics_token": SecretStr("gateway-test-token")})

    task = asyncio.create_task(music_media.resolve_lyrics(pool, Client(), sid, settings=conf, external_enabled=True))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        await music_media.set_cached_lyrics(pool, sid, [{"text": "ｷﾐ"}], note="半角")
        shown = await music_media._read_manual_lyrics(pool, sid)
        assert shown is not None and shown["synced"] is False and shown["note"] == "半角"
        assert shown["lines"] == [{"t": None, "text": "ｷﾐ"}]
        release.set()
        got = await asyncio.wait_for(task, timeout=5)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        music_media._LYRIC_FLIGHTS.pop(sid, None)

    assert fetches["n"] == 1
    assert got["source"] == "nijika" and got["note"] == "半角" and got["synced"] is False
    assert got["lines"] == [{"t": None, "text": "ｷﾐ"}]
    assert "自動" not in json.dumps(got, ensure_ascii=False)
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT source, note, synced, lines FROM music_lyrics_cache WHERE song_id=$1", sid)
    assert row["source"] == "nijika" and row["note"] == "半角" and row["synced"] is False
    assert row["lines"][0]["text"] == "ｷﾐ"
    # 写回如果用整段 JSON 的窄范围，这一行会被自动词盖掉。再写一次确认谓词本身也不让。
    await music_media._save_auto_lyrics(
        pool, sid,
        {"synced": True, "lines": auto_lines, "note": "自动"},
        "lddc", datetime.now(timezone.utc), timedelta(days=1),
    )
    async with pool.acquire() as c:
        again = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id=$1", sid)
    assert again["source"] == "nijika" and again["note"] == "半角" and again["lines"][0]["text"] == "ｷﾐ"


@pytest.mark.asyncio(loop_scope="session")
async def test_auto_writeback_matches_read_japanese_body_rule(pool, clean):
    """2026-11-23 Wave G：不再按日文字符集过滤，所有非空人工/虹夏录入的歌词写回与读取一律受保护。"""
    from datetime import datetime, timedelta, timezone

    ext_lines = [{"t": None, "text": "\u3400\u4dbf"}]
    sub_lines = [{"t": None, "text": "kimi no uta romaji", "sub": "君の歌"}]
    assert music_media.manual_lyric_payload({"synced": False, "source": "nijika", "note": "扩展", "lines": ext_lines}) is not None
    assert music_media.manual_lyric_payload({"synced": False, "source": "nijika", "note": "罗马音", "lines": sub_lines}) is not None
    await music_media.set_cached_lyrics(pool, "so-ext-a", ext_lines, note="扩展")
    await music_media.set_cached_lyrics(pool, "so-sub-roma", sub_lines, note="罗马音")
    now = datetime.now(timezone.utc)
    auto = {"synced": True, "lines": [{"t": 1000, "text": "自动盖上来的一句"}], "note": "自动"}
    await music_media._save_auto_lyrics(pool, "so-ext-a", auto, "lddc", now, timedelta(days=1))
    await music_media._save_auto_lyrics(pool, "so-sub-roma", auto, "lddc", now, timedelta(days=1))
    async with pool.acquire() as c:
        ext = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id='so-ext-a'")
        sub = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id='so-sub-roma'")
    assert ext["source"] == "nijika" and ext["note"] == "扩展" and ext["lines"][0]["text"] == "\u3400\u4dbf"
    assert sub["source"] == "nijika" and sub["note"] == "罗马音" and sub["lines"][0]["text"] == "kimi no uta romaji"


def _lyrics_insert_proxy(pool, song_id: str, plant):
    """包一层连接池：这首的歌词 INSERT 真正执行前，用另一条连接先跑 plant。卡住写回语句前面的空档。"""
    armed = {"on": True}

    class Wrap:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        async def execute(self, query, *args, timeout=None):
            if (
                armed["on"]
                and isinstance(query, str)
                and "INSERT INTO music_lyrics_cache" in query
                and args
                and args[0] == song_id
            ):
                armed["on"] = False
                await plant()
            return await self._inner.execute(query, *args, timeout=timeout)

    class CM:
        def __init__(self, inner):
            self._cm = inner

        async def __aenter__(self):
            return Wrap(await self._cm.__aenter__())

        async def __aexit__(self, exc_type, exc, tb):
            return await self._cm.__aexit__(exc_type, exc, tb)

    class Proxy:
        def __getattr__(self, name):
            return getattr(pool, name)

        def acquire(self, *args, **kwargs):
            return CM(pool.acquire(*args, **kwargs))

    return Proxy()


@pytest.mark.asyncio(loop_scope="session")
async def test_empty_result_keeps_romaji_written_in_the_save_window(pool, clean, settings, monkeypatch):
    """空结果的写回和「有没有非空手写词」是同一条语句。
    语句执行前刚落库的罗马音不能被空行盖掉：只保护日文的条件会在这个空档里把它收成空结果。
    没有手写词的歌仍然写成没找到。"""
    sid = "so-empty-window"
    plain = "so-empty-plain"
    music_media._LYRIC_FLIGHTS.pop(sid, None)
    music_media._LYRIC_FLIGHTS.pop(plain, None)
    roma = [
        {"t": None, "text": "madobe no romaji line one"},
        {"t": None, "text": "second romaji line stays"},
    ]

    async def empty(*_a, **_k):
        return None, 0, False

    class Client:
        async def song(self, song_id):
            return {"id": song_id, "title": "Emptywindow", "artist": "理芽", "album": "A", "duration": 180}

        async def lyrics(self, _song_id):
            return {"synced": False, "lines": []}

    monkeypatch.setattr(music_media, "_fetch_nd_lyrics", empty)
    monkeypatch.setattr(music_media, "_fetch_netease_lyrics", empty)
    monkeypatch.setattr(music_media, "_fetch_lrclib_lyrics", empty)

    async def plant():
        async with real_acquire() as conn:
            await conn.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ($1, false, $2, 'nijika', '罗马音', now(), now() + interval '30 days', $3)""",
                sid, roma, music_media.LYRICS_FMT,
            )

    real_acquire = pool.acquire
    watched = _lyrics_insert_proxy(pool, sid, plant)
    try:
        missed = await music_media.resolve_lyrics(watched, Client(), plain, settings=settings, external_enabled=True)
        kept = await music_media.resolve_lyrics(watched, Client(), sid, settings=settings, external_enabled=True)
    finally:
        music_media._LYRIC_FLIGHTS.pop(sid, None)
        music_media._LYRIC_FLIGHTS.pop(plain, None)

    assert missed["lines"] == [] and missed.get("source") in ("miss", "error", None)
    assert kept["source"] == "nijika" and kept["note"] == "罗马音"
    assert [ln["text"] for ln in kept["lines"]] == [ln["text"] for ln in roma]
    async with pool.acquire() as c:
        empty = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id=$1", plain)
        row = await c.fetchrow("SELECT source, note, lines FROM music_lyrics_cache WHERE song_id=$1", sid)
    assert empty["source"] == "miss" and empty["lines"] == []
    assert row["source"] == "nijika" and row["note"] == "罗马音"
    assert [ln["text"] for ln in row["lines"]] == [ln["text"] for ln in roma]


@pytest.mark.asyncio(loop_scope="session")
async def test_music_whole_library_lists_and_playlist_editing(client, pool):
    """2026-11-12 新空间听歌页要翻得到整个曲库、管得了歌单：全部专辑（排序、翻页）、歌手、全部歌曲；
    歌单新建、改名、加歌（不重复加）、移出（位置对不上不动）、删除；她带歌用的那张不让改名不让删。"""
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    al = client.get("/api/music/albums", params={"sort": "name", "size": 1}).json()
    assert al["albums"][0]["id"] == "al1" and al["next"] == 1                                # 这一页满了：还有下一页
    assert client.get("/api/music/albums", params={"sort": "name", "size": 1, "offset": 1}).json() == {"albums": [], "next": None}
    asked = [c[1] for c in client.gw.calls if c[0] == "getAlbumList2"][-2]
    assert asked["type"] == "alphabeticalByName" and asked["size"] == "1"
    client.get("/api/music/albums", params={"sort": "year"})
    by_year = [c[1] for c in client.gw.calls if c[0] == "getAlbumList2"][-1]
    assert by_year["type"] == "byYear" and by_year["fromYear"] == "2100" and by_year["toYear"] == "1900"
    client.get("/api/music/albums", params={"sort": "乱写的"})
    assert [c[1] for c in client.gw.calls if c[0] == "getAlbumList2"][-1]["type"] == "recent"   # 不认识的排序按最近在听
    assert client.get("/api/music/artists").json()["artists"] == [{"id": "ar1", "name": "結束バンド", "albumCount": 1, "coverArt": "ar-ar1", "starred": False}]
    so = client.get("/api/music/songs", params={"size": 2, "sort": "name"}).json()
    assert so["sort"] == "name" and so["total"] == FakeGateway.LIBRARY_TOTAL and len(so["songs"]) == 2 and so["next"] == 2
    assert "/secret/" not in json.dumps(so) and "playCount" not in so["songs"][0]
    tail = client.get("/api/music/songs", params={"size": 2, "offset": FakeGateway.LIBRARY_TOTAL, "sort": "name"}).json()
    assert tail["songs"] == [] and tail["next"] is None and tail["total"] == FakeGateway.LIBRARY_TOTAL

    assert client.post("/api/music/playlists", json={"name": "   "}, headers=client.h).status_code == 400
    made = client.post("/api/music/playlists", json={"name": "  傍晚  听 ", "song_ids": ["so1"]}, headers=client.h).json()
    pid = made["playlist"]["id"]
    assert made["playlist"]["name"] == "傍晚 听" and made["added"] == 1 and pid in client.gw.playlists
    edit = lambda body: client.post(f"/api/music/playlist/{pid}", json=body, headers=client.h)
    assert edit({"add": ["so1", "so2"]}).json()["added"] == 1                                 # 已经在里面的不重复加
    assert [s["id"] for s in client.get(f"/api/music/playlist/{pid}").json()["songs"]] == ["so1", "so2"]
    # 持久排序：带完整顺序版本，一次原生重排，服务端回读确认；重复歌曲也按整列顺序核对，不看单个 ID。
    client.gw.playlists[pid]["entries"] = ["so1", "so2", "so1"]
    before = client.get(f"/api/music/playlist/{pid}").json()["songs"]
    order_hash = music.playlist_order_hash(before)
    moved = edit({"move": {"from": 0, "to": 2, "song_id": "so1", "order_hash": order_hash}}).json()
    assert moved == {"ok": True, "moved": True, "verified": True, "conflict": False}
    assert client.gw.playlists[pid]["entries"] == ["so2", "so1", "so1"]
    assert client.gw.calls.count(("nativePlaylistMove", {"playlistId": pid, "from": 1, "insert_before": 3})) == 1
    assert [s["id"] for s in client.get(f"/api/music/playlist/{pid}").json()["songs"]] == ["so2", "so1", "so1"]
    stale = edit({"move": {"from": 0, "to": 2, "song_id": "so1", "order_hash": order_hash}}).json()
    assert stale["moved"] is False and stale["conflict"] is True
    assert client.gw.calls.count(("nativePlaylistMove", {"playlistId": pid, "from": 1, "insert_before": 3})) == 1   # 顺序版本对不上不重发
    client.gw.playlists[pid]["entries"] = ["so1", "so2"]
    assert edit({"remove": {"index": 0, "song_id": "so2"}}).json()["removed"] is False        # 那个位置上不是这首：不动
    assert edit({"remove": {"index": 1, "song_id": "so2"}}).json()["removed"] is True
    assert client.gw.playlists[pid]["entries"] == ["so1"]
    assert edit({"name": "夜里写东西"}).json()["name"] == "夜里写东西" and client.gw.playlists[pid]["name"] == "夜里写东西"
    assert "夜里写东西" in [p["name"] for p in client.get("/api/music").json()["home"]["playlists"]]
    assert client.delete(f"/api/music/playlist/{pid}", headers=client.h).json() == {"ok": True} and pid not in client.gw.playlists
    # 她带歌用的歌单：不让改名、不让删
    client.gw.playlists["pl-b"] = {"name": "虹夏带来的", "entries": ["so1"]}
    assert client.post("/api/music/playlist/pl-b", json={"name": "别的名字"}, headers=client.h).status_code == 409
    assert client.delete("/api/music/playlist/pl-b", headers=client.h).status_code == 409 and "pl-b" in client.gw.playlists
    async with pool.acquire() as c:
        acts = [r["action"] for r in await c.fetch("SELECT action FROM audit_log WHERE action LIKE 'music_playlist_%' ORDER BY id")]
    assert acts.count("music_playlist_create") == 1 and acts.count("music_playlist_delete") == 1 and acts.count("music_playlist_edit") >= 4


@pytest.mark.asyncio(loop_scope="session")
async def test_hidden_lyrics_survive_refresh_manual_replacement_and_restore(client, pool):
    client.post('/api/music/config', json={'url': 'http://127.0.0.1:4535', 'user': 'demo_user', 'password': PASSWORD}, headers=client.h).raise_for_status()
    original = client.get('/api/music/lyrics/so1').json()
    assert original['synced'] and original['lines']
    url = '/api/music/lyrics/so1/visibility'
    assert client.post(url, json={'hidden': 'false'}, headers=client.h).status_code == 400
    for _ in range(2):  # 重复点击幂等
        assert client.post(url, json={'hidden': True}, headers=client.h).json()['hidden'] is True
    calls = len(client.gw.calls)
    for suffix in ('', '?refresh=1'):
        assert client.get('/api/music/lyrics/so1' + suffix).json() == {'hidden': True, 'lines': [], 'synced': False}
    assert len(client.gw.calls) == calls, '隐藏后不能重新抓取错词'
    assert client.get('/api/music/lyrics/so2').json()['lines'], '不能影响别的歌'
    # 虹夏显式写入新词（与用户从候选里挑一份 choose_lyrics 同口径）：写入并自动解除隐藏，避免用户请虹夏换词后仍卡在隐藏态
    await music_media.set_cached_lyrics(pool, 'so1', '[00:01.00]第一行正确歌词\n[00:06.00]第二行正确歌词\n[00:10.00]第三行正确歌词')
    restored = client.get('/api/music/lyrics/so1?refresh=1').json()
    assert restored['lines'][0]['text'] == '第一行正确歌词' and not restored.get('hidden')
    # 手动再次隐藏与恢复同样可用，且隐藏不删原件（含曲库直接取得的歌词）。
    assert client.post(url, json={'hidden': True}, headers=client.h).json()['hidden'] is True
    assert client.get('/api/music/lyrics/so1?refresh=1').json()['hidden'] is True
    assert client.post(url, json={'hidden': False}, headers=client.h).json()['hidden'] is False
    assert client.get('/api/music/lyrics/so1').json()['lines'][0]['text'] == '第一行正确歌词'
    client.post('/api/music/lyrics/so2/visibility', json={'hidden': True}, headers=client.h).raise_for_status()
    client.post('/api/music/lyrics/so2/visibility', json={'hidden': False}, headers=client.h).raise_for_status()
    assert client.get('/api/music/lyrics/so2').json()['lines'] == original['lines']


def test_song_list_page_helpers():
    """翻页、洗牌和「同一页不要接第二次」是纯函数，node 里跑，不依赖浏览器。"""
    import subprocess
    from pathlib import Path

    r = subprocess.run(["node", "--test", str(Path(__file__).parent / "test_music_library_list.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def _song_library(path, *, annotation: bool) -> None:
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE media_file (
        id TEXT PRIMARY KEY, path TEXT, title TEXT, artist TEXT, artist_id TEXT, album TEXT, album_id TEXT,
        duration REAL, track_number INTEGER, year INTEGER, suffix TEXT, bit_rate INTEGER, created_at TEXT,
        play_count INTEGER DEFAULT 0, starred INTEGER DEFAULT 0, missing INTEGER DEFAULT 0)""")
    db.execute("CREATE TABLE user (id TEXT PRIMARY KEY, user_name TEXT)")
    db.execute("INSERT INTO user VALUES ('uid-demo_user', 'demo_user'), ('uid-other', 'someone')")
    if annotation:
        db.execute("""CREATE TABLE annotation (
            user_id TEXT, item_id TEXT, item_type TEXT, play_count INTEGER, starred INTEGER)""")
    db.commit()
    db.close()


def test_library_songs_pages_every_track_and_changes_with_the_sort(tmp_path):
    """本地曲库要能按页翻完，而不是永远头 100 首。洗牌看种子；最近加入、常听、按名称各排各的。缺的歌、文件路径不出去。"""
    path = tmp_path / "nd.db"
    _song_library(path, annotation=True)
    db = sqlite3.connect(path)
    rows = [
        ("a", "/secret/a.flac", "Beta", "甲", "2020-01-01T00:00:00Z", 0),
        ("b", "/secret/b.flac", "alpha", "乙", "2024-05-01T00:00:00Z", 0),
        ("c", "/secret/c.flac", "常听", "丙", "2021-01-01T00:00:00Z", 0),
        ("d", "/secret/d.flac", "新的", "丁", "2026-11-01T00:00:00Z", 0),
        ("e", "/secret/e.flac", "gamma", "戊", "2019-01-01T00:00:00Z", 0),
        ("gone", "/secret/gone.flac", "不该出现", "己", "2026-12-01T00:00:00Z", 1),
    ]
    for i in range(40):
        rows.append((f"n{i:02d}", f"/secret/n{i}.flac", f"歌{i:03d}", "群", "2022-06-01T00:00:00Z", 0))
    db.executemany("INSERT INTO media_file (id, path, title, artist, created_at, missing) VALUES (?,?,?,?,?,?)", rows)
    # 播放次数在本人的 annotation 上。别人把 b 听了 999 次，不能因此排到常听的第一。
    db.executemany("INSERT INTO annotation (user_id, item_id, item_type, play_count, starred) VALUES (?,?,?,?,?)", [
        ("uid-demo_user", "a", "media_file", 5, 1),
        ("uid-demo_user", "b", "media_file", 1, 0),
        ("uid-demo_user", "c", "media_file", 20, 0),
        ("uid-other", "b", "media_file", 999, 0),
        ("uid-other", "c", "media_file", 0, 0),
    ])
    db.commit()
    db.close()

    def page(offset, size, sort, seed=1):
        got = music.library_songs(str(path), "demo_user", offset, size, sort, seed)
        assert got is not None
        return got

    assert music.library_songs(str(tmp_path / "missing.db"), "demo_user", 0, 10, "name", 1) is None
    assert not (tmp_path / "missing.db").exists()
    bare = tmp_path / "bare.db"
    db = sqlite3.connect(bare)
    db.execute("CREATE TABLE note (id TEXT)")
    db.commit()
    db.close()
    assert music.library_songs(str(bare), "demo_user", 0, 10, "name", 1) is None

    first = page(0, 10, "name")
    assert first["total"] == 45 and first["next"] == 10 and first["sort"] == "name"
    assert [s["id"] for s in first["songs"][:5]] == ["b", "a", "e", "c", "d"]   # alpha Beta gamma 常听 新的
    assert first["songs"][1]["starred"] is True and first["songs"][0]["starred"] is False
    assert "path" not in first["songs"][0] and "playCount" not in first["songs"][0] and "/secret/" not in json.dumps(first)
    ids: list[str] = []
    offset = 0
    while True:
        got = page(offset, 10, "name")
        ids.extend(s["id"] for s in got["songs"])
        if got["next"] is None:
            break
        offset = got["next"]
    assert len(ids) == 45 and len(set(ids)) == 45 and "gone" not in ids
    assert page(100, 10, "name")["songs"] == [] and page(100, 10, "name")["next"] is None
    assert [s["id"] for s in page(0, 1, "newest")["songs"]] == ["d"]
    assert [s["id"] for s in page(0, 2, "frequent")["songs"]] == ["c", "a"]
    assert page(0, 10, "nope")["songs"] == page(0, 10, "name")["songs"]

    same = page(0, 20, "random", 7)
    assert [s["id"] for s in page(0, 20, "random", 7)["songs"]] == [s["id"] for s in same["songs"]]
    rest = page(20, 20, "random", 7)
    assert set(s["id"] for s in same["songs"]).isdisjoint(s["id"] for s in rest["songs"])
    shuffled = [s["id"] for s in page(0, 45, "random", 7)["songs"]]
    assert shuffled != [s["id"] for s in page(0, 45, "random", 8)["songs"]]
    assert set(shuffled) == set(ids)

    # 没有 annotation 表时，常听用 media_file 自己的播放次数
    flat = tmp_path / "flat.db"
    _song_library(flat, annotation=False)
    db = sqlite3.connect(flat)
    db.executemany("INSERT INTO media_file (id, title, play_count, created_at) VALUES (?,?,?,?)", [
        ("old", "旧", 1, "2020-01-01T00:00:00Z"),
        ("hot", "热", 8, "2021-01-01T00:00:00Z"),
    ])
    db.commit()
    db.close()
    flat_page = music.library_songs(str(flat), "demo_user", 0, 10, "frequent", 1)
    assert flat_page is not None and [s["id"] for s in flat_page["songs"]] == ["hot", "old"]


@pytest.mark.asyncio(loop_scope="session")
async def test_music_songs_sort_page_and_total(client):
    """走 Subsonic 时也要能翻完、按最近加入和常听排，并且换一批不是同一批。offset 被服务端忽略时停住，不把同一页无限接上。"""
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    newest = client.get("/api/music/songs", params={"sort": "newest", "size": 1}).json()
    assert newest["songs"][0]["id"] == "so-new" and newest["total"] == FakeGateway.LIBRARY_TOTAL and newest["sort"] == "newest"
    frequent = client.get("/api/music/songs", params={"sort": "frequent", "size": 1}).json()
    assert frequent["songs"][0]["id"] == "so-hot" and frequent["next"] == 1
    titles, ids, offset = [], [], 0
    while True:
        got = client.get("/api/music/songs", params={"sort": "name", "size": 80, "offset": offset}).json()
        assert got["total"] == 250 and got["sort"] == "name"
        titles.extend(s["title"] for s in got["songs"])
        ids.extend(s["id"] for s in got["songs"])
        if got["next"] is None:
            break
        assert got["next"] > offset
        offset = got["next"]
    assert titles == sorted(titles, key=str.casefold) and len(ids) == 250 and len(set(ids)) == 250
    assert "青春コンプレックス" in titles and "新来的一首" in titles and "/secret/" not in json.dumps(titles)
    one = client.get("/api/music/songs", params={"sort": "random", "seed": 3, "size": 4}).json()
    two = client.get("/api/music/songs", params={"sort": "random", "seed": 9, "size": 4}).json()
    assert one["next"] is None and one["total"] == 250 and one["songs"][0]["title"] == "洗牌3-0"
    assert two["songs"][0]["title"] == "洗牌9-0" and one["songs"][0]["id"] != two["songs"][0]["id"]
    assert client.get("/api/music/songs", params={"sort": "乱写", "size": 1}).json()["sort"] == "name"
    capped = client.get("/api/music/songs", params={"sort": "name", "size": 500}).json()
    assert len(capped["songs"]) == 200 and capped["next"] == 200
    assert client.get("/api/music/songs", params={"sort": "name", "offset": -3, "size": 1}).status_code == 200

    client.gw.stuck_song_offset = True
    music._SONG_INDEX.clear()
    stuck = client.get("/api/music/songs", params={"sort": "name", "size": 100}).json()
    assert len(stuck["songs"]) == 100 and len({s["id"] for s in stuck["songs"]}) == 100
    assert stuck["next"] is None and stuck["total"] == 250
    assert client.get("/api/music/songs", params={"sort": "name", "size": 100, "offset": 100}).json()["songs"] == []
    walked = [c for c in client.gw.calls if c[0] == "search3" and not c[1].get("query")]
    assert len(walked) < 12


@pytest.mark.asyncio(loop_scope="session")
async def test_music_songs_reads_local_library_without_the_gateway(client, tmp_path, monkeypatch):
    """同一台机器上有 Navidrome 的库时，歌曲列表直接从库里翻，不靠 search3 那固定的头 100 首。"""
    path = tmp_path / "live.db"
    _song_library(path, annotation=True)
    db = sqlite3.connect(path)
    db.executemany("INSERT INTO media_file (id, title, artist, album_id, duration, created_at, missing) VALUES (?,?,?,?,?,?,0)", [
        ("early", "早", "甲", "al1", 100, "2020-01-01T00:00:00Z"),
        ("later", "晚", "乙", "al2", 180, "2026-08-01T00:00:00Z"),
        ("mid", "中", "丙", "al1", 120, "2023-01-01T00:00:00Z"),
    ])
    db.executemany("INSERT INTO annotation (user_id, item_id, item_type, play_count, starred) VALUES (?,?,?,?,?)", [
        ("uid-demo_user", "early", "media_file", 2, 0),
        ("uid-demo_user", "later", "media_file", 1, 1),
        ("uid-demo_user", "mid", "media_file", 9, 0),
    ])
    db.commit()
    db.close()
    music._INTERNAL.clear()
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    monkeypatch.setattr(server.state.settings, "navidrome_db", str(path))
    before = len(client.gw.calls)
    newest = client.get("/api/music/songs", params={"sort": "newest", "size": 1}).json()
    assert newest["songs"][0]["id"] == "later" and newest["total"] == 3 and newest["songs"][0]["starred"] is True
    frequent = client.get("/api/music/songs", params={"sort": "frequent", "size": 1}).json()
    assert frequent["songs"][0]["id"] == "mid"
    a = client.get("/api/music/songs", params={"sort": "random", "seed": 4, "size": 2}).json()
    b = client.get("/api/music/songs", params={"sort": "random", "seed": 4, "offset": 2, "size": 2}).json()
    c = client.get("/api/music/songs", params={"sort": "random", "seed": 4, "size": 2}).json()
    assert [s["id"] for s in a["songs"]] == [s["id"] for s in c["songs"]]
    assert set(s["id"] for s in a["songs"]).isdisjoint(s["id"] for s in b["songs"])
    assert {s["id"] for s in a["songs"]} | {s["id"] for s in b["songs"]} == {"early", "later", "mid"}
    assert a["total"] == 3 and a["next"] == 2 and b["next"] is None and "/secret/" not in json.dumps(a)
    assert not any(call[0] in ("search3", "getRandomSongs", "getScanStatus") for call in client.gw.calls[before:])

    # 回归（2026-11-28）：随机列表（sort=random）自动踢掉 MC/广播剧/伴奏/测试夹具，按名称浏览整库时仍可见
    db2 = sqlite3.connect(path)
    db2.executemany("INSERT INTO media_file (id, title, artist, album_id, duration, created_at, missing) VALUES (?,?,?,?,?,?,0)", [
        ("mc1", "MC2", "ヰ世界情緒", "al1", 120, "2024-01-01T00:00:00Z"),
        ("mc12", "MC12I SCREAM LIVE", "花譜", "al1", 264, "2024-01-02T00:00:00Z"),
        ("drama1", "ボーナスドラマ", "THE IDOLM@STER", "al2", 1800, "2024-01-03T00:00:00Z"),
        ("inst1", "Bubble Gum (Instrumental)", "NewJeans", "al2", 200, "2024-01-04T00:00:00Z"),
    ])
    db2.commit()
    db2.close()
    music._LIBRARY_PAGE_CACHE.clear()
    rnd = client.get("/api/music/songs", params={"sort": "random", "seed": 7, "size": 50}).json()
    assert {s["id"] for s in rnd["songs"]} == {"early", "later", "mid"} and rnd["total"] == 3
    named = client.get("/api/music/songs", params={"sort": "name", "size": 50}).json()
    assert {"mc1", "mc12", "drama1", "inst1"} <= {s["id"] for s in named["songs"]} and named["total"] == 7


@pytest.mark.asyncio(loop_scope="session")
async def test_missing_cover_does_not_leave_an_unretrieved_future(pool, clean):
    """2026-11-16 线上：一晚 90 条 Future exception was never retrieved（MusicError 没有封面）。
    封面并发合并用的 future 在没人等的时候也被设上了异常，垃圾回收时 asyncio 记一条。现在失败时标成已取。"""
    import gc
    from hakoniwa import music_media

    class NoCover:
        async def cover(self, cid, size):
            raise music.MusicError("没有封面")

        async def album(self, ident):
            return {}

    loop = asyncio.get_running_loop()
    seen = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda lp, ctx: seen.append(ctx.get("message", "")))
    try:
        with pytest.raises(music.MusicError):
            await music_media.resolve_cover(pool, NoCover(), "al-nothere", 80, external_enabled=False)
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(old)
    assert not [m for m in seen if "never retrieved" in m]


@pytest.mark.asyncio(loop_scope="session")
async def test_lyrics_mutations_unhide_and_broadcast_resource_changed(pool, clean, settings, monkeypatch):
    """2026-11-26 真实摩擦（run 839 -> run 840）：虹夏 set_lyrics 写好歌词后，
    1) 若用户此前点过「暂不显示」，写入新词时须同步解除 music_lyrics_hidden；
    2) set_lyrics / choose / visibility 写入后须广播 resource_changed(collection=music_lyrics)，
       让前端立即失效 5 分钟缓存并热更新歌词与顶栏/浮层视图。"""
    from hakoniwa import streams

    sid = "so-live-reload"
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId" and q.get("id") == sid:
            return gw.ok(lyricsList={"structuredLyrics": [{"synced": False, "line": [{"value": "作词：小濑村晶"}, {"value": "作曲：小濑村晶"}]}]})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song={"id": sid, "title": "はじまりの記憶", "artist": "小濑村晶", "album": "Schole", "albumId": "al-schole", "duration": 376})
        return orig_gw(req)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(lambda req: httpx.Response(404)), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        nijika_key = await create_key(c, "nijika-lyrics-sse", ["nijika"])

    streams.clear_space_events()
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        # 先把错词隐藏
        r_hide = tc.post(f"/api/music/lyrics/{sid}/visibility", json={"hidden": True}, headers={"Origin": settings.origin})
        assert r_hide.status_code == 200 and r_hide.json()["hidden"] is True
        assert tc.get(f"/api/music/lyrics/{sid}").json().get("hidden") is True
        hide_ev = [e for e in streams.recent_space_events(0, 20) if e["event"] == "resource_changed" and e["data"].get("collection") == "music_lyrics"]
        assert hide_ev and hide_ev[-1]["data"]["song_id"] == sid and hide_ev[-1]["data"]["hidden"] is True and hide_ev[-1]["data"]["source"] == "user"

        # 虹夏写入带时间轴的正确歌词：应自动解除隐藏并广播 resource_changed
        streams.clear_space_events()
        lrc = "[00:33.34]風なびく黄金の羽\n[00:38.77]軽やかに躍る樣\n[00:44.31]揺れる穂に包まれて"
        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "set_lyrics", "song_id": sid, "lyrics": lrc, "note": "QQ同步词"})
        assert st == "ok" and out["ok"] is True and out["synced"] is True

        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown.get("hidden") is not True
        assert shown["source"] == "nijika" and shown["synced"] is True
        assert [ln["text"] for ln in shown["lines"]] == ["風なびく黄金の羽", "軽やかに躍る樣", "揺れる穂に包まれて"]

        evs = [e for e in streams.recent_space_events(0, 20) if e["event"] == "resource_changed" and e["data"].get("collection") == "music_lyrics"]
        assert evs, "set_lyrics 写入后必须推送 music_lyrics 的 resource_changed 事件"
        last = evs[-1]["data"]
        assert last["song_id"] == sid and last["source"] == "nijika" and last["hidden"] is False and last["cid"] == shown["cid"]


def test_featured_re_handles_compact_feat_and_parenthesized_band():
    """日文歌名里 feat. 后不带空格或附乐队括号（如「紋白蝶 feat.石原慎也 (Saucy Dog)」）也能正常剥出核心歌名。"""
    mm = music_media
    assert mm.extract_title_info("紋白蝶 feat.石原慎也 (Saucy Dog)")[0] == "紋白蝶"
    assert mm.extract_title_info("紋白蝶 feat. 石原慎也 (Saucy Dog)")[0] == "紋白蝶"
    assert mm.extract_title_info("紋白蝶 (feat. IA -ARIA ON THE PLANETES-)")[0] == "紋白蝶"
    assert mm.title_matches("紋白蝶 feat.石原慎也 (Saucy Dog)", "紋白蝶 feat. 石原慎也 (Saucy Dog)") == (True, True)
    assert mm.title_matches("紋白蝶", "紋白蝶 feat.石原慎也 (Saucy Dog)") == (True, True)


@pytest.mark.asyncio(loop_scope="session")
async def test_set_lyrics_searches_original_song_resolves_playing_song_and_upgrades_cover_plain_text(pool, clean, settings, monkeypatch):
    """2026-11-27 真实摩擦（word:912「给我换上歌词 别发链接给我」）：
    1) 翻唱曲未传 song_id 时自动对齐当前在放歌曲，直接传原曲 title/artist 即可一步拉取同步+译文词写入缓存并解除隐藏；
    2) 传纯文本并附原曲 artist/cover_of 时，upgrade_manual_to_synced 也用该覆盖升级成带轴译文词；
    3) 外部源没搜到时返回明确提示，不覆盖现有歌词。"""
    from hakoniwa import mcp_tools, streams

    sid = "so-monshirocho"
    gw = FakeGateway()
    orig_gw = gw.handler
    song = {
        "id": sid,
        "title": "紋白蝶",
        "artist": "夜乃くろむ",
        "album": "紋白蝶 (Cover)",
        "albumId": "al-monshiro",
        "duration": 279,
    }
    orig_lines = [
        "差し伸べられて",
        "宙に浮いた手",
        "無疵じゃないね",
        "ぼくとおなじだ",
        "渋谷の交差点が　青色になってわかった",
        "みんな真っ直ぐ歩いたら　ぶつかってしまうみたいだ",
    ]
    lrc = "\n".join(f"[00:{10 + i * 5:02d}.00]{t}" for i, t in enumerate(orig_lines))
    tlyric = "\n".join(f"[00:{10 + i * 5:02d}.00]中文译文第{i + 1}句" for i in range(len(orig_lines)))

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") == sid:
            return gw.ok(song=song)
        return orig_gw(req)

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s_q = q.get("s", "")
            if "東京スカパラダイスオーケストラ" in s_q:
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 1994248079, "name": "紋白蝶 feat. 石原慎也 (Saucy Dog)", "ar": [{"name": "東京スカパラダイスオーケストラ"}, {"name": "石原慎也"}], "dt": 284_500},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            if str(q.get("id")) == "1994248079":
                return httpx.Response(200, json={"lrc": {"lyric": lrc}, "tlyric": {"lyric": tlyric}})
            return httpx.Response(200, json={})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        nijika_key = await create_key(c, "nijika-cover-lyrics", ["nijika"])
        # 模拟当前正在播放这首翻唱，且之前被用户暂不显示
        await c.execute(
            """INSERT INTO music_sessions(id, owner, revision, enabled, snapshot, updated_at)
               VALUES ('sess-now', 'owner:1', 1, true, $1::jsonb, now())""",
            {"status": "playing", "song": {"id": sid, "title": song["title"], "artist": song["artist"]}},
        )
        await c.execute("INSERT INTO music_lyrics_hidden(song_id) VALUES ($1) ON CONFLICT DO NOTHING", sid)

    streams.clear_space_events()
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})

        # 1) 不传 song_id、不传 lyrics，只传原曲 title + artist：自动对齐当前在放歌，拉取同步+译文词并解除隐藏
        st, out = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics",
            "title": "紋白蝶",
            "artist": "東京スカパラダイスオーケストラ",
        })
        assert st == "ok" and out["ok"] is True and out["from_search"] is True
        assert out["song_id"] == sid and out["synced"] is True and out["source"] == "nijika" and out["from"] == "netease"
        shown = tc.get(f"/api/music/lyrics/{sid}").json()
        assert shown.get("hidden") is not True
        assert shown["synced"] is True and shown["source"] == "nijika"
        assert shown["lines"][0]["text"] == "差し伸べられて" and shown["lines"][0]["sub"] == "中文译文第1句"
        evs = [e for e in streams.recent_space_events(0, 20) if e["event"] == "resource_changed" and e["data"].get("collection") == "music_lyrics"]
        assert evs and evs[-1]["data"]["song_id"] == sid and evs[-1]["data"]["hidden"] is False

        # 2) 搜不到时报错且不破坏已有歌词
        st_miss, out_miss = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics",
            "title": "完全不存在的一首歌",
            "artist": "不存在的歌手",
        })
        assert st_miss == "ok" and out_miss["ok"] is False and "没找到" in out_miss["error"]
        assert tc.get(f"/api/music/lyrics/{sid}").json()["lines"][0]["text"] == "差し伸べられて"

        # 3) 传纯文本 + cover_of（原唱）：自动借原曲搜索升级成带时间轴与译文的同步词
        plain = "\n".join(orig_lines)
        st_up, out_up = _mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {
            "op": "set_lyrics",
            "lyrics": plain,
            "cover_of": "東京スカパラダイスオーケストラ",
        })
        assert st_up == "ok" and out_up["ok"] is True and out_up["replaced_by_synced"] is True
        assert out_up["synced"] is True and out_up["from"] == "netease"
        upgraded = tc.get(f"/api/music/lyrics/{sid}").json()
        assert upgraded["synced"] is True and upgraded["lines"][0]["sub"] == "中文译文第1句"

    assert "不发歌词网页链接" in (mcp_tools.hakoniwa_nijika_music.__doc__ or "") or "无需给用户发歌词网页链接" in (mcp_tools.hakoniwa_nijika_music.__doc__ or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_cover_original_lyrics_keep_synced_prefer_timed_and_auto_upgrade_legacy_cache(pool, clean, settings, monkeypatch):
    """2026-11-28 真实摩擦（word:942「能不能帮我找到跟唱版本」，对齐 2026-11-16 决议 ref）：
    1) 翻唱按纯歌名对上原曲时，保留带时间轴的跟唱歌词与译文并提示「校准」，不再抹成静态「不跟唱」；
    2) LRCLIB 与网易云在退一档原曲候选里优先选带时间轴版本，不被排在前面的纯文本原曲抢占；
    3) 线上已缓存的旧版「这一版是翻唱或现场，不跟唱」自动重查并无感升级为带时间轴跟唱版；
    4) 原曲本身确实无时间轴时，仍如实返回 synced=False 与新说明，且落库后不再反复重查。"""
    sid_sync = "so-sirius-cover"
    sid_plain = "so-plain-cover"
    gw = FakeGateway()
    orig_gw = gw.handler
    songs = {
        sid_sync: {
            "id": sid_sync, "title": "シリウスの心臓", "artist": "理芽",
            "album": "シリウスの心臓 (Cover)", "albumId": "al-sirius", "duration": 306,
        },
        sid_plain: {
            "id": sid_plain, "title": "遠い星の約束", "artist": "理芽",
            "album": "遠い星の約束 (Cover)", "albumId": "al-plain", "duration": 260,
        },
    }
    sirius_lines = [
        "歌を歌うのは寂しいから",
        "目を閉じるのは聞きたいから",
        "風を読むのはあなたを",
        "少しでも近くに感じたいから",
        "明かりになったあなたへ",
        "宇宙を飛べるまで待っていて",
    ]
    sirius_lrc = "\n".join(f"[00:{i * 7 + 1:02d}.00]{t}" for i, t in enumerate(sirius_lines))
    sirius_tr = "\n".join(f"[00:{i * 7 + 1:02d}.00]译文第{i + 1}句" for i in range(len(sirius_lines)))
    sirius_plain = "\n".join(sirius_lines)
    plain_only = "\n".join(f"遠い星の約束第{i + 1}行歌词" for i in range(6))

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") in songs:
            return gw.ok(song=songs[q["id"]])
        return orig_gw(req)

    net_calls = {"plain": 0}

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s = q.get("s", "")
            if "シリウスの心臓" in s:
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 9901, "name": "シリウスの心臓", "ar": [{"name": "ヰ世界情緒"}], "dt": 296_000},
                    {"id": 9902, "name": "シリウスの心臓", "ar": [{"name": "ヰ世界情緒"}], "dt": 295_000},
                ]}})
            if "遠い星の約束" in s:
                net_calls["plain"] += 1
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 9903, "name": "遠い星の約束", "ar": [{"name": "原唱甲"}], "dt": 255_000},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            if q.get("id") == "9901":
                return httpx.Response(200, json={"lrc": {"lyric": sirius_plain}})
            if q.get("id") == "9902":
                return httpx.Response(200, json={"lrc": {"lyric": sirius_lrc}, "tlyric": {"lyric": sirius_tr}})
            if q.get("id") == "9903":
                return httpx.Response(200, json={"lrc": {"lyric": plain_only}})
            return httpx.Response(200, json={})
        if req.url.host == "lrclib.net":
            if "シリウスの心臓" in q.get("q", ""):
                return httpx.Response(200, json=[
                    {"trackName": "シリウスの心臓", "artistName": "ヰ世界情緒", "duration": 320, "syncedLyrics": "", "plainLyrics": sirius_plain},
                    {"trackName": "シリウスの心臓", "artistName": "ヰ世界情緒", "duration": 298, "syncedLyrics": sirius_lrc, "plainLyrics": sirius_plain},
                ])
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    # 先直接核验 LRCLIB 与网易云在退一档原曲候选里都会跳过排前面的纯文本，优先选中带时间轴版本
    async with httpx.AsyncClient(transport=httpx.MockTransport(ext)) as http:
        lr_doc, _, lr_err = await music_media._fetch_lrclib_lyrics(http, songs[sid_sync])
        ne_doc, _, ne_err = await music_media._fetch_netease_lyrics(http, songs[sid_sync])
    assert not lr_err and lr_doc and lr_doc["synced"] is True and lr_doc["lines"][0]["t"] == 1000
    assert not ne_err and ne_doc and ne_doc["synced"] is True and ne_doc["lines"][0]["t"] == 1000 and ne_doc["lines"][0]["sub"] == "译文第1句"

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        for sid in (sid_sync, sid_plain):
            await c.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ($1, false, $2, 'netease', '按歌名找到的歌词（来自 ヰ世界情緒《シリウスの心臓》），这一版是翻唱或现场，不跟唱', now(), now() + interval '3 days', $3)""",
                sid, [{"t": None, "text": "歌を歌うのは寂しいから"}], music_media.LYRICS_FMT,
            )

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})

        # 1) 旧缓存「这一版是翻唱或现场，不跟唱」自动升级成带时间轴和译文的跟唱版
        upgraded = tc.get(f"/api/music/lyrics/{sid_sync}").json()
        assert upgraded["synced"] is True and upgraded["lines"][0] == {"t": 1000, "text": "歌を歌うのは寂しいから", "sub": "译文第1句"}
        assert "校准" in upgraded["note"] and "不跟唱" not in upgraded["note"]

        # 2) 原曲确实无时间轴时，升级为诚实的新说明且后续请求命中缓存不再重复外查
        plain_res = tc.get(f"/api/music/lyrics/{sid_plain}").json()
        assert plain_res["synced"] is False and "没有时间轴" in plain_res["note"] and music_media.OLD_UNSYNCED_COVER_NOTE not in plain_res["note"]
        calls_after_first = net_calls["plain"]
        again_plain = tc.get(f"/api/music/lyrics/{sid_plain}").json()
        assert again_plain["note"] == plain_res["note"] and net_calls["plain"] == calls_after_first


def test_pure_music_placeholder_with_credits_is_not_lyrics():
    """回归（2026-11-28 用户「纯音乐让他不要显示歌词」）：网易纯音乐的词常是署名行加一句占位，不能当成有词。"""
    placeholder = [{"t": 0, "text": "作曲 : 梶浦由記"}, {"t": 1000, "text": "编曲 : 梶浦由記"},
                   {"t": 2000, "text": "此歌曲为没有填词的纯音乐，请您欣赏"}]
    assert music_media._is_meaningful_lyrics(placeholder) is False
    assert music_media._is_meaningful_lyrics([{"t": 0, "text": "纯音乐，请欣赏"}]) is False
    assert music_media._is_meaningful_lyrics(placeholder + [{"t": 3000, "text": "君の知らない物語"}]) is True


@pytest_asyncio.fixture
async def single_connection_music_pool(monkeypatch):
    real_client = httpx.AsyncClient

    def one_connection(**kwargs):
        return real_client(**(kwargs | {"limits": httpx.Limits(max_connections=1), "trust_env": False}))

    monkeypatch.setattr(music.httpx, "AsyncClient", one_connection)
    monkeypatch.setattr(music, "_SHARED_HTTP", music.OrderedDict())
    try:
        yield music.Conf(url="http://music.test", user="me", password="test")
    finally:
        for client in music._SHARED_HTTP.values():
            await client.aclose()


def _httpcore_ping_stream():
    from httpcore import AsyncMockStream

    body = b'{"subsonic-response":{"status":"ok"}}'
    headers = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode()
    return AsyncMockStream([headers + b"\r\n\r\n" + body])


@pytest.mark.asyncio
@pytest.mark.parametrize("cancellation", ["asyncio", "anyio"])
async def test_shared_http_pool_reclaims_a_connection_canceled_at_assignment(single_connection_music_pool, monkeypatch, cancellation):
    import anyio
    from httpcore._async.connection_pool import AsyncPoolRequest
    from httpcore._backends.auto import AutoBackend

    queued = asyncio.Event()
    assigned = asyncio.Event()
    connect_calls = 0

    async def connect(self, *args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return _httpcore_ping_stream()

    # 只固定取消发生的时刻。连接分配、移除已取消的请求和复用池位都走真实 httpcore。
    wait_for_connection = AsyncPoolRequest.wait_for_connection
    assign_to_connection = AsyncPoolRequest.assign_to_connection

    async def observe_wait(request, timeout=None):
        if request.request.url.target == b"/waiting":
            assert request.connection is None
            queued.set()
        return await wait_for_connection(request, timeout)

    def cancel_at_assignment(request, connection):
        if request.request.url.target == b"/waiting":
            # 池已创建连接。AnyIO 要在唤醒等待者之前取消，才能命中尚未建连的窗口。
            assert connection is not None
            cancel_waiter()
            assigned.set()
        assign_to_connection(request, connection)

    monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
    monkeypatch.setattr(AsyncPoolRequest, "wait_for_connection", observe_wait)
    monkeypatch.setattr(AsyncPoolRequest, "assign_to_connection", cancel_at_assignment)

    conf = single_connection_music_pool
    client = music.Client(conf)
    running = await client.http.send(client.http.build_request("GET", "/holding"), stream=True)

    async def wait_in_pool():
        nonlocal cancel_waiter
        if cancellation == "anyio":
            with anyio.CancelScope() as scope:
                cancel_waiter = scope.cancel
                await client.http.get("/waiting")
            assert scope.cancelled_caught
        else:
            cancel_waiter = asyncio.current_task().cancel
            with pytest.raises(asyncio.CancelledError):
                await client.http.get("/waiting")

    cancel_waiter = None
    waiter = asyncio.create_task(wait_in_pool())
    try:
        await asyncio.wait_for(queued.wait(), 2)
        await running.aclose()
        await asyncio.wait_for(waiter, 2)
        assert assigned.is_set() and connect_calls == 1

        # 直走 HTTPX 观测耗尽的原池，避免业务层 PoolTimeout 重建掩盖泄漏。
        with pytest.raises(httpx.PoolTimeout):
            await client.http.get("/probe", timeout=0.05)
        recovered = music.Client(conf)
        assert recovered.http is client.http
        reply = await recovered.http.get("/probe", timeout=0.05)
        assert reply.status_code == 200 and connect_calls == 2
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        await running.aclose()


@pytest.mark.asyncio
async def test_shared_http_pool_keeps_an_active_dial(single_connection_music_pool, monkeypatch):
    from httpcore._backends.auto import AutoBackend

    started = asyncio.Event()
    release = asyncio.Event()
    connect_calls = 0

    async def connect(self, *args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls == 1:
            started.set()
            await release.wait()
        return _httpcore_ping_stream()

    monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
    conf = single_connection_music_pool
    first = music.Client(conf)
    dial = asyncio.create_task(first.call("ping"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        async with music.Client(conf) as second:
            assert second.http is first.http
            # 仍在建连的请求持有唯一的查询池位。被误删时，后来的请求会直接开新连接。
            with pytest.raises(httpx.PoolTimeout):
                await second.http.get("/rest/ping", timeout=0.05)
            assert connect_calls == 1
            audio = await second.stream("song", "")
            assert audio.status_code == 200
            await audio.aclose()
            assert connect_calls == 2
        release.set()
        assert (await asyncio.wait_for(dial, 2))["status"] == "ok"
    finally:
        dial.cancel()
        await asyncio.gather(dial, return_exceptions=True)


def test_blank_lyric_lines_never_receive_borrowed_or_merged_translations():
    """回归（2026-11-30 核心界面巡检）：LRC 间奏空行不得在 _merge_translations / _borrow_subs 中误贴相邻句译文。"""
    src_lines = [
        {"t": 1000, "text": "夜明けの月が靄の中"},
        {"t": 4800, "text": ""},
        {"t": 5000, "text": "真冬の風が懐かしく"},
        {"t": 9000, "text": "赤い街が燃える"},
        {"t": 13000, "text": "冬の夜は寒い"},
    ]
    trans_lines = [
        {"t": 1000, "text": "黎明的月光朦朦胧胧"},
        {"t": 5000, "text": "凛冬的寒风让人怀念"},
        {"t": 9000, "text": "红色街道在燃烧"},
        {"t": 13000, "text": "冬日夜晚很寒冷"},
    ]
    merged = music_media._merge_translations(src_lines, trans_lines)
    assert "sub" not in merged[1]
    assert merged[2]["sub"] == "凛冬的寒风让人怀念"

    donor_lines = [
        {"t": 1000, "text": "夜明けの月が靄の中", "sub": "黎明的月光朦朦胧胧"},
        {"t": 5000, "text": "真冬の風が懐かしく", "sub": "凛冬的寒风让人怀念"},
        {"t": 9000, "text": "赤い街が燃える", "sub": "红色街道在燃烧"},
        {"t": 13000, "text": "冬の夜は寒い", "sub": "冬日夜晚很寒冷"},
        {"t": 17000, "text": "空が晴れて星が消える", "sub": "天空放晴了星星消失了"},
    ]
    # base 中空行时间戳比下一句只早 200ms 且文本不完全一致时，也不得把译文借给空行
    base_with_gap = [
        {"t": 1000, "text": "夜明けの月が靄の中"},
        {"t": 4900, "text": ""},
        {"t": 5100, "text": "真冬の風が懐かしくて"},
        {"t": 9000, "text": "赤い街が燃える"},
        {"t": 13000, "text": "冬の夜は寒い"},
        {"t": 17000, "text": "空が晴れて星が消える"},
    ]
    borrowed = music_media._borrow_subs(base_with_gap, donor_lines)
    assert borrowed is not None
    assert "sub" not in borrowed[1]
    assert borrowed[2].get("sub") == "凛冬的寒风让人怀念"


def test_netease_yrc_reconciles_shifted_master_and_outlier_lines():
    """原型 online:netease:2095851244：YRC 整体比同接口官方 LRC 早 2030ms 且个别句再早 7~11.6s 时，
    正常句整体平移 +2030ms 保留逐字 w，离散坏句吸附到 LRC 真实时间并保留 tlyric/ytlrc 译文。"""
    lrc_rows = [
        ("[00:07.18]", "沈んでいく世界の事", "逐渐下沉着的世界啊"),
        ("[00:10.11]", "「また何かあるの？」", "「还剩下了什么呢？」"),
        ("[00:12.46]", "なんでもないって 瓦礫の中", "在什么都没有的 废墟之中"),
        ("[00:47.60]", "貴方の名前は由来が意外で", "你名字的由来 意外的"),
        ("[00:52.31]", "季節だとか花じゃないから", "并非来源于季节 也并非来源于花朵"),
        ("[01:54.51]", "浮かんだ月に話しかけて", "向着漂浮的月亮搭话"),
        ("[03:01.63]", "顔も名前も思い出せなくなっている貴方へ", "献给容貌与名字都渐渐想不起来的你"),
        ("[03:05.10]", "心の中には残っている大切な何かがある", "心中还残留着的重要的什么事情"),
    ]
    yrc_rows = [
        (5160, 2550, "沈んでいく 世界の事"),
        (8080, 2400, "「また 何かあるの？」"),
        (10430, 2000, "なんでもないって 瓦礫の中"),
        (45570, 4660, "貴方の名前は 由来が意外で"),
        (50280, 4950, "季節だとか 花じゃないから"),
        (107400, 5080, "浮かんだ月に 話しかけて"),          # 单句坏轴：比真实早 7.11s（差中位数 > 1.2s）
        (170000, 13460, "顔も名前も 思い出せなくなっている貴方へ"),  # 单句坏轴：比真实早 11.63s
        (183070, 4000, "心の中には 残っている大切な何かがある"),
    ]
    def mk_yrc(start, dur, txt):
        mid = len(txt) // 2
        d1, d2 = dur // 2, dur - dur // 2
        return f"[{start},{dur}]({start},{d1},0){txt[:mid]}({start + d1},{d2},0){txt[mid:]}"

    payload = {
        "lrc": {"version": 17, "lyric": "\n".join(f"{tag}{txt}" for tag, txt, _ in lrc_rows)},
        "tlyric": {"version": 15, "lyric": "\n".join(f"{tag}{sub}" for tag, _, sub in lrc_rows)},
        "yrc": {"version": 2, "lyric": "\n".join(mk_yrc(s, d, t) for s, d, t in yrc_rows)},
        "ytlrc": {"version": 3, "lyric": "\n".join(f"[{s // 60000:02d}:{(s % 60000) / 1000:06.3f}]{lrc_rows[i][2]}" for i, (s, _, _) in enumerate(yrc_rows))},
    }
    parsed = music_media.parse_netease_lyrics(payload)
    assert parsed is not None and parsed["synced"] is True
    lines = parsed["lines"]
    # 整体中位数平移 med = +2030ms（45570+2030=47600 贴合 47600）
    assert lines[0]["t"] == 7190 and lines[0].get("w")
    assert lines[3]["t"] == 47600 and lines[3].get("w")
    # 坏句 107400、170000 直接吸附到 LRC 精确毫秒并剥除失真 w/d
    assert lines[5]["t"] == 114510 and "w" not in lines[5] and "d" not in lines[5]
    assert lines[6]["t"] == 181630 and "w" not in lines[6] and "d" not in lines[6]
    # 全部 8 句译文保留且时间严格单调递增
    ts = [ln["t"] for ln in lines]
    assert ts == sorted(ts)
    assert [ln.get("sub") for ln in lines] == [sub for _, _, sub in lrc_rows]


def test_netease_yrc_chaotic_falls_back_to_lrc():
    """原型 online:netease:17552507：YRC 与同接口 LRC 离散度过大（mad > 550ms）时弃用 YRC 回退 LRC。"""
    lrc_rows = [
        ("[00:10.00]", "第一句晴空万里", "翻译一"),
        ("[00:15.00]", "第二句微风轻拂", "翻译二"),
        ("[00:20.00]", "第三句星光闪烁", "翻译三"),
        ("[00:25.00]", "第四句夜色温柔", "翻译四"),
        ("[00:30.00]", "第五句歌声悠扬", "翻译五"),
        ("[00:35.00]", "第六句梦醒时分", "翻译六"),
    ]
    # 每句差值剧烈跳变（-5500, +3800, -2400, +4200, -1900, +3100）
    yrc_starts = [15500, 11200, 22400, 20800, 31900, 31900]
    payload = {
        "lrc": {"version": 19, "lyric": "\n".join(f"{t}{txt}" for t, txt, _ in lrc_rows)},
        "tlyric": {"version": 19, "lyric": "\n".join(f"{t}{sub}" for t, _, sub in lrc_rows)},
        "yrc": {"version": 4, "lyric": "\n".join(
            f"[{s},2000]({s},1000,0){txt[:3]}({s+1000},1000,0){txt[3:]}"
            for s, (_, txt, _) in zip(yrc_starts, lrc_rows)
        )},
    }
    parsed = music_media.parse_netease_lyrics(payload)
    assert parsed is not None
    assert [ln["t"] for ln in parsed["lines"]] == [10000, 15000, 20000, 25000, 30000, 35000]
    assert all("w" not in ln for ln in parsed["lines"])
    assert [ln.get("sub") for ln in parsed["lines"]] == [sub for _, _, sub in lrc_rows]


def test_netease_yrc_same_master_keeps_zero_shift_and_fixes_extreme_line():
    """原型 454828887 / 33418857：|med| < 1000ms 时保持原 YRC 逐字轴零平移，仅扶正 >2.5s 的极端单句错误。"""
    lrc_rows = [
        ("[00:10.62]", "第一句微风吹过", "一"),
        ("[00:15.62]", "第二句云朵飘过", "二"),
        ("[00:20.62]", "第三句星光点亮", "三"),
        ("[00:25.62]", "第四句月色如水", "四"),
        ("[00:40.62]", "第五句长梦苏醒", "五"),
        ("[00:45.62]", "第六句清晨到来", "六"),
    ]
    # 整体差 med = +620ms (<1000)，但第 5 句 YRC 早写了 5.0s（35000 vs 期望 40000）
    yrc_starts = [10000, 15000, 20000, 25000, 35000, 45000]
    payload = {
        "lrc": {"version": 10, "lyric": "\n".join(f"{t}{txt}" for t, txt, _ in lrc_rows)},
        "tlyric": {"version": 10, "lyric": "\n".join(f"{t}{sub}" for t, _, sub in lrc_rows)},
        "yrc": {"version": 8, "lyric": "\n".join(
            f"[{s},2000]({s},1000,0){txt[:3]}({s+1000},1000,0){txt[3:]}"
            for s, (_, txt, _) in zip(yrc_starts, lrc_rows)
        )},
    }
    parsed = music_media.parse_netease_lyrics(payload)
    assert parsed is not None
    lines = parsed["lines"]
    # 正常句保持 10000/15000/20000/25000/45000 并保留逐字 w，极端坏句扶正为 40620-620=40000 且剥除 w
    assert [ln["t"] for ln in lines] == [10000, 15000, 20000, 25000, 40000, 45000]
    assert all(lines[i].get("w") for i in (0, 1, 2, 3, 5))
    assert "w" not in lines[4]
    assert [ln.get("sub") for ln in lines] == ["一", "二", "三", "四", "五", "六"]


def test_combine_words_and_subs_guards_against_drifting_external_word_axis():
    """多源合并保护：同源高覆盖逐字不被异源顶掉；后半漂移或无行对齐的外部逐字源拒绝借用并回退同源。"""
    mm = music_media
    base_texts = [f"共同歌词第{i}句星光与夜色" for i in range(10)]

    # 1) 同源已有 >=0.7 逐字（如 8/10 = 0.8），不被 w=1.0 的外部源替换
    best_wordy = {
        "synced": True, "source": "netease", "same_provider": True, "dur_diff": 0.0,
        "lines": [
            ({"t": 10000 + i * 4000, "text": t, "d": 2000, "w": [[0, 1000, t[:4]], [1000, 1000, t[4:]]]}
             if i < 8 else {"t": 10000 + i * 4000, "text": t, "sub": f"译{i}"})
            for i, t in enumerate(base_texts)
        ],
    }
    ext_full_shifted = {
        "synced": True, "source": "lddc", "dur_diff": 0.2,
        "lines": [
            {"t": 8000 + i * 4000, "text": t, "d": 2000, "w": [[0, 1000, t[:4]], [1000, 1000, t[4:]]], "sub": f"译{i}"}
            for i, t in enumerate(base_texts)
        ],
    }
    res1 = mm.combine_words_and_subs(best_wordy, [best_wordy, ext_full_shifted])
    assert res1["lines"][0]["t"] == 10000 and res1["source"] == "netease"

    # 2) 前 7 句吻合、后 3 句漂移 +89s（原型 2123802233）：_time_relation 判 differ，拒绝借用并返回 best
    best_plain = {
        "synced": True, "source": "netease", "same_provider": True, "dur_diff": 0.0,
        "lines": [{"t": 10000 + i * 4000, "text": t} for i, t in enumerate(base_texts)],
    }
    half_drifted = {
        "synced": True, "source": "nd-lyrics", "dur_diff": 0.5,
        "lines": [
            {"t": (10000 if i < 7 else 99000) + i * 4000, "text": t, "d": 2000, "w": [[0, 1000, t[:4]], [1000, 1000, t[4:]]]}
            for i, t in enumerate(base_texts)
        ],
    }
    assert mm._time_relation(best_plain["lines"], half_drifted["lines"]) == "differ"
    res2 = mm.combine_words_and_subs(best_plain, [best_plain, half_drifted])
    assert res2 is best_plain

    # 3) 整行断句全错开导致按序可比行 < 4（unknown，原型 287575）：同源不拿它当逐字底本
    split_lines = [
        {"t": 10000 + i * 8000, "text": base_texts[2 * i] + base_texts[2 * i + 1], "d": 4000,
         "w": [[0, 2000, base_texts[2 * i]], [2000, 2000, base_texts[2 * i + 1]]]}
        for i in range(5)
    ]
    unaligned_ext = {"synced": True, "source": "nd-lyrics", "lines": split_lines}
    assert mm._time_relation(best_plain["lines"], unaligned_ext["lines"]) == "unknown"
    assert mm.combine_words_and_subs(best_plain, [best_plain, unaligned_ext]) is best_plain

    # 4) 全曲一致偏移 +1900ms（原型 32358712）：成功平移对齐回 best 并保留逐字 w
    const_shifted = {
        "synced": True, "source": "petitlyrics",
        "lines": [
            {"t": 11900 + i * 4000, "text": t, "d": 2000, "w": [[0, 1000, t[:4]], [1000, 1000, t[4:]]]}
            for i, t in enumerate(base_texts)
        ],
    }
    res4 = mm.combine_words_and_subs(best_plain, [best_plain, const_shifted])
    assert res4["source"] == "petitlyrics"
    assert [ln["t"] for ln in res4["lines"]] == [10000 + i * 4000 for i in range(10)]
    assert all(ln.get("w") for ln in res4["lines"])


@pytest.mark.asyncio
async def test_fetch_netease_lyrics_keeps_direct_same_provider_in_manual_mode(monkeypatch):
    """online:netease:<id> 在 include_manual=True 时直取版本仍保持 same_provider=True 且不被搜索候选取替。"""
    import json as _json

    async def handler(req: httpx.Request) -> httpx.Response:
        if "/api/song/lyric" in req.url.path:
            sid = req.url.params.get("id")
            if sid == "2095851244":
                body = {"lrc": {"lyric": "[00:07.18]直取第一句\n[00:12.46]直取第二句\n[00:18.00]直取第三句\n[00:24.00]直取第四句"}}
            else:
                body = {"lrc": {"lyric": "[00:05.00]搜索他版第一句\n[00:10.00]搜索他版第二句\n[00:15.00]搜索他版第三句\n[00:20.00]搜索他版第四句"}}
            return httpx.Response(200, content=_json.dumps(body).encode("utf-8"))
        if "/api/cloudsearch/pc" in req.url.path:
            body = {"result": {"songs": [{"id": 999888, "name": "メモリー", "ar": [{"name": "kyiku"}], "al": {"name": "S"}, "dt": 218000}]}}
            return httpx.Response(200, content=_json.dumps(body).encode("utf-8"))
        return httpx.Response(404)

    track = {"id": "online:netease:2095851244", "title": "メモリー", "artist": "kyiku", "album": "", "duration": 218.0}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        doc, rank, failed = await music_media._fetch_netease_lyrics(http, track, include_manual=True)
    assert not failed and rank == 2 and doc is not None
    assert doc.get("same_provider") is True and doc["match_id"] == "netease:2095851244"
    assert doc["lines"][0]["text"] == "直取第一句"
    assert any(alt.get("match_id") == "netease:999888" for alt in (doc.get("alts") or []))
