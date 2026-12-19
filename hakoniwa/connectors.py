"""连接器（Stage 4）：
1. Apple Health（iOS 快捷指令 / Health Auto Export JSON / CSV 批量导入）：每个样本原样存进 health_samples（同一来源同一样本不重复存），
   再按项目的性质合成每日汇总写进 health_metrics；手记的行导入不碰
2. 域名与 TLS 证书到期检查（从隧道域名提取根域名与主机名，查 TLS 证书有效性与 RDAP 注册到期日）
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import re
import ssl
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import httpx

from . import clock, domains, finance, life_state, tokyo_rail
from .seal import Sealer

APPLE_METRIC_MAP: dict[str, tuple[str, str]] = dict(domains.HEALTH_KIND_ALIASES)


def _parse_day(raw: Any, fallback: date, tz: ZoneInfo | None = None) -> date:
    if not raw:
        return fallback
    at = _parse_at(raw)
    if at:
        try:
            dt = datetime.fromisoformat(at.replace(" ", "T"))
            if dt.tzinfo is not None:
                target_tz = tz or clock.zone()
                return dt.astimezone(target_tz).date()
            return dt.date()
        except ValueError:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", str(raw))
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            pass
    return fallback


def _normalize_health_unit(kind: str, unit: str, val: Decimal) -> tuple[str, Decimal]:
    return domains.normalize_health_unit(kind, unit, val)


def _canonical_at_key(at: str | None) -> str:
    """将带时区时间戳统一转成 UTC ISO 作为指纹键，避免 +09:00 与 +00:00 重复算样本。"""
    if not at:
        return ""
    try:
        dt = datetime.fromisoformat(at.replace(" ", "T"))
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return dt.strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return at


def _dec(raw: Any) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        v = Decimal(str(raw).replace(",", "").strip())
        return v if v.is_finite() and abs(v) < Decimal("1e9") else None
    except InvalidOperation:
        return None


# 累加量的导出语义：delta 每段增量、total 当日累计。数据里写了 mode 就按它
HEALTH_MODES = {"delta": "delta", "增量": "delta", "total": "total", "累计": "total"}
AT_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?")


def _parse_at(raw: Any) -> str | None:
    """带时刻的时间收成 YYYY-MM-DD HH:MM:SS[+HH:MM]，交给库按 timestamptz 解析（没写时区的按库的时区，就是用户的时区）。只有日期的返回 None。"""
    m = AT_RE.search(str(raw or ""))
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x or 0) for x in m.groups()[:6])
    tz = m[7] or ""
    if tz == "Z":
        tz = "+00:00"
    elif tz and ":" not in tz:
        tz = f"{tz[:3]}:{tz[3:]}"
    try:
        datetime(y, mo, d, h, mi, s)
        if tz and not (int(tz[1:3]) <= 14 and int(tz[4:6]) < 60):
            return None
    except ValueError:
        return None
    return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{s:02d}{tz}"


def _sample(kind: str, unit: str, val: Decimal, day_raw: Any, at_raw: Any, today_: date, *, note: Any = "",
            source: Any = "", sample_id: Any = "", mode: Any = "", flat: bool = False) -> dict[str, Any]:
    kind = domains.canonical_health_kind(kind)[:40]
    unit, val = _normalize_health_unit(kind, unit[:20], val)
    unit = unit[:20]
    at = _parse_at(at_raw) or _parse_at(day_raw)
    day = _parse_day(day_raw or at_raw, today_)
    if kind in domains.CUMULATIVE_KINDS:
        # 累加量要分清每段增量还是当日累计：数据里写了 mode 就按它；快捷指令平铺格式报的是「今天一共多少」，算累计；
        # 别的格式有具体时刻的是从这一刻开始的一段（Health Auto Export 按天、按小时聚合都是这样），算增量；只有日期的算当天累计。
        mode = HEALTH_MODES.get(str(mode or "").strip().lower()) or ("total" if flat or not at else "delta")
    else:
        mode = "point"
    name = str(source or "").strip()[:80]
    src = f"{domains.IMPORT_SOURCE}/{name}" if name and name != domains.IMPORT_SOURCE else domains.IMPORT_SOURCE
    sid = str(sample_id or "").strip()[:120]
    if sid:
        sid = "id:" + sid
    else:
        # 来源没给样本 ID 就用内容算一个确定的指纹，同一份导出导几次都一样：
        # 有时刻的统一转 UTC 后算键，同一项同一时刻就是同一个样本；
        # 只有日期的连数值一起认。
        at_key = _canonical_at_key(at)
        key = f"{kind}|{at_key}" if at_key else f"{kind}|{day.isoformat()}|{val.normalize():f}|{unit}"
        sid = "fp:" + hashlib.sha256(key.encode()).hexdigest()[:32]
    return {"source": src, "sample_id": sid, "kind": kind, "on_date": day, "at": at, "value": val, "unit": unit,
            "mode": mode, "note": str(note or "")[:200]}


def _sleep_window_note(pt: dict[str, Any], existing_note: Any = "") -> str:
    """若睡眠数据点带有起止时刻（sleepStart/sleepEnd 或 inBedStart/inBedEnd 或 startDate/endDate），编码进备注供复盘还原作息。"""
    base = str(existing_note or "").strip()
    if "sleep_window:" in base:
        return base[:200]
    s_raw = pt.get("sleepStart") or pt.get("asleepStart") or pt.get("inBedStart") or pt.get("startDate") or pt.get("start")
    e_raw = pt.get("sleepEnd") or pt.get("asleepEnd") or pt.get("inBedEnd") or pt.get("endDate") or pt.get("end")
    s_at, e_at = _parse_at(s_raw), _parse_at(e_raw)
    if not s_at or not e_at or s_at == e_at:
        return base[:200]
    tag = f"sleep_window:{s_at}..{e_at}"
    return f"{base} | {tag}"[:200] if base else tag[:200]


def _span_hours(start_raw: Any, end_raw: Any) -> Decimal | None:
    """从睡眠/卧床起止时刻推算持续小时数（如 sleepStart..sleepEnd），跨午夜自动计算真实差值。"""
    s_at, e_at = _parse_at(start_raw), _parse_at(end_raw)
    if not s_at or not e_at:
        return None
    try:
        s_dt = datetime.fromisoformat(s_at.replace(" ", "T"))
        e_dt = datetime.fromisoformat(e_at.replace(" ", "T"))
    except ValueError:
        return None
    if s_dt.tzinfo is None and e_dt.tzinfo is not None:
        s_dt = s_dt.replace(tzinfo=e_dt.tzinfo)
    elif e_dt.tzinfo is None and s_dt.tzinfo is not None:
        e_dt = e_dt.replace(tzinfo=s_dt.tzinfo)
    sec = (e_dt - s_dt).total_seconds()
    if sec <= 0 or sec > 24 * 3600:
        return None
    return Decimal(str(round(sec / 3600.0, 4))).normalize()


def _resolve_sleep_point(
    pt: dict[str, Any],
    kind: str,
    fallback_unit: str,
) -> tuple[str, Decimal, str, Any, Any] | None:
    """解析睡眠/卧床数据点：支持 qty / totalSleep / asleep / 分段阶段求和，缺失数值时从 sleepStart..sleepEnd 推算时长。"""
    stage_str = str(pt.get("value") or "").strip().lower() if isinstance(pt.get("value"), str) else ""
    if stage_str in ("awake", "清醒"):
        return None
    eff_kind = kind
    if kind == "睡眠" and stage_str in ("inbed", "in_bed") and all(pt.get(k) is None for k in ("qty", "totalSleep", "asleep")):
        eff_kind = "卧床时间"

    if eff_kind == "睡眠":
        s_raw = pt.get("sleepStart") or pt.get("asleepStart") or pt.get("startDate") or pt.get("start")
        e_raw = pt.get("sleepEnd") or pt.get("asleepEnd") or pt.get("endDate") or pt.get("end")
        val = None
        for key in ("qty", "totalSleep", "asleep", "value"):
            val = _dec(pt.get(key))
            if val is not None:
                break
        if val is None:
            stage_vals = [
                v for k in ("core", "deep", "rem", "asleepUnspecified", "asleepCore", "asleepDeep", "asleepREM")
                if (v := _dec(pt.get(k))) is not None
            ]
            if stage_vals:
                val = sum(stage_vals, Decimal(0))
    else:
        s_raw = pt.get("inBedStart") or pt.get("startDate") or pt.get("start") or pt.get("sleepStart")
        e_raw = pt.get("inBedEnd") or pt.get("endDate") or pt.get("end") or pt.get("sleepEnd")
        val = None
        for key in ("qty", "inBed", "value"):
            val = _dec(pt.get(key))
            if val is not None:
                break

    if val is not None:
        raw_unit = str(pt.get("units") or pt.get("unit") or "").strip() or fallback_unit or "小时"
    else:
        val = _span_hours(s_raw, e_raw)
        if val is None:
            return None
        raw_unit = "小时"

    day_raw = pt.get("on_date") or pt.get("date") or e_raw or s_raw
    at_raw = pt.get("measured_at") or s_raw or pt.get("date")
    return eff_kind, val, raw_unit, day_raw, at_raw


def parse_apple_health_with_stats(payload: dict[str, Any], today_: date) -> tuple[list[dict[str, Any]], int]:
    """解析全部样本并返回 `(samples, ignored_count)`，任何未识别或无有效值的数据点计入 `ignored`，杜绝静默吞数据。"""
    out: list[dict[str, Any]] = []
    ignored = 0
    top_src, top_mode = payload.get("source"), payload.get("mode")
    if isinstance(payload.get("csv"), str) and payload["csv"].strip():
        reader = csv.DictReader(io.StringIO(payload["csv"].lstrip("\ufeff").strip()))
        for r in reader:
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if k}
            if not any(row.values()):
                continue
            raw_kind = row.get("kind") or row.get("type") or row.get("name") or row.get("项目") or ""
            kind, default_unit = domains.canonical_health_metric(raw_kind, row.get("unit") or row.get("单位") or "")
            val = _dec(row.get("value") or row.get("qty") or row.get("数值"))
            if kind and val is not None:
                out.append(_sample(
                    kind, row.get("unit") or row.get("单位") or default_unit, val,
                    row.get("on_date") or row.get("date") or row.get("日期"), row.get("measured_at") or row.get("start") or row.get("startdate"), today_,
                    note=row.get("note") or row.get("备注"), source=row.get("source") or row.get("来源") or top_src,
                    sample_id=row.get("id") or row.get("uuid") or row.get("sample_id"), mode=row.get("mode") or top_mode))
            else:
                ignored += 1
        return out, ignored

    # Health Auto Export 格式
    auto_metrics = (payload.get("data") or {}).get("metrics") if isinstance(payload.get("data"), dict) else None
    if isinstance(auto_metrics, list):
        for m in auto_metrics:
            if not isinstance(m, dict):
                ignored += 1
                continue
            raw_name = str(m.get("name") or "").strip()
            raw_lower = raw_name.lower()
            metric_unit = str(m.get("units") or m.get("unit") or "").strip()
            pts = m.get("data")
            if not isinstance(pts, list):
                if pts is not None:
                    ignored += 1
                continue
            kind, default_unit = domains.canonical_health_metric(raw_name, metric_unit)
            if not kind and raw_lower != "blood_pressure":
                ignored += len(pts)
                continue
            for pt in pts:
                if not isinstance(pt, dict):
                    ignored += 1
                    continue
                when = pt.get("date") or pt.get("startDate") or pt.get("start")
                pid = str(pt.get("id") or pt.get("uuid") or "")
                extra = {"source": pt.get("source") or m.get("source") or top_src, "mode": pt.get("mode") or m.get("mode") or top_mode}
                if raw_lower == "blood_pressure":
                    # 血压一个点里同时有收缩压和舒张压，拆成两项
                    bp_added = 0
                    for key, bp_kind in (("systolic", "血压收缩"), ("diastolic", "血压舒张")):
                        v = _dec(pt.get(key))
                        if v is not None:
                            out.append(_sample(bp_kind, "mmHg", v, when, when, today_, sample_id=f"{pid}:{key}" if pid else "", **extra))
                            bp_added += 1
                    if bp_added == 0:
                        ignored += 1
                    continue
                if kind in ("睡眠", "卧床时间"):
                    resolved = _resolve_sleep_point(pt, kind, metric_unit or default_unit)
                    if resolved is None:
                        ignored += 1
                        continue
                    eff_kind, val, raw_unit, day_when, at_when = resolved
                    pt_note = _sleep_window_note(pt, pt.get("note"))
                    out.append(_sample(eff_kind, raw_unit, val, day_when, at_when, today_, note=pt_note, sample_id=pid, **extra))
                    continue
                val = _dec(pt.get("qty") if pt.get("qty") is not None else pt.get("Avg"))
                if val is not None:
                    raw_unit = str(pt.get("units") or pt.get("unit") or "").strip() or metric_unit or default_unit
                    out.append(_sample(kind, raw_unit, val, when, when, today_, note=pt.get("note", ""), sample_id=pid, **extra))
                else:
                    ignored += 1
        return out, ignored

    # 显式 metrics 数组
    if isinstance(payload.get("metrics"), list):
        for m in payload["metrics"]:
            if not isinstance(m, dict):
                ignored += 1
                continue
            raw_kind = str(m.get("kind") or m.get("name") or "").strip()
            kind, default_unit = domains.canonical_health_metric(raw_kind, "")
            if not kind:
                ignored += 1
                continue
            if kind in ("睡眠", "卧床时间"):
                resolved = _resolve_sleep_point(m, kind, str(m.get("unit") or m.get("units") or default_unit))
                if resolved is None:
                    ignored += 1
                    continue
                eff_kind, val, raw_unit, day_when, at_when = resolved
                m_note = _sleep_window_note(m, m.get("note"))
                out.append(_sample(
                    eff_kind, raw_unit, val, day_when, at_when, today_,
                    note=m_note, source=m.get("source") or top_src,
                    sample_id=m.get("id") or m.get("uuid") or m.get("sample_id"), mode=m.get("mode") or top_mode))
                continue
            val = _dec(m.get("value") if m.get("value") is not None else m.get("qty"))
            if val is not None:
                out.append(_sample(
                    kind, str(m.get("unit") or m.get("units") or default_unit), val,
                    m.get("on_date") or m.get("date"), m.get("measured_at") or m.get("start") or m.get("startDate"), today_,
                    note=m.get("note"), source=m.get("source") or top_src,
                    sample_id=m.get("id") or m.get("uuid") or m.get("sample_id"), mode=m.get("mode") or top_mode))
            else:
                ignored += 1
        return out, ignored

    # 快捷指令平铺格式
    day_raw = payload.get("on_date") or payload.get("date")
    for k, v in payload.items():
        if k in ("on_date", "date", "note", "source", "mode", "deleted", "deleted_ids"):
            continue
        mapped = APPLE_METRIC_MAP.get(k.lower())
        if mapped is None:
            cand_k, cand_u = domains.canonical_health_metric(k)
            if cand_k != str(k).strip():
                mapped = (cand_k, cand_u)
        val = _dec(v)
        if mapped and val is not None:
            out.append(_sample(mapped[0], mapped[1], val, day_raw, day_raw, today_, note=payload.get("note"), source=top_src, mode=top_mode, flat=True))
        else:
            ignored += 1
    return out, ignored


def parse_apple_health(payload: dict[str, Any], today_: date) -> list[dict[str, Any]]:
    """每个数值解析成一个样本（来源、样本 ID、日期、时刻、单位、数值、增量/累计/测量值）。"""
    return parse_apple_health_with_stats(payload, today_)[0]


def _parse_deleted_health_ids(payload: dict[str, Any]) -> list[str]:
    """解析苹果健康 anchored query 回传的 deletedObjects UUID 列表（用于墓碑删除与重算）。"""
    raw = payload.get("deleted") or payload.get("deleted_ids") or []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        raw_id = item.get("id") or item.get("uuid") or item.get("sample_id") if isinstance(item, dict) else item
        s = str(raw_id or "").strip()[:120]
        if not s:
            continue
        for cand in (s if s.startswith("id:") else f"id:{s}", s):
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out


async def ingest_apple_health(conn: asyncpg.Connection, sealer: Sealer, payload: dict[str, Any], actor: str, today_: date) -> dict[str, int]:
    """导入身体数据：每个样本原样存进 health_samples（同一来源同一样本只存一条，再导入时数值变了才更新），
    支持 HealthKit deletedObjects 墓碑删除并阻断旧批量复活，同事务重算 health_metrics 并标脏 life_dirty。"""
    samples, ignored = parse_apple_health_with_stats(payload, today_)
    deleted_ids = _parse_deleted_health_ids(payload)
    if not samples and not deleted_ids:
        raise domains.Invalid("没有解析出身体数据（支持 weight/sleep/steps/resting_hr/exercise，或 metrics 数组 / CSV / deleted）")
    counts = {"inserted": 0, "updated": 0, "unchanged": 0, "deleted": 0}
    touched: set[tuple[date, str]] = set()
    dirty_days: set[date] = set()
    async with conn.transaction():
        # 两份导入同时到时排队，免得各算一半的汇总
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('hakoniwa:health_import'))")
        if deleted_ids:
            gone_rows = await conn.fetch(
                "SELECT sample_id, on_date, kind FROM health_samples WHERE sample_id = ANY($1::text[])",
                deleted_ids,
            )
            for sid in deleted_ids:
                if sid.startswith("id:"):
                    await conn.execute(
                        "INSERT INTO health_tombstones(sample_id) VALUES ($1) ON CONFLICT (sample_id) DO NOTHING",
                        sid,
                    )
            for gr in gone_rows:
                await conn.execute(
                    """INSERT INTO health_tombstones(sample_id, kind, on_date) VALUES ($1, $2, $3)
                       ON CONFLICT (sample_id) DO UPDATE SET kind = EXCLUDED.kind, on_date = EXCLUDED.on_date""",
                    gr["sample_id"], gr["kind"], gr["on_date"],
                )
                touched.add((gr["on_date"], gr["kind"]))
                dirty_days.add(gr["on_date"])
                if gr["kind"] in ("睡眠", "卧床时间"):
                    dirty_days.add(gr["on_date"] + timedelta(days=1))
            if gone_rows:
                await conn.execute("DELETE FROM health_samples WHERE sample_id = ANY($1::text[])", deleted_ids)
                counts["deleted"] = len(gone_rows)

        tombstoned: set[str] = set()
        if samples:
            cand_ids = list({s["sample_id"] for s in samples})
            tomb_rows = await conn.fetch("SELECT sample_id FROM health_tombstones WHERE sample_id = ANY($1::text[])", cand_ids)
            tombstoned = {str(r["sample_id"]) for r in tomb_rows}

        for s in samples:
            if s["sample_id"] in tombstoned:
                counts["unchanged"] += 1
                continue
            sealed_note = sealer.seal(s["note"]) if s["note"] else ""
            has_sleep_win = "sleep_window:" in (s["note"] or "")
            r = await conn.fetchrow(
                """INSERT INTO health_samples(source, sample_id, kind, on_date, measured_at, value, unit, mode, note, created_by)
                   VALUES ($1, $2, $3, $4, $5::text::timestamptz, $6, $7, $8, $9, $10)
                   ON CONFLICT (source, sample_id) DO UPDATE
                     SET value = EXCLUDED.value, unit = EXCLUDED.unit, mode = EXCLUDED.mode,
                         note = CASE WHEN EXCLUDED.note <> '' THEN EXCLUDED.note ELSE health_samples.note END, updated_at = now()
                     WHERE (health_samples.value, health_samples.unit, health_samples.mode)
                           IS DISTINCT FROM (EXCLUDED.value, EXCLUDED.unit, EXCLUDED.mode)
                        OR (health_samples.note = '' AND EXCLUDED.note <> '')
                        OR ($11::bool AND EXCLUDED.note <> '')
                   RETURNING xmax = 0 AS fresh, on_date, kind""",
                s["source"], s["sample_id"], s["kind"], s["on_date"], s["at"], s["value"], s["unit"], s["mode"],
                sealed_note, actor, has_sleep_win,
            )
            if r is None:
                counts["unchanged"] += 1
                continue
            counts["inserted" if r["fresh"] else "updated"] += 1
            touched.add((r["on_date"], r["kind"]))  # 样本的日期和项目以第一次导入为准
            dirty_days.add(r["on_date"])
            if r["kind"] in ("睡眠", "卧床时间"):
                dirty_days.add(r["on_date"] + timedelta(days=1))
        if touched:
            await _rebuild_health_days(conn, sealer, actor, touched)
        if dirty_days:
            await life_state.mark_dirty(conn, dirty_days, reason="apple_health")
    out = {
        "total": len(samples),
        "inserted": counts["inserted"],
        "updated": counts["updated"],
        "unchanged": counts["unchanged"],
        "ignored": ignored,
    }
    if deleted_ids:
        out["deleted"] = counts["deleted"]
    return out


async def _rebuild_health_days(conn: asyncpg.Connection, sealer: Sealer, actor: str, days: set[tuple[date, str]]) -> None:
    """重算这些天每项的导入汇总（怎么合成见 domains.combine_samples），覆盖 health_metrics 里导入的那一行。
    SQL 里的 'apple_health' 要和 012 迁移里唯一索引的条件一字不差，就是 domains.IMPORT_SOURCE。"""
    keys = sorted(days)
    rows = await conn.fetch(
        """SELECT on_date, kind, source, mode, measured_at, value, unit, note FROM health_samples
           WHERE (on_date, kind) IN (SELECT * FROM unnest($1::date[], $2::text[]))
           ORDER BY on_date, kind, measured_at NULLS FIRST, id""",
        [d for d, _ in keys], [k for _, k in keys])
    groups: dict[tuple[date, str], list[asyncpg.Record]] = {}
    for r in rows:
        groups.setdefault((r["on_date"], r["kind"]), []).append(r)

    def _day_note(kind: str, ss: list[asyncpg.Record]) -> str:
        raw_last = next((s["note"] for s in reversed(ss) if s["note"]), "")
        if kind not in ("睡眠", "卧床时间"):
            return raw_last
        # 睡眠/卧床若有多段分片样本，把当天最早起点到最晚终点合成完整 sleep_window，不让最后一段短分片覆盖掉
        starts: list[datetime] = []
        ends: list[datetime] = []
        for s in ss:
            st = s["measured_at"]
            if isinstance(st, datetime):
                val_f = max(0.0, float(s["value"] or 0.0))
                u = str(s["unit"] or "小时").strip().lower()
                hrs = val_f / 60.0 if u in ("分钟", "min", "mins", "m") else val_f
                if 0.01 <= hrs <= 18.0:
                    starts.append(st)
                    ends.append(st + timedelta(hours=hrs))
        if not starts or not ends:
            return raw_last
        span_tag = f"sleep_window:{min(starts).isoformat()}..{max(ends).isoformat()}"
        plain = sealer.open(raw_last) if raw_last else ""
        base_parts = [p.strip() for p in plain.split("|") if p.strip() and not p.strip().startswith("sleep_window:")]
        base_parts.append(span_tag)
        return sealer.seal(" | ".join(base_parts)[:200])

    await conn.executemany(
        """INSERT INTO health_metrics(on_date, kind, value, unit, note, created_by, source)
           VALUES ($1, $2, $3, $4, $5, $6, 'apple_health')
           ON CONFLICT (on_date, kind) WHERE source = 'apple_health'
           DO UPDATE SET value = EXCLUDED.value, unit = EXCLUDED.unit,
                         note = CASE WHEN EXCLUDED.note <> '' THEN EXCLUDED.note ELSE health_metrics.note END, updated_at = now()""",
        [(d, k, domains.combine_samples(k, ss),
          domains.normalize_health_unit(k, str(ss[-1]["unit"] or "").strip(), Decimal(1))[0] if str(ss[-1]["unit"] or "").strip() else ss[-1]["unit"],
          _day_note(k, ss), actor)
         for (d, k), ss in groups.items()],
    )
    # 某天某项的全部样本都被墓碑删除后，同步移除对应的 apple_health 自动汇总行（手记行不碰）
    emptied = [pair for pair in keys if pair not in groups]
    if emptied:
        await conn.executemany(
            "DELETE FROM health_metrics WHERE on_date = $1 AND kind = $2 AND source = 'apple_health'",
            emptied,
        )


def _tls_not_after(hostname: str, port: int = 443, timeout: float = 5.0) -> date | None:
    import socket
    ctx = ssl.create_default_context()
    with socket.create_connection((hostname, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=hostname) as ssock:
            cert = ssock.getpeercert()
            not_after = cert.get("notAfter") if cert else None
            if not_after:
                dt = datetime.strptime(str(not_after), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
                return dt.date()
    return None


async def check_tls_expiry(hostnames: list[str], today_: date) -> list[dict[str, Any]]:
    """并发检查一组主机名的 TLS 证书到期时间。"""
    unique = sorted({re.sub(r"^https?://", "", h.strip().lower()).split("/")[0].split(":")[0] for h in hostnames if h and "." in h})[:25]

    async def one(h: str) -> dict[str, Any]:
        try:
            exp = await asyncio.to_thread(_tls_not_after, h)
            return {"hostname": h, "expires_on": exp.isoformat() if exp else None, "days_left": (exp - today_).days if exp else None, "ok": exp is not None}
        except Exception as exc:  # noqa: BLE001
            return {"hostname": h, "expires_on": None, "days_left": None, "ok": False, "error": str(exc)[:120]}

    return list(await asyncio.gather(*[one(h) for h in unique]))


SLOT_LABELS = {"plan": "套餐", "renews_on": "下次续费/到期日", "cost": "费用"}


async def update_nenrin_account(nenrin: Any, name: str, data: dict[str, Any], today_: date) -> dict[str, Any]:
    """在「人生」网页上改订阅/账号的套餐、到期日或费用，自动在年轮里写一条取代旧槽位事实的记录。"""
    from . import views

    clean_name = (name or "").strip()
    if not clean_name:
        raise domains.Invalid("账号名不能为空")
    graph = await nenrin.graph(["account"])
    ent = next((e for e in graph if views.norm(e["name"]) == views.norm(clean_name)), None)
    facts_by_id = {f["id"]: f for f in await nenrin.facts(limit=500)}
    superseded: set[int] = set()
    written: list[dict[str, Any]] = []

    for field_key, label in SLOT_LABELS.items():
        if field_key not in data:
            continue
        val = str(data.get(field_key) or "").strip()
        if not val:
            continue
        slot_name = f"account.{field_key}"
        cur_vals = (ent["cur"].get(slot_name) or []) if ent else []
        cur = cur_vals[0] if cur_vals else None
        if cur and str(cur.get("value") or "").strip() == val:
            continue
        old_id = cur.get("fact_id") if cur else None
        old_fact = facts_by_id.get(old_id) if old_id else None
        project = (old_fact.get("project") if old_fact else None) or "个人资源"
        sup = old_id if (isinstance(old_id, int) and old_id not in superseded) else None
        exp_ver = (int(old_fact.get("version") or 1) if old_fact else 1) if sup else None
        scope = (cur.get("scope") or "") if cur else ""

        # 如果被取代的旧事实同时承载了该账号的其他槽位，把其他槽位的最新值也写进正文，避免被一道关掉
        extras = []
        if ent and sup:
            for other_k, other_lbl in SLOT_LABELS.items():
                if other_k == field_key:
                    continue
                other_cur = (ent["cur"].get(f"account.{other_k}") or [None])[0]
                other_val = str(data.get(other_k) or (other_cur.get("value") if other_cur else "") or "").strip()
                if other_val and other_cur and other_cur.get("fact_id") == sup:
                    extras.append(f"{other_lbl} {other_val}")
        extra_str = f"（{'，'.join(extras)}）" if extras else ""
        text = f"{clean_name} 的{label}是 {val}{extra_str}（本人在「人生」资源页更新）。"
        slot_obj: dict[str, Any] = {"slot": slot_name, "subject": clean_name, "value": val}
        if scope:
            slot_obj["scope"] = scope

        from .nenrin import NenrinError
        # 「人生资源页更新…」是程序拼的，不是逐字原话。只有请求里另带的 source_quote 才标用户决定。
        raw_quote = data.get("source_quote")
        verbatim = raw_quote.strip() if isinstance(raw_quote, str) else ""
        if verbatim.startswith("「人生」资源页更新") or verbatim.startswith("人生资源页更新"):
            verbatim = ""
        call_kwargs = dict(
            project=project,
            category="verified",
            text=text,
            source_kind="user_decision" if verbatim else "agent_report",
            evidence_date=today_.isoformat(),
            durable=True,
            slot=slot_obj,
            supersedes=sup,
            expected_version=exp_ver,
        )
        if verbatim:
            call_kwargs["source_quote"] = verbatim
        try:
            res = await nenrin.write_fact(**call_kwargs)
        except NenrinError as exc:
            if "项目不存在" in str(exc):
                res = await nenrin.write_fact(**call_kwargs, new_project=True)
            else:
                raise
        if sup:
            superseded.add(sup)
        written.append({"field": field_key, "value": val, "supersedes": sup, "fact_id": res.get("id") or (res.get("fact") or {}).get("id")})

    if not written:
        raise domains.Invalid("没有变化或没填要改的字段（plan / renews_on / cost）")
    return {"name": clean_name, "updated": written}


async def sync_business_charges(conn: asyncpg.Connection, sealer: Sealer, actor: str = "business-sync") -> dict[str, Any]:
    """常态化调用 finance.sync_charges：将 mail_since 之后的有效 charges 幂等归集入 transactions。"""
    return await finance.sync_charges(conn, sealer, actor)


async def sync_business_and_llm(conn: asyncpg.Connection, sealer: Sealer, payload: dict[str, Any], actor: str, today_: date) -> dict[str, Any]:
    """把 Sub2API/模型网关花费或煤炉/卡店（CardMkt/eBay）日汇总写进 transactions（幂等去重），并返回「人生」管家自身的模型 token 统计。"""
    imported = skipped = 0
    entries = payload.get("entries") if isinstance(payload.get("entries"), list) else ([payload] if payload.get("amount") is not None else [])
    async with conn.transaction():
        for e in entries:
            if not isinstance(e, dict):
                continue
            amt = _dec(e.get("amount"))
            if amt is None or amt <= 0:
                continue
            d = _parse_day(e.get("on_date") or e.get("date"), today_)
            kind = str(e.get("kind") or "llm").strip().lower()
            cur = domains.normalize_currency(e.get("currency"), "USD" if kind == "llm" else "JPY")
            if kind in ("mercari", "ebay", "cardmkt", "shop"):
                direction = str(e.get("direction") or "收入")
                if direction not in ("收入", "支出"):
                    direction = "收入"
                cat = "收入" if direction == "收入" else "公司经营"
                merchant = str(e.get("merchant") or ("メルカリ" if kind == "mercari" else "CardMkt / eBay"))[:160]
                owner = str(e.get("owner") or "公司")
            else:
                direction, cat, owner = "支出", "通讯订阅", str(e.get("owner") or "个人")
                merchant = str(e.get("merchant") or "Sub2API / 模型网关")[:160]
            ext_id = str(e.get("ext_id") or f"{kind}:{d.isoformat()}:{merchant}:{amt}:{cur}")[:80]
            note = str(e.get("note") or "")[:500]
            tx_amt, tx_cur, tx_note = await finance.normalize_ledger_money(
                conn, amt, cur, note=note, source=f"connector:{kind}",
            )
            res = await conn.execute(
                """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                   ON CONFLICT (source, ext_id) WHERE ext_id <> '' DO NOTHING""",
                d, direction, tx_amt, tx_cur, cat, merchant, owner if owner in ("个人", "公司") else "个人",
                ext_id, sealer.seal(tx_note) if tx_note else "", actor, f"connector:{kind}",
            )
            if res == "INSERT 0 1":
                imported += 1
            else:
                skipped += 1

    runs = await conn.fetch(
        """SELECT model, count(*) AS runs, coalesce(sum(tokens_in), 0) AS tin, coalesce(sum(tokens_out), 0) AS tout
           FROM butler_runs WHERE started_at > now() - interval '30 days' GROUP BY model ORDER BY runs DESC"""
    )
    return {
        "imported": imported,
        "skipped": skipped,
        "butler_llm_30d": [{"model": r["model"], "runs": r["runs"], "tokens_in": int(r["tin"]), "tokens_out": int(r["tout"])} for r in runs],
    }


_TRANSIT_CARD_RE = re.compile(r"(suica|pasmo|icoca|kitaca|manaca|toica|pitapa|nimoca|sugoca|hayakaken|定期券|交通|transit)", re.I)
_TRANSIT_MERCHANT_RE = re.compile(
    r"(metro|メトロ|都営|jr|東急|京王|小田急|西武|東武|京成|京急|相鉄|りんかい|ゆりかもめ|モノレール|東京地下鉄|地下鉄|私鉄|鉄道|電車|バス|taxi|タクシー|uber|go\s*app|駅|station|改札|乗車|乗降|入出場|入場|出場|乗換|定期券|公共交通|交通系|transit|乘车|进站|出站)",
    re.I,
)
_FOOD_MERCHANT_RE = re.compile(r"(seven|7-eleven|セブン|lawson|ローソン|familymart|ファミリーマート|ministop|ミニストップ|newdays|starbucks|スターバックス|doutor|ドトール|tully|タリーズ|cafe|カフェ|コーヒー|ラーメン|食堂|弁当|吉野家|松屋|すき家|マクドナルド|mcdonald|ubereats|サイゼリヤ|ガスト|居酒屋|寿司|焼肉|パン|ベーカリー)", re.I)
_NON_TRANSIT_MERCHANT_RE = re.compile(r"(マツモトキヨシ|ツルハ|ウエルシア|ドラッグ|drug|スーパー|イオン|aeon|まいばすけっと|ライフ|西友|seiyu|ドンキ|donki|ヨドバシ|ビックカメラ|ユニクロ|uniqlo|無印|muji|ダイソー|daiso|セリア|amazon|楽天|apple|自販機|vending|coke|コカ|書店|book|clinic|病院|薬局)", re.I)
_MAX_OVERLAND_BATCH = 5000
_MAX_OVERLAND_ACCURACY_M = 300.0
_MAX_APPLE_PAY_BATCH = 500


def _parse_iso_dt_strict(raw: Any, default_tz: Any = timezone.utc) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=default_tz)
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        try:
            v = float(raw)
            if v > 1e12:
                v /= 1000.0
            if 946684800 <= v <= 4102444800:
                return datetime.fromtimestamp(v, tz=timezone.utc)
        except (ValueError, OSError, OverflowError):
            return None
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=default_tz)
    except ValueError:
        return None


def _parse_iso_dt(raw: Any, fallback: datetime) -> datetime:
    parsed = _parse_iso_dt_strict(raw, fallback.tzinfo or timezone.utc)
    return parsed if parsed is not None else fallback


def _detect_currency(raw_currency: Any, amt_str: str) -> str:
    cur_hint = str(raw_currency or "").strip().upper()
    s = (amt_str or "").strip()
    su = s.upper()
    if "CN¥" in s or "RMB" in su or "CNY" in su or "元" in s:
        inferred = "CNY"
    elif "HK$" in s or "HKD" in su:
        inferred = "HKD"
    elif "NT$" in s or "TWD" in su:
        inferred = "TWD"
    elif "US$" in s or "USD" in su or ("$" in s and "HK$" not in s and "NT$" not in s):
        inferred = "USD"
    elif "€" in s or "EUR" in su:
        inferred = "EUR"
    elif "£" in s or "GBP" in su:
        inferred = "GBP"
    elif "₩" in s or "KRW" in su:
        inferred = "KRW"
    elif "₺" in s or "TRY" in su:
        inferred = "TRY"
    elif "JP¥" in s or "JPY" in su or "¥" in s or "円" in s:
        inferred = "JPY"
    else:
        inferred = ""
    hint_ok = bool(cur_hint) and (cur_hint in domains.CURRENCIES or bool(domains._ISO_CURRENCY_RE.match(cur_hint)))
    if hint_ok and (not inferred or cur_hint != "JPY"):
        return cur_hint
    if inferred:
        return inferred
    return cur_hint if hint_ok else "JPY"


def _apple_pay_category(card: str, merchant: str) -> tuple[str, bool]:
    """根据卡片名与商户推断消费分类，并返回是否为交通/乘车交易。
    先识别明确商户类型（铁路/餐饮/零售），避免用 Suica 在便利店/餐馆消费被误判为交通锚点。"""
    m = (merchant or "").strip()
    if _TRANSIT_MERCHANT_RE.search(m):
        return "交通", True
    if _FOOD_MERCHANT_RE.search(m):
        return "餐饮", False
    if _NON_TRANSIT_MERCHANT_RE.search(m):
        return "日用", False
    if _TRANSIT_CARD_RE.search(card or ""):
        # 未提供商户名，或商户名本身也是交通卡/定期券词（如 PASMO定期券、My Suica），按交通处理
        if not m or _TRANSIT_CARD_RE.search(m) or m.lower() == (card or "").strip().lower():
            return "交通", True
        return "其他", False
    return "其他", False


def apple_pay_audit_meta(payload: dict[str, Any]) -> dict[str, Any]:
    """生成不泄露隐私明细的刷卡入库诊断摘要，写入 audit_log.params 便于排错。"""
    items = payload.get("events") or payload.get("transactions")
    if not isinstance(items, list):
        items = [payload] if isinstance(payload, dict) else []
    if not items:
        return {"count": 0}
    has_card = has_merchant = has_amt_raw = has_amt = has_coord = has_loc = transit_hint = 0
    for raw in items:
        if not isinstance(raw, dict):
            continue
        c = str(raw.get("card") or raw.get("card_name") or "").strip()
        m = str(raw.get("merchant") or raw.get("name") or raw.get("title") or "").strip()
        loc = str(raw.get("location_name") or raw.get("location") or "").strip()
        amt_s = str(raw.get("amount") or "").replace(",", "").replace("，", "").strip()
        num_m = re.search(r"-?\d+(?:\.\d+)?", amt_s)
        raw_amt = _dec(num_m.group(0)) if num_m else _dec("0")
        has_card += int(bool(c))
        has_merchant += int(bool(m))
        has_amt_raw += int(bool(amt_s))
        has_amt += int(raw_amt is not None and abs(raw_amt) > 0)
        has_loc += int(bool(loc))
        try:
            lv, lov = raw.get("lat"), raw.get("lon")
            if lv is not None and lov is not None:
                lf, lof = float(lv), float(lov)
                if -90.0 <= lf <= 90.0 and -180.0 <= lof <= 180.0 and not (lf == 0.0 and lof == 0.0):
                    has_coord += 1
        except (TypeError, ValueError):
            pass
        if _apple_pay_category(c, m)[1]:
            transit_hint += 1
    return {
        "count": len(items),
        "has_card": has_card,
        "has_merchant": has_merchant,
        "amt_raw_nonempty": has_amt_raw,
        "amt_gt_0": has_amt,
        "has_coord": has_coord,
        "has_loc": has_loc,
        "transit_hint": transit_hint,
    }


async def _nearest_gps_for_tap(
    conn: asyncpg.Connection,
    sealer: Sealer,
    dt: datetime,
    window_s: int = 180,
) -> tuple[float, float] | None:
    """刷卡上报未带坐标时，从同时间窗内的 gps_points 就近补坐标。"""
    if not hasattr(conn, "fetchrow"):
        return None
    lo = dt - timedelta(seconds=window_s)
    hi = dt + timedelta(seconds=window_s)
    try:
        async with conn.transaction():
            row = await conn.fetchrow(
                """SELECT payload_sealed
                   FROM gps_points
                   WHERE recorded_at >= $1 AND recorded_at <= $2
                   ORDER BY abs(extract(epoch FROM (recorded_at - $3))) ASC
                   LIMIT 1""",
                lo, hi, dt,
            )
    except Exception:  # noqa: BLE001
        return None
    if not row or not row.get("payload_sealed"):
        return None
    try:
        obj = json.loads(sealer.open(row["payload_sealed"]) or "{}")
        lat_f, lon_f = float(obj["lat"]), float(obj["lon"])
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        return None
    if -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0 and not (lat_f == 0.0 and lon_f == 0.0):
        return lat_f, lon_f
    return None


_TRANSIT_PAIR_MIN_S = 180
_TRANSIT_PAIR_MAX_S = 9000


async def _find_open_transit_entry(
    conn: asyncpg.Connection,
    sealer: Sealer,
    dt: datetime,
    card: str,
    station_name: str,
    ext_id: str,
) -> dict[str, Any] | None:
    """查找同卡在 3 分钟～2.5 小时内尚未配对的进站刷卡记录。"""
    if not station_name or not hasattr(conn, "fetch"):
        return None
    lo = dt - timedelta(seconds=_TRANSIT_PAIR_MAX_S)
    hi = dt - timedelta(seconds=_TRANSIT_PAIR_MIN_S)
    try:
        async with conn.transaction():
            rows = await conn.fetch(
                """SELECT id, tapped_at, card, amount, station_name, payload_sealed, ext_id
                   FROM transit_taps
                   WHERE tapped_at >= $1 AND tapped_at <= $2 AND ext_id <> $3
                   ORDER BY tapped_at DESC
                   LIMIT 6""",
                lo, hi, ext_id,
            )
    except Exception:  # noqa: BLE001
        return None
    card_l = (card or "").strip().lower()
    for row in rows:
        rcard = str(row["card"] or "").strip()
        if card_l and rcard and rcard.lower() != card_l:
            continue
        try:
            meta = json.loads(sealer.open(row["payload_sealed"]) or "{}") if row["payload_sealed"] else {}
        except Exception:  # noqa: BLE001
            meta = {}
        # 仅查看该卡最近一条有效刷卡：若已是出站或已配对或已有实付金额，说明上一趟已结束
        if meta.get("tap_role") == "exit" or meta.get("paired_exit") or float(row["amount"] or 0) > 0:
            return None
        entry_st = str(row["station_name"] or "").strip()
        if not entry_st or entry_st == station_name:
            return None
        return {
            "id": row["id"],
            "ext_id": str(row["ext_id"] or ""),
            "tapped_at": row["tapped_at"],
            "station_name": entry_st,
            "card": rcard,
            "meta": meta,
        }
    return None


async def ingest_overland(
    conn: asyncpg.Connection,
    sealer: Sealer,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """接收 Overland iOS App 推送的 GeoJSON locations 批量定位点并加密入库。"""
    locs = payload.get("locations")
    if not isinstance(locs, list):
        locs = []
    if len(locs) > _MAX_OVERLAND_BATCH:
        raise domains.Invalid(f"单批定位点数超过上限（{_MAX_OVERLAND_BATCH}）")
    imported = skipped = 0
    dirty_days: set[date] = set()
    tz_local = clock.zone()
    async with conn.transaction():
        for feat in locs:
            if not isinstance(feat, dict):
                skipped += 1
                continue
            geom = feat.get("geometry") or {}
            coords = geom.get("coordinates") if isinstance(geom, dict) else None
            if not isinstance(coords, list) or len(coords) < 2:
                skipped += 1
                continue
            try:
                lon = float(coords[0])
                lat = float(coords[1])
            except (TypeError, ValueError):
                skipped += 1
                continue
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (lat == 0.0 and lon == 0.0):
                skipped += 1
                continue
            props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
            ts_raw = props.get("timestamp") or feat.get("timestamp")
            dt = _parse_iso_dt_strict(ts_raw, timezone.utc)
            if dt is None:
                skipped += 1
                continue
            spd_raw = props.get("speed")
            try:
                spd = float(spd_raw) if spd_raw is not None else None
                if spd is not None and spd < 0:
                    spd = None
            except (TypeError, ValueError):
                spd = None
            acc_raw = props.get("horizontal_accuracy")
            try:
                acc = float(acc_raw) if acc_raw is not None and float(acc_raw) >= 0 else None
            except (TypeError, ValueError):
                acc = None
            if acc is not None and acc > _MAX_OVERLAND_ACCURACY_M:
                skipped += 1
                continue
            motion_raw = props.get("motion")
            if isinstance(motion_raw, list):
                motion = [str(m).strip() for m in motion_raw if str(m).strip()]
            elif isinstance(motion_raw, str) and motion_raw.strip():
                motion = [motion_raw.strip()]
            else:
                motion = []
            dev_id = str(props.get("device_id") or "")[:64]
            sealed = sealer.seal(json.dumps({
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "speed": round(spd, 2) if spd is not None else None,
                "acc": round(acc, 1) if acc is not None else None,
                "motion": motion,
                "wifi": str(props.get("wifi") or "")[:80],
            }, ensure_ascii=False))
            res = await conn.execute(
                """INSERT INTO gps_points(recorded_at, source, device_id, payload_sealed)
                   VALUES ($1, 'overland', $2, $3)
                   ON CONFLICT (source, device_id, recorded_at) DO NOTHING""",
                dt, dev_id, sealed,
            )
            if res == "INSERT 0 1":
                imported += 1
                dirty_days.add(dt.astimezone(tz_local).date())
            else:
                skipped += 1
        if dirty_days:
            await life_state.mark_dirty(conn, dirty_days, reason="overland")
    return {"result": "ok", "imported": imported, "skipped": skipped}


async def ingest_apple_pay(
    conn: asyncpg.Connection,
    sealer: Sealer,
    payload: dict[str, Any],
    actor: str,
    now_local: datetime,
) -> dict[str, Any]:
    """接收 iPhone 快捷指令「交易（Apple Pay）」自动化事件：全量记入 transactions，并记录交通卡位置锚点。"""
    items = payload.get("events") or payload.get("transactions")
    if not isinstance(items, list):
        items = [payload] if isinstance(payload, dict) else []
    if len(items) > _MAX_APPLE_PAY_BATCH:
        raise domains.Invalid(f"单批交易条数超过上限（{_MAX_APPLE_PAY_BATCH}）")
    imported = skipped = taps = 0
    dirty_days: set[date] = set()
    tz = now_local.tzinfo or clock.zone()
    async with conn.transaction():
        for raw in items:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            ts_raw = raw.get("occurred_at") or raw.get("date") or raw.get("timestamp") or raw.get("at")
            parsed_dt = _parse_iso_dt_strict(ts_raw, tz)
            dt = (parsed_dt if parsed_dt is not None else now_local).astimezone(tz)
            seed_dt = dt if parsed_dt is not None else dt.replace(second=0, microsecond=0)
            card = str(raw.get("card") or raw.get("card_name") or "").strip()[:80]
            merchant = str(raw.get("merchant") or raw.get("name") or raw.get("title") or "").strip()[:160]
            loc_name = str(raw.get("location_name") or raw.get("location") or "").strip()[:160]
            amt_str = str(raw.get("amount") or "").replace(",", "").replace("，", "").strip()
            num_m = re.search(r"-?\d+(?:\.\d+)?", amt_str)
            raw_amt = _dec(num_m.group(0)) if num_m else _dec("0")
            is_neg = amt_str.startswith(("-", "−")) or (raw_amt is not None and raw_amt < 0)
            direction = "收入" if (str(raw.get("direction") or "").strip() == "收入" or is_neg) else "支出"
            amt = abs(raw_amt) if raw_amt is not None else Decimal("0")
            cur = _detect_currency(raw.get("currency"), amt_str)
            cat_hint = str(raw.get("category") or "").strip()
            inferred_cat, is_transit = _apple_pay_category(card, merchant)
            cat = cat_hint if cat_hint in domains.TX_CATEGORIES else inferred_cat
            raw_owner = str(raw.get("owner") or "").strip()
            owner = raw_owner if raw_owner in ("个人", "公司") else "个人"
            lat_v, lon_v = raw.get("lat"), raw.get("lon")
            has_coord = False
            lat_f = lon_f = 0.0
            try:
                if lat_v is not None and lon_v is not None:
                    lat_f, lon_f = float(lat_v), float(lon_v)
                    has_coord = -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0 and not (lat_f == 0.0 and lon_f == 0.0)
            except (TypeError, ValueError):
                has_coord = False

            gps_fallback = False
            if not has_coord:
                fb = await _nearest_gps_for_tap(conn, sealer, dt)
                if fb is not None:
                    lat_f, lon_f = fb
                    has_coord = True
                    gps_fallback = True

            st_hit = tokyo_rail.nearest_station(lat_f, lon_f, max_m=700.0) if has_coord else None
            st_name = st_hit["name"] if st_hit else ""
            if not is_transit and amt == 0:
                non_transit_m = bool(_FOOD_MERCHANT_RE.search(merchant) or _NON_TRANSIT_MERCHANT_RE.search(merchant))
                near_station = st_hit is not None and float(st_hit.get("distance_m", 9999.0)) <= 300.0
                if not non_transit_m and (_TRANSIT_CARD_RE.search(card) or (not card and not merchant and near_station)):
                    is_transit = True
                    if not cat_hint:
                        cat = "交通"

            if not merchant or (card and merchant.lower() == card.lower()):
                display_merchant = (f"{card} {st_name}".strip() if st_name else card) or (f"交通刷卡 {st_name}" if (is_transit and st_name) else "Apple Pay")
            else:
                display_merchant = merchant
            ext_seed = f"{seed_dt.isoformat()}:{card}:{display_merchant}:{direction}:{amt or 0}:{cur}"
            ext_id = str(raw.get("ext_id") or f"ap:{hashlib.sha1(ext_seed.encode('utf-8')).hexdigest()[:24]}")[:80]

            paired_entry: dict[str, Any] | None = None
            fare_info: dict[str, Any] | None = None
            fare_estimated = False
            if is_transit and st_name:
                paired_entry = await _find_open_transit_entry(conn, sealer, dt, card, st_name, ext_id)
                if paired_entry is not None and amt == 0:
                    fare_info = tokyo_rail.estimate_fare(paired_entry["station_name"], st_name)
                    if fare_info and fare_info["fare_yen"] > 0:
                        amt = Decimal(str(fare_info["fare_yen"]))
                        cur = "JPY"
                        direction = "支出"
                        cat = "交通"
                        fare_estimated = True
                        display_merchant = f"{fare_info['from_station']} → {fare_info['to_station']}（估算）"

            tap_written = False
            if is_transit:
                tap_role = "exit" if paired_entry is not None else ("exit" if amt > 0 else "entry")
                tap_payload: dict[str, Any] = {
                    "lat": round(lat_f, 6) if has_coord else None,
                    "lon": round(lon_f, 6) if has_coord else None,
                    "location_name": loc_name,
                    "gps_fallback": gps_fallback,
                    "tap_role": tap_role,
                }
                if paired_entry is not None:
                    tap_payload["from_station"] = paired_entry["station_name"]
                    tap_payload["paired_entry"] = paired_entry["ext_id"]
                if fare_info is not None:
                    tap_payload["fare_estimated"] = True
                    tap_payload["fare_yen"] = fare_info["fare_yen"]
                    tap_payload["fare_operators"] = fare_info["operators"]
                    tap_payload["fare_distance_km"] = fare_info["distance_km"]
                tap_sealed = sealer.seal(json.dumps(tap_payload, ensure_ascii=False))
                tres = await conn.execute(
                    """INSERT INTO transit_taps(tapped_at, card, merchant, amount, station_name, payload_sealed, ext_id)
                       VALUES ($1, $2, $3, $4, $5, $6, $7)
                       ON CONFLICT (ext_id) DO NOTHING""",
                    dt, card, display_merchant, amt, st_name, tap_sealed, ext_id,
                )
                if tres == "INSERT 0 1":
                    taps += 1
                    tap_written = True
                    if paired_entry is not None and paired_entry.get("id") is not None:
                        entry_meta = dict(paired_entry.get("meta") or {})
                        entry_meta["tap_role"] = "entry"
                        entry_meta["paired_exit"] = ext_id
                        await conn.execute(
                            "UPDATE transit_taps SET payload_sealed = $1 WHERE id = $2",
                            sealer.seal(json.dumps(entry_meta, ensure_ascii=False)),
                            paired_entry["id"],
                        )

            tx_written = False
            if amt > 0 and (not fare_estimated or tap_written):
                extra_note = str(raw.get("note") or "").strip()[:120]
                est_note = ""
                if fare_estimated and fare_info is not None:
                    ops_txt = "+".join(fare_info["operators"])
                    disc_txt = f" · 乗継割引-¥{fare_info['transfer_discount']}" if fare_info.get("transfer_discount") else ""
                    est_note = f"估算IC票价 · {ops_txt} {fare_info['distance_km']}km{disc_txt}"
                note_parts = [p for p in (f"卡:{card}" if card else "", f"站:{st_name}" if (st_name and not fare_estimated) else "", loc_name, est_note, extra_note) if p]
                note = " · ".join(note_parts)[:500]
                tx_amt, tx_cur, tx_note = await finance.normalize_ledger_money(
                    conn, amt, cur, note=note, source="connector:apple-pay",
                )
                res = await conn.execute(
                    """INSERT INTO transactions(on_date, amount, currency, category, merchant, ext_id, note, created_by, direction, owner, occurred_at, source)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 'connector:apple-pay')
                       ON CONFLICT (source, ext_id) WHERE ext_id <> '' DO NOTHING""",
                    dt.date(), tx_amt, tx_cur, cat, display_merchant[:160], ext_id,
                    sealer.seal(tx_note) if tx_note else "", actor, direction, owner, dt,
                )
                if res == "INSERT 0 1":
                    imported += 1
                    tx_written = True

            if tx_written or tap_written:
                dirty_days.add(dt.date())
            else:
                skipped += 1
        if imported:
            await finance.mark_dups(conn)
        if dirty_days:
            await life_state.mark_dirty(conn, dirty_days, reason="apple_pay")

    return {"imported": imported, "skipped": skipped, "taps": taps}
