"""Read the existing local gateway's SHA-1 contract without audio or credentials.

None denotes a legacy source without this contract; an empty string denotes a
configured source whose current revision could not be verified (fail closed).
No positive result is reused for a request which began after that observation.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from urllib.parse import quote
from weakref import WeakValueDictionary

import httpx

SHA1 = re.compile(r'^[a-f0-9]{40}$')
_METADATA_ORIGINS = frozenset(('http://127.0.0.1:4535', 'http://localhost:4535'))
# Existing gateway deployment's public media_file metadata; never its private catalog or identity tables.
LOCAL_CATALOG = '/path/to/user/services/navidrome/data/navidrome.db'
_results: OrderedDict = OrderedDict()
_locks: WeakValueDictionary = WeakValueDictionary()
_slots: WeakValueDictionary = WeakValueDictionary()


def supported(base_url: str) -> bool:
    return base_url.rstrip('/') in _METADATA_ORIGINS


async def read(http: httpx.AsyncClient, base_url: str, source_path: str, size: int) -> str | None:
    if not supported(base_url):
        return None
    if (not source_path or '\\' in source_path or '\x00' in source_path or len(source_path) > 4096
            or any(part in ('', '.', '..') for part in source_path.split('/'))):
        return ''
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    key = (loop, source_path, size)
    lock = _locks.setdefault(key, asyncio.Lock())
    slot = _slots.setdefault(loop, asyncio.Semaphore(4))
    try:
        async with asyncio.timeout(1.0), lock:
            hit = _results.get(key)
            if hit is not None and hit[0] >= started:
                return hit[1]  # only coalesce observations made during this call
            async with slot:
                req = http.build_request('HEAD', 'http://127.0.0.1:4534/files/' + quote(source_path, safe='/'),
                                         headers={'Accept-Encoding': 'identity'})
                response = await http.send(req, stream=True, follow_redirects=False)
                try:
                    etag = response.headers.get('etag', '')
                    version = etag[1:-1].lower() if len(etag) == 42 and etag[0] == etag[-1] == '"' else ''
                    if (response.status_code != 200 or not SHA1.fullmatch(version)
                            or int(response.headers.get('content-length', '0')) != size
                            or response.headers.get('content-encoding', 'identity').lower() not in ('', 'identity')):
                        version = ''
                finally:
                    await response.aclose()
            _results[key] = (time.monotonic(), version)
            _results.move_to_end(key)
            while len(_results) > 512:
                _results.popitem(last=False)
            return version
    except (TimeoutError, ValueError, httpx.HTTPError):
        return ''
