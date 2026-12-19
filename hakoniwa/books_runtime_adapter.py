"""Books 实时能力边界适配器（Step 5.1 PR 3：核心与 Books 域的最后一道解耦接缝）。

职责：
1. 供核心 `context_builder.py`（`build_reading_pack_items`）与 `mcp_tools.py`（`call_books_mcp_op`）统一调用；
2. 双模无缝切换：
   - 默认模式（`settings.books_internal_url` 为空）：直接进程内调用 `reading_partner`，零网络开销、100% 保持现网行为；
   - 独立服务模式（`settings.books_internal_url` 非空）：通过带 `X-Hakoniwa-Internal-Token` 的内部 HTTP POST 调用
     `${books_internal_url}/internal/books/reading-pack` 与 `/internal/books/mcp-op`，超时可控；
     `reading-pack` 不可达时平滑降级为空，绝不拖死主聊天链；`mcp-op` 不可达时抛出明确 `BooksAdapterError`；
3. 核心侧主权守卫：独立服务模式下，跨书 `excerpts` 由核心侧预取解封后传给 Books 做书架白名单过滤，
   `cognition` / `save_thought` 返回的结构化认识论载荷由核心侧经 `excerpts_bridge` 加密落盘至核心 `excerpts` 表。
"""

from __future__ import annotations

import logging
from typing import Any

import asyncpg
import httpx

from . import auth, books, excerpts_bridge, http_core, reading_partner
from .config import Settings, get_settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.books_runtime_adapter")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
DEFAULT_READING_PACK_TIMEOUT = 4.0
DEFAULT_MCP_OP_TIMEOUT = 30.0


class BooksAdapterError(Exception):
    """Books 实时能力边界统一异常（屏蔽底层 books.BooksError 与远端 HTTP 错误细节）。"""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "books") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _resolve_settings(settings: Settings | None = None, st: Any = None) -> Settings:
    if settings is not None:
        return settings
    if st is not None and getattr(st, "settings", None) is not None:
        return st.settings
    state_settings = getattr(http_core.state, "settings", None)
    if state_settings is not None:
        return state_settings
    return get_settings()


def _internal_url(settings: Settings) -> str:
    return str(getattr(settings, "books_internal_url", "") or "").strip().rstrip("/")


def _internal_token(settings: Settings) -> str:
    raw = getattr(settings, "books_internal_token", "")
    if hasattr(raw, "get_secret_value"):
        return str(raw.get_secret_value() or "").strip()
    return str(raw or "").strip()


def _resolve_transport(
    transport: httpx.AsyncBaseTransport | None,
    st: Any = None,
) -> httpx.AsyncBaseTransport | None:
    if transport is not None:
        return transport
    if st is not None:
        t = getattr(st, "books_transport", None)
        if t is not None:
            return t
    return getattr(http_core.state, "books_transport", None)


def _serialize_principal(who: auth.Principal) -> dict[str, Any]:
    return {
        "kind": str(who.kind),
        "name": str(who.name),
        "scopes": sorted(str(s) for s in (who.scopes or ())),
        "via": str(who.via or "key"),
        "key_id": who.key_id,
    }


def _extract_error_info(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        code = str(data.get("error") or "books_remote_error").strip()
        detail = str(data.get("detail") or data.get("message") or f"Books 服务返回 HTTP {resp.status_code}").strip()
        return code, detail
    return "books_remote_error", f"Books 服务返回 HTTP {resp.status_code}"


async def _persist_deferred_thought(st: Any, out: dict[str, Any]) -> dict[str, Any]:
    payload = out.get("thought_payload")
    if not isinstance(payload, dict):
        return out
    if out.get("persisted") is True and isinstance(out.get("excerpt_id"), int):
        return out
    sealer: Sealer | None = getattr(st, "sealer", None)
    if sealer is None:
        raise BooksAdapterError("缺少加密器，无法落库阅读想法", status_code=400, code="books")
    pool = getattr(st, "pool", None)
    if pool is None:
        raise BooksAdapterError("核心数据库连接池未就绪，无法落库阅读想法", status_code=503, code="books_unavailable")
    async with pool.acquire() as conn:
        return await excerpts_bridge.save_book_excerpt(conn, sealer, payload)


async def build_reading_pack_items(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    chat_scope: dict[str, Any] | None,
    focus_context: dict[str, Any] | None,
    user_text: str,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_READING_PACK_TIMEOUT,
) -> list[dict[str, Any]]:
    """构建 `chat_scope.area == 'books'` 实时防剧透陪读上下文条目（进程内 / HTTP 双模）。"""
    eff_settings = _resolve_settings(settings)
    base_url = _internal_url(eff_settings)
    if not base_url:
        return await reading_partner.build_scoped_reading_pack_items(
            conn,
            sealer,
            chat_scope=chat_scope,
            focus_context=focus_context,
            user_text=user_text,
            list_excerpts_fn=excerpts_bridge.list_book_excerpts,
        )

    obj = str((chat_scope or {}).get("object") or (focus_context or {}).get("id") or "").strip()
    if not obj.isdigit():
        return []

    try:
        preloaded_excerpts = await excerpts_bridge.list_recent_book_excerpts_plain(
            conn,
            sealer,
            exclude_origin=f"books:{int(obj)}",
            limit=40,
        )
    except Exception as exc:  # noqa: BLE001 — 跨书灵感预取失败不阻断陪读上下文
        log.warning("books_runtime_adapter: 预取跨书灵感降级 (%s)", type(exc).__name__)
        preloaded_excerpts = []

    headers = {INTERNAL_TOKEN_HEADER: _internal_token(eff_settings)} if _internal_token(eff_settings) else {}
    eff_transport = _resolve_transport(transport)
    req_body = {
        "chat_scope": chat_scope,
        "focus_context": focus_context,
        "user_text": user_text,
        "book_excerpts": preloaded_excerpts,
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/books/reading-pack", json=req_body, headers=headers)
        if resp.status_code != 200:
            code, detail = _extract_error_info(resp)
            log.warning(
                "books_runtime_adapter: reading-pack 远端降级 (status=%s code=%s detail=%s)",
                resp.status_code,
                code,
                detail[:120],
            )
            return []
        data = resp.json()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.warning("books_runtime_adapter: reading-pack 不可达平滑降级 (%s)", type(exc).__name__)
        return []

    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list):
        return []
    return [item for item in raw_items if isinstance(item, dict)]


async def call_books_mcp_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    query: str = "",
    book_ref: str = "",
    book_id: int = 0,
    ext: str = "",
    language: str = "",
    from_year: int = 0,
    to_year: int = 0,
    order: str = "",
    page: int = 1,
    count: int = 10,
    send_to_weread: bool = True,
    force: bool = False,
    title: str = "",
    authors: str = "",
    year: str = "",
    chapter_index: int = -1,
    cfi: str = "",
    epistemic_role: str = "",
    quote: str = "",
    comment: str = "",
    tts_config: dict[str, Any] | str | None = None,
    chapter_title: str = "",
    tags: list[str] | None = None,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = DEFAULT_MCP_OP_TIMEOUT,
) -> dict[str, Any]:
    """统一执行 `hakoniwa_nijika_books` MCP 操作（进程内 / HTTP 双模 + 核心侧 `excerpts` 落盘）。"""
    eff_settings = _resolve_settings(settings, st=st)
    base_url = _internal_url(eff_settings)
    action = (op or "").strip().lower()

    if not base_url:
        try:
            if action == "save_thought":
                auth.require(who, "books")
                sealer: Sealer | None = getattr(st, "sealer", None)
                if sealer is None:
                    raise books.BooksError("缺少加密器，无法落库阅读想法")
                async with st.pool.acquire() as conn:
                    return await reading_partner.save_reading_thought(
                        conn,
                        sealer,
                        book_id=int(book_id or 0),
                        chapter_title=chapter_title,
                        quote=quote or comment,
                        comment=comment,
                        epistemic_role=(epistemic_role or "").strip().lower() or "user_view",
                        tags=tags or [],
                        actor=who.actor,
                        save_excerpt_fn=excerpts_bridge.save_book_excerpt,
                    )
            return await reading_partner.nijika_books_extended_op(
                st,
                who,
                op=op,
                query=query,
                book_ref=book_ref,
                book_id=book_id,
                ext=ext,
                language=language,
                from_year=from_year,
                to_year=to_year,
                order=order,
                page=page,
                count=count,
                send_to_weread=send_to_weread,
                force=force,
                title=title,
                authors=authors,
                year=year,
                chapter_index=chapter_index,
                cfi=cfi,
                epistemic_role=epistemic_role,
                quote=quote,
                comment=comment,
                tts_config=tts_config,
                list_excerpts_fn=excerpts_bridge.list_book_excerpts,
                save_excerpt_fn=excerpts_bridge.save_book_excerpt,
            )
        except books.BooksError as exc:
            raise BooksAdapterError(str(exc)) from exc

    # 独立服务模式：先在核心侧快速验权，避免无效网络往返
    auth.require(who, "books")

    preloaded_excerpts: list[dict[str, Any]] = []
    if (
        action == "context"
        and auth.allows(who, "sealed_data")
        and getattr(st, "sealer", None) is not None
        and getattr(st, "pool", None) is not None
    ):
        try:
            async with st.pool.acquire() as conn:
                preloaded_excerpts = await excerpts_bridge.list_recent_book_excerpts_plain(
                    conn,
                    st.sealer,
                    exclude_origin=f"books:{int(book_id)}" if int(book_id or 0) > 0 else "",
                    limit=40,
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("books_runtime_adapter: context 预取跨书灵感降级 (%s)", type(exc).__name__)
            preloaded_excerpts = []

    headers = {INTERNAL_TOKEN_HEADER: _internal_token(eff_settings)} if _internal_token(eff_settings) else {}
    eff_transport = _resolve_transport(transport, st=st)
    req_body: dict[str, Any] = {
        "principal": _serialize_principal(who),
        "op": op,
        "query": query,
        "book_ref": book_ref,
        "book_id": int(book_id or 0),
        "ext": ext,
        "language": language,
        "from_year": int(from_year or 0),
        "to_year": int(to_year or 0),
        "order": order,
        "page": int(page or 1),
        "count": int(count or 10),
        "send_to_weread": bool(send_to_weread),
        "force": bool(force),
        "title": title,
        "authors": authors,
        "year": year,
        "chapter_index": int(chapter_index),
        "cfi": cfi,
        "epistemic_role": epistemic_role,
        "quote": quote,
        "comment": comment,
        "tts_config": tts_config,
        "chapter_title": chapter_title,
        "tags": list(tags) if isinstance(tags, list) else [],
        "book_excerpts": preloaded_excerpts,
    }
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=eff_transport,
            timeout=httpx.Timeout(timeout),
        ) as client:
            resp = await client.post("/internal/books/mcp-op", json=req_body, headers=headers)
    except httpx.TimeoutException as exc:
        raise BooksAdapterError("Books 独立服务响应超时，请稍后重试", status_code=504, code="books_timeout") from exc
    except httpx.HTTPError as exc:
        raise BooksAdapterError(
            f"Books 独立服务不可达（{type(exc).__name__}）",
            status_code=503,
            code="books_unreachable",
        ) from exc

    if resp.status_code != 200:
        code, detail = _extract_error_info(resp)
        if resp.status_code == 403 and code == "forbidden":
            raise PermissionError(detail)
        if resp.status_code == 400 and code == "invalid":
            raise ValueError(detail)
        raise BooksAdapterError(detail, status_code=resp.status_code, code=code)

    try:
        out = resp.json()
    except ValueError as exc:
        raise BooksAdapterError("Books 独立服务返回了非法 JSON", status_code=502, code="books_bad_gateway") from exc

    if not isinstance(out, dict):
        raise BooksAdapterError("Books 独立服务返回格式异常", status_code=502, code="books_bad_gateway")

    if isinstance(out.get("thought_payload"), dict) and (
        out.get("persisted") is False or out.get("excerpt_id") is None
    ):
        return await _persist_deferred_thought(st, out)
    return out
