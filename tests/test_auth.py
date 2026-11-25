"""登录：Cloudflare Access 的 JWT 要核对签名、AUD、签发方和邮箱；key 只认库里有效的；dev_owner 只认本机。"""

from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from hakoniwa.auth import AuthError, Authenticator, create_key

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeSigning:
    key = KEY.public_key()


def token(**claims):
    base = {"aud": ["aud-test"], "iss": "https://team.cloudflareaccess.com", "email": "owner@example.com", "exp": int(time.time()) + 300}
    return jwt.encode(base | claims, claims.pop("_key", KEY), algorithm="RS256")


def auth_with(settings, pool=None):
    a = Authenticator(pool, settings)
    a._jwks.get_signing_key_from_jwt = lambda t: FakeSigning()  # 不去网上拿公钥
    return a


@pytest.mark.asyncio
async def test_access_jwt_is_checked_for_signature_audience_issuer_and_owner(settings):
    a = auth_with(settings)
    who = await a.principal({"cf-access-jwt-assertion": token()}, "127.0.0.1")
    assert who.kind == "owner" and who.can("sealed")
    for bad in (token(aud=["other"]), token(iss="https://evil.cloudflareaccess.com"), token(email="someone@example.com"),
                token(exp=int(time.time()) - 10), jwt.encode({"aud": ["aud-test"], "iss": "https://team.cloudflareaccess.com", "email": "owner@example.com",
                                                             "exp": int(time.time()) + 300}, OTHER, algorithm="RS256")):
        with pytest.raises(AuthError):
            await a.principal({"cf-access-jwt-assertion": bad}, "127.0.0.1")
    # 明文邮箱头可以伪造，不认
    with pytest.raises(AuthError):
        await a.principal({"cf-access-authenticated-user-email": "owner@example.com"}, "127.0.0.1")


@pytest.mark.asyncio
async def test_dev_owner_only_from_localhost(settings):
    a = auth_with(settings.model_copy(update={"dev_owner": True}))
    assert (await a.principal({}, "127.0.0.1")).kind == "owner"
    with pytest.raises(AuthError):
        await a.principal({}, "10.0.0.8")


@pytest.mark.asyncio(loop_scope="session")
async def test_keys_carry_their_scopes_and_can_be_revoked(pool, clean, settings):
    async with pool.acquire() as c:
        k = await create_key(c, "butler", ["read", "write"])
        with pytest.raises(ValueError):
            await create_key(c, "bad", ["admin"])
    a = auth_with(settings, pool)
    who = await a.principal({"authorization": f"Bearer {k}"}, "203.0.113.10")
    assert who.kind == "key" and who.can("write") and not who.can("sealed")
    async with pool.acquire() as c:
        await c.execute("UPDATE api_keys SET revoked_at=now() WHERE name='butler'")
    with pytest.raises(AuthError):
        await a.principal({"authorization": f"Bearer {k}"}, "203.0.113.10")
