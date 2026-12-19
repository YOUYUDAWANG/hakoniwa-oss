"""MCP 的 OAuth（2026-11-14，给 Gemini 自定义连接器）：发现、动态注册、本人授权、换令牌、刷新轮换、吊销、MCP 认令牌。"""

from __future__ import annotations

import base64
import secrets
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from hakoniwa import server
from hakoniwa.auth import create_key
from hakoniwa.oauth import pkce_challenge
from hakoniwa.passkeys import Passkeys

REDIRECT = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-123-app_example_org"
ORIGIN = "https://alife.example.org"
MCP_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


async def _owner_session(pool, settings) -> str:
    async with pool.acquire() as c:
        pid = await c.fetchval("INSERT INTO passkeys(credential_id, public_key, name) VALUES ($1, $2, 'mac') RETURNING id",
                               secrets.token_bytes(16), b"pk")
        return await Passkeys(pool, settings)._new_session(c, pid, "test")


def _app(settings, redirect_hosts: str = "oauth-redirect.googleusercontent.com"):
    return server.build_app(settings.model_copy(update={"origin": ORIGIN, "allowed_hosts": "testserver,alife.example.org",
                                                        "oauth_redirect_hosts": redirect_hosts}))


def _register(tc, **extra):
    r = tc.post("/oauth/register", json={"client_name": "Gemini", "redirect_uris": [REDIRECT], **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _authorize(tc, client_id, session, key_id, verifier, state="st1"):
    params = {"client_id": client_id, "redirect_uri": REDIRECT, "response_type": "code", "state": state,
              "code_challenge": pkce_challenge(verifier), "code_challenge_method": "S256", "resource": f"{ORIGIN}/mcp"}
    page = tc.get("/oauth/authorize", params=params, cookies={"hk_session": session})
    assert page.status_code == 200 and "连接箱庭" in page.text, page.text
    # 浏览器使用 no-referrer 时会把表单 Origin 序列化成 null，TestClient 不会代算。
    assert page.headers["referrer-policy"] == "strict-origin"
    r = tc.post("/oauth/authorize", data={**params, "key_id": str(key_id), "decision": "allow"},
                headers={"origin": ORIGIN}, cookies={"hk_session": session}, follow_redirects=False)
    assert r.status_code == 303, r.text
    loc = urlparse(r.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == REDIRECT
    q = parse_qs(loc.query)
    assert q["state"] == [state] and q["iss"] == [ORIGIN]
    return q["code"][0], page.text


@pytest.mark.asyncio(loop_scope="session")
async def test_gemini_oauth_end_to_end(pool, clean, settings):
    async with pool.acquire() as c:
        await create_key(c, "butler", ["read", "write", "sealed"])
        await create_key(c, "gemini", ["read", "write"])
        gemini_id = await c.fetchval("SELECT id FROM api_keys WHERE name='gemini'")
    session = await _owner_session(pool, settings)
    with TestClient(_app(settings), base_url="https://alife.example.org") as tc:
        # 发现：MCP 的 401 指向资源元数据，元数据指向授权服务
        r = tc.post("/mcp", json=MCP_INIT, headers=MCP_HEADERS)
        assert r.status_code == 401
        assert f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource"' in r.headers["www-authenticate"]
        meta = tc.get("/.well-known/oauth-protected-resource").json()
        assert meta["resource"] == f"{ORIGIN}/mcp" and meta["authorization_servers"] == [ORIGIN]
        assert tc.get("/.well-known/oauth-protected-resource/mcp").json() == meta
        asm = tc.get("/.well-known/oauth-authorization-server").json()
        assert asm["registration_endpoint"] == f"{ORIGIN}/oauth/register" and asm["code_challenge_methods_supported"] == ["S256"]

        client = _register(tc)
        assert client["token_endpoint_auth_method"] == "none" and "client_secret" not in client

        # 没登录：不给授权表单，只提示先登录
        params = {"client_id": client["client_id"], "redirect_uri": REDIRECT, "response_type": "code",
                  "code_challenge": pkce_challenge("v" * 50), "code_challenge_method": "S256"}
        r = tc.get("/oauth/authorize", params=params)
        assert "先登录箱庭" in r.text and "key_id" not in r.text

        verifier = secrets.token_urlsafe(48)
        code, page = _authorize(tc, client["client_id"], session, gemini_id, verifier)
        assert f'value="{gemini_id}" required checked' in page   # 客户端名里有 gemini，默认选中同名 key
        assert "封存（人、健康、日记、钱）" in page                   # 列出每把 key 的作用域

        # PKCE 不对换不到；授权码只能用一次
        bad = tc.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client["client_id"],
                                            "redirect_uri": REDIRECT, "code_verifier": "x" * 50})
        assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
        code, _ = _authorize(tc, client["client_id"], session, gemini_id, verifier)
        tok = tc.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client["client_id"],
                                            "redirect_uri": REDIRECT, "code_verifier": verifier})
        assert tok.status_code == 200, tok.text
        t = tok.json()
        assert t["access_token"].startswith("hka_") and t["refresh_token"].startswith("hkr_") and t["token_type"] == "Bearer"
        again = tc.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client["client_id"],
                                              "redirect_uri": REDIRECT, "code_verifier": verifier})
        assert again.json()["error"] == "invalid_grant"

        # MCP 认令牌，身份就是挂靠的 gemini key
        auth = {**MCP_HEADERS, "authorization": f"Bearer {t['access_token']}"}
        r = tc.post("/mcp", json=MCP_INIT, headers=auth)
        assert r.status_code == 200, r.text
        assert tc.get("/api/me", headers={"authorization": f"Bearer {t['access_token']}"}).json()["name"] == "gemini"

        # 刷新：轮换，旧 access 作废；宽限期内重放旧 refresh 只报错不株连
        r2 = tc.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": client["client_id"]})
        assert r2.status_code == 200, r2.text
        t2 = r2.json()
        assert t2["refresh_token"] != t["refresh_token"]
        assert tc.post("/mcp", json=MCP_INIT, headers=auth).status_code == 401
        assert tc.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                                             "client_id": client["client_id"]}).json()["error"] == "invalid_grant"
        auth2 = {**MCP_HEADERS, "authorization": f"Bearer {t2['access_token']}"}
        assert tc.post("/mcp", json=MCP_INIT, headers=auth2).status_code == 200

        # 吊销 key：令牌立刻失效，401 告诉客户端令牌不对
        async with pool.acquire() as c:
            await c.execute("UPDATE api_keys SET revoked_at=now() WHERE id=$1", gemini_id)
        r = tc.post("/mcp", json=MCP_INIT, headers=auth2)
        assert r.status_code == 401 and 'error="invalid_token"' in r.headers["www-authenticate"]
        assert tc.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": t2["refresh_token"],
                                             "client_id": client["client_id"]}).json()["error"] == "invalid_grant"


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_guards(pool, clean, settings):
    async with pool.acquire() as c:
        await create_key(c, "gemini", ["read"])
        key_id = await c.fetchval("SELECT id FROM api_keys WHERE name='gemini'")
    session = await _owner_session(pool, settings)
    with TestClient(_app(settings), base_url="https://alife.example.org") as tc:
        # 回调只放行允许的 https 域名
        assert tc.post("/oauth/register", json={"redirect_uris": ["https://evil.example/cb"]}).json()["error"] == "invalid_redirect_uri"
        assert tc.post("/oauth/register", json={"redirect_uris": ["http://oauth-redirect.googleusercontent.com/r/x"]}).status_code == 400
        client = _register(tc)
        params = {"client_id": client["client_id"], "redirect_uri": REDIRECT, "response_type": "code", "state": "s",
                  "code_challenge": pkce_challenge("v" * 50), "code_challenge_method": "S256"}
        # 回调地址和注册时不一致：不重定向
        r = tc.get("/oauth/authorize", params={**params, "redirect_uri": "https://oauth-redirect.googleusercontent.com/r/other"},
                   cookies={"hk_session": session})
        assert r.status_code == 400 and "回调地址" in r.text
        # 空、缺失及跨站来源都不能换取授权码。
        for headers in ({}, {"origin": "null"}):
            denied = tc.post("/oauth/authorize", data={**params, "key_id": str(key_id), "decision": "allow"},
                             headers=headers, cookies={"hk_session": session}, follow_redirects=False)
            assert denied.status_code == 403 and "location" not in denied.headers
        r = tc.post("/oauth/authorize", data={**params, "key_id": str(key_id), "decision": "allow"},
                    headers={"origin": "https://evil.example"}, cookies={"hk_session": session}, follow_redirects=False)
        assert r.status_code == 403
        # 没登录的 POST：不发授权码
        r = tc.post("/oauth/authorize", data={**params, "key_id": str(key_id), "decision": "allow"},
                    headers={"origin": ORIGIN}, follow_redirects=False)
        assert r.status_code == 200 and "先登录箱庭" in r.text
        # 拒绝：带 access_denied 回去
        r = tc.post("/oauth/authorize", data={**params, "decision": "deny"}, headers={"origin": ORIGIN},
                    cookies={"hk_session": session}, follow_redirects=False)
        assert r.status_code == 303 and parse_qs(urlparse(r.headers["location"]).query)["error"] == ["access_denied"]


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_confidential_client_basic_auth(pool, clean, settings):
    """客户端注册时要 client_secret_basic：发密钥，换令牌必须带对。"""
    async with pool.acquire() as c:
        await create_key(c, "gemini", ["read"])
        key_id = await c.fetchval("SELECT id FROM api_keys WHERE name='gemini'")
    session = await _owner_session(pool, settings)
    with TestClient(_app(settings), base_url="https://alife.example.org") as tc:
        client = _register(tc, token_endpoint_auth_method="client_secret_basic")
        assert client["token_endpoint_auth_method"] == "client_secret_basic" and client["client_secret"]
        verifier = secrets.token_urlsafe(48)
        code, _ = _authorize(tc, client["client_id"], session, key_id, verifier)
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": verifier}
        wrong = base64.b64encode(f"{client['client_id']}:nope".encode()).decode()
        assert tc.post("/oauth/token", data=form, headers={"authorization": f"Basic {wrong}"}).status_code == 401
        right = base64.b64encode(f"{client['client_id']}:{client['client_secret']}".encode()).decode()
        r = tc.post("/oauth/token", data=form, headers={"authorization": f"Basic {right}"})
        assert r.status_code == 200 and r.json()["access_token"].startswith("hka_"), r.text


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_off_by_default(pool, clean, settings):
    """2026-11-14 用户决定箱庭不接 Gemini：没配回调域名时谁也注册不了，授权流程走不通。"""
    assert settings.oauth_redirect_hosts == ""
    with TestClient(server.build_app(settings.model_copy(update={"origin": ORIGIN, "allowed_hosts": "testserver,alife.example.org"})),
                    base_url="https://alife.example.org") as tc:
        r = tc.post("/oauth/register", json={"client_name": "Gemini", "redirect_uris": [REDIRECT]})
        assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
