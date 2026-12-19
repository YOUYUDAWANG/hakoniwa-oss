"""Books 域向箱庭核心注册的原件钻取与数据源新鲜度探针提供器。

本模块归属 Books 域，只依赖底层原语 `domain_registry` 与 `asyncpg`，不反向引入任何核心路由或主脑层。
导入时自动注册至 `domain_registry`；当未来 Books 拆仓独立后，核心侧自动平滑降级。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import asyncpg

from . import domain_registry

BOOKS_CELLAR_PROVIDER_NAME = "books"
BOOKS_CELLAR_KINDS = ("book", "books", "ebook")


def _iso(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


async def cellar_book_sheet(conn: asyncpg.Connection, ident: str) -> dict[str, Any] | None:
    if not ident.isdigit():
        return None
    bk = await conn.fetchrow("SELECT * FROM book_downloads WHERE id = $1", int(ident))
    if bk is None:
        return None
    return {
        "kind": "book",
        "id": str(bk["id"]),
        "kind_label": "电子书",
        "title": bk["title"] or f"电子书 #{bk['id']}",
        "subtitle": " · ".join(x for x in (bk["authors"], bk["extension"], bk["weread_status"]) if x and x != "none") or "电子书库",
        "verified_at": _iso(bk["updated_at"] or bk["created_at"]),
        "summary": bk["weread_error"] or "",
        "fields": [
            {"label": "作者", "value": bk["authors"] or "—"},
            {"label": "格式", "value": bk["extension"] or "—"},
            {"label": "微信读书", "value": bk["weread_status"] or "未推送"},
        ],
        "body_text": "",
        "items": [],
    }


async def cellar_book_search(
    conn: asyncpg.Connection,
    terms: list[str],
    limit: int,
    matches_terms: Callable[[str, list[str]], bool],
) -> list[dict[str, Any]]:
    has_bk = await conn.fetchval("SELECT to_regclass('public.book_downloads') IS NOT NULL")
    if not has_bk:
        return []
    bk_rows = await conn.fetch(
        "SELECT id, title, authors, extension, weread_status, updated_at FROM book_downloads ORDER BY updated_at DESC NULLS LAST LIMIT 80"
    )
    out: list[dict[str, Any]] = []
    for r in bk_rows:
        if matches_terms(f"电子书 读书 {r['title'] or ''} {r['authors'] or ''} {r['extension'] or ''}", terms):
            out.append({
                "id": str(r["id"]),
                "kind": "book",
                "kind_label": "电子书",
                "title": r["title"] or f"电子书 #{r['id']}",
                "subtitle": " · ".join(x for x in (r["authors"], r["extension"], r["weread_status"]) if x and x != "none") or "电子书库",
                "amount": None,
                "at": _iso(r["updated_at"]),
            })
            if len(out) >= limit:
                break
    return out


async def probe_books_latest(conn: asyncpg.Connection) -> Any:
    return await conn.fetchval("SELECT max(updated_at) FROM book_downloads")


async def probe_reading_latest(conn: asyncpg.Connection) -> Any:
    return await conn.fetchval(
        "SELECT GREATEST("
        "(SELECT max(updated_at) FROM book_reading_state), "
        "(SELECT max(updated_at) FROM book_highlights), "
        "(SELECT max(created_at) FROM book_bookmarks))"
    )


async def probe_reading_cognition_latest(conn: asyncpg.Connection) -> Any:
    return await conn.fetchval(
        "SELECT GREATEST("
        "(SELECT max(updated_at) FROM cognitive_lexicon_items), "
        "(SELECT max(updated_at) FROM cognitive_concepts), "
        "(SELECT max(created_at) FROM cognitive_observations))"
    )


def register_books_providers() -> None:
    domain_registry.register_cellar_provider(
        BOOKS_CELLAR_PROVIDER_NAME,
        kinds=BOOKS_CELLAR_KINDS,
        sheet_fn=cellar_book_sheet,
        search_fn=cellar_book_search,
    )
    domain_registry.register_source_probe("books", probe_books_latest)
    domain_registry.register_source_probe("reading", probe_reading_latest)
    domain_registry.register_source_probe("reading_cognition", probe_reading_cognition_latest)


def unregister_books_providers() -> None:
    domain_registry.unregister_cellar_provider(BOOKS_CELLAR_PROVIDER_NAME)
    domain_registry.unregister_source_probe("books")
    domain_registry.unregister_source_probe("reading")
    domain_registry.unregister_source_probe("reading_cognition")


register_books_providers()
