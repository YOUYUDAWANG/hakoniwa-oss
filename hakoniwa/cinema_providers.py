"""Cinema 域向箱庭核心注册的原件钻取、数据源新鲜度探针与回忆检索提供器（Step 5.2 PR 1）。

本模块归属 Cinema 域，只依赖底层原语 `domain_registry` 与 `asyncpg`，不反向引入任何核心路由、主脑层或 Music 域。
导入时自动注册至 `domain_registry`；当未来 Cinema 拆仓独立后，核心侧自动平滑降级。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import asyncpg

from . import domain_registry

CINEMA_CELLAR_PROVIDER_NAME = "cinema"
CINEMA_CELLAR_KINDS = ("cinema", "movie", "anime", "cinema_item")
COUNT_AFTER = 60.0   # 看了不到 1 分钟、又没看完的不算看过（与 cinema.COUNT_AFTER 同口径）


def _iso(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def _watch_label(r: Any) -> str:
    return f"《{r['title']}》" + (f"{r['episode_label']}" if r["episode_label"] else "")


def _counts(r: Any) -> bool:
    return bool(r["finished"]) or float(r["watched"] or 0) >= COUNT_AFTER or r["player"] != "browser"


def _watch_line(r: Any) -> str:
    if r["player"] != "browser":
        return f"{_watch_label(r)}（交给 {'IINA' if r['player'] == 'iina' else 'Infuse'} 放的，看了多久不知道）"
    mins = round(float(r["watched"] or 0) / 60)
    return f"{_watch_label(r)}（{'看完了' if r['finished'] else f'看了 {mins} 分钟'}）"


async def cellar_cinema_sheet(conn: asyncpg.Connection, ident: str) -> dict[str, Any] | None:
    if not ident.isdigit():
        return None
    has_cin = await conn.fetchval("SELECT to_regclass('public.cinema_subscriptions') IS NOT NULL")
    if not has_cin:
        return None
    sub = await conn.fetchrow(
        "SELECT id, title, season, status, message, updated_at, created_at FROM cinema_subscriptions WHERE id = $1",
        int(ident),
    )
    if sub is None:
        return None
    s_tag = f" S{sub['season']}" if sub["season"] else ""
    return {
        "kind": "cinema_item",
        "id": str(sub["id"]),
        "kind_label": "放映厅",
        "title": f"{sub['title']}{s_tag}",
        "subtitle": f"放映厅订阅 · {sub['status'] or '跟踪中'}",
        "verified_at": _iso(sub["updated_at"] or sub["created_at"]),
        "summary": str(sub["message"] or ""),
        "fields": [
            {"label": "状态", "value": str(sub["status"] or "跟踪中")},
            {"label": "季次", "value": f"第 {sub['season']} 季" if sub["season"] else "—"},
        ],
        "body_text": "",
        "items": [],
    }


async def cellar_cinema_search(
    conn: asyncpg.Connection,
    terms: list[str],
    limit: int,
    matches_terms: Callable[[str, list[str]], bool],
) -> list[dict[str, Any]]:
    has_cin = await conn.fetchval("SELECT to_regclass('public.cinema_subscriptions') IS NOT NULL")
    if not has_cin:
        return []
    cin_rows = await conn.fetch(
        "SELECT id, title, season, status, updated_at FROM cinema_subscriptions ORDER BY updated_at DESC NULLS LAST LIMIT 80"
    )
    out: list[dict[str, Any]] = []
    for r in cin_rows:
        if matches_terms(f"放映厅 追番 电影 {r['title']} {r['status']}", terms):
            s_tag = f" S{r['season']}" if r["season"] else ""
            out.append({
                "id": str(r["id"]),
                "kind": "cinema_item",
                "kind_label": "放映厅",
                "title": f"{r['title']}{s_tag}",
                "subtitle": f"放映厅订阅 · {r['status'] or '跟踪中'}",
                "amount": None,
                "at": _iso(r["updated_at"]),
            })
            if len(out) >= limit:
                break
    return out


async def probe_cinema_latest(conn: asyncpg.Connection) -> Any:
    return await conn.fetchval("SELECT max(started_at) FROM cinema_watches")


async def recall_cinema_hits(conn: Any, hit: Any, q: str, *, on: Any = None, cap: int = 6) -> list[dict[str, Any]]:
    """回忆里的「看过的片子」：按片名、集名找；on 只看那一天。hit 是回忆那边的匹配函数。"""
    rows = await conn.fetch(
        """SELECT title, episode_label, player, watched, finished, started_at
           FROM cinema_watches WHERE title <> '' ORDER BY started_at DESC LIMIT 3000"""
    )
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        if not _counts(r) or (on and r["started_at"] and r["started_at"].date() != on):
            continue
        key = (r["title"], r["episode_label"])
        if key in seen:
            seen[key]["times"] += 1
            continue
        if hit(f"{r['title']} {r['episode_label']}", q):
            seen[key] = {"row": r, "times": 1}
    out: list[dict[str, Any]] = []
    for (title, ep), v in list(seen.items())[:cap]:
        r = v["row"]
        day = r["started_at"].date().isoformat() if r["started_at"] else None
        out.append({
            "domain": "cinema",
            "ref": f"cinema:{title}|{ep}",
            "on_date": day,
            "excerpt": f"{_watch_line(r)}，最近 {day or '?'}" + (f"，看过 {v['times']} 次" if v["times"] > 1 else ""),
            "trust": "sensor_observed",
        })
    return out


def register_cinema_providers() -> None:
    domain_registry.register_cellar_provider(
        CINEMA_CELLAR_PROVIDER_NAME,
        kinds=CINEMA_CELLAR_KINDS,
        sheet_fn=cellar_cinema_sheet,
        search_fn=cellar_cinema_search,
    )
    domain_registry.register_source_probe("cinema", probe_cinema_latest)
    domain_registry.register_recall_provider("cinema", recall_cinema_hits)


def unregister_cinema_providers() -> None:
    domain_registry.unregister_cellar_provider(CINEMA_CELLAR_PROVIDER_NAME)
    domain_registry.unregister_source_probe("cinema")
    domain_registry.unregister_recall_provider("cinema")


register_cinema_providers()
