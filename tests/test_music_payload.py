"""Real decoder fixtures: structurally valid MP4 is not necessarily playable."""
import functools
import io
import struct

import av
import pytest

from hakoniwa import music_remux as mr


@functools.lru_cache(maxsize=24)
def playable_m4a(codec='aac', seconds=5, *, sample=None):
    if codec == 'mp3':
        from test_music_remux import make_m4a
        return make_m4a(codec, seconds)
    output = io.BytesIO()
    # BytesIO cannot faststart; a regular fragmented-free MP4 may put moov last.
    with av.open(output, 'w', format='mp4') as dst:
        stream = dst.add_stream({'opus':'libopus'}.get(codec,codec), rate=48000)
        stream.layout = 'mono'
        frame = av.AudioFrame(format='s16', layout='mono', samples=round(seconds*48000))
        frame.sample_rate=48000; frame.pts=0
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in [*stream.encode(frame), *stream.encode(None)]:dst.mux(packet)
    data=output.getvalue()
    if sample is not None:data+=struct.pack('>I4s',len(sample)+8,b'free')+sample
    return data


def damaged_payload(raw):
    data=bytearray(raw)
    for name,start,end in mr._mp4_boxes(data,0,len(data)):
        if name==b'mdat':data[start:end]=bytes(end-start)
    return bytes(data)


@pytest.mark.parametrize('variant,codec',[('saver','aac'),('indexed','flac')])
def test_undecodable_cached_payload_falls_back_and_stays_missing_until_replaced(tmp_path,variant,codec):
    cache=mr.VariantCache(str(tmp_path),64,variant)
    good=playable_m4a(codec);broken=damaged_payload(good)
    assert mr.mp4_info(broken)==mr.mp4_info(good)
    target=cache.put('draft',100,broken)
    assert cache.has('draft',100), 'background listing stays structural and lightweight'
    assert cache.open('draft',100) is None, 'playback must not repeatedly serve a known undecodable payload'
    assert not cache.has('draft',100), 'known decoder failure must enter the existing repair queue'
    for _ in range(3):assert cache.open('draft',100) is None
    cache.put('draft',100,good)
    with cache.open('draft',100) as source:assert source.read()==good
    assert cache.has('draft',100)


@pytest.mark.parametrize('codec',['aac','opus','flac'])
def test_startup_probe_accepts_real_encoder_and_restores_file_position(codec):
    source=io.BytesIO(playable_m4a(codec));source.seek(7)
    mr.mp4_check_start(source)
    assert source.tell()==7
    assert not source.closed
    mr.mp4_check_start(bytearray(source.getvalue()))


def test_startup_probe_has_hard_read_budget(monkeypatch):
    class Counted(io.BytesIO):
        total=0
        def read(self,n=-1):
            data=super().read(n);self.total+=len(data);return data
    source=Counted(playable_m4a('aac'))
    monkeypatch.setattr(mr,'MAX_MP4_PROBE_BYTES',100)
    with pytest.raises(mr.RemuxError):mr.mp4_check_start(source)
    assert source.total<=100
    assert source.tell()==0


def test_startup_probe_does_not_scan_whole_padded_file():
    class Counted(io.BytesIO):
        total=0
        def read(self,n=-1):
            data=super().read(n);self.total+=len(data);return data
    source=Counted(playable_m4a('aac',sample=bytes(4*1024*1024)))
    mr.mp4_check_start(source)
    assert source.total<128*1024


def test_playback_probes_coalesce_and_negative_results_do_not_repeat(tmp_path,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    cache=mr.VariantCache(str(tmp_path),64,'saver');cache.put('draft',100,playable_m4a())
    check=mr.mp4_check_start;calls=[];lock=threading.Lock()
    def counted(source):
        with lock:calls.append(1)
        check(source)
    monkeypatch.setattr(mr,'mp4_check_start',counted)
    def open_one(_):
        with cache.open('draft',100) as source:assert source.read(4)
    with ThreadPoolExecutor(max_workers=8) as pool:list(pool.map(open_one,range(20)))
    assert len(calls)==1
    cache.put('draft',100,damaged_payload(playable_m4a()))
    for _ in range(5):assert cache.open('draft',100) is None
    assert len(calls)==2


def test_decoder_failure_cannot_poison_concurrent_atomic_repair(tmp_path,monkeypatch):
    cache=mr.VariantCache(str(tmp_path),64,'saver');good=playable_m4a()
    cache.put('draft',100,damaged_payload(good));check=mr.mp4_check_start
    def repair_during_probe(source):
        replacement=tmp_path/'replacement'
        replacement.write_bytes(good);replacement.replace(cache.path('draft',100))
        raise mr.RemuxError('old inode failed')
    monkeypatch.setattr(mr,'mp4_check_start',repair_during_probe)
    assert cache.open('draft',100) is None
    monkeypatch.setattr(mr,'mp4_check_start',check)
    with cache.open('draft',100) as source:assert source.read()==good


def test_playable_memory_is_bounded_and_catalog_does_not_decode(tmp_path,monkeypatch):
    monkeypatch.setattr(mr,'MAX_VALIDATED_VARIANTS',2)
    cache=mr.VariantCache(str(tmp_path),64,'saver');check=mr.mp4_check_start;calls=[]
    def counted(source):calls.append(1);check(source)
    monkeypatch.setattr(mr,'mp4_check_start',counted)
    for i in range(5):
        cache.put(str(i),100,playable_m4a());assert cache.has(str(i),100)
    assert calls==[]
    for i in range(5):
        with cache.open(str(i),100):pass
    assert len(cache._playable)==2


def test_busy_decode_does_not_permanently_poison_healthy_cache(tmp_path,monkeypatch):
    cache=mr.VariantCache(str(tmp_path),64,'saver');cache.put('draft',100,playable_m4a())
    check=mr.mp4_check_start
    def busy(source):raise mr.RemuxProbeTimeout('busy')
    monkeypatch.setattr(mr,'mp4_check_start',busy)
    assert cache.open('draft',100) is None
    assert cache.has('draft',100), 'a timeout alone is not corruption'
    monkeypatch.setattr(mr,'mp4_check_start',check)
    with cache.open('draft',100):pass


def test_startup_deadline_reports_transient_timeout(monkeypatch):
    clock=mr.time.monotonic;calls=0
    def delayed():
        nonlocal calls
        calls+=1
        return clock()+(2 if calls>1 else 0)
    monkeypatch.setattr(mr.time,'monotonic',delayed)
    with pytest.raises(mr.RemuxProbeTimeout):mr.mp4_check_start(playable_m4a())
