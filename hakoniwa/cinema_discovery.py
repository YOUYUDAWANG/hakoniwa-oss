"""影厅的作品目录。列表和作品元数据可缓存，提交时只认服务端核实的作品、季号和回执。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import statistics
import tempfile
import time
import unicodedata
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from . import cinema_imdb, cinema_media, cinema_ratings, clock


ANIME_REGIONS = {"JP": "日本", "CN": "中国", "US": "美国", "KR": "韩国", "FR": "法国", "GB": "英国", "CA": "加拿大"}
GENRES = {
    "movie": set("28 12 35 80 99 18 10751 14 36 27 10402 9648 10749 878 53 10752 37".split()),
    "tv": set("10759 35 80 99 18 10751 9648 10765 10768 37 10762".split()),
    "anime": set("恋爱 喜剧 搞笑 日常 治愈 校园 青春 科幻 奇幻 冒险 悬疑 推理 战斗 运动 音乐 机战 历史 百合 异世界".split()),
}


class DiscoveryError(Exception):
    pass


_cache: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
_inflight: dict[tuple, asyncio.Task] = {}
_bg_tasks: set[asyncio.Task] = set()
_CACHE_MAX = 1200
_DISK_ROOT = cinema_imdb.INDEX.parent / "discovery-v1"
_BGM_MATCH_ROOT = cinema_imdb.INDEX.parent / "bgm-match-v1"
_BGM_BUZZ_ROOT = cinema_imdb.INDEX.parent / "bgm-epbuzz-v1"
_SHARED_BGM_CLIENTS: dict[int, httpx.AsyncClient] = {}
_bgm_match_mem: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_bgm_warming: set[str] = set()
_bgm_warm_sem = asyncio.Semaphore(2)


def _norm_title(value: str | None) -> str:
    s = unicodedata.normalize("NFKC", value or "").casefold()
    return "".join(ch for ch in s if ch.isalnum())


def _bgm_match_key(title: str | None, original: str | None = None, year: int | str | None = None) -> str:
    base = f"{_norm_title(original)}|{_norm_title(title)}|{year or ''}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]


def bgm_subject_cached(title: str | None, original: str | None = None, year: int | str | None = None) -> dict[str, Any]:
    """Read cached Bangumi match for an Emby anime title without blocking."""
    if not (title or original):
        return {}
    key = _bgm_match_key(title, original, year)
    now = time.time()
    mem = _bgm_match_mem.get(key)
    if mem is not None:
        if mem[0] > now:
            _bgm_match_mem.move_to_end(key)
            return mem[1]
        _bgm_match_mem.pop(key, None)
    path = _BGM_MATCH_ROOT / f"{key}.json"
    try:
        blob = json.loads(path.read_bytes())
        if blob.get("expires", 0) > now and isinstance(blob.get("row"), dict):
            row = blob["row"]
            _bgm_match_mem[key] = (blob["expires"], row)
            if len(_bgm_match_mem) > 1000:
                _bgm_match_mem.popitem(last=False)
            return row
    except (OSError, ValueError, KeyError):
        pass
    return {}


def _save_bgm_match(key: str, row: dict[str, Any], ttl: float) -> None:
    exp = time.time() + ttl
    _bgm_match_mem[key] = (exp, row)
    if len(_bgm_match_mem) > 1000:
        _bgm_match_mem.popitem(last=False)
    try:
        _BGM_MATCH_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=_BGM_MATCH_ROOT, delete=False) as f:
            f.write(json.dumps({"expires": exp, "row": row}, ensure_ascii=False).encode("utf-8"))
        os.replace(f.name, _BGM_MATCH_ROOT / f"{key}.json")
    except OSError:
        pass


def _year_close(candidate: Any, expected: Any) -> bool:
    if not expected:
        return True
    try:
        return abs(int(str(candidate)[:4]) - int(str(expected)[:4])) <= 1
    except (TypeError, ValueError):
        return False


def _pick_bgm_candidate(items: list[dict[str, Any]], expected_titles: list[str], year: Any) -> dict[str, Any] | None:
    wanted = {_norm_title(t) for t in expected_titles if _norm_title(t)}
    if not wanted:
        return None
    best: tuple[int, int, dict[str, Any]] | None = None
    for row in items:
        if row.get("nsfw") or row.get("type") != 2:
            continue
        if not _year_close(row.get("date"), year):
            continue
        cand_titles = {_norm_title(row.get("name")), _norm_title(row.get("name_cn"))} - {""}
        exact = bool(cand_titles & wanted)
        prefix = any(
            (len(a) >= 4 and len(b) >= 4 and (a in b or b in a))
            for a in cand_titles
            for b in wanted
        )
        if not (exact or prefix):
            continue
        votes = int((row.get("rating") or {}).get("total") or 0)
        rank_tuple = (2 if exact else 1, votes)
        if best is None or rank_tuple > best[:2]:
            best = (*rank_tuple, row)
    if not best:
        return None
    hit = best[2]
    rating = hit.get("rating") or {}
    return {
        "id": int(hit["id"]),
        "score": float(rating.get("score") or 0),
        "votes": int(rating.get("total") or 0),
        "date": str(hit.get("date") or ""),
    }


async def bgm_subject_lookup(
    title: str | None,
    original: str | None = None,
    year: int | str | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Resolve an anime title to its Bangumi subject (id + score + votes), with 14-day disk cache."""
    if not (title or original):
        return {}
    key = _bgm_match_key(title, original, year)
    if transport is None:
        cached_row = bgm_subject_cached(title, original, year)
        if cached_row:
            return cached_row
    queries = list(dict.fromkeys(q.strip() for q in (original, title) if q and q.strip()))
    if not queries:
        return {}
    matched: dict[str, Any] = {}
    try:
        if transport is None:
            http = _shared_bgm_client()
            for q in queries:
                r = await http.post(
                    "search/subjects",
                    params={"limit": 10, "offset": 0},
                    json={"keyword": q, "sort": "match", "filter": {"type": [2], "nsfw": False}},
                )
                r.raise_for_status()
                hit = _pick_bgm_candidate(r.json().get("data") or [], queries, year)
                if hit:
                    matched = hit
                    break
        else:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=10,
                base_url="https://api.bgm.tv/v0/",
                headers={"User-Agent": "Hakoniwa-Cinema/2.0 (macOS)"},
            ) as http:
                for q in queries:
                    r = await http.post(
                        "search/subjects",
                        params={"limit": 10, "offset": 0},
                        json={"keyword": q, "sort": "match", "filter": {"type": [2], "nsfw": False}},
                    )
                    r.raise_for_status()
                    hit = _pick_bgm_candidate(r.json().get("data") or [], queries, year)
                    if hit:
                        matched = hit
                        break
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {}
    if transport is None:
        _save_bgm_match(key, matched, 14 * 86400 if matched else 6 * 3600)
    return matched


def warm_bgm_subjects(items: list[dict[str, Any]], *, transport: httpx.AsyncBaseTransport | None = None, limit: int = 12) -> None:
    """Warm missing Bangumi ratings for anime library items off the response path."""
    if transport is not None:
        return
    pending: list[tuple[str, str, str, Any]] = []
    for it in items:
        if not it.get("is_anime"):
            continue
        if "bangumi" in str(it.get("score") or "").lower():
            continue
        title = str(it.get("name") or "").strip()
        original = str(it.get("original") or "").strip()
        year = it.get("year")
        if not (title or original):
            continue
        key = _bgm_match_key(title, original, year)
        if key in _bgm_warming or bgm_subject_cached(title, original, year):
            continue
        _bgm_warming.add(key)
        pending.append((key, title, original, year))
        if len(pending) >= limit:
            break
    if not pending:
        return

    async def _run():
        try:
            for key, title, original, year in pending:
                async with _bgm_warm_sem:
                    await bgm_subject_lookup(title, original, year)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).debug("Bangumi 补分后台预热失败", exc_info=True)
        finally:
            for key, _, _, _ in pending:
                _bgm_warming.discard(key)

    task = asyncio.create_task(_run())
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


def compute_episode_buzz(raw_episodes: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Compute per-episode Bangumi discussion buzz and flag standout '热议集' spikes."""
    ep_comments: dict[int, int] = {}
    for row in raw_episodes:
        if row.get("type", 0) != 0:
            continue
        ep_raw = row.get("ep") if row.get("ep") is not None else row.get("sort")
        try:
            ep_num = int(ep_raw)
            comments = int(row.get("comment") or 0)
        except (TypeError, ValueError):
            continue
        if ep_num >= 1 and comments > 0:
            ep_comments[ep_num] = max(ep_comments.get(ep_num, 0), comments)
    if not ep_comments:
        return {}
    counts = sorted(ep_comments.values())
    median = statistics.median(counts) if len(counts) >= 4 else 0
    out: dict[int, dict[str, Any]] = {}
    for ep_num, comments in sorted(ep_comments.items()):
        is_hot = False
        if len(counts) >= 4 and median > 0:
            if comments >= max(40, median * 1.45) or (median < 30 and comments >= max(25, median * 1.7)):
                is_hot = True
        out[ep_num] = {"source": "bangumi", "comments": comments, "hot": is_hot}
    return out


async def bgm_episode_buzz(
    subject_id: int,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[int, dict[str, Any]]:
    """Fetch Bangumi episode comment counts and compute '热议集' markers (12h disk cache)."""
    if not isinstance(subject_id, int) or subject_id <= 0:
        return {}
    cache_path = _BGM_BUZZ_ROOT / f"{subject_id}.json"
    now = time.time()
    if transport is None:
        try:
            blob = json.loads(cache_path.read_bytes())
            if blob.get("expires", 0) > now and isinstance(blob.get("rows"), dict):
                return {int(k): v for k, v in blob["rows"].items()}
        except (OSError, ValueError, KeyError):
            pass
    try:
        if transport is None:
            http = _shared_bgm_client()
            r = await http.get("episodes", params={"subject_id": subject_id, "type": 0, "limit": 100, "offset": 0})
            r.raise_for_status()
            raw = r.json().get("data") or []
        else:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=10,
                base_url="https://api.bgm.tv/v0/",
                headers={"User-Agent": "Hakoniwa-Cinema/2.0 (macOS)"},
            ) as http:
                r = await http.get("episodes", params={"subject_id": subject_id, "type": 0, "limit": 100, "offset": 0})
                r.raise_for_status()
                raw = r.json().get("data") or []
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {}
    buzz = compute_episode_buzz(raw)
    if transport is None:
        try:
            _BGM_BUZZ_ROOT.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=_BGM_BUZZ_ROOT, delete=False) as f:
                f.write(json.dumps({"expires": now + 12 * 3600, "rows": {str(k): v for k, v in buzz.items()}}).encode("utf-8"))
            os.replace(f.name, cache_path)
        except OSError:
            pass
    return buzz


def _attach_season_avg_scores(seasons: list[dict[str, Any]] | None, ep_ratings: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    if not seasons or not ep_ratings:
        return seasons
    by_season: dict[int, list[float]] = {}
    for row in ep_ratings:
        s = row.get("season")
        sc = row.get("score")
        if isinstance(s, int) and isinstance(sc, (int, float)) and sc > 0:
            by_season.setdefault(s, []).append(float(sc))
    if not by_season:
        return seasons
    out = []
    for s in seasons:
        num = s.get("number")
        vals = by_season.get(num) if isinstance(num, int) else None
        if vals:
            out.append(s | {"avg_score": round(sum(vals) / len(vals), 1)})
        else:
            out.append(s)
    return out


def _shared_bgm_client() -> httpx.AsyncClient:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    existing = _SHARED_BGM_CLIENTS.get(loop_id)
    if existing is not None and not existing.is_closed:
        return existing
    if len(_SHARED_BGM_CLIENTS) > 4:
        _SHARED_BGM_CLIENTS.clear()
    client = httpx.AsyncClient(
        timeout=12,
        base_url="https://api.bgm.tv/v0/",
        headers={"User-Agent": "Hakoniwa-Cinema/2.0 (macOS)"},
        limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=60.0),
    )
    _SHARED_BGM_CLIENTS[loop_id] = client
    return client


def _disk_path(disk_key: str) -> Path:
    digest = hashlib.sha256(disk_key.encode()).hexdigest()
    return _DISK_ROOT / digest[:2] / f"{digest}.json"


def _disk_read(disk_key: str, max_age: float) -> tuple[float, dict] | None:
    try:
        raw = json.loads(_disk_path(disk_key).read_bytes())
        saved_at = float(raw.get("saved_at", 0))
        value = raw.get("value")
        age = time.time() - saved_at
        if isinstance(value, dict) and 0 <= age <= max_age:
            return time.monotonic() - age, value
    except (OSError, ValueError, TypeError):
        pass
    return None


def _disk_write(disk_key: str, value: dict) -> None:
    try:
        path = _disk_path(disk_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"saved_at": time.time(), "value": value}, ensure_ascii=False).encode()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(payload)
            tmp = f.name
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        pass


async def cached(key, ttl, fetch, *, fresh=False, disk_key: str | None = None, stale_ttl: float | None = None):
    now = time.monotonic()
    swr_window = stale_ttl if stale_ttl is not None else max(ttl * 6, 86400)
    at, data = _cache.get(key, (0.0, None))
    if data is None and disk_key and not fresh:
        disk_hit = _disk_read(disk_key, swr_window)
        if disk_hit is not None:
            at, data = disk_hit
            _cache[key] = (at, data)
            if len(_cache) > _CACHE_MAX:
                _cache.popitem(last=False)

    if not fresh and data is not None:
        age = now - at
        if age < ttl:
            _cache.move_to_end(key)
            return data
        if age < swr_window:
            # SWR：命中陈旧缓存立即 0ms 返回，后台静默单飞刷新，不阻塞用户点击
            _cache.move_to_end(key)
            if key not in _inflight:
                async def _bg():
                    try:
                        value = await fetch()
                        _cache[key] = (time.monotonic(), value)
                        if len(_cache) > _CACHE_MAX:
                            _cache.popitem(last=False)
                        if disk_key:
                            _disk_write(disk_key, value)
                    except Exception:  # noqa: BLE001
                        logging.getLogger(__name__).debug("cinema_discovery SWR refresh failed", exc_info=True)
                    finally:
                        _inflight.pop(key, None)
                t = asyncio.create_task(_bg())
                _inflight[key] = t
                _bg_tasks.add(t)
                t.add_done_callback(_bg_tasks.discard)
            return data

    async def run():
        try:
            value = await fetch()
            _cache[key] = (time.monotonic(), value)
            if len(_cache) > _CACHE_MAX:
                _cache.popitem(last=False)
            if disk_key:
                _disk_write(disk_key, value)
            return value
        finally:
            _inflight.pop(key, None)

    if key not in _inflight:
        _inflight[key] = asyncio.create_task(run())
    return await asyncio.shield(_inflight[key])


def image(raw):
    imgs = raw.get("images") or {}
    url = (imgs.get("large") or imgs.get("common") or imgs.get("medium") or "").replace("http://lain.bgm.tv/", "https://lain.bgm.tv/")
    return url if url.startswith("https://lain.bgm.tv/") else ""


def anime(row):
    return {
        "kind": "anime", "id": row["id"], "title": row.get("name_cn") or row.get("name") or "",
        "original": row.get("name") or "", "poster": image(row), "date": row.get("date") or "",
        "overview": (row.get("summary") or "")[:2400], "platform": row.get("platform") or "",
        "count": row.get("eps") or row.get("total_episodes") or 0,
        "score": (row.get("rating") or {}).get("score") or 0, "votes": (row.get("rating") or {}).get("total") or 0,
    }


class Catalogue:
    def __init__(self, media, transport=None):
        self.media = media
        self.transport = transport
        self.scope = (transport, media.transport)

    @asynccontextmanager
    async def http(self):
        if self.transport is None:
            yield _shared_bgm_client()
        else:
            async with httpx.AsyncClient(transport=self.transport, timeout=12, base_url="https://api.bgm.tv/v0/",
                                         headers={"User-Agent": "Hakoniwa-Cinema/2.0 (macOS)"}) as client:
                yield client

    def _disk_key(self, *parts: Any) -> str | None:
        if self.transport is not None or self.media.transport is not None:
            return None
        return "|".join(str(p) for p in parts)

    async def call(self, op, **kwargs):
        try:
            out = await self.media.call(op, **kwargs)
        except cinema_media.CinemaMediaError as exc:
            raise DiscoveryError("暂时连不上影视资料库，请稍后重试") from exc
        if not isinstance(out, dict) or out.get("error"):
            raise DiscoveryError("暂时读不到作品资料，请稍后重试")
        return out

    async def browse(self, kind, sort, page, year=0, quarter=0, query="", fresh=False, genre="", country="", decade=0,
                     language="", animation=False):
        if (kind not in {"movie", "tv", "anime"} or sort not in {"hot", "rated", "rating_asc", "date_desc", "date_asc"} or not 1 <= page <= 500
                or (year and not 1900 <= year <= clock.today().year + 1) or not 0 <= quarter <= 4
                or (quarter and (not year or kind != "anime"))
                or (decade and (year or decade % 10 or not 1900 <= decade <= clock.today().year))
                or (genre and genre not in GENRES[kind])
                or (country and (len(country) != 2 or not country.isascii() or not country.isalpha()
                                 or not country.isupper() or (kind == "anime" and country not in ANIME_REGIONS)))
                or (language and (len(language) != 2 or not language.isascii() or not language.isalpha()
                                  or not language.islower()))
                or (kind == "anime" and (language or animation))
                or (kind != "anime" and query.strip() and (genre or country or decade or year or language or animation))):
            raise ValueError("片单筛选条件无效")
        query = query.strip()[:80]

        async def fetch():
            if kind != "anime":
                return await self.call("browse", kind=kind, sort=sort, page=page, query=query,
                                       genre=genre, country=country, year=year, decade=decade,
                                       language=language, animation=animation)
            filters: dict[str, Any] = {"type": [2], "nsfw": False}
            tags = [tag for tag in (genre, ANIME_REGIONS.get(country)) if tag]
            if tags:
                filters["tag"] = tags
            if decade:
                filters["air_date"] = [f">={decade}-01-01", f"<{decade + 10}-01-01"]
            if year:
                start = (quarter - 1) * 3 + 1 if quarter else 1
                end = f"{year + 1}-01" if quarter in (0, 4) else f"{year}-{start + 3:02}"
                filters["air_date"] = [f">={year}-{start:02}-01", f"<{end}-01"]
            is_rating_sort = sort in ("rated", "rating_asc")
            if is_rating_sort and not query:
                # Bangumi 的 rank=0 代表未上榜，按排名排序时会排在第一位。
                filters["rank"] = [">0"]
            async with self.http() as http:
                try:
                    r = await http.post("search/subjects", params={"limit": 20, "offset": (page - 1) * 20},
                                        json={"keyword": query, "sort": "match" if query else "rank" if is_rating_sort else "heat",
                                              "filter": filters})
                    r.raise_for_status()
                    raw = r.json()
                    items = [anime(x) for x in raw["data"] if not x.get("nsfw") and x.get("type") == 2]
                    if sort == "rating_asc":
                        items.sort(key=lambda x: (x["score"] <= 0, x["score"]))
                    elif sort == "date_desc":
                        items.sort(key=lambda x: x["date"] or "", reverse=True)
                        items.sort(key=lambda x: not x["date"])
                    elif sort == "date_asc":
                        items.sort(key=lambda x: (not x["date"], x["date"] or "9999-99-99"))
                    return {"items": items,
                            "more": page * 20 < raw["total"] and page < 500}
                except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
                    raise DiscoveryError("暂时读不到 Bangumi 片单") from exc

        return await cached(
            (*self.scope, kind, sort, page, year, quarter, query, genre, country, decade, language, animation),
            10800,
            fetch,
            fresh=fresh,
            disk_key=self._disk_key("browse", kind, sort, page, year, quarter, query, genre, country, decade, language, animation) if not query else None,
            stale_ttl=7 * 86400,
        )

    async def anime_info(self, sid):
        async with self.http() as http:
            async def read(suffix):
                try:
                    r = await http.get(f"subjects/{sid}{suffix}")
                    r.raise_for_status()
                    return r.json()
                except (httpx.HTTPError, ValueError) as exc:
                    if suffix:
                        return []
                    raise DiscoveryError("暂时读不到 Bangumi 条目") from exc

            async def regular_count():
                # TV 正片与特典分开计数。连载时的已录入集数不能代替计划集数。
                try:
                    r = await http.get("episodes", params={"subject_id": sid, "type": 0, "limit": 1})
                    r.raise_for_status()
                    return int(r.json()["total"])
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    return 0

            row, persons, roles, regular = await asyncio.gather(
                read(""), read("/persons"), read("/characters"), regular_count())
        if row.get("id") != sid or row.get("nsfw") or row.get("type") != 2:
            raise DiscoveryError("无法核对这部动画")
        data = anime(row)
        data["genres"] = [g["name"] for g in (row.get("tags") or [])[:5] if g.get("name")]
        staff = [{"id": x.get("id"), "name": x["name"], "role": x["relation"], "image": image(x)}
                 for x in persons if x.get("relation") in {"导演", "总导演", "原作", "系列构成", "动画制作"}]
        staff.sort(key=lambda x: "导演" not in x["role"])
        actors = [{"id": a.get("id"), "name": a["name"], "role": "配音 · " + x["name"], "image": image(a) or image(x)}
                  for x in roles for a in (x.get("actors") or []) if a.get("name")]
        data["people"] = staff[:6] + actors[:16]
        return data | {"regular_count": regular}

    async def person(self, kind, sid):
        if kind not in ("person", "voice") or not 0 < sid < 2**31:
            raise ValueError("人物编号无效")

        async def fetch():
            if kind == "person":
                data = await self.call("filmography", tid=sid)
                if data.get("id") != sid or not isinstance(data.get("works"), list):
                    raise DiscoveryError("人物编号不匹配")
                return data
            async with self.http() as http:
                async def read(suffix):
                    r = await http.get(f"persons/{sid}{suffix}")
                    if suffix and r.status_code == 404:
                        return []
                    r.raise_for_status()
                    return r.json()
                try:
                    person, staff, cast = await asyncio.gather(read(""), read("/subjects"), read("/characters"))
                except (httpx.HTTPError, ValueError) as exc:
                    raise DiscoveryError("暂时读不到 Bangumi 人物资料") from exc
            if person.get("id") != sid or person.get("locked"):
                raise DiscoveryError("无法核对人物")
            works = {}
            for rows, actor in ((cast, True), (staff, False)):
                for row in rows:
                    prefix = "subject_" if actor else ""
                    tid = row.get(prefix + "id")
                    name = row.get(prefix + "name_cn") or row.get(prefix + "name")
                    if not tid or not name or row.get(prefix + "type") != 2 or row.get("nsfw"):
                        continue
                    item = works.setdefault(tid, {"id": tid, "kind": "anime", "title": name, "roles": [],
                        "poster": f"https://api.bgm.tv/v0/subjects/{tid}/image?type=medium"})
                    role = "配音" if actor else row.get("staff") or "制作"
                    if role not in item["roles"]:
                        item["roles"].append(role)
                    if actor:
                        item["platform"] = row.get("name") or "配音"
                    elif (row.get("image") or "").startswith("https://lain.bgm.tv/"):
                        item["poster"] = row["image"]
            return {"id": sid, "name": person["name"], "image": image(person),
                    "bio": (person.get("summary") or "")[:3200], "works": list(works.values())}

        return await cached(
            (*self.scope, kind, sid),
            21600,
            fetch,
            disk_key=self._disk_key("person", kind, sid),
            stale_ttl=14 * 86400,
        )

    async def profile(self, sid, fresh=False):
        if not 0 < sid < 2**31:
            raise ValueError("作品编号无效")
        return await cached(
            (*self.scope, "profile", sid),
            86400,
            lambda: self.anime_info(sid),
            fresh=fresh,
            disk_key=self._disk_key("profile", sid),
            stale_ttl=14 * 86400,
        )

    async def animated_detail(self, sid):
        data = await self.profile(sid)
        regular = data["regular_count"]
        buzz_task = asyncio.create_task(bgm_episode_buzz(sid, transport=self.transport))
        try:
            subject = {k: data[k] for k in ("title", "original", "date", "platform", "count")}
            match = await self.call("match_anime", subject=subject | {"regular_count": regular})
        except DiscoveryError:
            buzz_task.cancel()
            return data | {"blocked": "暂时无法核对片库编号，请刷新详情"}
        try:
            buzz_map = await buzz_task
        except Exception:  # noqa: BLE001
            buzz_map = {}
        buzz_list = [{"episode": ep, **info} for ep, info in sorted(buzz_map.items())] if buzz_map else []
        if not match.get("tmdb_id"):
            if match.get("related_id"):
                extra = {"episode_buzz": buzz_list} if buzz_list else {}
                return data | extra | {"related_id": match["related_id"], "related_title": match["related_title"],
                                       "blocked": "片库的分季或播出信息与 Bangumi 不一致，请核对对应剧集。"}
            extra = {"episode_buzz": buzz_list} if buzz_list else {}
            return data | extra | {"blocked": "未确认对应剧集，请按片名选择作品。"}
        merged = data | match
        if buzz_list:
            merged["episode_buzz"] = buzz_list
        if merged.get("target_kind") == "tv":
            imdb_id = merged.get("imdb_id")
            if not imdb_id and merged.get("tmdb_id"):
                imdb_id = cinema_ratings.read(f"tv:{merged['tmdb_id']}", stale=True).get("imdb_id")
                if imdb_id:
                    merged["imdb_id"] = imdb_id
            if imdb_id:
                season_filter = None
                seasons = merged.get("seasons") or []
                if len(seasons) == 1 and isinstance(seasons[0].get("number"), int):
                    season_filter = seasons[0]["number"]
                ep_ratings = cinema_imdb.series_episodes(imdb_id, season=season_filter)
                if ep_ratings:
                    merged["episode_ratings"] = ep_ratings
                    merged["seasons"] = _attach_season_avg_scores(seasons, ep_ratings)
        return merged

    async def detail(self, kind, sid, *, fresh=False):
        if not 0 < sid < 2**31 or kind not in {"movie", "tv", "anime"}:
            raise ValueError("作品编号无效")

        async def fetch():
            if kind == "anime":
                return await self.animated_detail(sid)
            if self.media.transport is None:
                cinema_imdb.warm()
            row = await self.call("discover_title", kind=kind, tid=sid)
            if row.get("kind") != kind or row.get("id") != sid:
                raise DiscoveryError("作品编号不匹配")
            rating = cinema_imdb.lookup(row.get("imdb_id"))
            if rating:
                row = row | {"imdb_score": rating[0], "imdb_votes": rating[1]}
            if kind == "tv" and row.get("imdb_id"):
                ep_ratings = cinema_imdb.series_episodes(row.get("imdb_id"))
                if ep_ratings:
                    row = row | {
                        "episode_ratings": ep_ratings,
                        "seasons": _attach_season_avg_scores(row.get("seasons"), ep_ratings),
                    }
            return row | {"tmdb_id": sid, "target_kind": kind}

        return await cached(
            (*self.scope, kind, sid),
            300,
            fetch,
            fresh=fresh,
            disk_key=self._disk_key("detail", kind, sid),
            stale_ttl=7 * 86400,
        )

    async def act(self, data, number, action, pool, owner):
        def stop(message):
            return {"ok": False, "status": "unavailable", "message": message}

        tid = data.get("tmdb_id")
        kind = data.get("target_kind")
        if not tid or data.get("blocked") or kind not in ("movie", "tv"):
            return stop(data.get("blocked") or "无法确认作品")
        season = next((s for s in data.get("seasons", []) if s["number"] == number), None)
        if (kind == "movie" and (number or action == "follow")) or (kind == "tv" and not season):
            return stop("无法核对指定季数")
        title = data.get("target_title") or data["title"]
        if action == "follow":
            result = await self.call("subscribe", title=title, tmdb_id=tid, season=number)
            if (not result.get("ok") or result.get("tmdb_id") != tid or result.get("season") != number
                    or not result.get("subscribe_id")):
                return stop("没有收到对应季的追番回执，请先核对订阅")
            async with pool.acquire() as conn:
                await cinema_media.record_subscription(conn, owner, clock.today(), result=result)
            return {"ok": True, "status": "following", "message": f"已追第 {number} 季，将按同版中字补集"}
        if action != "save":
            raise ValueError("操作无效")
        if season and season.get("ongoing"):
            return stop("本季还在连载或尚未确认播完，可按同版中字追更")
        if season and not 0 < season.get("count", 0) <= 20000:
            return stop("本季集数待确认")
        label = f"{title} 第{number}季 全{season['count']}集" if season else f"{title} ({data['date'][:4]})"
        row = await pool.fetchrow(
            """INSERT INTO cinema_media_jobs(owner,title,kind,status,message,day,tmdb_id,target_kind,season_no,episode_count,check_after)
               VALUES ($1,$2,'探索入库','queued','已排队，后台查找中字版',$3,$4,$5,$6,$7,now())
               ON CONFLICT (target_kind,tmdb_id,season_no) WHERE target_kind IS NOT NULL
               AND status IN ('queued','searching','waiting','checking','submitted')
               DO UPDATE SET title=cinema_media_jobs.title RETURNING id,status,message""",
            owner, label[:300], clock.today(), tid, kind, number, season["count"] if season else 0)
        return {"ok": True, "status": row["status"], "job_id": row["id"], "message": row["message"]}


async def process_one(pool, media):
    # A lost worker may have submitted to 115. Reconcile before considering another search.
    row = await pool.fetchrow(
        """WITH due AS (
             SELECT id,status FROM cinema_media_jobs WHERE check_after <= now() AND target_kind IS NOT NULL
             AND status IN ('queued','waiting','checking','searching','submitted')
             ORDER BY check_after,id LIMIT 1 FOR UPDATE SKIP LOCKED)
           UPDATE cinema_media_jobs j SET updated_at=now(), check_after=now()+interval '5 minutes',
             status=CASE WHEN due.status IN ('queued','waiting') THEN 'searching' ELSE 'checking' END,
             message=CASE WHEN due.status IN ('queued','waiting') THEN '正在查找中字版' ELSE '正在核对入库状态' END
           FROM due WHERE j.id=due.id RETURNING j.*,due.status AS previous""")
    if not row:
        return False
    args = dict(kind=row["target_kind"], tid=row["tmdb_id"], season=row["season_no"])
    status, message, delay = "checking", "提交结果待核对，不重复提交", 60
    log = logging.getLogger(__name__)
    save_err = ""
    if row["status"] == "searching":
        try:
            result = await media.call("discover_save", **args)
        except cinema_media.CinemaMediaError as exc:
            save_err = cinema_media.scrub_sensitive_text(exc, fallback=type(exc).__name__)
            log.warning("cinema discovery save job=%s %s/%s S%s: %s", row["id"], args["kind"], args["tid"], args["season"], save_err)
            result = {}
        if result.get("status") == "submitted" and result.get("ok") is True:
            status, delay = "submitted", 30
            message = cinema_media.scrub_sensitive_text(result.get("message"), fallback="已提交") + " · 等待整理"
        elif result.get("status") == "waiting":
            detail = cinema_media.scrub_sensitive_text(result.get("message"), fallback="")
            raw_wait = result.get("retry_after")
            custom_delay = int(raw_wait) if isinstance(raw_wait, (int, float)) and raw_wait >= 300 else None
            delay = min(14 * 86400, custom_delay) if custom_delay is not None else 21600
            status = "waiting"
            message = detail if (custom_delay is not None and detail) else ((detail or "暂未找到合适的中字版") + "；6 小时后自动再找")
        elif result.get("status") == "unavailable":
            status, message, delay = "failed", cinema_media.scrub_sensitive_text(result.get("message"), fallback="无法核对作品"), None
    if status == "checking" or status == "failed":
        try:
            check = await media.call("discover_status", **args, count=row["episode_count"])
        except cinema_media.CinemaMediaError as exc:
            log.warning("cinema discovery status job=%s %s/%s S%s: %s", row["id"], args["kind"], args["tid"], args["season"], cinema_media.scrub_sensitive_text(exc, fallback=type(exc).__name__))
            check = {}
        if check.get("present") is True:
            status, message, delay = "in_library", "已核实入库", None
        elif check.get("submitted") is True:
            status, message, delay = "submitted", "已提交，等待片库同步", 120
        elif check.get("pending") is True:
            status, message, delay = "checking", "等待确认 115 回执，未重复提交", 300
        elif (status == "checking" and check.get("pending") is False and check.get("submitted") is False
              and check.get("present") is False and row["previous"] != "submitted"):
            # The media service persists its reservation before making any external request.
            detail = f"查找脚本异常（{save_err[:60]}），稍后重新查找" if save_err and "退出" in save_err else "未发现提交记录，稍后重新查找"
            status, message, delay = "waiting", detail, 900
    await pool.execute(
        """UPDATE cinema_media_jobs SET status=$2,message=$3,updated_at=now(),
                check_after=now()+$4::double precision*interval '1 second'
           WHERE id=$1 AND updated_at=$5 AND status=$6""",
        row["id"], status, message, delay, row["updated_at"], row["status"])
    return True


_DRAIN_LIMIT = 2
_drain_active = 0


async def drain_queue(pool, settings):
    """Process already due jobs only, bounded to 2 concurrent workers to prevent SSH/source storms."""
    global _drain_active
    if _drain_active >= _DRAIN_LIMIT:
        return
    _drain_active += 1
    media = cinema_media.Client(settings)
    try:
        while await process_one(pool, media):
            pass
    except Exception as exc:
        logging.getLogger(__name__).warning("cinema discovery queue: %s", type(exc).__name__)
    finally:
        _drain_active = max(0, _drain_active - 1)


def dispatch(brain):
    if getattr(brain.settings, "cinema_media_ssh", "") and brain.spawn:
        brain.spawn(drain_queue, brain.pool, brain.settings)
