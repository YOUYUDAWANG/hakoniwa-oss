"""MCP 的 OAuth 2.1（授权码 + PKCE）：给只认标准 OAuth、不能配 Bearer 头的客户端用。

2026-11-14 为 Gemini 网页和手机的自定义连接器加的（设计约定「我想要在云端上 我的手机里面也可以用」）。

- 发现：/.well-known/oauth-protected-resource、/.well-known/oauth-authorization-server；/mcp 的 401 带 WWW-Authenticate 指过来。
- 注册：动态注册（RFC 7591）。回调只放行 settings.oauth_redirect_hosts 里的 https 域名。默认是公开客户端（只靠 PKCE），
  客户端要求 client_secret_basic / client_secret_post 时也发一个密钥，库里只存哈希。
- 授权：本人在同一个浏览器里用通行密钥登录（hk_session）后，在授权页选这次连接挂在哪把 key 名下。只读旁观（hk_view）不能授权。
- 令牌：hka_ access（默认 1 小时）、hkr_ refresh（默认 30 天，每次刷新轮换，旧的被重放整族作废）。库里只存 SHA-256。
  身份、作用域、审计名都是挂靠的那把 key；吊销 key，令牌立刻失效（auth.Authenticator._from_oauth）。
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from .auth import OAUTH_ACCESS_PREFIX, Principal, hash_key

MUSE_CALLBACK = "https://agent.meta.ai/api/hatch/oauth/callback"
CHATGPT_CALLBACK = re.compile(r"https://chatgpt\.com/(?:connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]+)")
REFRESH_PREFIX = "hkr_"
SCOPES_SUPPORTED = ["hakoniwa", "offline_access"]
AUTH_METHODS = ("none", "client_secret_basic", "client_secret_post")
MAX_CLIENTS = 100
MAX_REDIRECTS = 5
CODE_TTL = timedelta(minutes=5)
ROTATE_GRACE = timedelta(seconds=60)   # 客户端重试刷新时不算令牌被盗用
SESSION_COOKIE = "hk_session"
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
SCOPE_LABELS = {"private_ai": "私人助手（含日记、财务、聊天、邮件、精确位置只读及 AI 互相留言）", "read": "读", "write": "写", "sealed": "封存（人、健康、日记、钱）", "mail": "邮件", "nijika": "虹夏"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "local")


class _Limiter:
    """每个来源每分钟最多这么多次（注册、授权提交、换令牌）。"""

    def __init__(self, per_minute: int):
        self.limit = per_minute
        self.hits: dict[str, list[float]] = {}

    def ok(self, key: str) -> bool:
        now = time.monotonic()
        recent = [t for t in self.hits.get(key, []) if now - t < 60]
        if len(recent) >= self.limit:
            self.hits[key] = recent
            return False
        recent.append(now)
        self.hits[key] = recent
        if len(self.hits) > 1000:   # 别让来源表无限长
            self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < 60}
        return True


def _error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": description}, status_code=status, headers=NO_STORE)


_PAGE_CSS = """
:root{--paper:#F6F4F0;--ink:#1C1B19;--sub:#6F6A62;--line:#E4E0D8;--err:#B3261E;--on-ink:#F6F4F0}
@media (prefers-color-scheme:dark){:root{--paper:#121110;--ink:#EDEAE4;--sub:#9A948A;--line:#2A2825;--err:#F2B8B5;--on-ink:#121110}}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans",system-ui,sans-serif}
main{max-width:30rem;margin:0 auto;padding:12vh 16px 48px}
h1{font-size:22px;font-weight:650;letter-spacing:-.3px;margin:0 0 6px}
p{margin:0 0 14px}.sub{color:var(--sub)}.err{color:var(--err)}
code{font:13px ui-monospace,SFMono-Regular,Menlo,monospace}
a{color:var(--ink)}
.label{font-size:13px;color:var(--sub);margin:22px 0 4px}
.row{display:flex;align-items:center;gap:12px;padding:12px 2px;border-bottom:1px solid var(--line);cursor:pointer}
.row:first-child{border-top:1px solid var(--line)}
.row input{margin:0;accent-color:var(--ink)}
.row .name{font-weight:600}.row .scopes{margin-left:auto;color:var(--sub);font-size:13px;text-align:right}
.actions{display:flex;gap:10px;margin-top:24px}
button{font:inherit;border-radius:999px;padding:10px 22px;cursor:pointer;border:1px solid var(--line);background:transparent;color:var(--ink)}
button.primary{background:var(--ink);color:var(--on-ink);border-color:var(--ink);font-weight:600}
"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (f'<!doctype html><html lang="zh"><head><meta charset="utf-8">'
           f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>'
           f'<style>{_PAGE_CSS}</style></head><body><main>{body}</main></body></html>')
    headers = {
        **NO_STORE,
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        # 不写 form-action：Chrome 会拿它拦提交后跳回客户端回调的那一跳
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    }
    return HTMLResponse(doc, status_code=status, headers=headers)


class OAuthServer:
    def __init__(self, state: Any, audit: Callable[..., Awaitable[None]]):
        self.st = state
        self._audit = audit
        self.limiter = _Limiter(20)

    @property
    def s(self) -> Any:
        return self.st.settings

    @property
    def issuer(self) -> str:
        return self.s.origin.rstrip("/")

    @property
    def resource(self) -> str:
        return f"{self.issuer}/mcp"

    @property
    def pool(self) -> Any:
        return self.st.pool

    # ---- 发现 ----

    async def protected_resource(self, request: Request) -> Response:
        return JSONResponse({
            "resource": self.resource,
            "resource_name": "箱庭",
            "authorization_servers": [self.issuer],
            "scopes_supported": SCOPES_SUPPORTED,
            "bearer_methods_supported": ["header"],
        })

    async def authorization_server(self, request: Request) -> Response:
        return JSONResponse({
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/oauth/authorize",
            "token_endpoint": f"{self.issuer}/oauth/token",
            "registration_endpoint": f"{self.issuer}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "scopes_supported": SCOPES_SUPPORTED,
        })

    # ---- 动态注册 ----

    @staticmethod
    def _key_allowed(key: Any, uri: str) -> bool:
        # 不能靠客户端自报的名字选择身份。未知产品的回调在核实前不接入。
        if urlparse(uri).hostname == "agent.meta.ai":
            return uri == MUSE_CALLBACK and key["name"] == "muse" and key["scopes"] == ["private_ai"]
        if urlparse(uri).hostname == "example.com":
            return key["name"] == "chatgpt" and key["scopes"] == ["private_ai"] and bool(
                CHATGPT_CALLBACK.fullmatch(uri)
            )
        return "private_ai" not in key["scopes"]

    def _redirect_allowed(self, uri: str) -> bool:
        hosts = {h.strip().lower() for h in self.s.oauth_redirect_hosts.split(",") if h.strip()}
        p = urlparse(uri)
        if p.hostname == "agent.meta.ai" and uri != MUSE_CALLBACK:
            return False
        if p.hostname == "example.com" and not CHATGPT_CALLBACK.fullmatch(uri):
            return False
        return p.scheme == "https" and (p.hostname or "").lower() in hosts and not p.fragment

    async def register(self, request: Request) -> Response:
        if not self.limiter.ok(_ip(request)):
            return _error("temporarily_unavailable", "请求过多", 429)
        try:
            body = await request.json()
            uris = body["redirect_uris"]
            assert isinstance(uris, list) and 0 < len(uris) <= MAX_REDIRECTS and all(isinstance(u, str) for u in uris)
        except Exception:  # noqa: BLE001
            return _error("invalid_client_metadata", "需要 redirect_uris 数组")
        if not all(self._redirect_allowed(u) for u in uris):
            return _error("invalid_redirect_uri", "回调地址不在允许列表内")
        method = str(body.get("token_endpoint_auth_method") or "none")
        if method not in AUTH_METHODS:
            method = "none"
        name = str(body.get("client_name") or "")[:100]
        secret = secrets.token_urlsafe(32) if method != "none" else None
        client_id = "hkc_" + secrets.token_urlsafe(16)
        async with self.pool.acquire() as conn:
            # 注册了但一天没走完授权的不占名额，否则匿名注册能把上限占满
            await conn.execute(
                """DELETE FROM oauth_clients o WHERE o.created_at < now() - interval '1 day'
                     AND NOT EXISTS (SELECT 1 FROM oauth_tokens t WHERE t.oauth_client_id = o.client_id)
                     AND NOT EXISTS (SELECT 1 FROM oauth_auth_codes c WHERE c.oauth_client_id = o.client_id)"""
            )
            if await conn.fetchval("SELECT count(*) FROM oauth_clients") >= MAX_CLIENTS:
                return _error("temporarily_unavailable", "已注册的客户端太多", 503)
            await conn.execute(
                "INSERT INTO oauth_clients(client_id, client_name, redirect_uris, auth_method, secret_hash) VALUES ($1, $2, $3, $4, $5)",
                client_id, name, uris, method, hash_key(secret) if secret else None,
            )
        await self._audit(None, "oauth_register", {"client": client_id, "name": name, "auth_method": method,
                                                    "redirect_hosts": sorted({urlparse(u).hostname or "" for u in uris})}, {"ok": True})
        out: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": int(time.time()),
            "client_name": name,
            "redirect_uris": uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": method,
        }
        if secret:
            out.update(client_secret=secret, client_secret_expires_at=0)
        return JSONResponse(out, status_code=201, headers=NO_STORE)

    # ---- 授权 ----

    async def _check_authorize(self, p: dict[str, str]) -> tuple[Any, str | None]:
        """返回 (注册记录, 错误)。回调地址验证通过之前绝不重定向。"""
        row = await self.pool.fetchrow("SELECT * FROM oauth_clients WHERE client_id=$1", p.get("client_id", ""))
        if row is None:
            return None, "未知的 client_id"
        if p.get("redirect_uri") not in row["redirect_uris"] or not self._redirect_allowed(p["redirect_uri"]):
            return None, "回调地址和注册时不一致"
        if p.get("response_type") != "code":
            return None, "只支持 response_type=code"
        if p.get("code_challenge_method") != "S256" or not 43 <= len(p.get("code_challenge", "")) <= 128:
            return None, "需要 S256 的 PKCE"
        if p.get("resource") and p["resource"].rstrip("/") not in (self.resource, self.issuer):
            return None, "resource 不属于本服务"
        return row, None

    async def _owner(self, request: Request) -> dict[str, Any] | None:
        token = request.cookies.get(SESSION_COOKIE)
        return await self.st.passkeys.session_owner(token) if token else None

    def _back(self, p: dict[str, str], query: dict[str, str]) -> RedirectResponse:
        if "state" in p:
            query["state"] = p["state"]
        query["iss"] = self.issuer
        sep = "&" if "?" in p["redirect_uri"] else "?"
        return RedirectResponse(f"{p['redirect_uri']}{sep}{urlencode(query)}", status_code=303, headers=NO_STORE)

    async def _form(self, row: Any, p: dict[str, str], error: str = "") -> HTMLResponse:
        keep = ("client_id", "redirect_uri", "response_type", "code_challenge", "code_challenge_method", "state", "resource", "scope")
        hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(p[k], quote=True)}">' for k in keep if k in p)
        keys = await self.pool.fetch("SELECT id, name, scopes FROM api_keys WHERE revoked_at IS NULL ORDER BY name")
        client_name = row["client_name"] or "未命名应用"
        keys = [k for k in keys if self._key_allowed(k, p["redirect_uri"])]
        hits = [k for k in keys if "private_ai" not in k["scopes"] and k["name"] in client_name.lower()]
        pick = hits[0]["id"] if len(hits) == 1 else None
        rows = "".join(
            f'<label class="row"><input type="radio" name="key_id" value="{k["id"]}" required{" checked" if k["id"] == pick else ""}>'
            f'<span class="name">{html.escape(k["name"])}</span>'
            f'<span class="scopes">{html.escape("、".join(SCOPE_LABELS.get(s, s) for s in k["scopes"]))}</span></label>'
            for k in keys
        ) or '<p class="err">还没有可用的 key，先在箱庭里建一把。</p>'
        host = html.escape(urlparse(p["redirect_uri"]).hostname or "")
        err = f'<p class="err">{html.escape(error)}</p>' if error else ""
        page = _page("连接箱庭", f"""<h1>连接箱庭</h1>
<p class="sub"><b>{html.escape(client_name)}</b> 想通过 MCP 使用你的箱庭，允许后回到 <code>{host}</code>。不是你发起的就点拒绝。</p>
{err}<form method="post" action="/oauth/authorize">{hidden}
<p class="label">用哪把 key 的权限</p><div>{rows}</div>
<p class="sub" style="margin-top:10px;font-size:13px">这次连接能做什么、留下的记录、怎么断开，都跟着这把 key。在箱庭里吊销它，连接立刻失效。</p>
<div class="actions"><button class="primary" name="decision" value="allow">允许</button>
<button name="decision" value="deny" formnovalidate>拒绝</button></div></form>""", 400 if error else 200)
        # no-referrer 会让浏览器用 Origin: null 提交同源 POST。
        # 只传站点来源，不传包含 state 和 PKCE 参数的授权页路径、查询串。
        page.headers["Referrer-Policy"] = "strict-origin"
        return page

    async def authorize(self, request: Request) -> Response:
        if request.method == "GET":
            p = dict(request.query_params)
        else:
            p = {k: v[0] for k, v in parse_qs((await request.body()).decode(), keep_blank_values=True).items()}
        row, err = await self._check_authorize(p)
        if err:
            return _page("无法授权", f'<h1>无法授权</h1><p class="err">{html.escape(err)}</p>', 400)
        owner = await self._owner(request)
        if owner is None:
            return _page("先登录箱庭", f"""<h1>先登录箱庭</h1>
<p>授权要在这个浏览器里用通行密钥登录箱庭。</p>
<p><a href="{html.escape(self.issuer)}/" target="_blank" rel="noopener">打开箱庭登录</a>，登录后回到这里刷新本页。</p>""")
        if request.method == "GET":
            return await self._form(row, p)
        # 下面是本人点了按钮：cookie 是 SameSite=Lax，别的站点的 POST 本来就带不上它；Origin 再核对一次
        if request.headers.get("origin") != self.s.origin:
            return _page("无法授权", '<h1>无法授权</h1><p class="err">跨站提交，不处理</p>', 403)
        if not self.limiter.ok(_ip(request)):
            return await self._form(row, p, "试得太多了，一分钟后再来")
        who = Principal("owner", f"passkey:{owner['name']}", frozenset())
        if p.get("decision") != "allow":
            await self._audit(who, "oauth_authorize", {"client": row["client_id"]}, {"decision": "deny"})
            return self._back(p, {"error": "access_denied"})
        try:
            key_id = int(p.get("key_id", ""))
        except ValueError:
            return await self._form(row, p, "选一把 key")
        key = await self.pool.fetchrow("SELECT id, name, scopes FROM api_keys WHERE id=$1 AND revoked_at IS NULL", key_id)
        if key is None or not self._key_allowed(key, p["redirect_uri"]):
            return await self._form(row, p, "这把 key 不存在或已吊销")
        code = secrets.token_urlsafe(32)
        await self.pool.execute(
            """INSERT INTO oauth_auth_codes(code_hash, oauth_client_id, key_id, redirect_uri, code_challenge, approved_by, expires_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            hash_key(code), row["client_id"], key["id"], p["redirect_uri"], p["code_challenge"], who.name, _now() + CODE_TTL,
        )
        await self._audit(who, "oauth_authorize", {"client": row["client_id"], "client_name": row["client_name"], "key": key["name"]},
                          {"decision": "allow"})
        return self._back(p, {"code": code})

    # ---- 令牌 ----

    async def _params(self, request: Request) -> dict[str, str]:
        raw = (await request.body()).decode()
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                data = json.loads(raw or "{}")
            except ValueError:
                return {}
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    @staticmethod
    def _basic(request: Request) -> tuple[str, str] | None:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("basic "):
            return None
        try:
            cid, _, secret = base64.b64decode(auth[6:].strip()).decode().partition(":")
        except ValueError:
            return None
        return unquote(cid), unquote(secret)   # RFC 6749 §2.3.1：两边先做过 form 编码

    async def _client(self, conn: Any, request: Request, p: dict[str, str]) -> tuple[Any, Response | None]:
        basic = self._basic(request)
        cid, secret = basic if basic else (p.get("client_id", ""), p.get("client_secret", ""))
        row = await conn.fetchrow("SELECT * FROM oauth_clients WHERE client_id=$1", cid)
        if row is None:
            return None, _error("invalid_client", "未知的 client_id", 401)
        if row["secret_hash"] and not secrets.compare_digest(hash_key(secret or ""), row["secret_hash"]):
            return None, _error("invalid_client", "client_secret 不对", 401)
        return row, None

    async def _issue(self, conn: Any, oauth_client: str, key_id: int, family: str) -> dict[str, Any]:
        access = OAUTH_ACCESS_PREFIX + secrets.token_urlsafe(32)
        refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
        now = _now()
        await conn.executemany(
            """INSERT INTO oauth_tokens(token_hash, kind, family, oauth_client_id, key_id, expires_at)
               VALUES ($1, $2, $3, $4, $5, $6)""",
            [
                (hash_key(access), "access", family, oauth_client, key_id, now + timedelta(seconds=self.s.oauth_access_ttl_seconds)),
                (hash_key(refresh), "refresh", family, oauth_client, key_id, now + timedelta(days=self.s.oauth_refresh_ttl_days)),
            ],
        )
        await conn.execute("DELETE FROM oauth_tokens WHERE expires_at < now() - interval '7 days'")
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": self.s.oauth_access_ttl_seconds,
            "refresh_token": refresh,
            "scope": " ".join(SCOPES_SUPPORTED),
        }

    async def _grant_code(self, conn: Any, client: Any, p: dict[str, str]) -> Response:
        async with conn.transaction():
            row = await conn.fetchrow(
                """UPDATE oauth_auth_codes SET used_at=now()
                   WHERE code_hash=$1 AND used_at IS NULL AND expires_at > now() RETURNING *""",
                hash_key(p.get("code", "")),
            )
            if row is None:
                return _error("invalid_grant", "授权码无效或已使用")
            if client["client_id"] != row["oauth_client_id"] or p.get("redirect_uri") != row["redirect_uri"]:
                return _error("invalid_grant", "client_id 或回调地址不一致")
            if not secrets.compare_digest(pkce_challenge(p.get("code_verifier", "")), row["code_challenge"]):
                return _error("invalid_grant", "PKCE 校验失败")
            if await conn.fetchval("SELECT revoked_at IS NULL FROM api_keys WHERE id=$1", row["key_id"]) is not True:
                return _error("invalid_grant", "挂靠的 key 已吊销")
            tokens = await self._issue(conn, row["oauth_client_id"], row["key_id"], secrets.token_urlsafe(16))
        return JSONResponse(tokens, headers=NO_STORE)

    async def _grant_refresh(self, conn: Any, client: Any, p: dict[str, str]) -> Response:
        async with conn.transaction():
            row = await conn.fetchrow(
                """SELECT t.*, k.revoked_at AS key_revoked FROM oauth_tokens t JOIN api_keys k ON k.id = t.key_id
                   WHERE t.token_hash=$1 AND t.kind='refresh' FOR UPDATE OF t""",
                hash_key(p.get("refresh_token", "")),
            )
            if row is None or row["expires_at"] <= _now() or row["revoked_at"] or row["key_revoked"]:
                return _error("invalid_grant", "刷新令牌无效")
            if client["client_id"] != row["oauth_client_id"]:
                return _error("invalid_grant", "client_id 不一致")
            if row["rotated_at"] is None:
                await conn.execute("UPDATE oauth_tokens SET rotated_at=now() WHERE token_hash=$1", row["token_hash"])
                await conn.execute("UPDATE oauth_tokens SET revoked_at=now() WHERE family=$1 AND kind='access' AND revoked_at IS NULL",
                                   row["family"])
                tokens = await self._issue(conn, row["oauth_client_id"], row["key_id"], row["family"])
                return JSONResponse(tokens, headers=NO_STORE)
            if _now() - row["rotated_at"] <= ROTATE_GRACE:
                return _error("invalid_grant", "刷新令牌已使用")
            # 旧令牌过了宽限期还被拿来用：当作泄露，整族作废。事务要提交，所以错误在事务外返回。
            await conn.execute("UPDATE oauth_tokens SET revoked_at=now() WHERE family=$1", row["family"])
        return _error("invalid_grant", "刷新令牌已被重放，请重新授权")

    async def token(self, request: Request) -> Response:
        if not self.limiter.ok(_ip(request)):
            return _error("temporarily_unavailable", "请求过多", 429)
        p = await self._params(request)
        async with self.pool.acquire() as conn:
            client, err = await self._client(conn, request, p)
            if err:
                return err
            if p.get("grant_type") == "authorization_code":
                return await self._grant_code(conn, client, p)
            if p.get("grant_type") == "refresh_token":
                return await self._grant_refresh(conn, client, p)
        return _error("unsupported_grant_type", "只支持 authorization_code 和 refresh_token")

    def routes(self) -> list[Route]:
        return [
            Route("/.well-known/oauth-protected-resource", self.protected_resource),
            Route("/.well-known/oauth-protected-resource/mcp", self.protected_resource),
            Route("/.well-known/oauth-authorization-server", self.authorization_server),
            Route("/.well-known/oauth-authorization-server/mcp", self.authorization_server),
            Route("/oauth/register", self.register, methods=["POST"]),
            Route("/oauth/authorize", self.authorize, methods=["GET", "POST"]),
            Route("/oauth/token", self.token, methods=["POST"]),
        ]
