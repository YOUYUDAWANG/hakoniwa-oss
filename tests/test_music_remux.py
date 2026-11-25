"""Ogg → WebM 换封装（2026-11-16）。

需求说明：「很多歌的进度条是错的」「这个歌应该有五分多钟 还有有的几分钟的歌时长写了两小时」。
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
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.10 Safari/537.36", False),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.10 Safari/537.36 Edg/203.0.113.10", False),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:145.0) Gecko/20100101 Firefox/145.0", False),
    ("", False),
])
def test_needs_webm_only_for_safari_engine(ua, webkit_only):
    assert mr.needs_webm(ua) is webkit_only


def test_cache_put_get_and_names(tmp_path):
    raw = mr.ogg_to_webm(make_ogg_opus(n=50))
    cache = mr.WebmCache(str(tmp_path), 64)
    assert cache.get("song1", 123) is None and not cache.has("song1", 123)
    f = cache.put("song1", 123, raw)
    assert f.name == "song1-123.webm" and f.read_bytes() == raw and cache.has("song1", 123) and cache.get("song1", 123) == f
    assert cache.get("song1", 124) is None                                  # 文件换了（大小变了）就是新的一份
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]   # 临时文件改名后不留
    with pytest.raises(mr.RemuxError):
        cache.path("../etc", 1)


def test_cache_prunes_oldest_over_limit(tmp_path):
    cache = mr.WebmCache(str(tmp_path), 64)
    cache.limit = 3000                                                      # 测试里把上限压小
    paths = []
    for k in range(4):
        paths.append(cache.put(f"s{k}", 1, b"x" * 1000))
        os.utime(paths[-1], (1000 + k, 1000 + k))
    left = sorted(p.name for p in tmp_path.iterdir())
    assert "s3-1.webm" in left and "s0-1.webm" not in left                  # 最久没用的先删，刚写的留着


def test_ogg_files_ordered_by_plays(tmp_path):
    """workstation_3 换的顺序：只挑 Ogg 的歌、跳过曲库里已经丢了的，播放次数多的先换；带上曲库记的时长（交回来时核对用）。"""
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
    got = music.ogg_files(str(db))
    assert [(f["id"], f["size"], f["title"]) for f in got] == [("b", 200, "常放"), ("a", 100, "少放"), ("e", 500, "Vorbis")]
    assert got[0]["duration"] == pytest.approx(303.25)
    assert music.ogg_files("") == [] and music.ogg_files(str(tmp_path / "nope.db")) == []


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
