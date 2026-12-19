"""箱庭音乐后端性能优化回归测试（2026-11-23）：全本地运行，无需 Postgres。

覆盖：
1. 热封面零 PG / 零新建客户端直出 + ETag / 304 + 曲库封面磁盘缓存优先；
2. OnlineClient / music.Client 共享连接池复用、aclose 不关共享池、密钥文件 mtime 缓存、云端首页并发；
3. library_songs 进程内缓存、_music_conf 短 TTL 缓存与失效、Safari 曲库播歌零冗余 getSong；
4. 歌词冷查竞速不死等慢源，并在慢源后台收尾拿到逐字词后自动补优缓存；
5. 音乐人页首屏快返 + hasMore 续翻、artist_lookup 四家并发优先返回并取消慢源；
6. music_mv.find_with_pool / subtitles_with_pool / music_song_art.consider 外网期间零持有 PG 连接；
7. music_recs.build 本地 navidrome.db 一次性批量查询，彻底消灭 N+1 次 getSong；
8. music_bring.Library.load 复用 music_match 缓存与 load_async。
"""

from __future__ import annotations

import asyncio
import io
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr
from starlette.requests import Request

from hakoniwa import (
    music,
    music_artist,
    music_bring,
    music_http,
    music_match,
    music_media,
    music_mv,
    music_online,
    music_recs,
    music_song_art,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key


def _png_bytes(color: tuple[int, int, int] = (240, 180, 60), size: int = 32) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, "PNG")
    return buf.getvalue()


def _make_nd_db(path: Path, songs: list[tuple[str, str, str, str, float, str, int, int, str]]) -> str:
    """建最小可用的 Navidrome SQLite（含 user / media_file / annotation）。"""
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE user (id TEXT PRIMARY KEY, user_name TEXT, is_admin INT, created_at TEXT);
        CREATE TABLE media_file (
            id TEXT PRIMARY KEY, title TEXT, artist TEXT, artist_id TEXT,
            album TEXT, album_id TEXT, duration REAL, track_number INT,
            year INT, suffix TEXT, bit_rate INT, size INT, genre TEXT,
            created_at TEXT, missing INT DEFAULT 0
        );
        CREATE TABLE annotation (
            user_id TEXT, item_id TEXT, item_type TEXT,
            play_count INT, play_date TEXT, starred INT
        );
        INSERT INTO user VALUES ('u1', 'alice', 1, '2026-01-01');
        """
    )
    for sid, title, artist, album, dur, suffix, size, plays, play_date in songs:
        con.execute(
            "INSERT INTO media_file VALUES (?,?,?,'ar1',?,'al1',?,1,2025,?,320,?,'J-Pop','2026-01-01',0)",
            (sid, title, artist, album, dur, suffix, size),
        )
        if plays or play_date:
            con.execute(
                "INSERT INTO annotation VALUES ('u1', ?, 'media_file', ?, ?, 1)",
                (sid, plays, play_date),
            )
    con.commit()
    con.close()
    return str(path)


# ---------- 1. 热封面零 PG / 零新建客户端直出 + ETag / 304 ----------


@pytest.mark.asyncio
async def test_hot_cover_serves_from_disk_with_zero_pg_and_etag_304(tmp_path: Path, monkeypatch):
    cover_dir = tmp_path / "covers"
    sample = _png_bytes((120, 180, 240))
    fake_settings = SimpleNamespace(cover_cache_dir=str(cover_dir), navidrome_db="")

    # 预先写入磁盘缓存（模拟热封面）
    online_key, _, _ = music_media.cover_cache_key("online:kuwo:999", 80)
    lib_key, _, _ = music_media.cover_cache_key("al-hot1", 300)
    music_media._write_cover_cache(online_key, sample, fake_settings)
    music_media._write_cover_cache(lib_key, sample, fake_settings)

    class BoomPool:
        def acquire(self):
            raise AssertionError("热封面命中磁盘缓存时绝不能获取 PG 连接")

    class FakeAuth:
        async def principal(self, headers, host, cookies):
            return Principal(kind="owner", name="owner", scopes=frozenset({"read"}))

    monkeypatch.setattr(music_http.state, "auth", FakeAuth(), raising=False)
    monkeypatch.setattr(music_http.state, "pool", BoomPool(), raising=False)
    monkeypatch.setattr(music_http.state, "settings", fake_settings, raising=False)
    monkeypatch.setattr(music_http, "_music_conf", lambda: (_ for _ in ()).throw(AssertionError("热封面不应读 _music_conf")))
    monkeypatch.setattr(music_http, "_online_client", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("热封面不应建 OnlineClient")))
    monkeypatch.setattr(music_http, "_music_client", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("热封面不应建 music.Client")))

    def make_req(item_id: str, query: str = "", headers: list[tuple[bytes, bytes]] | None = None) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": f"/api/music/cover/{item_id}",
            "query_string": query.encode(),
            "headers": headers or [],
            "path_params": {"item_id": item_id},
            "client": ("127.0.0.1", 5000),
        }
        return Request(scope)

    # 在线小图热命中：200 + ETag，0 PG、0 客户端
    r1 = await music_http.api_music_cover(make_req("online:kuwo:999", "size=80"))
    assert r1.status_code == 200 and r1.body == sample
    etag = r1.headers.get("etag")
    assert etag and etag.startswith('"')

    # 带 If-None-Match 命中：直接 304，0 PG、0 客户端
    r2 = await music_http.api_music_cover(make_req("online:kuwo:999", "size=80", [(b"if-none-match", etag.encode())]))
    assert r2.status_code == 304 and r2.headers.get("etag") == etag and r2.body == b""

    # 曲库热封面同样 0 PG、0 客户端直出 + 304
    r3 = await music_http.api_music_cover(make_req("al-hot1", "size=300"))
    assert r3.status_code == 200 and r3.body == sample and r3.headers.get("etag") == etag
    r4 = await music_http.api_music_cover(make_req("al-hot1", "size=300", [(b"if-none-match", f"W/{etag}".encode())]))
    assert r4.status_code == 304

    # resolve_cover 本身对曲库热封面也优先命中磁盘，不打网关
    class BoomClient:
        async def cover(self, cid: str, size: int):
            raise AssertionError("热封面不应再打网关 getCoverArt")

    got_data, got_ct = await music_media.resolve_cover(BoomPool(), BoomClient(), "al-hot1", 300, settings=fake_settings)
    assert got_data == sample and got_ct == "image/png"


# ---------- 2. 连接池复用 + 密钥缓存 + 云端首页并发 ----------


@pytest.mark.asyncio
async def test_shared_http_pools_and_key_file_cache(tmp_path: Path):
    music_online._SHARED_CLIENTS.clear()
    music_online._KEY_FILE_CACHE.clear()
    music._SHARED_HTTP.clear()

    # 1) OnlineClient 无自定义 transport 时复用共享池，aclose 不关闭共享池
    c1 = music_online.OnlineClient("http://127.0.0.1:18383", "", "k1", "alice")
    c2 = music_online.OnlineClient("http://127.0.0.1:18383", "", "k1", "alice")
    c3 = music_online.OnlineClient("http://127.0.0.1:18383", "", "k2", "alice")
    assert c1.http is c2.http and c1.http is not c3.http
    await c1.aclose()
    assert not c2.http.is_closed

    # 自定义 transport 独立创建且 aclose 正常关闭
    priv = music_online.OnlineClient("http://online.test", "", "k1", "alice", transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert priv.http is not c1.http
    await priv.aclose()
    assert priv.http.is_closed

    # 2) music.Client 同样复用共享池且 aclose 不误关
    conf = music.Conf(url="http://127.0.0.1:4535", user="alice", password="pw")
    m1 = music.Client(conf)
    m2 = music.Client(conf)
    assert m1.http is m2.http
    await m1.aclose()
    assert not m2.http.is_closed
    m_priv = music.Client(conf, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert m_priv.http is not m1.http
    await m_priv.aclose()
    assert m_priv.http.is_closed

    # 3) COVER_SLOTS 已对齐到 12
    assert music_online.COVER_SLOTS == 12

    # 4) 密钥文件按 (mtime_ns, size) 缓存并在文件更新后刷新
    kf = tmp_path / "gw.key"
    kf.write_text("secret-v1\n", encoding="utf-8")
    assert music_online.read_key_file(str(kf)) == "secret-v1"
    kf.write_text("secret-v2-longer\n", encoding="utf-8")
    assert music_online.read_key_file(str(kf)) == "secret-v2-longer"


@pytest.mark.asyncio
async def test_online_home_fetches_status_and_shelves_in_parallel():
    active = 0
    peak = 0

    class AsyncDelayTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.06)
                p = request.url.path
                if p == "/providers":
                    return httpx.Response(200, json={"providers": [{"id": "netease", "label": "网易云"}]})
                if p in ("/cloud-account", "/qq-account", "/ytm-account"):
                    return httpx.Response(200, json={"loggedIn": p == "/cloud-account"})
                return httpx.Response(200, json={"tracks": [], "items": []})
            finally:
                active -= 1

    oc = music_online.OnlineClient("http://online.test", "", "k", "alice", transport=AsyncDelayTransport())
    t0 = time.monotonic()
    try:
        res = await oc.home()
    finally:
        await oc.aclose()
    elapsed = time.monotonic() - t0
    assert res["available"] is True and res["accounts"]["netease"]["loggedIn"] is True
    # 若串行两轮需 >= 0.12s，并发一轮应远小于 0.11s 且并发峰值 >= 6
    assert peak >= 6 and elapsed < 0.11


# ---------- 3. library_songs 缓存 + Safari 曲库播歌零冗余 getSong ----------


@pytest.mark.asyncio
async def test_library_songs_cache_and_safari_zero_getsong(tmp_path: Path, monkeypatch):
    music._LIBRARY_PAGE_CACHE.clear()
    music._FILE_INFO_CACHE.clear()
    db_path = _make_nd_db(
        tmp_path / "nd.db",
        [
            ("s1", "Alpha", "ArtistA", "Alb1", 200.0, "flac", 30_000_000, 5, "2026-11-20"),
            ("s2", "Beta", "ArtistB", "Alb2", 180.0, "ogg", 4_000_000, 2, "2026-11-21"),
            ("s3", "Gamma", "ArtistC", "Alb3", 210.0, "mp3", 8_000_000, 1, "2026-11-22"),
        ],
    )

    opens = 0
    orig_open = music.open_navidrome_ro

    def counting_open(p: str, *, timeout: float = 2.0):
        nonlocal opens
        opens += 1
        return orig_open(p, timeout=timeout)

    monkeypatch.setattr(music, "open_navidrome_ro", counting_open)
    p1 = music.library_songs(db_path, "alice", offset=0, size=2, sort="name")
    p2 = music.library_songs(db_path, "alice", offset=2, size=2, sort="name")
    assert p1 and p2 and [s["id"] for s in p1["songs"]] == ["s1", "s2"] and [s["id"] for s in p2["songs"]] == ["s3"]
    assert opens == 1, "翻页命中同一份排序缓存，不应再次扫 SQLite"

    # Safari 播 FLAC：本地索引缓存已就绪，零 Subsonic getSong 请求
    webm_dir = tmp_path / "webm"
    fake_settings = SimpleNamespace(
        navidrome_db=db_path,
        music_webm_cache_dir=str(webm_dir),
        music_webm_cache_max_mb=100,
        music_indexed_cache_max_mb=100,
    )
    monkeypatch.setattr(music_http.state, "settings", fake_settings, raising=False)
    monkeypatch.setattr(music_http.state, "music_variant_caches", None, raising=False)
    # 564fa7a8（12-04）起要读源文件版本，会建客户端；要守的是不打 getSong
    async def no_getsong(self, song_id):
        raise AssertionError("有本地 navidrome.db 时 Safari 不应再打 Subsonic getSong")
    monkeypatch.setattr(music.Client, "song_file", no_getsong)

    conf = music.Conf(url="http://127.0.0.1:4535", user="alice", password="pw")
    # 本地索引查得到这两首：FLAC、Ogg 都不再向 Subsonic 要 getSong（缓存命中与否另有缓存测试管）
    for sid in ("s1", "s2"):
        await music_http._music_cached_stream(conf, sid, None)


# ---------- 4. _music_conf 短 TTL 缓存与主动失效 ----------


@pytest.mark.asyncio
async def test_music_conf_caches_for_short_ttl_and_invalidates(monkeypatch):
    music_http.invalidate_music_conf_cache()
    sealer = Sealer(new_key())
    fetches = 0

    class FakeConn:
        async def fetch(self, sql: str, *args):
            nonlocal fetches
            fetches += 1
            return [
                {"key": "music.url", "value": "http://127.0.0.1:4535"},
                {"key": "music.user", "value": "alice"},
                {"key": "music.password", "value": sealer.seal("pw")},
            ]

    class FakePool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return FakeConn()

                async def __aexit__(self_inner, *exc):
                    return None

            return _Ctx()

    monkeypatch.setattr(music_http.state, "pool", FakePool(), raising=False)
    monkeypatch.setattr(music_http.state, "sealer", sealer, raising=False)
    monkeypatch.setattr(music_http.state, "settings", SimpleNamespace(navidrome_db=""), raising=False)

    c1 = await music_http._music_conf()
    c2 = await music_http._music_conf()
    assert c1 is c2 and fetches == 1
    music_http.invalidate_music_conf_cache()
    c3 = await music_http._music_conf()
    assert c3.user == "alice" and fetches == 2


# ---------- 5. 歌词冷查竞速不死等慢源，且后台拿到更优逐字词后自动更新缓存 ----------


@pytest.mark.asyncio
async def test_lyrics_cold_lookup_races_fast_source_and_upgrades_in_background(monkeypatch):
    monkeypatch.setattr(music_media, "LYRIC_RACE_GRACE", 0.05)
    music_media._LYRIC_FLIGHTS.clear()
    saved_writes: list[dict[str, Any]] = []

    class FakeConn:
        def transaction(self):
            class _Tx:
                async def __aenter__(self_inner):
                    return self_inner

                async def __aexit__(self_inner, *exc):
                    return None

            return _Tx()

        async def fetchval(self, sql: str, *args):
            return None

        async def fetchrow(self, sql: str, *args):
            return None

        async def execute(self, sql: str, *args):
            if "INSERT INTO music_lyrics_cache" in sql:
                saved_writes.append({"song_id": args[0], "synced": args[1], "lines": args[2], "source": args[3]})

    class FakePool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return FakeConn()

                async def __aexit__(self_inner, *exc):
                    return None

            return _Ctx()

    class FakeClient:
        async def lyrics(self, sid: str):
            return {"synced": False, "lines": []}

        async def song(self, sid: str):
            return {"id": sid, "title": "群青", "artist": "YOASOBI", "album": "THE BOOK 2", "duration": 248.0}

    class RaceTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if host == "music.163.com" and request.url.path == "/api/cloudsearch/pc":
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 12345, "name": "群青", "ar": [{"name": "YOASOBI"}], "dt": 248000},
                ]}})
            if host == "music.163.com" and request.url.path == "/api/song/lyric":
                return httpx.Response(200, json={
                    "lrc": {"lyric": "[00:01.00]ああ いつものように\n[00:05.00]過ぎる日々にあくびが出る\n[00:09.00]さんざめく夜\n[00:13.00]越え今日も"},
                    "tlyric": {"lyric": "[00:01.00]啊啊 一如往常地\n[00:05.00]在流逝的日子里打哈欠\n[00:09.00]喧闹的夜晚\n[00:13.00]今天也跨越"},
                })
            if host == "lddc.test":
                # 模拟 20s 慢源（此处缩为 0.35s）：稍后返回带逐字时间轴的更优歌词
                await asyncio.sleep(0.35)
                return httpx.Response(200, json={
                    "schema": "bilimusic-lddc-lyrics-v1",
                    "candidates": [{
                        "title": "群青",
                        "artist": "YOASOBI",
                        "durationSeconds": 248.0,
                        "timingKind": "word",
                        "lyricLines": [
                            {"startMilliseconds": 1000, "endMilliseconds": 3000, "text": "ああ いつものように", "words": [
                                {"startMilliseconds": 1000, "endMilliseconds": 1800, "text": "ああ"},
                                {"startMilliseconds": 2000, "endMilliseconds": 3000, "text": "いつものように"},
                            ]},
                            {"startMilliseconds": 5000, "endMilliseconds": 8000, "text": "過ぎる日々にあくびが出る", "words": [
                                {"startMilliseconds": 5000, "endMilliseconds": 6500, "text": "過ぎる日々に"},
                                {"startMilliseconds": 6500, "endMilliseconds": 8000, "text": "あくびが出る"},
                            ]},
                            {"startMilliseconds": 9000, "endMilliseconds": 11000, "text": "さんざめく夜", "words": [
                                {"startMilliseconds": 9000, "endMilliseconds": 10000, "text": "さんざめく"},
                                {"startMilliseconds": 10000, "endMilliseconds": 11000, "text": "夜"},
                            ]},
                            {"startMilliseconds": 13000, "endMilliseconds": 15000, "text": "越え今日も", "words": [
                                {"startMilliseconds": 13000, "endMilliseconds": 14000, "text": "越え"},
                                {"startMilliseconds": 14000, "endMilliseconds": 15000, "text": "今日も"},
                            ]},
                        ],
                    }],
                })
            if host == "lrclib.net":
                await asyncio.sleep(0.35)
                return httpx.Response(200, json=[])
            return httpx.Response(404)

    fake_settings = SimpleNamespace(
        music_lyrics_url="",
        music_lyrics_token=None,
        music_lddc_url="https://lddc.test/v1/lyrics/resolve",
        music_lddc_token=SecretStr("tok"),
    )
    t0 = time.monotonic()
    res = await music_media.resolve_lyrics(
        FakePool(), FakeClient(), "so-race-1", settings=fake_settings, media_transport=RaceTransport(), external_enabled=True,
    )
    elapsed = time.monotonic() - t0
    # 必须迅速返回（不死等 0.35s 的慢源）
    assert elapsed < 0.25
    assert res["synced"] is True and res["source"] == "netease" and len(res["lines"]) == 4

    # 等后台慢源收尾：缓存应自动升级为带逐字时间轴且保留译文的版本
    assert music_media._LYRIC_BG_TASKS
    await asyncio.gather(*list(music_media._LYRIC_BG_TASKS))
    assert len(saved_writes) == 2
    upgraded = saved_writes[-1]
    assert any(ln.get("w") for ln in upgraded["lines"])
    assert any(ln.get("sub") for ln in upgraded["lines"])


# ---------- 6. 音乐人页首屏快返 + hasMore 续翻 + artist_lookup 四家并发 ----------


@pytest.mark.asyncio
async def test_artist_first_screen_cap_has_more_and_concurrent_lookup(monkeypatch):
    assert music_artist.CATALOG_GATE == (8, 0.08)
    assert music_artist.SEARCH_GATE == (4, 0.15)
    assert music_artist.SONG_PAGES == {"netease": 4, "qq": 3}
    assert music_artist.SEARCH_PAGES == {"kuwo": 2, "youtube": 1}

    monkeypatch.setattr(music_artist, "_ONLINE", {})
    monkeypatch.setattr(music_artist, "_GATES", {})
    monkeypatch.setattr(music_artist, "CATALOG_GATE", (8, 0.0))

    class ManyPageOnline:
        async def browse(self, kind: str, params: dict[str, str]):
            off = int(params.get("offset") or 0)
            if kind == "artist-songs" and params.get("order") == "hot":
                return {"tracks": [{"id": "online:netease:hot0", "provider": "netease", "title": "Hot0", "artist": "A", "duration": 200}]}
            if kind == "artist-songs":
                page_no = off // 30
                nxt = (page_no + 1) * 30 if page_no < 6 else None
                return {"tracks": [{"id": f"online:netease:p{page_no}", "provider": "netease", "title": f"Song{page_no}", "artist": "A", "duration": 200}], "nextOffset": nxt}
            return {"albums": [], "artist": {}, "nextOffset": None}

    first = await music_artist.catalog_works(ManyPageOnline(), "netease", "a-fast", deep=True)
    # 网易云首屏 4 页（p0..p3）+ 热门 1 首，并保留 more=True 指向第 5 页（offset=120）
    assert len(first["songs"]) == 5 and first["more"] is True and first["next"]["songs"] == 120

    more = await music_artist.catalog_works(ManyPageOnline(), "netease", "a-fast", deep=True, more_pages=music_artist.MORE_STEP_PAGES)
    assert len(more["songs"]) == 8 and more["more"] is False

    # lookup_online_artist_concurrent：网易云快返时立即返回并取消慢源，不必等 0.35s 的 kuwo/youtube
    monkeypatch.setattr(music_artist, "_ONLINE", {})
    monkeypatch.setattr(music_artist, "_GATES", {})
    monkeypatch.setattr(music_artist, "CATALOG_GATE", (8, 0.0))
    monkeypatch.setattr(music_artist, "SEARCH_GATE", (4, 0.0))

    class RacingLookupOnline:
        async def _call(self, method: str, path: str, **kw):
            src = (kw.get("params") or {}).get("source")
            if src == "netease":
                await asyncio.sleep(0.02)
                return {"artists": [{"id": "777", "name": "FastArtist"}]}
            await asyncio.sleep(0.35)
            return {"artists": []}

        async def search(self, q: str, *, kind: str = "song", sources: str = "kuwo", offset: int = 0):
            await asyncio.sleep(0.35)
            return {"tracks": []}

    t0 = time.monotonic()
    hit = await music_artist.lookup_online_artist_concurrent(RacingLookupOnline(), "FastArtist")
    assert hit == {"provider": "netease", "ref": "777", "name": "FastArtist"}
    assert time.monotonic() - t0 < 0.15


# ---------- 7. 彻底消除「持 PG 连接等外网」（MV / 字幕 / 曲绘天气） ----------


@pytest.mark.asyncio
async def test_no_pg_connection_held_during_external_network(monkeypatch):
    class TrackPool:
        def __init__(self, *, mv_row=None, subs_row=None):
            self.checked_out = 0
            self.mv_row = mv_row
            self.subs_row = subs_row

        def acquire(self):
            pool_ref = self

            class _Conn:
                @asynccontextmanager
                async def transaction(self):
                    yield

                async def fetchrow(self, sql: str, *args):
                    if "FROM music_mv_subs" in sql:
                        return pool_ref.subs_row
                    if "FROM music_mv" in sql:
                        return pool_ref.mv_row
                    return None

                async def fetch(self, sql: str, *args):
                    return []

                async def fetchval(self, sql: str, *args):
                    return None

                async def execute(self, sql: str, *args):
                    if "INSERT INTO music_mv(" in sql:
                        pool_ref.mv_row = {
                            "video_id": args[2], "candidates": args[3], "picked_by": args[6],
                            "bad": args[4], "checked_at": args[5], "rules": args[7],
                        }
                    return "OK"

            class _Ctx:
                async def __aenter__(self_inner):
                    pool_ref.checked_out += 1
                    return _Conn()

                async def __aexit__(self_inner, *exc):
                    pool_ref.checked_out -= 1

            return _Ctx()

    # 1) music_mv.find_with_pool：发外网搜索期间 checked_out 必须为 0
    pool_mv = TrackPool()

    class FakeOnline:
        async def search(self, source: str, q: str):
            assert pool_mv.checked_out == 0, "MV 搜索外网期间绝不能持有 PG 连接"
            return [{"ref": "youtube:F9eCSWEJYjk", "title": "理芽 - 食虫植物 (Official Music Video)", "duration": 170}]

    res_mv = await music_mv.find_with_pool(
        pool_mv, FakeOnline(), "owner", {"id": "s1", "title": "食虫植物", "artist": "理芽", "album": "", "duration": 168},
    )
    assert res_mv["searched"] is True and res_mv["video"]["id"] == "F9eCSWEJYjk" and pool_mv.checked_out == 0

    # 2) music_mv.subtitles_with_pool：调 yt-dlp 抓字幕期间 checked_out 必须为 0
    pool_sub = TrackPool()

    async def fake_fetch(vid: str):
        assert pool_sub.checked_out == 0, "抓 MV 字幕期间绝不能持有 PG 连接"
        return {"lang": "ja", "sub_lang": None, "lines": [{"t": 1000, "d": 500, "text": "一句"}]}

    res_sub = await music_mv.subtitles_with_pool(pool_sub, "F9eCSWEJYjk", fake_fetch)
    assert res_sub["synced"] is True and pool_sub.checked_out == 0

    # 3) music_song_art.consider：调 Open-Meteo 天气外网期间 checked_out 必须为 0
    pool_art = TrackPool()
    music_song_art._weather_cache.update(at=0.0, value=None)
    weather_called = False

    def weather_handler(req: httpx.Request) -> httpx.Response:
        nonlocal weather_called
        weather_called = True
        assert pool_art.checked_out == 0, "取 Open-Meteo 天气期间绝不能持有 PG 连接"
        return httpx.Response(200, json={"current": {"weather_code": 0, "temperature_2m": 20}})

    async def fake_read_prefs(conn, *, include_affinity):
        return {
            "subject": "scenery", "style": "auto", "style_fixed": "", "moment": True, "count": "auto", "cast": {},
            "album_reuse": False, "auto_favorites": True, "auto_all": True,
        }

    async def fake_locked(conn):
        return False

    async def fake_claim(conn, sealer, **kw):
        assert pool_art.checked_out == 1
        return {"action": "ready", "reason": "cached", "atelier_work_id": 1, "stamp": "s"}

    monkeypatch.setattr(music_song_art, "read_prefs", fake_read_prefs)
    monkeypatch.setattr(music_song_art, "_locked", fake_locked)
    monkeypatch.setattr(music_song_art, "_claim", fake_claim)
    st = SimpleNamespace(pool=pool_art, sealer=Sealer(new_key()), weather_transport=httpx.MockTransport(weather_handler))
    out_art = await music_song_art.consider(st, song_id="s1", title="歌", artist="人", album="专", album_id="al1")
    assert weather_called and out_art["mode"] == "art" and pool_art.checked_out == 0


# ---------- 8. music_recs 批量查本地 navidrome.db 消灭 N+1 getSong + music_bring 缓存 ----------


@pytest.mark.asyncio
async def test_recs_batch_library_songs_eliminates_n_plus_1_and_bring_reuses_cache(tmp_path: Path, monkeypatch):
    music_match.forget()
    music_bring._LIBRARY_CACHE.clear()
    rows = [(f"L{i}", f"曲目{i}", f"歌手{i}", f"专辑{i}", 200.0, "flac", 20_000_000, i + 1, "2026-11-20") for i in range(20)]
    db_path = _make_nd_db(tmp_path / "recs_nd.db", rows)

    lookup = music_recs.lookup_cached(db_path, music_online.local_library_rows, user="alice")
    assert lookup is not None

    subsonic_calls: list[str] = []

    async def spy_fetch_song(sid: str):
        subsonic_calls.append(sid)
        raise AssertionError("本地 navidrome.db 已批量取齐，不应再逐首打 Subsonic getSong")

    online_tracks = [
        {"id": f"online:netease:{100 + i}", "title": f"曲目{i}", "artist": f"歌手{i}", "album": "", "duration": 200.0,
         "provider": "netease", "sourceLabel": "网易云", "online": True}
        for i in range(20)
    ]
    pool = await music_recs.build(
        [], {"ne_daily": online_tracks},
        sig=music_recs.signals([]), avoid=set(), heard=set(), long_ago="2026-09-01T00:00:00+00:00",
        lookup=lookup, fetch_song=spy_fetch_song, limit=48,
    )
    assert len(pool) == 20 and subsonic_calls == []
    by_id = {s["id"]: s for s in pool}
    assert by_id["L5"]["online"] is False and by_id["L5"]["playCount"] == 6 and by_id["L5"]["starred"] is True

    # music_bring.Library.load 复用 music_match 缓存，不再重开 SQLite
    opens = 0
    orig_open = music.open_navidrome_ro

    def count_open(p: str, *, timeout: float = 2.0):
        nonlocal opens
        opens += 1
        return orig_open(p, timeout=timeout)

    monkeypatch.setattr(music, "open_navidrome_ro", count_open)
    lib1 = await music_bring.Library.load_async(db_path)
    lib2 = await music_bring.Library.load_async(db_path)
    assert lib1 is lib2 and lib1.has("曲目3", "歌手3", 200.0)
    assert opens == 1
