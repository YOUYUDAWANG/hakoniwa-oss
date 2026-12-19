"""在线探测：只碰年轮里登记过的公网地址（不接受调用方给的地址），HEAD 请求，6 秒超时，同一地址两分钟内只探一次。
解析到内网、本机地址的不探。每次真探的结果记进 probe_history，算在线率用。（2026-11-06 从年轮搬来。）"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import anyio
import asyncpg
import httpx

PROBE_TTL = 120.0
PROBE_TIMEOUT = 6.0
PROBE_CONCURRENCY = 8
DOWN_STATUS = {502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 530}  # 源站或隧道挂了，Cloudflare 回的就是这些
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
Resolver = Callable[[str], Awaitable[list[str]]]


def probe_url(value: str) -> str | None:
    """登记的对外地址能不能从公网探：要像域名，不能是本机、内网或带模板占位符（<...>/<...>/{id}）的文档示例。"""
    v = (value or "").strip().split()[0] if (value or "").strip() else ""
    if not v or any(ch in v for ch in "<>{}"):
        return None
    if not re.match(r"(?i)^https?://", v):
        v = "https://" + v
    try:
        u = httpx.URL(v)
    except Exception:  # noqa: BLE001
        return None
    host = (u.host or "").lower()
    if "." not in host or host == "localhost" or host.endswith((".local", ".internal", ".lan", ".localhost", ".home")):
        return None
    try:
        if not ipaddress.ip_address(host).is_global:
            return None
    except ValueError:
        pass
    return str(u)


async def _resolve(host: str) -> list[str]:
    infos = await anyio.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(i[4][0]).split("%")[0] for i in infos]


async def _probe_one(client: httpx.AsyncClient, url: str, resolve: Resolver) -> dict[str, Any]:
    t0 = time.monotonic()
    ms = lambda: int((time.monotonic() - t0) * 1000)  # noqa: E731
    try:
        ips = await resolve(httpx.URL(url).host)
    except OSError:
        return {"state": "down", "detail": "域名解析失败", "ms": ms()}
    if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):  # 解析到内网的不碰
        return {"state": "skip", "detail": "解析到内网地址，不探测"}
    try:
        r = await client.head(url)
    except httpx.TimeoutException:
        return {"state": "down", "detail": "超时", "ms": ms()}
    except httpx.HTTPError as exc:
        return {"state": "down", "detail": type(exc).__name__, "ms": ms()}
    if r.status_code in DOWN_STATUS:
        return {"state": "down", "status": r.status_code, "detail": "源站或隧道没有响应", "ms": ms()}
    gated = r.status_code in (401, 403) or "cloudflareaccess.com" in r.headers.get("location", "")
    return {"state": "up", "status": r.status_code, "detail": "要登录" if gated else "", "ms": ms()}


async def probe(values: list[str], *, transport: httpx.AsyncBaseTransport | None = None, resolve: Resolver | None = None,
                clock: Callable[[], float] = time.monotonic) -> dict[str, dict[str, Any]]:
    """按登记的原文返回结果。同一网址两分钟内只探一次。"""
    out: dict[str, dict[str, Any]] = {}
    todo: dict[str, list[str]] = {}
    for v in values:
        u = probe_url(v)
        if u is None:
            out[v] = {"state": "skip", "detail": "本机或内网地址，不探测"}
            continue
        hit = _cache.get(u)
        if hit and clock() - hit[0] < PROBE_TTL:
            out[v] = hit[1] | {"url": u, "cached": True}
        else:
            todo.setdefault(u, []).append(v)
    if not todo:
        return out
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    async with httpx.AsyncClient(follow_redirects=False, timeout=PROBE_TIMEOUT, transport=transport,
                                 headers={"User-Agent": "nenrin-probe/1"}) as client:
        async def one(u: str) -> None:
            async with sem:
                res = await _probe_one(client, u, resolve or _resolve)
            res["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _cache[u] = (clock(), res)
            for v in todo[u]:
                out[v] = res | {"url": u}

        await asyncio.gather(*(one(u) for u in todo))
    return out


async def record(pool: asyncpg.Pool, results: dict[str, dict[str, Any]]) -> None:
    """把这一遍真探了的结果记进历史（缓存命中的不重复记），顺手清掉 90 天前的。"""
    from . import viewer
    if not viewer.writes_allowed():   # 只读旁观打开页面时不顺手改状态（viewer.py）
        return
    rows = [(r["url"], r["state"], r.get("status"), r.get("ms")) for r in results.values()
            if r.get("url") and r["state"] in ("up", "down") and not r.get("cached")]
    if not rows:
        return
    async with pool.acquire() as conn:
        await conn.executemany("INSERT INTO probe_history(url, state, status, ms) VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING", rows)
        await conn.execute("DELETE FROM probe_history WHERE at < now() - interval '90 days'")
