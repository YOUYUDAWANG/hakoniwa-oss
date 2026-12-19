"""通用 OIDC 单点登录（Pocket ID 等）：PKCE、state 防 CSRF、白名单本人校验、会话签发与失效。"""

from __future__ import annotations

import hashlib
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import SecretStr

from hakoniwa.auth import AuthError, Authenticator
from hakoniwa.config import Settings
from hakoniwa.oidc import OIDCAuth, OIDCError, SESSION_COOKIE, STATE_COOKIE, _b64u_encode


def _oidc_settings(**overrides) -> Settings:
    base = {
        "origin": "https://hakoniwa.example.com",
        "oidc_issuer": "https://service.example.com",
        "oidc_client_id": "cid-test",
        "oidc_client_secret": SecretStr("secret-test-value"),
        "oidc_allowed_subs": "sub-owner-1",
        "owner_emails": "owner@example.com",
    }
    base.update(overrides)
    return Settings(**base)


def _mock_idp(userinfo: dict, *, token_status: int = 200) -> httpx.AsyncClient:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "authorization_endpoint": "https://service.example.com/authorize",
                "token_endpoint": "https://service.example.com/api/oidc/token",
                "userinfo_endpoint": "https://service.example.com/api/oidc/userinfo",
            })
        if request.url.path == "/api/oidc/token":
            captured["token_form"] = parse_qs(request.content.decode())
            if token_status != 200:
                return httpx.Response(token_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "tok-abc"})
        if request.url.path == "/api/oidc/userinfo":
            assert request.headers.get("authorization") == "Bearer tok-abc"
            return httpx.Response(200, json=userinfo)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client.captured = captured  # type: ignore[attr-defined]
    return client


@pytest.mark.asyncio
async def test_oidc_full_pkce_flow_and_authenticator_principal():
    s = _oidc_settings()
    oidc = OIDCAuth(s)
    async with _mock_idp({"sub": "sub-owner-1", "name": "Minato", "email": "other@example.com"}) as http:
        auth_url, state_cookie = await oidc.build_authorize_url(client=http)
        parsed = urlparse(auth_url)
        qs = parse_qs(parsed.query)
        assert parsed.netloc == "service.example.com"
        assert qs["client_id"] == ["cid-test"]
        assert qs["redirect_uri"] == ["https://hakoniwa.example.com/api/auth/oidc/callback"]
        assert qs["code_challenge_method"] == ["S256"]

        owner = await oidc.exchange_code(
            code="code-123",
            returned_state=qs["state"][0],
            state_cookie=state_cookie,
            client=http,
        )
        assert owner["sub"] == "sub-owner-1"
        assert owner["name"] == "Minato"

        verifier = http.captured["token_form"]["code_verifier"][0]
        expected_challenge = _b64u_encode(hashlib.sha256(verifier.encode("ascii")).digest())
        assert expected_challenge == qs["code_challenge"][0]

    session_tok = oidc.issue_session(owner)
    authenticator = Authenticator(None, s, passkeys=None, oidc=oidc)
    who = await authenticator.principal({}, "127.0.0.1", {SESSION_COOKIE: session_tok})
    assert who.kind == "owner"
    assert who.via == "cookie"
    assert who.name == "oidc:Minato"
    assert who.can("sealed")


@pytest.mark.asyncio
async def test_oidc_rejects_bad_state_stranger_and_tampered_cookie():
    s = _oidc_settings()
    oidc = OIDCAuth(s)
    async with _mock_idp({"sub": "sub-stranger", "name": "Other", "email": "owner@example.com"}) as http:
        auth_url, state_cookie = await oidc.build_authorize_url(client=http)
        state_val = parse_qs(urlparse(auth_url).query)["state"][0]

        with pytest.raises(OIDCError, match="校验失败"):
            await oidc.exchange_code(code="c", returned_state="wrong-state", state_cookie=state_cookie, client=http)

        # oidc_allowed_subs 优先于邮箱：非白名单 sub 必须拒绝
        with pytest.raises(OIDCError, match="不是「箱庭」的主人"):
            await oidc.exchange_code(code="c", returned_state=state_val, state_cookie=state_cookie, client=http)

    # 篡改后的 session cookie 必须拒绝
    valid_tok = oidc.issue_session({"sub": "sub-owner-1", "name": "Minato", "email": "a@b.c"})
    tampered = valid_tok[:-4] + "XXXX"
    authenticator = Authenticator(None, s, passkeys=None, oidc=oidc)
    with pytest.raises(AuthError):
        await authenticator.principal({}, "127.0.0.1", {SESSION_COOKIE: tampered})

    # 轮换 client_secret 后旧 session 立即失效
    rotated = OIDCAuth(_oidc_settings(oidc_client_secret=SecretStr("new-secret")))
    assert rotated.session_owner(valid_tok) is None


def test_oidc_fail_closed_when_no_allowlist_and_email_fallback():
    # 未配 allowed_subs 与 owner_emails 时必须 fail closed
    empty = OIDCAuth(_oidc_settings(oidc_allowed_subs="", owner_emails=""))
    assert empty.is_owner_allowed({"sub": "anyone", "email": "a@example.com", "email_verified": True}) is False

    # 未配 allowed_subs 时按 owner_emails 兜底，且拒绝未验证邮箱
    by_email = OIDCAuth(_oidc_settings(oidc_allowed_subs="", owner_emails="owner@example.com"))
    assert by_email.is_owner_allowed({"sub": "any", "email": "OWNER@example.com", "email_verified": True}) is True
    assert by_email.is_owner_allowed({"sub": "any", "email": "owner@example.com", "email_verified": False}) is False
    assert by_email.is_owner_allowed({"sub": "any", "email": "stranger@example.com", "email_verified": True}) is False

    # 过期 token 必须拒绝
    oidc = OIDCAuth(_oidc_settings())
    expired = oidc.sign_token({"typ": "session", "sub": "sub-owner-1", "name": "M", "exp": int(time.time()) - 5})
    assert oidc.session_owner(expired) is None
    assert STATE_COOKIE == "hk_oidc_state"


def test_oidc_native_asweb_handoff_and_single_use_exchange(monkeypatch):
    from unittest.mock import AsyncMock
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from hakoniwa import oidc as oidc_mod

    s = _oidc_settings()
    oidc = OIDCAuth(s)
    mock_http = _mock_idp({"sub": "sub-owner-1", "name": "Minato", "email": "owner@example.com"})
    orig_build = oidc.build_authorize_url
    orig_exchange = oidc.exchange_code
    monkeypatch.setattr(oidc, "build_authorize_url", lambda *, native_scheme="": orig_build(client=mock_http, native_scheme=native_scheme))
    monkeypatch.setattr(oidc, "exchange_code", lambda **kw: orig_exchange(**kw, client=mock_http))
    monkeypatch.setattr(oidc_mod.state, "settings", s, raising=False)
    monkeypatch.setattr(oidc_mod.state, "oidc", oidc, raising=False)
    monkeypatch.setattr(oidc_mod, "audit", AsyncMock())

    app = Starlette(routes=oidc_mod.routes())
    with TestClient(app, follow_redirects=False) as tc:
        # 1) 不在白名单的自定义协议必须直接拒掉
        bad = tc.get("/api/auth/oidc/login?native_scheme=javascript")
        assert bad.status_code == 400

        # 2) 合法原生协议 hkgallery：302 跳 IdP 并种入带 native_scheme 的 state cookie
        r_login = tc.get("/api/auth/oidc/login?native_scheme=hkgallery")
        assert r_login.status_code == 302
        state_val = parse_qs(urlparse(r_login.headers["location"]).query)["state"][0]
        state_cookie = r_login.cookies.get(STATE_COOKIE)
        assert state_cookie

        # 3) IdP 报错时重定向回原生回调协议并携带 oidc_error
        r_err = tc.get("/api/auth/oidc/callback?error=access_denied", cookies={STATE_COOKIE: state_cookie})
        assert r_err.status_code == 302
        assert r_err.headers["location"].startswith("hkgallery://auth/oidc?oidc_error=")

        # 4) 回调成功重定向回 hkgallery://auth/oidc?code=...，不把长效会话 Cookie 暴露在 URL
        r_cb = tc.get(f"/api/auth/oidc/callback?code=code-ok&state={state_val}", cookies={STATE_COOKIE: state_cookie})
        assert r_cb.status_code == 302
        loc = urlparse(r_cb.headers["location"])
        assert loc.scheme == "hkgallery" and loc.netloc == "auth" and loc.path == "/oidc"
        handoff_code = parse_qs(loc.query)["code"][0]
        assert handoff_code and SESSION_COOKIE not in r_cb.cookies

        # 5) 协议不匹配时拒换（且单次消耗后防重放）
        r_wrong_scheme = tc.post("/api/auth/oidc/native-exchange", json={"code": handoff_code, "scheme": "hkcinema"})
        assert r_wrong_scheme.status_code == 401

        # 6) 重新签发后用正确协议一次性换取 HttpOnly hk_oidc_session
        r_cb2 = tc.get(f"/api/auth/oidc/callback?code=code-ok2&state={state_val}", cookies={STATE_COOKIE: state_cookie})
        handoff_code2 = parse_qs(urlparse(r_cb2.headers["location"]).query)["code"][0]
        r_ex = tc.post("/api/auth/oidc/native-exchange", json={"code": handoff_code2, "scheme": "hkgallery"})
        assert r_ex.status_code == 200
        body = r_ex.json()
        assert body["ok"] is True and body["cookie_name"] == SESSION_COOKIE
        session_tok = r_ex.cookies.get(SESSION_COOKIE)
        assert session_tok and oidc.session_owner(session_tok)["sub"] == "sub-owner-1"

        # 7) 同一一次性换码重放必须 401
        r_replay = tc.post("/api/auth/oidc/native-exchange", json={"code": handoff_code2, "scheme": "hkgallery"})
        assert r_replay.status_code == 401
