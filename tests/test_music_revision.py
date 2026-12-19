"""Content identity from the existing loopback gateway, not song timestamps."""
import asyncio
import time
import sqlite3
from unittest.mock import AsyncMock

import httpx
import pytest
from hakoniwa import music, music_remux, music_duration, music_http, music_revision
from test_music_ios import player, STREAM, QUEUE
from test_music_payload import playable_m4a


@pytest.mark.asyncio
async def test_metadata_head_tracks_same_size_replacement_without_audio_reads():
    seen=[];digest=['a'*40]
    def upstream(request):
        seen.append(request)
        return httpx.Response(200,headers={'etag':'"'+digest[0]+'"','content-length':'1234'})
    info=music.SongFile('draft','flac',1234,900,30,'Draft',source_path='draft/source.flac')
    async with music.Client(music.Conf('http://127.0.0.1:4535','draft','draft'),transport=httpx.MockTransport(upstream)) as client:
        assert await client.source_revision(info)=='a'*40
        digest[0]='b'*40
        assert await client.source_revision(info)=='b'*40
    assert [r.method for r in seen]==['HEAD','HEAD']
    assert all(r.url.host=='127.0.0.1' and r.url.port==4534 and not r.url.query for r in seen)


def test_same_size_source_replacement_cannot_hit_old_variant(tmp_path):
    cache=music_remux.VariantCache(str(tmp_path),64,'saver')
    assert cache.path('draft',1234,source_version='a'*40)!=cache.path('draft',1234,source_version='b'*40)


@pytest.mark.asyncio
async def test_duration_cache_identity_includes_source_revision(monkeypatch):
    calls=[]
    async def probe(client,sid,suffix,size,**kwargs):calls.append(kwargs);return 10 if len(calls)==1 else 20
    monkeypatch.setattr(music_duration,'_probe',probe)
    music_duration._cache.clear();music_duration._misses.clear()
    async with music.Client(music.Conf('https://draft.test','draft','draft'),transport=httpx.MockTransport(lambda r:httpx.Response(500))) as client:
        assert await music_duration.verify(client,'draft','flac',1234,source_version='a'*40)==10
        assert await music_duration.verify(client,'draft','flac',1234,source_version='b'*40)==20
        assert await music_duration.verify(client,'draft','flac',1234,source_version='b'*40)==20
    assert len(calls)==2



def revision_fixture(player,monkeypatch):
    client,root=player
    with sqlite3.connect(root.parent/'navidrome.db') as db:
        db.execute('ALTER TABLE media_file ADD COLUMN path TEXT')
        db.execute("UPDATE media_file SET path='draft/source.opus' WHERE id='opus'")
    monkeypatch.setattr(music_http,'_music_conf',AsyncMock(return_value=music.Conf('http://127.0.0.1:4535','draft','draft')))
    version=['a'*40]
    async def current(self,info):return version[0] if info.id=='opus' else None
    monkeypatch.setattr(music.Client,'source_revision',current)
    return client,version,music_http._variant_cache('apple')


def test_http_same_size_replacement_ignores_old_variant_and_requeues_current_source(player,monkeypatch):
    client,version,cache=revision_fixture(player,monkeypatch)
    audio=playable_m4a('opus')
    assert client.put(f'{QUEUE}/opus?size=100&variant=apple&source_version='+version[0],content=audio).status_code==200
    assert client.get(f'{STREAM}/opus?profile=ios',headers={'Range':'bytes=0-15'}).content==audio[:16]
    version[0]='b'*40
    assert client.get(f'{STREAM}/opus?profile=ios').status_code==302
    pending=client.get(f'{QUEUE}/pending?variants=apple&scan_limit=128').json()
    item=next(s for s in pending['songs'] if s['id']=='opus')
    assert item['source_version']==version[0]
    assert client.put(f'{QUEUE}/opus?size=100&variant=apple&source_version='+('a'*40),content=audio).status_code==409
    assert client.put(f'{QUEUE}/opus?size=100&variant=apple&source_version='+version[0],content=audio).status_code==200
    assert client.get(f'{STREAM}/opus?profile=ios',headers={'Range':'bytes=0-15'}).content==audio[:16]


def test_upload_rechecks_source_after_validation_and_keeps_healthy_generation(player,monkeypatch):
    client,version,cache=revision_fixture(player,monkeypatch)
    audio=playable_m4a('opus')
    cache.put('opus',100,audio,source_version='a'*40)
    original=music_remux.mp4_check_start
    def changing_source(raw):
        original(raw);version[0]='b'*40
    monkeypatch.setattr(music_remux,'mp4_check_start',changing_source)
    result=client.put(f'{QUEUE}/opus?size=100&variant=apple&source_version='+('a'*40),content=audio)
    assert result.status_code==409
    assert cache.path('opus',100,source_version='a'*40).read_bytes()==audio
    assert not cache.path('opus',100,source_version='b'*40).exists()

@pytest.mark.asyncio
async def test_local_gateway_uses_only_public_file_metadata_when_config_has_no_db(tmp_path,monkeypatch):
    from hakoniwa import music_revision
    db=tmp_path/'metadata.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE media_file (id TEXT PRIMARY KEY,path TEXT,size INTEGER)')
        conn.execute('INSERT INTO media_file VALUES (?,?,?)',('draft','draft/source.opus',1234))
    monkeypatch.setattr(music_revision,'LOCAL_CATALOG',str(db),raising=False)
    seen=[]
    def upstream(request):
        seen.append(request);return httpx.Response(200,headers={'etag':'"'+('a'*40)+'"','content-length':'1234'})
    async with music.Client(music.Conf('http://127.0.0.1:4535','draft','draft'),transport=httpx.MockTransport(upstream)) as client:
        assert await client.source_revision(music.SongFile('draft','opus',1234,192,5,'Draft'))=='a'*40
    assert len(seen)==1 and seen[0].url.path=='/files/draft/source.opus'

@pytest.mark.asyncio
@pytest.mark.parametrize('headers',[
    {'etag':'W/"'+('a'*40)+'"','content-length':'1234'},
    {'etag':'"'+('a'*40)+'"','content-length':'1235'},
    {'etag':'"'+('a'*40)+'"','content-length':'1234','content-encoding':'gzip'},
    {'etag':'"not-a-digest"','content-length':'1234'},
])
async def test_metadata_contract_fails_closed(headers):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers=headers))) as client:
        assert await music_revision.read(client,'http://127.0.0.1:4535','draft/source',1234)==''


@pytest.mark.asyncio
async def test_metadata_cold_burst_is_bounded_and_coalesces():
    active=peak=calls=0
    async def upstream(request):
        nonlocal active,peak,calls
        active+=1;calls+=1;peak=max(peak,active)
        try:
            await asyncio.sleep(.02)
            return httpx.Response(200,headers={'etag':'"'+('a'*40)+'"','content-length':'1234'})
        finally:active-=1
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        start=time.monotonic()
        result=await asyncio.gather(*(music_revision.read(client,'http://127.0.0.1:4535',f'draft/{n%20}',1234) for n in range(100)))
        elapsed=time.monotonic()-start
    assert result==['a'*40]*100 and calls==20 and peak<=4 and elapsed<1
    print({'metadata_requests':100,'actual_heads':calls,'max_concurrency':peak,'elapsed_ms':round(elapsed*1000,2)})


def test_versioned_cold_scan_checks_one_page_of_5000_without_audio_io(tmp_path):
    files=[music.SongFile(f'draft-{i:05d}','opus',1234,192,30,'Draft',source_path='draft/source') for i in range(5000)]
    cache=music_remux.VariantCache(str(tmp_path),64,'apple')
    start=time.monotonic()
    todo,scan=music_http._pending_page(files,{'apple':cache},False,set(),{},set(),'',128,50,True)
    elapsed=time.monotonic()-start
    assert len(todo)==50 and scan['checked']==50 and scan['position']==50 and not scan['complete']
    assert elapsed<.2
    print({'catalog_size':5000,'page_candidates':len(todo),'scan_ms':round(elapsed*1000,2)})

@pytest.mark.parametrize('local_db',[True,False])
def test_duration_endpoint_revises_same_size_source_with_or_without_db_config(player,monkeypatch,local_db):
    from test_music_source_duration import _flac_header
    client,root=player
    version=['a'*40];seconds=[30]
    async def revision(self,info):return version[0]
    monkeypatch.setattr(music.Client,'source_revision',revision)
    if not local_db:monkeypatch.setattr(music_http.state.settings,'navidrome_db','')
    def upstream(request):
        if request.url.path=='/rest/getSong':
            return httpx.Response(200,json={'subsonic-response':{'status':'ok','song':{
                'id':'flac','suffix':'flac','size':100,'duration':30,'title':'Draft'}}})
        return httpx.Response(206,content=_flac_header(rate=48000,samples=seconds[0]*48000),headers={
            'content-range':'bytes 0-41/100','etag':'"'+version[0]+'"'})
    monkeypatch.setattr(music_http.state,'music_transport',httpx.MockTransport(upstream))
    music_duration._cache.clear();music_duration._misses.clear()
    assert client.get('/api/music/song/flac/source-duration').json()['seconds']==30
    version[0]='b'*40;seconds[0]=60
    assert client.get('/api/music/song/flac/source-duration').json()['seconds']==60
