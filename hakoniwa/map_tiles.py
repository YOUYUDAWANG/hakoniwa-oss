"""同源认证地理瓦片代理（/api/map/tiles/{z}/{x}/{y}.png）。

仅向已认证的箱庭会话提供匿名公开地理瓦片（OpenStreetMap），具备：
1. 严格坐标边界校验（z 1..19，x/y 落在 0..2^z-1）；
2. 合规 User-Agent 与同源 Referer，零透传用户 Cookie、IP、对话或位置信息；
3. 上游阻断探测（拒绝 x-blocked 响应与非 PNG 假图），异常时明确返回 502 触发前端离线网格回退；
4. 内存 LRU + 本地临时目录双级缓存 + 并发单飞合并，减少重复上游请求。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import os
from pathlib import Path
import tempfile
import time
from typing import Any

import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock, http_core, review_footprints

TILE_MIN_Z = 1
TILE_MAX_Z = 19
TILE_MAX_BYTES = 512 * 1024
TILE_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TILE_USER_AGENT = "Hakoniwa/1.0 (personal-map; +https://hakoniwa.example.com)"
TILE_REFERER = "https://hakoniwa.example.com/"
TILE_UPSTREAM_TEMPLATE = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

MEM_CACHE_MAX = 512
DISK_CACHE_TTL_S = 7 * 86400
DISK_CACHE_MAX_FILES = 1500
UPSTREAM_CONCURRENCY = 6

_mem_cache: OrderedDict[tuple[int, int, int], tuple[float, bytes]] = OrderedDict()
_inflight: dict[tuple[int, int, int], asyncio.Task[bytes | None]] = {}
_sem: asyncio.Semaphore | None = None
_last_prune_ts = 0.0


def _cache_dir() -> Path:
    base = os.environ.get("HAKONIWA_MAP_TILE_CACHE_DIR", "").strip()
    if base:
        return Path(base)
    return Path(tempfile.gettempdir()) / "hakoniwa-map-tiles"


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(UPSTREAM_CONCURRENCY)
    return _sem


def _mem_get(key: tuple[int, int, int], now: float) -> bytes | None:
    hit = _mem_cache.get(key)
    if hit is None:
        return None
    ts, data = hit
    if now - ts > DISK_CACHE_TTL_S:
        _mem_cache.pop(key, None)
        return None
    _mem_cache.move_to_end(key)
    return data


def _mem_put(key: tuple[int, int, int], data: bytes, now: float) -> None:
    _mem_cache[key] = (now, data)
    _mem_cache.move_to_end(key)
    while len(_mem_cache) > MEM_CACHE_MAX:
        _mem_cache.popitem(last=False)


def _disk_path(key: tuple[int, int, int]) -> Path:
    z, x, y = key
    return _cache_dir() / str(z) / f"{x}_{y}.png"


def _disk_get(key: tuple[int, int, int], now: float) -> bytes | None:
    path = _disk_path(key)
    try:
        st = path.stat()
        if now - st.st_mtime > DISK_CACHE_TTL_S:
            path.unlink(missing_ok=True)
            return None
        data = path.read_bytes()
        if data.startswith(TILE_PNG_MAGIC) and len(data) <= TILE_MAX_BYTES:
            return data
    except OSError:
        return None
    return None


def _prune_disk_if_needed(now: float) -> None:
    global _last_prune_ts
    if now - _last_prune_ts < 300:
        return
    _last_prune_ts = now
    root = _cache_dir()
    if not root.exists():
        return
    try:
        files = []
        for p in root.rglob("*.png"):
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            if now - mt > DISK_CACHE_TTL_S:
                p.unlink(missing_ok=True)
            else:
                files.append((mt, p))
        if len(files) > DISK_CACHE_MAX_FILES:
            files.sort(key=lambda item: item[0])
            for _, old in files[: len(files) - DISK_CACHE_MAX_FILES]:
                old.unlink(missing_ok=True)
    except OSError:
        return


def _disk_put(key: tuple[int, int, int], data: bytes, now: float) -> None:
    path = _disk_path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".tmp.{os.getpid()}.{time.monotonic_ns()}")
        tmp.write_bytes(data)
        tmp.replace(path)
        _prune_disk_if_needed(now)
    except OSError:
        return


def clear_cache_for_tests() -> None:
    _mem_cache.clear()
    _inflight.clear()


def _valid_png_response(resp: httpx.Response) -> bytes | None:
    if resp.status_code != 200:
        return None
    if resp.headers.get("x-blocked"):
        return None
    ctype = str(resp.headers.get("content-type") or "").lower()
    if not ctype.startswith("image/png"):
        return None
    data = resp.content
    if not data or len(data) > TILE_MAX_BYTES or not data.startswith(TILE_PNG_MAGIC):
        return None
    return data


async def _fetch_upstream(z: int, x: int, y: int) -> bytes | None:
    url = TILE_UPSTREAM_TEMPLATE.format(z=z, x=x, y=y)
    transport = getattr(http_core.state, "map_tile_transport", None)
    headers = {
        "User-Agent": TILE_USER_AGENT,
        "Referer": TILE_REFERER,
        "Accept": "image/png,image/*;q=0.8",
    }
    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(6.0, connect=3.0),
        "follow_redirects": False,
        "headers": headers,
    }
    if transport is not None:
        client_kwargs["transport"] = transport
    async with _semaphore():
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(url)
            return _valid_png_response(resp)
        except Exception:  # noqa: BLE001
            return None


async def fetch_tile_bytes(z: int, x: int, y: int) -> bytes | None:
    key = (z, x, y)
    now = time.time()
    cached = _mem_get(key, now)
    if cached is not None:
        return cached
    disk = _disk_get(key, now)
    if disk is not None:
        _mem_put(key, disk, now)
        return disk

    task = _inflight.get(key)
    if task is None:
        task = asyncio.create_task(_fetch_upstream(z, x, y))
        _inflight[key] = task
    try:
        data = await task
    finally:
        if _inflight.get(key) is task:
            _inflight.pop(key, None)

    if data is not None:
        done_now = time.time()
        _mem_put(key, data, done_now)
        _disk_put(key, data, done_now)
    return data


async def api_map_tile(request: Request, who: Any) -> Response:
    """GET /api/map/tiles/{z}/{x}/{y}.png：已认证会话获取缓存的公开街道瓦片。"""
    del who
    try:
        z = int(request.path_params["z"])
        x = int(request.path_params["x"])
        y = int(request.path_params["y"])
    except (KeyError, TypeError, ValueError):
        return http_core._json(400, {"error": "invalid", "detail": "无效的地图瓦片坐标"})
    if z < TILE_MIN_Z or z > TILE_MAX_Z:
        return http_core._json(400, {"error": "invalid", "detail": "地图缩放层级超出范围"})
    max_idx = 1 << z
    if x < 0 or x >= max_idx or y < 0 or y >= max_idx:
        return http_core._json(400, {"error": "invalid", "detail": "地图瓦片坐标超出范围"})

    data = await fetch_tile_bytes(z, x, y)
    if data is None:
        return http_core._json(502, {"error": "tile_unavailable", "detail": "地图底图暂时不可用"})
    return Response(
        content=data,
        status_code=200,
        media_type="image/png",
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _no_store_json(payload: dict[str, Any]) -> Response:
    resp = http_core._json(200, payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def api_home_ref(request: Request, who: Any) -> Response:
    """只对本人显示地图参照，手动档案优先，估算不写回，均不返回地址或轨迹。"""
    del request, who
    st = http_core.state
    if st.pool is None or st.sealer is None or not st.sealer.ready:
        return _no_store_json({"available": False})
    async with st.pool.acquire() as conn:
        anchors = await review_footprints.load_place_anchors(conn, st.sealer)
        for anchor in anchors:
            if anchor.get("is_home") and not anchor.get("inferred"):
                return _no_store_json({"available": True, "label": "家", "lat": anchor["lat"], "lon": anchor["lon"]})
        ref = await review_footprints.estimate_home_from_geofence(conn, st.sealer, clock.now())
        if ref is not None:
            return _no_store_json({"available": True, "label": "家附近", "estimated": True, "lat": ref[0], "lon": ref[1]})
    return _no_store_json({"available": False})


def routes() -> list[Route]:
    return [
        Route("/api/map/tiles/{z:int}/{x:int}/{y:int}.png", http_core.api("read")(api_map_tile), methods=["GET"]),
        Route(
            "/api/map/home-ref",
            http_core.api("read", allow=lambda who: who.kind == "owner", allow_hint="仅本人可查看家参照点")(api_home_ref),
            methods=["GET"],
        ),
    ]
