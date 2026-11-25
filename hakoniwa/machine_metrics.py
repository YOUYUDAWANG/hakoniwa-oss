"""配置里登记的机器（settings.machines）实时资源负载采集与波动时间序列（2026-11-12）。

原则：
- 严禁编造任何 CPU / 内存 / GPU / 显存 / 温度 / 延迟假数字；读到多少记多少，没采到的机器保持空序列或仅显示已知硬件规格。
- 复用 inventory 的无交互 SSH 通道（BatchMode=yes）：
  - Linux：/proc/stat 双采样间隔 0.25s 算真实瞬时 CPU%，/proc/meminfo 算可用内存，/proc/loadavg 与根分区占用。
  - macOS：top -l 2 -n 0 -s 1 第 2 帧瞬时 CPU%，vm_stat + hw.memsize 算物理内存占用，磁盘占用。
  - Windows（可带 agent_host_15 和 NVIDIA 显卡）：PowerShell CIM 读 CPU% / 物理内存 / C 盘 + nvidia-smi 读 GPU% / 显存 / 温度。
- 数据写入 machine_samples，自动清理 7 天前历史样本。
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from .inventory import SOURCES as SOURCES_ALL
from .inventory import SSH, CollectError, _FromSettings, _run

JST = ZoneInfo("Asia/Tokyo")

# 要采的机器：配置里登记的那几台（settings.machines，和清点用的是同一份），不含 GitHub、模型网关这类非机器来源
MACHINE_SOURCES = _FromSettings(lambda: {k: v for k, v in SOURCES_ALL.items() if v[0] in ("linux", "macos", "windows")})

LINUX_METRICS = r"""
export LC_ALL=C PATH=/usr/local/bin:/usr/bin:/bin:$PATH
s1=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5+$6}' /proc/stat)
sleep 0.25
s2=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5+$6}' /proc/stat)
echo "stat1=$s1"
echo "stat2=$s2"
awk '/^MemTotal:/{print "mem_total_kb="$2} /^MemAvailable:/{print "mem_avail_kb="$2}' /proc/meminfo
echo "load_1m=$(cut -d' ' -f1 /proc/loadavg)"
df -B1 -P / 2>/dev/null | awk 'NR==2{print "disk_total="$2; print "disk_used="$3}'
echo "@@end"
"""

MACOS_METRICS = r"""
export LC_ALL=C PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH
cpu_line=$(top -l 2 -n 0 -s 1 2>/dev/null | grep -E '^CPU usage:' | tail -n 1)
echo "cpu_line=$cpu_line"
echo "mem_bytes=$(sysctl -n hw.memsize 2>/dev/null)"
echo "load_1m=$(sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}')"
vm_stat 2>/dev/null | awk '
  NR==1 && match($0, /[0-9]+/) { print "page_size=" substr($0, RSTART, RLENGTH) }
  /^Pages active:/ { gsub(/\./, "", $3); print "pages_active=" $3 }
  /^Pages wired down:/ { gsub(/\./, "", $4); print "pages_wired=" $4 }
  /^Pages occupied by compressor:/ { gsub(/\./, "", $5); print "pages_comp=" $5 }
  /^Pages purgeable:/ { gsub(/\./, "", $3); print "pages_purge=" $3 }
'
df -k /System/Volumes/Data 2>/dev/null | awk 'NR==2{print "disk_total="$2*1024; print "disk_used="$3*1024}'
echo "@@end"
"""

WINDOWS_METRICS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$o = [ordered]@{}
$cpu = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average
if ($null -ne $cpu) { $o.cpu_pct = [math]::Round([double]$cpu, 1) }
$os = Get-CimInstance Win32_OperatingSystem
if ($null -ne $os -and $os.TotalVisibleMemorySize -gt 0) {
  $totGb = [double]$os.TotalVisibleMemorySize / 1048576.0
  $usedGb = ([double]$os.TotalVisibleMemorySize - [double]$os.FreePhysicalMemory) / 1048576.0
  $o.mem_total_gb = [math]::Round($totGb, 2)
  $o.mem_used_gb = [math]::Round($usedGb, 2)
  $o.mem_pct = [math]::Round(($usedGb / $totGb) * 100.0, 1)
}
$d = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'"
if ($null -ne $d -and $d.Size -gt 0) {
  $o.disk_pct = [math]::Round((([double]$d.Size - [double]$d.FreeSpace) / [double]$d.Size) * 100.0, 1)
}
$nv = & nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits 2>$null | Select-Object -First 1
if ($nv) {
  $parts = $nv -split ','
  if ($parts.Count -ge 4) {
    $gUtil = [double]($parts[0].Trim())
    $vUsed = [double]($parts[1].Trim()) / 1024.0
    $vTot = [double]($parts[2].Trim()) / 1024.0
    $temp = [double]($parts[3].Trim())
    $o.gpu_pct = [math]::Round($gUtil, 1)
    $o.vram_used_gb = [math]::Round($vUsed, 2)
    $o.vram_total_gb = [math]::Round($vTot, 2)
    if ($vTot -gt 0) { $o.vram_pct = [math]::Round(($vUsed / $vTot) * 100.0, 1) }
    $o.gpu_temp_c = [math]::Round($temp, 1)
  }
}
$o | ConvertTo-Json -Compress
"""


def _clamp_pct(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(max(0.0, min(100.0, f)), 1)


def _num(v: Any, digits: int = 2) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return None


def _kv_map(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in text.splitlines():
        if "=" in ln and not ln.startswith("@@"):
            k, _, v = ln.partition("=")
            out[k.strip()] = v.strip()
    return out


def parse_linux_metrics(text: str) -> dict[str, Any]:
    kv = _kv_map(text)
    cpu_pct: float | None = None
    try:
        t1, i1 = [float(x) for x in kv.get("stat1", "").split()]
        t2, i2 = [float(x) for x in kv.get("stat2", "").split()]
        dt = t2 - t1
        di = i2 - i1
        if dt > 0:
            cpu_pct = _clamp_pct((1.0 - max(0.0, di) / dt) * 100.0)
    except (ValueError, ZeroDivisionError):
        cpu_pct = None

    mem_total_kb = _num(kv.get("mem_total_kb"), 1)
    mem_avail_kb = _num(kv.get("mem_avail_kb"), 1)
    mem_total_gb = mem_used_gb = mem_pct = None
    if mem_total_kb and mem_total_kb > 0 and mem_avail_kb is not None:
        mem_total_gb = round(mem_total_kb / 1048576.0, 2)
        mem_used_gb = round(max(0.0, mem_total_kb - mem_avail_kb) / 1048576.0, 2)
        mem_pct = _clamp_pct((mem_used_gb / mem_total_gb) * 100.0) if mem_total_gb > 0 else None

    disk_tot = _num(kv.get("disk_total"), 1)
    disk_used = _num(kv.get("disk_used"), 1)
    disk_pct = _clamp_pct((disk_used / disk_tot) * 100.0) if (disk_tot and disk_tot > 0 and disk_used is not None) else None

    return {
        "cpu_pct": cpu_pct,
        "mem_pct": mem_pct,
        "mem_used_gb": mem_used_gb,
        "mem_total_gb": mem_total_gb,
        "disk_pct": disk_pct,
        "load_1m": _num(kv.get("load_1m"), 2),
    }


def parse_macos_metrics(text: str) -> dict[str, Any]:
    kv = _kv_map(text)
    cpu_pct: float | None = None
    cpu_line = kv.get("cpu_line", "")
    m_idle = re.search(r"([0-9]+(?:\.[0-9]+)?)%\s*idle", cpu_line)
    if m_idle:
        cpu_pct = _clamp_pct(100.0 - float(m_idle.group(1)))
    else:
        m_us = re.findall(r"([0-9]+(?:\.[0-9]+)?)%\s*(?:user|sys)", cpu_line)
        if m_us:
            cpu_pct = _clamp_pct(sum(float(x) for x in m_us))

    mem_bytes = _num(kv.get("mem_bytes"), 0)
    page_size = _num(kv.get("page_size"), 0) or 16384.0
    active = _num(kv.get("pages_active"), 0) or 0.0
    wired = _num(kv.get("pages_wired"), 0) or 0.0
    comp = _num(kv.get("pages_comp"), 0) or 0.0
    purge = _num(kv.get("pages_purge"), 0) or 0.0
    mem_total_gb = mem_used_gb = mem_pct = None
    if mem_bytes and mem_bytes > 0 and (active + wired + comp) > 0:
        used_pages = max(wired + comp, active + wired + comp - min(active, purge))
        used_b = min(mem_bytes, used_pages * page_size)
        mem_total_gb = round(mem_bytes / (1024.0 ** 3), 2)
        mem_used_gb = round(used_b / (1024.0 ** 3), 2)
        mem_pct = _clamp_pct((used_b / mem_bytes) * 100.0)

    disk_tot = _num(kv.get("disk_total"), 1)
    disk_used = _num(kv.get("disk_used"), 1)
    disk_pct = _clamp_pct((disk_used / disk_tot) * 100.0) if (disk_tot and disk_tot > 0 and disk_used is not None) else None

    return {
        "cpu_pct": cpu_pct,
        "mem_pct": mem_pct,
        "mem_used_gb": mem_used_gb,
        "mem_total_gb": mem_total_gb,
        "disk_pct": disk_pct,
        "load_1m": _num(kv.get("load_1m"), 2),
    }


def parse_windows_metrics(text: str) -> dict[str, Any]:
    raw = json.loads(text.strip())
    if not isinstance(raw, dict):
        raise ValueError("Windows 负载返回不是对象")
    return {
        "cpu_pct": _clamp_pct(raw.get("cpu_pct")),
        "mem_pct": _clamp_pct(raw.get("mem_pct")),
        "mem_used_gb": _num(raw.get("mem_used_gb"), 2),
        "mem_total_gb": _num(raw.get("mem_total_gb"), 2),
        "gpu_pct": _clamp_pct(raw.get("gpu_pct")),
        "vram_pct": _clamp_pct(raw.get("vram_pct")),
        "vram_used_gb": _num(raw.get("vram_used_gb"), 2),
        "vram_total_gb": _num(raw.get("vram_total_gb"), 2),
        "gpu_temp_c": _num(raw.get("gpu_temp_c"), 1),
        "disk_pct": _clamp_pct(raw.get("disk_pct")),
    }


async def collect_one(source: str, local: set[str]) -> dict[str, Any]:
    if source not in MACHINE_SOURCES:
        raise CollectError(f"不认识的机器标识：{source}")
    platform, host = MACHINE_SOURCES[source]
    is_local = source in local or host is None
    now_iso = datetime.now(timezone.utc).isoformat()
    if platform in ("linux", "macos"):
        script = LINUX_METRICS if platform == "linux" else MACOS_METRICS
        cmd = ["bash", "-s"] if is_local else SSH + [host, "bash", "-s"]
        text = await _run(cmd, script, timeout=18)
        if "@@end" not in text:
            raise CollectError("采样脚本未完整返回")
        metrics = parse_linux_metrics(text) if platform == "linux" else parse_macos_metrics(text)
    elif platform == "windows":
        enc = base64.b64encode(WINDOWS_METRICS.encode("utf-16-le")).decode()
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc] if is_local else (
            SSH + [host, "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc]
        )
        text = await _run(cmd, timeout=22)
        metrics = parse_windows_metrics(text)
    else:
        raise CollectError(f"不支持的平台：{platform}")
    return {
        "node_id": source,
        "sampled_at": now_iso,
        "ok": True,
        **metrics,
    }


async def collect_many(sources: list[str], local: set[str] | None = None) -> list[dict[str, Any]]:
    loc = local or set()

    async def _one(src: str) -> dict[str, Any]:
        try:
            return await collect_one(src, loc)
        except (CollectError, OSError, ValueError) as exc:
            return {
                "node_id": src,
                "sampled_at": datetime.now(timezone.utc).isoformat(),
                "ok": False,
                "error": str(exc)[:180] or type(exc).__name__,
            }

    return list(await asyncio.gather(*[_one(s) for s in sources]))


async def ingest_samples(conn: asyncpg.Connection, batches: list[dict[str, Any]]) -> dict[str, Any]:
    inserted = 0
    min_at: datetime | None = None
    skipped: list[str] = []
    failed: list[dict[str, str]] = []
    async with conn.transaction():
        for b in batches:
            node_id = str(b.get("node_id") or "").strip().lower()
            if node_id == "agent_host_15-nijika":
                node_id = "home"
            if node_id not in MACHINE_SOURCES:
                if node_id:
                    skipped.append(node_id)
                continue
            if b.get("ok") is False:
                err_msg = str(b.get("error") or "采样失败")[:200]
                at_iso = str(b.get("sampled_at") or datetime.now(timezone.utc).isoformat())
                await conn.execute(
                    """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'machine-metrics')
                       ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                    f"machine.error.{node_id}",
                    json.dumps({"node_id": node_id, "at": at_iso, "error": err_msg}, ensure_ascii=False),
                )
                failed.append({"node_id": node_id, "error": err_msg})
                continue
            cpu_pct = _clamp_pct(b.get("cpu_pct"))
            mem_pct = _clamp_pct(b.get("mem_pct"))
            gpu_pct = _clamp_pct(b.get("gpu_pct"))
            vram_pct = _clamp_pct(b.get("vram_pct"))
            if cpu_pct is None and mem_pct is None and gpu_pct is None and vram_pct is None:
                skipped.append(node_id)
                continue
            raw_at = b.get("sampled_at")
            if isinstance(raw_at, datetime):
                at = raw_at if raw_at.tzinfo else raw_at.replace(tzinfo=timezone.utc)
            elif isinstance(raw_at, str) and raw_at.strip():
                dt = datetime.fromisoformat(raw_at.strip())
                at = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            else:
                at = datetime.now(timezone.utc)
            if min_at is None or at < min_at:
                min_at = at
            await conn.execute(
                """INSERT INTO machine_samples (
                       node_id, sampled_at, cpu_pct, mem_pct, mem_used_gb, mem_total_gb,
                       gpu_pct, vram_pct, vram_used_gb, vram_total_gb, gpu_temp_c, disk_pct, load_1m
                   ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)""",
                node_id,
                at,
                cpu_pct,
                mem_pct,
                _num(b.get("mem_used_gb"), 2),
                _num(b.get("mem_total_gb"), 2),
                gpu_pct,
                vram_pct,
                _num(b.get("vram_used_gb"), 2),
                _num(b.get("vram_total_gb"), 2),
                _num(b.get("gpu_temp_c"), 1),
                _clamp_pct(b.get("disk_pct")),
                _num(b.get("load_1m"), 2),
            )
            await conn.execute("DELETE FROM settings WHERE key = $1", f"machine.error.{node_id}")
            inserted += 1
        if inserted > 0 and min_at is not None:
            await conn.execute(
                "DELETE FROM machine_samples WHERE sampled_at < LEAST(now(), $1::timestamptz) - interval '7 days'",
                min_at,
            )
    return {"inserted": inserted, "skipped": skipped, "failed": failed}


async def recent_series_by_node(
    conn: asyncpg.Connection,
    *,
    hours: int = 24,
    max_points: int = 36,
    now: datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """按机器返回最近 hours 小时内的真实采样序列（按时间升序，超过 max_points 均匀抽稀并保留最新点）。"""
    ref_now = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)) if now is not None else datetime.now(timezone.utc)
    cutoff = ref_now - timedelta(hours=int(max(1, min(hours, 168))))
    rows = await conn.fetch(
        """SELECT node_id, sampled_at, cpu_pct, mem_pct, mem_used_gb, mem_total_gb,
                  gpu_pct, vram_pct, vram_used_gb, vram_total_gb, gpu_temp_c, disk_pct, load_1m
           FROM machine_samples
           WHERE sampled_at >= $1
           ORDER BY node_id, sampled_at ASC""",
        cutoff,
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        at_jst = r["sampled_at"].astimezone(JST)
        grouped.setdefault(str(r["node_id"]), []).append({
            "at": at_jst.isoformat(),
            "hm": at_jst.strftime("%H:%M"),
            "cpu_pct": float(r["cpu_pct"]) if r["cpu_pct"] is not None else None,
            "mem_pct": float(r["mem_pct"]) if r["mem_pct"] is not None else None,
            "mem_used_gb": float(r["mem_used_gb"]) if r["mem_used_gb"] is not None else None,
            "mem_total_gb": float(r["mem_total_gb"]) if r["mem_total_gb"] is not None else None,
            "gpu_pct": float(r["gpu_pct"]) if r["gpu_pct"] is not None else None,
            "vram_pct": float(r["vram_pct"]) if r["vram_pct"] is not None else None,
            "vram_used_gb": float(r["vram_used_gb"]) if r["vram_used_gb"] is not None else None,
            "vram_total_gb": float(r["vram_total_gb"]) if r["vram_total_gb"] is not None else None,
            "gpu_temp_c": float(r["gpu_temp_c"]) if r["gpu_temp_c"] is not None else None,
            "disk_pct": float(r["disk_pct"]) if r["disk_pct"] is not None else None,
            "load_1m": float(r["load_1m"]) if r["load_1m"] is not None else None,
        })

    out: dict[str, list[dict[str, Any]]] = {}
    for nid, pts in grouped.items():
        if len(pts) <= max_points:
            out[nid] = pts
        else:
            picked: list[dict[str, Any]] = []
            slots = max_points - 1
            for s in range(slots):
                idx = int(round((s / slots) * (len(pts) - 1)))
                picked.append(pts[idx])
            picked.append(pts[-1])
            out[nid] = picked
    return out


# 「异常」的线（agent 定的，可以改）：多久没新样本算断了，各项多高算该看一眼
STALE_AFTER = timedelta(minutes=15)
HIGH = {"cpu_pct": 90.0, "mem_pct": 90.0, "disk_pct": 90.0, "vram_pct": 95.0, "gpu_temp_c": 85.0}
HIGH_LABEL = {"cpu_pct": "CPU", "mem_pct": "内存", "disk_pct": "磁盘", "vram_pct": "显存", "gpu_temp_c": "GPU 温度"}


async def latest_by_node(conn: asyncpg.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """每台机器最近一条样本和异常（计划阶段 3.2：她以前读不到机器指标）。只给最新值，不给曲线；
    异常写成人话（「磁盘 93%」「12 分钟前起没有新数据」）。数据到什么时候放在 at 里。"""
    ref = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)) if now is not None else datetime.now(timezone.utc)
    rows = await conn.fetch(
        """SELECT DISTINCT ON (node_id) node_id, sampled_at, cpu_pct, mem_pct, disk_pct, gpu_pct, vram_pct, gpu_temp_c, load_1m
           FROM machine_samples ORDER BY node_id, sampled_at DESC""")
    out: list[dict[str, Any]] = []
    for r in rows:
        vals = {k: float(r[k]) for k in ("cpu_pct", "mem_pct", "disk_pct", "gpu_pct", "vram_pct", "gpu_temp_c", "load_1m") if r[k] is not None}
        issues = [f"{HIGH_LABEL[k]} {vals[k]:.0f}{'°C' if k == 'gpu_temp_c' else '%'}" for k, line in HIGH.items() if vals.get(k, 0) >= line]
        age = ref - r["sampled_at"]
        stale = age > STALE_AFTER
        if stale:
            issues.insert(0, f"{int(age.total_seconds() // 60)} 分钟前起没有新数据")
        out.append({"node": str(r["node_id"]), "at": r["sampled_at"].astimezone(JST).isoformat(), "stale": stale,
                    **{k: round(v, 1) for k, v in vals.items()}, "issues": issues})
    return out


async def last_sample_times(conn: asyncpg.Connection) -> dict[str, datetime]:
    """每台机器库里最后一次样本的时刻（样本留 7 天）。近 24 小时曲线里没有点时，用它说明上次读数是什么时候。"""
    rows = await conn.fetch("SELECT node_id, max(sampled_at) AS at FROM machine_samples GROUP BY node_id")
    return {str(r["node_id"]): r["at"] for r in rows if r["at"] is not None}
