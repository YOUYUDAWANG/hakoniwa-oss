"""Ogg（Opus / Vorbis）换成 WebM 封装，给 Safari 内核放。

为什么要换（2026-11-16 实测）：Safari 内核（Mac 的箱庭 App 用的 WKWebView、Safari、iPhone 上的所有浏览器）放 Ogg 文件时
不去读文件结尾的时间戳，只按开头一小段的码率估时长，估出来忽长忽短：303 秒的歌报 266 秒，到 262 秒就当放完了，最后 40 秒听不到；
193 秒的歌报 264 秒，放完以后进度条接着走、放的是静音，不会自动切歌；开头安静的歌能估成几个小时。
曲库里 mp3、flac 没有这个问题；同一个文件换成 WebM 以后时长、拖进度、放到结尾都对。Chrome 放 Ogg 本来就对，不用换。

只换封装，音频数据一个字节不动（不重新编码）。读不懂的文件抛 RemuxError。
整个文件一次换好（带 Cues 索引），存进 cloud_server 上的缓存，之后按字节范围给（随便拖）。缓存里没有的照旧给 115 直链。
换是在 workstation_3 上做的（deploy/mac/music-webm-sync.py 每 5 分钟问箱庭要还没换的歌，下载、换好再交回来）：
cloud_server 下 115 常常很慢（2026-11-16 实测每秒几 KB 到几百 KB，常常 60 秒一个字节都不来），workstation_3 直连每秒 3～11MB。
这个文件只用标准库，workstation_3 上和推送脚本放在一起直接 import。
"""
from __future__ import annotations

import os
import re
import struct
from pathlib import Path

OPUS_RATE = 48000
CLUSTER_MS = 5000          # 一个 Cluster 放 5 秒，和 ffmpeg 一样；拖进度时按 Cues 找到最近的那一段
OPUS_SEEK_PREROLL_NS = 80_000_000   # Matroska 的 Opus 约定：跳到某处前先解 80ms
MAX_HEAD_BYTES = 1 << 20   # 读了 1MB 还没找到音频流就不是我们要的文件


# 115 直链和 UA 绑定：箱庭要链接、workstation_3 下载都用这一个（Safari 内核的 UA，和真放的时候一类）
FETCH_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
MAX_WEBM_BYTES = 500 * 1024 * 1024


class RemuxError(ValueError):
    pass


# Safari 内核：带 AppleWebKit 但不是 Chrome 系（Chrome、Edge、Opera 的 UA 里也有 AppleWebKit，后面跟着 Chrome/）。
# iPhone 上的 Chrome（CriOS）、Firefox（FxiOS）用的也是 Safari 内核，UA 里没有 Chrome/，会被算进来，这是对的。
_BLINK = re.compile(r"\b(?:Chrome|Chromium|HeadlessChrome)/")


def needs_webm(user_agent: str) -> bool:
    ua = user_agent or ""
    return "AppleWebKit/" in ua and not _BLINK.search(ua)


def is_ogg(suffix: str | None) -> bool:
    return (suffix or "").lower().lstrip(".") in ("ogg", "opus", "oga")


# ---------------------------------------------------------------------------
# Ogg 拆包（可以一段一段喂）
# ---------------------------------------------------------------------------

class OggPackets:
    """取文件里第一条 Opus 或 Vorbis 流的包。feed 喂进一段字节，交出这次凑齐的包（头包也在里面，按顺序）。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.serial: int | None = None
        self.codec = ""
        self.partial = bytearray()
        self.granule = -1          # 目前见到的最后一个有效 granule
        self.ended = False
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
                if not htype & 0x01:
                    self.partial.clear()                # 不是接着上一页的包：上一页没收尾的残包丢掉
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
    return ogg.codec, packets, ogg.granule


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


def webm_info(data: bytes) -> tuple[str, float]:
    """交上来的 WebM 先看一眼：（编码名、时长毫秒）。不是 WebM、找不到音轨或时长就抛 RemuxError。"""
    def vint(i: int, keep: bool) -> tuple[int, int]:
        if i >= len(data):
            raise RemuxError("文件不完整")
        first, n, m = data[i], 1, 0x80
        while n <= 8 and not first & m:
            m >>= 1
            n += 1
        if n > 8 or i + n > len(data):
            raise RemuxError("不是 WebM")
        v = first if keep else first & (m - 1)
        for k in range(1, n):
            v = (v << 8) | data[i + k]
        return v, n

    found: dict[str, object] = {}

    def walk(i: int, end: int) -> None:
        while i < end and not ("codec" in found and "duration" in found):
            eid, n = vint(i, True)
            size, n2 = vint(i + n, False)
            i += n + n2
            body_end = min(i + size, end)
            if eid in (0x18538067, 0x1549A966, 0x1654AE6B, 0xAE):        # Segment、Info、Tracks、TrackEntry：往里看
                walk(i, body_end)
            elif eid == 0x4489 and size in (4, 8):
                found["duration"] = struct.unpack(">d" if size == 8 else ">f", data[i:i + size])[0]
            elif eid == 0x86:
                found["codec"] = data[i:i + size].decode("ascii", "replace")
            elif eid == 0x1F43B675:                                         # 到了 Cluster：头部该有的都该看完了
                return
            i += size

    if not data.startswith(bytes.fromhex("1a45dfa3")):
        raise RemuxError("不是 WebM")
    walk(0, len(data))
    if "codec" not in found or "duration" not in found:
        raise RemuxError("WebM 里找不到音轨或时长")
    return str(found["codec"]), float(found["duration"])


# ---------------------------------------------------------------------------
# 磁盘缓存：换好的文件存一份，同一首第二次起直接给；超过上限先删最久没用的
# ---------------------------------------------------------------------------

class WebmCache:
    def __init__(self, root: str, max_mb: int = 2048):
        self.spec = (root, max_mb)
        self.root = Path(root).expanduser()
        self.limit = max(64, int(max_mb)) * 1024 * 1024

    @staticmethod
    def stem(song_id: str, size: int) -> str:
        if not re.fullmatch(r"[\w.-]{1,96}", song_id or ""):
            raise RemuxError("歌曲编号不对")
        return f"{song_id}-{int(size)}"     # 同一首换了文件（大小变了）就是新的一份

    def path(self, song_id: str, size: int) -> Path:
        return self.root / f"{self.stem(song_id, size)}.webm"

    def has(self, song_id: str, size: int) -> bool:
        return self.path(song_id, size).is_file()

    def get(self, song_id: str, size: int) -> Path | None:
        f = self.path(song_id, size)
        if not f.is_file():
            return None
        try:
            os.utime(f)                     # 记最近用过，清理时最后删
        except OSError:
            pass
        return f

    def put(self, song_id: str, size: int, raw: bytes) -> Path:
        """先写临时文件再改名（改名是原子的，同时来的请求不会读到写了一半的文件）；超过上限先删最久没用的。"""
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.path(song_id, size)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_bytes(raw)
        tmp.replace(target)
        files = [f for f in self.root.iterdir() if f.is_file() and not f.name.startswith(".")]
        total = sum(f.stat().st_size for f in files)
        if total > self.limit:
            for f in sorted(files, key=lambda x: x.stat().st_mtime):
                if f == target:
                    continue
                total -= f.stat().st_size
                f.unlink(missing_ok=True)
                if total <= self.limit * 0.8:
                    break
        return target
