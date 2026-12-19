"""Ogg → WebM 换封装（2026-11-16）。

需求：「很多歌的进度条是错的」「这个歌应该有五分多钟 还有有的几分钟的歌时长写了两小时」。
查实：Safari 内核（Mac 的箱庭 App、Safari、iPhone）放 Ogg 时按开头码率估时长，303 秒的歌报 266 秒并在 262 秒提前收尾，
193 秒的歌报 264 秒、放完以后接着走静音；换成 WebM 就对了。这里验证换出来的 WebM：时长、每个包的时间戳、结尾裁剪、Cues 都对，
音频包原样不动。浏览器里的实际表现（时长、拖进度、放到结尾）当天在 WKWebView 里实测过，不在单元测试里。
"""
from __future__ import annotations

import os
import struct
from pathlib import Path

import pytest

from hakoniwa import music_remux as mr

FIX = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# 造 Ogg 文件
# ---------------------------------------------------------------------------

def _crc_table() -> list[int]:
    t = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) if r & 0x80000000 else (r << 1)
        t.append(r & 0xFFFFFFFF)
    return t


_CRC = _crc_table()


def _page(serial: int, seq: int, granule: int, segs: list[int], body: bytes, htype: int) -> bytes:
    head = b"OggS" + bytes([0, htype]) + struct.pack("<qIII", granule, serial, seq, 0) + bytes([len(segs)]) + bytes(segs)
    page = bytearray(head + body)
    crc = 0
    for b in page:
        crc = ((crc << 8) ^ _CRC[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
    page[22:26] = struct.pack("<I", crc)
    return bytes(page)


def make_ogg(packets: list[bytes], granules: list[int], *, serial: int = 7, per_page: int = 4, max_segs: int = 255) -> bytes:
    """packets 是整条流的包（头包在前），granules[i] 是第 i 个包结束时的 granule（头包写 0）。
    每页最多 per_page 个包；一个包超过 max_segs 段就跨页（续页标 0x01）。"""
    out, seq, i = [], 0, 0
    pending: list[tuple[int, bytes]] = []          # (包号, 还没写完的剩余部分)
    queue = [(k, p) for k, p in enumerate(packets)]
    first = True
    while queue or pending:
        segs: list[int] = []
        body = bytearray()
        htype = 0x02 if first else 0
        first = False
        cont = False
        granule = -1
        done_here = 0
        if pending:
            cont = True
            queue = pending + queue
            pending = []
        while queue and done_here < per_page:
            k, data = queue[0]
            need = len(data) // 255 + 1
            if len(segs) + need > max_segs:
                room = max_segs - len(segs)
                if room <= 0:
                    break
                take = room * 255
                segs += [255] * room
                body += data[:take]
                queue.pop(0)
                pending = [(k, data[take:])]
                break
            segs += [255] * (len(data) // 255) + [len(data) % 255]
            body += data
            queue.pop(0)
            granule = granules[k]
            done_here += 1
            i += 1
        if cont:
            htype |= 0x01
        if not queue and not pending:
            htype |= 0x04
        out.append(_page(serial, seq, granule, segs, bytes(body), htype))
        seq += 1
    return b"".join(out)


def opus_head(pre_skip: int = 312, channels: int = 2) -> bytes:
    return b"OpusHead" + bytes([1, channels]) + struct.pack("<HIhB", pre_skip, 48000, 0, 0)


def make_ogg_opus(n: int = 300, pre_skip: int = 312, trim: int = 500, payload: int = 120, **kw) -> bytes:
    """n 个 20ms 的 Opus 包（TOC 0xF8：CELT 20ms 单帧），最后一页的 granule 比包的总采样少 trim。"""
    head, tags = opus_head(pre_skip), b"OpusTags" + struct.pack("<I", 4) + b"test" + struct.pack("<I", 0)
    audio = [bytes([0xF8]) + bytes([k % 251]) * payload for k in range(n)]
    gran = [0, 0] + [960 * (k + 1) for k in range(n)]
    gran[-1] = 960 * n - trim
    return make_ogg([head, tags, *audio], gran, **kw)


# ---------------------------------------------------------------------------
# 读 WebM
# ---------------------------------------------------------------------------

def _vint(b: bytes, i: int, keep: bool) -> tuple[int, int]:
    first, n, m = b[i], 1, 0x80
    while not first & m:
        m >>= 1
        n += 1
    v = first if keep else first & (m - 1)
    for k in range(1, n):
        v = (v << 8) | b[i + k]
    return v, n


_MASTER = {0x1A45DFA3, 0x18538067, 0x114D9B74, 0x4DBB, 0x1549A966, 0x1654AE6B, 0xAE, 0xE1, 0x1F43B675, 0xA0, 0x1C53BB6B, 0xBB, 0xB7}


def parse_webm(b: bytes) -> dict:
    out: dict = {"blocks": [], "clusters": [], "cues": [], "pad": None, "seek": {}}
    seg_start = [0]

    def walk(i: int, end: int, ctx: dict) -> None:
        while i < end:
            at = i
            eid, n = _vint(b, i, True)
            i += n
            size, n2 = _vint(b, i, False)
            i += n2
            d = b[i:i + size]
            if eid == 0x18538067:
                seg_start[0] = i
            if eid == 0x1F43B675:
                out["clusters"].append(at - seg_start[0])
            if eid == 0x4DBB:
                sub: dict = {}
                walk(i, i + size, sub)
                out["seek"][sub["id"]] = sub["pos"]
            elif eid == 0xBB:
                sub = {}
                walk(i, i + size, sub)
                out["cues"].append((sub["time"], sub["pos"]))
            elif eid in _MASTER:
                walk(i, i + size, ctx)
            elif eid == 0xE7:
                ctx["cluster_ts"] = int.from_bytes(d, "big")
            elif eid in (0xA3, 0xA1):
                out["blocks"].append((ctx["cluster_ts"] + int.from_bytes(d[1:3], "big", signed=True), d[3], d[4:]))
            elif eid == 0x75A2:
                out["pad"] = int.from_bytes(d, "big", signed=True)
            elif eid == 0x4489:
                out["duration"] = struct.unpack(">d", d)[0]
            elif eid == 0x86:
                out["codec"] = d.decode()
            elif eid == 0x63A2:
                out["private"] = d
            elif eid == 0x56AA:
                out["delay"] = int.from_bytes(d, "big")
            elif eid == 0xB5:
                out["rate"] = struct.unpack(">d", d)[0]
            elif eid == 0x9F:
                out["channels"] = int.from_bytes(d, "big")
            elif eid == 0x4282:
                out["doctype"] = d.decode()
            elif eid == 0x53AB:
                ctx["id"] = int.from_bytes(d, "big")
            elif eid == 0x53AC:
                ctx["pos"] = int.from_bytes(d, "big")
            elif eid == 0xB3:
                ctx["time"] = int.from_bytes(d, "big")
            elif eid == 0xF1:
                ctx["pos"] = int.from_bytes(d, "big")
            i += size

    walk(0, len(b), {})
    out["segment_start"] = seg_start[0]
    return out


def _element_at(b: bytes, seg_start: int, pos: int) -> int:
    return _vint(b, seg_start + pos, True)[0]


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------

def test_opus_duration_timestamps_and_end_trim():
    raw = make_ogg_opus(n=300, pre_skip=312, trim=500)
    w = mr.ogg_to_webm(raw)
    p = parse_webm(w)
    assert p["doctype"] == "webm" and p["codec"] == "A_OPUS" and p["rate"] == 48000.0 and p["channels"] == 2
    assert p["private"] == opus_head(312)
    assert p["delay"] == 6_500_000                                          # pre-skip 312 个采样 = 6.5ms
    # 时长 = 最后的 granule 减 pre-skip：(300*960 - 500 - 312) / 48000 秒
    assert p["duration"] == pytest.approx((300 * 960 - 500 - 312) / 48, abs=0.01)
    assert len(p["blocks"]) == 300
    assert [t for t, _, _ in p["blocks"][:4]] == [0, 20, 40, 60] and p["blocks"][-1][0] == 299 * 20
    assert [d for _, _, d in p["blocks"]] == [bytes([0xF8]) + bytes([k % 251]) * 120 for k in range(300)]   # 音频包原样
    assert p["pad"] == round(500 * 1e9 / 48000)                             # 结尾多出的 500 个采样用 DiscardPadding 裁掉
    assert all(flags == 0x80 for _, flags, _ in p["blocks"][:-1])          # 都是关键帧


def test_opus_cues_point_at_clusters():
    w = mr.ogg_to_webm(make_ogg_opus(n=1000, trim=0))
    p = parse_webm(w)
    assert len(p["clusters"]) == 4                                          # 20 秒，5 秒一段
    assert [t for t, _ in p["cues"]] == [0, 5000, 10000, 15000]
    assert [pos for _, pos in p["cues"]] == p["clusters"]
    for _, pos in p["cues"]:
        assert _element_at(w, p["segment_start"], pos) == 0x1F43B675
    for eid, pos in p["seek"].items():                                      # SeekHead 指的位置上确实是那个元素
        assert _element_at(w, p["segment_start"], pos) == eid
    assert set(p["seek"]) == {0x1549A966, 0x1654AE6B, 0x1C53BB6B}
    assert p["pad"] is None                                                 # 没有要裁的就不写


def test_packets_spanning_pages_are_joined():
    big = [bytes([0xF8]) + bytes([k]) * 700 for k in range(6)]             # 每个包 701 字节，一页只给 2 段，必然跨页
    head = opus_head()
    tags = b"OpusTags" + struct.pack("<I", 0) + struct.pack("<I", 0)
    raw = make_ogg([head, tags, *big], [0, 0] + [960 * (k + 1) for k in range(6)], per_page=1, max_segs=2)
    p = parse_webm(mr.ogg_to_webm(raw))
    assert [d for _, _, d in p["blocks"]] == big


def test_real_opus_and_vorbis_files():
    """两段 1.234 秒的 440Hz 正弦波（ffmpeg 生成：libopus 16k 单声道；ffmpeg 自带 vorbis 编码器 22050Hz 双声道）。"""
    o = parse_webm(mr.ogg_to_webm((FIX / "sine-opus.opus").read_bytes()))
    assert o["codec"] == "A_OPUS" and o["duration"] == pytest.approx(1234.0, abs=0.5) and o["pad"] and o["channels"] == 1
    v_raw = (FIX / "sine-vorbis.ogg").read_bytes()
    v = parse_webm(mr.ogg_to_webm(v_raw))
    assert v["codec"] == "A_VORBIS" and v["rate"] == 22050.0 and v["channels"] == 2
    assert v["duration"] == pytest.approx(27264 / 22050 * 1000, abs=0.5)       # 最后的 granule 27264 / 22050
    lace = v["private"]
    assert lace[0] == 2 and lace[1] == 30 and lace[3:10] == b"\x01vorbis"      # Xiph 拼接：标识头 30 字节在前
    times = [t for t, _, _ in v["blocks"]]
    assert times == sorted(times) and times[0] == 0
    _, packets, _ = mr._ogg_stream(v_raw)
    assert [d for _, _, d in v["blocks"]] == packets[3:]                       # 音频包原样、一个不少


@pytest.mark.parametrize("raw, why", [
    (b"ID3\x04" + b"\x00" * 200, "不是 Ogg"),
    (b"fLaC" + b"\x00" * 200, "不是 Ogg"),
])
def test_unreadable_files_raise(raw, why):
    with pytest.raises(mr.RemuxError):
        mr.ogg_to_webm(raw)


def test_ogg_without_opus_or_vorbis_raises():
    flac_in_ogg = make_ogg([b"\x7fFLAC" + b"\x00" * 40, b"\x00" * 30], [0, 100])
    with pytest.raises(mr.RemuxError):
        mr.ogg_to_webm(flac_in_ogg)


def test_chained_ogg_raises():
    one = make_ogg_opus(n=20, serial=1)
    two = make_ogg_opus(n=20, serial=2)
    with pytest.raises(mr.RemuxError):
        mr.ogg_to_webm(one + two)


@pytest.mark.parametrize("toc, extra, samples", [
    (0xF8, b"", 960),          # CELT 20ms × 1
    (0xF9, b"", 1920),         # CELT 20ms × 2（code 1）
    (0xFB, b"\x03", 2880),     # CELT 20ms × 3（code 3，帧数在第二个字节）
    (0x08, b"", 960),          # SILK 窄带 20ms
    (0x18, b"", 2880),         # SILK 60ms
    (0x60, b"", 480),          # Hybrid 10ms
    (0x80, b"", 120),          # CELT 2.5ms
])
def test_opus_samples_from_toc(toc, extra, samples):
    assert mr.opus_samples(bytes([toc]) + extra + b"\x00") == samples


@pytest.mark.parametrize("ua, webkit_only", [
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)", True),            # 箱庭 Mac App 的 WKWebView
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15", True),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1", True),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/142.0 Mobile/15E148 Safari/604.1", True),   # iPhone 上的 Chrome 也是 Safari 内核
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.1 Safari/537.36", False),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.1 Safari/537.36 Edg/203.0.113.1", False),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:145.0) Gecko/20100101 Firefox/145.0", False),
    ("", False),
])
def test_is_webkit_only_for_safari_engine(ua, webkit_only):
    assert mr.is_webkit(ua) is webkit_only


def test_cache_put_get_and_names(tmp_path):
    raw = mr.ogg_to_webm(make_ogg_opus(n=50))
    cache = mr.VariantCache(str(tmp_path), 64)
    assert cache.get("song1", 123) is None and not cache.has("song1", 123)
    f = cache.put("song1", 123, raw)
    assert f.name == "song1-123.webm" and f.read_bytes() == raw and cache.has("song1", 123) and cache.get("song1", 123) == f
    assert cache.get("song1", 124) is None                                  # 文件换了（大小变了）就是新的一份
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]   # 临时文件改名后不留
    with pytest.raises(mr.RemuxError):
        cache.path("../etc", 1)


def test_cache_prunes_oldest_over_limit(tmp_path):
    cache = mr.VariantCache(str(tmp_path), 64)
    cache.limit = 3000                                                      # 测试里把上限压小
    paths = []
    for k in range(4):
        paths.append(cache.put(f"s{k}", 1, b"x" * 1000))
        os.utime(paths[-1], (1000 + k, 1000 + k))
    left = sorted(p.name for p in tmp_path.iterdir())
    assert "s3-1.webm" in left and "s0-1.webm" not in left                  # 最久没用的先删，刚写的留着


def test_ogg_files_ordered_by_plays(tmp_path):
    """Mac mini 换的顺序：只挑 Ogg 的歌、跳过曲库里已经丢了的，播放次数多的先换；带上曲库记的时长（交回来时核对用）。"""
    import sqlite3
    from hakoniwa import music
    db = tmp_path / "navidrome.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE media_file (id TEXT PRIMARY KEY, size INTEGER, title TEXT, suffix TEXT, missing BOOL, duration REAL);
        CREATE TABLE annotation (user_id TEXT, item_id TEXT, item_type TEXT, play_count INTEGER);
        INSERT INTO media_file VALUES ('a', 100, '少放', 'opus', 0, 61.5), ('b', 200, '常放', 'OPUS', 0, 303.25), ('c', 300, 'mp3', 'mp3', 0, 1),
                                      ('d', 400, '丢了', 'ogg', 1, 1), ('e', 500, 'Vorbis', 'ogg', 0, 253.15);
        INSERT INTO annotation VALUES ('u1', 'b', 'media_file', 30), ('u2', 'b', 'media_file', 5), ('u1', 'a', 'media_file', 2),
                                      ('u1', 'c', 'media_file', 99), ('u1', 'e', 'album', 50);
    """)
    con.commit()
    con.close()
    got = music.conversion_files(str(db))
    assert [(f.id, f.size, f.title) for f in got] == [("b", 200, "常放"), ("a", 100, "少放"), ("e", 500, "Vorbis")]
    assert got[0].duration == pytest.approx(303.25)
    assert music.conversion_files("") == [] and music.conversion_files(str(tmp_path / "nope.db")) == []


def test_webm_info_reads_codec_and_duration():
    """交上来的 WebM 收之前先看一眼：编码和时长。"""
    w = mr.ogg_to_webm(make_ogg_opus(n=300, pre_skip=312, trim=500))
    codec, dur = mr.webm_info(w)
    assert codec == "A_OPUS" and dur == pytest.approx((300 * 960 - 500 - 312) / 48, abs=0.01)
    v = mr.webm_info(mr.ogg_to_webm((FIX / "sine-vorbis.ogg").read_bytes()))
    assert v[0] == "A_VORBIS" and v[1] == pytest.approx(27264 / 22050 * 1000, abs=0.5)
    for bad in (b"", b"OggS" + b"\x00" * 50, w[:40], bytes.fromhex("1a45dfa3") + b"\xff" * 20):
        with pytest.raises(mr.RemuxError):
            mr.webm_info(bad)


def make_m4a(codec="aac", seconds=5, *, mvhd_version=0, tracks=1, sample=b"sample", extra_entry=None):
    """Synthetic, internally consistent sample tables; payload is not decoded."""
    def box(kind, content):
        return struct.pack(">I4s", 8 + len(content), kind) + content
    kind = {"aac": b"mp4a", "opus": b"Opus", "mp3": b".mp3", "flac": b"fLaC"}[codec]
    entry = struct.pack(">6sHHHIHHHHI", bytes(6), 1, 0, 0, 0, 2, 16, 0, 0, 48000 << 16)
    if codec == "opus":
        entry += box(b"dOps", struct.pack(">BBHIhB", 0, 2, 312, 48000, 0, 0))
    elif codec == "flac":
        info = struct.pack(">HH", 4096, 4096) + bytes(6)
        info += ((48000 << 44) | (1 << 41) | (15 << 36) | int(seconds * 48000)).to_bytes(8, "big") + bytes(16)
        entry += box(b"dfLa", bytes(4) + b"\x80\0\0\x22" + info)
    entries = box(kind, entry)
    if extra_entry is not None:
        entries += box(extra_entry, bytes(28))
    stsd = box(b"stsd", struct.pack(">II", 0, 1 + (extra_entry is not None)) + entries)
    ticks = int(seconds * 48000)
    stts = box(b"stts", struct.pack(">IIII", 0, 1, 1, ticks))
    stsc = box(b"stsc", struct.pack(">IIIII", 0, 1, 1, 1, 1))
    stsz = box(b"stsz", struct.pack(">III", 0, len(sample), 1))
    mdhd = box(b"mdhd", struct.pack(">IIIIII", 0, 0, 0, 48000, ticks, 0))
    hdlr = box(b"hdlr", bytes(8) + b"soun" + bytes(12))
    if mvhd_version:
        timing = struct.pack(">IQQIQ", 1 << 24, 0, 0, 1000, int(seconds * 1000))
    else:
        timing = struct.pack(">IIIII", 0, 0, 0, 1000, int(seconds * 1000))
    def moov(offset):
        stco = box(b"stco", struct.pack(">III", 0, 1, offset))
        track = box(b"trak", box(b"mdia", mdhd + hdlr + box(b"minf", box(b"stbl", stsd + stts + stsc + stsz + stco))))
        return box(b"moov", box(b"mvhd", timing) + track * tracks)
    ftyp = box(b"ftyp", b"isom\0\0\0\0")
    return ftyp + moov(len(ftyp) + len(moov(0)) + 8) + box(b"mdat", sample)


def test_mp4_info_reads_first_sample_description_and_movie_duration():
    assert mr.mp4_info(make_m4a("opus", 7.25, mvhd_version=1, extra_entry=b"mp4a")) == ("opus", 7250)
    assert mr.mp4_info(make_m4a("aac", 5.25)) == ("aac", 5250)


@pytest.mark.parametrize("raw", [
    b"not mp4",
    make_m4a()[:-1],
    make_m4a() + b"\0",
    struct.pack(">I4s", 7, b"free") + make_m4a(),
    make_m4a(sample=b""),
    make_m4a("mp3", extra_entry=b"mp4a"),
    make_m4a(seconds=0),
    make_m4a(tracks=0),
    make_m4a(tracks=2),
])
def test_mp4_info_rejects_invalid_uploads(raw):
    with pytest.raises(mr.RemuxError):
        mr.mp4_info(raw)


@pytest.mark.parametrize('duration', [float('nan'), float('inf'), float('-inf'), 0.0, -1.0])
def test_webm_info_rejects_non_playable_durations(duration):
    raw = bytearray(mr.ogg_to_webm(make_ogg_opus()))
    at = raw.index(b'\x44\x89\x88') + 3
    raw[at:at+8] = struct.pack('>d', duration)
    with pytest.raises(mr.RemuxError, match='时长'):
        mr.webm_info(raw)


def test_webm_info_uses_timestamp_scale_for_its_millisecond_contract():
    raw = bytearray(mr.ogg_to_webm(make_ogg_opus()))
    _, original_ms = mr.webm_info(raw)
    # A valid remuxer may use a different TimestampScale. Duration is expressed
    # in those ticks, not intrinsically in milliseconds.
    at = raw.index(b'\x2a\xd7\xb1\x83') + 4
    raw[at:at+3] = (2_000_000).to_bytes(3, 'big')
    assert mr.webm_info(raw)[1] == pytest.approx(original_ms * 2)


def _pages(raw):
    pages = []
    while raw:
        size = 27 + raw[26] + sum(raw[27:27 + raw[26]])
        pages.append(raw[:size])
        raw = raw[size:]
    return pages


def _with_flags(page, flags):
    return _page(struct.unpack_from('<I', page, 14)[0], struct.unpack_from('<I', page, 18)[0],
                 struct.unpack_from('<q', page, 6)[0], list(page[27:27 + page[26]]),
                 page[27 + page[26]:], flags)


@pytest.mark.parametrize('damage', ['partial_final_page', 'missing_final_page', 'corrupt_payload',
                                   'missing_middle_page', 'orphan_continuation', 'lost_continuation'])
def test_incomplete_or_damaged_ogg_is_never_remuxed_as_a_complete_song(damage):
    raw = make_ogg_opus(n=30, payload=1200, per_page=1, max_segs=2)
    pages = _pages(raw)
    if damage == 'partial_final_page':
        raw = raw[:-1]
    elif damage == 'missing_final_page':
        raw = b''.join(pages[:-1])
    elif damage == 'corrupt_payload':
        broken = bytearray(pages[-2]); broken[-1] ^= 1
        raw = b''.join(pages[:-2] + [bytes(broken), pages[-1]])
    elif damage == 'missing_middle_page':
        raw = b''.join(pages[:4] + pages[5:])
    else:
        i = next(i for i, page in enumerate(pages) if i > 2 and bool(page[5] & 1) == (damage == 'lost_continuation'))
        pages[i] = _with_flags(pages[i], pages[i][5] ^ 1)
        raw = b''.join(pages)
    with pytest.raises(mr.RemuxError):
        mr.ogg_to_webm(raw)


@pytest.mark.parametrize('damage', ['truncated', 'nan'])
def test_existing_broken_webm_cache_is_missing_until_repaired(tmp_path, damage):
    good = mr.ogg_to_webm(make_ogg_opus(n=50))
    bad = bytearray(good[:-1] if damage == 'truncated' else good)
    if damage == 'nan':
        marker = bad.index(bytes.fromhex('448988')) + 3
        bad[marker:marker + 8] = struct.pack('>d', float('nan'))
    cache = mr.VariantCache(str(tmp_path), 64)
    target = cache.path('previously-cached', 123)
    target.write_bytes(bad)
    assert not cache.has('previously-cached', 123), 'pending conversion must include corrupt legacy cache'
    assert cache.get('previously-cached', 123) is None, 'streaming must fall back instead of serving corrupt cache'
    # Repair is atomic and the same cache instance must discover the new file.
    cache.put('previously-cached', 123, good)
    assert cache.has('previously-cached', 123)
    assert cache.get('previously-cached', 123).read_bytes() == good
    target.write_bytes(bad)
    assert not cache.has('previously-cached', 123), 'a changed file cannot reuse the earlier validation'


def test_cache_reads_reuse_validation_but_detect_same_size_replacement(tmp_path, monkeypatch):
    good = mr.ogg_to_webm(make_ogg_opus(n=50))
    cache = mr.VariantCache(str(tmp_path), 64)
    target = cache.put('repeat-range', 123, good)
    calls = []
    parse = mr.webm_info
    def counted(data):
        calls.append(len(data))
        return parse(data)
    monkeypatch.setattr(mr, 'webm_info', counted)
    for _ in range(4):
        assert cache.get('repeat-range', 123) == target
    assert len(calls) == 1, 'range requests must not parse the whole cache after our own LRU touch'
    before = target.stat()
    bad = bytearray(good)
    marker = bad.index(bytes.fromhex('448988')) + 3
    bad[marker:marker + 8] = struct.pack('>d', float('nan'))
    target.write_bytes(bad)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert cache.get('repeat-range', 123) is None, 'same-size replacement with preserved mtime is still changed'
    assert len(calls) == 2
    assert not cache.has('repeat-range', 123)
    assert len(calls) == 2, 'unchanged invalid bytes must not be reparsed by every pending query'
    cache.put('repeat-range', 123, good)
    assert cache.get('repeat-range', 123) == target
    assert len(calls) == 3


def test_parallel_cache_ranges_validate_one_shared_file_once(tmp_path, monkeypatch):
    import concurrent.futures
    import threading
    cache = mr.VariantCache(str(tmp_path), 64)
    cache.put('shared', 100, mr.ogg_to_webm(make_ogg_opus(n=50)))
    entered, release = threading.Event(), threading.Event()
    calls = []
    parse = mr.webm_info
    def delayed(data):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return parse(data)
    monkeypatch.setattr(mr, 'webm_info', delayed)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        first = pool.submit(cache.get, 'shared', 100)
        assert entered.wait(5)
        rest = [pool.submit(cache.get, 'shared', 100) for _ in range(7)]
        release.set()
        assert all(f.result() is not None for f in [first, *rest])
    assert len(calls) == 1


def test_cache_does_not_bless_replacement_during_validation(tmp_path, monkeypatch):
    cache = mr.VariantCache(str(tmp_path), 64)
    target = cache.put('racing', 100, mr.ogg_to_webm(make_ogg_opus(n=50)))
    parse = mr.webm_info
    def replaced(data):
        replacement = tmp_path / 'replacement'
        replacement.write_bytes(b'not a container')
        replacement.replace(target)
        return parse(data)
    monkeypatch.setattr(mr, 'webm_info', replaced)
    assert cache.get('racing', 100) is None
    assert not cache.has('racing', 100)


@pytest.mark.parametrize('damage', ['short_payload', 'offset_outside_audio', 'missing_time_table',
                                   'wrong_sample_count', 'wrong_media_duration', 'box_budget'])
def test_mp4_sample_index_must_describe_complete_bounded_audio(damage):
    raw = bytearray(make_m4a())
    if damage == 'short_payload':
        at = raw.index(b'mdat') - 4
        raw[at:at+4] = (len(raw) - at - 1).to_bytes(4, 'big')
        raw = raw[:-1]
    elif damage == 'offset_outside_audio':
        at = raw.index(b'stco') + 12
        raw[at:at+4] = (len(raw) + 5).to_bytes(4, 'big')
    elif damage == 'missing_time_table':
        at = raw.index(b'stts')
        raw[at:at+4] = b'free'
    elif damage == 'wrong_sample_count':
        at = raw.index(b'stsz') + 12
        raw[at:at+4] = (0xffffffff).to_bytes(4, 'big')
    elif damage == 'wrong_media_duration':
        at = raw.index(b'mdhd') + 20
        raw[at:at+4] = (500000).to_bytes(4, 'big')
    else:
        raw += struct.pack('>I4s', 8, b'free') * 4097
    with pytest.raises(mr.RemuxError):
        mr.mp4_info(raw)


@pytest.mark.parametrize('variant,codec', [('apple', 'opus'), ('saver', 'aac'), ('indexed', 'flac')])
def test_mp4_cache_reuses_negative_validation_and_recovers_atomically(tmp_path, monkeypatch, variant, codec):
    cache = mr.VariantCache(str(tmp_path), 64, variant)
    from test_music_payload import playable_m4a
    raw = playable_m4a(codec)
    target = cache.put('repair', 100, raw[:-1])
    parse, calls = mr.mp4_info, []
    def counted(data):
        calls.append(1)
        return parse(data)
    monkeypatch.setattr(mr, 'mp4_info', counted)
    for _ in range(5):
        assert cache.get('repair', 100) is None
    assert len(calls) == 1
    replacement = tmp_path / 'replacement'
    replacement.write_bytes(raw)
    replacement.replace(target)
    for _ in range(5):
        assert cache.get('repair', 100) == target
    assert len(calls) == 2


@pytest.mark.parametrize('variant,codec', [('apple', 'flac'), ('saver', 'opus'), ('indexed', 'aac')])
def test_mp4_cache_refuses_wrong_codec_for_variant(tmp_path, variant, codec):
    cache = mr.VariantCache(str(tmp_path), 64, variant)
    cache.put('wrong', 100, make_m4a(codec))
    assert cache.get('wrong', 100) is None


@pytest.mark.parametrize('codec,encoder', [('aac', 'aac'), ('opus', 'libopus')])
def test_mp4_validation_accepts_actual_encoder_output_and_sample_seeks(tmp_path, codec, encoder):
    import av
    import array
    import math
    target = tmp_path / 'encoded.mp4'
    with av.open(str(target), 'w', options={'movflags': '+faststart'}) as dst:
        stream = dst.add_stream(encoder, rate=48000)
        stream.layout = 'mono'
        frame = av.AudioFrame(format='s16', layout='mono', samples=48000 * 5)
        frame.sample_rate = 48000
        frame.pts = 0
        frame.planes[0].update(array.array('h', (int(2000 * math.sin(i * .07)) for i in range(frame.samples))))
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            dst.mux(packet)
    assert mr.mp4_info(target.read_bytes()) == (codec, 5000)
    with target.open('rb') as source:
        assert mr.mp4_info(source) == (codec, 5000)
    with av.open(str(target)) as src:
        audio = src.streams.audio[0]
        for second in (4, 1, 3):
            src.seek(int(second / audio.time_base), stream=audio)
            frame = next(src.decode(audio))
            # Decoder preroll and codec priming can expose a nearby packet first.
            assert float(frame.pts * audio.time_base) == pytest.approx(second, abs=0.05)


def test_background_scan_does_not_evict_every_previous_validation(tmp_path, monkeypatch):
    # Keep the cache deliberately small so a complete catalog exceeds it.
    monkeypatch.setattr(mr, 'MAX_VALIDATED_VARIANTS', 4, raising=False)
    cache = mr.VariantCache(str(tmp_path), 64, 'saver')
    from test_music_payload import playable_m4a
    for i in range(6):
        cache.put(f'song-{i}', 100, playable_m4a())
    parse, calls = mr.mp4_info, []
    def counted(data):
        calls.append(1)
        return parse(data)
    monkeypatch.setattr(mr, 'mp4_info', counted)
    for i in range(6): assert cache.has(f'song-{i}', 100)
    first = len(calls)
    for i in range(6): assert cache.has(f'song-{i}', 100)
    assert len(calls) - first == 2, 'a full scan must preserve its bounded validated working set'
    assert len(cache._verified) == 4
    # Actual playback can still promote a song outside the scan working set.
    assert cache.get('song-5', 100)
    previous = len(calls)
    assert cache.get('song-5', 100)
    assert len(calls) == previous


@pytest.mark.parametrize("codec", ["aac", "opus", "flac"])
@pytest.mark.parametrize('movie_at_end', [False, True])
def test_file_mp4_validation_reads_only_bounded_metadata_not_audio_payload(movie_at_end, codec):
    import io
    raw = make_m4a(codec, sample=b'x' * 1_000_000)
    if movie_at_end:
        raw = bytearray(raw)
        moov_at, mdat_at = raw.index(b'moov') - 4, raw.index(b'mdat') - 4
        offset_at = raw.index(b'stco') + 12
        raw[offset_at:offset_at+4] = (moov_at + 8).to_bytes(4, 'big')
        raw = bytes(raw[:moov_at] + raw[mdat_at:] + raw[moov_at:mdat_at])
    payload_start = raw.index(b'mdat') + 4
    payload_end = payload_start + 1_000_000
    class MetadataOnly(io.BytesIO):
        total = 0
        def read(self, size=-1):
            assert size >= 0, 'validation must never request an unbounded read'
            assert self.tell() + size <= payload_start or self.tell() >= payload_end, 'validation must not read audio payloads'
            result = super().read(size)
            self.total += len(result)
            return result
    source = MetadataOnly(raw)
    assert mr.mp4_info(source) == (codec, 5000)
    assert source.total < 4096


def test_mp4_file_validation_rejects_oversized_metadata_before_reading_it():
    import io
    size = 17 * 1024 * 1024
    raw = struct.pack('>I4s8sI4s', 16, b'ftyp', b'isom0000', size + 8, b'moov') + bytes(size) + struct.pack('>I4s', 9, b'mdat') + b'x'
    class BudgetFile(io.BytesIO):
        read_bytes = 0
        def read(self, size=-1):
            assert 0 <= size <= 16, 'oversized metadata must be rejected before allocation/read'
            data = super().read(size)
            self.read_bytes += len(data)
            return data
    source = BudgetFile(raw)
    with pytest.raises(mr.RemuxError, match='上限'):
        mr.mp4_info(source)
    assert source.read_bytes <= 32


def minimal_webm(cluster, *, extra=b'', duration_ms=20):
    track = mr._Track('opus', [opus_head(), b'OpusTags' + bytes(8)])
    return mr._ebml_header() + mr._el(0x18538067, mr._info(duration_ms) + mr._tracks(track) + cluster + extra)


@pytest.mark.parametrize('damage', ['short_block', 'empty_frame', 'wrong_track', 'empty_group',
                                   'block_outside_cluster', 'unknown_block_size', 'bad_lacing', 'nested_tracks'])
def test_webm_structure_cannot_masquerade_as_playable_audio(damage):
    block = mr._el(0xA3, b'\x81\0\0\x80\xf8\0')
    extra = b''
    if damage == 'short_block':
        block = mr._el(0xA3, b'\x81')
    elif damage == 'empty_frame':
        block = mr._el(0xA3, b'\x81\0\0\x80')
    elif damage == 'wrong_track':
        block = mr._el(0xA3, b'\x82\0\0\x80\xf8\0')
    elif damage == 'empty_group':
        block = mr._el(0xA0, mr._uint(0x75A2, 1))
    elif damage == 'block_outside_cluster':
        extra, block = block, b''
    elif damage == 'unknown_block_size':
        block = b'\xa3\xff\x81\0\0\x80\xf8\0'
    elif damage == 'bad_lacing':
        block = mr._el(0xA3, b'\x81\0\0\x82\x01\xff')
    elif damage == 'nested_tracks':
        extra = b''
        for _ in range(1100):
            extra = mr._el(0x1654AE6B, extra)
    raw = minimal_webm(mr._el(0x1F43B675, mr._uint(0xE7, 0) + block), extra=extra)
    with pytest.raises(mr.RemuxError):
        mr.webm_info(raw)


def test_malformed_webm_cache_recovers_instead_of_staying_a_successful_hit(tmp_path):
    cache = mr.VariantCache(str(tmp_path), 64)
    bad = minimal_webm(mr._el(0x1F43B675, mr._uint(0xE7,0) + mr._el(0xA3,b'\x81')))
    cache.put('bad-block', 100, bad)
    assert cache.get('bad-block',100) is None
    assert not cache.has('bad-block',100)
    good = mr.ogg_to_webm(make_ogg_opus(n=250))
    cache.put('bad-block',100,good)
    assert cache.get('bad-block',100).read_bytes() == good


@pytest.mark.parametrize(('flags','lace'), [(0x82,b'\x01\x02'+b'aa'*2), (0x84,b'\x01'+b'aa'*2),
                                            (0x86,b'\x02\x82\xbf'+b'aa'*3)])
def test_webm_valid_lacing_and_unknown_segment_size_remain_supported(flags, lace):
    duration_ms = (lace[0] + 1) * 20 - 6.5
    raw = minimal_webm(mr._el(0x1F43B675, mr._uint(0xE7,0) + mr._el(0xA3,b'\x81\0\0'+bytes([flags])+lace)), duration_ms=duration_ms)
    raw = raw.replace(b'\x9c\x81\0',b'\x9c\x81\x01')
    assert mr.webm_info(raw) == ('A_OPUS',duration_ms)
    at = raw.index(bytes.fromhex('18538067')) + 4
    _, width = _vint(raw,at,False)
    unknown = raw[:at] + b'\xff' + raw[at+width:]
    assert mr.webm_info(unknown) == ('A_OPUS',duration_ms)


def test_webm_element_budget_rejects_a_small_file_with_excessive_empty_elements():
    raw = minimal_webm(mr._el(0x1F43B675, mr._uint(0xE7,0)+mr._block(0,b'\xf8\0')),
                       extra=b'\xec\x80'*1_000_001)
    with pytest.raises(mr.RemuxError,match='区块过多'):
        mr.webm_info(raw)


@pytest.mark.parametrize('name', ['sine-opus.opus','sine-vorbis.ogg'])
def test_real_ffmpeg_webm_survives_structural_validation_and_decode(tmp_path, name):
    import subprocess
    import shutil
    import av
    ffmpeg = shutil.which('ffmpeg') or '/opt/homebrew/bin/ffmpeg'
    target = tmp_path / 'draft.webm'
    subprocess.run([ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-i',str(FIX/name),'-c:a','copy',str(target)],check=True)
    codec,duration = mr.webm_info(target.read_bytes())
    assert codec in ('A_OPUS','A_VORBIS') and duration > 0
    with av.open(str(target)) as source:
        assert sum(frame.samples for frame in source.decode(audio=0)) > 0


def test_cache_open_retains_valid_audio_when_lru_touch_is_not_permitted(tmp_path, monkeypatch):
    cache = mr.VariantCache(str(tmp_path),64)
    raw = mr.ogg_to_webm(make_ogg_opus(n=50))
    cache.put('readable',100,raw)
    def denied(*args, **kwargs):
        raise PermissionError('draft read-only metadata')
    monkeypatch.setattr(mr.os,'utime',denied)
    with cache.open('readable',100) as source:
        assert source.read() == raw


def test_cache_recency_preserves_content_version_and_scan_does_not_promote(tmp_path):
    cache = mr.VariantCache(str(tmp_path),64)
    raw = mr.ogg_to_webm(make_ogg_opus(n=50))
    cache.limit = len(raw)*3
    hot = cache.put('hot',100,raw)
    cold = cache.put('cold',100,raw)
    unused = cache.put('unused',100,raw)
    for index, path in enumerate((hot,cold,unused)):
        os.utime(path,ns=(1000000000000+index,1000000000000+index))
    original = hot.stat()
    with cache.open('hot',100) as source:
        assert source.read() == raw
    assert hot.stat().st_mtime_ns == original.st_mtime_ns
    assert hot.stat().st_ctime_ns == original.st_ctime_ns
    assert cache.has('cold',100) and cache.has('unused',100)
    cache.put('new',100,raw)
    assert hot.exists(), 'actual playback stays recent without rewriting content metadata'
    assert not cold.exists() and not unused.exists(), 'background validation is not listening activity'


def test_cache_recent_access_memory_has_a_fixed_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(mr,'MAX_VALIDATED_VARIANTS',2)
    cache = mr.VariantCache(str(tmp_path),64)
    raw = mr.ogg_to_webm(make_ogg_opus(n=50))
    for index in range(5):
        cache.put(str(index),100,raw)
        with cache.open(str(index),100):
            pass
    assert len(cache._used) == 2


@pytest.mark.parametrize("codec,atom", [("opus", b"dOps"), ("flac", b"dfLa")])
@pytest.mark.parametrize("damage", ["missing", "zeroed", "version", "channels"])
def test_mp4_rejects_invalid_decoder_initialization(codec, atom, damage):
    raw = bytearray(make_m4a(codec))
    at = raw.index(atom)
    size = int.from_bytes(raw[at-4:at], "big")
    if damage == "missing":
        raw[at:at+4] = b"free"
    elif damage == "zeroed":
        raw[at+4:at+size-4] = bytes(size-8)
    elif damage == "version":
        raw[at+4] = 1
    else:
        entry = raw.index(b"Opus" if codec == "opus" else b"fLaC") + 4
        raw[entry+16:entry+18] = (7).to_bytes(2, "big")
    with pytest.raises(mr.RemuxError, match="配置"):
        mr.mp4_info(raw)


@pytest.mark.parametrize("sample_format", ["s16", "s32"])
@pytest.mark.parametrize("codec,encoder,rate,layout", [
    ("opus", "libopus", 48000, "mono"), ("opus", "libopus", 48000, "stereo"),
    ("opus", "libopus", 48000, "5.1"), ("flac", "flac", 44100, "mono"),
    ("flac", "flac", 96000, "stereo"), ("flac", "flac", 192000, "5.1"),
])
def test_mp4_decoder_config_accepts_real_channel_and_rate_variants(tmp_path, codec, encoder, rate, layout, sample_format):
    import av
    target = tmp_path / "draft.mp4"
    with av.open(str(target), "w", options={"movflags": "+faststart", "strict": "-2"}) as dst:
        stream = dst.add_stream(encoder, rate=rate)
        stream.layout = layout
        frame = av.AudioFrame(format=sample_format, layout=layout, samples=rate)
        frame.sample_rate, frame.pts = rate, 0
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in [*stream.encode(frame), *stream.encode(None)]: dst.mux(packet)
    assert mr.mp4_info(target.read_bytes()) == (codec, 1000)
    with target.open("rb") as source: assert mr.mp4_info(source) == (codec, 1000)
    with av.open(str(target)) as source:
        assert sum(frame.samples for frame in source.decode(audio=0)) >= rate


@pytest.mark.parametrize('duration_ms', [100, 30000])
def test_webm_duration_must_cover_the_actual_audio_block_timeline(duration_ms, tmp_path):
    raw = bytearray(mr.ogg_to_webm(make_ogg_opus(n=150)))
    at = raw.index(bytes.fromhex('448988')) + 3
    raw[at:at+8] = struct.pack('>d', duration_ms)
    with pytest.raises(mr.RemuxError, match='时间轴'):
        mr.webm_info(raw)
    cache = mr.VariantCache(str(tmp_path),64)
    cache.put('timeline',100,raw)
    assert cache.get('timeline',100) is None


@pytest.mark.parametrize('timestamp_last',[False,True])
def test_webm_timeline_uses_cluster_offsets_even_with_late_timestamps(timestamp_last):
    block=mr._block(-100,b'\xf8\0')
    time=mr._uint(0xE7,5000)
    cluster=mr._el(0x1F43B675,(block+time) if timestamp_last else (time+block))
    earlier=mr._el(0x1F43B675,mr._uint(0xE7,0)+mr._block(0,b'\xf8\0'))
    raw=minimal_webm(cluster+earlier,duration_ms=4913.5)
    assert mr.webm_info(raw)==('A_OPUS',4913.5)


@pytest.mark.parametrize('rate',[8000,96000])
def test_vorbis_timeline_respects_codec_block_size_at_other_sample_rates(tmp_path,rate):
    import subprocess,shutil,io,av
    ffmpeg=shutil.which('ffmpeg') or '/opt/homebrew/bin/ffmpeg'
    source=tmp_path/'draft.ogg';target=tmp_path/'draft.webm'
    subprocess.run([ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-f','lavfi','-i',
                    f'sine=frequency=440:duration=1.2:sample_rate={rate}','-ac','2','-c:a','vorbis','-strict','-2',str(source)],check=True)
    subprocess.run([ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-i',str(source),'-c:a','copy',str(target)],check=True)
    for raw in (mr.ogg_to_webm(source.read_bytes()),target.read_bytes()):
        codec,duration=mr.webm_info(raw)
        with av.open(io.BytesIO(raw)) as decoded:
            audible_ms=sum(frame.samples for frame in decoded.decode(audio=0))*1000/rate
        assert codec=='A_VORBIS' and audible_ms>0
        assert duration==pytest.approx(audible_ms,abs=200)


def _mp4_box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _mp4_fullbox(kind: bytes, version: int, flags: int, body: bytes) -> bytes:
    hdr = bytes([version]) + flags.to_bytes(3, "big")
    return _mp4_box(kind, hdr + body)


def make_dash_fmp4(
    *,
    version: int = 0,
    dur: int = 10_142_758,
    elst_media_time: int = 1600,
    with_mvex: bool = True,
    stts_count: int = 0,
    include_elst: bool = True,
    mdat_before_moov: bool = False,
) -> bytes:
    fmt = ">IIII" if version == 0 else ">QQIQ"
    mvhd_body = struct.pack(fmt, 0, 0, 44100, dur) + bytes(80)
    tkhd_body = struct.pack(">IIIII" if version == 0 else ">QQIIQ", 0, 0, 1, 0, dur) + bytes(60)
    mdhd_body = struct.pack(fmt, 0, 0, 44100, dur) + struct.pack(">HH", 0x55C4, 0)
    stts_body = struct.pack(">I", stts_count) + (struct.pack(">II", 10, 1024) * stts_count)
    stbl = _mp4_box(b"stbl", _mp4_fullbox(b"stsd", 0, 0, struct.pack(">I", 0)) + _mp4_fullbox(b"stts", 0, 0, stts_body))
    minf = _mp4_box(b"minf", _mp4_box(b"dinf", b"") + stbl)
    mdia = _mp4_box(b"mdia", _mp4_fullbox(b"mdhd", version, 0, mdhd_body) + minf)
    trak_parts = [_mp4_fullbox(b"tkhd", version, 1, tkhd_body)]
    if include_elst:
        efmt = ">IiHH" if version == 0 else ">QqHH"
        elst_body = struct.pack(">I", 1) + struct.pack(efmt, dur, elst_media_time, 1, 0)
        trak_parts.append(_mp4_box(b"edts", _mp4_fullbox(b"elst", version, 0, elst_body)))
    trak_parts.append(mdia)
    trak = _mp4_box(b"trak", b"".join(trak_parts))
    moov_parts = [_mp4_fullbox(b"mvhd", version, 0, mvhd_body)]
    if with_mvex:
        moov_parts.append(_mp4_box(b"mvex", _mp4_fullbox(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, 0, 0, 0))))
    moov_parts.append(trak)
    ftyp = _mp4_box(b"ftyp", b"dash\x00\x00\x00\x00iso6mp41")
    moov = _mp4_box(b"moov", b"".join(moov_parts))
    sidx = _mp4_fullbox(b"sidx", 0, 0, struct.pack(">IIIIHH", 1, 44100, 0, 0, 0, 0))
    mdat = _mp4_box(b"mdat", b"\xde\xad\xbe\xef" * 16)
    return (ftyp + mdat + moov) if mdat_before_moov else (ftyp + moov + sidx + mdat)


@pytest.mark.parametrize("version", [0, 1])
def test_fmp4_zero_duration_ranges_patches_v0_and_v1_in_place(version):
    raw = make_dash_fmp4(version=version, dur=10_142_758)
    spans = mr.fmp4_zero_duration_ranges(raw)
    width = 4 if version == 0 else 8
    assert len(spans) == 4
    assert all(w == width for _, w in spans)

    # Chunk-split boundary test (including 3-byte chunks cutting right across duration fields)
    patched = bytearray()
    for off in range(0, len(raw), 3):
        patched.extend(mr.apply_zero_ranges(raw[off:off + 3], off, spans))
    assert len(patched) == len(raw)
    assert mr.fmp4_zero_duration_ranges(bytes(patched)) == ()
    for off, w in spans:
        assert bytes(patched[off:off + w]) == b"\x00" * w
    # Trailing sidx + mdat must stay byte-identical
    sidx_pos = raw.index(b"sidx") - 4
    assert bytes(patched[sidx_pos:]) == raw[sidx_pos:]


def test_fmp4_zero_duration_ranges_skips_non_fragmented_compliant_and_empty_elst():
    assert mr.fmp4_zero_duration_ranges(make_dash_fmp4(with_mvex=False)) == ()
    assert mr.fmp4_zero_duration_ranges(make_dash_fmp4(stts_count=1)) == ()
    assert mr.fmp4_zero_duration_ranges(make_dash_fmp4(dur=0)) == ()
    assert mr.fmp4_zero_duration_ranges(b"ID3" + b"\x00" * 128) == ()

    empty_edit = make_dash_fmp4(elst_media_time=-1)
    spans = mr.fmp4_zero_duration_ranges(empty_edit)
    assert len(spans) == 3  # mvhd, tkhd, mdhd only; empty edit duration preserved


def test_fmp4_header_status_states():
    raw = make_dash_fmp4()
    moov_end = raw.index(b"sidx") - 4
    assert mr.fmp4_header_status(raw[:2]) is None
    assert mr.fmp4_header_status(raw[:moov_end - 1]) is None
    assert mr.fmp4_header_status(raw[:moov_end]) == moov_end
    assert mr.fmp4_header_status(raw) == moov_end
    assert mr.fmp4_header_status(b"ID3" + b"\x00" * 32) == 0
    assert mr.fmp4_header_status(make_dash_fmp4(mdat_before_moov=True)) == 0
