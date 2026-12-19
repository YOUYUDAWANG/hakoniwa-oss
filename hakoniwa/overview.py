"""「今天」的汇总：等你处理的一切。网页首页和管家都用这一份，口径一致。"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any

import asyncpg
import httpx

from . import attention, domains, events, quotas, views
from .nenrin import NenrinClient, NenrinError
from .seal import Sealer

log = logging.getLogger("hakoniwa.overview")


SOURCE_LABEL = {"mac": "Mac 采集器（日记、照片）", "github": "GitHub", "nenrin": "年轮", "hibi": "日々 Hibi", "iphone": "iPhone 快捷指令"}


async def auto_complete_hands_on(conn: asyncpg.Connection, sealer: Sealer, srcs: list[dict[str, Any]] | None = None) -> list[int]:
    """来源恢复正常后，仅按结构化 key（source:<名> / source_down:<名> / hands_on:<名>）自动标完对应的掉线提醒；不再用标题子串猜。"""
    del sealer
    srcs = srcs if srcs is not None else await events.sources(conn)
    ok_sources = {s["source"].lower() for s in srcs if not s.get("stale") and s.get("last_at")}
    stale_sources = {s["source"].lower() for s in srcs if s.get("stale")}
    if not ok_sources:
        return []
    open_rows = await conn.fetch("SELECT id, key FROM butler_items WHERE mode='suggested' AND status IN ('open', 'later')")
    if not open_rows:
        return []
    done_ids: list[int] = []
    for r in open_rows:
        key = (r["key"] or "").strip().lower()
        if not key.startswith(("source:", "source_down:", "hands_on:")):
            continue
        parts = [p for p in key.split(":")[1:] if p]
        matched_ok = {p for p in parts if p in ok_sources}
        matched_stale = {p for p in parts if p in stale_sources}
        if matched_ok and not matched_stale:
            await conn.execute(
                "UPDATE butler_items SET status='done', decided_at=now(), decided_by='auto:recovered', result='已自动检测到来源恢复正常' WHERE id=$1 AND status IN ('open', 'later')",
                r["id"],
            )
            done_ids.append(r["id"])
    return done_ids


async def build(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, d: date, sealed: bool) -> dict[str, Any]:
    """sealed=False 时不带人、健康、卡片和盯梢状态（给没有 sealed 作用域的 key）。年轮未配置或临时不可达时优雅降级返回本地数据。"""
    nenrin_configured = bool(nenrin is not None and str(getattr(getattr(nenrin, "http", None), "base_url", "") or "").strip())
    nenrin_ok = nenrin_configured
    nenrin_error = ""
    if nenrin_configured:
        try:
            raw_projects, raw_nexts, graph = await asyncio.gather(
                nenrin.projects(),
                nenrin.facts(["next"]),
                nenrin.graph(views.GRAPH_TYPES),
            )
            held = views.held_projects(raw_projects)
            nexts = [n for n in views.nexts(raw_nexts) if n["project"] not in held]
        except (NenrinError, httpx.HTTPError, TimeoutError, OSError) as exc:
            nenrin_ok = False
            nenrin_error = str(exc)[:200] or type(exc).__name__
            log.warning("overview: 年轮不可达，降级仅返回本地数据（%s）", nenrin_error)
            raw_projects, held, nexts, graph = [], set(), [], {}
    else:
        raw_projects, held, nexts, graph = [], set(), [], {}
    res = views.resources(graph, d)
    projects, _ = views.projects(raw_projects, nexts, d)
    out: dict[str, Any] = {
        "today": d.isoformat(), "stale_days": views.STALE_DAYS, "soon_days": views.SOON_DAYS,
        "nenrin_unavailable": not nenrin_ok,
        **({"nenrin_error": nenrin_error} if nenrin_error else {}),
        "waiting": [n for n in nexts if n["waiting"]],
        "soon": [a for a in res["accounts"] if a["days_left"] is not None and a["days_left"] <= views.SOON_DAYS],
        "next_renew": next((a for a in res["accounts"] if a["days_left"] is not None and a["days_left"] >= 0), None),
        "active_projects": sum(1 for p in projects if p["status"] == "active"),
        "stale_projects": [p["name"] for p in projects if p["status"] == "active" and (p["days_quiet"] or 0) > views.STALE_DAYS],
        "endpoints": sum(len(s["endpoints"]) for s in res["services"]),
        "quiet": views.quiet_endpoints(graph),
        "cards": [], "watch": [],
    }
    async with pool.acquire() as conn:
        # 配了 source.expect.<名> 却超时没来数据的来源（2026-11-09：Mac 采集器停了 22 小时，只在设置·信息流里能看到，
        # 今天页和管家都不知道）。只给名字和多久没来，不带内容。
        srcs = await events.sources(conn)
        await auto_complete_hands_on(conn, sealer, srcs)
        out["sources_down"] = [{"source": s["source"], "label": SOURCE_LABEL.get(s["source"], s["source"]),
                                "hours": round(s["age"] / 3600) if s.get("age") is not None else None}
                               for s in srcs if s.get("stale")]
        out["goals"] = [g for g in await domains.goals_digest(conn, d) if g["stuck"] or g["late"] or (g["days_left"] is not None and g["days_left"] <= 14)]
        out["quotas_due"] = (await quotas.digest(conn, d))["alerts"]   # 额度快用完、快到期、已过期（不封存）
        if sealed:
            people = await domains.people_digest(conn, sealer, d)
            out["people_due"] = people["due"][:8]
            out["birthdays"] = [b for b in people["birthdays"] if b["in_days"] <= 7]
            out["promises"] = [p for p in people["promises"] if p["direction"] == "我答应的" and p["in_days"] is not None and p["in_days"] <= 3]
            out["health_due"] = [h for h in (await domains.health_digest(conn, d))["due"] if h["in_days"] <= 14]
            out["docs_due"] = [doc for doc in (await domains.documents_digest(conn, sealer, d))["due"] if doc["in_days"] <= 30]
            out["warranty_due"] = [w for w in (await domains.devices_digest(conn, sealer, d))["warranty_due"] if w["in_days"] <= 30]
            out["cards"] = await views.cards(conn)
            out["watch"] = [dict(r) | {"since": r["since"].isoformat() if r["since"] else None, "updated_at": r["updated_at"].isoformat()}
                            for r in await conn.fetch("SELECT key, fails, since, card_id, updated_at FROM watch_state ORDER BY since")]
            from . import ops_health
            out["ops_faults"] = await ops_health.list_open(conn, limit=20)
    return out


async def attach_attention(conn: asyncpg.Connection, sealer: Sealer, out: dict[str, Any], today: date) -> dict[str, Any]:
    """今天页算完邮件和日程之后再排注意力：给三件最该看的，并取走一次性静音提示。"""
    out["attention_top3"] = await attention.build_attention_top3(conn, sealer, out, today)
    out["first_muted_notice"] = await attention.take_first_muted_notice(conn)
    return out
