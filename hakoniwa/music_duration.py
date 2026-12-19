"""Exact timeline of a seekable FLAC/Ogg source, without downloading the song."""
from __future__ import annotations

import asyncio
import re
import struct
import time
from collections import OrderedDict
from weakref import WeakValueDictionary

import httpx

from . import music, music_remux

_WINDOW = 65536  # one maximum-size Ogg page (65307 bytes) plus alignment
_MAX_SECONDS = 24 * 3600
_TTL = 300.0
_MISS_TTL = 2.0
_PROBE_TIMEOUT = 4.0
_MAX_PROBES = 4
_RANGE = re.compile(r"^bytes ([0-9]{1,15})-([0-9]{1,15})/([0-9]{1,15})$")
_cache: OrderedDict[tuple, tuple[float, float]] = OrderedDict()
_misses: OrderedDict[tuple, tuple[float, None]] = OrderedDict()
_flights: WeakValueDictionary = WeakValueDictionary()
_slots: WeakValueDictionary = WeakValueDictionary()
SUPPORTED = frozenset(("flac", "ogg", "opus", "oga"))


def _bounded(samples: int, rate: int) -> float | None:
    seconds = samples / rate if samples > 0 and rate > 0 else 0
    return seconds if 0 < seconds <= _MAX_SECONDS else None


def flac_seconds(head: bytes) -> float | None:
    # STREAMINFO is the first metadata block. The packed word holds native
    # sample rate (20 bits), format (8 bits), and total samples (36 bits).
    if len(head) < 42 or head[:4] != b"fLaC" or head[4] & 0x7F or head[5:8] != b"\x00\x00\x22":
        return None
    x = int.from_bytes(head[18:26], "big")
    return _bounded(x & ((1 << 36) - 1), x >> 44)


def _ogg_end(tail: bytes, serial: int) -> int | None:
    # Only trust a complete final page that declares EOS for the same
    # logical stream. Don't use a granule from a chained file or a prefix.
    at = tail.rfind(b"OggS")
    while at >= 0:
        if at + 27 <= len(tail) and tail[at + 4] == 0:
            n = tail[at + 26]
            end_table = at + 27 + n
            if end_table <= len(tail) and end_table + sum(tail[at + 27:end_table]) == len(tail):
                flags = tail[at + 5]
                granule, page_serial = struct.unpack_from("<qI", tail, at + 6)
                return granule if flags & 4 and page_serial == serial and granule > 0 and music_remux.ogg_valid_checksum(tail[at:]) else None
        at = tail.rfind(b"OggS", 0, at)
    return None


def ogg_seconds(head: bytes, tail: bytes) -> float | None:
    ogg = music_remux.OggPackets()
    try:
        packets = ogg.feed(head)
    except music_remux.RemuxError:
        return None
    if not packets or ogg.serial is None:
        return None
    granule = _ogg_end(tail, ogg.serial)
    if granule is None:
        return None
    ident = packets[0]
    if ogg.codec == "opus" and len(ident) >= 19 and ident.startswith(b"OpusHead"):
        pre_skip = struct.unpack_from("<H", ident, 10)[0]
        return _bounded(granule - pre_skip, music_remux.OPUS_RATE)
    if ogg.codec == "vorbis" and len(ident) >= 30 and ident.startswith(b"\x01vorbis"):
        rate = struct.unpack_from("<I", ident, 12)[0]
        return _bounded(granule, rate)
    return None


async def _read_window(client: music.Client, song_id: str, lo: int, hi: int, total: int) -> tuple[bytes, str, str] | None:
    r = await client.stream(song_id, music_remux.FETCH_UA, f"bytes={lo}-{hi}")
    try:
        m = _RANGE.fullmatch(r.headers.get("content-range", ""))
        if r.status_code != 206 or not m or tuple(map(int, m.groups())) != (lo, hi, total):
            return None  # Redirects and sources without Range stay on the existing fallback.
        if r.headers.get("content-encoding", "identity") != "identity":
            return None
        body = bytearray()
        expected = hi - lo + 1
        async for chunk in r.aiter_bytes(chunk_size=8192):
            if len(body) + len(chunk) > expected:
                return None
            body += chunk
        if len(body) != expected:
            return None
        return bytes(body), r.headers.get("etag", ""), r.headers.get("last-modified", "")
    finally:
        await r.aclose()


def _cached(key: tuple, *, observed_since: float | None = None) -> tuple[float, float | None] | None:
    for cache, ttl in ((_cache, _TTL), (_misses, _MISS_TTL)):
        hit = cache.get(key)
        if hit is not None:
            if time.monotonic() - hit[0] < ttl:
                if hit[1] is not None and observed_since is not None and hit[0] < observed_since:
                    continue
                cache.move_to_end(key)
                return hit
            cache.pop(key, None)
    return None


async def _probe(client: music.Client, song_id: str, suffix: str, size: int, *, source_version: str | None = None) -> float | None:
    end = min(size, 42 if suffix == "flac" else _WINDOW) - 1
    head = await _read_window(client, song_id, 0, end, size)
    if head is None or (source_version and head[1].lower() != f'"{source_version}"'):
        return None
    if suffix == "flac":
        return flac_seconds(head[0])
    tail = head if end == size - 1 else await _read_window(client, song_id, max(0, size - _WINDOW), size - 1, size)
    if (tail is None or (source_version and tail[1].lower() != f'"{source_version}"')
            or any(a and b and a != b for a, b in zip(head[1:], tail[1:]))):
        return None
    return ogg_seconds(head[0], tail[0])


async def verify(client: music.Client, song_id: str, suffix: str, size: int, *, source_version: str | None = None) -> float | None:
    suffix = suffix.lower().lstrip(".")
    if source_version == "" or suffix not in SUPPORTED or size < 42 or size > music_remux.MAX_VARIANT_BYTES:
        return None
    key = (client.conf.url, client.conf.user, song_id, suffix, size, source_version)
    # Size and song ID do not identify the bytes of a legacy source. Share a
    # concurrent observation, but re-read for a later play of an unversioned file.
    observed_since = time.monotonic() if source_version is None else None
    if (hit := _cached(key, observed_since=observed_since)) is not None:
        return hit[1]
    # Coalesce by source without detaching work from the caller-owned client.
    # Cancellation releases the lock; a waiter can retry with its own client.
    # Weak values retain synchronization only while requests are using it.
    loop = asyncio.get_running_loop()
    lock = _flights.setdefault((loop, key), asyncio.Lock())
    slots = _slots.setdefault(loop, asyncio.Semaphore(_MAX_PROBES))
    try:
        # Waiting for a source/slot consumes the same budget as reading it.
        async with asyncio.timeout(_PROBE_TIMEOUT), lock:
            if (hit := _cached(key, observed_since=observed_since)) is not None:
                return hit[1]
            async with slots:
                try:
                    seconds = await _probe(client, song_id, suffix, size, **({"source_version": source_version} if source_version is not None else {}))
                except (httpx.HTTPError, music.MusicError):
                    seconds = None
            # A failed-source burst must not evict verified hot durations.
            cache, maximum = (_misses, 128) if seconds is None else (_cache, 1024)
            cache[key] = (time.monotonic(), seconds)
            cache.move_to_end(key)
            while len(cache) > maximum:
                cache.popitem(last=False)
            if seconds is not None:
                _misses.pop(key, None)
            return seconds
    except TimeoutError:
        return None
