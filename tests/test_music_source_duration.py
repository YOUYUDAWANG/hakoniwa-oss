"""Raw duration authority and converter recovery without a local SQLite mount."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from hakoniwa import http_core, music, music_duration, music_http, music_remux
from hakoniwa.auth import Principal
from hakoniwa.config import Settings
from test_music_remux import make_ogg_opus


def _flac_header(rate=44100, samples=12_448_236):
    word = (rate << 44) | samples
    return b"fLaC\x80\x00\x00\x22" + bytes(10) + word.to_bytes(8, "big") + bytes(16)


def test_flac_duration_reads_streaminfo_not_size_or_bitrate():
    assert music_duration.flac_seconds(_flac_header()) == pytest.approx(282.273)
    assert music_duration.flac_seconds(_flac_header(samples=0)) is None
    assert music_duration.flac_seconds(b"ID3" + _flac_header()) is None
    assert music_duration.flac_seconds(_flac_header()[:-1]) is None


def test_opus_reads_eos_of_same_stream_and_subtracts_preskip():
    raw = make_ogg_opus(n=301, pre_skip=312, trim=500, payload=750)
    head, tail = raw[:65536], raw[-65536:]
    assert music_duration.ogg_seconds(head, tail) == pytest.approx((301 * 960 - 500 - 312) / 48000)
    assert music_duration.ogg_seconds(head, tail[:-1]) is None
    assert music_duration.ogg_seconds(head, tail[:-1] + bytes([tail[-1] ^ 1])) is None
    other = make_ogg_opus(n=301, pre_skip=312, trim=500, payload=750, serial=93)
    assert music_duration.ogg_seconds(head, other[-65536:]) is None


@pytest.mark.asyncio
async def test_does_not_follow_redirect_read_full_file_or_combine_mismatched_ranges():
    raw = make_ogg_opus(n=301, payload=750)
    calls = []
    conf = music.Conf("https://audio-window.test", "test", "fake")
    for kind in ["redirect", "whole", "mismatch"]:
        async def upstream(request):
            calls.append(str(request.url.host))
            assert request.url.host == "audio-window.test"
            if kind == "redirect":
                return httpx.Response(302, headers={"Location": "https://untrusted.test/example"})
            if kind == "whole":
                return httpx.Response(200, content=raw)
            lo, hi = [int(v) for v in request.headers["Range"].removeprefix("bytes=").split("-")]
            return httpx.Response(206, content=raw[lo:hi+1], headers={
                "Content-Range": f"bytes {lo}-{hi}/{len(raw)}",
                "ETag": '"old"' if lo == 0 else '"new"',
            })
        async with music.Client(conf, transport=httpx.MockTransport(upstream)) as c:
            assert await music_duration.verify(c, f"source-{kind}", "opus", len(raw)) is None
    assert len(calls) == 4


def test_webm_converter_recovers_via_subsonic_and_validates_real_source(tmp_path, monkeypatch):
    sid = "fresh-opus"
    raw = make_ogg_opus(n=401, payload=750)
    expected = (401 * 960 - 500 - 312) / 48000
    item = {"id": sid, "title": "fixture", "suffix": "opus", "duration": 18, "size": len(raw), "bitRate": 181}
    conf = music.Conf("https://no-sql-mount.test", "test", "fake")
    requested_ranges = []

    def ok(key, value):
        return httpx.Response(200, json={"subsonic-response": {"status": "ok", key: value}})

    def upstream(request):
        assert request.url.host == "no-sql-mount.test"
        if request.url.path == "/rest/search3":
            return ok("searchResult3", {"song": [item] if request.url.params["songOffset"] == "0" else []})
        if request.url.path == "/rest/getSong":
            return ok("song", item)
        assert request.url.path == "/rest/stream"
        if r := request.headers.get("Range"):
            lo, hi = [int(v) for v in r.removeprefix("bytes=").split("-")]
            requested_ranges.append((lo, hi))
            return httpx.Response(206, content=raw[lo:hi+1], headers={
                "Content-Type": "audio/ogg", "Content-Range": f"bytes {lo}-{hi}/{len(raw)}", "ETag": '"fixture"',
            })
        return httpx.Response(200, content=raw, headers={"Content-Type": "audio/ogg"})

    state = music_http.state
    monkeypatch.setattr(state, "settings", Settings(_env_file=None, navidrome_db="", music_webm_cache_dir=str(tmp_path)), raising=False)
    monkeypatch.setattr(state, "auth", SimpleNamespace(principal=AsyncMock(return_value=Principal("owner", "test"))), raising=False)
    monkeypatch.setattr(state, "music_transport", httpx.MockTransport(upstream), raising=False)
    monkeypatch.setattr(state, "music_variant_caches", {}, raising=False)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    monkeypatch.setattr(music_http, "_music_conf", AsyncMock(return_value=conf))
    monkeypatch.setattr(music_http.viewer, "writes_allowed", lambda: False)

    with TestClient(Starlette(routes=music_http.routes()), follow_redirects=False) as c:
        q = c.get("/api/music/webm/pending?variants=webm")
        assert q.status_code == 200
        assert q.json()["left"] == 1
        assert q.json()["songs"][0]["url"] == f"/api/music/lyrics/align/{sid}/audio"
        p = c.get(f"/api/music/song/{sid}/source-duration")
        assert p.json() == {"seconds": pytest.approx(expected), "source": "audio_stream"}
        assert requested_ranges == [(0, 65535), (len(raw)-65536, len(raw)-1)]
        invalid_variant = music_remux.ogg_to_webm(make_ogg_opus(n=901))
        assert c.put(f"/api/music/webm/{sid}?size={len(raw)}", content=invalid_variant).status_code == 400
        validated = music_remux.ogg_to_webm(raw)
        response = c.put(f"/api/music/webm/{sid}?size={len(raw)}", content=validated)
        assert response.status_code == 200, response.text
        r = c.get(f"/api/music/stream/{sid}", headers={
            "User-Agent": "Mozilla/5.0 AppleWebKit/605.1.15 Safari/605.1.15",
            "Range": "bytes=0-15",
        })
        assert r.status_code == 206 and r.headers["content-type"] == "audio/webm"
        assert r.content == validated[:16]


@pytest.mark.asyncio
async def test_concurrent_duration_probes_share_one_bounded_source_read():
    import asyncio
    conf = music.Conf('https://coalesced-duration.test', 'test', 'fake')
    raw, calls = _flac_header(), []
    async def upstream(request):
        calls.append(request.headers['range'])
        await asyncio.sleep(.02)
        return httpx.Response(206, content=raw, headers={'Content-Range':f'bytes 0-41/{len(raw)}'})
    async with music.Client(conf,transport=httpx.MockTransport(upstream)) as client:
        values = await asyncio.gather(*(music_duration.verify(client,'draft-shared','flac',len(raw)) for _ in range(20)))
    assert all(value == pytest.approx(282.273) for value in values)
    assert calls == ['bytes=0-41'], 'simultaneous requests must not repeatedly read the same source'


@pytest.mark.asyncio
async def test_distinct_duration_probes_have_a_global_source_io_limit():
    import asyncio
    conf = music.Conf('https://bounded-duration.test', 'test', 'fake')
    raw, active, peak = _flac_header(), 0, 0
    async def upstream(request):
        nonlocal active, peak
        active += 1; peak = max(peak, active)
        try: await asyncio.sleep(.02)
        finally: active -= 1
        return httpx.Response(206, content=raw, headers={'Content-Range':f'bytes 0-41/{len(raw)}'})
    async with music.Client(conf,transport=httpx.MockTransport(upstream)) as client:
        values = await asyncio.gather(*(music_duration.verify(client,f'draft-{i}','flac',len(raw)) for i in range(40)))
    assert all(value == pytest.approx(282.273) for value in values)
    assert peak <= 4, f'cold duration lookups opened {peak} simultaneous upstream reads'


@pytest.mark.asyncio
async def test_unavailable_duration_has_short_backoff_and_then_recovers(monkeypatch):
    conf = music.Conf('https://recover-duration.test', 'test', 'fake')
    raw, calls, ready = _flac_header(), [], False
    clock = [100.0]
    monkeypatch.setattr(music_duration, 'time', SimpleNamespace(monotonic=lambda:clock[0]))
    async def upstream(request):
        calls.append(1)
        return (httpx.Response(206,content=raw,headers={'Content-Range':f'bytes 0-41/{len(raw)}'})
                if ready else httpx.Response(503))
    async with music.Client(conf,transport=httpx.MockTransport(upstream)) as client:
        for _ in range(5): assert await music_duration.verify(client,'draft-retry','flac',len(raw)) is None
        assert len(calls) == 1, 'a failed source must not be hammered by duplicate metadata requests'
        ready = True; clock[0] += 3
        assert await music_duration.verify(client,'draft-retry','flac',len(raw)) == pytest.approx(282.273)
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_cancelled_probe_owner_releases_waiter_without_reusing_closed_client():
    import asyncio
    conf = music.Conf('https://cancel-duration.test', 'test', 'fake')
    raw, calls, entered = _flac_header(), [], asyncio.Event()
    async def upstream(request):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            await asyncio.Event().wait()
        return httpx.Response(206,content=raw,headers={'Content-Range':f'bytes 0-41/{len(raw)}'})
    async def request():
        async with music.Client(conf,transport=httpx.MockTransport(upstream)) as client:
            return await music_duration.verify(client,'draft-cancel','flac',len(raw))
    owner = asyncio.create_task(request())
    await asyncio.wait_for(entered.wait(),1)
    waiter = asyncio.create_task(request())
    await asyncio.sleep(0)
    owner.cancel()
    with pytest.raises(asyncio.CancelledError): await owner
    assert await asyncio.wait_for(waiter,1) == pytest.approx(282.273)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_waiting_for_probe_capacity_uses_same_deadline_and_recovers(monkeypatch):
    import asyncio
    import time
    conf = music.Conf('https://deadline-duration.test', 'test', 'fake')
    raw, active, peak, stalled = _flac_header(), 0, 0, True
    monkeypatch.setattr(music_duration,'_PROBE_TIMEOUT',.05)
    async def upstream(request):
        nonlocal active, peak
        active += 1; peak = max(peak,active)
        try:
            if stalled: await asyncio.sleep(10)
            return httpx.Response(206,content=raw,headers={'Content-Range':f'bytes 0-41/{len(raw)}'})
        finally: active -= 1
    async with music.Client(conf,transport=httpx.MockTransport(upstream)) as client:
        start = time.monotonic()
        values = await asyncio.gather(*(music_duration.verify(client,f'draft-timeout-{i}','flac',len(raw)) for i in range(40)))
        assert values == [None]*40 and time.monotonic()-start < .5
        assert peak <= 4 and active == 0
        stalled = False
        assert await music_duration.verify(client,'draft-timeout-0','flac',len(raw)) == pytest.approx(282.273)


@pytest.mark.asyncio
async def test_unavailable_source_burst_does_not_evict_verified_durations():
    conf = music.Conf('https://duration-hot-cache.test','test','fake')
    raw, good_reads = _flac_header(), []
    version = 'ab' * 20
    async def upstream(request):
        if request.url.params['id'] != 'verified': return httpx.Response(503)
        good_reads.append(1)
        return httpx.Response(206,content=raw,headers={'Content-Range':f'bytes 0-41/{len(raw)}', 'ETag': f'"{version}"'})
    async with music.Client(conf,transport=httpx.MockTransport(upstream)) as client:
        assert await music_duration.verify(client,'verified','flac',len(raw),source_version=version) == pytest.approx(282.273)
        for index in range(1100):
            assert await music_duration.verify(client,f'unavailable-{index}','flac',len(raw)) is None
        assert await music_duration.verify(client,'verified','flac',len(raw),source_version=version) == pytest.approx(282.273)
    assert len(good_reads) == 1, 'short-lived failures must not displace verified source durations'


@pytest.mark.asyncio
async def test_unversioned_same_size_replacement_has_its_own_duration():
    conf = music.Conf('https://legacy-duration-replacement.test', 'test', 'fake')
    raw = _flac_header(samples=5 * 44100)
    reads = []

    async def upstream(request):
        reads.append(request.headers['range'])
        return httpx.Response(206, content=raw, headers={'Content-Range': f'bytes 0-41/{len(raw)}'})

    async with music.Client(conf, transport=httpx.MockTransport(upstream)) as client:
        assert await music_duration.verify(client, 'same-size', 'flac', len(raw)) == 5
        raw = _flac_header(samples=9 * 44100)
        assert await music_duration.verify(client, 'same-size', 'flac', len(raw)) == 9
    assert reads == ['bytes=0-41', 'bytes=0-41']


@pytest.mark.asyncio
async def test_disconnected_browser_releases_source_probe_and_waiting_request(monkeypatch):
    import asyncio
    import socket
    import uvicorn
    raw = _flac_header()
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    async def upstream(request):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            try: await release.wait()
            except asyncio.CancelledError:
                cancelled.set(); raise
        return httpx.Response(206,content=raw,headers={'Content-Range':f'bytes 0-41/{len(raw)}'})
    monkeypatch.setattr(music_http.state,'settings',Settings(_env_file=None,navidrome_db=''),raising=False)
    monkeypatch.setattr(music_http.state,'auth',SimpleNamespace(principal=AsyncMock(return_value=Principal('owner','draft'))),raising=False)
    monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream),raising=False)
    monkeypatch.setattr(music_http,'_music_conf',AsyncMock(return_value=music.Conf('https://browser-disconnect.test','draft','fake')))
    monkeypatch.setattr(music,'song_file_info',lambda *_,**kw:SimpleNamespace(suffix='flac',size=len(raw)))
    monkeypatch.setattr(http_core,'audit',AsyncMock())
    monkeypatch.setattr(music_http.viewer,'writes_allowed',lambda:False)
    app=Starlette(routes=music_http.routes())
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));sock.listen()
        server=uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='off'))
        task=asyncio.create_task(server.serve(sockets=[sock]))
        waiting=None
        try:
            async with asyncio.timeout(2):
                while not server.started: await asyncio.sleep(.01)
            _,writer=await asyncio.open_connection('127.0.0.1',sock.getsockname()[1])
            writer.write(b'GET /api/music/song/draft-disconnect/source-duration HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            await writer.drain();await asyncio.wait_for(entered.wait(),2)
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{sock.getsockname()[1]}') as client:
                waiting=asyncio.create_task(client.get('/api/music/song/draft-disconnect/source-duration'))
                await asyncio.sleep(.02)
                writer.close();await writer.wait_closed()
                await asyncio.wait_for(cancelled.wait(),.5)
                response=await asyncio.wait_for(waiting,1)
                assert response.json()=={'seconds':pytest.approx(282.273),'source':'audio_stream'}
                assert len(calls)==2, 'the live waiter must retry using its own client after the disconnected owner exits'
        finally:
            release.set()
            if waiting is not None:
                waiting.cancel();await asyncio.gather(waiting,return_exceptions=True)
            server.should_exit=True
            await asyncio.wait_for(task,5)
