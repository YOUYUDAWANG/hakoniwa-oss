"""屏幕时长的唯一出处（后端规范 4「数据口径」，2026-11-15）：电脑和手机每小时、每个 App 用了多久。

两路数据都在 events 表里：
- 电脑：Mac 采集器每小时交一条 ActivityWatch 摘要（mac-collector/activitywatch）；
- 手机，同步那一路：Mac 采集器读 iPhone 同步过来的屏幕使用，按小时、按 App 汇总（mac-collector/screentime）。
  完整，但晚 6–17 小时到；采集器每轮回头看 72 小时，同一小时的合计变了就再送一条；
- 手机，实时那一路：手机应用实时报的 App 切换（iphone/app_switch），由 phone_live 配成使用时段再按小时汇总。
  及时，但只有自动化里勾选的 App。

原来观测台、台面包、关注、复盘的总览 / 节律页 / 顶栏信号条各解析一遍，规则各不相同：复盘把实时那一路整包叠加在
同步那一路上（设备名不同，同一小时算两遍），信号条按天封顶 960 分钟而不按小时封顶。规则现在只在这里定：

- 同一台设备同一个小时窗口有好几条的，取合计最大的那条（陆续同步过来、合计变了再送的那几条）；
- 每台设备每小时封顶 60 分钟；同一小时几台加起来也封顶 60（和原来各处一样，一个人一小时只有 60 分钟）；
- 手机同一小时：同步那一路有这一小时的记录，或者已经同步过了这一小时（同步到的时刻在这一小时之后，
  没有记录就是那一小时没用），就用同步的；否则才用实时那一路。两路不相加；
- 每小时标明来自哪一路（Hour.source）：电脑是 activitywatch，手机是 synced 或 live。

切日不在这里定：调用方按自己的日界传起止时刻（复盘按凌晨 4 点、观测台按 0 点），取某一天时再传那一天的起止。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import asyncpg

from . import phone_apps, phone_live
from .seal import Sealer

HOUR = timedelta(hours=1)
CAP_MINUTES = 60.0
MAX_ROWS = 20000          # 一次最多读这么多条（节律页最长看 60 天）
SEALED_PREFIX = "enc:v1:"  # 没解开的封存值不能当成 App 名字

MAC = "activitywatch"
SYNCED_KIND = "screentime"    # 手机：同步的那一路
LIVE_KIND = "app_switch"      # 手机：实时的那一路
SYNCED = "synced"
LIVE = "live"


# ---------- 解析一条摘要 ----------

def window_start(p: dict[str, Any], occurred_at: datetime, tz: tzinfo) -> datetime:
    """这条小时摘要说的是哪个小时（tz 时区）。采集器把事件时间记成窗口的结束（14–15 点记成 15:00），
    直接按事件时间算会整体晚一小时，23–24 点那一格还会算到第二天；摘要里带着 window_start 就用它。"""
    raw = p.get("window_start") if isinstance(p, dict) else None
    if raw:
        try:
            d = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(tz)
        except ValueError:
            pass
    return occurred_at.astimezone(tz)


def app_minutes(item: dict[str, Any]) -> tuple[str, float]:
    """采集器 apps 数组里的一项 → (应用名, 分钟)。没有时长就算 0，不编数字。"""
    name = str(item.get("app") or item.get("name") or "").strip()[:40]
    if item.get("minutes") is not None:
        return name, max(0.0, float(item.get("minutes") or 0.0))
    sec = item.get("active_seconds") or item.get("seconds") or item.get("duration") or 0.0
    return name, max(0.0, float(sec or 0.0)) / 60.0


def mac_payload(p: dict[str, Any]) -> tuple[float, list[tuple[str, float]]]:
    """电脑的一条小时摘要 → (这一条的分钟, [(应用名, 分钟)])。

    采集器实际上报 {active_seconds, afk_seconds, apps: [...]}；老的几种形状（apps 是字典、单个 app、minutes）也认。
    没有时长就是 0，不知道应用就不写应用，没解开的封存值不当应用名（2026-11-12 线上每小时都是「enc:v1:… 15分钟」）。"""
    apps_field = p.get("apps") or p.get("top_apps")
    named: list[tuple[str, float]] = []
    if isinstance(apps_field, dict):
        for app_name, val in apps_field.items():
            v = max(0.0, float(val or 0.0))
            named.append((str(app_name)[:40], v / 60.0 if v > 60 else v))
    elif isinstance(apps_field, list):
        named = [app_minutes(it) for it in apps_field if isinstance(it, dict)]
    elif p.get("app"):
        named = [app_minutes(p)]
    named = [(n, m) for n, m in named if n and SEALED_PREFIX not in n and m > 0]
    if p.get("active_seconds") is not None:
        mins = max(0.0, float(p.get("active_seconds") or 0.0)) / 60.0
    elif p.get("minutes") is not None:
        mins = max(0.0, float(p.get("minutes") or 0.0))
    elif p.get("duration_sec") or p.get("seconds"):
        mins = max(0.0, float(p.get("duration_sec") or p.get("seconds") or 0.0)) / 60.0
    else:
        mins = sum(m for _, m in named)
    return mins, named


def phone_payload(p: dict[str, Any], names: dict[str, str] | None = None) -> tuple[float, list[tuple[str, float]]]:
    """手机的一条小时摘要（同步的或实时的）→ (分钟, [(App 名字, 分钟)])。App 按包名再对一次名字：名字表改了，已经收到的记录也跟着变。"""
    mins = min(3600.0, max(0.0, float(p.get("active_seconds") or 0.0))) / 60.0
    named = []
    for item in p.get("apps") or []:
        if not isinstance(item, dict):
            continue
        _, m = app_minutes(item)
        name = phone_apps.display_name(item, names)
        if name and SEALED_PREFIX not in name and m > 0:
            named.append((name, m))
    return mins, named


# ---------- 按小时合并 ----------

@dataclass(frozen=True)
class Hour:
    start: datetime                 # 这一小时的开始（调用方的时区）
    minutes: float                  # 这一小时的合计：每台设备封顶 60，加起来也封顶 60
    apps: dict[str, float]          # App → 分钟
    devices: dict[str, float]       # 设备 → 分钟（每台封顶 60）
    hosts: tuple[str, ...]          # 设备的种类（mac / iphone / ipad …），给页面写「哪几台」
    source: str                     # 这一小时的数来自哪一路：activitywatch / synced / live


def _floor(t: datetime, tz: tzinfo) -> datetime:
    local = t.astimezone(tz)
    floored = local.replace(minute=0, second=0, microsecond=0, fold=local.fold)
    off = floored.utcoffset()
    # 使用精确固定偏移时区，使夏令时回拨同壁钟的 fold=0 与 fold=1 保持不同字典键而不坍塌，
    # 同时对常规时刻与 ZoneInfo 时间完全相等（== 且哈希一致）。
    return floored.astimezone(timezone(off)) if off is not None else floored


def _by_hour(records: list[tuple[datetime, str, str, float, list[tuple[str, float]]]], tz: tzinfo,
             source: str) -> dict[datetime, Hour]:
    """[(窗口开始, 设备, 设备种类, 分钟, App 明细)] → {小时: Hour}。
    同一台设备同一个窗口取分钟最大的那条；同一台设备同一小时里的几个窗口相加，封顶 60；几台再相加，封顶 60。"""
    best: dict[tuple[str, datetime], tuple[datetime, str, float, list[tuple[str, float]]]] = {}
    for ws, dev, host, mins, named in records:
        key = (dev, ws.astimezone(timezone.utc))
        if key not in best or mins > best[key][2]:
            best[key] = (ws, host, mins, named)
    acc: dict[datetime, dict[str, Any]] = {}
    for (dev, _utc_ws), (ws, host, mins, named) in best.items():
        h = acc.setdefault(_floor(ws, tz), {"devices": {}, "apps": {}, "hosts": set()})
        h["devices"][dev] = min(CAP_MINUTES, h["devices"].get(dev, 0.0) + mins)
        h["hosts"].add(host)
        for n, m in named:
            h["apps"][n] = h["apps"].get(n, 0.0) + m
    out: dict[datetime, Hour] = {}
    for start, h in acc.items():
        capped_total = min(CAP_MINUTES, sum(h["devices"].values()))
        apps = dict(h["apps"])
        app_sum = sum(apps.values())
        if app_sum > capped_total and app_sum > 0:
            scale = capped_total / app_sum
            apps = {n: round(m * scale, 2) for n, m in apps.items()}
            # 防止多项四舍五入进位导致合计微超 capped_total（例如 14 项 4.29 = 60.06 > 60.0）
            overshoot = round(sum(apps.values()) - capped_total, 2)
            if overshoot > 0 and apps:
                top_app = max(apps, key=apps.__getitem__)
                apps[top_app] = max(0.0, round(apps[top_app] - overshoot, 2))
        out[start] = Hour(start=start, minutes=capped_total, apps=apps,
                          devices=h["devices"], hosts=tuple(sorted(x for x in h["hosts"] if x)), source=source)
    return out


def combine(mac_records: list[tuple[dict[str, Any], datetime]], synced_records: list[tuple[dict[str, Any], datetime]],
            live_payloads: list[dict[str, Any]], *, start: datetime, end: datetime, tz: tzinfo,
            synced_until: datetime | None, names: dict[str, str] | None = None) -> tuple[dict[datetime, Hour], dict[datetime, Hour]]:
    """解开的摘要 → (电脑每小时, 手机每小时)，只留 [start, end) 里的小时。不碰数据库，规则都在这里。

    mac_records / synced_records 是 [(payload, 事件时间)]；live_payloads 是 phone_live.hourly_payloads 的结果。"""
    mac_in: list[tuple[datetime, str, str, float, list[tuple[str, float]]]] = []
    for p, occ in mac_records:
        if not isinstance(p, dict):
            continue
        mins, named = mac_payload(p)
        host = str(p.get("host") or "")
        mac_in.append((window_start(p, occ, tz), host, host or "mac", mins, named))

    synced_in = []
    for p, occ in synced_records:
        if not isinstance(p, dict) or not p.get("window_start"):
            continue
        mins, named = phone_payload(p, names)
        if mins <= 0 and p.get("active_seconds") != 0:
            continue
        host = str(p.get("host") or "手机")
        synced_in.append((window_start(p, occ, tz), str(p.get("device") or host), host, mins, named))

    live_in = []
    for p in live_payloads:
        if not isinstance(p, dict) or not p.get("window_start"):
            continue
        mins, named = phone_payload(p, names)
        if mins > 0:
            live_in.append((window_start(p, start, tz), LIVE, str(p.get("host") or "iphone"), mins, named))

    def inside(hours: dict[datetime, Hour]) -> dict[datetime, Hour]:
        return {h: v for h, v in hours.items() if start <= h < end}

    all_synced = _by_hour(synced_in, tz, SYNCED)
    mac = inside(_by_hour(mac_in, tz, MAC))
    synced = inside(all_synced)
    live = inside(_by_hour(live_in, tz, LIVE))
    phone = dict(synced)
    # 若 synced_until 之前存在连续超过 6 小时的同步断档，也允许实时路兜底填补（使用未裁剪前的全量同步小时避免跨日窗口分裂）
    synced_hours_sorted = sorted(all_synced)
    for h, v in live.items():
        if h in synced:
            continue
        if synced_until is not None and h < synced_until:
            # 检查该小时前后 6 小时内是否完全没有任何同步记录（历史断档）
            has_near_sync = any(abs((sh - h).total_seconds()) <= 6 * 3600 for sh in synced_hours_sorted)
            if has_near_sync:
                continue
        phone[h] = v
    return mac, phone


# ---------- 读库 ----------

@dataclass
class ScreenTime:
    start: datetime
    end: datetime
    mac: dict[datetime, Hour] = field(default_factory=dict)
    phone: dict[datetime, Hour] = field(default_factory=dict)
    phone_synced_until: datetime | None = None   # 同步那一路最新一个小时摘要的结束（全库，不只这一段）
    live: dict[str, Any] | None = None           # 实时那一路还在报时：{first, last, now}；太久没来新的（phone_live.LIVE_STALE）就是 None
    live_last: datetime | None = None            # 这一段里实时那一路最后一条事件的时刻
    phone_live_spans: tuple[tuple[str, datetime, datetime], ...] = ()  # 实时那一路未归入同步小时的分钟级使用区间

    def phone_horizon(self, tz: tzinfo) -> datetime | None:
        """手机屏幕数据目前已覆盖到的最晚时刻（同步路与实时路取较晚者）。"""
        cands = [x.astimezone(tz) for x in (self.phone_synced_until, self.live_last) if x is not None]
        return max(cands) if cands else None

    def phone_spans_in(self, lo: datetime, hi: datetime, tz: tzinfo) -> list[tuple[str, datetime, datetime]]:
        """返回 [lo, hi) 内属于实时路（与 combine 口径完全一致：对应整点 source == LIVE）的分钟级使用区间。"""
        out: list[tuple[str, datetime, datetime]] = []
        for app, s_dt, e_dt in self.phone_live_spans:
            cur = max(lo, s_dt.astimezone(tz))
            stop = min(hi, e_dt.astimezone(tz))
            while cur < stop:
                hr = cur.replace(minute=0, second=0, microsecond=0)
                nxt = min(stop, hr + HOUR)
                h_entry = self.phone.get(hr)
                if h_entry is not None and h_entry.source == LIVE:
                    out.append((app, cur, nxt))
                cur = nxt
        return out

    def mac_hours(self, lo: datetime, hi: datetime) -> list[Hour]:
        return [v for h, v in sorted(self.mac.items()) if lo <= h < hi]

    def phone_hours(self, lo: datetime, hi: datetime) -> list[Hour]:
        return [v for h, v in sorted(self.phone.items()) if lo <= h < hi]

    def mac_windows(self, lo: datetime, hi: datetime) -> list[tuple[int, dict[str, Any]]]:
        """[(从 lo 起第几个小时, {minutes, apps})]，给 observatory.spectrum_from_windows 画 24 格光谱。"""
        return [(int((h.start - lo).total_seconds() // 3600),
                 {"minutes": h.minutes, "apps": [{"app": n, "minutes": m} for n, m in h.apps.items()]})
                for h in self.mac_hours(lo, hi)]

    def mac_apps(self, lo: datetime, hi: datetime) -> dict[str, float]:
        """电脑在 [lo, hi) 内各 App 累计分钟数（权威汇总，供日页/看板共享）。"""
        apps: dict[str, float] = {}
        for h in self.mac_hours(lo, hi):
            for name, minutes in h.apps.items():
                apps[name] = apps.get(name, 0.0) + minutes
        return apps

    def mac_minutes(self, lo: datetime, hi: datetime) -> float | None:
        """电脑在 [lo, hi) 一共多少分钟（每小时先按光谱的样子取一位小数再加）。这一段一条电脑的摘要都没有是 None。"""
        hours = self.mac_hours(lo, hi)
        return round(sum(round(h.minutes, 1) for h in hours), 1) if hours else None

    def phone_day(self, lo: datetime, hi: datetime) -> dict[str, Any] | None:
        """手机在 [lo, hi) 的屏幕使用：{minutes, hours, top_apps, before_dawn, devices}。没有记录是 None，不编 0。
        hours 里每项 {hour: 钟点, minutes, top_app}，实时那一路估的小时多一个 live: True。
        不到一分钟的零碎（点亮看一眼通知）不列出来，也不算进合计：列成「0 分钟」反而像有事。"""
        hours = self.phone_hours(lo, hi)
        app_totals: dict[str, float] = {}
        devices: set[str] = set()
        for h in hours:
            devices.update(h.hosts)
            for n, m in h.apps.items():
                app_totals[n] = app_totals.get(n, 0.0) + m
        listed = [{"hour": h.start.hour, "minutes": round(h.minutes, 1),
                   "top_app": max(h.apps.items(), key=lambda kv: kv[1])[0] if h.apps else "",
                   **({"live": True} if h.source == LIVE else {})}
                  for h in hours if h.minutes >= 1.0]
        if not listed:
            return None
        return {
            "minutes": round(sum(x["minutes"] for x in listed)),
            "hours": listed,
            "top_apps": [{"app": n, "minutes": round(m, 1)} for n, m in sorted(app_totals.items(), key=lambda kv: -kv[1])[:6] if m >= 1.0],
            "before_dawn": [x["hour"] for x in listed if x["hour"] < 5],
            "devices": sorted(devices),
        }

    def observed_day(self, lo: datetime, hi: datetime) -> tuple[float | None, dict[str, Any] | None]:
        mac, phone = self.mac_minutes(lo, hi), self.phone_day(lo, hi)
        full_hours = (hi.timestamp() - lo.timestamp()) / 3600
        if mac == 0 and len(self.mac_hours(lo, hi)) < full_hours:
            mac = None
        hours = self.phone_hours(lo, hi)
        if phone is None and len(hours) == full_hours and all(h.source == SYNCED and h.minutes == 0 for h in hours):
            phone = {"minutes": 0, "hours": [], "top_apps": [], "before_dawn": [], "devices": []}
        return mac, phone


def _open(sealer: Sealer, value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        parsed = json.loads(sealer.open(value) or "")
    except Exception:  # noqa: BLE001 —— 解不开、不是 JSON 都当这条没有
        return None
    return parsed if isinstance(parsed, dict) else None


async def _rows(conn: asyncpg.Connection, sealer: Sealer, source: str, kind: str,
                lo: datetime, hi: datetime) -> list[tuple[dict[str, Any], datetime]]:
    out = []
    # 倒序取最新 MAX_ROWS 条再翻转回正序：超限时保住近期而非截丢今天
    for r in await conn.fetch(
            """SELECT payload, occurred_at FROM events
               WHERE source = $1 AND kind = $2 AND occurred_at >= $3 AND occurred_at < $4
               ORDER BY occurred_at DESC LIMIT $5""", source, kind, lo, hi, MAX_ROWS):
        p = _open(sealer, r["payload"])
        if p is not None:
            out.append((p, r["occurred_at"]))
    out.reverse()
    return out


_NOWIN_PREFIX = "__nowin__:"


def _hourly_key(kind: str, payload: dict[str, Any], occurred_at: datetime) -> tuple[datetime, str, float] | None:
    """与 combine()/_by_hour()/load() 逐字节对齐的写时物化主键 (window_start_utc, device_key, minutes)。"""
    if not isinstance(payload, dict):
        return None
    if kind == MAC:
        mins, _ = mac_payload(payload)
        dev = str(payload.get("host") or "")
        return window_start(payload, occurred_at, timezone.utc), dev, float(mins)
    if kind == SYNCED_KIND:
        host = str(payload.get("host") or "手机")
        dev = str(payload.get("device") or host)
        if not payload.get("window_start"):
            # 旧版缺 window_start 的手机同步摘要：combine() 会跳过但 load() 仍用它校正 iPhone synced_until，必须保真入缓存
            occ_utc = occurred_at.astimezone(timezone.utc) if occurred_at.tzinfo else occurred_at.replace(tzinfo=timezone.utc)
            return occ_utc, f"{_NOWIN_PREFIX}{dev}", -1.0
        mins, _ = phone_payload(payload, None)
        if mins <= 0 and payload.get("active_seconds") != 0:
            return None
        return window_start(payload, occurred_at, timezone.utc), dev, float(mins)
    return None


async def upsert_hourly_cache(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    payload: dict[str, Any],
    occurred_at: datetime,
) -> bool:
    """将单条权威屏幕事件按 (window_start_utc, kind, device) 增量物化：
    同窗口取分钟数最大者；分钟相同时保留 occurred_at 更早者（与 _by_hour 升序扫描完全一致）；payload 保持 AES-GCM 密文落盘。"""
    if not sealer.ready:
        return False
    extracted = _hourly_key(kind, payload, occurred_at)
    if extracted is None:
        return False
    ws_utc, dev, mins = extracted
    sealed_payload = sealer.seal(json.dumps(payload, ensure_ascii=False, default=str))
    await conn.execute(
        """INSERT INTO screen_hourly_cache(hour_utc, kind, host, minutes, occurred_at, payload_sealed, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, now())
           ON CONFLICT (hour_utc, kind, host) DO UPDATE
           SET minutes = EXCLUDED.minutes,
               occurred_at = EXCLUDED.occurred_at,
               payload_sealed = EXCLUDED.payload_sealed,
               updated_at = now()
           WHERE EXCLUDED.minutes > screen_hourly_cache.minutes
              OR (EXCLUDED.minutes = screen_hourly_cache.minutes
                  AND EXCLUDED.occurred_at < screen_hourly_cache.occurred_at)""",
        ws_utc, kind, dev, mins, occurred_at, sealed_payload,
    )
    return True


async def maybe_upsert_hourly_on_ingest(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    kind: str,
    payload: dict[str, Any],
    occurred_at: datetime,
    event_id: int,
) -> None:
    """仅当该 kind 已初始化物化水位时随 events.ingest 增量推进；共享咨询锁与全量重建互斥且不互相阻塞在线写。"""
    if not sealer.ready:
        return
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('screen_hourly:' || $1))", kind)
        wm = await conn.fetchval("SELECT max_event_id FROM screen_hourly_watermark WHERE kind=$1", kind)
        if wm is None:
            return
        await upsert_hourly_cache(conn, sealer, kind=kind, payload=payload, occurred_at=occurred_at)
        await conn.execute(
            "UPDATE screen_hourly_watermark SET max_event_id = GREATEST(max_event_id, $2), rebuilt_at = now() WHERE kind=$1",
            kind, int(event_id),
        )


async def rebuild_hourly_cache(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, int]:
    """从权威表 events 100% 完整重建 screen_hourly_cache（排他咨询锁防并发撞主键/水位回退，不修改任何权威历史记录）。"""
    if not sealer.ready:
        return {MAC: 0, SYNCED_KIND: 0}
    counts: dict[str, int] = {}
    async with conn.transaction():
        for kind in (MAC, SYNCED_KIND):
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('screen_hourly:' || $1))", kind)
            await conn.execute("DELETE FROM screen_hourly_cache WHERE kind=$1", kind)
            rows = await conn.fetch(
                """SELECT id, payload, occurred_at FROM events
                   WHERE source = 'mac-collector' AND kind = $1
                   ORDER BY occurred_at ASC, id ASC""",
                kind,
            )
            max_id = 0
            best: dict[tuple[datetime, str], tuple[float, datetime, dict[str, Any]]] = {}
            for r in rows:
                eid = int(r["id"])
                if eid > max_id:
                    max_id = eid
                p = _open(sealer, r["payload"])
                if p is None:
                    continue
                extracted = _hourly_key(kind, p, r["occurred_at"])
                if extracted is None:
                    continue
                ws_utc, dev, mins = extracted
                prev = best.get((ws_utc, dev))
                if prev is None or mins > prev[0] or (mins == prev[0] and r["occurred_at"] < prev[1]):
                    best[(ws_utc, dev)] = (mins, r["occurred_at"], p)
            if best:
                recs = [
                    (ws_utc, kind, dev, mins, occ, sealer.seal(json.dumps(p, ensure_ascii=False, default=str)))
                    for (ws_utc, dev), (mins, occ, p) in best.items()
                ]
                await conn.executemany(
                    """INSERT INTO screen_hourly_cache(hour_utc, kind, host, minutes, occurred_at, payload_sealed)
                       VALUES ($1, $2, $3, $4, $5, $6)
                       ON CONFLICT (hour_utc, kind, host) DO UPDATE
                       SET minutes = EXCLUDED.minutes,
                           occurred_at = EXCLUDED.occurred_at,
                           payload_sealed = EXCLUDED.payload_sealed,
                           updated_at = now()
                       WHERE EXCLUDED.minutes > screen_hourly_cache.minutes
                          OR (EXCLUDED.minutes = screen_hourly_cache.minutes
                              AND EXCLUDED.occurred_at < screen_hourly_cache.occurred_at)""",
                    recs,
                )
            await conn.execute(
                """INSERT INTO screen_hourly_watermark(kind, max_event_id, rebuilt_at)
                   VALUES ($1, $2, now())
                   ON CONFLICT (kind) DO UPDATE
                   SET max_event_id = GREATEST(screen_hourly_watermark.max_event_id, EXCLUDED.max_event_id),
                       rebuilt_at = now()""",
                kind, max_id,
            )
            counts[kind] = len(best)
    return counts


async def _hourly_cache_ready(conn: asyncpg.Connection, kind: str) -> bool:
    wm = await conn.fetchval("SELECT max_event_id FROM screen_hourly_watermark WHERE kind=$1", kind)
    if wm is None:
        return False
    newer = await conn.fetchval(
        "SELECT 1 FROM events WHERE source = 'mac-collector' AND kind = $1 AND id > $2 LIMIT 1",
        kind, int(wm),
    )
    return newer is None


async def _rows_materialized(
    conn: asyncpg.Connection, sealer: Sealer, kind: str, lo: datetime, hi: datetime,
) -> list[tuple[dict[str, Any], datetime]]:
    out: list[tuple[dict[str, Any], datetime]] = []
    for r in await conn.fetch(
        """SELECT payload_sealed, occurred_at FROM screen_hourly_cache
           WHERE kind = $1
             AND (
               (host LIKE $5 AND occurred_at >= $4 AND occurred_at < $3)
               OR (host NOT LIKE $5 AND hour_utc >= $2 AND hour_utc < $3)
             )
           ORDER BY occurred_at ASC, hour_utc ASC""",
        kind, lo - 2 * HOUR, hi + 2 * HOUR, lo, f"{_NOWIN_PREFIX}%",
    ):
        p = _open(sealer, r["payload_sealed"])
        if p is not None:
            out.append((p, r["occurred_at"]))
    return out


async def latest(conn: asyncpg.Connection) -> tuple[datetime | None, datetime | None]:
    """电脑、手机两路最近一条原始记录的时间（数据源登记表判新旧用，计划阶段 3.1）。"""
    mac = await conn.fetchval("SELECT max(occurred_at) FROM events WHERE source = 'mac-collector' AND kind = $1", MAC)
    phone = await conn.fetchval("SELECT max(occurred_at) FROM events WHERE kind = ANY($1::text[])", [SYNCED_KIND, LIVE_KIND])
    return mac, phone


async def load(conn: asyncpg.Connection, sealer: Sealer, start: datetime, end: datetime, *,
               now: datetime, tz: tzinfo | None = None) -> ScreenTime:
    """读 [start, end) 这一段的电脑和手机屏幕时长。start / end 带时区，由调用方按自己的日界定；
    tz 是「哪个小时」按哪里的钟点算，不传就用 start 的时区。now 是现在：实时那一路还开着的 App 算到现在。"""
    tz = tz or start.tzinfo or timezone.utc
    names = await phone_apps.device_names(conn, sealer)
    # 事件时间是窗口的结束；物化水位就绪时直读去重后的 screen_hourly_cache，否则走新时序索引读权威 events
    mac_records = (
        await _rows_materialized(conn, sealer, MAC, start, end)
        if await _hourly_cache_ready(conn, MAC)
        else await _rows(conn, sealer, "mac-collector", MAC, start, end + 2 * HOUR)
    )
    synced_until = await conn.fetchval(
        "SELECT max(occurred_at) FROM events WHERE source = 'mac-collector' AND kind = $1", SYNCED_KIND)
    if synced_until:
        synced_records = (
            await _rows_materialized(conn, sealer, SYNCED_KIND, start, end)
            if await _hourly_cache_ready(conn, SYNCED_KIND)
            else await _rows(conn, sealer, "mac-collector", SYNCED_KIND, start, end + 2 * HOUR)
        )
    else:
        synced_records = []
    # synced_until 优先取 iPhone 同步记录的最大窗口结束，避免 iPad 同步更快压死 iPhone 实时路
    iphone_ends = [
        window_start(p, occ, tz) + HOUR
        for p, occ in synced_records
        if isinstance(p, dict) and "ipad" not in str(p.get("host") or p.get("device") or "").lower()
    ]
    if iphone_ends and synced_until is not None:
        iphone_max = max(iphone_ends)
        if iphone_max < synced_until and end <= synced_until:
            synced_until = iphone_max

    # 实时那一路：一段最长算一小时，所以往前多读一小时（跨进这一段的那段配得上），往后多读一小时（看它在哪关的）
    events = []
    for p, _ in await _rows(conn, sealer, "iphone", LIVE_KIND, start - HOUR, end + HOUR):
        at = phone_live.parse_at(p.get("at"))
        ev = str(p.get("event") or "")
        if at is not None and ev in phone_live.EVENTS:
            events.append({"app": phone_live.app_name(p.get("app"), names), "event": ev, "at": at})
    live_payloads: list[dict[str, Any]] = []
    live_spans: tuple[tuple[str, datetime, datetime], ...] = ()
    live: dict[str, Any] | None = None
    live_last = None
    if events:
        times = [e["at"] for e in events]
        tail = end + HOUR
        paired = list(events)
        # 后面还有事件：最后一段是等到了下文的（phone_live 的规矩是最多算一小时），不是「一直没下文」（不算）。
        # 在读到的范围末尾补一个锁屏记号，和把后面的事件都读进来算出来的一样：同一天换一个起止去取，数不变
        if tail <= now and await conn.fetchval(
                "SELECT 1 FROM events WHERE source = 'iphone' AND kind = $2 AND occurred_at >= $1 LIMIT 1", tail, LIVE_KIND):
            paired.append({"app": "", "event": "locked", "at": tail})
        spans, current = phone_live.intervals(paired, now)
        live_spans = tuple(spans)
        live_payloads = phone_live.hourly_payloads(spans, tz=tz)
        live_last = max((t for t in times if t < end), default=None)
        if now - max(times) <= phone_live.LIVE_STALE:
            first = await conn.fetchval(
                "SELECT min(occurred_at) FROM events WHERE source = 'iphone' AND kind = $1", LIVE_KIND) or min(times)
            live = {"first": first, "last": max(times), "now": current}

    mac, phone = combine(mac_records, synced_records, live_payloads, start=start, end=end, tz=tz,
                         synced_until=synced_until, names=names)
    return ScreenTime(start=start, end=end, mac=mac, phone=phone, phone_synced_until=synced_until,
                      live=live, live_last=live_last, phone_live_spans=live_spans)


async def load_computer_detail(
    conn: asyncpg.Connection,
    sealer: Sealer,
    start: datetime,
    end: datetime,
) -> dict[str, Any]:
    """统一读取 [start, end) 内的细粒度电脑活动：窗口主题 Top 15、网页域名 Top 10 与当日 Git 提交。"""
    detail_rows = await _rows(conn, sealer, "mac-collector", "activity.detail", start, end + 2 * HOUR)
    win_totals: dict[tuple[str, str], int] = {}
    dom_totals: dict[tuple[str, str], int] = {}
    for p, occ in detail_rows:
        ws = phone_live.parse_at(p.get("window_start"))
        we = phone_live.parse_at(p.get("window_end")) or occ
        if we <= start or (ws and ws >= end):
            continue
        for w in (p.get("windows") or []):
            if isinstance(w, dict) and w.get("app") and w.get("label"):
                k = (str(w["app"]), str(w["label"]))
                win_totals[k] = win_totals.get(k, 0) + int(w.get("seconds") or 0)
        for d in (p.get("web_domains") or []):
            if isinstance(d, dict) and d.get("domain"):
                k = (str(d["domain"]), str(d.get("label") or ""))
                dom_totals[k] = dom_totals.get(k, 0) + int(d.get("seconds") or 0)

    git_rows = await _rows(conn, sealer, "mac-collector", "git.commits", start - 2 * HOUR, end + 2 * HOUR)
    commits: list[dict[str, Any]] = []
    seen_sha: set[str] = set()
    for p, _ in git_rows:
        for c in (p.get("commits") or []):
            if not isinstance(c, dict):
                continue
            sha = str(c.get("sha") or "")
            if not sha or sha in seen_sha:
                continue
            at_dt = phone_live.parse_at(c.get("at"))
            if at_dt and (at_dt < start or at_dt >= end):
                continue
            seen_sha.add(sha)
            commits.append({
                "repo": str(c.get("repo") or ""),
                "sha": sha,
                "at": str(c.get("at") or ""),
                "subject": str(c.get("subject") or ""),
            })
    commits.sort(key=lambda x: x["at"])

    return {
        "windows": [
            {"app": k[0], "label": k[1], "minutes": round(sec / 60.0, 1)}
            for k, sec in sorted(win_totals.items(), key=lambda kv: -kv[1])[:15]
            if sec >= 30
        ],
        "web_domains": [
            {"domain": k[0], "label": k[1], "minutes": round(sec / 60.0, 1)}
            for k, sec in sorted(dom_totals.items(), key=lambda kv: -kv[1])[:10]
            if sec >= 30
        ],
        "git_commits": commits[:30],
    }
