"""Books 独立 ASGI 服务启动入口（Step 5.1 PR 3：物理拆仓前的独立运行时边界）。

对外提供：
- `GET /health`：独立服务健康探活；
- `/api/books/*`：复用 `books_http.routes()` 全部面向客户端/网页的阅读与听书接口；
- `POST /internal/books/reading-pack`：受 `X-Hakoniwa-Internal-Token` 保护的实时防剧透陪读上下文端点；
- `POST /internal/books/mcp-op`：受 `X-Hakoniwa-Internal-Token` 保护的虹夏共读 MCP 能力端点；
  `cognition` / `save_thought` 仅校验并构造结构化认识论载荷返回，不直接写入核心 `excerpts` 表。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date, datetime
import hmac
import logging
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import auth, books, books_http, books_providers, cluster_epoch, excerpts_bridge, http_core, oidc as oidc_mod, reading_partner
from .auth import Authenticator, Principal
from .config import Settings, get_settings
from .db import create_pool, migrate
from .http_core import _body, _json
from .passkeys import Passkeys
from .seal import Sealer

log = logging.getLogger("hakoniwa.books_app")

INTERNAL_TOKEN_HEADER = "X-Hakoniwa-Internal-Token"
SHUTDOWN_GRACE_SECONDS = 10


@dataclass
class BooksRuntimeState:
    settings: Settings
    pool: Any = None
    sealer: Sealer = field(default_factory=lambda: Sealer(""))
    passkeys: Passkeys | None = None
    oidc: Any = None
    auth: Authenticator | None = None
    pinned_epoch: int | None = None


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in value]
    return value


def _read_secret(raw: Any) -> str:
    if hasattr(raw, "get_secret_value"):
        return str(raw.get_secret_value() or "").strip()
    return str(raw or "").strip()


def _read_expected_token(settings: Settings, explicit_token: str | None) -> str:
    if explicit_token is not None:
        return str(explicit_token).strip()
    return _read_secret(getattr(settings, "books_internal_token", ""))


def _verify_internal_token(request: Request, expected_token: str) -> Response | None:
    """常量时间比对内部服务令牌；未配置时强制拒绝，绝不裸奔。"""
    if not expected_token:
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_token_not_configured",
                "detail": "Books 内部鉴权令牌未配置，拒绝访问内部端点",
            },
        )
    provided = (request.headers.get(INTERNAL_TOKEN_HEADER) or "").strip()
    if not provided:
        return _json(
            401,
            {
                "ok": False,
                "error": "internal_unauthorized",
                "detail": f"缺少 {INTERNAL_TOKEN_HEADER} 请求头",
            },
        )
    if not hmac.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8")):
        return _json(
            403,
            {
                "ok": False,
                "error": "internal_forbidden",
                "detail": "内部鉴权令牌无效",
            },
        )
    return None


def _principal_from_payload(raw: Any) -> Principal:
    if not isinstance(raw, dict):
        raise ValueError("principal 必须是 JSON 对象")
    kind = str(raw.get("kind") or "").strip()
    name = str(raw.get("name") or "").strip()
    if kind not in ("owner", "key", "viewer") or not name:
        raise ValueError("principal 缺少合法的 kind 或 name")
    raw_scopes = raw.get("scopes")
    if raw_scopes is None:
        scopes: frozenset[str] = frozenset()
    elif isinstance(raw_scopes, list):
        scopes = frozenset(str(s).strip() for s in raw_scopes if str(s or "").strip())
    else:
        raise ValueError("principal.scopes 必须是字符串列表")
    via = str(raw.get("via") or "key").strip() or "key"
    raw_kid = raw.get("key_id")
    key_id = int(raw_kid) if isinstance(raw_kid, int) and not isinstance(raw_kid, bool) else None
    return Principal(kind=kind, name=name, scopes=scopes, via=via, key_id=key_id)


def _memory_excerpts_loader(raw_excerpts: Any):
    """基于核心传入的已解封跨书灵感列表，仍按 Books 书架 valid_origins 白名单过滤，绝不直查 excerpts 表。"""
    rows = [dict(r) for r in raw_excerpts if isinstance(r, dict)] if isinstance(raw_excerpts, list) else []

    async def _load(_conn: Any, valid_origins: list[str], limit: int = 20) -> list[dict[str, Any]]:
        allowed = {o for o in valid_origins if isinstance(o, str) and o.startswith("books:")}
        if not allowed or not rows:
            return []
        lim = max(1, min(int(limit or 20), 50))
        return [r for r in rows if str(r.get("origin") or "") in allowed][:lim]

    return _load


async def _defer_excerpt_save(_conn: Any, _sealer: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """独立 Books 服务不直写核心 `excerpts` 表，返回结构化认识论载荷交由核心侧加密落盘。"""
    return {
        "ok": True,
        "excerpt_id": None,
        "persisted": False,
        "source_ref": payload["source_ref"],
        "epistemic_role": payload["epistemic_role"],
        "epistemic_label": payload["epistemic_label"],
        "tags": payload["tags"],
        "thought_payload": payload,
    }


def _bind_http_core_state(bst: BooksRuntimeState) -> None:
    http_core.state.settings = bst.settings
    http_core.state.pool = bst.pool
    http_core.state.sealer = bst.sealer
    if bst.passkeys is not None:
        http_core.state.passkeys = bst.passkeys
    http_core.state.oidc = bst.oidc
    if bst.auth is not None:
        http_core.state.auth = bst.auth
    http_core.state.pinned_epoch = bst.pinned_epoch


def create_books_app(
    settings: Settings | None = None,
    *,
    internal_token: str | None = None,
    pool: Any = None,
    sealer: Sealer | None = None,
    run_migrations: bool = False,
) -> Starlette:
    """构建独立 Books ASGI 应用，包含 `/health`、`/api/books/*` 与受令牌保护的 `/internal/books/*`。"""
    s = settings or get_settings()
    expected_token = _read_expected_token(s, internal_token)
    eff_sealer = sealer if sealer is not None else Sealer(_read_secret(getattr(s, "seal_key", "")))
    bst = BooksRuntimeState(settings=s, pool=pool, sealer=eff_sealer)

    if pool is not None:
        bst.passkeys = Passkeys(pool, s)
        bst.oidc = oidc_mod.OIDCAuth(s)
        bst.auth = Authenticator(pool, s, bst.passkeys, bst.oidc)
        if getattr(http_core.state, "pool", None) is None:
            _bind_http_core_state(bst)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        owns_pool = False
        ro_mode = cluster_epoch.is_read_only_config(s)
        if bst.pool is None:
            if run_migrations and not ro_mode:
                applied = await migrate(s.dsn)
                if applied:
                    log.info("books_app migrations applied: %s", applied)
            bst.pool = await create_pool(s.dsn, s.db_pool_min, s.db_pool_max, s.timezone)
            owns_pool = True
        bst.passkeys = Passkeys(bst.pool, s)
        bst.oidc = oidc_mod.OIDCAuth(s)
        bst.auth = Authenticator(bst.pool, s, bst.passkeys, bst.oidc)
        books_providers.register_books_providers()
        excerpts_bridge.register_excerpts_bridge()
        bst.pinned_epoch = await http_core.claim_app_epoch(bst.pool, s)
        _bind_http_core_state(bst)
        app.state.books_state = bst
        try:
            yield
        finally:
            bst.pinned_epoch = None
            if owns_pool:
                http_core.state.pinned_epoch = None
            if owns_pool and bst.pool is not None:
                await bst.pool.close()
                bst.pool = None

    async def books_health(request: Request) -> JSONResponse:
        cur: BooksRuntimeState = request.app.state.books_state
        ro = cluster_epoch.is_read_only_config(cur.settings)
        if cur.pool is None:
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-books", "error": "pool_not_ready", "read_only": ro},
                status_code=503,
            )
        try:
            async with cur.pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            return JSONResponse({"ok": True, "service": "hakoniwa-books", "read_only": ro})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "service": "hakoniwa-books", "error": type(exc).__name__, "read_only": ro},
                status_code=503,
            )

    async def internal_reading_pack(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: BooksRuntimeState = request.app.state.books_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "books_unavailable", "detail": "Books 数据库连接池未就绪"})
        chat_scope = body.get("chat_scope") if isinstance(body.get("chat_scope"), dict) else None
        focus_context = body.get("focus_context") if isinstance(body.get("focus_context"), dict) else None
        user_text = str(body.get("user_text") or "")
        loader = _memory_excerpts_loader(body.get("book_excerpts"))
        try:
            async with cur.pool.acquire() as conn:
                items = await reading_partner.build_scoped_reading_pack_items(
                    conn,
                    cur.sealer,
                    chat_scope=chat_scope,
                    focus_context=focus_context,
                    user_text=user_text,
                    list_excerpts_fn=loader,
                )
        except books.BooksError as exc:
            return _json(400, {"ok": False, "error": "books", "detail": str(exc)})
        return _json(200, {"ok": True, "items": _json_safe(items)})

    internal_reading_pack._hakoniwa_read_only_safe = True  # type: ignore[attr-defined]

    async def internal_mcp_op(request: Request) -> Response:
        if (err := _verify_internal_token(request, expected_token)) is not None:
            return err
        try:
            body = await _body(request)
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        op = str(body.get("op") or "").strip()
        if not op:
            return _json(400, {"ok": False, "error": "invalid", "detail": "缺少 op 参数"})
        try:
            who = _principal_from_payload(body.get("principal"))
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        cur: BooksRuntimeState = request.app.state.books_state
        if cur.pool is None:
            return _json(503, {"ok": False, "error": "books_unavailable", "detail": "Books 数据库连接池未就绪"})
        loader = _memory_excerpts_loader(body.get("book_excerpts"))
        try:
            if op.lower() == "save_thought":
                auth.require(who, "books")
                async with cur.pool.acquire() as conn:
                    out = await reading_partner.save_reading_thought(
                        conn,
                        cur.sealer,
                        book_id=int(body.get("book_id") or 0),
                        chapter_title=str(body.get("chapter_title") or ""),
                        quote=str(body.get("quote") or body.get("comment") or ""),
                        comment=str(body.get("comment") or ""),
                        epistemic_role=str(body.get("epistemic_role") or "user_view"),
                        tags=body.get("tags") if isinstance(body.get("tags"), list) else [],
                        actor=who.actor,
                        save_excerpt_fn=_defer_excerpt_save,
                    )
            else:
                out = await reading_partner.nijika_books_extended_op(
                    cur,
                    who,
                    op=op,
                    query=str(body.get("query") or ""),
                    book_ref=str(body.get("book_ref") or ""),
                    book_id=int(body.get("book_id") or 0),
                    ext=str(body.get("ext") or ""),
                    language=str(body.get("language") or ""),
                    from_year=int(body.get("from_year") or 0),
                    to_year=int(body.get("to_year") or 0),
                    order=str(body.get("order") or ""),
                    page=int(body.get("page") or 1),
                    count=int(body.get("count") or 10),
                    send_to_weread=bool(body.get("send_to_weread", True)),
                    force=bool(body.get("force", False)),
                    title=str(body.get("title") or ""),
                    authors=str(body.get("authors") or ""),
                    year=str(body.get("year") or ""),
                    chapter_index=int(body["chapter_index"]) if body.get("chapter_index") is not None else -1,
                    cfi=str(body.get("cfi") or ""),
                    epistemic_role=str(body.get("epistemic_role") or ""),
                    quote=str(body.get("quote") or ""),
                    comment=str(body.get("comment") or ""),
                    tts_config=body.get("tts_config"),
                    list_excerpts_fn=loader,
                    save_excerpt_fn=_defer_excerpt_save,
                )
        except (auth.ScopeError, PermissionError) as exc:
            return _json(403, {"ok": False, "error": "forbidden", "detail": str(exc)})
        except books.BooksAuthRequired as exc:
            return _json(401, {"ok": False, "error": "books_auth", "detail": str(exc)})
        except books.BooksNotFound as exc:
            return _json(404, {"ok": False, "error": "not_found", "detail": str(exc)})
        except books.BooksUnavailable as exc:
            return _json(503, {"ok": False, "error": "books_unavailable", "detail": str(exc)})
        except books.BooksError as exc:
            return _json(400, {"ok": False, "error": "books", "detail": str(exc)})
        except ValueError as exc:
            return _json(400, {"ok": False, "error": "invalid", "detail": str(exc)})
        return _json(200, _json_safe(out))

    routes = [
        Route("/health", books_health, methods=["GET"]),
        Route("/internal/books/reading-pack", internal_reading_pack, methods=["POST"]),
        Route("/internal/books/mcp-op", internal_mcp_op, methods=["POST"]),
        *books_http.routes(),
    ]
    mw = http_core.standard_middlewares(s)
    app = Starlette(routes=routes, lifespan=lifespan, middleware=mw)
    app.state.books_state = bst
    return app


def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = uvicorn.Config(
        create_books_app(s),
        host=s.host,
        port=s.port,
        log_config=None,
        access_log=False,
        proxy_headers=True,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
    )
    uvicorn.Server(cfg).run()


if __name__ == "__main__":
    main()
