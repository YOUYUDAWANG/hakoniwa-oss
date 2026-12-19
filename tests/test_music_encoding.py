"""A non-cooperative source must not turn decoded audio ranges into wire ranges."""
import asyncio
import gzip

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from hakoniwa import music, music_http, music_encoding
from test_music_ios import player


def proxy(monkeypatch, upstream):
    owners = []
    class Client:
        def __init__(self):
            self.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            self.closed = False
            owners.append(self)
        async def stream(self, song, ua, byte_range=None):
            headers = {'Accept-Encoding': 'identity'}
            if byte_range:
                headers['Range'] = byte_range
            return await self.http.send(self.http.build_request('GET', 'http://source.test/rest/stream', headers=headers), stream=True)
        async def aclose(self):
            self.closed = True
            await self.http.aclose()
    monkeypatch.setattr(music_http, '_music_client', lambda conf: Client())
    async def entry(request):
        return await music_http._stream_local_song(music.Conf('http://source.test', 'draft', 'draft'), 'draft', '', request.headers.get('range'), head_only=request.method == 'HEAD')
    return TestClient(Starlette(routes=[Route('/play', entry)])), owners


@pytest.mark.parametrize('byte_range,expected', [('bytes=17-32', slice(17,33)), ('bytes=-13',slice(-13,None))])
def test_forced_gzip_returns_real_decoded_byte_range(monkeypatch, byte_range, expected):
    payload = bytes(range(256)) * 32
    wire = gzip.compress(payload)
    def upstream(request):
        return httpx.Response(200,stream=httpx.ByteStream(wire),headers={'content-type':'audio/mpeg','content-encoding':'gzip','content-length':str(len(wire))})
    client, owners = proxy(monkeypatch, upstream)
    with client:
        result = client.get('/play',headers={'Range':byte_range})
    assert result.status_code == 206
    assert result.content == payload[expected]
    assert 'content-encoding' not in result.headers
    assert result.headers['content-range'].endswith('/8192')
    assert all(owner.closed for owner in owners)


def test_forced_gzip_partial_wire_response_is_refetched_without_range(monkeypatch):
    payload = b'draft audio' * 1000
    wire = gzip.compress(payload)
    ranges = []
    def upstream(request):
        ranges.append(request.headers.get('range'))
        partial = bool(request.headers.get('range'))
        data = wire[17:33] if partial else wire
        return httpx.Response(206 if partial else 200,stream=httpx.ByteStream(data),headers={'content-type':'audio/mpeg','content-encoding':'gzip','content-length':str(len(data)),**({'content-range':f'bytes 17-32/{len(wire)}'} if partial else {})})
    client, owners = proxy(monkeypatch, upstream)
    with client:
        result = client.get('/play',headers={'Range':'bytes=17-32'})
    assert result.status_code == 206
    assert result.content == payload[17:33]
    assert ranges == ['bytes=17-32', None]
    assert all(owner.closed for owner in owners)


def encoded_response(data):
    return httpx.Response(200,stream=httpx.ByteStream(data),headers={'content-type':'audio/mpeg','content-encoding':'gzip','content-length':str(len(data))})


@pytest.mark.parametrize('bad', ['crc','truncated','oversized','too-many-members'])
def test_invalid_or_excessive_gzip_fails_closed_and_releases_capacity(monkeypatch,bad):
    payload=b'draft'*100
    wire=gzip.compress(payload)
    if bad=='crc':wire=wire[:-8]+bytes([wire[-8]^1])+wire[-7:]
    elif bad=='truncated':wire=wire[:-4]
    elif bad=='oversized':monkeypatch.setattr(music_encoding,'MAX_BYTES',256)
    else:wire=wire*33
    client,owners=proxy(monkeypatch,lambda request:encoded_response(wire))
    with client:
        for _ in range(4):
            result=client.get('/play')
            assert result.status_code==502
            assert result.headers['content-type'].startswith('application/json')
    assert all(owner.closed for owner in owners)


def test_decoded_ranges_have_content_stable_if_range_and_real_416(monkeypatch):
    payload=[b'draft'*100]
    client,_=proxy(monkeypatch,lambda request:encoded_response(gzip.compress(payload[0])))
    with client:
        first=client.get('/play',headers={'Range':'bytes=0-15'})
        etag=first.headers['etag']
        again=client.get('/play',headers={'Range':'bytes=16-31','If-Range':etag})
        assert again.status_code==206 and again.content==payload[0][16:32]
        assert again.headers['etag']==etag
        invalid=client.get('/play',headers={'Range':'bytes=1000-'})
        assert invalid.status_code==416 and invalid.headers['content-range']=='bytes */500'
        payload[0]=b'other'*100
        changed=client.get('/play',headers={'Range':'bytes=16-31','If-Range':etag})
        assert changed.status_code==200 and changed.content==payload[0]
        assert changed.headers['etag']!=etag


def test_head_does_not_start_full_gzip_preparation(monkeypatch):
    class Body(httpx.AsyncByteStream):
        reads=0;closed=False
        async def __aiter__(self):
            self.reads+=1
            raise AssertionError('HEAD must not read or normalize the body')
            yield b''
        async def aclose(self):self.closed=True
    body=Body()
    client,owners=proxy(monkeypatch,lambda request:httpx.Response(200,stream=body,headers={'content-type':'audio/mpeg','content-encoding':'gzip','content-length':'100'}))
    with client:result=client.head('/play')
    assert result.status_code==200 and not result.content
    assert body.closed and body.reads==0 and all(owner.closed for owner in owners)


@pytest.mark.asyncio
async def test_prepare_timeout_and_cancellation_remove_files_and_release_slot(monkeypatch,tmp_path):
    monkeypatch.setattr(music_encoding.tempfile,'tempdir',str(tmp_path))
    monkeypatch.setattr(music_encoding,'MAX_SECONDS',.05)
    class Stall(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.Event().wait()
            yield b''
    async def unused():raise AssertionError('full response already present')
    r=httpx.Response(200,stream=Stall(),headers={'content-type':'audio/mpeg','content-encoding':'gzip'})
    with pytest.raises(music_encoding.EncodingError) as exc:
        await music_encoding.identity_audio(r,unused)
    assert exc.value.status==504
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(music_encoding,'MAX_SECONDS',30)
    r=httpx.Response(200,stream=Stall(),headers={'content-type':'audio/mpeg','content-encoding':'gzip'})
    task=asyncio.create_task(music_encoding.identity_audio(r,unused))
    async with asyncio.timeout(2):
        while not list(tmp_path.iterdir()):
            if task.done():await task
            await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert not list(tmp_path.iterdir())
    for _ in range(4):
        lease=await music_encoding.identity_audio(encoded_response(gzip.compress(b'draft')),unused)
        lease.close()
        await asyncio.sleep(0)
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_capacity_is_held_until_downstream_closes_even_when_headers_fail(monkeypatch,tmp_path):
    monkeypatch.setattr(music_encoding.tempfile,'tempdir',str(tmp_path))
    monkeypatch.setattr(music_encoding,'WAIT_SECONDS',.02)
    async def unused():raise AssertionError('not partial')
    async def prepare():return await music_encoding.identity_audio(encoded_response(gzip.compress(b'draft')),unused)
    a,b=await prepare(),await prepare()
    try:
        with pytest.raises(music_encoding.EncodingError) as exc:await prepare()
        assert exc.value.status==503
        response=music_http._PinnedMusicResponse(a,media_type='audio/mpeg',headers={'ETag':a.etag})
        async def send(message):raise OSError('disconnected at headers')
        async def receive():return {'type':'http.disconnect'}
        with pytest.raises(OSError):await response({'type':'http','method':'GET','headers':[],'asgi':{'spec_version':'2.4'}},receive,send)
        assert a.closed
        replacement=await prepare();replacement.close()
    finally:
        a.close();b.close()
    await asyncio.sleep(0)
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_concatenated_gzip_members_decode_in_order():
    async def unused():raise AssertionError('not partial')
    lease=await music_encoding.identity_audio(encoded_response(gzip.compress(b'first')+gzip.compress(b'second')),unused)
    try:assert lease.read()==b'firstsecond'
    finally:lease.close()


@pytest.mark.asyncio
async def test_flac_indexing_cannot_bypass_gzip_expansion_budget(player,monkeypatch):
    from hakoniwa import music_remux
    client,_=player
    payload=b'draft'*2000;wire=gzip.compress(payload)
    monkeypatch.setattr(music_encoding,'MAX_BYTES',64)
    def upstream(request):
        return httpx.Response(200,stream=httpx.ByteStream(wire),headers={
            'content-type':'audio/flac','content-encoding':'gzip','content-length':str(len(wire))})
    monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream))
    def unexpected_decode(*args,**kwargs):
        raise AssertionError('FLAC indexing bypassed the shared 64-byte decompression budget')
    monkeypatch.setattr(music_remux.VariantCache,'index_flac',unexpected_decode)
    result=await music_http._indexed_flac(music.Conf('https://navidrome.test','draft','draft'),'flac',len(payload))
    assert result.status_code==502
