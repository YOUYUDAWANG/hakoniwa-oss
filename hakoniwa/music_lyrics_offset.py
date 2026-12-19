"""歌词单曲时间偏移持久化与音频人声自动对齐队列（2026-11-30）。

符号约定与前端完全一致：
- offset_ms > 0：歌词提前显示（例如歌词标得比实际歌声晚 600ms，则 offset_ms = +600）；
- offset_ms < 0：歌词延后显示。
优先级：
- source='user'（用户手动校准/复位）最高，永不被自动对齐覆盖；
- source='auto'（Mac mini 音频人声对齐）仅在 lyrics_cid 与当前歌词一致且 status='ok' 时生效。
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any

import asyncpg

from . import music, music_media
from .streams import publish_space_event

OFFSET_LIMIT_MS = music.LYRIC_CALIBRATION_MS
AUTO_OFFSET_LIMIT_MS = 20_000
AUTO_MODEL_V2_SUFFIX = "-v2"


def is_current_auto_model(model: Any) -> bool:
    """只采信经过 v2 起音纠偏与严格同版保护的自动对齐结果，平滑失效旧版正偏污染记录。"""
    return str(model or "").strip().endswith(AUTO_MODEL_V2_SUFFIX)


def _notify_offset_changed(
    song_id: str,
    *,
    offset_ms: int,
    source: str,
    cid: str = "",
    confidence: float = 0.0,
) -> None:
    publish_space_event("resource_changed", {
        "collection": "music_lyrics_offset",
        "song_id": song_id,
        "offset_ms": int(offset_ms),
        "offset_source": source,
        "offset_confidence": round(float(confidence), 3),
        "cid": cid,
    })


async def get_offset(pool: asyncpg.Pool, song_id: str, cid: str = "") -> dict[str, Any]:
    """读取单曲生效的歌词时间偏移（毫秒，正数 = 提前）。人工校准优先，自动对齐仅在同 cid、status='ok' 且为 v2 模型时生效。"""
    sid = music.check_song_id(song_id)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT offset_ms, source, lyrics_cid, confidence, status, model FROM music_lyrics_offset WHERE song_id=$1",
            sid,
        )
    if not row:
        return {"offset_ms": 0, "offset_source": "", "offset_confidence": 0.0}
    src = str(row["source"] or "")
    if src == "user":
        return {"offset_ms": int(row["offset_ms"] or 0), "offset_source": "user", "offset_confidence": 1.0}
    if (
        src == "auto"
        and str(row["status"] or "") == "ok"
        and is_current_auto_model(row["model"])
        and (not cid or str(row["lyrics_cid"] or "") == cid)
    ):
        return {
            "offset_ms": int(row["offset_ms"] or 0),
            "offset_source": "auto",
            "offset_confidence": round(float(row["confidence"] or 0.0), 3),
        }
    return {"offset_ms": 0, "offset_source": "", "offset_confidence": 0.0}


async def set_user_offset(pool: asyncpg.Pool, song_id: str, offset_ms: int, cid: str = "") -> dict[str, Any]:
    """保存用户手动校准的单曲偏移（跨设备生效；即使复位为 0 也记为 source=user，防止自动对齐重新覆盖）。"""
    sid = music.check_song_id(song_id)
    val = max(-OFFSET_LIMIT_MS, min(OFFSET_LIMIT_MS, int(round(float(offset_ms)))))
    cid_s = str(cid or "").strip()[:32]
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_lyrics_offset(song_id, offset_ms, source, lyrics_cid, audio_size, confidence, matched_lines, model, status, updated_at)
               VALUES ($1, $2, 'user', $3, 0, 1.0, 0, '', 'ok', $4)
               ON CONFLICT (song_id) DO UPDATE
               SET offset_ms=EXCLUDED.offset_ms, source='user', lyrics_cid=EXCLUDED.lyrics_cid,
                   confidence=1.0, status='ok', updated_at=EXCLUDED.updated_at""",
            sid, val, cid_s, now,
        )
    _notify_offset_changed(sid, offset_ms=val, source="user", cid=cid_s, confidence=1.0)
    return {"ok": True, "song_id": sid, "offset_ms": val, "offset_source": "user", "offset_confidence": 1.0}


async def save_auto_offset(
    pool: asyncpg.Pool,
    song_id: str,
    *,
    cid: str,
    audio_size: int = 0,
    offset_ms: int = 0,
    confidence: float = 0.0,
    matched_lines: int = 0,
    model: str = "",
    status: str = "ok",
) -> dict[str, Any]:
    """写入 Mac mini 音频人声自动对齐结果。绝不覆盖用户手动校准（WHERE source <> 'user'）。"""
    sid = music.check_song_id(song_id)
    st = str(status or "ok").strip().lower()
    if st not in ("ok", "skip"):
        raise ValueError("status 只能是 ok 或 skip")
    cid_s = str(cid or "").strip()[:32]
    if not cid_s:
        raise ValueError("缺少 lyrics cid")
    raw_off = float(offset_ms)
    if not math.isfinite(raw_off):
        raise ValueError("offset_ms 必须为有限数值")
    val = 0 if st == "skip" else max(-AUTO_OFFSET_LIMIT_MS, min(AUTO_OFFSET_LIMIT_MS, int(round(raw_off))))
    raw_conf = float(confidence or 0.0)
    conf = 0.0 if not math.isfinite(raw_conf) else max(0.0, min(1.0, raw_conf))
    matched = max(0, min(500, int(matched_lines or 0)))
    size = max(0, int(audio_size or 0))
    model_s = str(model or "").strip()[:64]
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        updated = await conn.fetchval(
            """INSERT INTO music_lyrics_offset(song_id, offset_ms, source, lyrics_cid, audio_size, confidence, matched_lines, model, status, updated_at)
               VALUES ($1, $2, 'auto', $3, $4, $5, $6, $7, $8, $9)
               ON CONFLICT (song_id) DO UPDATE
               SET offset_ms=EXCLUDED.offset_ms, source='auto', lyrics_cid=EXCLUDED.lyrics_cid,
                   audio_size=EXCLUDED.audio_size, confidence=EXCLUDED.confidence,
                   matched_lines=EXCLUDED.matched_lines, model=EXCLUDED.model,
                   status=EXCLUDED.status, updated_at=EXCLUDED.updated_at
               WHERE music_lyrics_offset.source <> 'user'
               RETURNING 1""",
            sid, val, cid_s, size, conf, matched, model_s, st, now,
        )
    applied = bool(updated)
    if applied and st == "ok":
        _notify_offset_changed(sid, offset_ms=val, source="auto", cid=cid_s, confidence=conf)
    return {
        "ok": True,
        "applied": applied,
        "song_id": sid,
        "offset_ms": val,
        "status": st,
        "confidence": round(conf, 3),
    }


def sample_align_lines(lines: list[dict[str, Any]], limit: int = 28) -> list[dict[str, Any]]:
    """挑出前 limit 句适合做人声锚点的带时间轴歌词（跳过空行、署名行与纯音乐占位句）。"""
    out: list[dict[str, Any]] = []
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        t = ln.get("t")
        txt = str(ln.get("text") or "").strip()
        if t is None or isinstance(t, bool) or not isinstance(t, (int, float)) or not txt:
            continue
        if music_media._CREDIT_LINE.match(txt) or music_media._is_pure_music_line(txt):  # noqa: SLF001
            continue
        if len(music_media.norm(txt)) < 2:
            continue
        item: dict[str, Any] = {"t": int(t), "text": txt[:200]}
        if isinstance(ln.get("d"), (int, float)) and ln["d"] > 0:
            item["d"] = int(ln["d"])
        out.append(item)
        if len(out) >= limit:
            break
    return out


async def record_playback_lyrics(
    pool: asyncpg.Pool, song_id: str, payload: dict[str, Any], cid: str,
) -> None:
    """留存播放器最终选中的版本，仅保留校准用的人声锚点。"""
    sample = sample_align_lines(payload.get("lines") or []) if payload.get("synced") else []
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_lyrics_playback(song_id, lyrics_cid, source, lines) VALUES ($1, $2, $3, $4)
               ON CONFLICT (song_id) DO UPDATE SET lyrics_cid=EXCLUDED.lyrics_cid, source=EXCLUDED.source, lines=EXCLUDED.lines
               WHERE (music_lyrics_playback.lyrics_cid, music_lyrics_playback.source)
                 IS DISTINCT FROM (EXCLUDED.lyrics_cid, EXCLUDED.source)""",
            song_id, cid, str(payload.get("source") or ""), sample if len(sample) >= 4 else [],
        )


async def pending_align(
    pool: asyncpg.Pool,
    catalog: list[dict[str, Any]],
    *,
    boost_map: dict[str, float] | None = None,
    limit: int = 12,
) -> dict[str, Any]:
    """列出尚未按当前歌词版本与音频大小完成人声偏移对齐的本地曲库曲目，按正在听 > 红心 > 播放次数排序。"""
    cat_by_id = {str(item["id"]): item for item in catalog if item.get("id")}
    if not cat_by_id:
        return {"total": 0, "done": 0, "left": 0, "items": []}
    boost = boost_map or {}

    def priority(sid: str) -> tuple[float, int, int]:
        meta = cat_by_id[sid]
        return float(boost.get(sid, 0.0)), int(bool(meta.get("starred"))), int(meta.get("playCount") or 0)

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT songs.song_id, COALESCE(p.lines, c.lines) AS lines,
                      COALESCE(p.source, c.source) AS lyric_source, p.lyrics_cid,
                      COALESCE(c.note, '') AS lyric_note,
                      (
                        EXISTS (
                          SELECT 1 FROM jsonb_array_elements(COALESCE(c.lines, '[]'::jsonb)) AS ce
                          WHERE jsonb_typeof(ce) = 'object' AND (ce ? 'w' OR ce ? 'd')
                        )
                        OR EXISTS (
                          SELECT 1 FROM jsonb_array_elements(COALESCE(p.lines, '[]'::jsonb)) AS pe
                          WHERE jsonb_typeof(pe) = 'object' AND (pe ? 'w' OR pe ? 'd')
                        )
                      ) AS has_word_timing,
                      o.source AS off_source, o.lyrics_cid AS off_cid, o.audio_size AS off_size,
                      o.model AS off_model
               FROM unnest($1::text[]) AS songs(song_id)
               LEFT JOIN music_lyrics_cache c ON c.song_id = songs.song_id AND c.synced
               LEFT JOIN music_lyrics_playback p ON p.song_id = songs.song_id
               LEFT JOIN music_lyrics_offset o ON o.song_id = songs.song_id
               WHERE (c.song_id IS NOT NULL OR p.song_id IS NOT NULL)
                 AND songs.song_id NOT LIKE 'online:%'
                 AND NOT EXISTS (SELECT 1 FROM music_lyrics_hidden h WHERE h.song_id = songs.song_id)""",
            list(cat_by_id),
        )
    todo: list[tuple[tuple[float, int, int], dict[str, Any]]] = []
    eligible = 0
    done = 0
    for r in rows:
        sid = str(r["song_id"] or "")
        meta = cat_by_id[sid]
        lines = r["lines"]
        if not isinstance(lines, list):
            continue
        cid = r["lyrics_cid"]
        sample = lines if cid is not None else sample_align_lines(lines)
        if len(sample) < 4:
            continue
        eligible += 1
        if cid is None:
            # 沿用旧队列按完整缓存计算的编号，已保存的自动偏移可以继续匹配。
            cid = music_media.lyric_id({"lines": lines})
        off_src = str(r["off_source"] or "")
        size = int(meta.get("size") or 0)
        if off_src == "user":
            done += 1
            continue
        if (
            off_src == "auto"
            and is_current_auto_model(r["off_model"])
            and str(r["off_cid"] or "") == cid
            and (int(r["off_size"] or 0) == size or size == 0)
        ):
            done += 1
            continue
        todo.append((priority(sid), {
            "id": sid,
            "title": str(meta.get("title") or ""),
            "artist": str(meta.get("artist") or ""),
            "album": str(meta.get("album") or ""),
            "duration": float(meta.get("duration") or 0),
            "size": size,
            "suffix": str(meta.get("suffix") or ""),
            "cid": cid,
            "lyric_source": str(r["lyric_source"] or ""),
            "note": str(r["lyric_note"] or ""),
            "has_words": bool(r["has_word_timing"]),
            "lines": sample,
        }))
    todo.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "total": eligible,
        "done": done,
        "left": len(todo),
        "items": [item for _, item in todo[: max(1, min(30, int(limit)))]],
    }
