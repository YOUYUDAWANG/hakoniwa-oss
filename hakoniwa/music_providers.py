"""Music 域向箱庭核心注册的数据源探针、回忆检索、分析查询与画桌曲绘回调提供器（Step 5.3 PR 1–2）。

本模块归属 Music 域，仅依赖底层原语 `domain_registry`、`music_cast_catalog`、`seal` 与 `asyncpg`，
不反向引入任何核心路由、主脑层或 Cinema/Books 域。导入时自动注册至 `domain_registry`；
当未来 Music 拆仓独立后，核心侧自动平滑降级。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import asyncpg

from . import domain_registry, music_cast_catalog
from .seal import open_if_sealed


def _clip(text: str, n: int) -> str:
    s = (text or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _short_line(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: max(1, n - 1)] + "…"


async def probe_music_latest(conn: asyncpg.Connection) -> Any:
    return await conn.fetchval("SELECT max(started_at) FROM music_plays")


async def recall_music_hits(conn: Any, hit: Any, q: str, *, on: Any = None, cap: int = 6) -> list[dict[str, Any]]:
    """回忆里的「听过的歌」：按歌名、歌手、专辑检索；on 只看那一天。"""
    rows = await conn.fetch("SELECT title, artist, album, started_at FROM music_plays ORDER BY started_at DESC LIMIT 5000")
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        if on and r["started_at"] and r["started_at"].date() != on:
            continue
        key = (r["title"] or "", r["artist"] or "")
        if key in seen:
            seen[key]["times"] += 1
            continue
        if hit(f"{r['title']} {r['artist']} {r['album']}", q):
            seen[key] = {"last": r["started_at"], "times": 1, "album": r["album"] or ""}
    return [
        {
            "domain": "music",
            "ref": f"music:{t}|{a}",
            "on_date": v["last"].date().isoformat() if v["last"] else None,
            "excerpt": _clip(
                f"《{t}》{a}（{v['album']}），最近 {v['last'].date().isoformat() if v['last'] else '?'}，听过 {v['times']} 次",
                200,
            ),
            "trust": "sensor_observed",
        }
        for (t, a), v in list(seen.items())[:cap]
    ]


async def fetch_unreconciled_song_art_jobs(conn: asyncpg.Connection) -> list[Any]:
    return await conn.fetch(
        """SELECT DISTINCT j.* FROM atelier_jobs j
           JOIN atelier_versions v ON v.id=j.version_id
           JOIN music_song_art a ON a.atelier_work_id=v.work_id
           WHERE j.purpose='image.song_art' AND j.state IN ('done','failed','canceled')
             AND a.status='pending'
             AND COALESCE(j.finished_at, j.request_started_at, j.created_at) >= a.created_at
           ORDER BY j.last_image_id DESC NULLS LAST, j.id DESC"""
    )


async def cleanup_song_art_image_refs(conn: asyncpg.Connection, image_id: int) -> None:
    await conn.execute(
        "DELETE FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1",
        image_id,
    )
    await conn.execute(
        """UPDATE music_song_art_song_prefs
              SET cover_image_id = CASE WHEN cover_image_id = $1 THEN NULL ELSE cover_image_id END,
                  portrait_cover_image_id = CASE WHEN portrait_cover_image_id = $1 THEN NULL ELSE portrait_cover_image_id END,
                  updated_at = now()
            WHERE cover_image_id = $1 OR portrait_cover_image_id = $1""",
        image_id,
    )


async def query_techo_music_plays(conn: asyncpg.Connection, lo: Any, hi: Any, limit: int = 250) -> list[Any]:
    return await conn.fetch(
        """SELECT p.started_at, p.song_id, p.title, p.artist, p.outcome, p.started_by,
                  f.bpm, f.energy, f.calm
           FROM music_plays p
           LEFT JOIN music_audio_features f ON f.song_id = p.song_id
           WHERE p.started_at >= $1 AND p.started_at < $2 AND p.title <> ''
           ORDER BY p.started_at LIMIT $3""",
        lo,
        hi,
        max(1, int(limit)),
    )


async def query_techo_lookback_stats(conn: asyncpg.Connection, lo: Any, hi: Any) -> dict[str, Any] | None:
    m_stat = await conn.fetchrow(
        """SELECT count(*) AS total,
                  count(*) FILTER (WHERE started_by = 'auto') AS auto_n,
                  count(*) FILTER (WHERE outcome = 'skipped') AS skip_n
           FROM music_plays WHERE started_at >= $1 AND started_at < $2 AND title <> ''""",
        lo,
        hi,
    )
    total_p = int((m_stat or {}).get("total") or 0)
    top_song = None
    if total_p > 0:
        row = await conn.fetchrow(
            """SELECT title, artist, count(*) AS n FROM music_plays
               WHERE started_at >= $1 AND started_at < $2 AND title <> ''
               GROUP BY title, artist ORDER BY n DESC, title ASC LIMIT 1""",
            lo,
            hi,
        )
        if row is not None:
            top_song = {"title": str(row["title"] or ""), "artist": str(row["artist"] or ""), "n": int(row["n"] or 0)}
    return {
        "total": total_p,
        "auto_n": int((m_stat or {}).get("auto_n") or 0),
        "skip_n": int((m_stat or {}).get("skip_n") or 0),
        "top_song": top_song,
    }


async def query_feedback_music_summary(conn: asyncpg.Connection, early_ratio: float) -> dict[str, Any]:
    rows = await conn.fetch(
        """SELECT queued_by, outcome, count(*) AS n FROM music_plays
           WHERE started_at > now() - interval '7 days' AND queued_by IN ('nijika','user') GROUP BY 1, 2"""
    )
    tally: dict[str, dict[str, int]] = {"her_picks": {}, "his_picks": {}}
    for r in rows:
        tally["her_picks" if r["queued_by"] == "nijika" else "his_picks"][r["outcome"]] = r["n"]
    early = await conn.fetch(
        """SELECT title, artist, started_at FROM music_plays
           WHERE started_at > now() - interval '7 days' AND queued_by = 'nijika' AND outcome IN ('skipped','partial')
             AND duration > 0 AND listened < duration * $1 ORDER BY started_at DESC LIMIT 6""",
        early_ratio,
    )
    return {
        "days": 7,
        **tally,
        "his_skips_early": [
            {
                "title": _short_line(r["title"], 60),
                "artist": _short_line(r["artist"], 40),
                "at": r["started_at"].isoformat(timespec="minutes"),
            }
            for r in early
        ],
    }


async def query_feedback_early_skips(
    conn: asyncpg.Connection,
    since_utc: Any,
    early_ratio: float,
    limit: int = 8,
) -> list[Any]:
    return await conn.fetch(
        """SELECT title, artist, started_at FROM music_plays
           WHERE started_at > $1 AND queued_by = 'nijika' AND outcome IN ('skipped', 'partial')
             AND duration > 0 AND listened < duration * $2
           ORDER BY started_at DESC LIMIT $3""",
        since_utc,
        early_ratio,
        max(1, int(limit)),
    )


async def query_memory_film_plays(conn: asyncpg.Connection, owner: str, since_ts: Any, limit: int = 2400) -> list[Any]:
    return await conn.fetch(
        """SELECT song_id, title, artist, album, started_at, outcome
             FROM music_plays
            WHERE (owner = $1 OR ($1 = 'owner' AND owner LIKE 'owner:%'))
              AND outcome <> 'skipped'
              AND started_at >= $2
            ORDER BY started_at DESC
            LIMIT $3""",
        owner,
        since_ts,
        max(1, int(limit)),
    )


async def query_memory_film_notes(
    conn: asyncpg.Connection,
    sealer: Any,
    owner: str,
    song_keys: list[str],
    limit: int = 200,
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    if not song_keys or not sealer or not getattr(sealer, "ready", False):
        return out
    note_rows = await conn.fetch(
        """SELECT song_key, quote FROM music_song_notes
            WHERE (owner = $1 OR ($1 = 'owner' AND owner LIKE 'owner:%'))
              AND song_key = ANY($2::text[])
            ORDER BY created_at DESC LIMIT $3""",
        owner,
        song_keys[:200],
        max(1, int(limit)),
    )
    for nr in note_rows:
        q = _short_line(open_if_sealed(sealer, nr["quote"]), 120)
        if q and q not in out[nr["song_key"]]:
            out[nr["song_key"]].append(q)
    return out


async def query_memory_film_art(conn: asyncpg.Connection, song_ids: list[str], limit: int = 200) -> dict[str, str]:
    out: dict[str, str] = {}
    if not song_ids:
        return out
    art_rows = await conn.fetch(
        """SELECT DISTINCT ON (a.song_id) a.song_id, i.id AS image_id
             FROM music_song_art a
             JOIN atelier_images i ON i.id = a.atelier_image_id AND i.archived_at IS NULL
            WHERE a.song_id = ANY($1::text[])
            ORDER BY a.song_id, i.starred_at DESC NULLS LAST, a.created_at DESC""",
        song_ids[: max(1, int(limit))],
    )
    for ar in art_rows:
        out[str(ar["song_id"])] = f"/api/atelier/images/{int(ar['image_id'])}/image?thumb=1"
    return out


def register_music_providers() -> None:
    domain_registry.register_source_probe("music", probe_music_latest)
    domain_registry.register_recall_provider("music", recall_music_hits)
    domain_registry.register_atelier_song_art_hooks(
        band_materials_fn=music_cast_catalog.band_materials,
        normalize_idea_cast_fn=music_cast_catalog.normalize_idea_cast,
        canonical_sheet_bytes_fn=music_cast_catalog.canonical_sheet_bytes_for_url,
        fetch_unreconciled_jobs_fn=fetch_unreconciled_song_art_jobs,
        cleanup_image_refs_fn=cleanup_song_art_image_refs,
    )
    domain_registry.register_music_analytics_providers(
        techo_plays_fn=query_techo_music_plays,
        techo_lookback_stats_fn=query_techo_lookback_stats,
        feedback_summary_fn=query_feedback_music_summary,
        feedback_early_skips_fn=query_feedback_early_skips,
        memory_film_plays_fn=query_memory_film_plays,
        memory_film_notes_fn=query_memory_film_notes,
        memory_film_art_fn=query_memory_film_art,
    )


def unregister_music_providers() -> None:
    domain_registry.unregister_source_probe("music")
    domain_registry.unregister_recall_provider("music")
    domain_registry.unregister_atelier_song_art_hooks()
    domain_registry.unregister_music_analytics_providers()


register_music_providers()
