"""灵感琥珀 `excerpts` 核心读写桥（箱庭核心层，零 Books 域导入与零 book_* SQL）。

负责承接 Books 域反转出的跨书灵感检索与结构化想法落盘：
- 仅查询和写入核心 `excerpts` 表，不触碰任何 `book_*` 表；
- 导入时向 `domain_registry` 注册自身回调，供 `context_builder` / `mcp_tools` / `reading_partner` 使用。
"""

from __future__ import annotations

from datetime import date
from typing import Any

import asyncpg

from . import clock, domain_registry
from .seal import Sealer


async def list_book_excerpts(
    conn: asyncpg.Connection,
    valid_origins: list[str],
    limit: int = 20,
) -> list[dict[str, Any]]:
    """按 Books 侧提供的合法 origin 白名单（`books:<id>`）检索阅读来源灵感琥珀。"""
    clean_origins = [o for o in valid_origins if isinstance(o, str) and o.startswith("books:")]
    if not clean_origins:
        return []
    rows = await conn.fetch(
        """SELECT text, source_ref, comment, tags, origin
           FROM excerpts
           WHERE source = 'books' AND origin = ANY($1::text[])
           ORDER BY on_date DESC, id DESC LIMIT $2""",
        clean_origins,
        max(1, min(int(limit or 20), 50)),
    )
    return [dict(r) for r in rows]


async def list_recent_book_excerpts_plain(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    exclude_origin: str = "",
    limit: int = 40,
) -> list[dict[str, Any]]:
    """核心侧在调用独立 Books 服务前预取近期阅读来源灵感琥珀并解封 comment（Books 侧再按书架白名单二次过滤）。"""
    if sealer is None:
        return []
    excl = str(exclude_origin or "").strip()
    rows = await conn.fetch(
        """SELECT text, source_ref, comment, tags, origin
           FROM excerpts
           WHERE source = 'books' AND origin LIKE 'books:%' AND ($1 = '' OR origin <> $1)
           ORDER BY on_date DESC, id DESC LIMIT $2""",
        excl,
        max(1, min(int(limit or 40), 50)),
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        comment = ""
        if r["comment"]:
            try:
                comment = sealer.open(r["comment"])[:280]
            except Exception:  # noqa: BLE001
                comment = ""
        out.append({
            "text": str(r["text"] or ""),
            "source_ref": str(r["source_ref"] or ""),
            "comment": comment,
            "tags": str(r["tags"] or ""),
            "origin": str(r["origin"] or ""),
        })
    return out


def _coerce_on_date(raw: Any) -> date:
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str) and raw.strip():
        return date.fromisoformat(raw.strip()[:10])
    return clock.today()


async def save_book_excerpt(
    conn: asyncpg.Connection,
    sealer: Sealer,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """将 Books 域生成的结构化阅读想法载荷加密落库至核心 `excerpts` 表。"""
    comment_body = str(payload.get("comment_body") or "").strip()
    sealed_comment = sealer.seal(comment_body[:2000]) if comment_body else ""
    on_date = _coerce_on_date(payload.get("on_date"))
    row = await conn.fetchrow(
        """INSERT INTO excerpts (on_date, text, source_ref, comment, tags, origin, created_by, source)
           VALUES ($1, $2, $3, $4, $5, $6, $7, 'books')
           RETURNING id, on_date, source_ref, tags""",
        on_date,
        payload["quote"],
        payload["source_ref"],
        sealed_comment,
        payload["tags"],
        payload["origin"],
        payload["actor"],
    )
    return {
        "ok": True,
        "excerpt_id": int(row["id"]),
        "source_ref": row["source_ref"],
        "epistemic_role": payload["epistemic_role"],
        "epistemic_label": payload["epistemic_label"],
        "tags": row["tags"],
    }


def register_excerpts_bridge() -> None:
    domain_registry.register_excerpts_bridge(
        list_by_origins_fn=list_book_excerpts,
        save_fn=save_book_excerpt,
    )


register_excerpts_bridge()
