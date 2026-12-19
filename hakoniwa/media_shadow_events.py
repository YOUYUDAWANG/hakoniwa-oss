"""消费 App（Music / Cinema / Gallery & Photos）静默影子事件双写与日页逐字段对账（v2.1 Step 3B）。

架构约束：
- 仅依赖底层原语（clock / config / seal），绝不反向引入 events.py、day_page.py 或主脑/对话层，
  确保 music_history / cinema / photos / gphotos 满足 import-linter 领域隔离契约且零函数内晚引入；
- 投递写入 events 表固定 source ∈ ('music', 'cinema', 'gallery')、urgency='quiet'，payload/title 经 Sealer 加密；
- 清晰区分 Apple Photos 个人生活感知（gallery / photo.observed，domain='apple_photos'）与
  画廊鉴赏元数据（gallery / photo.curated，domain='gallery_curation'），日页 photos 投影绝不混入画廊壁纸/画作；
- 影子投递统一包裹在子事务（SAVEPOINT）与异常保护内，任何失败绝不阻断主业务写入；
- 绝不碰 life_events 表；日页生产读路径暂不切换，本模块提供影子投影与逐字段对账。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import clock
from .config import get_settings
from . import cinema_projection, music_projection
from .seal import Sealer

log = logging.getLogger("hakoniwa.media_shadow_events")

SOURCE_MUSIC = "music"
KIND_MUSIC_PLAY = "play.recorded"

SOURCE_CINEMA = "cinema"
KIND_CINEMA_WATCH = "watch.recorded"

SOURCE_GALLERY = "gallery"
KIND_PHOTO_OBSERVED = "photo.observed"
KIND_GALLERY_CURATED = "photo.curated"

MUSIC_SKIP_SECONDS = 30.0
CINEMA_COUNT_AFTER = 60.0
_MAX_PAYLOAD_BYTES = 64 * 1024


def _iso(v: Any) -> str:
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v or "")


def _parse_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:32]


def _resolve_sealer(sealer: Sealer | None) -> Sealer | None:
    if sealer is not None:
        return sealer if sealer.ready else None
    raw_key = get_settings().seal_key.get_secret_value()
    if raw_key:
        try:
            cand = Sealer(raw_key)
            if cand.ready:
                return cand
        except Exception:  # noqa: BLE001
            return None
    return None


def _open_payload(sealer: Sealer, raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        opened = sealer.open(str(raw))
        parsed = json.loads(opened)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _window_day(lo: datetime, hi: datetime) -> date:
    """从日页时间窗 [lo, hi) 推导出目标自然日（兼容本地午夜与 UTC 表示的本地午夜）。"""
    del hi
    if lo.tzinfo is not None:
        if lo.hour == 0 and lo.minute == 0 and lo.second == 0 and lo.microsecond == 0:
            return lo.date()
        return lo.astimezone(clock.tz()).date()
    return lo.date()


async def _emit_quiet_event(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    source: str,
    kind: str,
    external_id: str,
    occurred_at: datetime,
    title: str,
    payload: dict[str, Any],
    actor: str,
) -> dict[str, Any] | None:
    """在独立 SAVEPOINT 内静默写入 events 表；密钥未就绪或写入异常时记日志跳过，绝不影响主流程。"""
    eff_sealer = _resolve_sealer(sealer)
    if eff_sealer is None:
        log.debug("%s shadow event skipped (%s): sealer not configured", source, kind)
        return None
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    if len(raw.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
        log.warning("%s shadow event skipped (%s): payload exceeds 64KB", source, kind)
        return None
    occ = occurred_at if occurred_at.tzinfo else occurred_at.replace(tzinfo=timezone.utc)
    ext = str(external_id)[:200]
    try:
        async with conn.transaction():
            row = await conn.fetchrow(
                """INSERT INTO events(source, kind, external_id, hash, occurred_at, actor, title, payload, urgency)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'quiet')
                   ON CONFLICT DO NOTHING RETURNING id""",
                source,
                kind,
                ext,
                _digest(payload),
                occ,
                str(actor or source)[:80],
                eff_sealer.seal(title[:200]) if title else "",
                eff_sealer.seal(raw),
            )
            if row:
                return {"id": int(row["id"]), "created": True}
            old = await conn.fetchval(
                "SELECT id FROM events WHERE source=$1 AND external_id=$2",
                source,
                ext,
            )
            return {"id": int(old) if old is not None else None, "created": False}
    except Exception:  # noqa: BLE001
        log.warning("%s shadow event emit failed (%s, ext=%s)", source, kind, ext, exc_info=True)
        return None


# ---------- Music：有效播放影子事件与日页对账 ----------

def is_effective_music_play(*, outcome: str, duration: float, listened: float) -> bool:
    """与 music_history.day_effective_music 完全一致的有效收听判定（复用 music_projection 单一真源）。"""
    return music_projection.is_effective_music_play(outcome=outcome, duration=duration, listened=listened)


async def emit_music_play(
    conn: asyncpg.Connection,
    *,
    play_id: str,
    song_id: str,
    title: str,
    artist: str,
    album: str = "",
    album_id: str = "",
    duration: float = 0.0,
    listened: float = 0.0,
    position: float = 0.0,
    reason: str = "",
    resumed: bool = False,
    outcome: str = "",
    queued_by: str = "user",
    started_by: str = "user",
    play_source: str = "",
    rec_batch: str = "",
    started_at: datetime,
    ended_at: datetime | None = None,
    owner: str = "owner",
    sealer: Sealer | None = None,
    actor: str = "music",
) -> dict[str, Any] | None:
    """仅对符合 day_page 有效收听口径的播放双写静默影子事件；按 play_id 幂等去重。"""
    if not is_effective_music_play(outcome=outcome, duration=duration, listened=listened):
        return None
    pid = str(play_id or "").strip()
    if not pid:
        return None
    clean_title = str(title or "")[:300]
    clean_artist = str(artist or "")[:300]
    payload = {
        "play_id": pid,
        "song_id": str(song_id or ""),
        "title": clean_title,
        "artist": clean_artist,
        "album": str(album or "")[:300],
        "album_id": str(album_id or ""),
        "duration": float(duration or 0.0),
        "listened": float(listened or 0.0),
        "position": float(position or 0.0),
        "reason": str(reason or ""),
        "resumed": bool(resumed),
        "outcome": str(outcome or ""),
        "queued_by": str(queued_by or "user"),
        "started_by": str(started_by or "user"),
        "play_source": str(play_source or ""),
        "rec_batch": str(rec_batch or ""),
        "started_at": _iso(started_at),
        "ended_at": _iso(ended_at or started_at),
        "owner": str(owner or "owner"),
    }
    label = f"听歌 · {clean_title}" if clean_title else "听歌"
    return await _emit_quiet_event(
        conn,
        sealer,
        source=SOURCE_MUSIC,
        kind=KIND_MUSIC_PLAY,
        external_id=f"play:{pid}",
        occurred_at=started_at,
        title=label,
        payload=payload,
        actor=actor or "music",
    )


async def primary_day_music(
    conn: asyncpg.Connection,
    lo: datetime,
    hi: datetime,
    *,
    top_limit: int = 15,
) -> dict[str, Any]:
    """日页「听了」现役真源查询（与 music_history.day_effective_music 口径完全一致）。"""
    eff_where = """started_at >= $1 AND started_at < $2
                   AND outcome <> 'skipped'
                   AND (outcome = 'finished' OR listened >= $3 OR (duration > 0 AND listened >= duration / 2.0))"""
    total = await conn.fetchval(f"SELECT count(*) FROM music_plays WHERE {eff_where}", lo, hi, MUSIC_SKIP_SECONDS)
    rows = await conn.fetch(
        f"""SELECT title, artist, count(*) AS n
            FROM music_plays
            WHERE {eff_where} AND title <> ''
            GROUP BY title, artist
            ORDER BY n DESC, title COLLATE "C", artist COLLATE "C"
            LIMIT $4""",
        lo,
        hi,
        MUSIC_SKIP_SECONDS,
        max(1, int(top_limit)),
    )
    return {
        "plays": int(total or 0),
        "top": [{"title": r["title"], "artist": r["artist"] or "", "times": int(r["n"])} for r in rows],
    }


async def shadow_day_music(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    top_limit: int = 15,
) -> dict[str, Any]:
    """仅从 events 表（source='music', kind='play.recorded'）影子投影日页听歌结果。"""
    return await music_projection.day_effective_music_from_events(conn, sealer, lo, hi, top_limit=top_limit)


# ---------- Cinema：观看记录影子事件与日页对账 ----------

def _cinema_watch_label(title: str, episode_label: str) -> str:
    return f"《{title}》" + (f"{episode_label}" if episode_label else "")


def _cinema_counts(*, watched: float, finished: bool, player: str) -> bool:
    return bool(finished) or float(watched or 0.0) >= CINEMA_COUNT_AFTER or str(player or "browser") != "browser"


def _cinema_watch_line(*, title: str, episode_label: str, watched: float, finished: bool, player: str) -> str:
    label = _cinema_watch_label(title, episode_label)
    if player != "browser":
        return f"{label}（交给 {'IINA' if player == 'iina' else 'Infuse'} 放的，看了多久不知道）"
    mins = round(float(watched or 0.0) / 60)
    return f"{label}（{'看完了' if finished else f'看了 {mins} 分钟'}）"


async def emit_cinema_watch(
    conn: asyncpg.Connection,
    *,
    watch_id: str,
    item_id: str,
    series_id: str = "",
    kind: str = "",
    title: str = "",
    episode_label: str = "",
    year: int | None = None,
    duration: float = 0.0,
    watched: float = 0.0,
    position: float = 0.0,
    finished: bool = False,
    player: str = "browser",
    started_at: datetime,
    updated_at: datetime | None = None,
    owner: str = "owner",
    sealer: Sealer | None = None,
    actor: str = "cinema",
) -> dict[str, Any] | None:
    """投递观看记录/进度影子事件（按 watch_id + 单调 watched/finished 去重，重复心跳自动幂等折叠）。"""
    wid = str(watch_id or "").strip()
    if not wid:
        return None
    w_val = max(0.0, min(float(watched or 0.0), 86400.0))
    pos_val = max(0.0, min(float(position or 0.0), 86400.0))
    fin = bool(finished)
    w_key = int(round(w_val * 10))
    fin_flag = 1 if fin else 0
    external_id = f"watch:{wid}:w{w_key}:f{fin_flag}"
    clean_title = str(title or "")
    clean_ep = str(episode_label or "")
    payload = {
        "watch_id": wid,
        "item_id": str(item_id or ""),
        "series_id": str(series_id or ""),
        "kind": str(kind or ""),
        "title": clean_title,
        "episode_label": clean_ep,
        "year": year,
        "duration": float(duration or 0.0),
        "watched": w_val,
        "position": pos_val,
        "finished": fin,
        "player": str(player or "browser"),
        "started_at": _iso(started_at),
        "updated_at": _iso(updated_at or started_at),
        "owner": str(owner or "owner"),
    }
    label = f"观影 · {_cinema_watch_label(clean_title, clean_ep)}" if clean_title else "观影"
    return await _emit_quiet_event(
        conn,
        sealer,
        source=SOURCE_CINEMA,
        kind=KIND_CINEMA_WATCH,
        external_id=external_id,
        occurred_at=started_at,
        title=label,
        payload=payload,
        actor=actor or "cinema",
    )


async def primary_day_cinema(
    conn: asyncpg.Connection,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 10,
) -> list[str]:
    """日页「看了」现役真源查询（与 cinema.day_watches 口径完全一致）。"""
    rows = await conn.fetch(
        """SELECT title, episode_label, player, max(watched) AS watched, bool_or(finished) AS finished, max(started_at) AS last
           FROM cinema_watches WHERE started_at >= $1 AND started_at < $2 AND title <> ''
           GROUP BY title, episode_label, player ORDER BY last""",
        lo,
        hi,
    )
    return [
        _cinema_watch_line(
            title=str(r["title"] or ""),
            episode_label=str(r["episode_label"] or ""),
            watched=float(r["watched"] or 0.0),
            finished=bool(r["finished"]),
            player=str(r["player"] or "browser"),
        )
        for r in rows
        if _cinema_counts(
            watched=float(r["watched"] or 0.0),
            finished=bool(r["finished"]),
            player=str(r["player"] or "browser"),
        )
    ][: max(1, int(limit))]


async def shadow_day_cinema(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 10,
) -> list[str]:
    """仅从 events 表（source='cinema', kind='watch.recorded'）影子投影日页观影结果（复用 cinema_projection 唯一实现）。"""
    return await cinema_projection.day_watches_from_events(conn, sealer, lo, hi, limit=limit)


# ---------- Gallery / Photos：Apple Photos 个人生活感知 vs 画廊鉴赏元数据 ----------

async def emit_photo_observed(
    conn: asyncpg.Connection,
    *,
    uuid: str,
    library: str = "",
    kind: str = "photo",
    live: bool = False,
    taken_at: datetime,
    on_date: date | str,
    favorite: bool = False,
    trashed: bool = False,
    duration: float = 0.0,
    place: str = "",
    version_key: str | None = None,
    sealer: Sealer | None = None,
    actor: str = "photos",
) -> dict[str, Any] | None:
    """投递 Apple Photos 个人生活感知影子事件（domain='apple_photos'，供日页 photos 逐字段对账）。"""
    uid = str(uuid or "").strip()[:64]
    if not uid:
        return None
    eff_kind = "video" if str(kind or "") == "video" else "photo"
    day_str = on_date.isoformat() if isinstance(on_date, date) else str(on_date or "")[:10]
    clean_place = str(place or "")[:120]
    dur_val = float(duration or 0.0)
    payload = {
        "domain": "apple_photos",
        "uuid": uid,
        "library": str(library or "")[:40],
        "kind": eff_kind,
        "live": bool(live),
        "taken_at": _iso(taken_at),
        "on_date": day_str,
        "favorite": bool(favorite),
        "trashed": bool(trashed),
        "duration": dur_val,
        "place": clean_place,
    }
    sig = _digest({
        "kind": eff_kind,
        "taken_at": payload["taken_at"],
        "on_date": day_str,
        "favorite": bool(favorite),
        "trashed": bool(trashed),
        "duration": round(dur_val, 3),
        "place": clean_place,
    })[:12]
    ext = f"photo:{uid}:{version_key}:{sig}" if version_key else f"photo:{uid}:{sig}"
    title = f"照片 · {clean_place}" if clean_place else f"照片 · {day_str}"
    return await _emit_quiet_event(
        conn,
        sealer,
        source=SOURCE_GALLERY,
        kind=KIND_PHOTO_OBSERVED,
        external_id=ext,
        occurred_at=taken_at,
        title=title,
        payload=payload,
        actor=actor or "photos",
    )


async def emit_gallery_curated(
    conn: asyncpg.Connection,
    *,
    media_id: int,
    kind: str,
    local_key: str,
    local_src: str = "",
    cat: str = "",
    title: str = "",
    photos_media_id: str = "",
    width: int | None = None,
    height: int | None = None,
    nbytes: int | None = None,
    migrated_at: datetime | None = None,
    action: str = "curated",
    sealer: Sealer | None = None,
    actor: str = "gallery",
) -> dict[str, Any] | None:
    """投递画廊鉴赏元数据影子事件（domain='gallery_curation'，与 Apple Photos 个人生活感知清晰隔离）。"""
    gkind = str(kind or "").strip()[:40]
    lkey = str(local_key or "").strip()[:120]
    if not gkind or not lkey:
        return None
    occ = migrated_at or clock.now()
    payload = {
        "domain": "gallery_curation",
        "media_id": int(media_id),
        "kind": gkind,
        "local_key": lkey,
        "local_src": str(local_src or "")[:300],
        "cat": str(cat or "")[:120],
        "title": str(title or "")[:300],
        "photos_media_id": str(photos_media_id or "")[:200],
        "width": int(width) if width is not None else None,
        "height": int(height) if height is not None else None,
        "nbytes": int(nbytes) if nbytes is not None else None,
        "migrated_at": _iso(occ),
        "action": str(action or "curated")[:40],
    }
    sig = _digest(payload)[:12]
    pmid = str(photos_media_id or "").strip()[:80]
    ext = f"curated:{gkind}:{lkey}:{pmid or sig}"
    label = f"画廊 · {str(title or lkey)[:120]}"
    return await _emit_quiet_event(
        conn,
        sealer,
        source=SOURCE_GALLERY,
        kind=KIND_GALLERY_CURATED,
        external_id=ext,
        occurred_at=occ,
        title=label,
        payload=payload,
        actor=actor or "gallery",
    )


async def primary_day_photos(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    day: date | None = None,
) -> dict[str, Any]:
    """日页「照片」现役真源查询（与 day_page.py 调用 photos.summary 后截取的 8 个字段完全一致）。"""
    target = day or _window_day(lo, hi)
    rows = await conn.fetch(
        """SELECT taken_at, kind, live, favorite, place, duration
           FROM photo_assets WHERE on_date = $1 AND NOT trashed ORDER BY taken_at LIMIT 2000""",
        target,
    )
    places: dict[str, int] = {}
    for r in rows:
        if r["place"]:
            p = sealer.open(r["place"])
            places[p] = places.get(p, 0) + 1
    return {
        "count": len(rows),
        "photos": sum(1 for r in rows if r["kind"] == "photo"),
        "videos": sum(1 for r in rows if r["kind"] == "video"),
        "favorites": sum(1 for r in rows if r["favorite"]),
        "video_seconds": round(sum(float(r["duration"] or 0) for r in rows if r["kind"] == "video")),
        "first_at": rows[0]["taken_at"].isoformat() if rows else None,
        "last_at": rows[-1]["taken_at"].isoformat() if rows else None,
        "places": [{"name": k, "count": v} for k, v in sorted(places.items(), key=lambda kv: -kv[1])],
    }


async def shadow_day_photos(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    day: date | None = None,
) -> dict[str, Any]:
    """仅从 events 表（source='gallery', kind='photo.observed'）影子投影 Apple Photos 个人生活日页概况。"""
    target = day or _window_day(lo, hi)
    target_iso = target.isoformat()
    rows = await conn.fetch(
        """SELECT id, occurred_at, payload FROM events
           WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
           ORDER BY id ASC""",
        SOURCE_GALLERY,
        KIND_PHOTO_OBSERVED,
    )
    assets: dict[str, dict[str, Any]] = {}
    for r in rows:
        p = _open_payload(sealer, r["payload"])
        if not p or p.get("domain") == "gallery_curation":
            continue
        uid = str(p.get("uuid") or "").strip()
        if not uid:
            continue
        taken = _parse_dt(p.get("taken_at")) or _parse_dt(r["occurred_at"])
        if taken is None:
            continue
        prev = assets.get(uid)
        place_val = str(p.get("place") or "")
        if not place_val and prev is not None and not bool(p.get("trashed")):
            place_val = prev["place"]
        assets[uid] = {
            "uuid": uid,
            "kind": "video" if str(p.get("kind") or "") == "video" else "photo",
            "taken_at": taken,
            "on_date": str(p.get("on_date") or "")[:10],
            "favorite": bool(p.get("favorite")),
            "trashed": bool(p.get("trashed")),
            "duration": float(p.get("duration") or 0.0),
            "place": place_val,
        }

    in_day = [a for a in assets.values() if a["on_date"] == target_iso and not a["trashed"]]
    in_day.sort(key=lambda a: (a["taken_at"], a["uuid"]))
    in_day = in_day[:2000]
    places: dict[str, int] = {}
    for a in in_day:
        if a["place"]:
            places[a["place"]] = places.get(a["place"], 0) + 1
    return {
        "count": len(in_day),
        "photos": sum(1 for a in in_day if a["kind"] == "photo"),
        "videos": sum(1 for a in in_day if a["kind"] == "video"),
        "favorites": sum(1 for a in in_day if a["favorite"]),
        "video_seconds": round(sum(float(a["duration"] or 0.0) for a in in_day if a["kind"] == "video")),
        "first_at": in_day[0]["taken_at"].isoformat() if in_day else None,
        "last_at": in_day[-1]["taken_at"].isoformat() if in_day else None,
        "places": [{"name": k, "count": v} for k, v in sorted(places.items(), key=lambda kv: -kv[1])],
    }


# ---------- 逐字段对账 ----------

def _diff_lists(section: str, primary: list[dict[str, Any]], shadow: list[dict[str, Any]]) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    if len(primary) != len(shadow):
        diffs.append({
            "section": section,
            "index": None,
            "field": "__len__",
            "primary": len(primary),
            "shadow": len(shadow),
        })
    for idx in range(min(len(primary), len(shadow))):
        p_item, s_item = primary[idx], shadow[idx]
        for key in sorted(set(p_item) | set(s_item)):
            if p_item.get(key) != s_item.get(key):
                diffs.append({
                    "section": section,
                    "index": idx,
                    "field": key,
                    "primary": p_item.get(key),
                    "shadow": s_item.get(key),
                })
    for idx in range(min(len(primary), len(shadow)), max(len(primary), len(shadow))):
        diffs.append({
            "section": section,
            "index": idx,
            "field": "__item__",
            "primary": primary[idx] if idx < len(primary) else None,
            "shadow": shadow[idx] if idx < len(shadow) else None,
        })
    return diffs


def _diff_str_lists(section: str, primary: list[str], shadow: list[str]) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    if len(primary) != len(shadow):
        diffs.append({
            "section": section,
            "index": None,
            "field": "__len__",
            "primary": len(primary),
            "shadow": len(shadow),
        })
    for idx in range(min(len(primary), len(shadow))):
        if primary[idx] != shadow[idx]:
            diffs.append({
                "section": section,
                "index": idx,
                "field": "line",
                "primary": primary[idx],
                "shadow": shadow[idx],
            })
    for idx in range(min(len(primary), len(shadow)), max(len(primary), len(shadow))):
        diffs.append({
            "section": section,
            "index": idx,
            "field": "__item__",
            "primary": primary[idx] if idx < len(primary) else None,
            "shadow": shadow[idx] if idx < len(shadow) else None,
        })
    return diffs


async def reconcile_day_music(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    top_limit: int = 15,
) -> dict[str, Any]:
    """逐字段比对主表 music_plays（day_effective_music）与 events 影子投影 shadow_day_music。"""
    primary = await primary_day_music(conn, lo, hi, top_limit=top_limit)
    shadow = await shadow_day_music(conn, sealer, lo, hi, top_limit=top_limit)
    diffs: list[dict[str, Any]] = []
    if primary["plays"] != shadow["plays"]:
        diffs.append({
            "section": "summary",
            "index": None,
            "field": "plays",
            "primary": primary["plays"],
            "shadow": shadow["plays"],
        })
    diffs.extend(_diff_lists("top", primary["top"], shadow["top"]))
    return {
        "matched": len(diffs) == 0,
        "diffs": diffs,
        "primary": primary,
        "shadow": shadow,
    }


async def reconcile_day_cinema(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 10,
) -> dict[str, Any]:
    """逐字段比对主表 cinema_watches（day_watches）与 events 影子投影 shadow_day_cinema。"""
    primary = await primary_day_cinema(conn, lo, hi, limit=limit)
    shadow = await shadow_day_cinema(conn, sealer, lo, hi, limit=limit)
    diffs = _diff_str_lists("watched", primary, shadow)
    return {
        "matched": len(diffs) == 0,
        "diffs": diffs,
        "primary": primary,
        "shadow": shadow,
    }


async def reconcile_day_photos(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    day: date | None = None,
) -> dict[str, Any]:
    """逐字段比对主表 photo_assets（day_page photos 口径）与 events 影子投影 shadow_day_photos。"""
    primary = await primary_day_photos(conn, sealer, lo, hi, day=day)
    shadow = await shadow_day_photos(conn, sealer, lo, hi, day=day)
    diffs: list[dict[str, Any]] = []
    for key in ("count", "photos", "videos", "favorites", "video_seconds", "first_at", "last_at"):
        if primary.get(key) != shadow.get(key):
            diffs.append({
                "section": "summary",
                "index": None,
                "field": key,
                "primary": primary.get(key),
                "shadow": shadow.get(key),
            })
    diffs.extend(_diff_lists("places", primary["places"], shadow["places"]))
    return {
        "matched": len(diffs) == 0,
        "diffs": diffs,
        "primary": primary,
        "shadow": shadow,
    }
