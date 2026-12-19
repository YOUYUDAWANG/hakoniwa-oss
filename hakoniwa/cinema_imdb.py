"""IMDb non-commercial title.ratings & title.episode, daily local indexes for a private cinema."""
from __future__ import annotations

import asyncio
import bisect
import gzip
import logging
import mmap
import os
import re
import struct
import tempfile
import time
from pathlib import Path

import httpx

URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
EPISODE_URL = "https://datasets.imdbws.com/title.episode.tsv.gz"
INDEX = Path.home() / ".cache/hakoniwa/imdb-ratings-v1"
EPISODE_INDEX = Path.home() / ".cache/hakoniwa/imdb-episodes-v1"
ROW = struct.Struct(">IBI")
# (parent_tid, season, episode, ep_tid, score_x10, votes)
EP_ROW = struct.Struct(">IHHIBI")
MIN_EPISODE_VOTES = 20
_TT_RE = re.compile(r"tt[0-9]{7,9}")
_current: mmap.mmap | None = None
_ep_current: mmap.mmap | None = None
_next_check = 0.0
_task: asyncio.Task | None = None


def build(source, dest):
    if source.readline().strip() != b"tconst\taverageRating\tnumVotes":
        raise ValueError("unexpected IMDb header")
    rows = []
    for line in source:
        key, score, votes = line.split()
        if not key.startswith(b"tt") or not 0 < float(score) <= 10:
            raise ValueError("invalid IMDb row")
        rows.append(ROW.pack(int(key[2:]), round(float(score) * 10), int(votes)))
    rows.sort()
    dest.writelines(rows)
    return len(rows)


def _ratings_map_from_index(path: Path) -> dict[int, tuple[int, int]]:
    out: dict[int, tuple[int, int]] = {}
    raw = path.read_bytes()
    if not raw or len(raw) % ROW.size:
        raise ValueError("invalid IMDb index")
    for tid, score, votes in ROW.iter_unpack(raw):
        if votes:
            out[tid] = (score, votes)
    return out


def build_episodes(source, dest, ratings_map: dict[int, tuple[int, int]]):
    if source.readline().strip() != b"tconst\tparentTconst\tseasonNumber\tepisodeNumber":
        raise ValueError("unexpected IMDb episode header")
    rows = []
    for line in source:
        parts = line.split()
        if len(parts) != 4:
            continue
        ep_key, parent_key, season_b, ep_b = parts
        if (
            not ep_key.startswith(b"tt")
            or not parent_key.startswith(b"tt")
            or season_b == b"\\N"
            or ep_b == b"\\N"
        ):
            continue
        try:
            ep_tid = int(ep_key[2:])
            rating = ratings_map.get(ep_tid)
            if not rating:
                continue
            parent_tid = int(parent_key[2:])
            season = int(season_b)
            episode = int(ep_b)
        except ValueError:
            continue
        if not (1 <= season <= 65535 and 1 <= episode <= 65535):
            continue
        score_x10, votes = rating
        if votes <= 0:
            continue
        rows.append(EP_ROW.pack(parent_tid, season, episode, ep_tid, score_x10, votes))
    rows.sort()
    dest.writelines(rows)
    return len(rows)


def _refresh_episodes(ratings_map: dict[int, tuple[int, int]]):
    EPISODE_INDEX.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=EPISODE_INDEX.parent) as directory:
        target = Path(directory) / "episodes"
        with httpx.stream("GET", EPISODE_URL, timeout=90) as response, tempfile.TemporaryFile() as compressed:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                compressed.write(chunk)
            compressed.seek(0)
            with gzip.GzipFile(fileobj=compressed) as source, target.open("wb") as dest:
                if build_episodes(source, dest, ratings_map) < 100000:
                    raise ValueError("incomplete IMDb episodes")
        os.replace(target, EPISODE_INDEX)


def refresh():
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=INDEX.parent) as directory:
        target = Path(directory) / "index"
        with httpx.stream("GET", URL, timeout=45) as response, tempfile.TemporaryFile() as compressed:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                compressed.write(chunk)
            compressed.seek(0)
            with gzip.GzipFile(fileobj=compressed) as source, target.open("wb") as dest:
                if build(source, dest) < 1000000:
                    raise ValueError("incomplete IMDb ratings")
        os.replace(target, INDEX)
    try:
        ratings_map = _ratings_map_from_index(INDEX)
        _refresh_episodes(ratings_map)
    except Exception:
        logging.getLogger(__name__).warning("IMDb 单集索引更新失败，保留已有索引", exc_info=True)


def refresh_episodes_only():
    if not INDEX.exists():
        refresh()
        return
    ratings_map = _ratings_map_from_index(INDEX)
    _refresh_episodes(ratings_map)


def read_index():
    with INDEX.open("rb") as f:
        if not INDEX.stat().st_size or INDEX.stat().st_size % ROW.size:
            raise ValueError("invalid IMDb index")
        return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)


def read_episode_index():
    with EPISODE_INDEX.open("rb") as f:
        if not EPISODE_INDEX.stat().st_size or EPISODE_INDEX.stat().st_size % EP_ROW.size:
            raise ValueError("invalid IMDb episode index")
        return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)


async def _update():
    global _current, _ep_current, _next_check
    try:
        now = time.time()
        need_ratings = True
        if INDEX.exists():
            _current = await asyncio.to_thread(read_index)
            if now - INDEX.stat().st_mtime < 86400:
                need_ratings = False
        need_episodes = True
        if EPISODE_INDEX.exists():
            try:
                _ep_current = await asyncio.to_thread(read_episode_index)
                if now - EPISODE_INDEX.stat().st_mtime < 86400:
                    need_episodes = False
            except ValueError:
                _ep_current = None
        if need_ratings:
            await asyncio.to_thread(refresh)
            _current = await asyncio.to_thread(read_index)
            if EPISODE_INDEX.exists():
                _ep_current = await asyncio.to_thread(read_episode_index)
        elif need_episodes:
            await asyncio.to_thread(refresh_episodes_only)
            if EPISODE_INDEX.exists():
                _ep_current = await asyncio.to_thread(read_episode_index)
    except Exception:
        logging.getLogger(__name__).warning("IMDb 评分表更新失败，保留已有评分", exc_info=True)
    finally:
        _next_check = time.monotonic() + 3600


def warm():
    global _task
    if time.monotonic() >= _next_check and (_task is None or _task.done()):
        _task = asyncio.create_task(_update())


def _format_tt(tid: int) -> str:
    return f"tt{tid:07d}"


def lookup(key):
    data = _current
    if data is None or not isinstance(key, str) or not _TT_RE.fullmatch(key):
        return None
    tid = int(key[2:])
    count = len(data) // ROW.size
    pos = bisect.bisect_left(range(count), tid, key=lambda i: ROW.unpack_from(data, i * ROW.size)[0])
    if pos < count:
        found, score, votes = ROW.unpack_from(data, pos * ROW.size)
        if found == tid and votes:
            return score / 10, votes
    return None


def lookup_episode(
    series_imdb_id: str | None,
    season: int | None,
    episode: int | None,
    *,
    ep_imdb_id: str | None = None,
    min_votes: int = MIN_EPISODE_VOTES,
) -> dict | None:
    """Look up a single episode's IMDb rating by its own ttID or (series ttID, S, E)."""
    if isinstance(ep_imdb_id, str) and _TT_RE.fullmatch(ep_imdb_id):
        hit = lookup(ep_imdb_id)
        if hit and hit[1] >= min_votes:
            return {"source": "imdb", "score": hit[0], "votes": hit[1], "imdb_id": ep_imdb_id}
    data = _ep_current
    if (
        data is None
        or not isinstance(series_imdb_id, str)
        or not _TT_RE.fullmatch(series_imdb_id)
        or not isinstance(season, int)
        or not isinstance(episode, int)
        or not (1 <= season <= 65535 and 1 <= episode <= 65535)
    ):
        return None
    parent_tid = int(series_imdb_id[2:])
    count = len(data) // EP_ROW.size
    target = (parent_tid, season, episode)
    pos = bisect.bisect_left(
        range(count),
        target,
        key=lambda i: EP_ROW.unpack_from(data, i * EP_ROW.size)[:3],
    )
    best: tuple[int, int, int] | None = None  # (votes, score_x10, ep_tid)
    while pos < count:
        p, s, e, ep_tid, score_x10, votes = EP_ROW.unpack_from(data, pos * EP_ROW.size)
        if (p, s, e) != target:
            break
        if votes >= min_votes and (best is None or votes > best[0]):
            best = (votes, score_x10, ep_tid)
        pos += 1
    if not best:
        return None
    votes, score_x10, ep_tid = best
    return {"source": "imdb", "score": score_x10 / 10, "votes": votes, "imdb_id": _format_tt(ep_tid)}


def series_episodes(
    series_imdb_id: str | None,
    *,
    season: int | None = None,
    min_votes: int = MIN_EPISODE_VOTES,
) -> list[dict]:
    """Return all rated episodes for a series (or a single season), ordered by (season, episode)."""
    data = _ep_current
    if data is None or not isinstance(series_imdb_id, str) or not _TT_RE.fullmatch(series_imdb_id):
        return []
    parent_tid = int(series_imdb_id[2:])
    start_season = season if isinstance(season, int) and season >= 1 else 1
    count = len(data) // EP_ROW.size
    pos = bisect.bisect_left(
        range(count),
        (parent_tid, start_season, 0),
        key=lambda i: EP_ROW.unpack_from(data, i * EP_ROW.size)[:3],
    )
    dedup: dict[tuple[int, int], tuple[int, int, int]] = {}
    while pos < count:
        p, s, e, ep_tid, score_x10, votes = EP_ROW.unpack_from(data, pos * EP_ROW.size)
        if p != parent_tid:
            break
        if season is not None and s != season:
            break
        if votes >= min_votes:
            prev = dedup.get((s, e))
            if prev is None or votes > prev[0]:
                dedup[(s, e)] = (votes, score_x10, ep_tid)
        pos += 1
    return [
        {
            "season": s,
            "episode": e,
            "score": score_x10 / 10,
            "votes": votes,
            "imdb_id": _format_tt(ep_tid),
        }
        for (s, e), (votes, score_x10, ep_tid) in sorted(dedup.items())
    ]


def library_score(item, existing):
    rating = lookup((item.get("ProviderIds") or {}).get("Imdb"))
    if not rating:
        return existing
    score, votes = rating
    parts = [s.strip() for s in existing.split("·") if s.strip() and not s.strip().lower().startswith("imdb ")]
    return " · ".join([f"IMDb {score:.1f}（{votes:,} 人）", *parts])
