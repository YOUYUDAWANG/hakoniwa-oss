"""通行密钥登录：邀请码一次性、会话 cookie、跨站提交被挡、最后一把删不掉、退出。
签名校验交给 py_webauthn，这里替换成桩，只测「人生」自己的流程和规矩。"""

from __future__ import annotations

from types import SimpleNamespace

import asyncpg
import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, passkeys, server
from hakoniwa.passkeys import create_invite

from fakes import FakeNenrin

ORIGIN = "http://testserver"
CRED = {"id": "Y3JlZC0x", "rawId": "Y3JlZC0x", "type": "public-key", "response": {}}  # base64url("cred-1")


@pytest.fixture
def app(settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(passkeys, "verify_registration_response",
                        lambda **kw: SimpleNamespace(credential_id=b"cred-1", credential_public_key=b"pk", sign_count=0))
    monkeypatch.setattr(passkeys, "verify_authentication_response", lambda **kw: SimpleNamespace(new_sign_count=7))
    return server.build_app(settings.model_copy(update={"origin": ORIGIN, "rp_id": "testserver"}))


async def invite(settings) -> str:
    conn = await asyncpg.connect(settings.dsn)
    try:
        return await create_invite(conn, "test")
    finally:
        await conn.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_register_needs_a_one_time_invite_then_login_works(pool, clean, settings, app):
    async with pool.acquire() as c:
        await c.execute("TRUNCATE passkeys, invites, auth_challenges, sessions RESTART IDENTITY CASCADE")
    code = await invite(settings)
    h = {"Origin": ORIGIN}
    with TestClient(app) as tc:
        assert tc.get("/api/auth/state").json() == {"logged_in": False, "device": None, "has_passkeys": False, "oidc_enabled": False}
        assert tc.post("/api/auth/register/options", json={}, headers=h).status_code == 400  # 没邀请码
        assert tc.post("/api/auth/register/options", json={"invite": "AAAA-BBBB"}, headers=h).status_code == 400
        assert tc.post("/api/auth/register/options", json={"invite": code}).status_code == 403  # 没有 Origin：跨站
        opts = tc.post("/api/auth/register/options", json={"invite": code.lower().replace("-", " ")}, headers=h)  # 大小写、分隔符随意
        assert opts.status_code == 200, opts.text
        assert opts.json()["options"]["rp"]["id"] == "testserver"
        r = tc.post("/api/auth/register/verify", json={"challenge_id": opts.json()["challenge_id"], "credential": CRED, "name": "Mac · Chrome"}, headers=h)
        assert r.status_code == 200, r.text
        assert "hk_session" in r.cookies or tc.cookies.get("hk_session")
        st = tc.get("/api/auth/state").json()
        assert st["logged_in"] and st["device"] == "Mac · Chrome"
        assert tc.get("/api/today").status_code == 200  # cookie 当本人
        # cookie 登录的改数据请求要同源
        assert tc.post("/api/auth/invite", json={}).status_code == 403
        new = tc.post("/api/auth/invite", json={}, headers=h)
        assert new.status_code == 200 and len(new.json()["code"]) == 9
        assert tc.post("/api/auth/passkeys/1/delete", json={}, headers=h).status_code == 409  # 最后一把删不掉
        assert tc.post("/api/auth/logout", json={}, headers=h).status_code == 200
        tc.cookies.clear()
        assert tc.get("/api/today").status_code == 401
        assert tc.post("/api/auth/register/options", json={"invite": code}, headers=h).status_code == 400  # 邀请码用过一次就失效
        # 换一个浏览器登录
        lo = tc.post("/api/auth/login/options", json={}, headers=h).json()
        assert tc.post("/api/auth/login/verify", json={"challenge_id": lo["challenge_id"], "credential": {"id": "bm9wZQ", "rawId": "bm9wZQ"}}, headers=h).status_code == 400
        lo = tc.post("/api/auth/login/options", json={}, headers=h).json()
        ok = tc.post("/api/auth/login/verify", json={"challenge_id": lo["challenge_id"], "credential": CRED}, headers=h)
        assert ok.status_code == 200, ok.text
        assert tc.get("/api/auth/state").json()["logged_in"]
        # 挑战只能用一次
        assert tc.post("/api/auth/login/verify", json={"challenge_id": lo["challenge_id"], "credential": CRED}, headers=h).status_code == 400
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT sign_count FROM passkeys WHERE credential_id=$1", b"cred-1") == 7
        assert await c.fetchval("SELECT count(*) FROM invites WHERE used_at IS NOT NULL") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_logged_in_device_can_register_another_without_invite(pool, clean, settings, app):
    async with pool.acquire() as c:
        await c.execute("TRUNCATE passkeys, invites, auth_challenges, sessions RESTART IDENTITY CASCADE")
    code = await invite(settings)
    h = {"Origin": ORIGIN}
    with TestClient(app) as tc:
        o = tc.post("/api/auth/register/options", json={"invite": code}, headers=h).json()
        tc.post("/api/auth/register/verify", json={"challenge_id": o["challenge_id"], "credential": CRED, "name": "Mac"}, headers=h)
        o2 = tc.post("/api/auth/register/options", json={}, headers=h)
        assert o2.status_code == 200 and o2.json()["options"]["excludeCredentials"]  # 已登录不用码，且排除已有的那把


@pytest.mark.asyncio(loop_scope="session")
async def test_device_list_marks_this_device_and_ones_bound_to_the_old_domain(pool, clean, settings):
    """回归（2026-11-15 体验审查）：设置里两条一模一样的「Mac · Chrome」，一条是换域名前登记的、已经用不了，分不清该删哪个。"""
    store = passkeys.Passkeys(pool, settings.model_copy(update={"rp_since": "2026-11-06T15:05:00+00:00"}))
    async with pool.acquire() as c:
        old = await c.fetchval("INSERT INTO passkeys(credential_id, public_key, name, created_at) VALUES ('\\x01', '\\x01', 'Mac · Chrome', '2026-11-05T20:03:00+00:00') RETURNING id")
        new = await c.fetchval("INSERT INTO passkeys(credential_id, public_key, name, created_at) VALUES ('\\x02', '\\x02', 'Mac · Chrome', '2026-11-07T00:39:00+00:00') RETURNING id")
        token = await store._new_session(c, new, "test")
    rows = {r["id"]: r for r in await store.list(token)}
    assert rows[old]["stale"] and not rows[old]["this_device"]
    assert rows[new]["this_device"] and not rows[new]["stale"]
    assert not any(r["this_device"] for r in await store.list(None))


@pytest.mark.asyncio(loop_scope="session")
async def test_session_owner_throttles_last_seen_writes_and_clears_on_logout(pool, clean, settings):
    """回归（2026-11-28）：60 秒内重复校验走只读 SELECT，不在 sessions 同一行上反复抢写锁；logout 后立刻失效。"""
    store = passkeys.Passkeys(pool, settings)
    async with pool.acquire() as c:
        await c.execute("TRUNCATE passkeys, invites, auth_challenges, sessions RESTART IDENTITY CASCADE")
        pid = await c.fetchval("INSERT INTO passkeys(credential_id, public_key, name) VALUES ('\\x09', '\\x09', 'Mac') RETURNING id")
        token = await store._new_session(c, pid, "test")
        await c.execute("UPDATE sessions SET last_seen = now() - interval '10 minutes', expires_at = now() + interval '5 days' WHERE token_hash = $1", passkeys._hash(token))
        exp_before = await c.fetchval("SELECT expires_at FROM sessions WHERE token_hash = $1", passkeys._hash(token))
    first = await store.session_owner(token)
    assert first and first["name"] == "Mac"
    async with pool.acquire() as c:
        row1 = await c.fetchrow("SELECT last_seen, expires_at FROM sessions WHERE token_hash = $1", passkeys._hash(token))
        t1, exp_after = row1["last_seen"], row1["expires_at"]
    assert exp_after > exp_before, "活跃会话触碰后应自动滑窗顺延过期时间，避免 30 天强踢重登"
    second = await store.session_owner(token)
    assert second and second["name"] == "Mac"
    async with pool.acquire() as c:
        t2 = await c.fetchval("SELECT last_seen FROM sessions WHERE token_hash = $1", passkeys._hash(token))
    assert t2 == t1, "节流窗口内不应再次 UPDATE sessions.last_seen"
    await store.logout(token)
    assert await store.session_owner(token) is None
