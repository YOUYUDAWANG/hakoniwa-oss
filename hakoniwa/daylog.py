"""一天的记录：「日々 Hibi」app 推来的录音转写和到访地点（见 021 迁移）。

推送格式（POST /api/connectors/day-log）：
    {"recordings": [{"id": "…", "device": "手表", "started_at": "2026-11-07T09:00:00+09:00", "ended_at": "…",
                     "on_date": "2026-11-07", "lang": "zh-CN", "transcript": "…", "flagged": false}],
     "visits":     [{"id": "…", "arrived_at": "…", "departed_at": null, "on_date": "2026-11-07", "name": "…", "area": "…"}]}
同一个 id 再推只更新那一条（补离开时间、改标记、重新转写）。文字一律加密存。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

import anyio
import asyncpg

from . import domains, life_state
from .seal import Sealer

log = logging.getLogger("hakoniwa.daylog")

MAX_ITEMS = 500          # 一次最多推这么多条，app 那边按这个分批
MAX_TRANSCRIPT = 20000   # 一段 5 分钟的转写远到不了这么长，防止误传大块文本


def _ts(v: Any, field: str, required: bool = True) -> datetime | None:
    if v in (None, ""):
        if required:
            raise domains.Invalid(f"缺 {field}")
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError as exc:
        raise domains.Invalid(f"{field} 不是 ISO 时间：{v}") from exc
    if t.tzinfo is None:
        raise domains.Invalid(f"{field} 要带时区：{v}")
    return t


def _day(v: Any, fallback: datetime) -> date:
    if v in (None, ""):
        return fallback.date()
    try:
        return date.fromisoformat(str(v))
    except ValueError as exc:
        raise domains.Invalid(f"on_date 不是 YYYY-MM-DD：{v}") from exc


def _cid(item: dict[str, Any]) -> str:
    cid = str(item.get("id") or "").strip()
    if not cid or len(cid) > 120:
        raise domains.Invalid("每条都要有 id（不超过 120 字）")
    return cid


def parse(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    recs_in, visits_in = payload.get("recordings") or [], payload.get("visits") or []
    if not isinstance(recs_in, list) or not isinstance(visits_in, list):
        raise domains.Invalid("recordings、visits 要是数组")
    if not recs_in and not visits_in:
        raise domains.Invalid("没有 recordings 也没有 visits")
    if len(recs_in) + len(visits_in) > MAX_ITEMS:
        raise domains.Invalid(f"一次最多 {MAX_ITEMS} 条，请分批")
    recs = []
    for r in recs_in:
        if not isinstance(r, dict):
            raise domains.Invalid("recordings 里每条要是对象")
        start, end = _ts(r.get("started_at"), "started_at"), _ts(r.get("ended_at"), "ended_at")
        if end < start:
            raise domains.Invalid("ended_at 早于 started_at")
        text = str(r.get("transcript") or "")
        if len(text) > MAX_TRANSCRIPT:
            raise domains.Invalid(f"transcript 超过 {MAX_TRANSCRIPT} 字")
        recs.append({"client_id": _cid(r), "device": str(r.get("device") or "")[:40], "started_at": start, "ended_at": end,
                     "on_date": _day(r.get("on_date"), start), "lang": str(r.get("lang") or "")[:20],
                     "transcript": text, "flagged": bool(r.get("flagged"))})
    visits = []
    for v in visits_in:
        if not isinstance(v, dict):
            raise domains.Invalid("visits 里每条要是对象")
        arr, dep = _ts(v.get("arrived_at"), "arrived_at"), _ts(v.get("departed_at"), "departed_at", required=False)
        if dep is not None and dep < arr:
            raise domains.Invalid("departed_at 早于 arrived_at")
        visits.append({"client_id": _cid(v), "arrived_at": arr, "departed_at": dep, "on_date": _day(v.get("on_date"), arr),
                       "name": str(v.get("name") or "")[:200], "area": str(v.get("area") or "")[:200]})
    return recs, visits


async def ingest(conn: asyncpg.Connection, sealer: Sealer, payload: dict[str, Any], actor: str) -> dict[str, int]:
    recs, visits = parse(payload)
    out = {"recordings_inserted": 0, "recordings_updated": 0, "visits_inserted": 0, "visits_updated": 0}
    async with conn.transaction():
        for r in recs:
            fresh = await conn.fetchval(
                """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                   ON CONFLICT (client_id) DO UPDATE SET device = EXCLUDED.device, started_at = EXCLUDED.started_at,
                     ended_at = EXCLUDED.ended_at, on_date = EXCLUDED.on_date, lang = EXCLUDED.lang,
                     transcript = CASE WHEN EXCLUDED.transcript <> '' THEN EXCLUDED.transcript ELSE day_recordings.transcript END,
                     flagged = EXCLUDED.flagged, updated_at = now()
                   RETURNING xmax = 0""",
                r["client_id"], r["device"], r["started_at"], r["ended_at"], r["on_date"], r["lang"],
                sealer.seal(r["transcript"]) if r["transcript"] else "", r["flagged"], actor)
            out["recordings_inserted" if fresh else "recordings_updated"] += 1
        for v in visits:
            fresh = await conn.fetchval(
                """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
                   VALUES ($1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT (client_id) DO UPDATE SET
                     arrived_at = CASE
                       WHEN EXCLUDED.departed_at IS NOT NULL
                        AND EXCLUDED.arrived_at = EXCLUDED.departed_at
                        AND place_visits.arrived_at <= EXCLUDED.departed_at
                       THEN place_visits.arrived_at
                       ELSE EXCLUDED.arrived_at
                     END,
                     departed_at = coalesce(EXCLUDED.departed_at, place_visits.departed_at), on_date = EXCLUDED.on_date,
                     name = CASE WHEN EXCLUDED.name <> '' THEN EXCLUDED.name ELSE place_visits.name END,
                     area = CASE WHEN EXCLUDED.area <> '' THEN EXCLUDED.area ELSE place_visits.area END, updated_at = now()
                   RETURNING xmax = 0""",
                v["client_id"], v["arrived_at"], v["departed_at"], v["on_date"],
                sealer.seal(v["name"]) if v["name"] else "", sealer.seal(v["area"]) if v["area"] else "", actor)
            out["visits_inserted" if fresh else "visits_updated"] += 1
        dirty_days = {r["on_date"] for r in recs} | {v["on_date"] for v in visits}
        if dirty_days:
            await life_state.mark_dirty(conn, dirty_days, reason="daylog")
    return out


async def day(conn: asyncpg.Connection, sealer: Sealer, on: date) -> dict[str, Any]:
    """某一天的录音转写和到访地点，按时间排好、解密。"""
    def opened(s: str) -> str:
        return sealer.open(s) if s else ""
    from . import photos
    recs = await conn.fetch("SELECT * FROM day_recordings WHERE on_date = $1 ORDER BY started_at, id", on)
    visits = await conn.fetch("SELECT * FROM place_visits WHERE on_date = $1 ORDER BY arrived_at, id", on)
    return {
        "on_date": on.isoformat(),
        "photos": await photos.summary(conn, sealer, on),
        "recordings": [{"id": r["client_id"], "device": r["device"], "started_at": r["started_at"].isoformat(),
                        "ended_at": r["ended_at"].isoformat(), "lang": r["lang"], "transcript": opened(r["transcript"]),
                        "flagged": r["flagged"]} for r in recs],
        "visits": [{"id": v["client_id"], "arrived_at": v["arrived_at"].isoformat(),
                    "departed_at": v["departed_at"].isoformat() if v["departed_at"] else None,
                    "name": opened(v["name"]), "area": opened(v["area"])} for v in visits],
    }


async def coverage(conn: asyncpg.Connection, stale_hours: int = 48) -> dict[str, Any]:
    """「日々 Hibi」随身录音与地点感知状态可见性。"""
    rec_cnt = await conn.fetchval("SELECT count(*) FROM day_recordings")
    rec_7d = await conn.fetchval("SELECT count(*) FROM day_recordings WHERE on_date >= CURRENT_DATE - 6")
    last_rec = await conn.fetchval("SELECT max(created_at) FROM day_recordings")
    visit_cnt = await conn.fetchval("SELECT count(*) FROM place_visits")
    last_visit = await conn.fetchval("SELECT max(created_at) FROM place_visits")

    connected = bool((rec_cnt and rec_cnt > 0) or (visit_cnt and visit_cnt > 0))
    now = datetime.now(timezone.utc)
    stale = bool(connected and last_rec and last_rec < now - timedelta(hours=stale_hours))
    return {
        "connected": connected,
        "recordings_total": rec_cnt or 0,
        "recordings_7d": rec_7d or 0,
        "last_recording_at": last_rec.isoformat() if last_rec else None,
        "visits_total": visit_cnt or 0,
        "last_visit_at": last_visit.isoformat() if last_visit else None,
        "stale": stale,
    }


async def transcribe_segment(
    conn: asyncpg.Connection,
    sealer: Sealer,
    client_id: str,
    transcribe_fn: Any,
    *,
    max_retries: int = 3,
    backoff_seconds: float = 0.5,
) -> dict[str, Any]:
    """录音分段网关调用与重试流水线：
    调用外部/模型网关转写，成功后使用 Sealer 加密保存至 day_recordings。
    若失败则带指数退避重试，保障链路可见性与零静默失败。
    """
    row = await conn.fetchrow("SELECT id, client_id, transcript FROM day_recordings WHERE client_id=$1", client_id)
    if not row:
        raise domains.Invalid(f"未找到录音分段: {client_id}")

    last_err: Exception | None = None
    text: str | None = None
    for attempt in range(1, max_retries + 1):
        try:
            if asyncio.iscoroutinefunction(transcribe_fn):
                text = await transcribe_fn(client_id)
            else:
                text = transcribe_fn(client_id)
            break
        except Exception as exc:
            last_err = exc
            if attempt < max_retries:
                await anyio.sleep(backoff_seconds * (2 ** (attempt - 1)))

    if text is None:
        log.warning("录音分段 %s 网关转写在 %d 次重试后失败: %s", client_id, max_retries, last_err)
        return {"ok": False, "client_id": client_id, "error": str(last_err), "attempts": max_retries}

    sealed_text = sealer.seal(text) if text else ""
    await conn.execute(
        "UPDATE day_recordings SET transcript=$2, updated_at=now() WHERE client_id=$1",
        client_id, sealed_text,
    )
    return {"ok": True, "client_id": client_id, "length": len(text), "sealed": True}
