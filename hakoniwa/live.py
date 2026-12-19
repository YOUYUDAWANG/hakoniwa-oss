"""机器的实时占用：读 Beszel（OCI 上的监控中枢）的库。CPU、内存、磁盘、网络、负载、温度、电量、每个核、容器，外加近 1 小时（每分钟）和近 24 小时（每 10 分钟）的曲线。

- Beszel 的库归 root（系统 podman 跑的），「人生」用 sudo + sqlite3 只读打开（mode=ro），一次调用把要的几样都查出来。
- 不在后台轮询：有人看页面时才读，20 秒内的重复请求用缓存，免得系统日志里全是 sudo 记录。
- 不取机器的地址（Beszel 里存着 IP），只取名字和数字。
- 配了 HAKONIWA_BESZEL_SYSTEMS 就只看那几台（页面和管家都一样），Beszel 里的别的机器不显示。
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any

import anyio

from .config import Settings

TTL = 20.0
SEP = '[{"sep":"@@"}]'
SQL = """
SELECT s.id, s.name, s.status, s.updated, s.info, d.cpu AS cpu_model, d.cores, d.threads, d.memory, d.os_name, d.arch
  FROM systems s LEFT JOIN system_details d ON d.system = s.id ORDER BY s.name;
SELECT '@@' AS sep;
SELECT st.system, st.created, json_remove(st.stats, '$.t', '$.ni', '$.dios', '$.dio') AS s,
       (SELECT max(value) FROM json_each(st.stats, '$.t') WHERE key NOT LIKE '%tcal%') AS tmax
  FROM system_stats st WHERE st.type = '1m'
   AND st.created = (SELECT max(created) FROM system_stats x WHERE x.system = st.system AND x.type = '1m');
SELECT '@@' AS sep;
SELECT system, created, json_extract(stats, '$.cpu') AS cpu, json_extract(stats, '$.mp') AS mp,
       json_extract(stats, '$.b[0]') AS up, json_extract(stats, '$.b[1]') AS down
  FROM system_stats WHERE type = '1m' AND created > strftime('%Y-%m-%d %H:%M:%fZ', 'now', '-62 minutes') ORDER BY created;
SELECT '@@' AS sep;
SELECT system, created, json_extract(stats, '$.cpu') AS cpu, json_extract(stats, '$.mp') AS mp,
       json_extract(stats, '$.b[0]') AS up, json_extract(stats, '$.b[1]') AS down
  FROM system_stats WHERE type = '10m' AND created > strftime('%Y-%m-%d %H:%M:%fZ', 'now', '-1450 minutes') ORDER BY created;
SELECT '@@' AS sep;
SELECT c.system, c.created, c.stats FROM container_stats c WHERE c.type = '1m'
   AND c.created = (SELECT max(created) FROM container_stats x WHERE x.system = c.system AND x.type = '1m');
"""


class LiveError(Exception):
    pass


def _ts(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None


def _chunks(out: str) -> list[list[dict[str, Any]]]:
    parts = out.split(SEP)
    res = []
    for p in parts:
        p = p.strip()
        res.append(json.loads(p) if p else [])
    while len(res) < 5:
        res.append([])
    return res


def shape(chunks: list[list[dict[str, Any]]], now: datetime | None = None) -> list[dict[str, Any]]:
    """把 Beszel 的几张表拼成每台机器一份。"""
    now = now or datetime.now(timezone.utc)
    systems, latest, hour, day, containers = chunks[:5]
    last = {r["system"]: r for r in latest}
    series: dict[str, dict[str, list[list[Any]]]] = {}
    for key, rows in (("hour", hour), ("day", day)):
        for r in rows:
            series.setdefault(r["system"], {}).setdefault(key, []).append([r["created"], r["cpu"], r["mp"], r["up"], r["down"]])
    conts = {r["system"]: r for r in containers}
    out = []
    for s in systems:
        info = json.loads(s["info"]) if isinstance(s.get("info"), str) and s["info"] else (s.get("info") or {})
        lr = last.get(s["id"])
        st = json.loads(lr["s"]) if lr and lr.get("s") else {}
        upd = _ts(s.get("updated"))
        age = (now - upd).total_seconds() if upd else None
        cont = []
        if s["id"] in conts:
            try:
                cont = sorted(json.loads(conts[s["id"]]["stats"]) or [], key=lambda c: -(c.get("m") or 0))
            except ValueError:
                cont = []
        b = st.get("b") or [None, None]
        cpub = st.get("cpub") or []
        up = s.get("status") == "up"
        out.append({
            "id": s["id"], "name": s["name"], "status": "stale" if up and age is not None and age > 180 else s.get("status") or "unknown",
            "updated": upd.isoformat() if upd else None, "age_s": round(age) if age is not None else None,
            "os": s.get("os_name") or ("Linux" if s.get("arch") in ("aarch64", "x86_64") else ""), "cpu_model": s.get("cpu_model") or "",
            "cores": s.get("cores"), "threads": s.get("threads"),
            "cpu": st.get("cpu", info.get("cpu")), "cores_pct": st.get("cpus") or [],
            "cpu_split": {"user": cpub[0], "system": cpub[1], "iowait": cpub[2], "steal": cpub[3]} if len(cpub) >= 4 else None,
            "mem_used": st.get("mu"), "mem_total": st.get("m"), "mem_pct": st.get("mp", info.get("mp")),
            "swap_used": st.get("su"), "swap_total": st.get("s"),
            "disk_used": st.get("du"), "disk_total": st.get("d"), "disk_pct": st.get("dp", info.get("dp")),
            "disk_read": st.get("dr"), "disk_write": st.get("dw"),
            "net_up": b[0], "net_down": b[1] if len(b) > 1 else None,
            "load": st.get("la") or info.get("la") or [],
            "temp": round(lr["tmax"], 1) if lr and lr.get("tmax") is not None else info.get("dt"),
            "battery": info.get("bat"), "uptime_s": info.get("u"),
            "containers": [{"name": c.get("n"), "cpu": c.get("c"), "mem_mb": c.get("m")} for c in cont[:12]], "container_count": len(cont),
            "hour": series.get(s["id"], {}).get("hour", []), "day": series.get(s["id"], {}).get("day", []),
        })
    out.sort(key=lambda x: (x["status"] != "up", x["name"]))
    return out


class Live:
    def __init__(self, settings: Settings):
        self.db, self.sudo = settings.beszel_db, settings.beszel_sudo
        self.only = {n.strip() for n in settings.beszel_systems.split(",") if n.strip()}
        self.cache: tuple[float, dict[str, Any]] | None = None
        self.lock = anyio.Lock()

    async def _read(self) -> str:
        if not self.db:
            raise LiveError("没配 Beszel 的库（HAKONIWA_BESZEL_DB）")
        cmd = (["sudo", "-n"] if self.sudo else []) + ["sqlite3", "-readonly", "-json", f"file:{self.db}?mode=ro", SQL]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 15)
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            raise LiveError("读 Beszel 超时") from exc
        except asyncio.CancelledError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            raise
        if proc.returncode != 0:
            raise LiveError(f"读不了 Beszel 的库：{err.decode('utf-8', 'replace').strip()[:200]}")
        return out.decode("utf-8", "replace")

    async def snapshot(self, force: bool = False) -> dict[str, Any]:
        async with self.lock:
            if self.cache and not force and time.monotonic() - self.cache[0] < TTL:
                return self.cache[1]
            try:
                systems = shape(_chunks(await self._read()))
                data = {"systems": [s for s in systems if s["name"] in self.only] if self.only else systems, "error": ""}
            except (LiveError, ValueError, KeyError) as exc:
                from .inventory import plain_reason   # 页面上不贴「sudo: a password is required」原文；原文留在 raw
                data = {"systems": [], "error": f"现在读不到机器的实时占用：{plain_reason(str(exc))}", "raw": str(exc)}
            data["fetched_at"] = datetime.now(timezone.utc).isoformat()
            self.cache = (time.monotonic(), data)
            return data


def brief(systems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给管家看的：每台机器现在的数和近 24 小时的最高、平均，不带曲线。"""
    out = []
    for s in systems:
        day = [p for p in s["day"] if p[1] is not None]
        out.append({k: s[k] for k in ("name", "status", "os", "cpu", "mem_pct", "mem_used", "mem_total", "disk_pct", "disk_used", "disk_total", "load", "temp", "container_count")}
                   | ({"cpu_24h_max": round(max(p[1] for p in day), 1), "cpu_24h_avg": round(sum(p[1] for p in day) / len(day), 1),
                       "mem_24h_max": round(max(p[2] for p in day if p[2] is not None), 1)} if day else {})
                   | {"top_containers": s["containers"][:5]})
    return out
