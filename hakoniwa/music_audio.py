"""独立跨端曲库音频听感与百科特征底座（方案 B，2026-11-27）。

基于 pgvector 存储每首曲库歌曲的 OpenMuQ/MuQ-MuLan-large 512 维听感向量、
归一化后的声学能量/安静度/节拍指标、以及经歌手+时长严格校验的百科标签：
1. 供箱庭私人电台、主题电台（含深夜静听/乐队轻快）、单曲电台、一句话定调做真实音频同频召回与调分；
2. 经统一 HTTP 接口与同机音乐网关（getSimilarSongs / getSimilarSongs2）跨端服务音栖 Android/macOS 与 Navidrome；
3. 与具体客户端解耦，未建特征时全链路平滑降级为零侵入空集。
"""

from __future__ import annotations

import math
import sqlite3
from typing import Any

from . import music

MODEL_NAME = "OpenMuQ/MuQ-MuLan-large"
FEATURE_VERSION = 1
EMBED_DIM = 512
FETCH_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/203.0.113.1 Safari/537.36"


def vec_literal(vec: list[float] | tuple[float, ...]) -> str:
    """校验并 L2 归一化 512 维向量，输出 pgvector 文本字面量。"""
    if not isinstance(vec, (list, tuple)) or len(vec) != EMBED_DIM:
        raise ValueError(f"向量维度必须为 {EMBED_DIM}")
    vals = [float(x) for x in vec]
    if any(not math.isfinite(x) for x in vals):
        raise ValueError("向量包含非法数值")
    norm = math.sqrt(sum(x * x for x in vals))
    if norm <= 1e-8:
        raise ValueError("向量不能为零向量")
    inv = 1.0 / norm
    return "[" + ",".join(f"{x * inv:.6f}" for x in vals) + "]"


def _opt_float(val: Any, lo: float, hi: float) -> float | None:
    if val is None or val == "":
        return None
    x = float(val)
    if not math.isfinite(x):
        return None
    return max(lo, min(hi, x))


def _clean_tags(raw: Any, limit: int = 12) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for x in raw:
        s = " ".join(str(x or "").split())[:48]
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= limit:
                break
    return out


async def table_ready(conn: Any) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass('public.music_audio_features') IS NOT NULL"))


def library_catalog(db_path: str, user: str = "") -> list[dict[str, Any]]:
    """只读扫描本地 navidrome.db 全库曲目，按红心与常听优先排序，便于回填先覆盖高频听歌区。"""
    if not db_path:
        return []
    try:
        with music.open_navidrome_ro(db_path, timeout=3.0) as db:
            mf = music._table_cols(db, "media_file")  # noqa: SLF001
            if "id" not in mf or "title" not in mf:
                return []
            ann = music._table_cols(db, "annotation")  # noqa: SLF001
            uid = music._nd_user_id(db, user) if user else None  # noqa: SLF001
            cols = [
                "m.id AS id",
                "m.title AS title",
                "COALESCE(m.artist, '') AS artist" if "artist" in mf else "'' AS artist",
                "COALESCE(m.album, '') AS album" if "album" in mf else "'' AS album",
                "COALESCE(m.duration, 0) AS duration" if "duration" in mf else "0 AS duration",
                "COALESCE(m.size, 0) AS size" if "size" in mf else "0 AS size",
                "COALESCE(m.suffix, '') AS suffix" if "suffix" in mf else "'' AS suffix",
            ]
            join = ""
            params: list[Any] = []
            if uid and {"item_id", "item_type", "user_id", "play_count"} <= ann:
                cols.append("COALESCE(a.starred, 0) AS starred" if "starred" in ann else "0 AS starred")
                cols.append("COALESCE(a.play_count, 0) AS play_count")
                join = "LEFT JOIN annotation a ON a.item_id = m.id AND a.item_type = 'media_file' AND a.user_id = ?"
                params.append(uid)
            else:
                cols.append("COALESCE(m.starred, 0) AS starred" if "starred" in mf else "0 AS starred")
                cols.append("COALESCE(m.play_count, 0) AS play_count" if "play_count" in mf else "0 AS play_count")
            where = "WHERE COALESCE(m.missing, 0) = 0" if "missing" in mf else ""
            order_tail = "m.updated_at DESC" if "updated_at" in mf else "m.id ASC"
            db.row_factory = sqlite3.Row
            rows = db.execute(
                f"SELECT {', '.join(cols)} FROM media_file m {join} {where} "
                f"ORDER BY starred DESC, play_count DESC, {order_tail}",
                params,
            ).fetchall()
            return [
                {
                    "id": str(r["id"]),
                    "title": str(r["title"] or ""),
                    "artist": str(r["artist"] or ""),
                    "album": str(r["album"] or ""),
                    "duration": float(r["duration"] or 0),
                    "size": int(r["size"] or 0),
                    "suffix": str(r["suffix"] or ""),
                    "starred": bool(r["starred"]),
                    "playCount": int(r["play_count"] or 0),
                }
                for r in rows
                if r["id"]
            ]
    except sqlite3.Error:
        return []


async def pending_items(
    conn: Any,
    catalog: list[dict[str, Any]],
    *,
    limit: int = 15,
    version: int = FEATURE_VERSION,
) -> dict[str, Any]:
    """筛选尚未提取或文件已更换的曲库曲目，保持 catalog 的红心/常听优先顺序。"""
    total = len(catalog)
    if not catalog or not await table_ready(conn):
        return {"total": total, "done": 0, "left": total, "items": catalog[:limit]}
    rows = await conn.fetch(
        "SELECT song_id, version, file_size FROM music_audio_features WHERE model = $1",
        MODEL_NAME,
    )
    have = {str(r["song_id"]): (int(r["version"] or 0), int(r["file_size"] or 0)) for r in rows}
    todo: list[dict[str, Any]] = []
    done = 0
    for item in catalog:
        cur = have.get(item["id"])
        if cur is not None and cur[0] >= version and (item["size"] <= 0 or cur[1] == item["size"]):
            done += 1
        else:
            todo.append(item)
    return {"total": total, "done": done, "left": len(todo), "items": todo[: max(1, min(50, limit))]}


async def upsert(conn: Any, song_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """写入或更新单首曲目的音频听感向量与百科特征。"""
    sid = music.check_id(song_id)
    vlit = vec_literal(payload.get("embedding"))
    model = str(payload.get("model") or MODEL_NAME).strip()[:120] or MODEL_NAME
    version = max(1, int(payload.get("version") or FEATURE_VERSION))
    file_size = max(0, int(payload.get("file_size") or 0))
    duration_sec = max(0.0, float(payload.get("duration_sec") or 0.0))
    bpm = _opt_float(payload.get("bpm"), 20.0, 260.0)
    energy = _opt_float(payload.get("energy"), 0.0, 100.0)
    calm = _opt_float(payload.get("calm"), 0.0, 100.0)
    brightness = _opt_float(payload.get("brightness"), 0.0, 20000.0)
    onset_rate = _opt_float(payload.get("onset_rate"), 0.0, 50.0)
    wiki_source = str(payload.get("wiki_source") or "").strip()[:32]
    wiki_id = str(payload.get("wiki_id") or "").strip()[:64]
    genres = _clean_tags(payload.get("genres"), 10)
    moods = _clean_tags(payload.get("moods"), 10)
    language = str(payload.get("language") or "").strip()[:48]
    related_work = str(payload.get("related_work") or "").strip()[:160]

    await conn.execute(
        """INSERT INTO music_audio_features (
               song_id, model, version, file_size, duration_sec,
               bpm, energy, calm, brightness, onset_rate,
               wiki_source, wiki_id, genres, moods, language, related_work,
               embedding, updated_at
           )
           VALUES (
               $1, $2, $3, $4, $5,
               $6, $7, $8, $9, $10,
               $11, $12, $13, $14, $15, $16,
               $17::vector, now()
           )
           ON CONFLICT (song_id) DO UPDATE SET
               model = EXCLUDED.model,
               version = EXCLUDED.version,
               file_size = EXCLUDED.file_size,
               duration_sec = EXCLUDED.duration_sec,
               bpm = EXCLUDED.bpm,
               energy = EXCLUDED.energy,
               calm = EXCLUDED.calm,
               brightness = EXCLUDED.brightness,
               onset_rate = EXCLUDED.onset_rate,
               wiki_source = EXCLUDED.wiki_source,
               wiki_id = EXCLUDED.wiki_id,
               genres = EXCLUDED.genres,
               moods = EXCLUDED.moods,
               language = EXCLUDED.language,
               related_work = EXCLUDED.related_work,
               embedding = EXCLUDED.embedding,
               updated_at = now()""",
        sid, model, version, file_size, duration_sec,
        bpm, energy, calm, brightness, onset_rate,
        wiki_source, wiki_id, genres, moods, language, related_work,
        vlit,
    )
    return {"ok": True, "id": sid, "version": version, "energy": energy, "calm": calm, "genres": genres, "moods": moods}


async def catalog_features(conn: Any) -> tuple[str, dict[str, dict[str, Any]]]:
    """轻量批量读取曲库 BPM / 能量 / 安静度供 /api/music/catalog 附带下发。"""
    if not await table_ready(conn):
        return "", {}
    rows = await conn.fetch(
        """SELECT song_id, bpm, energy, calm, updated_at
           FROM music_audio_features
           WHERE bpm IS NOT NULL OR energy IS NOT NULL OR calm IS NOT NULL"""
    )
    if not rows:
        return "", {}
    features: dict[str, dict[str, Any]] = {}
    max_ts = 0
    for r in rows:
        sid = str(r["song_id"] or "")
        if not sid:
            continue
        item: dict[str, Any] = {}
        if r["bpm"] is not None:
            item["bpm"] = round(float(r["bpm"]), 1)
        if r["energy"] is not None:
            item["energy"] = int(r["energy"])
        if r["calm"] is not None:
            item["calm"] = int(r["calm"])
        if item:
            features[sid] = item
        ts = r["updated_at"]
        if ts is not None:
            try:
                sec = int(ts.timestamp())
                if sec > max_ts:
                    max_ts = sec
            except Exception:
                pass
    stamp = f"{len(features)}-{max_ts}" if features else ""
    return stamp, features


async def stats(conn: Any, total_library: int = 0) -> dict[str, Any]:
    if not await table_ready(conn):
        return {"ready": False, "indexed": 0, "with_wiki": 0, "total_library": total_library, "model": MODEL_NAME, "version": FEATURE_VERSION}
    row = await conn.fetchrow(
        """SELECT count(*) AS indexed,
                  count(*) FILTER (WHERE wiki_id <> '' OR array_length(genres, 1) > 0 OR array_length(moods, 1) > 0) AS with_wiki,
                  max(updated_at) AS last_updated
           FROM music_audio_features
           WHERE model = $1""",
        MODEL_NAME,
    )
    indexed = int(row["indexed"] or 0) if row else 0
    return {
        "ready": True,
        "model": MODEL_NAME,
        "version": FEATURE_VERSION,
        "indexed": indexed,
        "with_wiki": int(row["with_wiki"] or 0) if row else 0,
        "total_library": int(total_library or 0),
        "coverage": round(indexed / total_library, 4) if total_library > 0 else 0.0,
        "last_updated": row["last_updated"].isoformat() if row and row["last_updated"] else None,
    }


def _row_meta(r: Any) -> dict[str, Any]:
    out = {
        "id": str(r["song_id"]),
        "bpm": round(float(r["bpm"]), 1) if r["bpm"] is not None else None,
        "energy": round(float(r["energy"]), 1) if r["energy"] is not None else None,
        "calm": round(float(r["calm"]), 1) if r["calm"] is not None else None,
        "genres": list(r["genres"] or []),
        "moods": list(r["moods"] or []),
        "language": str(r["language"] or ""),
    }
    if "similarity" in r and r["similarity"] is not None:
        out["similarity"] = round(float(r["similarity"]), 4)
    return out


async def features_for(conn: Any, song_ids: list[str]) -> dict[str, dict[str, Any]]:
    """批量读取一批歌曲的声学/安静度/百科特征（不取大向量），用于电台按氛围实时调分。"""
    ids = list(dict.fromkeys(str(i) for i in song_ids if i and not music.is_online_id(str(i))))
    if not ids or not await table_ready(conn):
        return {}
    rows = await conn.fetch(
        """SELECT song_id, bpm, energy, calm, genres, moods, language
           FROM music_audio_features
           WHERE model = $1 AND song_id = ANY($2::text[])""",
        MODEL_NAME, ids,
    )
    return {str(r["song_id"]): _row_meta(r) for r in rows}


async def similar_songs(
    conn: Any,
    song_id: str,
    *,
    limit: int = 25,
    exclude: set[str] | None = None,
    min_calm: float | None = None,
    max_energy: float | None = None,
    min_sim: float = 0.25,
) -> list[dict[str, Any]]:
    """按 512 维 MuQ-MuLan 余弦相似度找出曲库里听感最接近的歌曲。"""
    if not song_id or music.is_online_id(song_id) or not await table_ready(conn):
        return []
    lim = max(1, min(100, int(limit or 25)))
    ex = list((exclude or set()) | {song_id})
    conds = ["b.model = $1", "NOT (b.song_id = ANY($2::text[]))"]
    params: list[Any] = [MODEL_NAME, ex, song_id, lim]
    if min_calm is not None:
        params.append(float(min_calm))
        conds.append(f"COALESCE(b.calm, 50) >= ${len(params)}")
    if max_energy is not None:
        params.append(float(max_energy))
        conds.append(f"COALESCE(b.energy, 50) <= ${len(params)}")
    rows = await conn.fetch(
        f"""WITH target AS (
                SELECT embedding FROM music_audio_features WHERE song_id = $3 AND model = $1
            )
            SELECT b.song_id, b.bpm, b.energy, b.calm, b.genres, b.moods, b.language,
                   (1.0 - (b.embedding <=> target.embedding)) AS similarity
            FROM music_audio_features b, target
            WHERE {' AND '.join(conds)}
            ORDER BY b.embedding <=> target.embedding
            LIMIT $4""",
        *params,
    )
    return [_row_meta(r) for r in rows if float(r["similarity"] or 0) >= min_sim]


async def similar_to_seeds(
    conn: Any,
    seed_ids: list[str],
    *,
    limit: int = 25,
    exclude: set[str] | None = None,
    min_calm: float | None = None,
    max_energy: float | None = None,
    min_sim: float = 0.25,
) -> list[dict[str, Any]]:
    """把多首种子歌（本会话红心 + 正在播 + 最近完播）的向量取中心点，一次性检索最同频曲库歌。"""
    seeds = list(dict.fromkeys(str(i) for i in seed_ids if i and not music.is_online_id(str(i))))[:8]
    if not seeds or not await table_ready(conn):
        return []
    if len(seeds) == 1:
        return await similar_songs(conn, seeds[0], limit=limit, exclude=exclude, min_calm=min_calm, max_energy=max_energy, min_sim=min_sim)
    lim = max(1, min(100, int(limit or 25)))
    ex = list((exclude or set()) | set(seeds))
    conds = ["b.model = $1", "NOT (b.song_id = ANY($2::text[]))"]
    params: list[Any] = [MODEL_NAME, ex, seeds, lim]
    if min_calm is not None:
        params.append(float(min_calm))
        conds.append(f"COALESCE(b.calm, 50) >= ${len(params)}")
    if max_energy is not None:
        params.append(float(max_energy))
        conds.append(f"COALESCE(b.energy, 50) <= ${len(params)}")
    rows = await conn.fetch(
        f"""WITH centroid AS (
                SELECT avg(embedding) AS embedding
                FROM music_audio_features
                WHERE model = $1 AND song_id = ANY($3::text[])
            )
            SELECT b.song_id, b.bpm, b.energy, b.calm, b.genres, b.moods, b.language,
                   (1.0 - (b.embedding <=> centroid.embedding)) AS similarity
            FROM music_audio_features b, centroid
            WHERE centroid.embedding IS NOT NULL AND {' AND '.join(conds)}
            ORDER BY b.embedding <=> centroid.embedding
            LIMIT $4""",
        *params,
    )
    return [_row_meta(r) for r in rows if float(r["similarity"] or 0) >= min_sim]


async def search_by_vector(
    conn: Any,
    embedding: list[float],
    *,
    limit: int = 25,
    exclude: set[str] | None = None,
    min_calm: float | None = None,
    max_energy: float | None = None,
) -> list[dict[str, Any]]:
    """用文本或参考音频的 512 维 MuQ-MuLan 向量直接检索曲库真实听感。"""
    if not await table_ready(conn):
        return []
    vlit = vec_literal(embedding)
    lim = max(1, min(100, int(limit or 25)))
    ex = list(exclude or set())
    conds = ["model = $1"]
    params: list[Any] = [MODEL_NAME, vlit, lim]
    if ex:
        params.append(ex)
        conds.append(f"NOT (song_id = ANY(${len(params)}::text[]))")
    if min_calm is not None:
        params.append(float(min_calm))
        conds.append(f"COALESCE(calm, 50) >= ${len(params)}")
    if max_energy is not None:
        params.append(float(max_energy))
        conds.append(f"COALESCE(energy, 50) <= ${len(params)}")
    rows = await conn.fetch(
        f"""SELECT song_id, bpm, energy, calm, genres, moods, language,
                   (1.0 - (embedding <=> $2::vector)) AS similarity
            FROM music_audio_features
            WHERE {' AND '.join(conds)}
            ORDER BY embedding <=> $2::vector
            LIMIT $3""",
        *params,
    )
    return [_row_meta(r) for r in rows]


async def vibe_songs(
    conn: Any,
    *,
    min_calm: float | None = None,
    max_energy: float | None = None,
    min_energy: float | None = None,
    tags: list[str] | None = None,
    exclude: set[str] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """按安静度/能量区间和百科标签检索曲库歌曲（供深夜静听、乐队轻快、以及离线一句话调台）。"""
    if not await table_ready(conn):
        return []
    lim = max(1, min(100, int(limit or 30)))
    conds = ["model = $1"]
    params: list[Any] = [MODEL_NAME]
    if exclude:
        params.append(list(exclude))
        conds.append(f"NOT (song_id = ANY(${len(params)}::text[]))")
    if min_calm is not None:
        params.append(float(min_calm))
        conds.append(f"calm >= ${len(params)}")
    if max_energy is not None:
        params.append(float(max_energy))
        conds.append(f"energy <= ${len(params)}")
    if min_energy is not None:
        params.append(float(min_energy))
        conds.append(f"energy >= ${len(params)}")
    clean_tags = [t.strip() for t in (tags or []) if t and t.strip()][:6]
    if clean_tags:
        tag_ors = []
        for t in clean_tags:
            params.append(f"%{t}%")
            p = f"${len(params)}"
            tag_ors.append(f"(array_to_string(genres, ' ') ILIKE {p} OR array_to_string(moods, ' ') ILIKE {p} OR language ILIKE {p} OR related_work ILIKE {p})")
        conds.append("(" + " OR ".join(tag_ors) + ")")
    order = "calm DESC NULLS LAST, energy ASC NULLS LAST" if min_calm is not None else ("energy DESC NULLS LAST" if min_energy is not None else "updated_at DESC")
    params.append(lim)
    rows = await conn.fetch(
        f"""SELECT song_id, bpm, energy, calm, genres, moods, language
            FROM music_audio_features
            WHERE {' AND '.join(conds)}
            ORDER BY {order}
            LIMIT ${len(params)}""",
        *params,
    )
    return [_row_meta(r) for r in rows]
