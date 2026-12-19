"""核心层纯事件观影投影（零 Cinema 域导入与零 cinema_watches 裸 SQL，Step 5.2 PR 2）。

负责把核心 `events` 表中 `source='cinema'`、`kind='watch.recorded'` 的影子事件投影为：
1. `day_watches_from_events(...)`：与 `cinema.day_watches()` / `media_shadow_events.shadow_day_cinema()` 100% 等价的日页观影摘要列表；
2. `day_techo_watches_from_events(...)`：供那一天手账 `day_techo.py` 使用的细粒度观影时段列表（`watched >= 120`，含 `first_at`/`last_at`/`finished`）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from typing import Any

import asyncpg

from .seal import Sealer

SOURCE = "cinema"
KIND_WATCH = "watch.recorded"
COUNT_AFTER = 60.0         # 看了不到 1 分钟、又没看完的不算看过（与 cinema.COUNT_AFTER 同口径）
TECHO_MIN_WATCHED = 120.0  # 手账细粒度观影时段阈值（与原 day_techo watched >= 120 同口径）


def _open_payload(sealer: Sealer, raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        opened = sealer.open(raw) if isinstance(raw, str) else raw
        parsed = json.loads(opened) if isinstance(opened, str) else opened
    except Exception:  # noqa: BLE001
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _watch_label(title: str, episode_label: str) -> str:
    return f"《{title}》" + (f"{episode_label}" if episode_label else "")


def _counts(*, watched: float, finished: bool, player: str) -> bool:
    return bool(finished) or float(watched or 0.0) >= COUNT_AFTER or str(player or "browser") != "browser"


def _watch_line(*, title: str, episode_label: str, watched: float, finished: bool, player: str) -> str:
    label = _watch_label(title, episode_label)
    if player != "browser":
        return f"{label}（交给 {'IINA' if player == 'iina' else 'Infuse'} 放的，看了多久不知道）"
    mins = round(float(watched or 0.0) / 60)
    return f"{label}（{'看完了' if finished else f'看了 {mins} 分钟'}）"


async def _load_watches_in_window(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
) -> list[dict[str, Any]]:
    lo_utc = lo if lo.tzinfo else lo.replace(tzinfo=timezone.utc)
    hi_utc = hi if hi.tzinfo else hi.replace(tzinfo=timezone.utc)
    rows = await conn.fetch(
        """SELECT id, occurred_at, payload FROM events
           WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
             AND occurred_at >= $3 AND occurred_at < $4
           ORDER BY id ASC""",
        SOURCE,
        KIND_WATCH,
        lo_utc - timedelta(days=1),
        hi_utc + timedelta(days=1),
    )
    watches: dict[str, dict[str, Any]] = {}
    for r in rows:
        p = _open_payload(sealer, r["payload"])
        if not p:
            continue
        wid = str(p.get("watch_id") or "").strip() or f"ev:{int(r['id'])}"
        st = _parse_dt(p.get("started_at")) or _parse_dt(r["occurred_at"])
        if st is None:
            continue
        watched_val = max(0.0, float(p.get("watched") or 0.0))
        finished_val = bool(p.get("finished"))
        cur = watches.get(wid)
        if cur is None:
            watches[wid] = {
                "watch_id": wid,
                "title": str(p.get("title") or ""),
                "episode_label": str(p.get("episode_label") or ""),
                "player": str(p.get("player") or "browser"),
                "watched": watched_val,
                "finished": finished_val,
                "started_at": st,
            }
        else:
            if watched_val > cur["watched"]:
                cur["watched"] = watched_val
            if finished_val:
                cur["finished"] = True
            if st < cur["started_at"]:
                cur["started_at"] = st
            if p.get("title"):
                cur["title"] = str(p["title"])
            if p.get("episode_label"):
                cur["episode_label"] = str(p["episode_label"])
            if p.get("player"):
                cur["player"] = str(p["player"])

    return [w for w in watches.values() if w["title"] and lo_utc <= w["started_at"] < hi_utc]


async def day_watches_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 10,
) -> list[str]:
    """仅从 events 表投影日页与上下文「看了」摘要列表（与 cinema.day_watches 100% 同口径）。"""
    in_window = await _load_watches_in_window(conn, sealer, lo, hi)
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for w in in_window:
        key = (w["title"], w["episode_label"], w["player"])
        g = grouped.get(key)
        if g is None:
            grouped[key] = {
                "title": w["title"],
                "episode_label": w["episode_label"],
                "player": w["player"],
                "watched": w["watched"],
                "finished": w["finished"],
                "last": w["started_at"],
            }
        else:
            if w["watched"] > g["watched"]:
                g["watched"] = w["watched"]
            if w["finished"]:
                g["finished"] = True
            if w["started_at"] > g["last"]:
                g["last"] = w["started_at"]

    ordered = sorted(grouped.values(), key=lambda g: (g["last"], g["title"], g["episode_label"], g["player"]))
    return [
        _watch_line(
            title=g["title"],
            episode_label=g["episode_label"],
            watched=g["watched"],
            finished=g["finished"],
            player=g["player"],
        )
        for g in ordered
        if _counts(watched=g["watched"], finished=g["finished"], player=g["player"])
    ][: max(1, int(limit))]


async def day_techo_watches_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """仅从 events 表投影那一天手账观影时段列表（与原 cinema_watches watched >= 120 查询 100% 同口径）。"""
    in_window = await _load_watches_in_window(conn, sealer, lo, hi)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for w in in_window:
        if float(w["watched"] or 0.0) < TECHO_MIN_WATCHED:
            continue
        key = (w["title"], w["episode_label"])
        g = grouped.get(key)
        if g is None:
            grouped[key] = {
                "title": w["title"],
                "episode_label": w["episode_label"],
                "first_at": w["started_at"],
                "last_at": w["started_at"],
                "finished": bool(w["finished"]),
            }
        else:
            if w["started_at"] < g["first_at"]:
                g["first_at"] = w["started_at"]
            if w["started_at"] > g["last_at"]:
                g["last_at"] = w["started_at"]
            if w["finished"]:
                g["finished"] = True

    ordered = sorted(grouped.values(), key=lambda g: (g["first_at"], g["title"], g["episode_label"]))
    return ordered[: max(1, int(limit))]
