"""Bounded identity audio for sources which ignore Accept-Encoding: identity.

The temporary representation is complete before its byte ranges are exposed.
It is never retained across requests without a trustworthy source revision.
"""
from __future__ import annotations

import asyncio
import hashlib
import tempfile
import threading
import zlib
from typing import Awaitable, Callable
from weakref import WeakValueDictionary

import anyio
import httpx

MAX_BYTES = 128 * 1024 * 1024
MAX_SECONDS = 30.0
WAIT_SECONDS = 1.0
MAX_TRANSFERS = 2
CHUNK_BYTES = 65536
MAX_MEMBERS = 32
_slots: WeakValueDictionary = WeakValueDictionary()


class EncodingError(Exception):
    def __init__(self, detail: str, status: int = 502):
        super().__init__(detail)
        self.status = status


class DecodedAudio:
    """Own a bounded disk file and capacity until the downstream lease closes."""
    def __init__(self, source, loop, slot):
        self.source, self.loop, self.slot = source, loop, slot
        self.etag = ''
        self._closed = False
        self._lock = threading.Lock()

    def __getattr__(self, name):
        return getattr(self.source, name)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.source.close()
            finally:
                # anyio's file close can run in a worker thread.
                if not self.loop.is_closed():
                    self.loop.call_soon_threadsafe(self.slot.release)


async def identity_audio(initial: httpx.Response,
                         fetch_full: Callable[[], Awaitable[httpx.Response]]) -> DecodedAudio:
    loop = asyncio.get_running_loop()
    slot = _slots.setdefault(loop, asyncio.Semaphore(MAX_TRANSFERS))
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            await slot.acquire()
    except TimeoutError as exc:
        raise EncodingError('音源正在准备，请稍后重试', 503) from exc
    lease = None
    response = initial
    transferred = False
    try:
        lease = DecodedAudio(tempfile.NamedTemporaryFile(mode='w+b', prefix='hk-music-identity-'), loop, slot)
        async with asyncio.timeout(MAX_SECONDS):
            if response.status_code == 206:
                # Wire offsets are not decoded offsets. Refetch the complete
                # representation rather than pretending the partial gzip is audio.
                await response.aclose()
                response = await fetch_full()
            if (response.status_code != 200 or response.headers.get('content-range')
                    or response.headers.get('content-encoding', '').strip().lower() not in ('gzip', 'x-gzip')
                    or not response.headers.get('content-type', '').startswith(('audio/', 'application/octet-stream'))):
                raise EncodingError('音源没有返回可完整解压的音频')
            if int(response.headers.get('content-length', '0')) > MAX_BYTES:
                raise EncodingError('压缩音源超过准备上限')
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            members, wire_size, size = 1, 0, 0
            digest = hashlib.sha256()
            async for chunk in response.aiter_raw(chunk_size=CHUNK_BYTES):
                wire_size += len(chunk)
                if wire_size > MAX_BYTES:
                    raise EncodingError('压缩音源超过准备上限')
                while chunk:
                    if decoder.eof:
                        members += 1
                        if members > MAX_MEMBERS:
                            raise EncodingError('压缩音源分段过多')
                        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    decoded = decoder.decompress(chunk, CHUNK_BYTES)
                    size += len(decoded)
                    if size > MAX_BYTES:
                        raise EncodingError('解压音频超过准备上限')
                    digest.update(decoded)
                    await anyio.to_thread.run_sync(lease.write, decoded)
                    chunk = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
            if not decoder.eof or not size:
                raise EncodingError('压缩音源不完整')
            await anyio.to_thread.run_sync(lease.flush)
            lease.seek(0)
            lease.etag = '"sha256-' + digest.hexdigest() + '"'
            transferred = True
            return lease
    except TimeoutError as exc:
        raise EncodingError('压缩音源准备超时，请重试', 504) from exc
    except (zlib.error, ValueError, OSError, httpx.HTTPError, httpx.StreamError) as exc:
        raise EncodingError('压缩音源损坏或读取失败') from exc
    finally:
        if not transferred:
            if lease is not None:
                lease.close()
            else:
                slot.release()
        if response is not initial:
            with anyio.CancelScope(shield=True):
                await response.aclose()
