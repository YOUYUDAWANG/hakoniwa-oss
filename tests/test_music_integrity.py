"""Full-song corruption must be rejected before a derived file is admitted."""
import io
import sqlite3
import asyncio
import os
import time
import json

import av
import pytest

from hakoniwa import music_remux, music_integrity, music_integrity_cache
from test_music_ios import player, QUEUE
from test_music_payload import playable_m4a


def corrupt_late_packet(raw):
    with av.open(io.BytesIO(raw)) as source:
        packets=[(p.pos,p.size) for p in source.demux(source.streams.audio[0]) if p.size and p.pos>=0]
    offset,size=packets[len(packets)*3//4]
    data=bytearray(raw);data[offset:offset+size]=bytes(size)
    return bytes(data)


def test_late_corruption_is_rejected_without_overwriting_healthy_cache(player):
    client,root=player
    with sqlite3.connect(root.parent/'navidrome.db') as db:
        db.execute("UPDATE media_file SET duration=20 WHERE id='vorbis'")
    healthy=playable_m4a('aac',seconds=20)
    bad=corrupt_late_packet(healthy)
    assert music_remux.mp4_info(bad)==music_remux.mp4_info(healthy)
    music_remux.mp4_check_start(bad)  # regression: the previous gate accepted it
    assert client.put(f'{QUEUE}/vorbis?size=100&variant=apple',content=healthy).status_code==200
    result=client.put(f'{QUEUE}/vorbis?size=100&variant=apple',content=bad)
    assert result.status_code==400
    assert result.json()['error']=='bad_mp4'
    target=music_remux.VariantCache(str(root/'apple'),64,'apple').path('vorbis',100)
    assert target.read_bytes()==healthy


def test_old_late_corruption_falls_back_and_validated_repair_stays_hot(player,monkeypatch):
    from hakoniwa import music_integrity
    client,root=player
    healthy=playable_m4a('aac',seconds=20)
    with sqlite3.connect(root.parent/'navidrome.db') as db:
        db.execute("UPDATE media_file SET duration=20 WHERE id='vorbis'")
    cache=music_remux.VariantCache(str(root/'apple'),64,'apple')
    cache.put('vorbis',100,corrupt_late_packet(healthy))
    calls=[];original=music_integrity.validate
    async def counted(*args,**kwargs):
        calls.append(kwargs);return await original(*args,**kwargs)
    monkeypatch.setattr(music_integrity,'validate',counted)
    response=client.get('/api/music/stream/vorbis?profile=ios')
    assert response.status_code==302, 'unverified old M4A must not reach the media element'
    # An ordinary worker repair is sufficient; subsequent Range reads stay cheap.
    result=client.put(f'{QUEUE}/vorbis?size=100&variant=apple',content=healthy)
    assert result.status_code==200
    before=len(calls)
    for _ in range(5):
        response=client.get('/api/music/stream/vorbis?profile=ios',headers={'Range':'bytes=0-15'})
        assert response.status_code==206 and response.content==healthy[:16]
    assert len(calls)==before, 'hot playback must not decode the full song again'


@pytest.mark.asyncio
@pytest.mark.parametrize('codec',['aac','opus','flac'])
async def test_complete_decoder_accepts_real_encoders(codec):
    result=await music_integrity.validate(playable_m4a(codec,seconds=20))
    assert result['seconds']==pytest.approx(20,abs=.1)


@pytest.mark.asyncio
async def test_timeout_kills_decoder_and_releases_capacity(monkeypatch):
    children=[];original=asyncio.create_subprocess_exec
    async def capture(*args,**kwargs):
        child=await original(*args,**kwargs);children.append(child);return child
    monkeypatch.setattr(asyncio,'create_subprocess_exec',capture)
    monkeypatch.setattr(music_integrity,'MAX_SECONDS',.001)
    with pytest.raises(music_integrity.IntegrityBusy):
        await music_integrity.validate(playable_m4a('aac',20))
    assert len(children)==1 and children[0].returncode is not None
    monkeypatch.setattr(music_integrity,'MAX_SECONDS',30)
    assert (await music_integrity.validate(playable_m4a('aac',20)))['seconds']>19


@pytest.mark.asyncio
async def test_cancelled_decode_reaps_child(monkeypatch):
    children=[];started=asyncio.Event();original=asyncio.create_subprocess_exec
    async def held(*args,**kwargs):
        child=await original(args[0],'-c','import time; time.sleep(30)',**kwargs)
        children.append(child);started.set();return child
    monkeypatch.setattr(asyncio,'create_subprocess_exec',held)
    task=asyncio.create_task(music_integrity.validate(playable_m4a('aac',20)))
    await asyncio.wait_for(started.wait(),2);task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert children[0].returncode is not None


def test_same_size_corruption_cannot_reuse_receipt_even_when_mtime_restored(player):
    client,root=player;raw=playable_m4a('aac',20)
    with sqlite3.connect(root.parent/'navidrome.db') as db:
        db.execute("UPDATE media_file SET duration=20 WHERE id='vorbis'")
    assert client.put(f'{QUEUE}/vorbis?size=100&variant=apple',content=raw).status_code==200
    path=music_remux.VariantCache(str(root/'apple'),64,'apple').path('vorbis',100)
    before=path.stat();path.write_bytes(corrupt_late_packet(raw));os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert client.get('/api/music/stream/vorbis?profile=ios').status_code==302
    deadline=time.monotonic()+3
    while music_integrity_cache.state(path)!='invalid' and time.monotonic()<deadline:time.sleep(.02)
    assert music_integrity_cache.state(path)=='invalid'
    pending=client.get(f'{QUEUE}/pending?variants=apple&scan_limit=128').json()
    assert any(s['id']=='vorbis' and 'apple' in s['variants'] for s in pending['songs'])


@pytest.mark.asyncio
async def test_expired_valid_receipt_hashes_once_without_decoding_again(tmp_path,monkeypatch):
    path=tmp_path/'draft.m4a';path.write_bytes(playable_m4a('aac',20))
    full=await music_integrity.validate(path)
    assert await music_integrity_cache.admit(path,full)
    receipt=path.with_suffix('.m4a'+music_remux.INTEGRITY_RECEIPT_SUFFIX)
    record=json.loads(receipt.read_text());record['checked_at']=0;receipt.write_text(json.dumps(record))
    calls=[];original=music_integrity.validate
    async def counted(*args,**kwargs):calls.append(kwargs);return await original(*args,**kwargs)
    monkeypatch.setattr(music_integrity,'validate',counted)
    for _ in range(30):music_integrity_cache.schedule(path)
    await asyncio.gather(*list(music_integrity_cache._jobs.values()))
    assert music_integrity_cache.ready(path) and calls==[{'hash_only':True}]
    for _ in range(10):assert music_integrity_cache.ready(path)
    assert len(calls)==1


def test_replacement_between_receipt_and_open_cannot_serve_unverified_inode(player,monkeypatch):
    from hakoniwa import music_http
    client,_=player;raw=playable_m4a('aac',20)
    with sqlite3.connect(music_http.state.settings.navidrome_db) as db:
        db.execute("UPDATE media_file SET duration=20 WHERE id='vorbis'")
    assert client.put(f'{QUEUE}/vorbis?size=100&variant=apple',content=raw).status_code==200
    cache=music_http._variant_cache('apple');original=cache.open;swapped=[]
    def replacement(*args,**kwargs):
        if not swapped:
            cache.put('vorbis',100,corrupt_late_packet(raw));swapped.append(True)
        return original(*args,**kwargs)
    monkeypatch.setattr(cache,'open',replacement)
    assert client.get('/api/music/stream/vorbis?profile=ios').status_code==302


@pytest.mark.asyncio
async def test_cold_background_queue_is_bounded_and_bad_generation_runs_once(tmp_path,monkeypatch):
    entered=asyncio.Event();release=asyncio.Event();calls=[]
    async def corrupt(path,**kwargs):
        calls.append(path);entered.set();await release.wait()
        raise music_remux.RemuxError('draft corruption')
    monkeypatch.setattr(music_integrity,'validate',corrupt)
    paths=[]
    for index in range(100):
        path=tmp_path/f'draft-{index}.m4a';path.write_bytes(b'draft');paths.append(path)
        music_integrity_cache.schedule(path)
    await asyncio.wait_for(entered.wait(),2)
    assert len(music_integrity_cache._jobs)==16 and len(calls)==1
    release.set();await asyncio.gather(*list(music_integrity_cache._jobs.values()))
    assert len(calls)==16
    for _ in range(10):music_integrity_cache.schedule(paths[0])
    await asyncio.gather(*list(music_integrity_cache._jobs.values()))
    assert len(calls)==16 and music_integrity_cache.state(paths[0])=='invalid'


@pytest.mark.asyncio
async def test_resource_exhaustion_is_retryable_not_corruption(monkeypatch):
    original=asyncio.create_subprocess_exec
    async def limited(*args,**kwargs):return await original(args[0],'-c','raise SystemExit(3)',**kwargs)
    monkeypatch.setattr(asyncio,'create_subprocess_exec',limited)
    with pytest.raises(music_integrity.IntegrityBusy):
        await music_integrity.validate(playable_m4a('aac'))


@pytest.mark.asyncio
async def test_failed_generated_index_does_not_rebuild_on_every_play(player,monkeypatch):
    from hakoniwa import music_http, music
    _,_=player;cache=music_http._variant_cache('indexed')
    broken=corrupt_late_packet(playable_m4a('flac',20));builds=[]
    def generated(sid,size,raw,**kwargs):
        builds.append(1);return cache.put(sid,size,broken,**kwargs)
    monkeypatch.setattr(cache,'index_flac',generated)
    conf=music.Conf('https://navidrome.test','draft','draft')
    for _ in range(4):
        assert await music_http._indexed_flac(conf,'flac',100) is None
    assert builds==[1]
    assert music_integrity_cache.state(cache.path('flac',100))=='unrecoverable'
