"""通用 OIDC 单点登录（对接 Pocket ID 等统一身份源，与原有网页通行密钥并存）。

- 登录：/api/auth/oidc/login 生成随机 state 与 PKCE S256 挑战，签入短时 HttpOnly cookie 后跳转至 IdP。
- 回调：/api/auth/oidc/callback 核对 state、用 code_verifier + client_secret 换取令牌并拉取 userinfo，
  只放行白名单中的本人（优先匹配 HAKONIWA_OIDC_ALLOWED_SUBS，其次 HAKONIWA_OWNER_EMAILS），
  随后签发 30 天 HMAC 签名 HttpOnly 会话 cookie（hk_oidc_session）。
- 退出：由 /api/auth/logout 统一清除 hk_oidc_session；吊销或轮换 client_secret / 白名单立即失效。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from .config import Settings
from .http_core import _body, _json, audit, state

SESSION_COOKIE = "hk_oidc_session"
STATE_COOKIE = "hk_oidc_state"
STATE_TTL_SECONDS = 600
DISCOVERY_TTL_SECONDS = 3600
NATIVE_CODE_TTL_SECONDS = 60
NATIVE_SCHEMES = frozenset({"hkgallery", "hkcinema", "hkbooks", "hkyinqi", "hkmail"})


class OIDCError(Exception):
    pass


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


class OIDCAuth:
    def __init__(self, settings: Settings):
        self.s = settings
        self._discovery: dict[str, Any] | None = None
        self._discovery_at: float = 0.0
        self._native_codes: dict[str, tuple[float, dict[str, Any], str]] = {}

    @property
    def enabled(self) -> bool:
        return self.s.oidc_enabled

    @property
    def issuer(self) -> str:
        return self.s.oidc_issuer.strip().rstrip("/")

    @property
    def redirect_uri(self) -> str:
        return f"{self.s.origin.rstrip('/')}/api/auth/oidc/callback"

    def _signing_key(self) -> bytes:
        secret = self.s.oidc_client_secret.get_secret_value().strip()
        if not secret:
            raise OIDCError("OIDC 未配置客户端密钥")
        return hashlib.sha256(f"hakoniwa-oidc-v1:{self.issuer}:{secret}".encode("utf-8")).digest()

    def sign_token(self, payload: dict[str, Any]) -> str:
        body = _b64u_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        sig = _b64u_encode(hmac.new(self._signing_key(), body.encode("ascii"), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def verify_token(self, token: str | None) -> dict[str, Any] | None:
        if not self.enabled or not token or "." not in token:
            return None
        body, sig = token.split(".", 1)
        try:
            expected = _b64u_encode(hmac.new(self._signing_key(), body.encode("ascii"), hashlib.sha256).digest())
        except OIDCError:
            return None
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            data = json.loads(_b64u_decode(body).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        exp = data.get("exp")
        if not isinstance(exp, (int, float)) or time.time() > float(exp):
            return None
        return data

    def is_owner_allowed(self, claims: dict[str, Any]) -> bool:
        allowed_subs = {x.strip() for x in self.s.oidc_allowed_subs.split(",") if x.strip()}
        if allowed_subs:
            return str(claims.get("sub") or "").strip() in allowed_subs
        owner_emails = {x.strip().lower() for x in self.s.owner_emails.split(",") if x.strip()}
        if owner_emails:
            email = str(claims.get("email") or "").strip().lower()
            if not email or email not in owner_emails:
                return False
            if claims.get("email_verified") is False:
                return False
            return True
        return False

    def session_owner(self, token: str | None) -> dict[str, Any] | None:
        data = self.verify_token(token)
        if not data or data.get("typ") != "session":
            return None
        if not self.is_owner_allowed(data):
            return None
        return {
            "sub": str(data.get("sub") or ""),
            "name": str(data.get("name") or data.get("email") or "Passkey"),
            "email": str(data.get("email") or ""),
        }

    def issue_session(self, owner: dict[str, Any]) -> str:
        return self.sign_token({
            "typ": "session",
            "sub": str(owner.get("sub") or ""),
            "name": str(owner.get("name") or owner.get("email") or "Passkey"),
            "email": str(owner.get("email") or ""),
            "exp": int(time.time()) + self.s.session_days * 86400,
        })

    async def discovery(self, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
        now_m = time.monotonic()
        if self._discovery is not None and (now_m - self._discovery_at) < DISCOVERY_TTL_SECONDS:
            return self._discovery
        url = f"{self.issuer}/.well-known/openid-configuration"
        if client is not None:
            resp = await client.get(url, timeout=10.0)
        else:
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.get(url)
        if resp.status_code != 200:
            raise OIDCError(f"无法获取 OIDC 配置（HTTP {resp.status_code}）")
        data = resp.json()
        if not isinstance(data, dict) or not data.get("authorization_endpoint") or not data.get("token_endpoint"):
            raise OIDCError("OIDC 发现文档缺少必要端点")
        self._discovery = data
        self._discovery_at = now_m
        return data

    def issue_native_code(self, owner: dict[str, Any], scheme: str) -> str:
        eff_scheme = scheme.strip().lower()
        if eff_scheme not in NATIVE_SCHEMES:
            raise OIDCError("不支持的原生回调协议")
        now = time.time()
        self._native_codes = {k: v for k, v in self._native_codes.items() if v[0] > now}
        if len(self._native_codes) >= 64:
            oldest = sorted(self._native_codes.items(), key=lambda kv: kv[1][0])[:16]
            for k, _ in oldest:
                self._native_codes.pop(k, None)
        code = secrets.token_urlsafe(32)
        self._native_codes[code] = (
            now + NATIVE_CODE_TTL_SECONDS,
            {
                "sub": str(owner.get("sub") or ""),
                "name": str(owner.get("name") or owner.get("email") or "Passkey"),
                "email": str(owner.get("email") or ""),
            },
            eff_scheme,
        )
        return code

    def consume_native_code(self, code: str | None, *, expected_scheme: str = "") -> dict[str, Any] | None:
        raw = str(code or "").strip()
        if not raw:
            return None
        entry = self._native_codes.pop(raw, None)
        if entry is None:
            return None
        exp, owner, scheme = entry
        if time.time() > exp:
            return None
        if expected_scheme and scheme != expected_scheme.strip().lower():
            return None
        if not self.is_owner_allowed(owner):
            return None
        return dict(owner)

    async def build_authorize_url(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        native_scheme: str = "",
    ) -> tuple[str, str]:
        if not self.enabled:
            raise OIDCError("未开启 OIDC 登录")
        eff_scheme = native_scheme.strip().lower()
        if eff_scheme and eff_scheme not in NATIVE_SCHEMES:
            raise OIDCError("不支持的原生回调协议")
        meta = await self.discovery(client)
        nonce_state = _b64u_encode(secrets.token_bytes(24))
        verifier = _b64u_encode(secrets.token_bytes(32))
        challenge = _b64u_encode(hashlib.sha256(verifier.encode("ascii")).digest())
        state_payload: dict[str, Any] = {
            "typ": "state",
            "state": nonce_state,
            "verifier": verifier,
            "exp": int(time.time()) + STATE_TTL_SECONDS,
        }
        if eff_scheme:
            state_payload["native_scheme"] = eff_scheme
        state_cookie = self.sign_token(state_payload)
        params = urlencode({
            "client_id": self.s.oidc_client_id.strip(),
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "openid profile email",
            "state": nonce_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        sep = "&" if "?" in meta["authorization_endpoint"] else "?"
        return f"{meta['authorization_endpoint']}{sep}{params}", state_cookie

    async def exchange_code(
        self,
        *,
        code: str,
        returned_state: str,
        state_cookie: str | None,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            raise OIDCError("未开启 OIDC 登录")
        saved = self.verify_token(state_cookie)
        if not saved or saved.get("typ") != "state" or not returned_state:
            raise OIDCError("登录状态已过期，请重新点击登录")
        if not hmac.compare_digest(str(saved.get("state") or ""), returned_state):
            raise OIDCError("登录状态校验失败，请重试")
        if not code:
            raise OIDCError("缺少授权码")
        meta = await self.discovery(client)
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "client_id": self.s.oidc_client_id.strip(),
            "client_secret": self.s.oidc_client_secret.get_secret_value().strip(),
            "code_verifier": str(saved.get("verifier") or ""),
        }
        if client is not None:
            tok_resp = await client.post(meta["token_endpoint"], data=form, timeout=10.0)
        else:
            async with httpx.AsyncClient(timeout=10.0) as http:
                tok_resp = await http.post(meta["token_endpoint"], data=form)
        try:
            tok = tok_resp.json()
        except ValueError as exc:
            raise OIDCError(f"换取令牌失败（HTTP {tok_resp.status_code}）") from exc
        if tok_resp.status_code != 200 or not isinstance(tok, dict) or not tok.get("access_token"):
            detail = tok.get("error_description") or tok.get("error") if isinstance(tok, dict) else None
            raise OIDCError(str(detail or f"换取令牌失败（HTTP {tok_resp.status_code}）"))

        userinfo_ep = meta.get("userinfo_endpoint")
        if not userinfo_ep:
            raise OIDCError("OIDC 缺少 userinfo 端点")
        headers = {"Authorization": f"Bearer {tok['access_token']}"}
        if client is not None:
            ui_resp = await client.get(userinfo_ep, headers=headers, timeout=10.0)
        else:
            async with httpx.AsyncClient(timeout=10.0) as http:
                ui_resp = await http.get(userinfo_ep, headers=headers)
        if ui_resp.status_code != 200:
            raise OIDCError(f"获取用户信息失败（HTTP {ui_resp.status_code}）")
        user = ui_resp.json()
        if not isinstance(user, dict) or not user.get("sub"):
            raise OIDCError("用户信息不完整")
        if not self.is_owner_allowed(user):
            raise OIDCError("这个账号不是「箱庭」的主人")
        return {
            "sub": str(user["sub"]),
            "name": str(user.get("name") or user.get("preferred_username") or user.get("email") or "Passkey"),
            "email": str(user.get("email") or ""),
            **({"native_scheme": str(saved["native_scheme"])} if saved.get("native_scheme") else {}),
        }


def _source(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _secure_cookie() -> bool:
    return state.settings.origin.startswith("https://")


def _error_redirect(detail: str, native_scheme: str = "") -> RedirectResponse:
    if native_scheme in NATIVE_SCHEMES:
        return RedirectResponse(f"{native_scheme}://auth/oidc?{urlencode({'oidc_error': detail})}", status_code=302)
    return RedirectResponse(f"/?{urlencode({'oidc_error': detail})}", status_code=302)


async def oidc_login(request: Request) -> Response:
    oidc_client: OIDCAuth | None = getattr(state, "oidc", None)
    if oidc_client is None or not oidc_client.enabled:
        return _json(404, {"error": "not_found", "detail": "未开启统一通行密钥登录"})
    native_scheme = (request.query_params.get("native_scheme") or "").strip().lower()
    if native_scheme and native_scheme not in NATIVE_SCHEMES:
        return _json(400, {"error": "bad_request", "detail": "不支持的原生回调协议"})
    try:
        authorize_url, state_cookie = await oidc_client.build_authorize_url(native_scheme=native_scheme)
    except (OIDCError, httpx.HTTPError) as exc:
        return _error_redirect(str(exc), native_scheme)
    resp = RedirectResponse(authorize_url, status_code=302)
    resp.set_cookie(
        STATE_COOKIE,
        state_cookie,
        max_age=STATE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(),
        path="/",
    )
    return resp


async def oidc_callback(request: Request) -> Response:
    oidc_client: OIDCAuth | None = getattr(state, "oidc", None)
    if oidc_client is None or not oidc_client.enabled:
        return _json(404, {"error": "not_found", "detail": "未开启统一通行密钥登录"})
    saved_state = oidc_client.verify_token(request.cookies.get(STATE_COOKIE))
    native_scheme = str((saved_state or {}).get("native_scheme") or "").strip().lower()
    if native_scheme not in NATIVE_SCHEMES:
        native_scheme = ""
    err = request.query_params.get("error")
    if err:
        detail = request.query_params.get("error_description") or err
        await audit(None, "oidc_login", {"source": _source(request)}, {"error": detail}, ok=False)
        resp = _error_redirect(detail, native_scheme)
        resp.delete_cookie(STATE_COOKIE, path="/")
        return resp
    try:
        owner = await oidc_client.exchange_code(
            code=request.query_params.get("code") or "",
            returned_state=request.query_params.get("state") or "",
            state_cookie=request.cookies.get(STATE_COOKIE),
        )
    except (OIDCError, httpx.HTTPError) as exc:
        await audit(None, "oidc_login", {"source": _source(request)}, {"error": str(exc)}, ok=False)
        resp = _error_redirect(str(exc), native_scheme)
        resp.delete_cookie(STATE_COOKIE, path="/")
        return resp
    if native_scheme:
        handoff_code = oidc_client.issue_native_code(owner, native_scheme)
        await audit(None, "oidc_login", {"source": _source(request), "name": owner["name"], "native_scheme": native_scheme}, {"ok": True, "stage": "native_code"})
        resp = RedirectResponse(f"{native_scheme}://auth/oidc?{urlencode({'code': handoff_code})}", status_code=302)
        resp.delete_cookie(STATE_COOKIE, path="/")
        return resp
    token = oidc_client.issue_session(owner)
    await audit(None, "oidc_login", {"source": _source(request), "name": owner["name"]}, {"ok": True})
    resp = RedirectResponse("/", status_code=302)
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=state.settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(),
        path="/",
    )
    resp.delete_cookie(STATE_COOKIE, path="/")
    return resp


async def oidc_native_exchange(request: Request) -> Response:
    """原生 Apple 客户端在 ASWebAuthenticationSession 回调后，以一次性短时换码换取 HttpOnly 会话 Cookie。"""
    oidc_client: OIDCAuth | None = getattr(state, "oidc", None)
    if oidc_client is None or not oidc_client.enabled:
        return _json(404, {"error": "not_found", "detail": "未开启统一通行密钥登录"})
    body = await _body(request)
    code = str(body.get("code") or "").strip()
    scheme = str(body.get("scheme") or "").strip().lower()
    if scheme and scheme not in NATIVE_SCHEMES:
        return _json(400, {"error": "bad_request", "detail": "不支持的原生回调协议"})
    owner = oidc_client.consume_native_code(code, expected_scheme=scheme)
    if owner is None:
        await audit(None, "oidc_native_exchange", {"source": _source(request), "scheme": scheme}, {"error": "invalid_or_expired"}, ok=False)
        return _json(401, {"error": "unauthorized", "detail": "登录换码无效或已过期，请重新登录"})
    token = oidc_client.issue_session(owner)
    await audit(None, "oidc_native_exchange", {"source": _source(request), "name": owner["name"], "scheme": scheme}, {"ok": True})
    resp = _json(200, {"ok": True, "cookie_name": SESSION_COOKIE, "device": f"oidc:{owner['name']}"})
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=state.settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(),
        path="/",
    )
    return resp


def routes() -> list[Route]:
    return [
        Route("/api/auth/oidc/login", oidc_login),
        Route("/api/auth/oidc/callback", oidc_callback),
        Route("/api/auth/oidc/native-exchange", oidc_native_exchange, methods=["POST"]),
    ]
