"""Read-only Suwayomi catalog. Only local server IDs cross the client boundary."""
from __future__ import annotations

import json
import time

import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import auth
from .http_core import _body, _json, api, state

SOURCES = {
    "copy": "6696312508930833206",  # LittleSurvival/copymanga-copy20 v1.6.89
    "zh": "3561131545129718586",
    "ja": "8396089563187142394",
}
BASE = "http://127.0.0.1:14567/api/v1/"


@api("read")
async def manga(request: Request, who: auth.Principal) -> Response:
    p = request.path_params
    try:
        async with httpx.AsyncClient(base_url=BASE, trust_env=False, timeout=25) as client:
            if "lang" in p:
                source = SOURCES.get(p["lang"])
                query = request.query_params.get("q", "").strip()
                if not source or len(query) > 120 or not 1 <= p["page"] <= 500:
                    return _json(400, {"detail": "请检查图源、关键词或页码"})
                path = f"source/{source}/"
                if query:
                    res = await client.get(path + "search", params={"searchTerm": query, "pageNum": p["page"]})
                else:
                    res = await client.get(path + f"popular/{p['page']}")
                result = res.raise_for_status().json()
                items = [{"id": x["id"], "title": x["title"]} for x in result["mangaList"]
                         if str(x["sourceId"]) == source]
                return _json(200, {"items": items, "more": result["hasNextPage"]})

            path = f"manga/{p['book']}"
            if request.url.path.endswith("/info"):
                result = (await client.get(path)).raise_for_status().json()
                return _json(200, {k: result.get(k) for k in ("author", "description", "status")})
            if request.url.path.endswith("/cover"):
                path += "/thumbnail"
            elif "chapter" not in p:
                result = (await client.get(path + "/chapters", params={"onlineFetch": "true"})).raise_for_status().json()
                return _json(200, {"items": [
                    {"id": x["index"], "title": x["name"], "locked": x["name"].startswith(("🔒", "💴"))}
                    for x in reversed(result)
                ]})
            else:
                path += f"/chapter/{p['chapter']}"
                if "page" not in p:
                    result = (await client.get(path)).raise_for_status().json()
                    return _json(200, {"count": result["pageCount"]})
                path += f"/page/{p['page']}?updateProgress=false"

            res = (await client.get(path)).raise_for_status()
            mime = res.headers.get("content-type", "").split(";")[0]
            if mime == "image/jpg":
                mime = "image/jpeg"
            if mime in {"image/webp", "image/jpeg", "image/png", "image/avif", "image/gif"}:
                return Response(res.content, media_type=mime, headers={
                    "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
                })
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return _json(502, {"detail": "图源暂时无法提供这项内容"})
    return _json(502, {"detail": "图源没有返回图片"})


SHELF_KEY = "books.manga."


@api("sealed")
async def shelf(request: Request, who: auth.Principal) -> Response:
    async with state.pool.acquire() as conn:
        rows = await conn.fetch("SELECT value FROM settings WHERE key LIKE 'books.manga.%' ORDER BY updated_at DESC")
    return _json(200, {"items": [json.loads(row["value"]) for row in rows]})


@api("write", audit_writes=False)
async def save(request: Request, who: auth.Principal) -> Response:
    """Merge one user action, never overwrite another device's shelf with a snapshot."""
    body = await _body(request)
    book_id = request.path_params["book"]
    key = SHELF_KEY + str(book_id)
    lang, title, action = body.get("lang"), body.get("title"), body.get("action")
    if lang not in tuple(SOURCES) or not isinstance(title, str) or not 0 < len(title) <= 512:
        return _json(400, {"detail": "作品信息不完整"})
    if action in ("read", "mark"):
        chapter, page, count, at = (body.get(k) for k in ("chapter", "page", "count", "at"))
        if not (isinstance(chapter, dict) and type(chapter.get("id")) is int and chapter["id"] > 0
                and isinstance(chapter.get("title"), str) and len(chapter["title"]) <= 512
                and all(type(v) is int for v in (page, count, at)) and 0 <= page < count <= 100000):
            return _json(400, {"detail": "阅读位置无效"})
        pos = {"chapter": {"id": chapter["id"], "title": chapter["title"]}, "page": page, "count": count, "at": at}
    elif action != "pin":
        return _json(400, {"detail": "未知操作"})
    if action != "read" and type(body.get("enabled")) is not bool:
        return _json(400, {"detail": "缺少开关状态"})

    async with state.pool.acquire() as conn, conn.transaction():
        await conn.execute("INSERT INTO settings(key,value,updated_by) VALUES($1,'{}','books') ON CONFLICT DO NOTHING", key)
        item = json.loads(await conn.fetchval("SELECT value FROM settings WHERE key=$1 FOR UPDATE", key))
        item.update(id=book_id, title=title, lang=lang)
        if action == "pin":
            if body["enabled"] and not item.get("pinned"):
                item["addedAt"] = time.time_ns() // 1_000_000
            item["pinned"] = body["enabled"]
        elif action == "mark":
            marks = item.setdefault("marks", {})
            marker = f"{chapter['id']}-{page}"
            if body["enabled"]:
                marks[marker] = pos
            else:
                marks.pop(marker, None)
        elif at >= item.get("progress", {}).get("at", 0):
            item["progress"] = pos
            item.setdefault("positions", {})[str(chapter["id"])] = [page, count]
        await conn.execute("UPDATE settings SET value=$2, updated_at=now(), updated_by='books' WHERE key=$1",
                           key, json.dumps(item, ensure_ascii=False))
    return _json(200, {"ok": True})


def routes() -> list[Route]:
    base = "/api/books/manga/"
    return [
        Route(base + "shelf", shelf, methods=["GET"]),
        Route(base + "shelf/{book:int}", save, methods=["POST"]),
    ] + [Route(base + path, manga, methods=["GET"]) for path in (
        "catalog/{lang}/{page:int}", "{book:int}/info", "{book:int}/cover", "{book:int}/chapters",
        "{book:int}/{chapter:int}", "{book:int}/{chapter:int}/{page:int}",
    )]
