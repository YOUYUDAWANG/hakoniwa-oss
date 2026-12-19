"""Owner's saved curve-art lineups, with atomic add/remove across clients."""
from __future__ import annotations

import json
from typing import Any

from starlette.routing import Route

from .music_cast_catalog import idea_cast_from_version, normalize_draw_cast

KEY = "music_song_art_saved_lineups_v1"
MAX_BYTES = 96_000


def normalize_lineup(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not 2 <= len(raw) <= 4:
        raise ValueError("一个阵容需要 2 到 4 位明确角色")
    cast = {}
    roles = []
    for item in raw:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("team", "name")):
            raise ValueError("收藏阵容中存在无效角色")
        team, name = item["team"], item["name"]
        roles.append({"team": team, "name": name})
        cast.setdefault(team, []).append(name)
    normalized = normalize_draw_cast(cast)
    if sum(len(names or []) for names in normalized.values()) != len(roles):
        raise ValueError("收藏阵容中有重复角色")
    return roles


def lineup_key(roles: list[dict[str, str]]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((role["team"], role["name"]) for role in roles))


async def read_lineups(conn: Any) -> list[list[dict[str, str]]]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", KEY)
    try:
        loaded = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    # Keep obsolete team rows in storage across catalogue updates; the UI filters what no longer exists.
    return loaded if isinstance(loaded, list) else []


async def change_lineups(conn: Any, operation: str, raw: Any, actor: str) -> list[list[dict[str, str]]]:
    if operation not in ("add", "remove"):
        raise ValueError("不认识的阵容操作")
    roles = normalize_lineup(raw)
    identity = lineup_key(roles)
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1)::bigint)", KEY)
        recent = await read_lineups(conn)
        try:
            out = [pair for pair in recent if lineup_key(pair) != identity]
        except (TypeError, KeyError):
            raise ValueError("保存的阵容暂时读不到") from None
        if operation == "add":
            out.insert(0, roles)
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if operation == "add" and len(text.encode()) > MAX_BYTES:
            raise ValueError("收藏空间暂时已满，可以先移出不用的阵容")
        await conn.execute(
            """INSERT INTO settings(key,value,updated_by) VALUES ($1,$2,$3)
               ON CONFLICT (key) DO UPDATE
               SET value=EXCLUDED.value,updated_by=EXCLUDED.updated_by,updated_at=now()""",
            KEY, text, actor[:200],
        )
    return out


async def recent_recorded_cast(conn: Any) -> list[dict[str, Any]]:
    # Only immutable per-image provenance from completed results. Never infer actors from a mutable work.
    rows = await conn.fetch(
        """WITH scope AS NOT MATERIALIZED (
             SELECT i.id, i.starred_at, i.created_at, v.params
             FROM atelier_images i
             JOIN atelier_versions v ON v.id=i.version_id
             JOIN atelier_works w ON w.id=v.work_id
             WHERE i.role='result' AND i.archived_at IS NULL AND w.author='song_art'
           ), recent AS (
             SELECT * FROM scope ORDER BY created_at DESC LIMIT 96
           ), saved AS (
             SELECT * FROM scope WHERE starred_at IS NOT NULL ORDER BY starred_at DESC LIMIT 32
           )
           SELECT DISTINCT ON (id) id, starred_at, params FROM (
             SELECT * FROM recent UNION ALL SELECT * FROM saved
           ) s ORDER BY id DESC""",
    )
    return [{"image_id": int(r["id"]), "idea_cast": cast, "starred": bool(r["starred_at"])}
            for r in rows if (cast := idea_cast_from_version(r["params"]))]


def lineup_routes(*, state: Any, api_wrap: Any, json_fn: Any, body_fn: Any) -> list[Route]:
    @api_wrap("read", owner_only=True)
    async def get_lineups(request: Any, _who: Any):
        async with state.pool.acquire() as conn:
            out = {"ok": True, "lineups": await read_lineups(conn)}
            if request.query_params.get("history") == "1":
                out["history"] = await recent_recorded_cast(conn)
            return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def save_lineup(request: Any, who: Any):
        body = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                lineups = await change_lineups(conn, body.get("operation"), body.get("roles"), who.actor)
        except (ValueError, AttributeError) as exc:
            return json_fn(400, {"ok": False, "error": str(exc) if isinstance(exc, ValueError) else "阵容请求无效"})
        return json_fn(200, {"ok": True, "lineups": lineups})

    return [Route("/api/music/song-art/lineups", get_lineups, methods=["GET"]),
            Route("/api/music/song-art/lineups", save_lineup, methods=["POST"])]
