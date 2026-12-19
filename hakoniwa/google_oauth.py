"""Google OAuth 2.0 核心共享原语、凭据读取与回调分发注册表（Step 5.4/5.5）。

职责：
1. 集中持有 Google OAuth 客户端配置读写（`Client` / `load_client` / `save_client`）、
   令牌换取与刷新（`post_token` / `access_token`）、统一 HTTP 客户端工厂（`google_http` / `google_http_for_state`）
   及统一地址常量（`AUTH_URL` / `TOKEN_URL` / `REVOKE_URL` / `redirect_uri`）；
2. 提供极薄的 Google 账号/日历凭据读取接口（`primary_google_account` / `list_calendar_credentials` /
   `get_calendar_credential` / `list_google_account_emails`），使 `gcal` / `gdrive_ops` 零导入 `mail`；
3. 提供轻量级回调分发注册表（`register_callback_handler` / `match_callback_handler` / `dispatch_callback`），
   使共享 `/api/connect/gmail/callback` 入口的各 Google 业务域（`gmail` / `gdrive` / `gphotos`）平等注册、互不耦合；
4. 严守核心底层边界：零导入 `mail*`、`gphotos*`、`gallery*`、`http_core` 或 `server`。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import re
from typing import Any

import asyncpg
import httpx

from .config import Settings
from .seal import Sealer

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CALLBACK = "/api/connect/gmail/callback"

KEY_CLIENT_ID = "mail.google_client_id"
KEY_CLIENT_SECRET = "mail.google_client_secret"
KEY_PRIMARY_ACCOUNT = "mail.primary"
DEFAULT_USER_AGENT = "alife-mail"
DEFAULT_REAUTH_MESSAGE = (
    "Gmail 的授权失效了（改过 Google 密码、在 Google 账号里移除了「人生」，或者半年没用），到设置页重新连接一次"
)


class GoogleOAuthError(Exception):
    """Google OAuth 客户端配置或令牌交换异常（`mail.MailError` 向后兼容别名指向本类）。"""


class GoogleReauthError(GoogleOAuthError):
    """Google 说授权作废了：要用户重新连接（`mail.ReauthError` 向后兼容别名指向本类）。"""


@dataclass
class Client:
    client_id: str
    client_secret: str


GoogleOAuthIsOursFn = Callable[[asyncpg.Connection, str], Awaitable[bool]]
GoogleOAuthCallbackFn = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class GoogleOAuthCallbackHandler:
    provider: str
    is_ours_fn: GoogleOAuthIsOursFn
    handle_callback_fn: GoogleOAuthCallbackFn


_CALLBACK_HANDLERS: dict[str, GoogleOAuthCallbackHandler] = {}


def redirect_uri(settings: Settings) -> str:
    return settings.origin.rstrip("/") + CALLBACK


def google_http(
    transport: Any = None,
    *,
    timeout: float = 30.0,
    connect_timeout: float = 10.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> httpx.AsyncClient:
    """创建访问 Google API（Gmail / Calendar / Drive / Photos / OAuth）的统一短连接客户端。"""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=connect_timeout),
        transport=transport,
        headers={"User-Agent": user_agent},
    )


def google_http_for_state(
    state: Any,
    *,
    timeout: float = 30.0,
    connect_timeout: float = 10.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> httpx.AsyncClient:
    """按应用 state.google_transport 创建 Google API 客户端（兼容测试注入自定义 transport）。"""
    return google_http(
        transport=getattr(state, "google_transport", None),
        timeout=timeout,
        connect_timeout=connect_timeout,
        user_agent=user_agent,
    )


async def primary_google_account(conn: asyncpg.Connection) -> str:
    """读取用户设定的主 Google 账号邮箱（空字符串表示未显式指定）。"""
    return str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_PRIMARY_ACCOUNT) or "").strip()


async def list_calendar_credentials(
    conn: asyncpg.Connection,
    *,
    active_only: bool = False,
    primary_first: bool = False,
) -> list[dict[str, Any]]:
    """列出已连接的 Google 账号 OAuth 凭据（供 Google Calendar 双向同步与覆盖度查询，隔离 mail 模块）。"""
    where = "WHERE kind = 'gmail' AND NOT needs_reauth" if active_only else "WHERE kind = 'gmail'"
    if primary_first:
        primary = await primary_google_account(conn)
        rows = await conn.fetch(
            f"SELECT email, scope, needs_reauth, refresh_token FROM mail_accounts {where} ORDER BY (email = $1) DESC, email",
            primary,
        )
    else:
        rows = await conn.fetch(
            f"SELECT email, scope, needs_reauth, refresh_token FROM mail_accounts {where} ORDER BY email",
        )
    return [
        {
            "email": str(r["email"] or ""),
            "scope": str(r["scope"] or ""),
            "needs_reauth": bool(r["needs_reauth"]),
            "refresh_token": str(r["refresh_token"] or ""),
        }
        for r in rows
    ]


async def get_calendar_credential(
    conn: asyncpg.Connection,
    email: str,
    *,
    active_only: bool = True,
) -> dict[str, Any] | None:
    """按邮箱读取单个 Google 账号 OAuth 凭据。"""
    where = "WHERE email = $1 AND kind = 'gmail' AND NOT needs_reauth" if active_only else "WHERE email = $1 AND kind = 'gmail'"
    r = await conn.fetchrow(
        f"SELECT email, scope, needs_reauth, refresh_token FROM mail_accounts {where}",
        email,
    )
    if r is None:
        return None
    return {
        "email": str(r["email"] or ""),
        "scope": str(r["scope"] or ""),
        "needs_reauth": bool(r["needs_reauth"]),
        "refresh_token": str(r["refresh_token"] or ""),
    }


async def list_google_account_emails(conn: asyncpg.Connection) -> list[str]:
    """列出所有已连 Google 账号邮箱（供网盘多账号引导等模块参考）。"""
    rows = await conn.fetch("SELECT email FROM mail_accounts WHERE kind = 'gmail' ORDER BY email ASC")
    return [str(r["email"]) for r in rows]


async def load_client(conn: asyncpg.Connection, sealer: Sealer) -> Client | None:
    rows = {
        r["key"]: r["value"]
        for r in await conn.fetch(
            "SELECT key, value FROM settings WHERE key IN ($1, $2)",
            KEY_CLIENT_ID,
            KEY_CLIENT_SECRET,
        )
    }
    if not rows.get(KEY_CLIENT_ID) or not rows.get(KEY_CLIENT_SECRET):
        return None
    return Client(rows[KEY_CLIENT_ID], sealer.open(rows[KEY_CLIENT_SECRET]))


async def save_client(
    conn: asyncpg.Connection,
    sealer: Sealer,
    client_id: str,
    client_secret: str,
    who: str,
) -> None:
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not re.match(r"^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$", client_id):
        raise GoogleOAuthError("客户端 ID 应该长这样：一串数字-一串字母.apps.googleusercontent.com")
    for key, val in (
        (KEY_CLIENT_ID, client_id),
        (KEY_CLIENT_SECRET, sealer.seal(client_secret) if client_secret else ""),
    ):
        if not val:
            continue  # 密钥空着表示不改
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
            key,
            val,
            who,
        )


async def post_token(
    http: httpx.AsyncClient,
    data: dict[str, str],
    *,
    reauth_message: str = DEFAULT_REAUTH_MESSAGE,
) -> dict[str, Any]:
    try:
        r = await http.post(TOKEN_URL, data=data)
    except httpx.HTTPError as exc:
        raise GoogleOAuthError(f"连不上 Google：{type(exc).__name__}") from exc
    j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code >= 400:
        if j.get("error") == "invalid_grant" and data.get("grant_type") == "refresh_token":
            raise GoogleReauthError(reauth_message)
        raise GoogleOAuthError(f"Google 拒绝了：{j.get('error_description') or j.get('error') or r.status_code}")
    return j


_post_token = post_token


async def access_token(
    http: httpx.AsyncClient,
    client: Client,
    refresh: str,
    *,
    reauth_message: str = DEFAULT_REAUTH_MESSAGE,
) -> str:
    tok = await post_token(
        http,
        {
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        },
        reauth_message=reauth_message,
    )
    return tok["access_token"]


def register_callback_handler(
    provider: str,
    *,
    is_ours_fn: GoogleOAuthIsOursFn,
    handle_callback_fn: GoogleOAuthCallbackFn,
) -> None:
    key = (provider or "").strip().lower()
    if not key:
        raise ValueError("Google OAuth 回调 provider 不能为空")
    _CALLBACK_HANDLERS[key] = GoogleOAuthCallbackHandler(
        provider=key,
        is_ours_fn=is_ours_fn,
        handle_callback_fn=handle_callback_fn,
    )


def unregister_callback_handler(provider: str) -> None:
    _CALLBACK_HANDLERS.pop((provider or "").strip().lower(), None)


def get_callback_handler(provider: str) -> GoogleOAuthCallbackHandler | None:
    return _CALLBACK_HANDLERS.get((provider or "").strip().lower())


def iter_callback_handlers() -> tuple[GoogleOAuthCallbackHandler, ...]:
    return tuple(_CALLBACK_HANDLERS.values())


async def match_callback_handler(
    conn: asyncpg.Connection,
    state_token: str,
) -> GoogleOAuthCallbackHandler | None:
    """按 oauth_states.state 匹配已注册的 Google OAuth 域回调处理器；未命中返回 None。"""
    tok = str(state_token or "").strip()
    if not tok:
        return None
    for handler in tuple(_CALLBACK_HANDLERS.values()):
        if await handler.is_ours_fn(conn, tok):
            return handler
    return None


async def dispatch_callback(
    conn: asyncpg.Connection,
    *,
    state_token: str,
    query_params: Any,
    who: Any,
    state: Any,
    google_http: Any,
    audit_fn: Any,
) -> Any | None:
    """便捷封装：在给定连接上匹配回调处理器并立即执行；未命中返回 None。"""
    handler = await match_callback_handler(conn, state_token)
    if handler is None:
        return None
    return await handler.handle_callback_fn(
        query_params,
        who,
        state=state,
        google_http=google_http,
        audit_fn=audit_fn,
    )
