"""音乐转换的封装、验收和缓存。Ogg 换 WebM 给 Safari，MP4 给原生音栖。

为什么要换（2026-11-16 实测）：Safari 内核（Mac 的箱庭 App 用的 WKWebView、Safari、iPhone 上的所有浏览器）放 Ogg 文件时
不去读文件结尾的时间戳，只按开头一小段的码率估时长，估出来忽长忽短：303 秒的歌报 266 秒，到 262 秒就当放完了，最后 40 秒听不到；
193 秒的歌报 264 秒，放完以后进度条接着走、放的是静音，不会自动切歌；开头安静的歌能估成几个小时。
同一个文件换成 WebM 以后时长、拖进度、放到结尾都对。Chrome 放 Ogg 本来就对，不用换。

只换封装，音频数据一个字节不动（不重新编码）。读不懂的文件抛 RemuxError。
整个文件一次换好（带 Cues 索引），存进 OCI 上的缓存，之后按字节范围给（随便拖）。缓存里没有的照旧给 115 直链。
换是在 Mac mini 上做的（deploy/mac/music-webm-sync.py 每 5 分钟问箱庭要还没换的歌，下载、换好再交回来）：
OCI 下 115 常常很慢（2026-11-16 实测每秒几 KB 到几百 KB，常常 60 秒一个字节都不来），Mac mini 直连每秒 3～11MB。
FLAC 在 WebKit 中跳转也会错位（2026-12-03）。服务端按需用 PyAV 给原始帧加 MP4 时间索引。
Ogg 转换只用标准库，Mac mini 上和推送脚本放在一起直接 import。
"""
from __future__ import annotations

import io
import array
import math
import mmap
import os
import re
import struct
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from functools import lru_cache
from typing import BinaryIO

OPUS_RATE = 48000
CLUSTER_MS = 5000          # 一个 Cluster 放 5 秒，和 ffmpeg 一样；拖进度时按 Cues 找到最近的那一段
OPUS_SEEK_PREROLL_NS = 80_000_000   # Matroska 的 Opus 约定：跳到某处前先解 80ms
MAX_HEAD_BYTES = 1 << 20   # 读了 1MB 还没找到音频流就不是我们要的文件


# 115 直链和 UA 绑定：箱庭要链接、Mac mini 下载都用这一个（Safari 内核的 UA，和真放的时候一类）
FETCH_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
MAX_VARIANT_BYTES = 500 * 1024 * 1024
OGG_SUFFIXES = ("ogg", "opus", "oga")
MAX_CONVERSION_EXCLUDES = 5000
INTEGRITY_RECEIPT_SUFFIX = ".verified.json"
SAVER_THRESHOLD_KBPS = 200
VARIANT_MEDIA_TYPES = {"webm": "audio/webm", "apple": "audio/mp4", "saver": "audio/mp4"}


class RemuxError(ValueError):
    pass


# Safari 内核：带 AppleWebKit 但不是 Chrome 系（Chrome、Edge、Opera 的 UA 里也有 AppleWebKit，后面跟着 Chrome/）。
# iPhone 上的 Chrome（CriOS）、Firefox（FxiOS）用的也是 Safari 内核，UA 里没有 Chrome/，会被算进来，这是对的。
_BLINK = re.compile(r"\b(?:Chrome|Chromium|HeadlessChrome)/")


def is_webkit(user_agent: str) -> bool:
    ua = user_agent or ""
    return "AppleWebKit/" in ua and not _BLINK.search(ua)


def is_ogg(suffix: str | None) -> bool:
    return (suffix or "").lower().lstrip(".") in OGG_SUFFIXES


# ---------------------------------------------------------------------------
# Ogg 拆包（可以一段一段喂）
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _ogg_crc_table() -> tuple[int, ...]:
    table = []
    for i in range(256):
        x = i << 24
        for _ in range(8):
            x = ((x << 1) ^ (0x04C11DB7 if x & 0x80000000 else 0)) & 0xFFFFFFFF
        table.append(x)
    return tuple(table)


def ogg_valid_checksum(page: bytes) -> bool:
    if len(page) < 27:
        return False
    expected = struct.unpack_from("<I", page, 22)[0]
    crc = 0
    table = _ogg_crc_table()
    for i, byte in enumerate(page):
        crc = ((crc << 8) ^ table[((crc >> 24) ^ (byte if not 22 <= i < 26 else 0)) & 0xFF]) & 0xFFFFFFFF
    return crc == expected


class OggPackets:
    """取文件里第一条 Opus 或 Vorbis 流的包。feed 喂进一段字节，交出这次凑齐的包（头包也在里面，按顺序）。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.serial: int | None = None
        self.codec = ""
        self.partial = bytearray()
        self.granule = -1          # 目前见到的最后一个有效 granule
        self.ended = False
        self.sequence: int | None = None
        self.skipped = 0

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        buf, out, i, n = self.buf, [], 0, len(self.buf)
        while i + 27 <= n:
            if buf[i:i + 4] != b"OggS":
                raise RemuxError("不是 Ogg 文件，或者中间有坏页")
            nseg = buf[i + 26]
            p = i + 27 + nseg
            if p > n:
                break
            lace = buf[i + 27:p]
            body_len = sum(lace)
            if p + body_len > n:
                break                                   # 这一页还没收全，等下一段
            if buf[i + 4] != 0 or not ogg_valid_checksum(buf[i:p + body_len]):
                raise RemuxError("Ogg 页版本或校验和错误")
            htype = buf[i + 5]
            granule = struct.unpack_from("<q", buf, i + 6)[0]
            page_serial = struct.unpack_from("<I", buf, i + 14)[0]
            if self.serial is None and htype & 0x02:    # 一条流的第一页：看是不是我们认识的音频
                first = bytes(buf[p:p + (lace[0] if nseg else 0)])
                if first.startswith(b"OpusHead"):
                    self.serial, self.codec = page_serial, "opus"
                elif first.startswith(b"\x01vorbis"):
                    self.serial, self.codec = page_serial, "vorbis"
            if self.serial is not None and page_serial == self.serial:
                if self.ended:
                    raise RemuxError("串接的 Ogg（一个文件里接了好几条流）不处理")
                sequence = struct.unpack_from("<I", buf, i + 18)[0]
                expected = 0 if self.sequence is None else (self.sequence + 1) & 0xFFFFFFFF
                if sequence != expected or (self.sequence is not None and htype & 0x02):
                    raise RemuxError("Ogg 页不连续，文件可能缺了一段")
                self.sequence = sequence
                if nseg and bool(htype & 0x01) != bool(self.partial):
                    raise RemuxError("Ogg 跨页音频包不完整")
                q = p
                for seg in lace:
                    self.partial += buf[q:q + seg]
                    q += seg
                    if seg < 255:
                        out.append(bytes(self.partial))
                        self.partial.clear()
                if granule >= 0:
                    self.granule = granule
                if htype & 0x04:
                    self.ended = True
            elif self.serial is not None and htype & 0x02 and self.ended:
                raise RemuxError("串接的 Ogg（一个文件里接了好几条流）不处理")
            elif self.serial is None:
                self.skipped += p + body_len - i
                if self.skipped > MAX_HEAD_BYTES:
                    raise RemuxError("文件里没有 Opus 或 Vorbis 音频")
            i = p + body_len
        del buf[:i]
        return out


def _ogg_stream(data: bytes) -> tuple[str, list[bytes], int]:
    """整个文件拆开：返回（编码、全部包（头包在前）、最后一个有效的 granule）。"""
    ogg = OggPackets()
    packets = ogg.feed(data)
    if ogg.serial is None:
        raise RemuxError("文件里没有 Opus 或 Vorbis 音频")
    if ogg.buf or ogg.partial or not ogg.ended or ogg.granule < 0:
        raise RemuxError("Ogg 文件没有完整结束，不能缓存为整首歌曲")
    return ogg.codec, packets, ogg.granule


def ogg_codec(head: bytes) -> str:
    """判别 Ogg 头里的 Opus / Vorbis，后缀 ogg、oga 本身不能区分编码。"""
    ogg = OggPackets()
    ogg.feed(head)
    if ogg.serial is None:
        raise RemuxError("文件里没有 Opus 或 Vorbis 音频")
    return ogg.codec


def opus_samples(packet: bytes) -> int:
    """一个 Opus 包解出来的采样数（48kHz），按 RFC 6716 第 3.1 节的 TOC 字节算。"""
    if not packet:
        return 0
    toc = packet[0]
    cfg = toc >> 3
    if cfg < 12:
        frame = (480, 960, 1920, 2880)[cfg & 3]      # SILK：10/20/40/60ms
    elif cfg < 16:
        frame = (480, 960)[cfg & 1]                  # Hybrid：10/20ms
    else:
        frame = (120, 240, 480, 960)[cfg & 3]        # CELT：2.5/5/10/20ms
    code = toc & 3
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        if len(packet) < 2:
            raise RemuxError("Opus 包不完整")
        count = packet[1] & 0x3F
    return frame * count


class _RevBits:
    """把一段字节倒过来按位读（Vorbis 的 setup 头只需要读最后的 mode 表，从尾巴往前读最省事；做法同 ffmpeg 的 vorbis_parser）。"""

    def __init__(self, data: bytes):
        self.data = data[::-1]
        self.pos = 0
        self.total = len(data) * 8

    def left(self) -> int:
        return self.total - self.pos

    def read(self, k: int) -> int:
        v = 0
        for _ in range(k):
            byte = self.data[self.pos >> 3]
            v = (v << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v


def _vorbis_modes(setup: bytes) -> list[int]:
    """setup 头最后的 mode 表：每个 mode 用短块（0）还是长块（1）。"""
    if not setup.startswith(b"\x05vorbis"):
        raise RemuxError("Vorbis setup 头不对")
    g = _RevBits(setup)
    framing = 0
    while g.left() > 97:
        if g.read(1):
            framing = g.pos
            break
    if not framing:
        raise RemuxError("Vorbis setup 头里找不到结尾标记")
    mode_count = last = 0
    while g.left() >= 97:
        if g.read(8) > 63 or g.read(16) or g.read(16):
            break
        g.read(1)
        mode_count += 1
        if mode_count > 64:
            break
        keep = g.pos
        if g.read(6) + 1 == mode_count:
            last = mode_count
        g.pos = keep
    if not last:
        raise RemuxError("Vorbis setup 头里读不出 mode 表")
    g = _RevBits(setup)
    g.pos = framing
    flags = [0] * last
    for k in range(last - 1, -1, -1):
        g.read(40)
        flags[k] = g.read(1)
    return flags


def _xiph_lace(parts: list[bytes]) -> bytes:
    head = bytearray([len(parts) - 1])
    for p in parts[:-1]:
        size = len(p)
        while size >= 255:
            head.append(255)
            size -= 255
        head.append(size)
    return bytes(head) + b"".join(parts)


class _Track:
    """一条音轨在 WebM 里怎么写：编码名、头部数据、采样率、声道、每个包占多少采样、结尾按 granule 算在哪。"""

    def __init__(self, codec: str, headers: list[bytes]):
        self.codec = codec
        self.lead = -1                                   # 第一个音频包的采样数（Vorbis 用）
        if codec == "opus":
            head = headers[0]
            if len(head) < 19:
                raise RemuxError("OpusHead 太短")
            self.codec_id, self.private, self.rate, self.channels = "A_OPUS", head, OPUS_RATE, head[9]
            self.pre_skip = struct.unpack_from("<H", head, 10)[0]
            self.delay_ns = round(self.pre_skip * 1_000_000_000 / OPUS_RATE)
            return
        ident, setup = headers[0], headers[2]
        if len(ident) < 30 or not ident.startswith(b"\x01vorbis"):
            raise RemuxError("Vorbis 标识头不对")
        self.channels = ident[11]
        self.rate = struct.unpack_from("<I", ident, 12)[0]
        if not self.rate or not self.channels:
            raise RemuxError("Vorbis 标识头里采样率或声道数是 0")
        bs = (1 << (ident[28] & 0x0F), 1 << (ident[28] >> 4))
        flags = _vorbis_modes(setup)
        self.sizes = [bs[f] for f in flags]
        self.mode_bits = (len(flags) - 1).bit_length()
        self.prev = self.sizes[0]                       # 第一包的「上一包」按 mode 0 算（同 ffmpeg）
        self.pre_skip, self.delay_ns = 0, 0
        # 标签头换成空的（原文件的标签可能带整张封面，放进 CodecPrivate 没用还占地方）；ffmpeg 也是这么做的
        vendor = b"hakoniwa"
        comment = b"\x03vorbis" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0) + b"\x01"
        self.codec_id, self.private = "A_VORBIS", _xiph_lace([ident, comment, setup])

    @staticmethod
    def header_count(codec: str) -> int:
        return 2 if codec == "opus" else 3

    def samples(self, pkt: bytes) -> int | None:
        """这个包占多少采样；None 表示这个包不写（空包、混进来的头包）。Vorbis 的包时长 = (上一包块长 + 这一包块长) / 4。"""
        if not pkt:
            return None
        if self.codec == "opus":
            n = opus_samples(pkt)
        else:
            if pkt[0] & 1:
                return None
            mode = (pkt[0] >> 1) & ((1 << self.mode_bits) - 1) if self.mode_bits else 0
            if mode >= len(self.sizes):
                raise RemuxError("Vorbis 包的 mode 超出范围")
            cur = self.sizes[mode]
            n = (self.prev + cur) >> 2
            self.prev = cur
        if self.lead < 0:
            self.lead = n
        return n

    def end(self, last_granule: int, total: int) -> int:
        """音频在块时间轴上的结尾（采样）。Opus 的 granule 本来就含 pre-skip；Vorbis 第一包不出声，granule 的 0 点在块时间轴上是第一包的时长。"""
        base = 0 if self.codec == "opus" else max(self.lead, 0)
        g = base + last_granule
        return g if 0 < last_granule and g <= total else total

    def duration_ms(self, end: int) -> float:
        start = self.pre_skip if self.codec == "opus" else max(self.lead, 0)
        return max(0, end - start) * 1000 / self.rate


# ---------------------------------------------------------------------------
# EBML / WebM 写出
# ---------------------------------------------------------------------------

def _size(n: int) -> bytes:
    for width in range(1, 9):
        if n < (1 << (7 * width)) - 1:
            return (n | (1 << (7 * width))).to_bytes(width, "big")
    raise RemuxError("元素太大")


def _el(eid: int, payload: bytes) -> bytes:
    return eid.to_bytes((eid.bit_length() + 7) // 8, "big") + _size(len(payload)) + payload


def _uint(eid: int, v: int, width: int = 0) -> bytes:
    w = width or max(1, (v.bit_length() + 7) // 8)
    return _el(eid, v.to_bytes(w, "big"))


def _sint(eid: int, v: int) -> bytes:
    w = 1
    while not -(1 << (8 * w - 1)) <= v < (1 << (8 * w - 1)):
        w += 1
    return _el(eid, v.to_bytes(w, "big", signed=True))


def _float(eid: int, v: float) -> bytes:
    return _el(eid, struct.pack(">d", v))


def _ebml_header() -> bytes:
    return _el(0x1A45DFA3, b"".join((
        _uint(0x4286, 1), _uint(0x42F7, 1), _uint(0x42F2, 4), _uint(0x42F3, 8),
        _el(0x4282, b"webm"), _uint(0x4287, 4), _uint(0x4285, 2))))


def _info(duration_ms: float) -> bytes:
    return _el(0x1549A966, b"".join((
        _uint(0x2AD7B1, 1_000_000), _float(0x4489, float(duration_ms)),
        _el(0x4D80, b"hakoniwa"), _el(0x5741, b"hakoniwa"))))


def _tracks(t: _Track) -> bytes:
    track = [_uint(0xD7, 1), _uint(0x73C5, 1), _uint(0x83, 2), _uint(0x9C, 0), _el(0x86, t.codec_id.encode()), _el(0x63A2, t.private)]
    if t.codec == "opus":
        track += [_uint(0x56AA, t.delay_ns), _uint(0x56BB, OPUS_SEEK_PREROLL_NS)]
    track.append(_el(0xE1, _float(0xB5, float(t.rate)) + _uint(0x9F, t.channels)))
    return _el(0x1654AE6B, _el(0xAE, b"".join(track)))


def _block(rel_ms: int, pkt: bytes, pad_ns: int = 0) -> bytes:
    rel = rel_ms.to_bytes(2, "big", signed=True)
    if pad_ns > 0:     # 最后一包解出来比实际多的那点用 DiscardPadding 裁掉，只能写在 BlockGroup 里
        return _el(0xA0, _el(0xA1, b"\x81" + rel + b"\x00" + pkt) + _sint(0x75A2, pad_ns))
    return _el(0xA3, b"\x81" + rel + b"\x80" + pkt)


class _Clusters:
    """按时间切 Cluster。块时间戳 = 这一包之前累计的采样数折成毫秒（含 Opus 的 pre-skip，播放器会减掉 CodecDelay）。"""

    def __init__(self, rate: int, span_ms: int):
        self.rate, self.span = rate, span_ms
        self.cum = 0
        self.start = 0
        self.blocks: list[bytes] = []
        self.done: list[tuple[int, bytes]] = []          # (起点毫秒, 整个 Cluster 元素)

    def add(self, pkt: bytes, samples: int, pad_samples: int = 0) -> None:
        ts = round(self.cum * 1000 / self.rate)
        self.cum += samples
        if self.blocks and ts - self.start >= self.span:
            self.flush()
        if not self.blocks:
            self.start = ts
        pad_ns = round(pad_samples * 1_000_000_000 / self.rate) if pad_samples > 0 else 0
        self.blocks.append(_block(ts - self.start, pkt, pad_ns))

    def flush(self) -> None:
        if self.blocks:
            self.done.append((self.start, _el(0x1F43B675, _uint(0xE7, self.start) + b"".join(self.blocks))))
            self.blocks = []


def ogg_to_webm(data: bytes) -> bytes:
    """Ogg Opus / Ogg Vorbis → WebM，音频包原样搬过去，带 SeekHead 和 Cues。读不懂抛 RemuxError。"""
    codec, packets, last_granule = _ogg_stream(data)
    need = _Track.header_count(codec)
    if len(packets) <= need:
        raise RemuxError("文件里没有音频包")
    t = _Track(codec, packets[:need])
    audio: list[tuple[bytes, int]] = []
    for p in packets[need:]:
        n = t.samples(p)
        if n is not None:
            audio.append((p, n))
    if not audio:
        raise RemuxError("文件里没有音频包")
    total = sum(n for _, n in audio)
    end = t.end(last_granule, total)
    discard = min(total - end, audio[-1][1]) if total > end else 0
    cl = _Clusters(t.rate, CLUSTER_MS)
    for k, (p, n) in enumerate(audio):
        cl.add(p, n, discard if k == len(audio) - 1 else 0)
    cl.flush()
    clusters = cl.done
    info, tracks = _info(t.duration_ms(end)), _tracks(t)

    # Cues 放在 Cluster 前面（浏览器读开头就知道每 5 秒在哪），位置用定长 8 字节，先算出大小再填数
    def cues(positions: list[int]) -> bytes:
        return _el(0x1C53BB6B, b"".join(
            _el(0xBB, _uint(0xB3, ts) + _el(0xB7, _uint(0xF7, 1) + _uint(0xF1, pos, 8)))
            for (ts, _), pos in zip(clusters, positions)))

    def seekhead(info_at: int, tracks_at: int, cues_at: int) -> bytes:
        def seek(eid: int, at: int) -> bytes:
            return _el(0x4DBB, _el(0x53AB, eid.to_bytes(4, "big")) + _uint(0x53AC, at, 8))
        return _el(0x114D9B74, seek(0x1549A966, info_at) + seek(0x1654AE6B, tracks_at) + seek(0x1C53BB6B, cues_at))

    info_at = len(seekhead(0, 0, 0))
    tracks_at = info_at + len(info)
    cues_at = tracks_at + len(tracks)
    pos = cues_at + len(cues([0] * len(clusters)))
    positions = []
    for _, c in clusters:
        positions.append(pos)
        pos += len(c)
    segment = b"".join((seekhead(info_at, tracks_at, cues_at), info, tracks, cues(positions), *(c for _, c in clusters)))
    return _ebml_header() + _el(0x18538067, segment)


def webm_info(data: bytes | bytearray | mmap.mmap) -> tuple[str, float]:
    """Validate the single-audio WebM container, without decoding audio payloads.

    Container/track context, block headers and lacing must agree. Budgets bound
    malformed metadata; an invalid cache can fall back and be repaired normally.
    Block layout: https://www.matroska.org/technical/notes.html#block-structure
    """
    budget = 1_000_000
    found: dict[str, object] = {}
    block_tracks: set[int] = set()
    laced = False
    latest: tuple[int, int] | None = None
    parents = {0x1A45DFA3: 0, 0x18538067: 0, 0x1549A966: 0x18538067,
               0x1654AE6B: 0x18538067, 0xAE: 0x1654AE6B, 0x1F43B675: 0x18538067,
               0xA0: 0x1F43B675, 0xA1: 0xA0, 0xA3: 0x1F43B675,
               0x4489: 0x1549A966, 0x2AD7B1: 0x1549A966, 0x86: 0xAE,
               0xD7: 0xAE, 0x83: 0xAE, 0x9C: 0xAE, 0x63A2: 0xAE,
               0x56AA: 0xAE, 0x23314F: 0xAE, 0xE7: 0x1F43B675, 0x4282: 0x1A45DFA3}
    masters = {0x1A45DFA3, 0x18538067, 0x1549A966, 0x1654AE6B, 0xAE, 0x1F43B675, 0xA0}

    def vint(i: int, end: int, keep: bool = False) -> tuple[int, int]:
        if i >= end:
            raise RemuxError("WebM 文件不完整")
        first = data[i]
        if first & 0x80:
            return (first if keep else first & 0x7f), 1
        n, m = 2, 0x40
        while n <= 8 and not first & m:
            m >>= 1
            n += 1
        if n > (4 if keep else 8) or i + n > end:
            raise RemuxError("WebM 变长整数无效")
        value = first if keep else first & (m - 1)
        for k in range(1, n):
            value = (value << 8) | data[i + k]
        return value, n

    def block(start: int, end: int, simple: bool, cluster: list) -> None:
        nonlocal laced
        track, length = vint(start, end)
        pos = start + length
        if not track or end - pos <= 3:
            raise RemuxError("WebM 音频块缺少头部或帧")
        relative = struct.unpack_from(">h", data, pos)[0]
        flags = data[pos + 2]
        if flags & (0x70 if simple else 0xf1):
            raise RemuxError("WebM 音频块标记无效")
        pos += 3
        mode = flags & 6
        frames = 1
        if mode:
            laced = True
            frames = data[pos] + 1
            pos += 1
            if frames < 2 or pos >= end:
                raise RemuxError("WebM 合帧信息无效")
            if mode == 4:
                if (end - pos) % frames or end - pos < frames:
                    raise RemuxError("WebM 固定合帧大小不符")
            else:
                sizes = []
                for index in range(frames - 1):
                    if mode == 2:
                        size = 0
                        while True:
                            if pos >= end or pos - start > 65536:
                                raise RemuxError("WebM 合帧头部超出上限或被截断")
                            value = data[pos]
                            pos += 1
                            size += value
                            if value != 255:
                                break
                    else:
                        value, length = vint(pos, end)
                        pos += length
                        size = value if not index else sizes[-1] + value - ((1 << (7 * length - 1)) - 1)
                    if size <= 0:
                        raise RemuxError("WebM 合帧包含空帧")
                    sizes.append(size)
                if sum(sizes) >= end - pos:
                    raise RemuxError("WebM 合帧数据被截断")
        if cluster[1] is None or relative > cluster[1] or (relative == cluster[1] and frames > cluster[2]):
            cluster[1], cluster[2] = relative, frames
        block_tracks.add(track)
        found["blocks"] = int(found.get("blocks", 0)) + 1

    def one(key: str, value: object) -> None:
        if key in found:
            raise RemuxError("WebM 重复音轨或必要元数据")
        found[key] = value

    def walk(i: int, end: int, parent: int = 0, depth: int = 0, cluster: list | None = None) -> None:
        nonlocal budget, latest
        if parent == 0x1F43B675:
            cluster = [None, None, 0]
        if depth > 8:
            raise RemuxError("WebM 元数据嵌套过深")
        cluster_timestamp = False
        before = int(found.get("blocks", 0))
        while i < end:
            budget -= 1
            if budget < 0:
                raise RemuxError("WebM 区块过多")
            eid, n = vint(i, end, True)
            size, n2 = vint(i + n, end)
            i += n + n2
            unknown_size = size == (1 << (7 * n2)) - 1
            if unknown_size and eid != 0x18538067:
                raise RemuxError("完整 WebM 的区块大小不可未知")
            body_end = end if unknown_size else i + size
            if body_end > end:
                raise RemuxError("WebM 文件被截断")
            if eid in parents and parent != parents[eid]:
                raise RemuxError("WebM 区块所在层级无效")
            if eid in masters:
                if eid in (0x1A45DFA3, 0x18538067, 0x1549A966, 0x1654AE6B, 0xAE):
                    one(f"element-{eid}", True)
                walk(i, body_end, eid, depth + 1, cluster)
            elif eid == 0x63A2:
                one("private", (i, body_end))
            elif eid == 0x23314F:
                if size not in (4, 8):
                    raise RemuxError("WebM 音轨时间轴倍率无效")
                one("track_scale", struct.unpack(">d" if size == 8 else ">f", data[i:body_end])[0])
            elif eid == 0x4489:
                if size not in (4, 8):
                    raise RemuxError("WebM 时长无效")
                one("duration", struct.unpack(">d" if size == 8 else ">f", data[i:body_end])[0])
            elif eid in (0x2AD7B1, 0xD7, 0x83, 0x9C, 0xE7, 0x56AA):
                if not 1 <= size <= 8:
                    raise RemuxError("WebM 音轨或时长单位无效")
                value = int.from_bytes(data[i:body_end], "big")
                if eid == 0xE7:
                    if cluster_timestamp:
                        raise RemuxError("WebM 重复音频簇时间戳")
                    cluster_timestamp = True
                    cluster[0] = value
                else:
                    one({0x2AD7B1: "scale", 0xD7: "track", 0x83: "type", 0x9C: "lacing", 0x56AA: "delay"}[eid], value)
            elif eid in (0x86, 0x4282):
                if not 1 <= size <= 32:
                    raise RemuxError("WebM 音轨编码或文档类型无效")
                one("codec" if eid == 0x86 else "doctype", data[i:body_end].decode("ascii", "replace"))
            elif eid in (0xA3, 0xA1):
                block(i, body_end, eid == 0xA3, cluster)
            i = body_end
        blocks = int(found.get("blocks", 0)) - before
        if parent == 0xA0 and blocks != 1:
            raise RemuxError("WebM 音频块组缺少唯一的音频块")
        if parent == 0x1F43B675 and (not blocks or not cluster_timestamp):
            raise RemuxError("WebM 音频簇缺少时间戳或音频块")
        if parent == 0x1F43B675:
            marker = (cluster[0] + cluster[1], cluster[2])
            if latest is None or marker > latest:
                latest = marker

    if data[:4] != bytes.fromhex("1a45dfa3"):
        raise RemuxError("不是 WebM")
    walk(0, len(data))
    if found.get("doctype") != "webm" or found.get("codec") not in ("A_OPUS", "A_VORBIS"):
        raise RemuxError("WebM 音轨编码或文档类型无效")
    if found.get("type") != 2 or block_tracks != {found.get("track")}:
        raise RemuxError("WebM 音频块与音轨不符")
    if not found.get("blocks") or (laced and not found.get("lacing", 1)):
        raise RemuxError("WebM 缺少音频数据或音轨不允许合帧")
    if "duration" not in found:
        raise RemuxError("WebM 里找不到时长")
    scale = int(found.get("scale", 1_000_000))
    duration_ms = float(found["duration"]) * scale / 1_000_000
    if scale <= 0 or not math.isfinite(duration_ms) or not 0 < duration_ms <= 86_400_000:
        raise RemuxError("WebM 时长无效或超出 24 小时上限")
    # These are derived single-audio caches, with no intentional empty tail.
    # Bound Duration by the final block's presentation time and the codec's
    # maximum frame duration. No audio decoding or full-payload copy is needed.
    # A non-default legacy track scale needs regeneration by our normal muxer.
    if found.get("track_scale", 1.0) != 1.0:
        raise RemuxError("WebM 缓存音轨时间轴倍率需要重新封装")
    frame_ms = 120.0  # RFC 6716: an Opus packet cannot exceed 120 ms.
    if found["codec"] == "A_VORBIS":
        start, end = found.get("private", (0, 0))
        if start >= end or data[start] != 2:
            raise RemuxError("WebM Vorbis 缺少标识头")
        pos, sizes = start + 1, []
        for _ in range(2):
            size = 0
            while True:
                if pos >= end or pos - start > 65536:
                    raise RemuxError("WebM Vorbis 头部超出上限")
                value = data[pos]; pos += 1; size += value
                if value != 255: break
            sizes.append(size)
        if sizes[0] < 30 or pos + sum(sizes) >= end or data[pos:pos + 7] != b"\x01vorbis":
            raise RemuxError("WebM Vorbis 标识头无效")
        rate = int.from_bytes(data[pos + 12:pos + 16], "little")
        short, long = data[pos + 28] & 15, data[pos + 28] >> 4
        if not rate or not 6 <= short <= long <= 13:
            raise RemuxError("WebM Vorbis 采样率或块长无效")
        frame_ms = (1 << long) * 500.0 / rate
    last_ms = latest[0] * scale / 1_000_000
    tail_ms = latest[1] * frame_ms
    delay_ms = int(found.get("delay", 0)) / 1_000_000
    tolerance = max(2.0, 2 * scale / 1_000_000)
    # Leave room for a fully trimmed final block and codec pre-roll. Both our
    # remuxer and ffmpeg round timestamps and express codec delay differently.
    if not last_ms - delay_ms - tail_ms - tolerance <= duration_ms <= last_ms + tail_ms + tolerance:
        raise RemuxError("WebM 时长与音频块时间轴不符")
    return str(found["codec"]), duration_ms

def _mp4_boxes(data: bytes | bytearray | mmap.mmap, start: int, end: int,
               *, budget: list[int] | None = None) -> Iterator[tuple[bytes, int, int]]:
    budget = [4096] if budget is None else budget
    while start < end:
        budget[0] -= 1
        if budget[0] < 0:
            raise RemuxError("MP4 区块过多")
        if end - start < 8:
            raise RemuxError("MP4 文件不完整")
        size, kind = struct.unpack_from(">I4s", data, start)
        head = 8
        if size == 1:
            head = 16
            if end - start < head:
                raise RemuxError("MP4 文件不完整")
            size = struct.unpack_from(">Q", data, start + 8)[0]
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            raise RemuxError("MP4 区块大小不对")
        yield kind, start + head, start + size
        start += size


def _mp4_layout(top: list[tuple[bytes, int, int]]) -> tuple[tuple[int, int], list[tuple[int, int]]]:
    movies = [(start, end) for kind, start, end in top if kind == b"moov"]
    media = [(start, end) for kind, start, end in top if kind == b"mdat" and start < end]
    if len(movies) != 1 or not media or not any(kind == b"ftyp" for kind, _, _ in top):
        raise RemuxError("MP4 缺少或重复 ftyp、moov 或音频数据")
    if movies[0][1] - movies[0][0] > 16 * 1024 * 1024:
        raise RemuxError("MP4 样本索引超出上限")
    return movies[0], media


def _mp4_metadata(source: BinaryIO, budget: list[int]) -> tuple[bytes, list[tuple[int, int]]]:
    """Read bounded moov metadata, seeking over mdat without mapping the song."""
    end = source.seek(0, os.SEEK_END)
    start, top = 0, []
    while start < end:
        budget[0] -= 1
        if budget[0] < 0:
            raise RemuxError("MP4 区块过多")
        source.seek(start)
        raw = source.read(min(8, end - start))
        if len(raw) < 8:
            raise RemuxError("MP4 文件不完整")
        size, kind = struct.unpack(">I4s", raw)
        head = 8
        if size == 1:
            raw = source.read(min(8, end - start - 8))
            if len(raw) < 8:
                raise RemuxError("MP4 文件不完整")
            size, head = struct.unpack(">Q", raw)[0], 16
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            raise RemuxError("MP4 区块大小不对")
        top.append((kind, start + head, start + size))
        start += size
    movie, media = _mp4_layout(top)
    source.seek(movie[0])
    raw = source.read(movie[1] - movie[0])
    if len(raw) != movie[1] - movie[0]:
        raise RemuxError("MP4 文件不完整")
    return raw, media


def _mp4_decoder_config(data, description, budget: list[int]) -> None:
    """Check mandatory Opus/FLAC initialization, without reading audio packets.

    AAC ES descriptors are left to the decoder; its compatible legacy forms
    need a separate parser. Opus and FLAC have bounded, explicit config boxes.
    """
    kind, start, end = description
    if kind not in (b"Opus", b"fLaC"):
        return
    if end - start < 28 or data[start+8:start+10] != bytes(2):
        raise RemuxError("MP4 解码配置的音轨描述不完整")
    channels, bits = struct.unpack_from(">HH", data, start + 16)
    wanted = b"dOps" if kind == b"Opus" else b"dfLa"
    configs = [(a, b) for name, a, b in _mp4_boxes(data, start+28, end, budget=budget) if name == wanted]
    if len(configs) != 1:
        raise RemuxError("MP4 缺少或重复解码配置")
    at, end = configs[0]
    if kind == b"Opus":
        # https://www.opus-codec.org/docs/opus_in_isobmff.html
        if end-at < 11 or data[at] != 0 or not data[at+1] or bits != 16:
            raise RemuxError("MP4 Opus 解码配置无效")
        output, family = data[at+1], data[at+10]
        if family == 0:
            valid = output in (1, 2) and channels == output and end-at == 11
        else:
            valid = end-at == 13+output
            if valid:
                streams, coupled = data[at+11:at+13]
                decoded = streams + coupled
                valid = (0 < streams and coupled <= streams and decoded <= 255
                         and channels == decoded
                         and all(value == 255 or value < decoded for value in data[at+13:end]))
        if not valid:
            raise RemuxError("MP4 Opus 声道配置无效")
        return
    # https://github.com/xiph/flac/blob/master/doc/isoflac.txt
    if end-at < 42 or data[at:at+4] != bytes(4):
        raise RemuxError("MP4 FLAC 解码配置无效")
    at += 4
    first = True
    while at < end:
        budget[0] -= 1
        if budget[0] < 0 or end-at < 4:
            raise RemuxError("MP4 FLAC 元数据配置不完整或过多")
        header = data[at]
        length = int.from_bytes(data[at+1:at+4], "big")
        at += 4
        if at+length > end or (header & 127) == 127:
            raise RemuxError("MP4 FLAC 元数据配置越界")
        if first:
            if (header & 127) != 0 or length != 34:
                raise RemuxError("MP4 FLAC 缺少 STREAMINFO 配置")
            minimum, maximum = struct.unpack_from(">HH", data, at)
            audio = int.from_bytes(data[at+10:at+18], "big")
            rate, actual_channels, actual_bits = audio >> 44, ((audio >> 41) & 7)+1, ((audio >> 36) & 31)+1
            # STREAMINFO is authoritative for high-rate FLAC: the 16.16
            # sample-entry field cannot represent 96/192 kHz directly.
            if (not 16 <= minimum <= maximum or not 0 < rate <= 655350
                    or not 4 <= actual_bits <= 32 or channels != actual_channels or bits != actual_bits):
                raise RemuxError("MP4 FLAC 采样或声道配置无效")
        elif (header & 127) == 0:
            raise RemuxError("MP4 FLAC 重复 STREAMINFO 配置")
        at += length
        if bool(header & 128) != (at == end):
            raise RemuxError("MP4 FLAC 元数据配置结束位置无效")
        first = False


def mp4_info(data: bytes | bytearray | mmap.mmap | BinaryIO) -> tuple[str, float]:
    """Validate a nonfragmented single-audio MP4 without reading sample payloads.

    Bound box/table counts and prove that timing, samples, chunks and media
    ranges agree. This is structural validation, not a decode of every packet.
    """
    budget = [4096]
    if isinstance(data, (bytes, bytearray, mmap.mmap)):
        movie, media = _mp4_layout(list(_mp4_boxes(data, 0, len(data), budget=budget)))
    else:
        data, media = _mp4_metadata(data, budget)
        movie = (0, len(data))
    def boxes(bounds):
        return _mp4_boxes(data, *bounds, budget=budget)

    def child(kind: bytes, bounds: tuple[int, int]) -> tuple[int, int]:
        found = [(start, end) for name, start, end in boxes(bounds) if name == kind]
        if len(found) != 1:
            raise RemuxError("MP4 缺少或重复必要的音轨索引")
        return found[0]

    def timing(bounds):
        start, end = bounds
        version = data[start] if start < end else -1
        if version not in (0, 1):
            raise RemuxError("MP4 时长版本不支持")
        offset, fmt = (12, ">II") if version == 0 else (20, ">IQ")
        if end - start < offset + struct.calcsize(fmt):
            raise RemuxError("MP4 时长不完整")
        scale, duration = struct.unpack_from(fmt, data, start + offset)
        if not scale or not duration or duration in (0xffffffff, 0xffffffffffffffff):
            raise RemuxError("MP4 时长无效")
        if duration / scale > 86400:
            raise RemuxError("MP4 时长超出上限")
        return scale, duration

    def table(kind, bounds, width, maximum=1_000_000):
        start, end = child(kind, bounds)
        if end - start < 8 or data[start:start + 4] != bytes(4):
            raise RemuxError("MP4 样本表不完整")
        count = struct.unpack_from(">I", data, start + 4)[0]
        if not 0 < count <= maximum or end - start != 8 + count * width:
            raise RemuxError("MP4 样本表大小或数量不对")
        return start + 8, count

    track = child(b"trak", movie)
    scale, duration = timing(child(b"mvhd", movie))
    mdia = child(b"mdia", track)
    media_scale, media_duration = timing(child(b"mdhd", mdia))
    h_start, h_end = child(b"hdlr", mdia)
    if h_end - h_start < 12 or data[h_start + 8:h_start + 12] != b"soun":
        raise RemuxError("MP4 必须只有一条音轨")
    stbl = child(b"stbl", child(b"minf", mdia))
    if stbl[1] - stbl[0] > 16 * 1024 * 1024:
        raise RemuxError("MP4 样本索引超出上限")
    start, end = child(b"stsd", stbl)
    if end - start < 8:
        raise RemuxError("MP4 音轨缺少编码")
    descriptions = list(boxes((start + 8, end)))
    count = struct.unpack_from(">I", data, start + 4)[0]
    if not descriptions or len(descriptions) != count or count > 8:
        raise RemuxError("MP4 音轨描述不完整")
    codec = {b"Opus": "opus", b"mp4a": "aac", b"fLaC": "flac"}.get(descriptions[0][0])
    if codec is None:
        raise RemuxError("MP4 音轨编码不是 Opus、AAC 或 FLAC")
    _mp4_decoder_config(data, descriptions[0], budget)

    start, end = child(b"stsz", stbl)
    if end - start < 12 or data[start:start + 4] != bytes(4):
        raise RemuxError("MP4 缺少样本大小")
    sample_size, samples = struct.unpack_from(">II", data, start + 4)
    if not 0 < samples <= 1_000_000 or end - start != 12 + (0 if sample_size else 4 * samples):
        raise RemuxError("MP4 样本数量或大小表不对")
    sizes_at = start + 12
    sample_sizes = array.array("I")
    if not sample_size:
        sample_sizes.frombytes(data[sizes_at:end])
        if sys.byteorder == "little":
            sample_sizes.byteswap()
        if not all(sample_sizes):
            raise RemuxError("MP4 存在空音频样本")
    at, count = table(b"stts", stbl, 8)
    timed_samples = ticks = 0
    for i in range(count):
        n, delta = struct.unpack_from(">II", data, at + 8 * i)
        if not n or not delta:
            raise RemuxError("MP4 样本时长无效")
        timed_samples += n
        ticks += n * delta
    if timed_samples != samples or ticks != media_duration:
        raise RemuxError("MP4 样本时间表与音轨不一致")
    if abs(duration / scale - media_duration / media_scale) > 2:
        raise RemuxError("MP4 播放时长与音轨不一致")

    offset_tables = [name for name, _, _ in boxes(stbl) if name in (b"stco", b"co64")]
    if len(offset_tables) != 1:
        raise RemuxError("MP4 缺少或重复音频偏移表")
    offset_kind = offset_tables[0]
    width, fmt = (4, ">I") if offset_kind == b"stco" else (8, ">Q")
    offsets_at, chunks = table(offset_kind, stbl, width, 100_000)
    at, count = table(b"stsc", stbl, 12, chunks)
    runs = [struct.unpack_from(">III", data, at + 12 * i) for i in range(count)]
    previous = 0
    for first, n, description in runs:
        if not previous < first <= chunks or not n or description != 1:
            raise RemuxError("MP4 音频分块索引无效")
        previous = first
    if runs[0][0] != 1:
        raise RemuxError("MP4 第一块音频没有样本")
    used = run = media_index = previous_end = 0
    for chunk in range(1, chunks + 1):
        if run + 1 < len(runs) and chunk == runs[run + 1][0]:
            run += 1
        n = runs[run][1]
        if used + n > samples:
            raise RemuxError("MP4 分块包含多余样本")
        length = sample_size * n
        if not sample_size:
            length = sum(sample_sizes[used:used + n])
        used += n
        offset = struct.unpack_from(fmt, data, offsets_at + (chunk - 1) * width)[0]
        while media_index < len(media) and offset >= media[media_index][1]:
            media_index += 1
        if (media_index == len(media) or offset < max(previous_end, media[media_index][0])
                or offset + length > media[media_index][1]):
            raise RemuxError("MP4 音频样本越界或不完整")
        previous_end = offset + length
    if used != samples:
        raise RemuxError("MP4 缺少音频样本")
    return codec, duration * 1000 / scale


FMP4_HEADER_MAX_BYTES = 65536


def _scan_top_level_boxes(data: bytes | bytearray, limit: int | None = None) -> tuple[bool, list[tuple[bytes, int, int, int]]]:
    """Scan top-level ISO BMFF boxes without raising on trailing truncated media boxes.

    Returns `(reached_limit_or_invalid, [(kind, box_start, body_start, box_end), ...])`
    for complete boxes within `data`.
    """
    n = len(data)
    cap = n if limit is None else min(n, limit)
    off = 0
    boxes: list[tuple[bytes, int, int, int]] = []
    while off + 8 <= cap:
        size, kind = struct.unpack_from(">I4s", data, off)
        head = 8
        if size == 1:
            if off + 16 > n:
                return False, boxes
            size = struct.unpack_from(">Q", data, off + 8)[0]
            head = 16
        elif size == 0:
            return True, boxes
        if size < head:
            return True, boxes
        end = off + size
        if limit is not None and end > limit:
            return True, boxes
        if end > n:
            return False, boxes
        boxes.append((kind, off, off + head, end))
        off = end
    return False, boxes


def fmp4_header_status(data: bytes | bytearray, limit: int = FMP4_HEADER_MAX_BYTES) -> int | None:
    """Inspect a byte prefix from offset 0 of a candidate fMP4 stream.

    Returns:
      - `moov_end > 0` once the complete `moov` box is present in `data[:moov_end]`;
      - `0` when the prefix is definitely not a patchable inline-header MP4
        (wrong magic, malformed box, media before `moov`, or `moov` exceeds `limit`);
      - `None` when more prefix bytes are still required.
    """
    n = len(data)
    if n < 8:
        return None
    if data[4:8] != b"ftyp":
        return 0
    invalid_or_over, boxes = _scan_top_level_boxes(data, limit=limit)
    saw_ftyp = False
    for kind, _, _, box_end in boxes:
        if not saw_ftyp:
            if kind != b"ftyp":
                return 0
            saw_ftyp = True
            continue
        if kind == b"moov":
            return box_end
        if kind in (b"mdat", b"moof", b"sidx"):
            return 0
    if invalid_or_over or n >= limit:
        return 0
    return None


def _fullbox_duration_span(data: bytes | bytearray, kind: bytes, start: int, end: int) -> tuple[int, int] | None:
    if end - start < 4:
        return None
    version = data[start]
    if version not in (0, 1):
        return None
    if kind in (b"mvhd", b"mdhd"):
        off, width = (start + 16, 4) if version == 0 else (start + 24, 8)
    elif kind == b"tkhd":
        off, width = (start + 20, 4) if version == 0 else (start + 28, 8)
    else:
        return None
    if off + width > end:
        return None
    val = struct.unpack_from(">I" if width == 4 else ">Q", data, off)[0]
    return (off, width) if val != 0 else None


def fmp4_zero_duration_ranges(data: bytes | bytearray) -> tuple[tuple[int, int], ...]:
    """Return `(offset, width)` byte spans to zero out when a DASH fMP4 puts non-zero duration in an empty `moov`.

    CoreMedia (`AVPlayer`/WebKit) adds `moov` header durations to `sidx`/`moof` fragment durations,
    doubling reported length and leaving tracks playing silence past EOF. Only applies when:
      1. offset 0 is `ftyp` and a complete `moov` is present in `data`;
      2. `moov` contains `mvex` (fragmented MP4);
      3. `moov` has >= 1 `trak` and every `trak` has `stts.entry_count == 0`;
      4. at least one `mvhd`/`tkhd`/`mdhd` duration is currently non-zero.
    """
    if len(data) < 8 or data[4:8] != b"ftyp":
        return ()
    _, top = _scan_top_level_boxes(data)
    if not top or top[0][0] != b"ftyp":
        return ()
    moov = next(((body_start, box_end) for kind, _, body_start, box_end in top if kind == b"moov"), None)
    if moov is None:
        return ()
    budget = [4096]
    try:
        moov_children = list(_mp4_boxes(data, moov[0], moov[1], budget=budget))
        if not any(kind == b"mvex" for kind, _, _ in moov_children):
            return ()
        traks = [(s, e) for kind, s, e in moov_children if kind == b"trak"]
        if not traks:
            return ()

        spans: list[tuple[int, int]] = []
        header_nonzero = False
        for s, e in (
            (s, e) for kind, s, e in moov_children if kind == b"mvhd"
        ):
            if span := _fullbox_duration_span(data, b"mvhd", s, e):
                spans.append(span)
                header_nonzero = True

        for t_start, t_end in traks:
            t_children = list(_mp4_boxes(data, t_start, t_end, budget=budget))
            mdia = [(s, e) for kind, s, e in t_children if kind == b"mdia"]
            if len(mdia) != 1:
                return ()
            mdia_children = list(_mp4_boxes(data, mdia[0][0], mdia[0][1], budget=budget))
            minf = [(s, e) for kind, s, e in mdia_children if kind == b"minf"]
            if len(minf) != 1:
                return ()
            minf_children = list(_mp4_boxes(data, minf[0][0], minf[0][1], budget=budget))
            stbl = [(s, e) for kind, s, e in minf_children if kind == b"stbl"]
            if len(stbl) != 1:
                return ()
            stts = [(s, e) for kind, s, e in _mp4_boxes(data, stbl[0][0], stbl[0][1], budget=budget) if kind == b"stts"]
            if len(stts) != 1 or stts[0][1] - stts[0][0] < 8:
                return ()
            if struct.unpack_from(">I", data, stts[0][0] + 4)[0] != 0:
                return ()

            for kind, s, e in t_children:
                if kind == b"tkhd":
                    if span := _fullbox_duration_span(data, b"tkhd", s, e):
                        spans.append(span)
                        header_nonzero = True
                elif kind == b"edts":
                    for ekind, es, ee in _mp4_boxes(data, s, e, budget=budget):
                        if ekind == b"elst" and ee - es >= 8:
                            ev = data[es]
                            ecount = struct.unpack_from(">I", data, es + 4)[0]
                            if ecount == 1 and ev == 0 and ee - es >= 20:
                                seg_dur, media_time = struct.unpack_from(">Ii", data, es + 8)
                                if media_time >= 0 and seg_dur != 0:
                                    spans.append((es + 8, 4))
                            elif ecount == 1 and ev == 1 and ee - es >= 28:
                                seg_dur, media_time = struct.unpack_from(">Qq", data, es + 8)
                                if media_time >= 0 and seg_dur != 0:
                                    spans.append((es + 8, 8))

            for kind, s, e in mdia_children:
                if kind == b"mdhd":
                    if span := _fullbox_duration_span(data, b"mdhd", s, e):
                        spans.append(span)
                        header_nonzero = True

        if not header_nonzero:
            return ()
        return tuple(sorted(spans))
    except RemuxError:
        return ()


def apply_zero_ranges(chunk: bytes, chunk_start: int, ranges: tuple[tuple[int, int], ...]) -> bytes:
    """Zero any bytes of `chunk` (located at `chunk_start`) intersecting `ranges`, else return `chunk` untouched."""
    if not ranges or not chunk:
        return chunk
    chunk_end = chunk_start + len(chunk)
    if ranges[-1][0] + ranges[-1][1] <= chunk_start or ranges[0][0] >= chunk_end:
        return chunk
    buf: bytearray | None = None
    for off, width in ranges:
        lo = max(off, chunk_start)
        hi = min(off + width, chunk_end)
        if lo < hi:
            if buf is None:
                buf = bytearray(chunk)
            rel_lo = lo - chunk_start
            rel_hi = hi - chunk_start
            buf[rel_lo:rel_hi] = b"\x00" * (rel_hi - rel_lo)
    return bytes(buf) if buf is not None else chunk


MAX_MP4_PROBE_BYTES = 32 * 1024 * 1024 + 65536
MAX_MP4_PROBE_PACKETS = 16


class RemuxProbeTimeout(RemuxError):
    """A transient busy machine is not evidence of corrupt cached audio."""


def mp4_check_start(source: BinaryIO | bytes | bytearray) -> None:
    """Decode one startup frame with bounded I/O; not a full-file integrity check.

    Called only for uploads and the first playback of a file generation. Catalog
    scans stay metadata-only. Some codecs delay their first output by a packet.
    """
    import av

    # Uploads are already buffered; expose only the ranges the decoder asks for
    # instead of copying the entire file into another BytesIO.
    if isinstance(source, (bytes, bytearray)):
        data = memoryview(source)

        class MemorySource:
            position = 0

            def read(self, size):
                chunk = data[self.position:self.position + size].tobytes()
                self.position += len(chunk)
                return chunk

            def seek(self, offset, whence=0):
                position = offset + (0 if whence == 0 else self.position if whence == 1 else len(data))
                if position < 0:
                    raise ValueError("negative seek")
                self.position = position
                return position

            def tell(self):
                return self.position

        source = MemorySource()

    timed_out = False

    class Reader:
        remaining = MAX_MP4_PROBE_BYTES

        def read(self, size=-1):
            nonlocal timed_out
            if time.monotonic() > deadline:
                timed_out = True
                raise RemuxProbeTimeout("MP4 启动校验暂时超时")
            if size < 0 or not self.remaining:
                raise ValueError("MP4 decode probe byte budget exceeded")
            chunk = source.read(min(size, self.remaining))
            self.remaining -= len(chunk)
            return chunk

        def seek(self, *args):
            return source.seek(*args)

        def tell(self):
            return source.tell()

        def readable(self):
            return True

        def seekable(self):
            return True

    position = source.tell()
    deadline = time.monotonic() + 1.0
    try:
        source.seek(0)
        with av.open(Reader(), mode="r", format="mp4", options={"probesize": "65536", "analyzeduration": "0"}) as container:
            if len(container.streams.audio) != 1:
                raise RemuxError("MP4 缺少可解码音轨")
            audio = container.streams.audio[0]
            audio.codec_context.thread_count = 1
            for count, packet in enumerate(container.demux(audio), 1):
                if time.monotonic() > deadline:
                    raise RemuxProbeTimeout("MP4 启动校验暂时超时")
                if any(frame.samples > 0 for frame in packet.decode()):
                    return
                if count >= MAX_MP4_PROBE_PACKETS:
                    break
        raise RemuxError("MP4 开头音频无法在预算内解码")
    except RemuxProbeTimeout:
        raise
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        if timed_out:
            raise RemuxProbeTimeout("MP4 启动校验暂时超时") from exc
        raise RemuxError("MP4 开头音频无法解码") from exc
    finally:
        source.seek(position)


# ---------------------------------------------------------------------------
# 磁盘缓存：换好的文件存一份，同一首第二次起直接给；超过上限先删最久没用的
# ---------------------------------------------------------------------------

MAX_VALIDATED_VARIANTS = 4096


class VariantCache:
    def __init__(self, root: str, max_mb: int, variant: str = "webm"):
        self.spec = (root, max_mb)
        self.root = Path(root).expanduser()
        self.limit = max(64, int(max_mb)) * 1024 * 1024
        self.variant = variant
        self.extension = "webm" if variant == "webm" else "m4a"
        self._write_lock = threading.Lock()
        self._verified: OrderedDict[Path, tuple[tuple[int, ...], bool]] = OrderedDict()
        self._state_lock = threading.Lock()
        self._used: OrderedDict[Path, int] = OrderedDict()
        self._playable: OrderedDict[Path, tuple[int, ...]] = OrderedDict()
        # Bounded locks coalesce same-file validation without making every
        # unrelated song wait behind a single cold-cache scan.
        self._file_locks = [threading.Lock() for _ in range(32)]

    @staticmethod
    def stem(song_id: str, size: int, *, source_version: str = "") -> str:
        if not re.fullmatch(r"[\w.-]{1,96}", song_id or ""):
            raise RemuxError("歌曲编号不对")
        if source_version and not re.fullmatch(r"[a-f0-9]{40}", source_version):
            raise RemuxError("音源版本不对")
        return f"{song_id}-{int(size)}" + (f"-{source_version}" if source_version else "")

    def path(self, song_id: str, size: int, *, source_version: str = "") -> Path:
        return self.root / f"{self.stem(song_id, size, source_version=source_version)}.{self.extension}"

    @staticmethod
    def _signature(st: os.stat_result) -> tuple[int, ...]:
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def _file_lock(self, path: Path):
        return self._file_locks[hash(path) % len(self._file_locks)]

    def _remember(self, path: Path, signature: tuple[int, ...], valid: bool, *, admit_new: bool = True) -> None:
        with self._state_lock:
            # A catalog scan larger than the cache must not evict every previous
            # result. Playback may still promote a newly requested song.
            if not admit_new and path not in self._verified and len(self._verified) >= MAX_VALIDATED_VARIANTS:
                return
            self._verified[path] = (signature, valid)
            self._verified.move_to_end(path)
            while len(self._verified) > MAX_VALIDATED_VARIANTS:
                self._verified.popitem(last=False)

    def _ready(self, path: Path, *, admit_new: bool = True) -> bool:
        with self._file_lock(path):
            return self._ready_locked(path, admit_new=admit_new)

    def _ready_locked(self, path: Path, *, admit_new: bool = True) -> bool:
        try:
            signature = self._signature(path.stat())
            with self._state_lock:
                hit = self._verified.get(path)
                if hit is not None and hit[0] == signature:
                    self._verified.move_to_end(path)
                    return hit[1]
            valid = False
            if 0 < signature[2] <= MAX_VARIANT_BYTES:
                # mmap inspects container structure without copying a whole song.
                with path.open("rb") as source:
                    if self._signature(os.fstat(source.fileno())) != signature:
                        return False
                    try:
                        if self.extension == "webm":
                            with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
                                webm_info(data)
                        else:
                            codec, _ = mp4_info(source)
                            allowed = {"apple": ("opus", "aac"), "saver": ("aac",), "indexed": ("flac",)}
                            if codec not in allowed.get(self.variant, ()):
                                raise RemuxError("缓存音轨编码与版本不符")
                        valid = True
                    except (ValueError, RemuxError):
                        pass
                    if self._signature(os.fstat(source.fileno())) != signature:
                        return False
            if self._signature(path.stat()) != signature:
                return False  # An atomic replacement must get its own validation.
            self._remember(path, signature, valid, admit_new=admit_new)
            return valid
        except OSError:
            with self._state_lock:
                self._verified.pop(path, None)
            return False

    def has(self, song_id: str, size: int, *, source_version: str = "") -> bool:
        return self._ready(self.path(song_id, size, source_version=source_version), admit_new=False)

    def open(self, song_id: str, size: int, *, source_version: str = "") -> BinaryIO | None:
        """Pin the validated inode until the caller closes it, even after eviction."""
        f = self.path(song_id, size, source_version=source_version)
        with self._file_lock(f):
            if not self._ready_locked(f):
                return None
            source = None
            try:
                source = f.open("rb")
                before = self._signature(os.fstat(source.fileno()))
                with self._state_lock:
                    hit = self._verified.get(f)
                if hit != (before, True):
                    return None
                if self._signature(f.stat()) != before:
                    return None
                if self.extension == "m4a":
                    with self._state_lock:
                        playable = self._playable.get(f) == before
                    if not playable:
                        try:
                            mp4_check_start(source)
                        except RemuxProbeTimeout:
                            return None  # Retry next playback; do not poison a healthy generation.
                        except RemuxError:
                            # Remember failure only for the inode we inspected;
                            # a concurrent atomic repair must get its own check.
                            if (self._signature(os.fstat(source.fileno())) == before
                                    and self._signature(f.stat()) == before):
                                self._remember(f, before, False)
                            return None
                        if (self._signature(os.fstat(source.fileno())) != before
                                or self._signature(f.stat()) != before):
                            return None
                    with self._state_lock:
                        self._playable[f] = before
                        self._playable.move_to_end(f)
                        while len(self._playable) > MAX_VALIDATED_VARIANTS:
                            self._playable.popitem(last=False)
                # Recency is not a content modification: changing mtime makes
                # HTTP If-Range restart full downloads of unchanged audio.
                with self._state_lock:
                    self._used[f] = time.time_ns()
                    self._used.move_to_end(f)
                    while len(self._used) > MAX_VALIDATED_VARIANTS:
                        self._used.popitem(last=False)
                pinned, source = source, None
                return pinned
            except OSError:
                return None
            finally:
                if source is not None:
                    source.close()

    def get(self, song_id: str, size: int, *, source_version: str = "") -> Path | None:
        # Path-only callers do not own a lease. HTTP responses must use open().
        source = self.open(song_id, size, source_version=source_version)
        if source is None:
            return None
        with source:
            return Path(source.name)

    def index_flac(self, song_id: str, size: int, raw: io.BytesIO, *, source_version: str = "") -> Path:
        """只复制音频包。faststart 将完整的采样时间和偏移索引放在文件头。"""
        import av

        self.root.mkdir(parents=True, exist_ok=True)
        raw.seek(0)
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            tmp = Path(folder) / "indexed.mp4"
            with av.open(raw, format="flac") as src, av.open(str(tmp), "w", options={"movflags": "+faststart"}) as dst:
                audio = src.streams.audio[0]
                target = dst.add_stream_from_template(audio)
                end = 0
                for packet in src.demux(audio):
                    if not packet.size:
                        continue
                    if packet.pts is None or packet.is_corrupt:
                        raise RemuxError("FLAC 音频包损坏")
                    end = packet.pts + packet.duration
                    packet.stream = target
                    dst.mux(packet)
                if not end or (audio.duration and end != audio.duration):
                    raise RemuxError("FLAC 音频不完整")
            return self.put(song_id, size, tmp, source_version=source_version)

    def put(self, song_id: str, size: int, raw: bytes | bytearray | Path, *, source_version: str = "") -> Path:
        """先写临时文件再改名（改名是原子的，同时来的请求不会读到写了一半的文件）；超过上限先删最久没用的。"""
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path(song_id, size, source_version=source_version)
        with self._write_lock, self._file_lock(target):
            with self._state_lock:
                self._verified.pop(target, None)
                self._used.pop(target, None)
                self._playable.pop(target, None)
            target.with_suffix(target.suffix + INTEGRITY_RECEIPT_SUFFIX).unlink(missing_ok=True)
            if isinstance(raw, Path):
                raw.replace(target)
            else:
                with tempfile.NamedTemporaryFile(dir=self.root, prefix=".", delete=False) as out:
                    tmp = Path(out.name)
                    try:
                        out.write(raw)
                        out.close()
                        tmp.replace(target)
                    finally:
                        tmp.unlink(missing_ok=True)
            files = [(f, f.stat()) for f in self.root.glob(f"*.{self.extension}") if f.is_file()]
            total = sum(info.st_size for _, info in files)
            if total > self.limit:
                # After restart, or for files outside the bounded recent set,
                # creation/replacement mtime is the conservative fallback.
                with self._state_lock:
                    ages = {f: self._used.get(f, info.st_mtime_ns) for f, info in files}
                for f, info in sorted(files, key=lambda entry: ages[entry[0]]):
                    if f == target:
                        continue
                    total -= info.st_size
                    f.unlink(missing_ok=True)
                    f.with_suffix(f.suffix + INTEGRITY_RECEIPT_SUFFIX).unlink(missing_ok=True)
                    with self._state_lock:
                        self._verified.pop(f, None)
                        self._used.pop(f, None)
                        self._playable.pop(f, None)
                    if total <= self.limit * 0.8:
                        break
        return target
