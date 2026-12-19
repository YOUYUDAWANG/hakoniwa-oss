"""照片元数据（2026-11-08）。

Mac 采集器直接读照片库的 Photos.sqlite，把新进库或改过的照片的元数据打包成 mac/photos 事件送到进料口；这里按 uuid 落进 photo_assets，
再送同一张只更新收藏、废纸篓、地名。只有元数据没有图：拍摄时间、时区、经纬度、照片 app 自己标的地名、收藏、时长、前后摄像头、原始文件名。
`summary` 给某一天的概况（几张、几段视频、几张收藏、去了哪些地方、几点到几点），「今天」页、日々 app 的一天、管家的 photos 工具都用它。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import clock, life_state, media_shadow_events
from .seal import Sealer

MAX_ITEMS = 200


def _when(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        try:
            d = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def local_date(taken_at: datetime, tz_offset: Any, tz: str) -> date:
    """拍摄地的本地日期：照片带时区偏移就用它，没有就按人生的时区。"""
    if isinstance(tz_offset, (int, float)) and -14 * 3600 <= tz_offset <= 14 * 3600:
        return (taken_at.astimezone(timezone.utc) + timedelta(seconds=int(tz_offset))).date()
    try:
        return taken_at.astimezone(ZoneInfo(tz)).date()
    except Exception:  # noqa: BLE001
        return taken_at.date()


def _num(v: Any) -> str:
    return "" if v is None or isinstance(v, bool) or not isinstance(v, (int, float)) else f"{float(v):.5f}"


def _safe_open_place(sealer: Sealer, raw: Any) -> str:
    if not raw:
        return ""
    try:
        return str(sealer.open(str(raw)) or "")
    except Exception:  # noqa: BLE001
        return ""


async def upsert(
    conn: asyncpg.Connection,
    sealer: Sealer,
    library: str,
    items: list[dict[str, Any]],
    tz: str,
    *,
    actor: str = "photos",
) -> dict[str, int]:
    """落一批照片元数据。返回 {added, updated, skipped}；拍摄日期/废纸篓状态变更时同步标脏新旧日期 life_state。"""
    out = {"added": 0, "updated": 0, "skipped": 0}
    batch = items[:MAX_ITEMS]
    cand_uuids = [
        u for it in batch if isinstance(it, dict)
        and (u := str(it.get("uuid") or "").strip()[:64])
    ]
    existing: dict[str, dict[str, Any]] = {}
    if cand_uuids:
        old_rows = await conn.fetch(
            """SELECT uuid, kind, taken_at, on_date, trashed, favorite, duration, place
               FROM photo_assets WHERE uuid = ANY($1::text[])""",
            list(dict.fromkeys(cand_uuids)),
        )
        existing = {
            str(r["uuid"]): {
                "uuid": str(r["uuid"]),
                "kind": str(r["kind"] or "photo"),
                "taken_at": r["taken_at"],
                "on_date": r["on_date"],
                "trashed": bool(r["trashed"]),
                "favorite": bool(r["favorite"]),
                "duration": round(float(r["duration"] or 0.0), 3),
                "place": _safe_open_place(sealer, r["place"]),
            }
            for r in old_rows
        }

    dirty_days: set[date] = set()
    for it in batch:
        if not isinstance(it, dict):
            out["skipped"] += 1
            continue
        uuid = str(it.get("uuid") or "").strip()[:64]
        taken = _when(it.get("taken_at"))
        if not uuid or taken is None:
            out["skipped"] += 1
            continue
        tz_offset = it.get("tz_offset") if isinstance(it.get("tz_offset"), int) and not isinstance(it.get("tz_offset"), bool) else None
        new_on_date = local_date(taken, tz_offset, tz)
        kind = "video" if str(it.get("kind") or "") == "video" else "photo"
        duration = float(it.get("duration") or 0) if isinstance(it.get("duration"), (int, float)) else 0.0
        fav_flag = bool(it.get("favorite"))
        trashed_flag = bool(it.get("trashed"))
        incoming_place = str(it.get("place") or "")[:120]
        prev = existing.get(uuid)
        row = await conn.fetchrow(
            """INSERT INTO photo_assets(uuid, library, kind, subtype, live, taken_at, tz_offset, on_date, added_at, modified_at, latitude, longitude, place, place_detail,
                                        favorite, trashed, duration, width, height, camera, filename, uti)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22)
               ON CONFLICT (uuid) DO UPDATE SET
                 taken_at = EXCLUDED.taken_at,
                 tz_offset = EXCLUDED.tz_offset,
                 on_date = EXCLUDED.on_date,
                 favorite = EXCLUDED.favorite,
                 trashed = EXCLUDED.trashed,
                 modified_at = coalesce(EXCLUDED.modified_at, photo_assets.modified_at),
                 place = CASE WHEN EXCLUDED.place <> '' THEN EXCLUDED.place ELSE photo_assets.place END,
                 place_detail = CASE WHEN EXCLUDED.place_detail <> '' THEN EXCLUDED.place_detail ELSE photo_assets.place_detail END,
                 latitude = CASE WHEN EXCLUDED.latitude <> '' THEN EXCLUDED.latitude ELSE photo_assets.latitude END,
                 longitude = CASE WHEN EXCLUDED.longitude <> '' THEN EXCLUDED.longitude ELSE photo_assets.longitude END,
                 updated_at = now()
               RETURNING (xmax = 0) AS inserted, uuid, library, kind, live, taken_at, on_date, favorite, trashed, duration, place""",
            uuid, str(library or "")[:40], kind, int(it.get("subtype") or 0) if isinstance(it.get("subtype"), int) else 0, bool(it.get("live")),
            taken, tz_offset, new_on_date, _when(it.get("added_at")), _when(it.get("modified_at")),
            sealer.seal(_num(it.get("lat"))) if _num(it.get("lat")) else "", sealer.seal(_num(it.get("lon"))) if _num(it.get("lon")) else "",
            sealer.seal(incoming_place) if incoming_place else "", sealer.seal(str(it.get("place_detail") or "")[:120]) if it.get("place_detail") else "",
            fav_flag, trashed_flag, duration,
            it.get("width") if isinstance(it.get("width"), int) else None, it.get("height") if isinstance(it.get("height"), int) else None,
            str(it.get("camera") or "")[:10], sealer.seal(str(it.get("filename") or "")[:120]) if it.get("filename") else "", str(it.get("uti") or "")[:60])
        place_plain = incoming_place if incoming_place else (prev["place"] if prev is not None else _safe_open_place(sealer, row["place"]))
        new_snap = {
            "uuid": uuid,
            "kind": str(row["kind"] or "photo"),
            "taken_at": row["taken_at"],
            "on_date": row["on_date"],
            "trashed": bool(row["trashed"]),
            "favorite": bool(row["favorite"]),
            "duration": round(float(row["duration"] or 0.0), 3),
            "place": place_plain,
        }
        changed_shadow = bool(row["inserted"]) or prev is None or new_snap != prev
        if row["inserted"]:
            out["added"] += 1
            if not trashed_flag:
                dirty_days.add(new_on_date)
        else:
            out["updated"] += 1
            if prev is not None:
                old_date = prev["on_date"]
                if old_date != new_on_date:
                    dirty_days.add(old_date)
                    dirty_days.add(new_on_date)
                elif bool(prev["trashed"]) != trashed_flag or bool(prev["favorite"]) != fav_flag:
                    dirty_days.add(new_on_date)
            else:
                dirty_days.add(new_on_date)
        if changed_shadow:
            ver_key = None if row["inserted"] else f"v{int(clock.now().astimezone(timezone.utc).timestamp() * 1_000_000)}"
            await media_shadow_events.emit_photo_observed(
                conn,
                uuid=uuid,
                library=str(row["library"] or ""),
                kind=str(row["kind"] or "photo"),
                live=bool(row["live"]),
                taken_at=row["taken_at"],
                on_date=row["on_date"],
                favorite=bool(row["favorite"]),
                trashed=bool(row["trashed"]),
                duration=float(row["duration"] or 0.0),
                place=place_plain,
                version_key=ver_key,
                sealer=sealer,
                actor=actor,
            )
        existing[uuid] = new_snap
    if dirty_days:
        await life_state.mark_dirty(conn, dirty_days, reason="photos")
    return out


async def summary(conn: asyncpg.Connection, sealer: Sealer, on: date) -> dict[str, Any]:
    """某一天拍的照片概况（不含废纸篓里的）。"""
    rows = await conn.fetch("SELECT taken_at, kind, live, favorite, place, duration FROM photo_assets WHERE on_date = $1 AND NOT trashed ORDER BY taken_at LIMIT 2000", on)
    places: dict[str, int] = {}
    for r in rows:
        if r["place"]:
            p = sealer.open(r["place"])
            places[p] = places.get(p, 0) + 1
    return {
        "on_date": on.isoformat(), "count": len(rows),
        "photos": sum(1 for r in rows if r["kind"] == "photo"), "videos": sum(1 for r in rows if r["kind"] == "video"),
        "favorites": sum(1 for r in rows if r["favorite"]), "video_seconds": round(sum(float(r["duration"] or 0) for r in rows if r["kind"] == "video")),
        "first_at": rows[0]["taken_at"].isoformat() if rows else None, "last_at": rows[-1]["taken_at"].isoformat() if rows else None,
        "places": [{"name": k, "count": v} for k, v in sorted(places.items(), key=lambda kv: -kv[1])],
    }


async def days(conn: asyncpg.Connection, sealer: Sealer, since: date, until: date) -> list[dict[str, Any]]:
    """一段日子里每天的概况（只列有照片的天）。管家工具用。"""
    dates = await conn.fetch("SELECT DISTINCT on_date FROM photo_assets WHERE on_date BETWEEN $1 AND $2 AND NOT trashed ORDER BY on_date", since, until)
    return [await summary(conn, sealer, r["on_date"]) for r in dates]


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT count(*) AS n, max(taken_at) AS latest, max(updated_at) AS updated, count(DISTINCT library) AS libraries FROM photo_assets WHERE NOT trashed")
    return {"count": r["n"], "latest_taken_at": r["latest"].isoformat() if r["latest"] else None, "updated_at": r["updated"].isoformat() if r["updated"] else None,
            "libraries": r["libraries"]}
