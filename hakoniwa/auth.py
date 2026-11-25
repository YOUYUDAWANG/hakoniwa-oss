"""谁在访问。两种身份：

- 本人：网页用通行密钥登录后带 hk_session 会话 cookie（见 passkeys.py）；配了 Cloudflare Access 时也认它的 JWT
  （核对签名、AUD、签发方和邮箱，不认 Cf-Access-Authenticated-User-Email 这类可以伪造的明文头）。本人有全部作用域。
- 只读旁观：hk_view cookie（viewer.py），看到的和本人一样，入口只放行读请求、数据库连接只读。
- key：agent、外部代理、脚本用 hk_<名字>_<随机> 的 Bearer key，库里只存 SHA-256，作用域按 key 定。
- OAuth 令牌：只认 OAuth 的客户端（Gemini 自定义连接器）拿 hka_ 开头的 Bearer 令牌，挂在本人授权时选的那把 key 名下，
  身份和作用域就是那把 key（见 oauth.py）。

dev_owner 只给本机开发：生产上 cloudflared 也是从 127.0.0.1 连进来的，打开它就等于不设防。
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass, field
from typing import Any

import anyio
import asyncpg
import jwt

from .config import Settings

SCOPES = ("read", "write", "sealed", "mail", "nijika")   # mail：看用户的 Gmail、拟稿；nijika：助手 agent_host_15 常驻主脑受控作用域
OAUTH_ACCESS_PREFIX = "hka_"   # oauth.py 签的 access token；refresh 是 hkr_，只在令牌端点用


class AuthError(Exception):
    pass


class ScopeError(PermissionError):
    pass


@dataclass(frozen=True)
class Principal:
    kind: str                 # owner / key
    name: str
    scopes: frozenset[str] = field(default_factory=frozenset)
    via: str = "key"          # key / cookie / access / dev：cookie 登录的改数据请求要核对 Origin

    def can(self, scope: str) -> bool:
        return scope in self.scopes

    def can_any(self, *scopes: str) -> bool:
        if self.kind == "owner":
            return True
        return any(s in self.scopes for s in scopes)

    @property
    def actor(self) -> str:
        return f"{self.kind}:{self.name}"


def can_nijika(who: Principal) -> bool:
    """助手那组工具（上下文、书桌、画像、心事、派活……）会解密录音转写、地点足迹、健康睡眠、画像这些封存级内容，
    还能派活。2026-11-14 起要 nijika，或者 write 和 sealed 都有；以前是 nijika 或 write，只有 write 的 key 也能读到封存内容
    （；用户当天选「不接，修漏洞」）。"""
    return who.kind == "owner" or who.can("nijika") or (who.can("write") and who.can("sealed"))


NIJIKA_SCOPE_HINT = "需要 nijika 作用域，或 write 加 sealed"


# ---------- 资源闸门（docs/backend-standard.md 规范 5） ----------
# 每类资源要哪些作用域（全都要有）。HTTP 接口、MCP 工具、助手的工具三条入口都按这张表判，不各写一份。
# 本人（网页登录）自动全有。2026-11-15 以前同一份数据各入口要的不一样：/api/inventory 只要 read 就给密钥位置，
# MCP 的 hakoniwa_secrets 要 sealed；MCP 的 butler_ask 只要 sealed，HTTP 的 /api/butler/run 对 key 要 sealed 加 write。
# 每项要的作用域都得有；某一项写成一组（元组）时，有其中一个就行
RESOURCES: dict[str, tuple[str | tuple[str, ...], ...]] = {
    "secrets": ("sealed",),             # 密钥位置清单：哪台机器哪个文件、环境变量名（inventory 里 kind=secret 的条目）
    "mail": ("mail",),                  # 用户的信：信里抽出的待办、搜信、读信、拟稿
    "write": ("write",),                # 增删改记录
    "sealed_data": ("sealed",),         # 封存集合：人、健康、日记、财务、领域结论
    "butler_turn": ("sealed", "write"),  # 交给助手（管家）一轮：她会读封存内容，也会记东西、派活
    # 拟一封信放进发件箱（发送只有本人在网页上点）：要 mail，再加 write 或 nijika。
    # nijika 那半是 2026-11-16 用户点选「放开，只拟草稿」（年轮 ，计划阶段 4.1）：她的 key 没有 write，只为草稿开这一个口
    "mail_draft": ("mail", ("write", "nijika")),
    # 谷歌网盘多账号查看与受控跨账号复制转存（不删原件）：要 sealed，再加 write 或 nijika
    "gdrive": ("sealed", ("write", "nijika")),
}
RESOURCE_HINTS = {
    "secrets": "密钥位置要封存权限（sealed）",
    "mail": "邮件要 mail 权限",
    "write": "改记录要 write 权限",
    "sealed_data": "封存内容要 sealed 权限",
    "butler_turn": "交给助手一轮要 sealed 和 write 权限",
    "mail_draft": "拟信要 mail 权限，再加 write 或 nijika",
    "gdrive": "谷歌网盘操作要 sealed 权限，再加 write 或 nijika",
}


def allows(who: "Principal | frozenset[str] | set[str]", resource: str) -> bool:
    """这个调用方能不能碰这类资源。who 可以是 Principal，也可以是一组作用域（助手工具层的 rt.scopes）。"""
    need = RESOURCES[resource]   # 写错资源名直接 KeyError，不默默放行
    if isinstance(who, Principal):
        if who.kind == "owner":
            return True
        have: frozenset[str] | set[str] = who.scopes
    else:
        have = who
    return all((s in have) if isinstance(s, str) else any(x in have for x in s) for s in need)


def require(who: "Principal | frozenset[str] | set[str]", resource: str) -> None:
    """不能碰就抛 ScopeError（server.api 翻成 403），说明里写要什么权限。"""
    if not allows(who, resource):
        raise ScopeError(RESOURCE_HINTS[resource])


def has_any_scope(who: Principal, *scopes: str) -> bool:
    return who.can_any(*scopes)


def generate_key(name: str) -> str:
    return f"hk_{name}_{base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('=')}"


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def create_key(conn: asyncpg.Connection, name: str, scopes: list[str], note: str = "") -> str:
    bad = [s for s in scopes if s not in SCOPES]
    if bad:
        raise ValueError(f"未知作用域 {bad}，可用 {SCOPES}")
    key = generate_key(name)
    await conn.execute("INSERT INTO api_keys(name, key_hash, scopes, note) VALUES ($1, $2, $3, $4)", name, hash_key(key), scopes, note)
    return key


class Authenticator:
    def __init__(self, pool: asyncpg.Pool, settings: Settings, passkeys: Any = None):
        self.pool = pool
        self.passkeys = passkeys
        self.s = settings
        self.owners = {e.strip().lower() for e in settings.owner_emails.split(",") if e.strip()}
        self._jwks = jwt.PyJWKClient(f"https://{settings.access_team_domain}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600) \
            if settings.access_team_domain else None

    async def principal(self, headers: Any, client_host: str | None, cookies: dict[str, str] | None = None) -> Principal:
        auth = headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            return await self._from_key(auth[7:].strip())
        if self.passkeys is not None and cookies and cookies.get("hk_session"):
            owner = await self.passkeys.session_owner(cookies["hk_session"])
            if owner:
                return Principal("owner", f"passkey:{owner['name']}", frozenset(SCOPES), via="cookie")
        if cookies and cookies.get("hk_view"):
            from . import viewer
            async with self.pool.acquire() as conn:
                seat = await viewer.lookup(conn, cookies["hk_view"])
            if seat:
                # 看到的和本人一样；改不了东西由 viewer.ViewerGuard 和只读连接保证
                return Principal("owner", f"viewer:{seat['name']}", frozenset(SCOPES), via="viewer")
        token = headers.get("cf-access-jwt-assertion")
        if token:
            return await self._from_access(token)
        if self.s.dev_owner and client_host in ("127.0.0.1", "::1"):
            return Principal("owner", "dev", frozenset(SCOPES), via="dev")
        raise AuthError("没有登录：用通行密钥登录，agent 要带 key")

    async def _from_key(self, key: str) -> Principal:
        if key.startswith(OAUTH_ACCESS_PREFIX):
            return await self._from_oauth(key)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT name, scopes FROM api_keys WHERE key_hash=$1 AND revoked_at IS NULL", hash_key(key))
        if row is None:
            raise AuthError("key 无效或已吊销")
        return Principal("key", row["name"], frozenset(row["scopes"]))

    async def _from_oauth(self, token: str) -> Principal:
        """OAuth 令牌（oauth.py）冒用它挂靠的那把 key 的身份。不走缓存：吊销 key 或令牌要立刻生效。"""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT k.name, k.scopes FROM oauth_tokens t JOIN api_keys k ON k.id = t.key_id
                   WHERE t.token_hash=$1 AND t.kind='access' AND t.expires_at > now()
                     AND t.revoked_at IS NULL AND k.revoked_at IS NULL""",
                hash_key(token),
            )
        if row is None:
            raise AuthError("OAuth 令牌无效、过期或已吊销")
        return Principal("key", row["name"], frozenset(row["scopes"]), via="oauth")

    async def _from_access(self, token: str) -> Principal:
        if self._jwks is None or not self.s.access_aud:
            raise AuthError("没有配置 Cloudflare Access")
        try:
            signing = await anyio.to_thread.run_sync(self._jwks.get_signing_key_from_jwt, token)
            claims = jwt.decode(token, signing.key, algorithms=["RS256"], audience=self.s.access_aud,
                                issuer=f"https://{self.s.access_team_domain}")
        except (jwt.PyJWTError, OSError) as exc:
            raise AuthError(f"登录凭据不对：{type(exc).__name__}") from exc
        email = str(claims.get("email") or "").lower()
        if email not in self.owners:
            raise AuthError("这个账号不是「箱庭」的主人")
        return Principal("owner", email, frozenset(SCOPES), via="access")
