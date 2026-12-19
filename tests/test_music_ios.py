"""音栖通过真实 HTTP 路由访问临时 Navidrome 曲库和磁盘缓存。"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.testclient import TestClient

from browser_env import needs_browser
from hakoniwa import http_core, music, music_http, music_remux, music_integrity, music_integrity_cache
from hakoniwa.auth import Principal
from hakoniwa.config import Settings
from test_music_remux import make_ogg_opus
from test_music_payload import playable_m4a as make_m4a

STREAM = "/api/music/stream"
QUEUE = "/api/music/webm"
SAFARI = "Mozilla/5.0 AppleWebKit/605.1.15 Safari/605.1.15"
CHROME = "Mozilla/5.0 AppleWebKit/537.36 Chrome/203.0.113.1"


def admit_draft(client, path):
    """Warm-cache fixtures go through the same full admission as real uploads."""
    async def admit():
        validated = await music_integrity.validate(path)
        assert await music_integrity_cache.admit(path, validated)
    client.portal.call(admit)
    return path


@pytest.fixture
def player(tmp_path, monkeypatch):
    db = tmp_path / "navidrome.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
          CREATE TABLE media_file (id TEXT PRIMARY KEY, size INTEGER, title TEXT, suffix TEXT,
                                   missing BOOL, duration REAL, bit_rate INTEGER);
          CREATE TABLE annotation (item_id TEXT, item_type TEXT, play_count INTEGER);
          INSERT INTO media_file VALUES
            ('opus', 100, 'Opus', 'opus', 0, 5, 201),
            ('vorbis', 100, 'Vorbis', 'ogg', 0, 5, 200),
            ('oga', 100, 'Oga', 'oga', 0, 5, 150),
            ('flac', 100, 'FLAC', 'flac', 0, 5, 800),
            ('mp3', 100, 'MP3', 'mp3', 0, 5, 200),
            ('proxy', 100, 'Proxy', 'm4a', 0, 5, 199),
            ('missing', 100, 'Missing', 'opus', 1, 5, 350);
          INSERT INTO annotation VALUES ('vorbis', 'media_file', 20), ('opus', 'media_file', 5),
                                        ('flac', 'media_file', 15);
        """)
    root = tmp_path / "webm"
    conf = music.Conf("https://navidrome.test", "test", "fake-password")

    def upstream(request):
        sid = request.url.params["id"]
        if request.url.path == "/rest/getSong" and sid in ("unknown", "missing"):
            return httpx.Response(200, json={"subsonic-response": {"status": "failed", "error": {"code": 70}}})
        assert request.url.path == "/rest/stream"
        if sid == "proxy":
            assert request.headers["Range"] == "bytes=0-1"
            return httpx.Response(206, stream=httpx.ByteStream(b"ab"), headers={
                "Content-Type": "audio/mp4", "Content-Range": "bytes 0-1/100",
            })
        if sid == "flac":
            return httpx.Response(200, stream=httpx.ByteStream(b"x" * 100), headers={"Content-Type": "audio/flac"})
        return httpx.Response(302, headers={"Location": f"https://cdn.test/{sid}"})

    state = music_http.state
    monkeypatch.setattr(state, "settings", Settings(_env_file=None, navidrome_db=str(db), music_webm_cache_dir=str(root)), raising=False)
    auth = SimpleNamespace(principal=AsyncMock(return_value=Principal("owner", "test")))
    monkeypatch.setattr(state, "auth", auth, raising=False)
    monkeypatch.setattr(state, "music_transport", httpx.MockTransport(upstream), raising=False)
    monkeypatch.setattr(state, "music_variant_caches", {}, raising=False)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    monkeypatch.setattr(music_http.viewer, "writes_allowed", lambda: False)
    monkeypatch.setattr(music_http, "_music_conf", AsyncMock(return_value=conf))
    monkeypatch.setattr(music_http, "_variant_boost", {})
    with TestClient(Starlette(routes=music_http.routes()), follow_redirects=False) as client:
        yield client, root


@pytest.mark.parametrize("ua", [SAFARI, CHROME])
def test_ios_never_gets_webm_and_reports_original_redirect(player, ua):
    client, root = player
    legacy = music_remux.ogg_to_webm(make_ogg_opus(n=250))
    music_remux.VariantCache(str(root), 64).put("opus", 100, legacy)
    ordinary = client.get(f"{STREAM}/opus", headers={"User-Agent": ua})
    assert ordinary.status_code == (200 if ua == SAFARI else 302)
    assert "X-Music-Variant" not in ordinary.headers
    if ua == SAFARI:
        assert ordinary.content == legacy and ordinary.headers["content-type"] == "audio/webm"
    for profile in ("ios", "ios-saver"):
        r = client.get(f"{STREAM}/opus", params={"profile": profile}, headers={"User-Agent": ua})
        assert r.status_code == 302 and r.headers["location"] == "https://cdn.test/opus"
        assert r.headers["X-Music-Variant"] == "original"
    for invalid in ("", "android"):
        assert client.get(f"{STREAM}/opus", params={"profile": invalid}).status_code == 400


def test_ios_cache_hit_range_saver_threshold_and_fallback(player):
    client, root = player
    apple = make_m4a("opus")
    saver = make_m4a("aac")
    assert client.put(f"{QUEUE}/opus?size=100&variant=apple", content=apple).status_code == 200
    missing_saver = client.get(f"{STREAM}/opus?profile=ios-saver", headers={"Range": "bytes=0-9"})
    assert missing_saver.status_code == 206 and missing_saver.content == apple[:10]
    assert missing_saver.headers["content-type"] == "audio/mp4"
    assert missing_saver.headers["X-Music-Variant"] == "apple"
    assert missing_saver.headers["Content-Range"] == f"bytes 0-9/{len(apple)}"
    assert client.put(f"{QUEUE}/opus?size=100&variant=saver", content=saver).status_code == 200
    for profile, variant, payload in (("ios", "apple", apple), ("ios-saver", "saver", saver)):
        r = client.get(f"{STREAM}/opus?profile={profile}")
        assert r.status_code == 200 and r.content == payload and r.headers["X-Music-Variant"] == variant

    assert client.put(f"{QUEUE}/vorbis?size=100&variant=apple", content=saver).status_code == 200
    music_remux.VariantCache(str(root / "saver"), 64, "saver").put("vorbis", 100, saver)
    boundary = client.get(f"{STREAM}/vorbis?profile=ios-saver")
    assert boundary.status_code == 200 and boundary.headers["X-Music-Variant"] == "apple"
    r = client.get(f"{STREAM}/mp3?profile=ios-saver")
    assert r.status_code == 302 and r.headers["X-Music-Variant"] == "original"
    assert r.headers["content-type"] == "audio/mpeg" and r.headers["X-Music-Suffix"] == "mp3"
    assert client.put(f"{QUEUE}/flac?size=100&variant=saver", content=saver).status_code == 200
    assert client.get(f"{STREAM}/flac?profile=ios").headers["X-Music-Variant"] == "original"
    assert client.get(f"{STREAM}/flac?profile=ios-saver").headers["X-Music-Variant"] == "saver"


def test_ios_redirect_sets_audio_content_type_and_suffix_header(player, monkeypatch):
    client, _ = player
    def redirect_upstream(request):
        sid = request.url.params["id"]
        return httpx.Response(302, headers={"Location": f"https://cdn.test/{sid}"})
    monkeypatch.setattr(music_http.state, "music_transport", httpx.MockTransport(redirect_upstream), raising=False)
    for sid, expected_mime, expected_suffix in (
        ("flac", "audio/flac", "flac"),
        ("mp3", "audio/mpeg", "mp3"),
        ("proxy", "audio/mp4", "m4a"),
    ):
        r = client.get(f"{STREAM}/{sid}?profile=ios")
        assert r.status_code == 302 and r.headers["location"] == f"https://cdn.test/{sid}"
        assert r.headers["X-Music-Variant"] == "original"
        assert r.headers["content-type"] == expected_mime
        assert r.headers["X-Music-Suffix"] == expected_suffix


def test_ios_original_proxy_and_online(player, monkeypatch):
    client, _ = player
    proxy = client.get(f"{STREAM}/proxy?profile=ios", headers={"Range": "bytes=0-1"})
    assert proxy.status_code == 206 and proxy.content == b"ab"
    assert proxy.headers["X-Music-Variant"] == "original"
    assert proxy.headers["Content-Range"] == "bytes 0-1/100"
    upstream = SimpleNamespace(
        stream_response=AsyncMock(return_value=Response(b"cd", status_code=206, media_type="audio/mpeg")),
        aclose=AsyncMock(),
    )
    async def _upstream(conf=None):
        return upstream
    monkeypatch.setattr(music_http, "_online_client", _upstream)
    online = client.get(f"{STREAM}/online:netease:123?profile=ios-saver", headers={"Range": "bytes=0-1"})
    assert online.status_code == 206 and online.content == b"cd"
    assert online.headers["X-Music-Variant"] == "original"
    upstream.stream_response.assert_awaited_once_with("online:netease:123", "bytes=0-1")
    upstream.aclose.assert_awaited_once()


def test_pending_groups_versions_prioritizes_requests_and_keeps_old_protocol(player):
    client, _ = player

    def pending(**params):
        response = client.get(f"{QUEUE}/pending", params=params)
        assert response.status_code == 200
        assert response.json()["left"] == len(response.json()["songs"])
        return response.json()["songs"]

    legacy = pending()
    assert [s["id"] for s in legacy] == ["vorbis", "opus", "oga"]
    assert all(set(s) == {"id", "size", "title", "url"} for s in legacy)
    assert pending(variants="saver") == []
    assert [s["id"] for s in pending(variants="apple")] == ["vorbis", "opus", "oga"]
    entire_library = pending(variants="saver", saver_all=1)
    assert [s["id"] for s in entire_library] == ["flac", "opus"]
    assert entire_library[1]["url"] == "https://cdn.test/opus"
    cached_url = entire_library[0]["url"]
    assert cached_url == "/api/music/lyrics/align/flac/audio"
    assert client.get(cached_url).content == b"x" * 100
    assert client.get(f"{QUEUE}/pending?variants=original").status_code == 400

    client.get(f"{STREAM}/oga?profile=ios")
    client.get(f"{STREAM}/opus?profile=ios-saver")
    combined = pending(variants="webm,apple,saver")
    assert [(s["id"], s["variants"]) for s in combined] == [
        ("opus", ["webm", "apple", "saver"]), ("oga", ["webm", "apple"]), ("vorbis", ["webm", "apple"]),
    ]
    assert [s["id"] for s in pending(variants="saver")] == ["opus"]
    assert client.put(f"{QUEUE}/opus?size=100&variant=saver", content=make_m4a()).status_code == 200
    assert pending(variants="saver") == []
    assert client.post(f"{QUEUE}/need/oga").status_code == 200
    assert [s["id"] for s in pending()] == ["oga", "vorbis", "opus"]


@pytest.mark.parametrize(("song", "variant", "size", "content", "status", "error"), [
    ("unknown", "apple", 100, b"", 404, "not_applicable"),
    ("missing", "apple", 100, b"", 404, "not_applicable"),
    ("flac", "apple", 100, b"", 404, "not_applicable"),
    ("vorbis", "saver", 100, b"", 404, "not_applicable"),
    ("vorbis", "original", 100, b"", 400, "variant"),
    ("opus", "apple", 101, b"", 409, "size"),
    ("opus", "apple", 100, b"wrong file", 400, "bad_mp4"),
    ("opus", "apple", 100, make_m4a("aac"), 400, "bad_mp4"),
    ("opus", "apple", 100, make_m4a("opus", 15), 400, "duration"),
    ("flac", "saver", 100, make_m4a("mp3"), 400, "bad_mp4"),
    ("flac", "saver", 100, make_m4a("opus"), 400, "bad_mp4"),
])
def test_upload_rejects_inapplicable_or_bad_versions(player, song, variant, size, content, status, error):
    client, root = player
    r = client.put(f"{QUEUE}/{song}", params={"variant": variant, "size": size}, content=content)
    assert (r.status_code, r.json()["error"]) == (status, error)
    assert not list(root.rglob("*.m4a"))


def test_upload_limits_content_with_or_without_content_length(player, monkeypatch):
    client, _ = player
    monkeypatch.setattr(music_remux, "MAX_VARIANT_BYTES", 10)
    for body in (b"1" * 11, iter([b"1" * 6, b"2" * 5])):
        assert client.put(f"{QUEUE}/opus?size=100&variant=apple", content=body).status_code == 413


def test_catalog_snapshot_etag_and_replaygain_fields(tmp_path, monkeypatch):
    db = tmp_path / "navidrome.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
          CREATE TABLE user (id TEXT PRIMARY KEY, user_name TEXT);
          CREATE TABLE media_file (id TEXT PRIMARY KEY, title TEXT, artist TEXT, artist_id TEXT,
                                   album TEXT, album_id TEXT, duration REAL, track_number INTEGER,
                                   year INTEGER, suffix TEXT, bit_rate INTEGER, created_at TEXT,
                                   size INTEGER, rg_track_gain REAL, rg_track_peak REAL, missing BOOL);
          CREATE TABLE annotation (item_id TEXT, item_type TEXT, user_id TEXT, play_count INTEGER, starred BOOL, play_date TEXT);
          CREATE TABLE playlist (id TEXT PRIMARY KEY, name TEXT, comment TEXT, duration REAL, song_count INTEGER, owner_id TEXT, public BOOL);
          CREATE TABLE playlist_tracks (id INTEGER PRIMARY KEY, playlist_id TEXT, media_file_id TEXT);
          INSERT INTO user VALUES ('u1', 'test');
          INSERT INTO media_file VALUES
            ('s1', '初言', '花譜', 'ar1', '観測', 'al1', 222.0, 1, 2024, 'flac', 900, '2026-11-01', 25000000, -7.2, 0.98, 0),
            ('s2', '白春夢', '花譜', 'ar1', '観測', 'al1', 261.0, 2, 2024, 'mp3', 320, '2026-11-02', 6000000, NULL, NULL, 0);
          INSERT INTO annotation VALUES ('s1', 'media_file', 'u1', 12, 1, '2026-12-01'), ('al1', 'album', 'u1', 15, 1, '2026-12-01');
          INSERT INTO playlist VALUES ('pl1', '通勤', '', 483.0, 2, 'u1', 0);
          INSERT INTO playlist_tracks VALUES (1, 'pl1', 's1'), (2, 'pl1', 's2');
        """)
    conf = music.Conf("https://navidrome.test", "test", "fake-password")
    state = music_http.state
    monkeypatch.setattr(state, "settings", Settings(_env_file=None, navidrome_db=str(db)), raising=False)
    auth = SimpleNamespace(principal=AsyncMock(return_value=Principal("owner", "test")))
    monkeypatch.setattr(state, "auth", auth, raising=False)
    monkeypatch.setattr(music_http, "_music_conf", AsyncMock(return_value=conf))
    with TestClient(Starlette(routes=music_http.routes())) as client:
        r1 = client.get("/api/music/catalog")
        assert r1.status_code == 200
        etag = r1.headers["etag"]
        body = r1.json()
        assert len(body["songs"]) == 2 and len(body["albums"]) == 1 and len(body["artists"]) == 1
        by_id = {s["id"]: s for s in body["songs"]}
        assert by_id["s1"]["size"] == 25000000 and by_id["s1"]["trackGain"] == pytest.approx(-7.2)
        assert by_id["s1"]["trackPeak"] == pytest.approx(0.98) and by_id["s1"]["starred"] is True
        assert "trackGain" not in by_id["s2"]
        assert body["playlists"][0]["songIds"] == ["s1", "s2"]
        r2 = client.get("/api/music/catalog", headers={"If-None-Match": etag})
        assert r2.status_code == 304


def test_pending_saver_priority_selects_starred_and_top_played(player):
    client, _ = player
    r = client.get(f"{QUEUE}/pending", params={"variants": "saver", "saver_priority": 1})
    assert r.status_code == 200
    assert [s["id"] for s in r.json()["songs"]] == ["flac"]



def test_webkit_flac_first_range_and_repeated_seeks_are_indexed_lossless(player, monkeypatch):
    import io
    import random
    import av

    client, root = player
    raw = io.BytesIO()
    # 前静后响，按平均码率估算字节偏移会跳错位置。
    with av.open(raw, "w", format="flac") as dst:
        stream = dst.add_stream("flac", rate=44100)
        stream.layout = "mono"
        frame = av.AudioFrame(format="s16", layout="mono", samples=44100 * 5)
        frame.sample_rate = 44100
        pcm = bytes(44100 * 4) + random.Random(4).randbytes(44100 * 6)
        frame.planes[0].update(pcm)
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            dst.mux(packet)
    source = raw.getvalue()
    with sqlite3.connect(root.parent / "navidrome.db") as db:
        db.execute("UPDATE media_file SET size=? WHERE id='flac'", (len(source),))
    calls = []

    def upstream(req):
        calls.append(req.headers.get("range"))
        return httpx.Response(200, stream=httpx.ByteStream(source), headers={"content-type": "audio/flac"})

    monkeypatch.setattr(music_http.state, "music_transport", httpx.MockTransport(upstream))
    def get(byte_range=None):
        return client.get(f"{STREAM}/flac", headers={"User-Agent": SAFARI, **({"Range": byte_range} if byte_range else {})})

    first = get("bytes=0-1")
    full = get()
    assert first.status_code == 206 and first.content == full.content[:2]
    assert full.headers["content-type"] == "audio/mp4"
    assert full.content.index(b"moov") < full.content.index(b"mdat")
    assert get("bytes=-64").content == full.content[-64:]
    assert calls == [None]
    with av.open(io.BytesIO(full.content)) as src:
        audio = src.streams.audio[0]
        assert audio.duration * audio.time_base == 5
        assert b"".join(bytes(f.planes[0])[:2*f.samples] for f in src.decode(audio)) == pcm
        for second in (4, 1, 3):
            src.seek(int(second / audio.time_base), stream=audio)
            frame = next(src.decode(audio))
            assert frame.pts <= second * 44100 < frame.pts + frame.samples
    assert client.get(f"{STREAM}/flac", headers={"User-Agent": CHROME}).content == source


def test_webm_request_priority_survives_dispatch_and_failed_upload(player):
    client, _ = player
    assert client.post(f"{QUEUE}/need/oga").status_code == 200

    def first():
        r = client.get(f"{QUEUE}/pending?variants=webm&limit=1")
        assert r.status_code == 200
        return r.json()["songs"][0]["id"]

    assert first() == "oga"
    # Fetching work is not a completion acknowledgement: download/conversion or
    # upload may fail, and the song the listener requested must stay prioritized.
    assert first() == "oga"
    assert client.put(f"{QUEUE}/oga?size=100", content=b"broken").status_code == 400
    assert first() == "oga"
    valid = music_remux.ogg_to_webm(make_ogg_opus(n=250))
    assert client.put(f"{QUEUE}/oga?size=100", content=valid).status_code == 200
    assert ("oga", "webm") not in music_http._variant_boost
    assert first() == "vorbis"


def test_invalid_webm_timing_never_becomes_a_successful_cache_entry(player):
    import struct
    client, root = player
    raw = bytearray(music_remux.ogg_to_webm(make_ogg_opus(n=250)))
    at = raw.index(b'\x44\x89\x88') + 3
    raw[at:at+8] = struct.pack('>d', float('nan'))
    response = client.put(f"{QUEUE}/opus?size=100", content=bytes(raw))
    assert response.status_code == 400
    assert not music_remux.VariantCache(str(root),64).has('opus',100)
    pending = client.get(f'{QUEUE}/pending?variants=webm').json()['songs']
    assert 'opus' in [song['id'] for song in pending]
    valid = music_remux.ogg_to_webm(make_ogg_opus(n=250))
    assert client.put(f'{QUEUE}/opus?size=100', content=valid).status_code == 200
    assert client.get(f'{STREAM}/opus', headers={'User-Agent': SAFARI}).content == valid


def test_pending_can_exclude_attempted_tracks_without_hiding_remaining_work(player):
    client, _ = player
    response = client.post(f'{QUEUE}/pending?variants=webm&limit=1', json={'exclude':['vorbis']})
    assert response.status_code == 200
    data = response.json()
    assert data['left'] == 3
    assert [song['id'] for song in data['songs']] == ['opus']
    response = client.post(f'{QUEUE}/pending?variants=webm', json={'exclude':['vorbis','opus','oga']})
    assert response.status_code == 200
    assert response.json()['songs'] == [] and response.json()['left'] == 3
    # Exclusion belongs to one worker pass, never a persistent failure flag.
    response = client.get(f'{QUEUE}/pending?variants=webm&limit=1')
    assert response.json()['songs'][0]['id'] == 'vorbis'


@pytest.mark.parametrize('exclude', ['bad', [None], ['../bad'], ['x'] * (music_remux.MAX_CONVERSION_EXCLUDES + 1)])
def test_pending_rejects_invalid_exclusions(player, exclude):
    client, _ = player
    assert client.post(f'{QUEUE}/pending', json={'exclude':exclude}).status_code == 400


def test_legacy_bad_webm_falls_back_reenters_pending_and_recovers(player):
    import struct
    client, root = player
    valid = music_remux.ogg_to_webm(make_ogg_opus(n=250))
    bad = bytearray(valid)
    at = bad.index(b'\x44\x89\x88') + 3
    bad[at:at+8] = struct.pack('>d', float('nan'))
    root.mkdir(parents=True, exist_ok=True)
    (root / 'opus-100.webm').write_bytes(bad)
    response = client.get(f'{STREAM}/opus', headers={'User-Agent': SAFARI})
    assert response.status_code == 302 and response.headers['location'] == 'https://cdn.test/opus'
    assert 'opus' in [song['id'] for song in client.get(f'{QUEUE}/pending?variants=webm').json()['songs']]
    assert client.put(f'{QUEUE}/opus?size=100', content=valid).status_code == 200
    assert client.get(f'{STREAM}/opus', headers={'User-Agent': SAFARI}).content == valid
    partial = client.get(f'{STREAM}/opus', headers={'User-Agent': SAFARI, 'Range':'bytes=0-15'})
    assert partial.status_code == 206 and partial.content == valid[:16]


@pytest.mark.asyncio
async def test_pending_cache_validation_keeps_the_server_event_loop_responsive(player, monkeypatch):
    import asyncio
    import threading
    client, _ = player
    release = threading.Event()
    waited = []
    original = music_remux.VariantCache.has
    def slow_validation(cache, song_id, size):
        if not waited:
            waited.append(release.wait(0.3))
        return original(cache, song_id, size)
    monkeypatch.setattr(music_remux.VariantCache, 'has', slow_validation)
    async def heartbeat():
        await asyncio.sleep(0.01)
        release.set()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),base_url='http://testserver') as browser:
        response, _ = await asyncio.gather(browser.get(f'{QUEUE}/pending?variants=webm'), heartbeat())
    assert response.status_code == 200
    assert waited == [True], 'cold cache validation must not block unrelated requests on the event loop'


@pytest.mark.asyncio
async def test_stream_cache_validation_does_not_block_other_requests(player, monkeypatch):
    import asyncio
    import threading
    client, root = player
    ready = threading.Event()
    yielded = threading.Event()
    def slow_get(*args):
        ready.set()
        assert yielded.wait(2), 'stream cache validation blocked the request event loop'
        return None
    monkeypatch.setattr(music_remux.VariantCache, 'open', slow_get)
    async def heartbeat():
        await asyncio.to_thread(ready.wait, 2)
        yielded.set()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url='http://testserver') as browser:
        response, _ = await asyncio.gather(browser.get(f'{STREAM}/opus?profile=ios'), heartbeat())
    assert response.status_code == 302


@pytest.mark.parametrize('variant', ['apple', 'saver'])
def test_broken_legacy_mp4_is_requeued_and_repaired_through_normal_play(player, variant):
    client, root = player
    cache = music_remux.VariantCache(str(root / variant), 64, variant)
    target = cache.path('opus', 100)
    target.parent.mkdir(parents=True)
    target.write_bytes(make_m4a('aac')[:-1])
    profile = 'ios' if variant == 'apple' else 'ios-saver'
    result = client.get(f'{STREAM}/opus?profile={profile}')
    assert result.status_code == 302, 'corrupt legacy M4A must fall back to the original audio'
    pending = client.get(f'{QUEUE}/pending?variants={variant}').json()
    assert 'opus' in [song['id'] for song in pending['songs']], 'failed cache must be repairable by the worker'
    good = make_m4a('opus' if variant == 'apple' else 'aac')
    assert client.put(f'{QUEUE}/opus?size=100&variant={variant}', content=good).status_code == 200
    repaired = client.get(f'{STREAM}/opus?profile={profile}', headers={'Range':'bytes=0-15'})
    assert repaired.status_code == 206 and repaired.content == good[:16]
    assert repaired.headers['X-Music-Variant'] == variant


@pytest.mark.asyncio
async def test_upload_container_validation_yields_to_unrelated_requests(player, monkeypatch):
    import asyncio
    import threading
    client, _ = player
    entered, yielded = threading.Event(), threading.Event()
    parse = music_remux.mp4_info
    def controlled(data):
        entered.set()
        assert yielded.wait(2), 'upload validation blocked the server event loop'
        return parse(data)
    monkeypatch.setattr(music_remux, 'mp4_info', controlled)
    async def heartbeat():
        await asyncio.to_thread(entered.wait, 2)
        yielded.set()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url='http://testserver') as browser:
        response, _ = await asyncio.gather(browser.put(f'{QUEUE}/opus?size=100&variant=apple', content=make_m4a('opus')), heartbeat())
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_playback_can_read_a_range_while_conversion_queue_is_scanning(player, monkeypatch):
    import asyncio
    import threading
    client, _ = player
    good = make_m4a('opus')
    admit_draft(client, music_http._variant_cache('apple').put('opus', 100, good))
    entered, release = threading.Event(), threading.Event()
    original = music_remux.VariantCache.has
    def held_scan(*args, **kwargs):
        entered.set()
        assert release.wait(3), 'playback could not run while the queue was scanning'
        return original(*args, **kwargs)
    monkeypatch.setattr(music_remux.VariantCache, 'has', held_scan)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url='http://testserver') as browser:
        scanning = asyncio.create_task(browser.get(f'{QUEUE}/pending?variants=apple'))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            playing = await browser.get(f'{STREAM}/opus?profile=ios', headers={'Range': 'bytes=0-15'})
            assert playing.status_code == 206 and playing.content == good[:16]
        finally:
            release.set()
        assert (await scanning).status_code == 200


def test_paged_pending_bounds_validation_and_advances_across_cached_pages(player, monkeypatch):
    client, _ = player
    files = [music.SongFile(f'draft-{i:03}', 'opus', 100, 200, 5, 'Draft') for i in range(9)]
    monkeypatch.setattr(music, 'conversion_files', lambda *a, **kw: files)
    seen = []
    def cached(self, sid, size):
        seen.append(sid)
        return sid != 'draft-008'
    monkeypatch.setattr(music_remux.VariantCache, 'has', cached)
    cursor, found = '', []
    for _ in range(3):
        before = len(seen)
        response = client.get(f'{QUEUE}/pending', params={'variants':'webm', 'scan_limit':3, 'cursor':cursor})
        assert response.status_code == 200
        data = response.json()
        assert len(seen) - before <= 3, 'each page must bound expensive cache validation'
        assert data['left'] is None, 'partial scans cannot claim an exact whole-library backlog'
        cursor = data['scan']['cursor']
        found += [song['id'] for song in data['songs']]
        if data['scan']['complete']:
            break
    assert found == ['draft-008'], 'an empty cached page must not mean all conversion work is finished'
    assert seen == [f'draft-{i:03}' for i in range(9)]
    assert data['scan']['complete']


def test_paged_pending_does_not_skip_work_when_result_limit_is_smaller_than_scan_limit(player, monkeypatch):
    client, _ = player
    files = [music.SongFile(f'draft-{i:03}', 'opus', 100, 200, 5, 'Draft') for i in range(4)]
    monkeypatch.setattr(music, 'conversion_files', lambda *a, **kw: files)
    cursor, found = '', []
    for _ in range(4):
        data = client.get(f'{QUEUE}/pending', params={
            'variants':'webm', 'scan_limit':10, 'limit':1, 'cursor':cursor}).json()
        assert 'scan' in data
        cursor = data['scan']['cursor']
        found.extend(song['id'] for song in data['songs'])
        if data['scan']['complete']:
            break
    assert found == [f'draft-{i:03}' for i in range(4)]


def test_paged_pending_prioritizes_new_requests_behind_cursor_and_excludes_attempts(player, monkeypatch):
    client, _ = player
    files = [music.SongFile(f'draft-{i:03}', 'opus', 100, 200, 5, 'Draft') for i in range(5)]
    monkeypatch.setattr(music, 'conversion_files', lambda *a, **kw: files)
    music_http._boost_touch('draft-000', 'webm')
    params = {'variants':'webm', 'scan_limit':3, 'limit':1, 'cursor':'draft-002'}
    data = client.get(f'{QUEUE}/pending', params=params).json()
    assert [song['id'] for song in data['songs']] == ['draft-000']
    assert data['scan']['cursor'] == 'draft-002' and not data['scan']['complete']
    data = client.post(f'{QUEUE}/pending', params=params, json={'exclude':['draft-000']}).json()
    assert [song['id'] for song in data['songs']] == ['draft-003']
    assert data['scan']['cursor'] == 'draft-003'


@pytest.mark.parametrize('params', [{'scan_limit':'bad'}, {'scan_limit':0}, {'scan_limit':129},
                                   {'scan_limit':1, 'cursor':'../bad'}])
def test_paged_pending_rejects_invalid_scan_bounds(player, params):
    client, _ = player
    assert client.get(f'{QUEUE}/pending', params=params).status_code == 400


def test_paged_pending_advances_despite_cached_boosts_and_deleted_cursor(player, monkeypatch):
    client, _ = player
    files = [music.SongFile(f'draft-{i:03}', 'opus', 100, 200, 5, 'Draft') for i in (0,2,3)]
    monkeypatch.setattr(music, 'conversion_files', lambda *a, **kw: files)
    seen = []
    def cached(self, sid, size):
        seen.append(sid)
        return True
    monkeypatch.setattr(music_remux.VariantCache, 'has', cached)
    music_http._boost_touch('draft-000', 'webm')
    data = client.get(f'{QUEUE}/pending', params={
        'variants':'webm', 'scan_limit':1, 'cursor':'draft-001'}).json()
    assert data['scan']['cursor'] == 'draft-002'
    assert seen == ['draft-002']
    seen.clear()
    data = client.get(f'{QUEUE}/pending', params={
        'variants':'webm', 'scan_limit':2, 'cursor':'draft-002'}).json()
    assert data['scan']['complete'] and seen == ['draft-000','draft-003']


def test_legacy_short_webm_block_falls_back_and_valid_upload_repairs_it(player):
    from test_music_remux import minimal_webm
    client, root = player
    bad = minimal_webm(music_remux._el(0x1F43B675, music_remux._uint(0xE7,0)+music_remux._el(0xA3,b'\x81')))
    root.mkdir(exist_ok=True)
    (root/'opus-100.webm').write_bytes(bad)
    assert client.get(f'{STREAM}/opus',headers={'User-Agent':SAFARI}).status_code == 302
    response = client.put(f'{QUEUE}/opus?size=100',content=bad)
    assert response.status_code == 400 and response.json()['error'] == 'bad_webm'
    assert 'opus' in [item['id'] for item in client.get(f'{QUEUE}/pending').json()['songs']]
    good = music_remux.ogg_to_webm(make_ogg_opus(n=250))
    assert client.put(f'{QUEUE}/opus?size=100',content=good).status_code == 200
    response = client.get(f'{STREAM}/opus',headers={'User-Agent':SAFARI,'Range':'bytes=0-15'})
    assert response.status_code == 206 and response.content == good[:16]


@pytest.mark.parametrize('mutation', ['evict','replace'])
def test_cache_range_keeps_the_validated_file_when_cache_changes_before_send(player, monkeypatch, mutation):
    client, _ = player
    settings = music_http.state.settings.model_copy(update={'music_apple_cache_max_mb':1})
    monkeypatch.setattr(music_http.state,'settings',settings)
    cache = music_http._variant_cache('apple')
    cache.limit = 1024 * 1024  # Exercise the real eviction policy with small draft files.
    good = make_m4a('opus',sample=b'a'*600000)
    newer = make_m4a('opus',sample=b'b'*600000)
    path = admit_draft(client, cache.put('opus',100,good))
    original = music_http.FileResponse.__call__
    mutations = []
    async def mutate_before_send(response, scope, receive, send):
        if str(response.path) == str(path) and not mutations:
            mutations.append(mutation)
            cache.put('newer' if mutation == 'evict' else 'opus',100,newer)
            if mutation == 'evict':
                assert not path.exists(), 'the real cache capacity policy must remove the selected path'
        await original(response,scope,receive,send)
    monkeypatch.setattr(music_http.FileResponse,'__call__',mutate_before_send)
    response = client.get(f'{STREAM}/opus?profile=ios',headers={'Range':'bytes=1000-1015'})
    assert response.status_code == 206
    assert response.content == good[1000:1016], 'a response must serve the exact inode it validated'
    assert mutations == [mutation]


@pytest.mark.parametrize('method,range_header,status', [
    ('GET', None, 200), ('HEAD', None, 200),
    ('HEAD', 'bytes=0-15', 206), ('GET', 'bytes=9999999-', 416),
    ('GET', 'not-a-range', 400), ('GET', 'bytes=0-3,100-103', 206),
])
def test_cache_response_closes_lease_for_all_http_outcomes(player, monkeypatch, method, range_header, status):
    client, _ = player
    cache = music_http._variant_cache('apple')
    payload = make_m4a('opus')
    admit_draft(client, cache.put('opus',100,payload))
    opened = []
    original = cache.open
    def capture(*args):
        source = original(*args)
        opened.append(source)
        return source
    monkeypatch.setattr(cache,'open',capture)
    response = client.request(method,f'{STREAM}/opus?profile=ios',headers={'Range':range_header} if range_header else {})
    assert response.status_code == status
    assert len(opened) == 1 and opened[0].closed
    if range_header == 'bytes=0-3,100-103':
        assert response.headers['content-type'].startswith('multipart/byteranges;')
        assert f'Content-Range: bytes 0-3/{len(payload)}'.encode() in response.content
        assert payload[:4] in response.content and payload[100:104] in response.content


@pytest.mark.asyncio
@pytest.mark.parametrize('disconnect', [False, True])
async def test_cache_response_pins_full_body_and_closes_on_disconnect(tmp_path, disconnect):
    import asyncio
    path = tmp_path/'draft.mp4'
    payload = make_m4a('opus',sample=b'a'*100000)
    path.write_bytes(payload)
    source = path.open('rb')
    response = music_http._PinnedMusicResponse(source,media_type='audio/mp4',headers={})
    path.unlink()
    messages = []
    first_body = asyncio.Event()
    async def send(message):
        messages.append(message)
        if message['type'] == 'http.response.body':
            first_body.set()
            if disconnect:
                await asyncio.Event().wait()
    async def receive():
        if not disconnect:
            await asyncio.Event().wait()
        await first_body.wait()
        return {'type':'http.disconnect'}
    await response({'type':'http','method':'GET','headers':[],
                    'asgi':{'spec_version':'2.0'},
                    'extensions':{'http.response.pathsend':{}}},receive,send)
    assert source.closed
    assert all(message['type'] != 'http.response.pathsend' for message in messages)
    if not disconnect:
        assert b''.join(message.get('body',b'') for message in messages) == payload


@pytest.mark.asyncio
async def test_cache_response_closes_when_sending_headers_fails(tmp_path):
    path = tmp_path/'draft.mp4'
    path.write_bytes(make_m4a('opus'))
    source = path.open('rb')
    response = music_http._PinnedMusicResponse(source,media_type='audio/mp4',headers={})
    async def send(message):
        raise OSError('draft client disconnected')
    async def receive():
        return {'type':'http.disconnect'}
    with pytest.raises(OSError,match='draft client disconnected'):
        await response({'type':'http','method':'GET','headers':[],
                        'asgi':{'spec_version':'2.4'}},receive,send)
    assert source.closed


@needs_browser
@pytest.mark.asyncio
@pytest.mark.parametrize('mutation',['evict','replace','unchanged','flac-config','flac-payload','duration-burst','webm-timeline','upstream-error','upstream-encoded','forced-gzip','priority-budget','m4a-late','m4a-late-gzip'])
async def test_cache_recovery_in_actual_music_controls(player, monkeypatch, tmp_path, mutation):
    import asyncio
    from pathlib import Path
    import socket
    import av
    import uvicorn
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Mount, Route
    from starlette.staticfiles import StaticFiles

    _, root = player
    flac_case = mutation in ('flac-config','flac-payload','duration-burst','m4a-late','m4a-late-gzip')
    draft = tmp_path/('draft.flac' if flac_case else 'draft.webm')
    with av.open(str(draft),'w') as dst:
        stream = dst.add_stream('flac' if flac_case else 'libopus',rate=48000)
        stream.layout = 'mono'
        for second in range(30):
            frame = av.AudioFrame(format='s16',layout='mono',samples=48000)
            frame.sample_rate, frame.pts = 48000, second*48000
            frame.planes[0].update(bytes(96000))
            for packet in stream.encode(frame):
                dst.mux(packet)
        for packet in stream.encode(None):
            dst.mux(packet)
    cache = music_http._variant_cache('indexed' if flac_case else 'webm')
    payload = draft.read_bytes()
    size = len(payload) if flac_case else 100
    source_reads = []
    failed_body = None
    if flac_case:
        import io
        with sqlite3.connect(root.parent/'navidrome.db') as db:
            db.execute("UPDATE media_file SET suffix='flac',size=? WHERE id='opus'", (size,))
        selected = cache.index_flac('opus',size,io.BytesIO(payload))
        if mutation == 'duration-burst':
            validated = await music_integrity.validate(selected)
            assert await music_integrity_cache.admit(selected, validated)
        if mutation in ('flac-config','flac-payload','m4a-late','m4a-late-gzip'):
            broken = bytearray(selected.read_bytes())
            if mutation in ('m4a-late','m4a-late-gzip'):
                from test_music_integrity import corrupt_late_packet
                broken = bytearray(corrupt_late_packet(broken))
                music_remux.mp4_check_start(broken)
            elif mutation == 'flac-config':
                at = broken.index(b'dfLa')
                count = int.from_bytes(broken[at-4:at], 'big')-8
                broken[at+4:at+4+count] = bytes(count)
            else:
                from test_music_payload import damaged_payload
                broken = bytearray(damaged_payload(broken))
            selected.write_bytes(broken)
        else:
            with sqlite3.connect(root.parent/'navidrome.db') as db:
                db.execute("INSERT INTO media_file SELECT 'probe',size,title,suffix,missing,duration,bit_rate FROM media_file WHERE id='opus'")
        duration_version = 'ab' * 20 if mutation == 'duration-burst' else None
        if duration_version:
            monkeypatch.setattr(music.Client, 'source_revision', AsyncMock(side_effect=lambda info: duration_version if info.id == 'probe' else None))
        async def upstream(request):
            source_reads.append(request.url.path if mutation in ('flac-config','flac-payload','m4a-late','m4a-late-gzip') else (request.url.params['id'],request.headers.get('range')))
            if mutation == 'm4a-late-gzip':
                import gzip
                encoded = gzip.compress(payload)
                return httpx.Response(200,stream=httpx.ByteStream(encoded),headers={
                    'content-type':'audio/flac','content-encoding':'gzip','content-length':str(len(encoded))})
            if byte_range := request.headers.get('range'):
                await asyncio.sleep(.1)
                first, last = byte_range.removeprefix('bytes=').split('-')
                lo, hi = int(first), int(last) if last else size-1
                hdrs = {
                    'content-range':f'bytes {lo}-{hi}/{size}', 'content-type':'audio/flac',
                    'content-length':str(hi-lo+1), 'accept-ranges':'bytes'}
                if duration_version:
                    hdrs['etag'] = f'"{duration_version}"'
                return httpx.Response(206,stream=httpx.ByteStream(payload[lo:hi+1]),headers=hdrs)
            return httpx.Response(200,stream=httpx.ByteStream(payload),headers={'content-type':'audio/flac'})
        monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream))
    else:
        cache.limit = len(payload)*3//2
        selected = cache.put('opus',size,payload)
        if mutation in ('webm-timeline','upstream-error'):
            import struct
            from test_music_stream_lifecycle import DraftBody
            broken = bytearray(payload)
            at = broken.index(bytes.fromhex('448988')) + 3
            broken[at:at+8] = struct.pack('>d',300000)
            if mutation == 'webm-timeline':
                selected.write_bytes(broken)
            else:
                selected.unlink()
                failed_body=DraftBody('stall')
            async def upstream(request):
                source_reads.append(request.url.path)
                if mutation == 'upstream-error' and len(source_reads)==1:
                    return httpx.Response(503,stream=failed_body,headers={'content-type':'text/plain'})
                value = request.headers.get('range','bytes=0-')
                lo, hi = value.removeprefix('bytes=').split('-')
                lo, hi = int(lo), int(hi) if hi else len(payload)-1
                return httpx.Response(206,stream=httpx.ByteStream(payload[lo:hi+1]),headers={
                    'content-type':'audio/webm','content-range':f'bytes {lo}-{hi}/{len(payload)}',
                    'content-length':str(hi-lo+1),'accept-ranges':'bytes'})
            monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream))
    if mutation in ('upstream-encoded','forced-gzip'):
        import gzip
        selected.unlink()
        encoded=gzip.compress(payload)
        async def upstream(request):
            source_reads.append(request.headers.get('accept-encoding'))
            if mutation != 'forced-gzip' and request.headers.get('accept-encoding') == 'identity':
                return httpx.Response(200,stream=httpx.ByteStream(payload),headers={
                    'content-type':'audio/webm','content-length':str(len(payload))})
            return httpx.Response(200,stream=httpx.ByteStream(encoded),headers={
                'content-type':'audio/webm','content-encoding':'gzip','content-length':str(len(encoded))})
        monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream))
    if mutation == 'priority-budget':
        import time
        files=[music.SongFile(f'draft-{i:03d}','opus',100,3600,128,'Draft') for i in range(64)]
        monkeypatch.setattr(music,'conversion_files',lambda *a,**kw:files)
        original_has=music_remux.VariantCache.has
        def slow_cached(cache,sid,size):
            if sid.startswith('draft-'):
                time.sleep(.2)
                return True
            return original_has(cache,sid,size)
        monkeypatch.setattr(music_remux.VariantCache,'has',slow_cached)
        for item in files[32:]:music_http._boost_touch(item.id,'webm')
    original = music_http.FileResponse.__call__
    mutations = []
    async def before_send(response,scope,receive,send):
        if mutation in ('evict', 'replace') and str(response.path) == str(selected) and not mutations:
            mutations.append(mutation)
            cache.put('newer' if mutation == 'evict' else 'opus',100,
                      payload if mutation == 'evict' else b'broken replacement')
        await original(response,scope,receive,send)
    monkeypatch.setattr(music_http.FileResponse,'__call__',before_send)
    async def entry(request):
        return HTMLResponse('''<!doctype html><link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">
<link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-music.css">
<style>body{margin:0;background:#27394c;color:white}.hk-space-root{height:100vh}.spm-root{height:100%}</style>
<main class="hk-space-root" data-posture="music"></main><script type="module">
import {createMusicStageView} from '/static/space/music-stage-view.js';
import {musicPlayer} from '/static/views/os-music.js';
window.player=musicPlayer;musicPlayer.audio.muted=true;
const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();</script>''')
    async def other_api(request):
        return JSONResponse({'commands':[],'lines':[],'songs':[],'albums':[],'artists':[],'items':[],'enabled':False})
    repo = Path(__file__).resolve().parents[1]
    app = Starlette(routes=[Route('/',entry),
        Route('/api/music/stream/{item_id}',music_http.api_music_stream),
        *([Route('/api/music/webm/pending',music_http.api_music_webm_pending)] if mutation == 'priority-budget' else []),
        *([Route('/api/music/song/{song_id}/source-duration',music_http.api_music_source_duration)] if mutation == 'duration-burst' else []),
        Route('/api/{rest:path}',other_api,methods=['GET','POST']),
        Mount('/static',StaticFiles(directory=repo/'hakoniwa/static'))])
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='off',timeout_graceful_shutdown=1))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        proc = None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                    await asyncio.sleep(.01)
            proc = await asyncio.create_subprocess_exec('node',str(repo/'tests/music_cache_lease_browser.mjs'),
                f'http://127.0.0.1:{sock.getsockname()[1]}',str(tmp_path/f'{mutation}.png'),mutation,
                cwd=repo,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(proc.communicate(),timeout=60)
            assert proc.returncode == 0, out.decode()+err.decode()
            assert mutations == ([mutation] if mutation in ('evict', 'replace') else [])
            assert cache.has('opus',size) == (mutation in ('unchanged', 'flac-config', 'flac-payload', 'duration-burst', 'priority-budget', 'm4a-late', 'm4a-late-gzip'))
            if mutation in ('flac-config','flac-payload','m4a-late','m4a-late-gzip'):
                if mutation in ('m4a-late','m4a-late-gzip'):
                    assert len(source_reads) >= 2
                    assert music_integrity_cache.ready(selected)
                else:
                    assert source_reads == ['/rest/stream'], 'repair once, then reuse the healthy indexed audio'
                assert selected.read_bytes() != broken
            elif mutation in ('upstream-encoded','forced-gzip'):
                assert source_reads and set(source_reads)=={'identity'}, 'media requests must retain identity encoding through the proxy'
            elif mutation == 'upstream-error':
                assert failed_body.closed and failed_body.reads==1
                assert len(source_reads)>=2, 'ordinary Play must recover through a fresh upstream request'
            elif mutation == 'webm-timeline':
                assert source_reads, 'corrupt timeline must fall back to healthy source audio'
            elif mutation == 'priority-budget':
                print(out.decode())
            elif mutation == 'duration-burst':
                print(out.decode())
                assert source_reads.count(('probe','bytes=0-41')) == 1
                assert all(byte_range == 'bytes=0-41' for _,byte_range in source_reads)
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.communicate()
            server.should_exit = True
            await asyncio.wait_for(task,timeout=10)


def test_unchanged_cached_audio_keeps_validator_for_conditional_seek(player):
    client, _ = player
    cache = music_http._variant_cache('apple')
    payload = make_m4a('opus',sample=b'a'*600000)
    target = admit_draft(client, cache.put('opus',100,payload))
    first = client.get(f'{STREAM}/opus?profile=ios',headers={'Range':'bytes=0-15'})
    assert first.status_code == 206
    initial_mtime = target.stat().st_mtime_ns
    resumed = client.get(f'{STREAM}/opus?profile=ios',headers={
        'Range':'bytes=1000-1015','If-Range':first.headers['etag']})
    assert resumed.status_code == 206, 'touching LRU recency must not turn a small seek into a full download'
    assert resumed.content == payload[1000:1016]
    assert resumed.headers['etag'] == first.headers['etag']
    assert resumed.headers['last-modified'] == first.headers['last-modified']
    assert target.stat().st_mtime_ns == initial_mtime


def test_same_size_cache_replacement_changes_validator_even_with_preserved_mtime(player):
    import os
    client, _ = player
    cache = music_http._variant_cache('apple')
    first_payload = make_m4a('opus',sample=b'a'*1000)
    replacement = make_m4a('opus',sample=b'b'*1000)
    target = admit_draft(client, cache.put('opus',100,first_payload))
    first = client.get(f'{STREAM}/opus?profile=ios',headers={'Range':'bytes=0-15'})
    previous = target.stat()
    cache.put('opus',100,replacement)
    os.utime(target,ns=(previous.st_atime_ns,previous.st_mtime_ns))
    admit_draft(client, target)
    resumed = client.get(f'{STREAM}/opus?profile=ios',headers={
        'Range':'bytes=500-515','If-Range':first.headers['etag']})
    assert resumed.status_code == 200, 'new audio must not be spliced into the old representation'
    assert resumed.content == replacement
    assert resumed.headers['etag'] != first.headers['etag']


def test_bad_opus_config_is_requeued_and_cannot_be_reuploaded(player):
    client, _ = player
    good = make_m4a('opus')
    broken = bytearray(good)
    at = broken.index(b'dOps')
    broken[at+5] = 0
    cache = music_http._variant_cache('apple')
    cache.put('opus',100,broken)
    for _ in range(2):
        assert client.get(f'{STREAM}/opus?profile=ios').status_code == 302
        pending = client.get(f'{QUEUE}/pending?variants=apple').json()
        assert 'opus' in [song['id'] for song in pending['songs']]
        assert client.put(f'{QUEUE}/opus?size=100&variant=apple',content=bytes(broken)).status_code == 400
    assert client.put(f'{QUEUE}/opus?size=100&variant=apple',content=good).status_code == 200
    assert client.get(f'{STREAM}/opus?profile=ios',headers={'Range':'bytes=0-15'}).content == good[:16]


@pytest.mark.parametrize('duration_ms',[100,30000])
def test_bad_webm_timeline_is_requeued_and_rejected_until_repaired(player,duration_ms):
    import struct
    client,root=player
    good=music_remux.ogg_to_webm(make_ogg_opus(n=250))
    bad=bytearray(good);at=bad.index(bytes.fromhex('448988'))+3
    bad[at:at+8]=struct.pack('>d',duration_ms)
    root.mkdir(exist_ok=True);(root/'opus-100.webm').write_bytes(bad)
    assert client.get(f'{STREAM}/opus',headers={'User-Agent':SAFARI}).status_code==302
    assert 'opus' in [song['id'] for song in client.get(f'{QUEUE}/pending?variants=webm').json()['songs']]
    assert client.put(f'{QUEUE}/opus?size=100',content=bytes(bad)).status_code==400
    assert client.put(f'{QUEUE}/opus?size=100',content=good).status_code==200
    response=client.get(f'{STREAM}/opus',headers={'User-Agent':SAFARI,'Range':'bytes=0-15'})
    assert response.status_code==206 and response.content==good[:16]


def test_prioritized_cached_scan_obeys_same_budget_and_advances(monkeypatch):
    elapsed=[0.0];seen=[]
    class Cached:
        def has(self,sid,size):
            seen.append(sid);elapsed[0]+=.2
            return True
    monkeypatch.setattr(music_http,'time',SimpleNamespace(monotonic=lambda:elapsed[0]))
    files=[music.SongFile(f'draft-{i:03d}','opus',100,3600,128,'Draft') for i in range(64)]
    boosts={(f.id,'webm'):1.0 for f in files[32:]}
    todo, scan=music_http._pending_page(files,{'webm':Cached()},False,set(),boosts,set(),'',128,50)
    assert not todo
    assert scan['cursor']=='draft-000' and not scan['complete'], 'priority work must leave room for forward progress'
    assert elapsed[0] <= 2.41, 'priority cache validation must share the two-second cooperative page budget'
    assert seen[-1]=='draft-000'


@pytest.mark.parametrize('status',[200,206])
def test_original_audio_head_route_closes_without_consuming_song(player,monkeypatch,status):
    client,_=player
    bodies=[]
    class Audio(httpx.AsyncByteStream):
        reads=0;closed=False
        async def __aiter__(self):
            for _ in range(100):
                self.reads+=1;yield b'draft audio'*1000
        async def aclose(self):self.closed=True
    def upstream(request):
        body=Audio();bodies.append(body)
        return httpx.Response(status,stream=body,headers={'content-type':'audio/mp4','content-length':'1100000','etag':'"draft"',**({'content-range':'bytes 0-1099999/2200000'} if status==206 else {})})
    monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream))
    result=client.head(f'{STREAM}/proxy',headers={'Range':'bytes=0-1099999'} if status==206 else {})
    assert result.status_code==status and not result.content
    assert result.headers['content-length']=='1100000' and result.headers['etag']=='"draft"'
    assert len(bodies)==1 and bodies[0].closed
    assert bodies[0].reads==0, 'the HEAD HTTP route must not drain the full original audio'


@pytest.mark.parametrize('variant',['apple','saver'])
def test_undecodable_mp4_uses_original_requeues_and_rejects_bad_repair(player,variant):
    from test_music_payload import damaged_payload
    client,_=player
    sid='vorbis' if variant=='apple' else 'opus'
    cache=music_http._variant_cache(variant)
    good=make_m4a('aac');bad=damaged_payload(good)
    cache.put(sid,100,bad)
    profile='ios' if variant=='apple' else 'ios-saver'
    response=client.get(f'{STREAM}/{sid}?profile={profile}')
    assert response.status_code==302 and response.headers['X-Music-Variant']=='original'
    assert not cache.has(sid,100)
    pending=client.get(f'{QUEUE}/pending?variants={variant}').json()
    assert sid in [song['id'] for song in pending['songs']]
    rejected=client.put(f'{QUEUE}/{sid}?size=100&variant={variant}',content=bad)
    assert rejected.status_code==400 and rejected.json()['error']=='bad_mp4'
    assert (sid,variant) in music_http._variant_boost
    assert client.put(f'{QUEUE}/{sid}?size=100&variant={variant}',content=good).status_code==200
    repaired=client.get(f'{STREAM}/{sid}?profile={profile}',headers={'Range':'bytes=0-15'})
    assert repaired.status_code==206 and repaired.content==good[:16]
    assert client.put(f'{QUEUE}/{sid}?size=100&variant={variant}',content=bad).status_code==400
    assert cache.get(sid,100).read_bytes()==good, 'bad repair must never replace a healthy file'


def test_busy_upload_validation_can_retry_without_replacing_healthy_cache(player,monkeypatch):
    client,_=player;good=make_m4a('aac');cache=music_http._variant_cache('saver')
    target=cache.put('opus',100,good)
    def busy(source):raise music_remux.RemuxProbeTimeout('busy')
    monkeypatch.setattr(music_remux,'mp4_check_start',busy)
    result=client.put(f'{QUEUE}/opus?size=100&variant=saver',content=good)
    assert result.status_code==503 and result.json()['error']=='validation_busy'
    assert target.read_bytes()==good
