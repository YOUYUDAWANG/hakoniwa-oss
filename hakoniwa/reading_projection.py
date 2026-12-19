"""纯事件表日页阅读投影（核心只读投影层，零 Books 域模块导入）。

从核心 `events` 表（source='books', kind IN ('reading.session', 'reading.highlight')）投影出与历史
`books.day_reading(conn, lo, hi)` 完全等价的日页阅读汇总：
- `reading.session`：按 `[lo - 1d, hi + 1d)` 时间窗索引读取，聚合每个 `session_id` 的增量 `delta_seconds`，
  按会话 `started_at` 精确落窗 `[lo, hi)`；
- `reading.highlight`：先按 `[lo - 1d, hi + 1d)` 时间窗索引定位候选 `highlight_id`，仅对命中的候选
  `highlight:{id}:%` 补拉窗口之后的跨日更新/删除事件并按 `id ASC` 重放，避免无界全表扫描。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from .seal import Sealer

BOOKS_SOURCE = "books"
KIND_SESSION = "reading.session"
KIND_HIGHLIGHT = "reading.highlight"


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


def _open_payload(sealer: Sealer | None, raw: Any) -> dict[str, Any]:
    if not raw or sealer is None or not getattr(sealer, "ready", False):
        return {}
    try:
        opened = sealer.open(str(raw))
        parsed = json.loads(opened)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def day_reading_from_events(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    lo: datetime,
    hi: datetime,
) -> dict[str, Any]:
    """仅从核心 `events` 表投影出每日阅读汇总（books + highlights）。"""
    lo_utc = lo if lo.tzinfo else lo.replace(tzinfo=timezone.utc)
    hi_utc = hi if hi.tzinfo else hi.replace(tzinfo=timezone.utc)
    if sealer is None or not getattr(sealer, "ready", False):
        return {"books": [], "highlights": []}

    # 1) 投影阅读会话：带 ±1 天缓冲索引读取（覆盖跨午夜合并会话），再按 started_at 精确落窗 [lo, hi)
    sess_rows = await conn.fetch(
        """SELECT id, occurred_at, payload FROM events
           WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
             AND occurred_at >= $3 AND occurred_at < $4
           ORDER BY id ASC""",
        BOOKS_SOURCE,
        KIND_SESSION,
        lo_utc - timedelta(days=1),
        hi_utc + timedelta(days=1),
    )
    sessions: dict[int, dict[str, Any]] = {}
    for r in sess_rows:
        p = _open_payload(sealer, r["payload"])
        if not p or p.get("session_id") is None or p.get("book_id") is None:
            continue
        sid = int(p["session_id"])
        bid = int(p["book_id"])
        delta = int(p.get("delta_seconds") or 0)
        if delta <= 0:
            continue
        st = _parse_dt(p.get("started_at"))
        ed = _parse_dt(p.get("ended_at")) or _parse_dt(r["occurred_at"])
        if st is None or ed is None:
            continue
        cur = sessions.get(sid)
        if cur is None:
            sessions[sid] = {
                "session_id": sid,
                "book_id": bid,
                "title": str(p.get("title") or ""),
                "authors": str(p.get("authors") or ""),
                "started_at": st,
                "ended_at": ed,
                "duration_seconds": delta,
                "end_fraction": float(p.get("end_fraction") or 0.0),
                "chapter_title": str(p.get("chapter_title") or ""),
                "last_event_id": int(r["id"]),
            }
        else:
            cur["duration_seconds"] += delta
            if st < cur["started_at"]:
                cur["started_at"] = st
            if ed >= cur["ended_at"]:
                cur["ended_at"] = ed
                cur["end_fraction"] = float(p.get("end_fraction") or 0.0)
                ch = str(p.get("chapter_title") or "")
                if ch:
                    cur["chapter_title"] = ch
                if p.get("title"):
                    cur["title"] = str(p["title"])
                if p.get("authors") is not None:
                    cur["authors"] = str(p["authors"])
                cur["last_event_id"] = int(r["id"])

    by_book: dict[int, list[dict[str, Any]]] = {}
    for s in sessions.values():
        if s["duration_seconds"] > 0 and lo_utc <= s["started_at"] < hi_utc:
            by_book.setdefault(s["book_id"], []).append(s)

    book_entries: list[tuple[datetime, int, dict[str, Any]]] = []
    for bid, items in by_book.items():
        total_secs = sum(int(x["duration_seconds"]) for x in items)
        if total_secs <= 0:
            continue
        first_at = min(x["started_at"] for x in items)
        latest = max(items, key=lambda x: (x["ended_at"], x["last_event_id"]))
        book_entries.append((
            first_at,
            bid,
            {
                "book_id": bid,
                "title": str(latest["title"] or ""),
                "authors": str(latest["authors"] or ""),
                "minutes": max(1, round(total_secs / 60)),
                "percent": round(float(latest["end_fraction"] or 0.0) * 100),
                "chapter": str(latest["chapter_title"] or ""),
            },
        ))
    book_entries.sort(key=lambda x: (x[0], x[1]))
    books_out = [entry for _, _, entry in book_entries]

    # 2) 投影划线（两段有界索引查询，避免无界全表扫描）：
    #    2a) 先查时间窗 [lo - 1d, hi + 1d) 内全部 reading.highlight 事件，收集落窗候选 highlight_id；
    #    2b) 仅对命中的候选 highlight_id，按 external_id 前缀 `highlight:{hid}:%` 补拉窗口之后的跨日 update/delete 事件。
    win_hl_rows = await conn.fetch(
        """SELECT id, occurred_at, payload FROM events
           WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
             AND occurred_at >= $3 AND occurred_at < $4
           ORDER BY id ASC""",
        BOOKS_SOURCE,
        KIND_HIGHLIGHT,
        lo_utc - timedelta(days=1),
        hi_utc + timedelta(days=1),
    )

    hl_state: dict[int, dict[str, Any]] = {}
    candidate_ids: set[int] = set()
    seen_event_ids: set[int] = set()
    max_win_id = 0

    def _apply_hl_row(r: Any) -> None:
        p = _open_payload(sealer, r["payload"])
        if not p or p.get("highlight_id") is None or p.get("book_id") is None:
            return
        hid = int(p["highlight_id"])
        act = str(p.get("action") or "update").strip().lower()
        if act == "delete":
            hl_state.pop(hid, None)
            return
        created_at = _parse_dt(p.get("created_at"))
        prev = hl_state.get(hid)
        if prev is not None and created_at is None:
            created_at = prev["created_at"]
        if created_at is None:
            created_at = _parse_dt(r["occurred_at"])
        if created_at is None:
            return
        if lo_utc <= created_at < hi_utc:
            candidate_ids.add(hid)
        hl_state[hid] = {
            "highlight_id": hid,
            "book_id": int(p["book_id"]),
            "title": str(p.get("title") or (prev["title"] if prev else "") or ""),
            "quote": str(p.get("quote") or (prev["quote"] if prev else "") or ""),
            "note": str(p.get("note") if p.get("note") is not None else (prev["note"] if prev else "")),
            "chapter_title": str(p.get("chapter_title") or (prev["chapter_title"] if prev else "") or ""),
            "created_at": created_at,
        }

    for r in win_hl_rows:
        ev_id = int(r["id"])
        seen_event_ids.add(ev_id)
        if ev_id > max_win_id:
            max_win_id = ev_id
        _apply_hl_row(r)

    if candidate_ids:
        patterns = [f"highlight:{hid}:%" for hid in sorted(candidate_ids)]
        tail_rows = await conn.fetch(
            """SELECT id, occurred_at, payload FROM events
               WHERE source = $1 AND kind = $2 AND status IN ('new', 'routed')
                 AND id > $3
                 AND external_id LIKE ANY($4::text[])
               ORDER BY id ASC""",
            BOOKS_SOURCE,
            KIND_HIGHLIGHT,
            max_win_id,
            patterns,
        )
        for r in tail_rows:
            ev_id = int(r["id"])
            if ev_id in seen_event_ids:
                continue
            seen_event_ids.add(ev_id)
            _apply_hl_row(r)

    hl_in_window = [h for h in hl_state.values() if lo_utc <= h["created_at"] < hi_utc]
    hl_in_window.sort(key=lambda h: (h["created_at"], h["highlight_id"]))
    highlights_out = [
        {
            "book_id": int(h["book_id"]),
            "title": str(h["title"] or ""),
            "quote": str(h["quote"] or ""),
            "note": str(h["note"] or ""),
            "chapter": str(h["chapter_title"] or ""),
        }
        for h in hl_in_window[:40]
    ]
    return {"books": books_out, "highlights": highlights_out}
