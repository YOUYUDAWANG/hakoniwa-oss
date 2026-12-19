"""书箱（Books）静默影子事件投递与日页逐字段对账（v2.1 Step 3）。

架构约束：
- 仅依赖底层原语（clock / config / seal），绝不反向引入 events.py 或主脑/对话层，
  保证 books.py 满足 import-linter 领域隔离契约且零函数内晚引入；
- 投递写入 events 表固定 source='books'、urgency='quiet'， payload/title 经 Sealer 加密；
- 影子投递统一包裹在子事务（SAVEPOINT）与异常保护内，任何失败绝不阻断阅读进度或划线主流程；
- 绝不碰 life_events 表；日页生产读路径仍保持 books.day_reading，本模块提供影子投影与逐字段对账。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import clock, reading_projection
from .config import get_settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.books_events")

SOURCE = "books"
KIND_SESSION = "reading.session"
KIND_HIGHLIGHT = "reading.highlight"
_MAX_PAYLOAD_BYTES = 64 * 1024


def _iso(v: Any) -> str:
    if isinstance(v, datetime):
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
    if sealer is not None and sealer.ready:
        return sealer
    raw_key = get_settings().seal_key.get_secret_value()
    if raw_key:
        try:
            cand = Sealer(raw_key)
            if cand.ready:
                return cand
        except Exception:  # noqa: BLE001
            return None
    return None


async def _emit_quiet_event(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    kind: str,
    external_id: str,
    occurred_at: datetime,
    title: str,
    payload: dict[str, Any],
    actor: str = "books",
) -> dict[str, Any] | None:
    """在独立 SAVEPOINT 内静默写入 events 表；密钥未就绪或写入异常时记日志跳过，绝不影响主流程。"""
    eff_sealer = _resolve_sealer(sealer)
    if eff_sealer is None:
        log.debug("books shadow event skipped (%s): sealer not configured", kind)
        return None
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    if len(raw.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
        log.warning("books shadow event skipped (%s): payload exceeds 64KB", kind)
        return None
    occ = occurred_at if occurred_at.tzinfo else occurred_at.replace(tzinfo=timezone.utc)
    ext = str(external_id)[:200]
    try:
        async with conn.transaction():
            row = await conn.fetchrow(
                """INSERT INTO events(source, kind, external_id, hash, occurred_at, actor, title, payload, urgency)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'quiet')
                   ON CONFLICT DO NOTHING RETURNING id""",
                SOURCE,
                kind,
                ext,
                _digest(payload),
                occ,
                str(actor or "books")[:80],
                eff_sealer.seal(title[:200]) if title else "",
                eff_sealer.seal(raw),
            )
            if row:
                return {"id": int(row["id"]), "created": True}
            old = await conn.fetchval(
                "SELECT id FROM events WHERE source=$1 AND external_id=$2",
                SOURCE,
                ext,
            )
            return {"id": int(old) if old is not None else None, "created": False}
    except Exception:  # noqa: BLE001
        log.warning("books shadow event emit failed (%s, ext=%s)", kind, ext, exc_info=True)
        return None


async def emit_reading_session(
    conn: asyncpg.Connection,
    *,
    book_id: int,
    title: str,
    authors: str,
    session_id: int,
    started_at: datetime,
    ended_at: datetime,
    reported_at: datetime | None = None,
    delta_seconds: int,
    end_fraction: float,
    chapter_title: str,
    client: str,
    sealer: Sealer | None = None,
    actor: str = "books",
) -> dict[str, Any] | None:
    """投递阅读时长增量影子事件（记录本次 delta_seconds，避免合并会话重复累加）。"""
    delta = int(delta_seconds or 0)
    if delta <= 0:
        return None
    key_ts = reported_at or ended_at
    ended_epoch = int((key_ts if key_ts.tzinfo else key_ts.replace(tzinfo=timezone.utc)).timestamp())
    external_id = f"session:{int(session_id)}:{ended_epoch}:{delta}"
    payload = {
        "book_id": int(book_id),
        "title": str(title or ""),
        "authors": str(authors or ""),
        "session_id": int(session_id),
        "started_at": _iso(started_at),
        "ended_at": _iso(ended_at),
        "delta_seconds": delta,
        "end_fraction": float(end_fraction or 0.0),
        "chapter_title": str(chapter_title or ""),
        "client": str(client or ""),
    }
    return await _emit_quiet_event(
        conn,
        sealer,
        kind=KIND_SESSION,
        external_id=external_id,
        occurred_at=ended_at,
        title=f"阅读 · {str(title or '').strip()[:120]}".strip(" ·"),
        payload=payload,
        actor=actor,
    )


async def emit_reading_highlight(
    conn: asyncpg.Connection,
    *,
    highlight_id: int,
    book_id: int,
    title: str,
    authors: str,
    quote: str,
    note: str,
    chapter_title: str,
    cfi: str,
    color: str,
    action: str,
    created_at: datetime | None,
    updated_at: datetime | None,
    sealer: Sealer | None = None,
    actor: str = "books",
) -> dict[str, Any] | None:
    """投递划线增删改影子事件（使用微秒时间戳+动作版本键防同秒/同事务碰撞）。"""
    act = str(action or "update").strip().lower()
    if act not in ("create", "update", "delete"):
        act = "update"
    eff_at = (clock.now() if act == "delete" else (updated_at or created_at or clock.now()))
    eff_utc = eff_at if eff_at.tzinfo else eff_at.replace(tzinfo=timezone.utc)
    ver_us = int(eff_utc.timestamp() * 1_000_000)
    if act == "update":
        sig = hashlib.sha256(f"{note or ''}\x1f{color or ''}".encode("utf-8")).hexdigest()[:8]
        external_id = f"highlight:{int(highlight_id)}:v{ver_us}:{act}:{sig}"
    else:
        external_id = f"highlight:{int(highlight_id)}:v{ver_us}:{act}"
    payload = {
        "highlight_id": int(highlight_id),
        "book_id": int(book_id),
        "title": str(title or ""),
        "authors": str(authors or ""),
        "quote": str(quote or ""),
        "note": str(note or ""),
        "chapter_title": str(chapter_title or ""),
        "cfi": str(cfi or ""),
        "color": str(color or "amber"),
        "action": act,
        "created_at": _iso(created_at),
        "updated_at": _iso(eff_at),
    }
    return await _emit_quiet_event(
        conn,
        sealer,
        kind=KIND_HIGHLIGHT,
        external_id=external_id,
        occurred_at=eff_utc,
        title=f"划线 · {str(title or '').strip()[:120]}".strip(" ·"),
        payload=payload,
        actor=actor,
    )


async def primary_day_reading(conn: asyncpg.Connection, lo: datetime, hi: datetime) -> dict[str, Any]:
    """日页「读了」现役真源查询（由 books.day_reading 导出，暂不切读路径）。"""
    rows = await conn.fetch(
        """SELECT b.id, b.title, b.authors, sum(rs.duration_seconds) AS secs,
                  (array_agg(rs.end_fraction ORDER BY rs.ended_at DESC))[1] AS frac,
                  (array_agg(rs.chapter_title ORDER BY rs.ended_at DESC))[1] AS chapter,
                  min(rs.started_at) AS first_at
           FROM book_reading_sessions rs JOIN book_downloads b ON b.id = rs.book_id
           WHERE rs.started_at >= $1 AND rs.started_at < $2
           GROUP BY b.id, b.title, b.authors ORDER BY first_at, b.id""",
        lo, hi,
    )
    hl = await conn.fetch(
        """SELECT h.*, b.title FROM book_highlights h JOIN book_downloads b ON b.id = h.book_id
           WHERE h.created_at >= $1 AND h.created_at < $2 ORDER BY h.created_at, h.id LIMIT 40""",
        lo, hi,
    )
    books_out = [
        {
            "book_id": int(r["id"]),
            "title": str(r["title"] or ""),
            "authors": str(r["authors"] or ""),
            "minutes": max(1, round(int(r["secs"] or 0) / 60)),
            "percent": round(float(r["frac"] or 0) * 100),
            "chapter": str(r["chapter"] or ""),
        }
        for r in rows
        if int(r["secs"] or 0) > 0
    ]
    highlights = [
        {
            "book_id": int(r["book_id"]),
            "title": str(r["title"] or ""),
            "quote": str(r["quote"]),
            "note": str(r["note"] or ""),
            "chapter": str(r["chapter_title"] or ""),
        }
        for r in hl
    ]
    return {"books": books_out, "highlights": highlights}


async def shadow_day_reading(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
) -> dict[str, Any]:
    """仅从 events 表（source='books'）影子投影出与 books.day_reading 完全同结构的日页阅读结果。"""
    return await reading_projection.day_reading_from_events(conn, sealer, lo, hi)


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


async def reconcile_day_reading(
    conn: asyncpg.Connection,
    sealer: Sealer,
    lo: datetime,
    hi: datetime,
) -> dict[str, Any]:
    """逐字段比对主表 books.day_reading 与 events 影子投影 shadow_day_reading。"""
    primary = await primary_day_reading(conn, lo, hi)
    shadow = await shadow_day_reading(conn, sealer, lo, hi)
    diffs = (
        _diff_lists("books", primary["books"], shadow["books"])
        + _diff_lists("highlights", primary["highlights"], shadow["highlights"])
    )
    return {
        "matched": len(diffs) == 0,
        "diffs": diffs,
        "primary": primary,
        "shadow": shadow,
    }
