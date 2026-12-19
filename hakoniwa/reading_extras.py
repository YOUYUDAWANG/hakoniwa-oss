"""箱庭阅读扩展底座：整本离线助读包、书架管理、全局笔记导出、阅读统计、离线词典移动包与 FB2/MOBI 提取（2026-12-09）。"""

from __future__ import annotations

import asyncio
import gzip
import json
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from . import books, clock, reading_compile, reading_dict, viewer
from .config import Settings

ALLOWED_READING_STATUSES = frozenset({"", "auto", "reading", "finished", "want"})
CUSTOM_COVER_MAX_BYTES = 12 * 1024 * 1024
MOBILE_DICT_GZ_FILENAME = "reading_dicts.db.gz"


async def update_book_metadata(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    title: str | None = None,
    authors: str | None = None,
    reading_status: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """更新书架中单本书的元数据（书名、作者、阅读状态、自定义书单标签）。"""
    if not viewer.writes_allowed():
        raise books.BooksError("只读旁观模式不能修改书架信息")
    bid = int(book_id)
    cur = await books.get_library_record(conn, bid)
    if cur is None:
        raise books.BooksNotFound("找不到这本书的记录")

    sets: list[str] = ["updated_at = now()"]
    params: list[Any] = [bid]

    if title is not None:
        clean_title = " ".join(str(title).split()).strip()[:200]
        if not clean_title:
            raise books.BooksError("书名不能为空")
        params.append(clean_title)
        sets.append(f"title = ${len(params)}")

    if authors is not None:
        clean_authors = " ".join(str(authors).split()).strip()[:200]
        params.append(clean_authors)
        sets.append(f"authors = ${len(params)}")

    if reading_status is not None:
        st = str(reading_status).strip().lower()
        if st not in ALLOWED_READING_STATUSES:
            raise books.BooksError("阅读状态只能是 auto / reading / finished / want")
        params.append("" if st == "auto" else st)
        sets.append(f"reading_status = ${len(params)}")

    if tags is not None:
        clean_tags: list[str] = []
        seen: set[str] = set()
        for t in tags:
            s = " ".join(str(t or "").split()).strip()[:32]
            if s and s.lower() not in seen:
                seen.add(s.lower())
                clean_tags.append(s)
            if len(clean_tags) >= 12:
                break
        params.append(json.dumps(clean_tags, ensure_ascii=False))
        sets.append(f"shelf_tags_json = ${len(params)}")

    await conn.execute(f"UPDATE book_downloads SET {', '.join(sets)} WHERE id = $1", *params)
    updated = await books.get_library_record(conn, bid)
    if updated is not None:
        updated.pop("_file_path", None)
    return {"ok": True, "book": updated}


def _detect_image_ext(data: bytes) -> tuple[str, str]:
    if len(data) < 12:
        raise books.BooksError("封面图片太小或已损坏")
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    raise books.BooksError("封面只支持 JPEG / PNG / WebP 图片")


async def save_custom_cover(
    conn: asyncpg.Connection,
    book_id: int,
    data: bytes,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """为任意书籍写入自定义封面图并更新时间戳。"""
    if not viewer.writes_allowed():
        raise books.BooksError("只读旁观模式不能更换封面")
    bid = int(book_id)
    cur = await books.get_library_record(conn, bid)
    if cur is None:
        raise books.BooksNotFound("找不到这本书的记录")
    if len(data) > CUSTOM_COVER_MAX_BYTES:
        raise books.BooksError("封面图片不能超过 12 MB")
    ext, media = _detect_image_ext(data)
    cache_dir = books.books_dir(settings) / ".covers"
    cache_dir.mkdir(parents=True, exist_ok=True)
    for old_ext in ("jpg", "png", "webp", "gif"):
        (cache_dir / f"{bid}.{old_ext}").unlink(missing_ok=True)
    out = cache_dir / f"{bid}.{ext}"
    tmp = out.with_suffix(f".{ext}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(data)
    tmp.replace(out)
    await conn.execute("UPDATE book_downloads SET cover_updated_at = now(), updated_at = now() WHERE id = $1", bid)
    updated = await books.get_library_record(conn, bid)
    if updated is not None:
        updated.pop("_file_path", None)
    return {"ok": True, "media_type": media, "book": updated}


async def build_book_enhancement_bundle(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    furigana_mode: str = "smart",
    aid_mode: str = "adaptive",
    settings: Settings | None = None,
    state_obj: Any = None,
    max_chapters: int = 80,
) -> dict[str, Any]:
    """一次性打包本书所有章节的个性化助读投影（用于手机「存到本机」离线落盘）。
    严守宿主机防剧透边界：未读章仅提供确定性词法/假名，绝不泄漏任何后文剧透摘要或实体关系。
    """
    bid = int(book_id)
    await books._require_book(conn, bid)
    comp = await conn.fetchrow("SELECT chapter_count, status, language, genre FROM book_compilations WHERE book_id=$1", bid)
    if comp is None and viewer.writes_allowed():
        await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=0, settings=settings)
        if state_obj is not None:
            reading_compile.kick_book_worker(state_obj, bid)
        comp = await conn.fetchrow("SELECT chapter_count, status, language, genre FROM book_compilations WHERE book_id=$1", bid)

    art_rows = await conn.fetch(
        "SELECT chapter_index FROM book_chapter_artifacts WHERE book_id=$1 ORDER BY chapter_index ASC LIMIT $2",
        bid, max(1, min(int(max_chapters or 80), 120)),
    )
    indices = [int(r["chapter_index"]) for r in art_rows]
    chapters_out: list[dict[str, Any]] = []
    for ch_idx in indices:
        enh = await reading_compile.get_chapter_enhancement(
            conn, bid, chapter_index=ch_idx,
            furigana_mode=furigana_mode, aid_mode=aid_mode,
            settings=settings, state_obj=None,
        )
        chapters_out.append(enh)
    return {
        "ok": True,
        "book_id": bid,
        "language": str(comp["language"] or "") if comp else "",
        "genre": str(comp["genre"] or "general") if comp else "general",
        "chapter_count": len(chapters_out),
        "furigana_mode": furigana_mode,
        "aid_mode": aid_mode,
        "chapters": chapters_out,
    }


async def list_all_notes(
    conn: asyncpg.Connection,
    *,
    query: str = "",
    book_id: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    """跨书全局划线与想法检索，支持关键词搜索与按书过滤。"""
    lim = max(1, min(int(limit or 200), 500))
    q = " ".join(str(query or "").split()).strip()
    conds: list[str] = []
    params: list[Any] = []
    if int(book_id or 0) > 0:
        params.append(int(book_id))
        conds.append(f"h.book_id = ${len(params)}")
    if q:
        params.append(f"%{q}%")
        p = f"${len(params)}"
        conds.append(f"(h.quote ILIKE {p} OR h.note ILIKE {p} OR h.chapter_title ILIKE {p} OR b.title ILIKE {p})")
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    params.append(lim)
    rows = await conn.fetch(
        f"""SELECT h.*, b.title AS book_title, b.authors AS book_authors
            FROM book_highlights h
            JOIN book_downloads b ON b.id = h.book_id
            {where}
            ORDER BY h.created_at DESC, h.id DESC
            LIMIT ${len(params)}""",
        *params,
    )
    items: list[dict[str, Any]] = []
    for r in rows:
        items.append({
            "id": int(r["id"]),
            "book_id": int(r["book_id"]),
            "book_title": str(r["book_title"] or ""),
            "book_authors": str(r["book_authors"] or ""),
            "cfi": str(r["cfi"] or ""),
            "quote": str(r["quote"] or ""),
            "note": str(r["note"] or ""),
            "chapter_title": str(r["chapter_title"] or ""),
            "color": str(r["color"] or "amber"),
            "created_at": r["created_at"].isoformat() if isinstance(r["created_at"], datetime) else None,
            "updated_at": r["updated_at"].isoformat() if isinstance(r["updated_at"], datetime) else None,
        })
    return {"ok": True, "count": len(items), "notes": items}


def render_notes_markdown(notes: list[dict[str, Any]], *, heading: str = "箱庭读书笔记") -> str:
    """把划线与想法导出为干净、可直接贴进 Obsidian/Notion 的 Markdown。"""
    lines: list[str] = [f"# {heading}", ""]
    grouped: dict[int, list[dict[str, Any]]] = {}
    meta: dict[int, tuple[str, str]] = {}
    for n in notes:
        bid = int(n.get("book_id") or 0)
        grouped.setdefault(bid, []).append(n)
        meta.setdefault(bid, (str(n.get("book_title") or f"书籍 #{bid}"), str(n.get("book_authors") or "")))
    if not grouped:
        lines.append("暂无划线与想法。")
        return "\n".join(lines)
    for bid, items in grouped.items():
        title, authors = meta[bid]
        header = f"## 《{title}》" + (f" · {authors}" if authors else "")
        lines.append(header)
        lines.append("")
        for it in items:
            ch = str(it.get("chapter_title") or "").strip()
            dt = str(it.get("created_at") or "")[:10]
            quote = str(it.get("quote") or "").strip().replace("\n", "\n> ")
            note = str(it.get("note") or "").strip()
            lines.append(f"> {quote}")
            if note:
                lines.append("")
                lines.append(f"- 想法：{note}")
            meta_line = " · ".join(x for x in (ch, dt) if x)
            if meta_line:
                lines.append(f"- 出处：{meta_line}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


async def reading_stats(conn: asyncpg.Connection, *, days: int = 30) -> dict[str, Any]:
    """汇总阅读时长、连续阅读天数、近 N 天每日曲线、读完数与单书排行。"""
    span = max(7, min(int(days or 30), 365))
    now = clock.now()
    tz = now.tzinfo
    today = now.date()
    since = now - timedelta(days=span)

    tot_row = await conn.fetchrow(
        """SELECT COALESCE(SUM(total_seconds), 0) AS total_seconds,
                  COUNT(*) FILTER (WHERE fraction >= 0.98) AS finished_by_progress,
                  COUNT(*) FILTER (WHERE last_read_at IS NOT NULL) AS started_books
           FROM book_reading_state"""
    )
    dl_row = await conn.fetchrow(
        """SELECT COUNT(*) AS total_books,
                  COUNT(*) FILTER (WHERE reading_status = 'finished') AS finished_marked
           FROM book_downloads"""
    )
    hl_count = int(await conn.fetchval("SELECT COUNT(*) FROM book_highlights") or 0)

    sess_rows = await conn.fetch(
        """SELECT started_at, ended_at, duration_seconds
           FROM book_reading_sessions
           WHERE ended_at >= $1
           ORDER BY ended_at DESC""",
        now - timedelta(days=max(span, 90)),
    )
    daily_sec: dict[str, int] = {}
    last_7_sec = 0
    last_30_sec = 0
    d7 = today - timedelta(days=6)
    d30 = today - timedelta(days=29)
    for r in sess_rows:
        end_dt = r["ended_at"]
        if not isinstance(end_dt, datetime):
            continue
        local_day = end_dt.astimezone(tz).date() if tz else end_dt.date()
        sec = max(0, int(r["duration_seconds"] or 0))
        key = local_day.isoformat()
        daily_sec[key] = daily_sec.get(key, 0) + sec
        if local_day >= d7:
            last_7_sec += sec
        if local_day >= d30:
            last_30_sec += sec

    streak = 0
    cursor = today
    if daily_sec.get(cursor.isoformat(), 0) == 0 and daily_sec.get((cursor - timedelta(days=1)).isoformat(), 0) > 0:
        cursor = cursor - timedelta(days=1)
    while daily_sec.get(cursor.isoformat(), 0) > 0:
        streak += 1
        cursor = cursor - timedelta(days=1)

    series = []
    for i in range(span - 1, -1, -1):
        d = today - timedelta(days=i)
        s = daily_sec.get(d.isoformat(), 0)
        series.append({"date": d.isoformat(), "seconds": s, "minutes": round(s / 60.0, 1)})

    top_rows = await conn.fetch(
        """SELECT b.id, b.title, b.authors, s.total_seconds, s.fraction, s.last_read_at,
                  (SELECT count(*) FROM book_highlights h WHERE h.book_id = b.id) AS highlights_count
           FROM book_reading_state s
           JOIN book_downloads b ON b.id = s.book_id
           WHERE s.total_seconds > 0 OR s.fraction > 0
           ORDER BY s.total_seconds DESC, s.last_read_at DESC NULLS LAST
           LIMIT 12"""
    )
    top_books = [
        {
            "id": int(r["id"]),
            "title": str(r["title"] or ""),
            "authors": str(r["authors"] or ""),
            "total_seconds": int(r["total_seconds"] or 0),
            "fraction": float(r["fraction"] or 0),
            "highlights_count": int(r["highlights_count"] or 0),
            "last_read_at": r["last_read_at"].isoformat() if isinstance(r["last_read_at"], datetime) else None,
        }
        for r in top_rows
    ]

    return {
        "ok": True,
        "days": span,
        "total_seconds": int(tot_row["total_seconds"] or 0) if tot_row else 0,
        "last_7_days_seconds": last_7_sec,
        "last_30_days_seconds": last_30_sec,
        "streak_days": streak,
        "total_books": int(dl_row["total_books"] or 0) if dl_row else 0,
        "started_books": int(tot_row["started_books"] or 0) if tot_row else 0,
        "finished_books": max(
            int(tot_row["finished_by_progress"] or 0) if tot_row else 0,
            int(dl_row["finished_marked"] or 0) if dl_row else 0,
        ),
        "highlights_count": hl_count,
        "daily": series,
        "top_books": top_books,
    }


# ---------- 手机端离线三语词典 gzip 打包（零额外 sqlite3.connect，100% 同源） ----------

def mobile_dict_gz_path(settings: Settings | None = None) -> Path:
    return reading_dict.dicts_dir(settings) / MOBILE_DICT_GZ_FILENAME


def mobile_dict_status(settings: Settings | None = None) -> dict[str, Any]:
    src = reading_dict.dict_db_path(settings)
    gz = mobile_dict_gz_path(settings)
    base = reading_dict.dict_status(settings)
    raw_bytes = src.stat().st_size if src.is_file() else 0
    gz_bytes = gz.stat().st_size if gz.is_file() else 0
    return {
        "ok": True,
        "ready": bool(base.get("ready") and raw_bytes > 0),
        "raw_size_bytes": raw_bytes,
        "gz_size_bytes": gz_bytes,
        "estimated_download_mb": round((gz_bytes if gz_bytes > 0 else raw_bytes * 0.34) / (1024 * 1024), 1),
        "ja_entries": int(base.get("ja_entries") or 0),
        "en_entries": int(base.get("en_entries") or 0),
        "zh_entries": int(base.get("zh_entries") or 0),
        "version": str(int(src.stat().st_mtime)) if src.is_file() else "",
    }


def _build_mobile_dict_gzip_sync(src: Path, dst: Path) -> Path:
    if dst.is_file() and dst.stat().st_mtime >= src.stat().st_mtime and dst.stat().st_size > 1024:
        return dst
    tmp = dst.with_suffix(f".gz.{uuid.uuid4().hex[:6]}.tmp")
    with src.open("rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout, length=1024 * 1024)
    tmp.replace(dst)
    return dst


async def ensure_mobile_dict_gzip(settings: Settings | None = None) -> Path:
    src = reading_dict.dict_db_path(settings)
    if not src.is_file():
        raise books.BooksNotFound("服务端离线三语词典尚未构建")
    dst = mobile_dict_gz_path(settings)
    return await asyncio.to_thread(_build_mobile_dict_gzip_sync, src, dst)

