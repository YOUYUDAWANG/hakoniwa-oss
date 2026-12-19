"""Public ratings keyed by exact catalogue identity, shared between lists and details."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from . import cinema_imdb

ROOT = cinema_imdb.INDEX.parent / "ratings-v1"
KEY = re.compile(r"(?:movie|tv):[1-9][0-9]{0,9}|tt[0-9]{7,9}")
_slots = asyncio.Semaphore(2)


def read(key, *, stale=False):
    if not KEY.fullmatch(key):
        return {}
    try:
        data = json.loads((ROOT / key).read_bytes())
        if data.get("expires", 0) + (6 * 86400 if stale else 0) > time.time():
            return data["row"]
    except (OSError, ValueError, KeyError):
        pass
    return {}


def save(key, row):
    imdb = row.get("imdb_id") or ""
    if not KEY.fullmatch(key) or not re.fullmatch(r"tt[0-9]{7,9}", imdb) or (key.startswith("tt") and key != imdb):
        return {}
    safe = {"imdb_id": imdb}
    db = row.get("douban") or {}
    if db.get("imdb_id") == imdb and 0 < (db.get("score") or 0) <= 10 and (db.get("votes") or 0) > 0:
        safe["douban"] = {k: db.get(k) for k in ("imdb_id", "score", "votes", "season")}
    ROOT.mkdir(parents=True, exist_ok=True)
    for dest in {key, imdb}:
        previous = read(dest, stale=True)
        if "douban" not in safe and previous.get("douban", {}).get("imdb_id") == imdb:
            return previous
    for dest in {key, imdb}:
        with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as f:
            ttl = 86400 if "douban" in safe else 1800
            f.write(json.dumps({"row": safe, "expires": time.time() + ttl}).encode())
        os.replace(f.name, ROOT / dest)
    return safe


def enrich(row):
    if row.get("kind") not in ("movie", "tv"):
        return row
    item = {k: v for k, v in row.items() if k not in ("score", "votes")}
    hit = read(f"{row['kind']}:{row['id']}", stale=True)
    if item.get("imdb_id") and hit.get("imdb_id") != item["imdb_id"]:
        hit = read(item["imdb_id"], stale=True)
    item.update(hit)
    rating = cinema_imdb.lookup(item.get("imdb_id"))
    if rating:
        item.update(imdb_score=rating[0], imdb_votes=rating[1])
    return item


async def batch(cat, keys):
    if not 1 <= len(keys) <= 20 or any(not KEY.fullmatch(k) for k in keys):
        raise ValueError("作品编号无效")
    async with _slots:
        rows = {k: read(k) for k in keys}
        missing = [k for k in rows if not rows[k]]
        if missing:
            result = await cat.call("rating_batch", keys=missing)
            for k in missing:
                rows[k] = save(k, result.get("rows", {}).get(k, {}))
    for row in rows.values():
        rating = cinema_imdb.lookup(row.get("imdb_id"))
        if rating:
            row.update(imdb_score=rating[0], imdb_votes=rating[1])
    return {"rows": rows}


_refreshing: set[str] = set()
_tasks: set[asyncio.Task] = set()


def refresh_page(cat, items):
    """Show last verified values immediately and refresh stale public entries off the response path."""
    keys = [f"{r['kind']}:{r['id']}" for r in items if r.get("kind") in ("movie", "tv") and r.get("imdb_id")]
    keys = [k for k in keys if k not in _refreshing and not read(k)][:20]
    if not keys:
        return
    _refreshing.update(keys)

    async def refill():
        try:
            await batch(cat, keys)
        except Exception:
            logging.getLogger(__name__).warning("片单评分刷新失败", exc_info=True)
        finally:
            _refreshing.difference_update(keys)

    task = asyncio.create_task(refill())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def refresh_library_douban(cat, items, *, max_keys: int = 20):
    """Warm missing Douban caches for Emby library items by IMDb ID off the response path."""
    raw_keys: list[str] = []
    seen: set[str] = set()
    for r in items:
        imdb = r.get("imdb_id") or ""
        if (
            isinstance(imdb, str)
            and imdb.startswith("tt")
            and KEY.fullmatch(imdb)
            and imdb not in seen
            and imdb not in _refreshing
            and not read(imdb)
        ):
            seen.add(imdb)
            raw_keys.append(imdb)
            if len(raw_keys) >= max_keys:
                break
    if not raw_keys:
        return
    _refreshing.update(raw_keys)

    async def refill():
        try:
            await batch(cat, raw_keys)
        except Exception:
            logging.getLogger(__name__).warning("片库豆瓣评分刷新失败", exc_info=True)
        finally:
            _refreshing.difference_update(raw_keys)

    task = asyncio.create_task(refill())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
