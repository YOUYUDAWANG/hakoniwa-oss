"""核心层纯事件听歌投影（零 Music 域导入与零 music_* 裸 SQL，Step 5.3 PR 2）。

负责把核心 `events` 表中 `source='music'`、`kind='play.recorded'` 的影子事件投影为：
1. `day_effective_music_from_events(...)`：与 `music_history.day_effective_music()` / `media_shadow_events.shadow_day_music()` 100% 等价的日页「听了」聚合；
2. `day_music_lines_from_events(...)`：供 `nijika_mcp` 日上下文展示的曲目计数列表；
3. `recent_plays_from_events(...)`：供 `nijika_bridge` 实时脉搏读取近 2 小时听歌记录；
4. `plays_in_window_from_events(...)`：供 `day_techo` / `memory_film` 在 Music 独立拆仓未注册提供器时的平滑降级读取。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import re
from typing import Any
import unicodedata

import asyncpg

from .seal import Sealer

SOURCE = "music"
KIND_PLAY = "play.recorded"
MUSIC_SKIP_SECONDS = 30.0  # 与 music_history.SKIP_SECONDS / media_shadow_events.MUSIC_SKIP_SECONDS 完全一致
BANDS: tuple[tuple[int, int, str], ...] = (
    (0, 5, "深夜"),
    (5, 11, "早上"),
    (11, 18, "下午"),
    (18, 24, "晚上"),
)


def _open_payload(sealer: Sealer | None, raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        opened = sealer.open(raw) if (sealer is not None and isinstance(raw, str)) else raw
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


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_effective_music_play(*, outcome: str, duration: float, listened: float) -> bool:
    """与 music_history.day_effective_music 完全一致的有效收听判定（排除 skipped 与无效短播放）。"""
    out = str(outcome or "").strip()
    if out == "skipped":
        return False
    dur = float(duration or 0.0)
    lis = float(listened or 0.0)
    return out == "finished" or lis >= MUSIC_SKIP_SECONDS or (dur > 0.0 and lis >= dur / 2.0)


def song_key_fallback(title: str, artist: str = "") -> str:
    """无 Music 域注册时的轻量曲目归一键。"""
    def _norm(s: str) -> str:
        t = unicodedata.normalize("NFKC", str(s or "")).lower().strip()
        return re.sub(r"\s+", " ", t)

    return f"{_norm(title)}|{_norm(artist)}"


def _owner_matches(row_owner: str, want_owner: str) -> bool:
    if not want_owner:
        return True
    if row_owner == want_owner:
        return True
    return want_owner == "owner" and row_owner.startswith("owner:")


async def _load_plays_in_window(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    lo: datetime,
    hi: datetime,
    *,
    only_effective: bool = True,
    owner: str = "",
) -> list[dict[str, Any]]:
    lo_utc = _utc(lo)
    hi_utc = _utc(hi)
    rows = await conn.fetch(
        """SELECT id, occurred_at, payload FROM events
           WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
             AND occurred_at >= $3 AND occurred_at < $4
           ORDER BY id ASC""",
        SOURCE,
        KIND_PLAY,
        lo_utc - timedelta(days=1),
        hi_utc + timedelta(days=1),
    )
    seen: dict[str, dict[str, Any]] = {}
    for r in rows:
        p = _open_payload(sealer, r["payload"])
        if not p:
            continue
        outcome = str(p.get("outcome") or "")
        duration = float(p.get("duration") or 0.0)
        listened = float(p.get("listened") or 0.0)
        if only_effective and not is_effective_music_play(outcome=outcome, duration=duration, listened=listened):
            continue
        row_owner = str(p.get("owner") or "owner")
        if owner and not _owner_matches(row_owner, owner):
            continue
        st = _parse_dt(p.get("started_at")) or _parse_dt(r["occurred_at"])
        if st is None:
            continue
        ed = _parse_dt(p.get("ended_at")) or st
        pid = str(p.get("play_id") or "").strip() or f"ev:{int(r['id'])}"
        if pid not in seen:
            seen[pid] = {
                "play_id": pid,
                "song_id": str(p.get("song_id") or ""),
                "title": str(p.get("title") or ""),
                "artist": str(p.get("artist") or ""),
                "album": str(p.get("album") or ""),
                "duration": duration,
                "listened": listened,
                "outcome": outcome,
                "queued_by": str(p.get("queued_by") or "user"),
                "started_by": str(p.get("started_by") or "user"),
                "started_at": st,
                "ended_at": ed,
                "owner": row_owner,
                "bpm": None,
                "energy": None,
                "calm": None,
            }
    return [item for item in seen.values() if lo_utc <= item["started_at"] < hi_utc]


async def day_effective_music_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    lo: datetime,
    hi: datetime,
    *,
    top_limit: int = 15,
) -> dict[str, Any]:
    """仅从 events 表投影日页「听了」聚合结果（与 music_history.day_effective_music 100% 同口径）。"""
    plays = await _load_plays_in_window(conn, sealer, lo, hi, only_effective=True)
    counts: Counter[tuple[str, str]] = Counter()
    for item in plays:
        if item["title"]:
            counts[(item["title"], item["artist"])] += 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[: max(1, int(top_limit))]
    return {
        "plays": len(plays),
        "top": [{"title": t, "artist": a, "times": n} for (t, a), n in ranked],
    }


async def day_music_lines_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    lo: datetime,
    hi: datetime,
    *,
    limit: int = 10,
) -> list[str]:
    """仅从 events 表投影当日听歌摘要行（供 nijika_mcp 上下文使用）。"""
    plays = await _load_plays_in_window(conn, sealer, lo, hi, only_effective=True)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for item in plays:
        title = item["title"]
        artist = item["artist"]
        if not title:
            continue
        key = (title, artist)
        cur = grouped.get(key)
        if cur is None:
            grouped[key] = {"title": title, "artist": artist, "n": 1, "last": item["started_at"]}
        else:
            cur["n"] += 1
            if item["started_at"] > cur["last"]:
                cur["last"] = item["started_at"]
    ordered = sorted(grouped.values(), key=lambda g: (-g["n"], -g["last"].timestamp(), g["title"], g["artist"]))
    return [
        f"《{g['title']}》{g['artist']}" + (f" ×{g['n']}" if g["n"] > 1 else "")
        for g in ordered[: max(1, int(limit))]
    ]


async def recent_plays_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    since: datetime,
    until: datetime | None = None,
    *,
    limit: int = 1,
    require_title: bool = True,
) -> list[dict[str, Any]]:
    """仅从 events 表投影最近播放记录（按 coalesce(ended_at, started_at) 倒序，供实时脉搏使用）。"""
    since_utc = _utc(since)
    until_utc = _utc(until) if until is not None else datetime.now(timezone.utc)
    rows = await conn.fetch(
        """SELECT id, occurred_at, payload FROM events
           WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
             AND occurred_at >= $3 AND occurred_at <= $4
           ORDER BY id DESC""",
        SOURCE,
        KIND_PLAY,
        since_utc - timedelta(days=1),
        until_utc + timedelta(days=1),
    )
    seen: dict[str, dict[str, Any]] = {}
    for r in rows:
        p = _open_payload(sealer, r["payload"])
        if not p:
            continue
        title = str(p.get("title") or "")
        if require_title and not title.strip():
            continue
        st = _parse_dt(p.get("started_at")) or _parse_dt(r["occurred_at"])
        if st is None:
            continue
        ed = _parse_dt(p.get("ended_at")) or st
        if ed < since_utc or st > until_utc:
            continue
        pid = str(p.get("play_id") or "").strip() or f"ev:{int(r['id'])}"
        if pid not in seen:
            seen[pid] = {
                "play_id": pid,
                "song_id": str(p.get("song_id") or ""),
                "title": title,
                "artist": str(p.get("artist") or ""),
                "album": str(p.get("album") or ""),
                "started_at": st,
                "ended_at": ed,
                "_ev_id": int(r["id"]),
            }
    ordered = sorted(seen.values(), key=lambda x: (x["ended_at"], x["_ev_id"]), reverse=True)
    return [{k: v for k, v in item.items() if k != "_ev_id"} for item in ordered[: max(1, int(limit))]]


async def plays_in_window_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    lo: datetime,
    hi: datetime,
    *,
    owner: str = "",
    limit: int = 250,
    newest_first: bool = False,
) -> list[dict[str, Any]]:
    """供手账 / 回忆影院在 Music 独立拆仓未注册提供器时的纯事件降级窗口查询。"""
    plays = await _load_plays_in_window(conn, sealer, lo, hi, only_effective=True, owner=owner)
    plays = [p for p in plays if p["title"]]
    plays.sort(key=lambda p: p["started_at"], reverse=newest_first)
    return plays[: max(1, int(limit))]
