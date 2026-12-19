"""通行密钥登录（WebAuthn）。只有一个主人：谁持有登记过的通行密钥谁就是本人。

- 登记：要么已经登录（给本机或新设备加一把），要么带一张没用过、没过期的邀请码。第一把只能用 OCI 上 `hakoniwa invite` 生成的码。
- 登录：浏览器出示任意一把已登记的通行密钥，核对签名、来源、RP ID 和计数器，发一个 30 天的会话。
- 会话令牌只在 HttpOnly 的 cookie 里，库里存 SHA-256；改数据的请求还要核对 Origin，挡跨站提交。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                      UserVerificationRequirement)

from .config import Settings

COOKIE = "hk_session"
INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 去掉容易看错的 0 O 1 I L
CHALLENGE_TTL = timedelta(minutes=5)
SESSION_TOUCH_INTERVAL = 60.0  # 同一会话 60 秒内只读校验，避免并发请求在 sessions 同一行上互相抢写锁
USER_ID = b"hakoniwa-owner"


class PasskeyError(Exception):
    pass


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch in INVITE_ALPHABET)


async def create_invite(conn: asyncpg.Connection, created_by: str, minutes: int = 15) -> str:
    raw = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))
    await conn.execute("INSERT INTO invites(code_hash, created_by, expires_at) VALUES ($1, $2, now() + make_interval(mins => $3))",
                       _hash(raw), created_by, minutes)
    return f"{raw[:4]}-{raw[4:]}"


class Limiter:
    """邀请码和登录的尝试按来源限次，防猜码。单进程内存够用。"""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self.hits: dict[str, list[float]] = {}

    def check(self, key: str) -> None:
        now = time.monotonic()
        recent = [t for t in self.hits.get(key, []) if now - t < self.window]
        if len(recent) >= self.limit:
            raise PasskeyError("试得太多了，十分钟后再来")
        recent.append(now)
        self.hits[key] = recent


class Passkeys:
    def __init__(self, pool: asyncpg.Pool, settings: Settings):
        self.pool = pool
        self.s = settings
        self.limiter = Limiter(10, 600)
        self._seen_at: dict[str, float] = {}

    # ---------- 会话 ----------
    async def session_owner(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        th = _hash(token)
        now_m = time.monotonic()
        need_touch = (now_m - self._seen_at.get(th, -1e9)) >= SESSION_TOUCH_INTERVAL
        async with self.pool.acquire() as conn:
            if need_touch:
                row = await conn.fetchrow(
                    """UPDATE sessions s
                       SET last_seen = now(),
                           expires_at = GREATEST(s.expires_at, now() + make_interval(days => $2))
                       FROM passkeys p
                       WHERE s.token_hash = $1 AND s.expires_at > now() AND p.id = s.passkey_id
                       RETURNING p.id, p.name""", th, self.s.session_days)
            else:
                row = await conn.fetchrow(
                    """SELECT p.id, p.name FROM sessions s JOIN passkeys p ON p.id = s.passkey_id
                       WHERE s.token_hash = $1 AND s.expires_at > now()""", th)
        if row is None:
            self._seen_at.pop(th, None)
            return None
        if need_touch:
            self._seen_at[th] = now_m
            if len(self._seen_at) > 256:
                self._seen_at = {k: v for k, v in self._seen_at.items() if now_m - v < SESSION_TOUCH_INTERVAL * 2}
        return dict(row)

    async def _new_session(self, conn: asyncpg.Connection, passkey_id: int, user_agent: str) -> str:
        token = secrets.token_urlsafe(32)
        await conn.execute("DELETE FROM sessions WHERE expires_at < now()")
        await conn.execute("INSERT INTO sessions(token_hash, passkey_id, expires_at, user_agent) VALUES ($1, $2, now() + make_interval(days => $3), $4)",
                           _hash(token), passkey_id, self.s.session_days, user_agent[:200])
        return token

    async def logout(self, token: str | None) -> None:
        if token:
            th = _hash(token)
            self._seen_at.pop(th, None)
            async with self.pool.acquire() as conn:
                await conn.execute("DELETE FROM sessions WHERE token_hash=$1", th)

    # ---------- 登记 ----------
    async def register_options(self, *, logged_in: bool, invite: str | None, source: str) -> dict[str, Any]:
        async with self.pool.acquire() as conn:
            invite_id = None
            if not logged_in:
                self.limiter.check(f"invite:{source}")
                code = normalize_code(invite or "")
                invite_id = await conn.fetchval("SELECT id FROM invites WHERE code_hash=$1 AND used_at IS NULL AND expires_at > now()", _hash(code)) if code else None
                if invite_id is None:
                    raise PasskeyError("邀请码不对或已过期。在服务器上运行 hakoniwa invite，或者在已登录的设备上「添加设备」拿一个新的")
            existing = [r["credential_id"] for r in await conn.fetch("SELECT credential_id FROM passkeys")]
            opts = generate_registration_options(
                rp_id=self.s.rp_id, rp_name="箱庭 · Hakoniwa", user_id=USER_ID, user_name="owner", user_display_name="箱庭（Hakoniwa）的主人",
                authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                                       user_verification=UserVerificationRequirement.REQUIRED),
                exclude_credentials=[PublicKeyCredentialDescriptor(id=bytes(c)) for c in existing],
            )
            cid = secrets.token_urlsafe(16)
            await conn.execute("DELETE FROM auth_challenges WHERE expires_at < now()")
            await conn.execute("INSERT INTO auth_challenges(id, challenge, kind, invite_id, expires_at) VALUES ($1, $2, 'register', $3, $4)",
                               cid, opts.challenge, invite_id, datetime.now(timezone.utc) + CHALLENGE_TTL)
        return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}

    async def register_verify(self, *, challenge_id: str, credential: dict[str, Any], name: str, user_agent: str) -> str:
        name = (name or "").strip()[:40] or "未命名设备"
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                ch = await conn.fetchrow("DELETE FROM auth_challenges WHERE id=$1 AND kind='register' AND expires_at > now() RETURNING challenge, invite_id", challenge_id)
                if ch is None:
                    raise PasskeyError("登记超时了，重新来一次")
                if ch["invite_id"] is not None:
                    used = await conn.fetchval("UPDATE invites SET used_at=now() WHERE id=$1 AND used_at IS NULL AND expires_at > now() RETURNING id", ch["invite_id"])
                    if used is None:
                        raise PasskeyError("这张邀请码刚被用掉或过期了")
                try:
                    v = verify_registration_response(credential=credential, expected_challenge=bytes(ch["challenge"]),
                                                     expected_rp_id=self.s.rp_id, expected_origin=self.s.origin,
                                                     require_user_verification=True)
                except Exception as exc:  # noqa: BLE001 — 库的各种校验错误都按登记失败处理
                    raise PasskeyError(f"通行密钥没通过校验：{exc}") from exc
                pid = await conn.fetchval("INSERT INTO passkeys(credential_id, public_key, sign_count, name) VALUES ($1, $2, $3, $4) RETURNING id",
                                          v.credential_id, v.credential_public_key, v.sign_count, name)
                return await self._new_session(conn, pid, user_agent)

    # ---------- 登录 ----------
    async def login_options(self, source: str) -> dict[str, Any]:
        self.limiter.check(f"login:{source}")
        opts = generate_authentication_options(rp_id=self.s.rp_id, user_verification=UserVerificationRequirement.REQUIRED)
        cid = secrets.token_urlsafe(16)
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM auth_challenges WHERE expires_at < now()")
            await conn.execute("INSERT INTO auth_challenges(id, challenge, kind, expires_at) VALUES ($1, $2, 'login', $3)",
                               cid, opts.challenge, datetime.now(timezone.utc) + CHALLENGE_TTL)
        return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}

    async def login_verify(self, *, challenge_id: str, credential: dict[str, Any], user_agent: str) -> str:
        try:
            raw_id = base64url_to_bytes(str(credential.get("rawId") or credential.get("id") or ""))
        except Exception as exc:  # noqa: BLE001
            raise PasskeyError("通行密钥的编号不对") from exc
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                ch = await conn.fetchrow("DELETE FROM auth_challenges WHERE id=$1 AND kind='login' AND expires_at > now() RETURNING challenge", challenge_id)
                if ch is None:
                    raise PasskeyError("登录超时了，重新来一次")
                pk = await conn.fetchrow("SELECT id, public_key, sign_count FROM passkeys WHERE credential_id=$1", raw_id)
                if pk is None:
                    raise PasskeyError("这把通行密钥没在「箱庭」登记过")
                try:
                    v = verify_authentication_response(credential=credential, expected_challenge=bytes(ch["challenge"]), expected_rp_id=self.s.rp_id,
                                                       expected_origin=self.s.origin, credential_public_key=bytes(pk["public_key"]),
                                                       credential_current_sign_count=pk["sign_count"], require_user_verification=True)
                except Exception as exc:  # noqa: BLE001
                    raise PasskeyError(f"通行密钥没通过校验：{exc}") from exc
                await conn.execute("UPDATE passkeys SET sign_count=$2, last_used_at=now() WHERE id=$1", pk["id"], v.new_sign_count)
                return await self._new_session(conn, pk["id"], user_agent)

    # ---------- 管理 ----------
    async def list(self, current_token: str | None = None) -> list[dict[str, Any]]:
        """设备列表。同名的好几把（两把「Mac · Chrome」）分不清该删哪个（2026-11-15 体验审查）：
        标出正在用的这台（this_device），和换域名之前登记、已经用不了的（stale）。"""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT p.id, p.name, p.created_at, p.last_used_at, count(s.token_hash) FILTER (WHERE s.expires_at > now()) AS sessions
                   FROM passkeys p LEFT JOIN sessions s ON s.passkey_id = p.id GROUP BY p.id ORDER BY p.id""")
            mine = await conn.fetchval("SELECT passkey_id FROM sessions WHERE token_hash=$1 AND expires_at > now()", _hash(current_token)) if current_token else None
        since = datetime.fromisoformat(self.s.rp_since) if self.s.rp_since else None
        return [{"id": r["id"], "name": r["name"], "created_at": r["created_at"].isoformat(),
                 "last_used_at": r["last_used_at"].isoformat() if r["last_used_at"] else None, "sessions": r["sessions"],
                 "this_device": r["id"] == mine, "stale": bool(since and r["created_at"] < since)} for r in rows]

    async def remove(self, passkey_id: int) -> bool:
        async with self.pool.acquire() as conn:
            if await conn.fetchval("SELECT count(*) FROM passkeys") <= 1:
                raise PasskeyError("这是最后一把通行密钥，删了就进不来了。先给另一台设备登记一把")
            return await conn.execute("DELETE FROM passkeys WHERE id=$1", passkey_id) == "DELETE 1"
