"""Upstream failures must release playback resources within a bounded budget."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import music, music_http


class DraftBody(httpx.AsyncByteStream):
    def __init__(self, mode):
        self.mode, self.reads, self.closed = mode, 0, False
    async def __aiter__(self):
        if self.mode == 'broken':
            raise httpx.ReadError('draft connection failed')
        if self.mode == 'empty-stall':
            await asyncio.Event().wait()
        for _ in range(1000):
            self.reads += 1
            yield b'draft upstream error ' * 1000
        if self.mode == 'stall':
            await asyncio.Event().wait()
    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['large','broken','stall','empty-stall'])
async def test_error_response_body_is_bounded_and_closed(monkeypatch,mode):
    body=DraftBody(mode)
    response=httpx.Response(503,stream=body,headers={'content-type':'text/plain'})
    client=SimpleNamespace(closed=False)
    async def stream(*args):return response
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    result=await asyncio.wait_for(music_http._stream_local_song(music.Conf('','',''),'draft','',None),1.5)
    assert result.status_code==502
    assert body.reads<=1, 'an upstream error page must not be downloaded before showing playback failure'
    assert body.closed and client.closed, 'failed response must release its connection for Retry'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'range_header, upstream_range, encoding, expected',
    [
        ('bytes=2048-', 'bytes */1024', 'identity', 'bytes */1024'),
        ('bytes=100-', None, 'identity', None),
        ('bytes=100-', 'bad-header', 'identity', None),
        ('bytes=100-', 'bytes */1024', 'gzip', None),
    ],
)
async def test_upstream_unsatisfiable_audio_range_is_not_a_gateway_failure(
    monkeypatch, range_header, upstream_range, encoding, expected,
):
    body = DraftBody('large')
    headers = {'content-encoding': encoding, 'content-type': 'text/html'}
    if upstream_range is not None:
        headers['content-range'] = upstream_range
    upstream = httpx.Response(416, stream=body, headers=headers)
    client = SimpleNamespace(closed=False)

    async def stream(*args):
        assert args[-1] == range_header
        return upstream

    async def close():
        client.closed = True

    client.stream, client.aclose = stream, close
    monkeypatch.setattr(music_http, '_music_client', lambda _: client)
    response = await music_http._stream_local_song(music.Conf('', '', ''), 'draft', '', range_header)
    assert response.status_code == 416
    assert response.headers.get('content-range') == expected
    assert response.headers['cache-control'] == 'no-store'
    assert body.reads == 0 and body.closed and client.closed


@pytest.mark.asyncio
async def test_cancelled_source_open_releases_its_client(monkeypatch):
    client=SimpleNamespace(closed=False);entered=asyncio.Event()
    async def stream(*args):entered.set();await asyncio.Event().wait()
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    task=asyncio.create_task(music_http._stream_local_song(music.Conf('','',''),'draft','',None))
    await entered.wait();task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert client.closed


@pytest.mark.asyncio
@pytest.mark.parametrize('method',['GET','HEAD'])
async def test_failed_response_start_closes_audio_before_generator_runs(monkeypatch,method):
    body=DraftBody('large');upstream=httpx.Response(200,stream=body,headers={'content-type':'audio/ogg'})
    client=SimpleNamespace(closed=False)
    async def stream(*args):return upstream
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    response=await music_http._stream_local_song(music.Conf('','',''),'draft','',None)
    async def send(message):raise OSError('browser left before response headers')
    async def receive():await asyncio.Event().wait()
    with pytest.raises(Exception):
        await response({'type':'http','method':method,'path':'/','headers':[], 'asgi':{'spec_version':'2.4'}},receive,send)
    assert body.reads==0
    assert body.closed and client.closed


@pytest.mark.asyncio
async def test_encoded_error_is_closed_without_decompression(monkeypatch):
    body=DraftBody('empty-stall')
    response=httpx.Response(503,stream=body,headers={'content-type':'text/plain','content-encoding':'gzip'})
    client=SimpleNamespace(closed=False)
    async def stream(*args):return response
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    result=await asyncio.wait_for(music_http._stream_local_song(music.Conf('','',''),'draft','',None),.2)
    assert result.status_code==502 and body.reads==0 and body.closed and client.closed


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['read','cancel'])
async def test_streaming_audio_cleanup_survives_mid_response_failure(monkeypatch,failure):
    delivered=asyncio.Event()
    class AudioBody(httpx.AsyncByteStream):
        closed=False
        async def __aiter__(self):
            yield b'draft audio'
            if failure=='read':raise httpx.ReadError('lost source')
            await asyncio.Event().wait()
        async def aclose(self):self.closed=True
    body=AudioBody();upstream=httpx.Response(206,stream=body,headers={'content-type':'audio/ogg'})
    client=SimpleNamespace(closed=False)
    async def stream(*args):return upstream
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    response=await music_http._stream_local_song(music.Conf('','',''),'draft','',None)
    async def send(message):
        if message.get('body'):delivered.set()
    async def receive():await asyncio.Event().wait()
    task=asyncio.create_task(response({'type':'http','method':'GET','path':'/','headers':[], 'asgi':{'spec_version':'2.4'}},receive,send))
    await asyncio.wait_for(delivered.wait(),.2)
    if failure=='cancel':task.cancel()
    with pytest.raises(httpx.ReadError if failure=='read' else asyncio.CancelledError):await task
    assert body.closed and client.closed


@pytest.mark.asyncio
async def test_preloaded_error_response_still_releases_client(monkeypatch):
    response=httpx.Response(503,content=b'draft failure',headers={'content-type':'text/plain'})
    client=SimpleNamespace(closed=False)
    async def stream(*args):return response
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    result=await music_http._stream_local_song(music.Conf('','',''),'draft','',None)
    assert result.status_code==502 and client.closed


@pytest.mark.asyncio
@pytest.mark.parametrize('status',[200,206])
async def test_encoded_audio_becomes_complete_identity_representation(monkeypatch,status):
    import gzip
    payload=b'draft audio bytes'*100
    encoded=gzip.compress(payload)
    headers={'content-type':'audio/ogg','content-encoding':'gzip','content-length':str(len(encoded))}
    first_headers=headers|({'content-range':f'bytes 0-{len(encoded)-1}/{len(encoded)}'} if status==206 else {})
    upstream=httpx.Response(status,stream=httpx.ByteStream(encoded),headers=first_headers)
    client=SimpleNamespace(calls=0)
    async def stream(*args):
        client.calls+=1
        return upstream if client.calls==1 else httpx.Response(200,stream=httpx.ByteStream(encoded),headers=headers)
    async def close():pass
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    response=await music_http._stream_local_song(music.Conf('','',''),'draft','',None)
    messages=[]
    async def send(message):messages.append(message)
    async def receive():await asyncio.Event().wait()
    await response({'type':'http','method':'GET','path':'/','headers':[], 'asgi':{'spec_version':'2.4'}},receive,send)
    assert b''.join(message.get('body',b'') for message in messages)==payload
    assert 'content-encoding' not in response.headers
    assert response.headers['content-length']==str(len(payload))
    assert client.calls==(2 if status==206 else 1)


@pytest.mark.asyncio
async def test_upstream_stream_requests_identity_for_range_correctness():
    seen=[]
    def upstream(request):
        seen.append(request.headers)
        return httpx.Response(206,stream=httpx.ByteStream(b'audio'),headers={'content-type':'audio/ogg'})
    async with music.Client(music.Conf('https://draft.test','draft','fake'),transport=httpx.MockTransport(upstream)) as client:
        response=await client.stream('draft','draft browser','bytes=0-4')
        await response.aclose()
    assert seen[0]['accept-encoding']=='identity'
    assert seen[0]['range']=='bytes=0-4'


@pytest.mark.asyncio
async def test_head_does_not_download_audio(monkeypatch):
    class Audio(httpx.AsyncByteStream):
        reads=0;closed=False
        async def __aiter__(self):
            for _ in range(100):
                self.reads+=1;yield b'draft audio'*1000
        async def aclose(self):self.closed=True
    body=Audio();upstream=httpx.Response(200,stream=body,headers={'content-type':'audio/ogg','content-length':'1100000'})
    client=SimpleNamespace(closed=False)
    async def stream(*args):return upstream
    async def close():client.closed=True
    client.stream,client.aclose=stream,close
    monkeypatch.setattr(music_http,'_music_client',lambda _:client)
    response=await music_http._stream_local_song(music.Conf('','',''),'draft','',None)
    messages=[]
    async def send(message):messages.append(message)
    async def receive():await asyncio.Event().wait()
    await response({'type':'http','method':'HEAD','path':'/','headers':[], 'asgi':{'spec_version':'2.4'}},receive,send)
    assert body.reads==0, 'HEAD probes must not consume an entire upstream song'
    assert body.closed and client.closed
    assert all(not m.get('body') for m in messages)
    assert response.headers['content-length']=='1100000'
