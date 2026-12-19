"""只读旁观会话（2026-11-13，设计约定「开只读登录」）。

起因：虹夏想打开线上的整页对话看看用户嫌它哪里不方便，停在通行密钥登录页，看不到画面就没法自己找问题。
做法：给她一个能打开真实页面的旁观 cookie（hk_view），看到的和本人一样，但一个字都改不了，也不留「本人看过了」这类痕迹：

1. 带 hk_view 的请求，除了 GET / HEAD / OPTIONS 一律在入口挡掉（换 cookie 的那一个接口除外）。
2. 这些请求里从连接池拿到的数据库连接都先 SET default_transaction_read_only = on：
   GET 里顺手写库的代码（记「看过了」、注册播放端、记提议展示……）会被数据库拒掉，不会污染她的反馈包和用户的状态。
   连接还回池子时 asyncpg 会 RESET ALL，不影响别的请求。
3. 令牌只存 SHA-256，有过期时间，可以吊销；登录链接把令牌放在 # 后面，不进服务器和 CDN 的日志。
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import secrets
from datetime import timedelta
from http.cookies import SimpleCookie
from typing import Any

import asyncpg

COOKIE = "hk_view"
EXCHANGE_PATH = "/api/auth/view"
READ_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("hakoniwa_viewer_read_only", default=False)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def writes_allowed() -> bool:
    """读接口里顺手写库的地方（标记过期、记「看过了」之类）先问一句：旁观请求里跳过写，照常返回内容。"""
    return not READ_ONLY.get()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create(conn: asyncpg.Connection, name: str, days: int = 30) -> str:
    token = secrets.token_urlsafe(32)
    await conn.execute("INSERT INTO viewer_sessions(name, token_hash, expires_at) VALUES ($1, $2, now() + $3::interval)",
                       name, _hash(token), timedelta(days=max(1, min(int(days), 365))))
    return token


async def revoke(conn: asyncpg.Connection, name: str) -> int:
    res = await conn.execute("UPDATE viewer_sessions SET revoked_at = now() WHERE name = $1 AND revoked_at IS NULL", name)
    return int(res.split()[-1])


async def lookup(conn: asyncpg.Connection, token: str | None) -> dict[str, Any] | None:
    """只读查询：旁观请求里的连接是只读的，这里不能写 last_seen 之类。"""
    if not token:
        return None
    row = await conn.fetchrow("SELECT name, expires_at FROM viewer_sessions WHERE token_hash = $1 AND revoked_at IS NULL AND expires_at > now()",
                              _hash(token))
    return dict(row) if row else None


async def on_acquire(conn: asyncpg.Connection) -> None:
    """连接池每次借出连接时调：旁观请求拿到的连接设成只读。"""
    if READ_ONLY.get():
        await conn.execute("SET default_transaction_read_only = on")


def _cookies(scope: dict[str, Any]) -> dict[str, str]:
    raw = b"; ".join(v for k, v in scope.get("headers") or [] if k == b"cookie").decode("latin-1")
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:  # noqa: BLE001 — 坏 cookie 当没有
        return {}
    return {k: m.value for k, m in jar.items()}


def is_viewer_request(scope: dict[str, Any]) -> bool:
    """快速路径判断：带 hk_view、又没带本人会话或 Bearer key 的请求。
    注意：最终只读权限裁决由 http_core.api() 依据已解析的 Principal.is_viewer 权威强制执行，
    这里仅作为早期快速拦截与非 api() 入口的只读前置。"""
    if scope.get("type") not in ("http", "websocket"):
        return False
    for k, v in scope.get("headers") or []:
        if k == b"authorization" and v.strip().lower().startswith(b"bearer "):
            return False
    c = _cookies(scope)
    return COOKIE in c and "hk_session" not in c


class ViewerGuard:
    """ASGI 中间件：旁观请求只许读，读的时候数据库连接也是只读的。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if not is_viewer_request(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        if scope["type"] == "http" and scope.get("method") not in SAFE_METHODS and scope.get("path") != EXCHANGE_PATH:
            body = json.dumps({"error": "read_only", "accepted": False, "detail": "这是只读旁观登录，不能改东西"}, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        tok = READ_ONLY.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            READ_ONLY.reset(tok)


LOGIN_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>箱庭 · 只读旁观</title><style>body{font:16px/1.6 system-ui,sans-serif;margin:20vh auto;max-width:28em;padding:0 16px;color:#333}</style></head>
<body><p id="m">正在用只读旁观登录……</p><script>
const t = location.hash.slice(1); history.replaceState(null, "", location.pathname);
if (!t) { document.getElementById("m").textContent = "链接里没有令牌。"; }
else fetch("/api/auth/view", {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify({token: t}), credentials: "same-origin"})
  .then(r => r.ok ? location.replace("/") : r.json().then(j => { document.getElementById("m").textContent = "没登上：" + (j.detail || r.status); }));
</script></body></html>"""
