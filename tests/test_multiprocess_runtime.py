"""Wave 39：生产级 6 进程拆分运行时、跨进程鉴权/OAuth/投影联调与运维脚本回归测试。

覆盖范围：
1. 全部 5 个独立消费服务（books / cinema / music / gallery / mail）通过 `uvicorn --factory` 约定启动、
   `/health` 规范 JSON、共享 `hk_session` / `hk_oidc_session` / Bearer Key 鉴权、统一中间件栈与领域提供器初始化；
2. 真实 `uvicorn ... --factory` 子进程启动实测（确保 CLI 工厂入口零参数可直接拉起）；
3. Core 全卸载模式（5 个 `mount_*_in_core=False` + 5 个 `*_internal_url` + 令牌）下：
   - Core 路由表彻底清空全部 5 域外部路径，同时保留 `/api/connect/gmail/callback`；
   - Gmail / Google Drive / Google Photos 三方 OAuth 回调全部在 Core 正常派发；
   - `/health`、`/health/deep`、`/api/today`、`/api/space/decide`、`/api/day-page`、
     `/api/atelier/*` 换链取图、以及虹夏 MCP（books / cinema / music / mail）全走 HTTP 边界无缝工作；
4. `scripts/studio_split_ctl.sh` 语法、无硬编码敏感信息、`generate` 产出与 Caddyfile 路由优先级、
   `start-apps` / `enable-split`（含失败自动回退单体）/ `rollback-monolith` / `status` 全流程实跑；
5. `deploy/apply-studio.sh` 多进程同步重启、子服务验活、失败自动回滚同步重启，以及单体零副作用跳过。
"""

from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
import plistlib
import re
import socket
import stat
import subprocess
import sys
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SPLIT_CTL = ROOT / "scripts" / "studio_split_ctl.sh"
APPLY_STUDIO = ROOT / "deploy" / "apply-studio.sh"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ---------- 1. 5 个独立 ASGI 工厂、健康检查、共享鉴权与统一中间件 ----------


def test_five_app_factories_signature_middleware_and_no_migrations_by_default():
    """校验 5 个 create_*_app 均支持零参 --factory 调用、默认不跑迁移，并与 Core 共享同一中间件栈。"""
    from hakoniwa import (
        books_app,
        cinema_app,
        config,
        gallery_app,
        http_core,
        mail_app,
        music_app,
        seal,
        server,
    )

    s = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=seal.new_key(),
    )
    core = server.build_app(s)
    core_mw = [m.cls for m in core.user_middleware]
    assert http_core.LegacyHost in core_mw
    assert http_core.SafeGZipMiddleware in core_mw
    assert http_core.ReadOnlyGuard in core_mw

    factories = (
        ("books", books_app.create_books_app),
        ("cinema", cinema_app.create_cinema_app),
        ("music", music_app.create_music_app),
        ("gallery", gallery_app.create_gallery_app),
        ("mail", mail_app.create_mail_app),
    )
    for name, fn in factories:
        sig = inspect.signature(fn)
        for pname, param in sig.parameters.items():
            assert param.default is not inspect.Parameter.empty, f"{name} 工厂参数 {pname} 缺少默认值，无法用于 uvicorn --factory"
        assert sig.parameters["run_migrations"].default is False, f"{name} 独立进程默认不应跑数据库迁移"

        app = fn(s, internal_token="tok-check")
        mw_cls = [m.cls for m in app.user_middleware]
        assert mw_cls == core_mw, f"{name} 中间件栈与 server.py 不一致：{mw_cls} != {core_mw}"


@pytest.mark.asyncio(loop_scope="session")
async def test_five_standalone_apps_health_shared_auth_and_legacy_host(pool, clean, settings):
    """独立拉起全部 5 个 ASGI 应用：验证 /health 规范 JSON、共享 hk_session / OIDC / Bearer 鉴权零重登、LegacyHost 行为一致。"""
    import hashlib
    from hakoniwa import (
        auth as auth_mod,
        books_app,
        cinema_app,
        domain_registry,
        gallery_app,
        google_oauth,
        mail_app,
        music_app,
        oidc as oidc_mod,
        passkeys as pk_mod,
        seal,
    )

    from pydantic import SecretStr
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    s_auth = settings.model_copy(
        update={
            "origin": "https://space.example.test",
            "legacy_hosts": "old.example.test",
            "oidc_issuer": "https://id.example.test",
            "oidc_client_id": "cid-test",
            "oidc_client_secret": SecretStr("oidc-secret-for-split-test-32bytes!"),
            "oidc_allowed_subs": "sub-owner-1",
            "owner_emails": "owner@example.test",
        }
    )

    # 1) 在共享 PG 中种下与 Core 共用的 passkey 会话（hk_session）和 Bearer API Key
    session_token = "tok-shared-hk-session-wave39"
    session_hash = hashlib.sha256(session_token.encode()).hexdigest()
    async with pool.acquire() as conn:
        pk_id = await conn.fetchval(
            """INSERT INTO passkeys(credential_id, public_key, sign_count, name)
               VALUES (E'\\\\x0101', E'\\\\x0102', 0, 'MacStudio-Test') RETURNING id"""
        )
        await conn.execute(
            """INSERT INTO sessions(token_hash, passkey_id, expires_at)
               VALUES ($1, $2, now() + interval '7 days')""",
            session_hash,
            pk_id,
        )
        bearer_key = await auth_mod.create_key(conn, "w39-agent", ["read", "write", "sealed", "mail"])

    # 2) 用同一份配置签发 OIDC 会话 Cookie（hk_oidc_session）
    oidc_token = oidc_mod.OIDCAuth(s_auth).issue_session(
        {"sub": "sub-owner-1", "name": "OwnerPasskey", "email": "owner@example.test"}
    )

    cases = (
        ("books", "hakoniwa-books", "/api/books/library", books_app.create_books_app(s_auth, internal_token="t1")),
        ("cinema", "hakoniwa-cinema", "/api/cinema", cinema_app.create_cinema_app(s_auth, internal_token="t2")),
        ("music", "hakoniwa-music", "/api/music", music_app.create_music_app(s_auth, internal_token="t3")),
        ("gallery", "hakoniwa-gallery", "/api/gallery/media", gallery_app.create_gallery_app(s_auth, internal_token="t4")),
        ("mail", "hakoniwa-mail", "/api/mail", mail_app.create_mail_app(s_auth, internal_token="t5", start_realtime=False)),
    )

    for name, expected_svc, probe_path, app in cases:
        with TestClient(app, base_url="http://127.0.0.1:8890") as tc:
            # /health 规范 JSON
            rh = tc.get("/health")
            assert rh.status_code == 200, (name, rh.text)
            hj = rh.json()
            assert hj["ok"] is True and hj["service"] == expected_svc and hj["read_only"] is False, (name, hj)

            # 无凭据 -> 401
            r_unauth = tc.get(probe_path)
            assert r_unauth.status_code == 401, (name, probe_path, r_unauth.status_code)

            # 共享 hk_session Cookie -> 200（0 重登）
            r_pk = tc.get(probe_path, headers={"Cookie": f"{pk_mod.COOKIE}={session_token}"})
            assert r_pk.status_code == 200, (name, probe_path, r_pk.status_code, r_pk.text)

            # 共享 hk_oidc_session Cookie -> 200（0 重登）
            r_oidc = tc.get(probe_path, headers={"Cookie": f"{oidc_mod.SESSION_COOKIE}={oidc_token}"})
            assert r_oidc.status_code == 200, (name, probe_path, r_oidc.status_code, r_oidc.text)

            # Bearer Key -> 对于 owner_only 的 /api/mail 返回 403，其余返回 200（绝不是 401）
            r_key = tc.get(probe_path, headers={"Authorization": f"Bearer {bearer_key}"})
            expected_key_status = 403 if name == "mail" else 200
            assert r_key.status_code == expected_key_status, (name, r_key.status_code, r_key.text)

            # LegacyHost：/health 与 /api/* 不重定向，非白名单路径 301 跳转至 origin
            r_leg_health = tc.get("/health", headers={"Host": "old.example.test"}, follow_redirects=False)
            assert r_leg_health.status_code == 200, (name, r_leg_health.status_code)
            r_leg_web = tc.get("/some-page", headers={"Host": "old.example.test"}, follow_redirects=False)
            assert r_leg_web.status_code == 301 and r_leg_web.headers["location"] == "https://space.example.test/some-page"

    # 校验 5 个独立进程 lifespan 均已把各自领域 provider / hooks 正确注册
    assert domain_registry.get_excerpts_bridge() is not None
    assert domain_registry.get_maintain_card_bridge() is not None
    assert domain_registry.get_live_session_probe("cinema") is not None
    assert domain_registry.get_mail_finance_hooks() is not None
    assert domain_registry.get_mail_calendar_hooks() is not None
    assert domain_registry.get_mail_contacts_hooks() is not None
    assert google_oauth.get_callback_handler("gphotos") is not None
    assert google_oauth.get_callback_handler("gmail") is not None
    assert sealer.ready


def test_real_uvicorn_factory_subprocess_boots_all_five_apps(settings, fresh_schema):
    """真实用 `uvicorn hakoniwa.<x>_app:create_<x>_app --factory` 拉起全部 5 个独立子进程并探活 /health。"""
    uvicorn_bin = Path(sys.executable).parent / "uvicorn"
    assert uvicorn_bin.is_file(), f"找不到 uvicorn：{uvicorn_bin}"

    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "HAKONIWA_DATABASE_URL": settings.dsn,
        "HAKONIWA_SEAL_KEY": settings.seal_key.get_secret_value(),
        "HAKONIWA_BOOKS_INTERNAL_TOKEN": "uv-tok-books",
        "HAKONIWA_CINEMA_INTERNAL_TOKEN": "uv-tok-cinema",
        "HAKONIWA_MUSIC_INTERNAL_TOKEN": "uv-tok-music",
        "HAKONIWA_GALLERY_INTERNAL_TOKEN": "uv-tok-gallery",
        "HAKONIWA_MAIL_INTERNAL_TOKEN": "uv-tok-mail",
        "HAKONIWA_BACKGROUND_LOOPS": "0",
    }

    specs = (
        ("books", "hakoniwa.books_app:create_books_app", "hakoniwa-books"),
        ("cinema", "hakoniwa.cinema_app:create_cinema_app", "hakoniwa-cinema"),
        ("music", "hakoniwa.music_app:create_music_app", "hakoniwa-music"),
        ("gallery", "hakoniwa.gallery_app:create_gallery_app", "hakoniwa-gallery"),
        ("mail", "hakoniwa.mail_app:create_mail_app", "hakoniwa-mail"),
    )

    procs: list[tuple[str, int, str, subprocess.Popen[str]]] = []
    try:
        for name, factory, expected_svc in specs:
            port = _free_port()
            p = subprocess.Popen(
                [
                    str(uvicorn_bin),
                    factory,
                    "--factory",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--no-access-log",
                ],
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            procs.append((name, port, expected_svc, p))

        deadline = time.monotonic() + 25.0
        pending = {name: (port, expected_svc, p) for name, port, expected_svc, p in procs}
        while pending and time.monotonic() < deadline:
            for name in list(pending):
                port, expected_svc, p = pending[name]
                if p.poll() is not None:
                    out, err = p.communicate(timeout=2)
                    raise AssertionError(f"{name} uvicorn --factory 提前退出 rc={p.returncode}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
                try:
                    r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.5)
                    if r.status_code == 200:
                        data = r.json()
                        assert data["ok"] is True and data["service"] == expected_svc and data["read_only"] is False
                        del pending[name]
                except httpx.HTTPError:
                    pass
            if pending:
                time.sleep(0.2)

        assert not pending, f"以下独立 uvicorn --factory 服务在超时内未就绪：{sorted(pending)}"
    finally:
        for _, _, _, p in procs:
            if p.poll() is None:
                p.terminate()
        for _, _, _, p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)


# ---------- 2. Core 全卸载模式（5 个 mount_*_in_core=False + 5 个内部 HTTP 适配器全通） ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_core_full_split_mode_routes_oauth_core_apis_atelier_and_mcp(pool, clean, settings, monkeypatch):
    """全关 5 个 mount_*_in_core 且配齐 5 个 *_internal_url + 令牌后，端到端验证 Core 全部跨进程能力零 500、零缺 provider。"""
    from datetime import datetime, timezone
    from hakoniwa import (
        atelier,
        auth as auth_mod,
        books_app,
        cinema_app,
        domain_registry,
        gallery_app,
        gdrive,
        google_oauth,
        gphotos,
        mail,
        mail_app,
        mail_projection,
        mail_runtime_adapter,
        mail_search,
        mailbox,
        music_app,
        seal,
        server,
    )

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)

    async with pool.acquire() as conn:
        her_key = await auth_mod.create_key(conn, "nijika-split", ["read", "write", "sealed", "mail", "nijika"])
        await mail.save_client(conn, sealer, "123456-w39.apps.googleusercontent.com", "sec-w39", "owner")
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by, last_sync, needs_reauth)
               VALUES ('w39@example.com', 'gmail', $1,
                       'https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send',
                       'owner', now(), false)""",
            sealer.seal("rt-w39"),
        )
        await conn.execute(
            """INSERT INTO mail_messages(id, account, thread_id, sender, sender_domain, subject, received_at, status, unread, body, sealed_body)
               VALUES ('m-w39-1', 'w39@example.com', 'th-w39-1', $1, 'acme.jp', $2, $3, 'done', true, '', $4)""",
            sealer.seal("billing@example.com"),
            sealer.seal("Split Mode Invoice"),
            t0,
            sealer.seal("Pay ¥3,000"),
        )
        await conn.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-w39-1', 'w39@example.com', $1, $2, 'acme.jp', 'bill', $3, $4, true, true)""",
            t0,
            sealer.seal("billing@example.com"),
            sealer.seal("拆分模式测试账单"),
            sealer.seal("核对支付"),
        )
        await conn.execute(
            """INSERT INTO book_downloads(zlib_ref, title, authors, extension, file_name, file_path)
               VALUES ('z-w39', 'Split Architecture Guide', 'Author A', 'epub', 'guide.epub', '/tmp/nonexistent-w39.epub')"""
        )
        # 种一条 Google Photos 媒体记录供 Atelier 换链/取图走 gallery_app
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            gphotos.KEY_TOKEN,
            sealer.seal("rt-gphotos-w39"),
        )
        mid = await conn.fetchval(
            """INSERT INTO gallery_media(kind, local_key, photos_media_id, photos_base_url, base_url_at, width, height, title)
               VALUES ('drawing', 'draw:w39', 'gp-item-w39', 'https://lh3.example.test/old', now() - interval '2 hours',
                       100, 100, 'Wave39 Art') RETURNING id"""
        )

    def _google_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(google_oauth.TOKEN_URL):
            body = parse_qs(req.content.decode())
            if (body.get("grant_type") or [""])[0] == "refresh_token":
                return httpx.Response(200, json={"access_token": "tok-refreshed-w39", "expires_in": 3600})
            code = (body.get("code") or [""])[0]
            if code == "code-gmail-w39":
                return httpx.Response(200, json={"access_token": "tok-g", "refresh_token": "rt-g", "scope": mail.SCOPE})
            if code == "code-gphotos-w39":
                return httpx.Response(200, json={"access_token": "tok-p", "refresh_token": "rt-p", "scope": gphotos.SCOPE})
            if code == "code-gdrive-w39":
                return httpx.Response(200, json={"access_token": "tok-d", "refresh_token": "rt-d", "scope": gdrive.SCOPE_FULL})
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(200, json={"emailAddress": "oauth.w39@example.com"})
        if "/drive/v3/about" in url:
            return httpx.Response(200, json={"user": {"emailAddress": "drive.w39@example.com"}})
        if "/v1/mediaItems:batchGet" in url:
            return httpx.Response(
                200,
                json={"mediaItemResults": [{"mediaItem": {"id": "gp-item-w39", "baseUrl": "https://lh3.example.test/fresh-w39"}}]},
            )
        if url.startswith("https://lh3.example.test/fresh-w39"):
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nW39", headers={"content-type": "image/png"})
        if req.url.path.endswith("/albums") and req.method == "POST":
            return httpx.Response(200, json={"id": "alb-w39", "title": "箱庭"})
        if req.url.path.endswith("/albums") and req.method == "GET":
            return httpx.Response(200, json={"albums": [{"id": "alb-w39", "title": "箱庭"}]})
        return httpx.Response(404, json={"error": "unexpected", "url": url})

    g_transport = httpx.MockTransport(_google_handler)

    tok_b, tok_c, tok_m, tok_g, tok_ml = "tb-w39", "tc-w39", "tm-w39", "tg-w39", "tml-w39"
    s_core = settings.model_copy(
        update={
            "mount_books_in_core": False,
            "mount_cinema_in_core": False,
            "mount_music_in_core": False,
            "mount_gallery_in_core": False,
            "mount_mail_in_core": False,
            "books_internal_url": "http://books.internal",
            "books_internal_token": tok_b,
            "cinema_internal_url": "http://cinema.internal",
            "cinema_internal_token": tok_c,
            "music_internal_url": "http://music.internal",
            "music_internal_token": tok_m,
            "gallery_internal_url": "http://gallery.internal",
            "gallery_internal_token": tok_g,
            "mail_internal_url": "http://mail.internal",
            "mail_internal_token": tok_ml,
        }
    )

    core_app = server.build_app(s_core)
    core_paths = {getattr(r, "path", "") for r in core_app.routes}
    forbidden_core_prefixes = (
        "/api/books",
        "/api/cinema",
        "/api/music",
        "/api/gallery",
        "/api/connect/gphotos",
        "/api/mail",
        "/api/mailbox",
        "/api/connect/gmail/start",
    )
    leaked = sorted(p for p in core_paths if p.startswith(forbidden_core_prefixes))
    assert not leaked, f"全卸载模式下 Core 不应挂载任何消费 App 路由：{leaked}"
    assert "/api/connect/gmail/callback" in core_paths
    assert "/api/connect/gdrive/start" in core_paths

    # 构建 5 个独立 ASGI 应用（复用同一测试库池，全走 ASGITransport HTTP 边界）
    app_books = books_app.create_books_app(settings, internal_token=tok_b, pool=None, sealer=sealer)
    app_cinema = cinema_app.create_cinema_app(settings, internal_token=tok_c, pool=None, sealer=sealer)
    app_music = music_app.create_music_app(settings, internal_token=tok_m, pool=None, sealer=sealer)
    app_gallery = gallery_app.create_gallery_app(settings, internal_token=tok_g, pool=None, sealer=sealer, google_transport=g_transport)
    app_mail = mail_app.create_mail_app(settings, internal_token=tok_ml, pool=None, sealer=sealer, google_transport=g_transport, start_realtime=False)

    def _mcp_call(tc: TestClient, tool_name: str, arguments: dict[str, Any]):
        hdrs = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {her_key}",
        }
        r = tc.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
            headers=hdrs,
        )
        assert r.status_code == 200, (tool_name, r.text)
        res = r.json()["result"]
        txt = "".join(c.get("text", "") for c in res.get("content") or [])
        assert not res.get("isError"), (tool_name, txt)
        return json.loads(txt)

    try:
        with TestClient(core_app, base_url="http://testserver") as tc:
            # 绑定共享 pool 到 5 个独立应用状态与 Core 内部传输层
            app_books.state.books_state.pool = server.state.pool
            app_cinema.state.cinema_state.pool = server.state.pool
            app_music.state.music_state.pool = server.state.pool
            app_gallery.state.gallery_state.pool = server.state.pool
            app_mail.state.mail_state.pool = server.state.pool

            server.state.google_transport = g_transport
            server.state.books_transport = httpx.ASGITransport(app=app_books)
            server.state.cinema_internal_transport = httpx.ASGITransport(app=app_cinema)
            server.state.music_internal_transport = httpx.ASGITransport(app=app_music)
            server.state.gallery_internal_transport = httpx.ASGITransport(app=app_gallery)
            server.state.mail_internal_transport = httpx.ASGITransport(app=app_mail)

            spawned: list[Any] = []
            monkeypatch.setattr(server.state.brain, "spawn", lambda fn: spawned.append(fn))

            # 模拟本人会话，验收核心 API + OAuth 回调
            async def _owner_principal(*args, **kwargs):
                return auth_mod.Principal(kind="owner", name="owner@example.com", scopes=frozenset(auth_mod.SCOPES), via="cookie")

            orig_principal = server.state.auth.principal
            monkeypatch.setattr(server.state.auth, "principal", _owner_principal)

            # A) /health, /health/deep, /api/today, /api/space/decide, /api/day/2026-12-16
            rh = tc.get("/health")
            assert rh.status_code == 200 and rh.json()["ok"] is True and rh.json()["read_only"] is False

            rdeep = tc.get("/health/deep")
            assert rdeep.status_code in (200, 503) and "jobs" in rdeep.json()

            rtoday = tc.get("/api/today")
            assert rtoday.status_code == 200, rtoday.text
            assert len(rtoday.json()["mail"]["todo"]) == 1

            rdecide = tc.get("/api/space/decide")
            assert rdecide.status_code == 200, rdecide.text
            assert len(rdecide.json()["mail_todo"]) == 1

            rday = tc.get("/api/day-page?date=2026-12-16")
            assert rday.status_code == 200, rday.text

            # B) Atelier 经 gallery_runtime_adapter 走 gallery_app 换链 + 取图（在 TestClient 同一事件循环内调用，或通过 HTTP）
            r_works = tc.get("/api/atelier/works")
            assert r_works.status_code == 200, r_works.text

            async def _check_atelier_gallery():
                async with server.state.pool.acquire() as c:
                    refreshed = await server.gallery_runtime_adapter.batch_refresh_media_urls(c, [int(mid)], st=server.state)
                    got = await atelier._fetch_gphotos_bytes(c, int(mid), server.state)  # noqa: SLF001
                return refreshed, got

            refreshed, got = tc.portal.call(_check_atelier_gallery)
            assert refreshed[int(mid)] == "https://lh3.example.test/fresh-w39"
            assert got is not None and got[0].startswith(b"\x89PNG") and got[1] == "image/png"

            # C) 三方 Google OAuth 回调（由独立 mail_app / gallery_app 与 Core gdrive 发起 start，统一回调到 Core /api/connect/gmail/callback）
            async def _start_three_oauth():
                async with server.state.pool.acquire() as c:
                    return (
                        await mail.start(c, sealer, s_core, "owner"),
                        await gphotos.start(c, sealer, s_core, "owner"),
                        await gdrive.start(c, sealer, s_core, "owner"),
                    )

            gmail_url, gphotos_url, gdrive_url = tc.portal.call(_start_three_oauth)

            st_gm = parse_qs(urlparse(gmail_url).query)["state"][0]
            st_gp = parse_qs(urlparse(gphotos_url).query)["state"][0]
            st_gd = parse_qs(urlparse(gdrive_url).query)["state"][0]

            r_cb_gm = tc.get(f"/api/connect/gmail/callback?code=code-gmail-w39&state={st_gm}", follow_redirects=False)
            assert r_cb_gm.status_code == 302 and r_cb_gm.headers["location"] == "/#/settings?mail=ok"
            assert len(spawned) == 1

            r_cb_gp = tc.get(f"/api/connect/gmail/callback?code=code-gphotos-w39&state={st_gp}", follow_redirects=False)
            assert r_cb_gp.status_code == 200 and "谷歌相册连上了" in r_cb_gp.text

            r_cb_gd = tc.get(f"/api/connect/gmail/callback?code=code-gdrive-w39&state={st_gd}", follow_redirects=False)
            assert r_cb_gd.status_code == 200 and "drive.w39@example.com" in r_cb_gd.text

            # D) 恢复真实 Bearer 鉴权，验收虹夏 MCP（books / cinema / music / mail）全经独立 HTTP 服务返回
            monkeypatch.setattr(server.state.auth, "principal", orig_principal)

            out_books = _mcp_call(tc, "hakoniwa_nijika_books", {"op": "library"})
            assert out_books.get("ok") is True and any(b["title"] == "Split Architecture Guide" for b in out_books.get("books", []))

            out_cinema = _mcp_call(tc, "hakoniwa_nijika_cinema", {"op": "status"})
            assert isinstance(out_cinema, dict) and "ok" in out_cinema

            out_music = _mcp_call(tc, "hakoniwa_nijika_music", {"op": "recent", "limit": 5})
            assert isinstance(out_music, dict)

            out_mail = _mcp_call(tc, "mail_info", {"days": 30})
            assert len(out_mail.get("items", [])) == 1
    finally:
        for attr in (
            "books_transport",
            "cinema_internal_transport",
            "music_internal_transport",
            "gallery_internal_transport",
            "mail_internal_transport",
        ):
            if hasattr(server.state, attr):
                setattr(server.state, attr, None)
        mail_runtime_adapter.set_runtime_state(None)
        domain_registry.register_mail_projection_provider(
            info_fn=mail.info,
            info_today_fn=mail.info_today,
            todo_groups_fn=mail.todo_groups,
            mailbox_today_fn=mailbox.today,
            outbox_fn=mailbox.outbox,
            fetch_indexed_candidates_fn=mail_search.fetch_indexed_candidates,
            max_doc_tokens=mail_search.MAX_DOC_TOKENS,
        )
        mail_projection.register_mail_projection_probes()


# ---------- 3. scripts/studio_split_ctl.sh 语法、无硬编码、Caddyfile 优先级与全子命令实跑 ----------


def test_studio_split_ctl_syntax_boundary_generate_and_lifecycle(tmp_path):
    """全面验证 scripts/studio_split_ctl.sh：
    1) bash -n 通过，且绝不硬编码个人家目录路径/真实公网 IP/密钥字面量；
    2) generate 在隔离目录生成 0600 studio-split.env、Caddyfile、run-studio-app.sh 与 6 份合法 plist；
    3) Caddyfile 路由优先级严格满足：/api/connect/gmail/callback -> Core 排在 @mail 之前，SSE/MCP 配 flush_interval -1；
    4) start-apps / enable-split / status / rollback-monolith 全链路实跑，且 enable-split 验收失败时自动回退单体。
    """
    assert SPLIT_CTL.is_file() and os.access(SPLIT_CTL, os.X_OK)
    chk = subprocess.run(["bash", "-n", str(SPLIT_CTL)], capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr

    src = SPLIT_CTL.read_text(encoding="utf-8")
    assert "/Users/" not in src, "scripts/studio_split_ctl.sh 不得硬编码个人 /Users/ 路径"
    assert not re.search(r"\b(?:[1-9]\d?\.\d+\.\d+\.\d+)\b", src.replace("127.0.0.1", "").replace("0.0.0.0", "")), (
        "scripts/studio_split_ctl.sh 不得硬编码非回环 IP"
    )
    assert "example.com" not in src, "scripts/studio_split_ctl.sh 不得硬编码个人域名"

    hk_home = tmp_path / "hk_home"
    la_dir = tmp_path / "LaunchAgents"
    studio_app = tmp_path / "studio_app"
    bindir = tmp_path / "bin"
    for d in (hk_home, la_dir, studio_app, bindir):
        d.mkdir(parents=True)

    # 模拟已有单体 Core plist 与启动脚本（隔离目录，不碰真实系统）
    core_plist = la_dir / "com.hakoniwa.core.plist"
    core_plist.write_text("<plist version='1.0'><dict/></plist>", encoding="utf-8")
    run_core = hk_home / "run-studio-core.sh"
    run_core.write_text("#!/usr/bin/env bash\necho monolith-core\n", encoding="utf-8")
    run_core.chmod(0o700)
    (hk_home / "studio-core.env").write_text("HAKONIWA_DATABASE_URL=postgresql://u@127.0.0.1:5432/db\n", encoding="utf-8")

    state_file = tmp_path / "launchd_loaded.txt"
    state_file.write_text("com.hakoniwa.core\n", encoding="utf-8")
    calls_log = tmp_path / "calls.log"
    fail_gw_flag = tmp_path / "fail_gateway.flag"

    # Fake caddy / launchctl / curl
    (bindir / "caddy").write_text(
        f'#!/bin/bash\necho "caddy $*" >> "{calls_log}"\nexit 0\n',
        encoding="utf-8",
    )
    (bindir / "launchctl").write_text(
        "#!/bin/bash\n"
        f'echo "launchctl $*" >> "{calls_log}"\n'
        'cmd="$1"; shift || true\n'
        'case "$cmd" in\n'
        '  print)\n'
        '    lbl="${1##*/}"\n'
        f'    grep -qx "$lbl" "{state_file}" && exit 0 || exit 1\n'
        '    ;;\n'
        '  bootstrap)\n'
        '    plist="$2"\n'
        '    lbl="$(basename "$plist" .plist)"\n'
        f'    grep -qx "$lbl" "{state_file}" || echo "$lbl" >> "{state_file}"\n'
        '    exit 0\n'
        '    ;;\n'
        '  bootout)\n'
        '    target="$1"\n'
        '    lbl="${target##*/}"\n'
        f'    grep -vx "$lbl" "{state_file}" > "{state_file}.tmp" || true\n'
        f'    mv "{state_file}.tmp" "{state_file}"\n'
        '    exit 0\n'
        '    ;;\n'
        '  kickstart)\n'
        '    exit 0\n'
        '    ;;\n'
        'esac\n'
        'exit 0\n',
        encoding="utf-8",
    )
    (bindir / "curl").write_text(
        "#!/bin/bash\n"
        'url="${@: -1}"\n'
        'write_code=0\n'
        'for a in "$@"; do [ "$a" = "%{http_code}" ] && write_code=1; done\n'
        f'if [ -f "{fail_gw_flag}" ] && [[ "$url" == *":8890/api/books/library" ]]; then\n'
        '  [ "$write_code" = "1" ] && printf "502" && exit 0\n'
        '  exit 22\n'
        'fi\n'
        'if [ "$write_code" = "1" ]; then\n'
        '  printf "401"\n'
        '  exit 0\n'
        'fi\n'
        'case "$url" in\n'
        '  *:8891/health) echo \'{"ok":true,"service":"hakoniwa-books","read_only":false}\' ;;\n'
        '  *:8892/health) echo \'{"ok":true,"service":"hakoniwa-cinema","read_only":false}\' ;;\n'
        '  *:8893/health) echo \'{"ok":true,"service":"hakoniwa-music","read_only":false}\' ;;\n'
        '  *:8894/health) echo \'{"ok":true,"service":"hakoniwa-gallery","read_only":false}\' ;;\n'
        '  *:8895/health) echo \'{"ok":true,"service":"hakoniwa-mail","read_only":false}\' ;;\n'
        '  */health/deep) echo \'{"ok":true,"jobs":[],"stale":[]}\' ;;\n'
        '  */health)      echo \'{"ok":true,"service":"alife","read_only":false}\' ;;\n'
        '  *)             echo \'{}\' ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    for exe in ("caddy", "launchctl", "curl"):
        (bindir / exe).chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HAKONIWA_HOME": str(hk_home),
        "HAKONIWA_STUDIO_APP": str(studio_app),
        "HAKONIWA_LAUNCH_AGENTS_DIR": str(la_dir),
        "HAKONIWA_CADDY_BIN": str(bindir / "caddy"),
        "HAKONIWA_SPLIT_HEALTH_WAIT": "2",
    }

    def run_ctl(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(SPLIT_CTL), *args], env=env, capture_output=True, text=True, timeout=30)

    # 1) generate：仅生成校验，不产生 .split-mode-enabled，不改 run-studio-core.sh
    r_gen = run_ctl("generate")
    assert r_gen.returncode == 0, r_gen.stdout + r_gen.stderr
    assert not (hk_home / ".split-mode-enabled").exists()
    assert run_core.read_text(encoding="utf-8") == "#!/usr/bin/env bash\necho monolith-core\n"

    split_env = hk_home / "studio-split.env"
    assert split_env.is_file()
    assert stat.S_IMODE(split_env.stat().st_mode) == 0o600
    env_text = split_env.read_text(encoding="utf-8")
    assert "HAKONIWA_PORT=8899" in env_text
    for app in ("BOOKS", "CINEMA", "MUSIC", "GALLERY", "MAIL"):
        assert f"HAKONIWA_MOUNT_{app}_IN_CORE=0" in env_text
    tokens = re.findall(r"HAKONIWA_[A-Z]+_INTERNAL_TOKEN=(\S+)", env_text)
    assert len(tokens) == 5 and len(set(tokens)) == 5 and all(len(t) >= 32 for t in tokens)

    # 幂等重跑 generate 不破坏已有令牌
    r_gen2 = run_ctl("generate")
    assert r_gen2.returncode == 0
    assert re.findall(r"HAKONIWA_[A-Z]+_INTERNAL_TOKEN=(\S+)", split_env.read_text(encoding="utf-8")) == tokens

    # Caddyfile 路由、优先级与零缓冲校验
    caddy_txt = (hk_home / "Caddyfile").read_text(encoding="utf-8")
    assert "http://:8890" in caddy_txt and "bind 0.0.0.0" in caddy_txt
    assert "http://0.0.0.0:8890" not in caddy_txt, "Caddyfile 严禁把 0.0.0.0 写进 Host 匹配段"
    idx_cb = caddy_txt.index("@google_oauth_callback")
    idx_mail = caddy_txt.index("@mail")
    assert idx_cb < idx_mail, "/api/connect/gmail/callback 必须在 @mail 之前匹配"
    assert "path /api/connect/gmail/callback" in caddy_txt[idx_cb:idx_mail]
    assert "reverse_proxy 127.0.0.1:8899" in caddy_txt[idx_cb:idx_mail]
    mail_block = caddy_txt[idx_mail:]
    assert "/api/connect/gmail/callback" not in mail_block
    assert "/api/connect/gmail/start" in mail_block
    assert "/api/space/stream" in caddy_txt and "/mcp" in caddy_txt and "flush_interval -1" in caddy_txt
    for port in ("8891", "8892", "8893", "8894", "8895", "8899"):
        assert f"reverse_proxy 127.0.0.1:{port}" in caddy_txt

    # 校验 run-studio-app.sh 与 6 份 plist
    run_app = hk_home / "run-studio-app.sh"
    assert run_app.is_file() and stat.S_IMODE(run_app.stat().st_mode) == 0o700
    assert subprocess.run(["bash", "-n", str(run_app)], capture_output=True).returncode == 0
    assert "--factory" in run_app.read_text(encoding="utf-8")

    for name in ("books", "cinema", "music", "gallery", "mail", "gateway"):
        pl_path = la_dir / f"com.hakoniwa.{name}.plist"
        assert pl_path.is_file()
        pl = plistlib.loads(pl_path.read_bytes())
        assert pl["Label"] == f"com.hakoniwa.{name}"
        assert pl["KeepAlive"] is True and pl["RunAtLoad"] is True

    # 2) start-apps：拉起 5 子进程，不启 gateway，不建 .split-mode-enabled
    r_sa = run_ctl("start-apps")
    assert r_sa.returncode == 0, r_sa.stdout + r_sa.stderr
    loaded_after_sa = set(state_file.read_text(encoding="utf-8").splitlines())
    assert {"com.hakoniwa.books", "com.hakoniwa.cinema", "com.hakoniwa.music", "com.hakoniwa.gallery", "com.hakoniwa.mail"} <= loaded_after_sa
    assert "com.hakoniwa.gateway" not in loaded_after_sa
    assert not (hk_home / ".split-mode-enabled").exists()

    # 3) enable-split 失败时必须自动回退单体模式
    fail_gw_flag.write_text("1", encoding="utf-8")
    r_fail = run_ctl("enable-split")
    assert r_fail.returncode != 0
    assert "自动回退单体模式" in r_fail.stdout + r_fail.stderr
    assert not (hk_home / ".split-mode-enabled").exists()
    loaded_after_rb = set(state_file.read_text(encoding="utf-8").splitlines())
    assert loaded_after_rb == {"com.hakoniwa.core"}
    assert run_core.read_text(encoding="utf-8") == "#!/usr/bin/env bash\necho monolith-core\n"
    fail_gw_flag.unlink()

    # 4) enable-split 正常全绿切换 + status 表检查
    r_en = run_ctl("enable-split")
    assert r_en.returncode == 0, r_en.stdout + r_en.stderr
    assert (hk_home / ".split-mode-enabled").is_file()
    loaded_split = set(state_file.read_text(encoding="utf-8").splitlines())
    assert loaded_split == {
        "com.hakoniwa.core",
        "com.hakoniwa.gateway",
        "com.hakoniwa.books",
        "com.hakoniwa.cinema",
        "com.hakoniwa.music",
        "com.hakoniwa.gallery",
        "com.hakoniwa.mail",
    }

    r_st = run_ctl("status")
    assert r_st.returncode == 0, r_st.stdout + r_st.stderr
    assert "Mode: split" in r_st.stdout
    for row_name in ("gateway", "core", "books", "cinema", "music", "gallery", "mail"):
        assert row_name in r_st.stdout

    # 5) rollback-monolith 一键回退单体
    r_rb = run_ctl("rollback-monolith")
    assert r_rb.returncode == 0, r_rb.stdout + r_rb.stderr
    assert not (hk_home / ".split-mode-enabled").exists()
    assert set(state_file.read_text(encoding="utf-8").splitlines()) == {"com.hakoniwa.core"}
    assert "Mode: monolith" in run_ctl("status").stdout


# ---------- 4. deploy/apply-studio.sh 多进程同步重启与回滚实跑 ----------


def test_apply_studio_restarts_loaded_split_apps_and_rolls_back_together(tmp_path):
    """实跑 deploy/apply-studio.sh 在多进程拆分态下的发布与回滚：
    1) 当 5 个 com.hakoniwa.{books..mail} 已加载时，发布后自动依次 kickstart 并轮询 :8891..8895/health 全绿；
    2) 若某子服务健康检查失败，回滚同时重置代码、重启 Core 与全部已加载子服务并验活退出 11。
    """
    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()

    app = tmp_path / "studio-main"
    app.mkdir()
    git(app, "init", "-b", "main")
    git(app, "config", "user.name", "Test")
    git(app, "config", "user.email", "test@example.com")
    (app / "hakoniwa" / "static" / "views").mkdir(parents=True)
    (app / "hakoniwa" / "static" / "app.js").write_text("export const ok = 1;\n", encoding="utf-8")
    (app / "hakoniwa" / "version.txt").write_text("v1\n", encoding="utf-8")
    (app / "pyproject.toml").write_text('name = "hakoniwa"\nversion = "1.0"\n', encoding="utf-8")
    (app / "uv.lock").write_text("lock = 1\n", encoding="utf-8")
    git(app, "add", ".")
    git(app, "commit", "-m", "v1")

    wt = tmp_path / "wt-dev"
    git(app, "worktree", "add", "-b", "feat/split-deploy", str(wt), "main")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls.log"
    mig_file = tmp_path / "migs.txt"
    mig_file.write_text("001_init.sql\n", encoding="utf-8")
    rev_file = tmp_path / "hk_home" / ".deployed-revision"
    prev_dist = tmp_path / "hk_home" / ".prev-dist-files"
    env_file = tmp_path / "hk_home" / "studio-core.env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text("HAKONIWA_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/hakoniwa\n", encoding="utf-8")
    plist = tmp_path / "com.hakoniwa.core.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    (app / ".venv" / "bin").mkdir(parents=True)

    fakes = {
        app / ".venv" / "bin" / "hakoniwa": f'#!/bin/bash\necho "hakoniwa $*" >> "{calls}"\nexit 0\n',
        bindir / "uv": f'#!/bin/bash\necho "uv $*" >> "{calls}"\nexit 0\n',
        bindir / "psql": (
            "#!/bin/bash\n"
            'case "$*" in\n'
            '  *cluster_epoch*) echo "macstudio|3" ;;\n'
            f'  *schema_migrations*) cat "{mig_file}" ;;\n'
            "  *) exit 0 ;;\n"
            "esac\n"
        ),
        # 模拟 Core + 5 个子服务全部已在 launchd 加载
        bindir / "launchctl": (
            f'#!/bin/bash\necho "launchctl $*" >> "{calls}"\n'
            'if [ "$1" = print ]; then exit 0; fi\nexit 0\n'
        ),
        bindir / "curl": (
            "#!/bin/bash\n"
            'url="${@: -1}"\n'
            f'echo "curl $url" >> "{calls}"\n'
            'case "$url" in\n'
            '  *:8891/health) echo \'{"ok":true,"service":"hakoniwa-books","read_only":false}\' ;;\n'
            '  *:8892/health) echo \'{"ok":true,"service":"hakoniwa-cinema","read_only":false}\' ;;\n'
            '  *:8893/health) echo \'{"ok":true,"service":"hakoniwa-music","read_only":false}\' ;;\n'
            '  *:8894/health) echo \'{"ok":true,"service":"hakoniwa-gallery","read_only":false}\' ;;\n'
            f'  *:8895/health) grep -q broken-mail "{app}/hakoniwa/version.txt" && exit 22; echo \'{{"ok":true,"service":"hakoniwa-mail","read_only":false}}\' ;;\n'
            '  */health/deep) echo \'{"ok":true,"jobs":[],"stale":[]}\' ;;\n'
            '  */health)      echo \'{"ok":true,"service":"alife","read_only":false}\' ;;\n'
            '  */)            echo \'<html><title>箱庭</title></html>\' ;;\n'
            '  *)             exit 0 ;;\n'
            'esac\n'
        ),
    }
    for fp, body in fakes.items():
        fp.write_text(body, encoding="utf-8")
        fp.chmod(0o755)

    base_env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "PG_BIN": str(bindir),
        "HAKONIWA_UV": str(bindir / "uv"),
        "HAKONIWA_STUDIO_APP": str(app),
        "HAKONIWA_STUDIO_ENV_FILE": str(env_file),
        "HAKONIWA_STUDIO_REV_FILE": str(rev_file),
        "HAKONIWA_STUDIO_PREV_DIST_MANIFEST": str(prev_dist),
        "HAKONIWA_STUDIO_LAUNCHD_PLIST": str(plist),
        "HAKONIWA_STUDIO_LOCAL_URL": "http://127.0.0.1:8890",
        "HAKONIWA_STUDIO_PUBLIC_URL": "",
        "HAKONIWA_STUDIO_HEALTH_WAIT": "1",
    }

    # 1) 正常发布 v2：Core + 5 子服务全部 kickstart 且 :8891..8895/health 全部探活
    (wt / "hakoniwa" / "version.txt").write_text("v2\n", encoding="utf-8")
    git(wt, "add", "-A")
    git(wt, "commit", "-m", "v2")
    sha2 = git(wt, "rev-parse", "--short", "HEAD")

    calls.write_text("", encoding="utf-8")
    r2 = subprocess.run(["bash", str(APPLY_STUDIO), sha2, str(wt)], env=base_env, capture_output=True, text=True, timeout=60)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    log2 = calls.read_text(encoding="utf-8")
    for lbl in ("core", "books", "cinema", "music", "gallery", "mail"):
        assert f"launchctl kickstart -k gui/{os.getuid()}/com.hakoniwa.{lbl}" in log2, (lbl, log2)
    for port in ("8891", "8892", "8893", "8894", "8895"):
        assert f"curl http://127.0.0.1:{port}/health" in log2, (port, log2)

    # 2) 发布 v3（破坏 mail 子服务健康检查）：自动回滚到 sha2，并同步重启 Core 与全部 5 子服务后退出 11
    (wt / "hakoniwa" / "version.txt").write_text("broken-mail\n", encoding="utf-8")
    git(wt, "add", "-A")
    git(wt, "commit", "-m", "v3 broken mail")
    sha3 = git(wt, "rev-parse", "--short", "HEAD")

    calls.write_text("", encoding="utf-8")
    r3 = subprocess.run(["bash", str(APPLY_STUDIO), sha3, str(wt)], env=base_env, capture_output=True, text=True, timeout=60)
    assert r3.returncode == 11, r3.stdout + r3.stderr
    assert git(app, "rev-parse", "--short", "HEAD") == sha2
    log3 = calls.read_text(encoding="utf-8")
    # 发布 + 回滚各重启一次，每个服务均被 kickstart 2 次
    for lbl in ("core", "books", "cinema", "music", "gallery", "mail"):
        assert log3.count(f"launchctl kickstart -k gui/{os.getuid()}/com.hakoniwa.{lbl}") == 2, (lbl, log3)
