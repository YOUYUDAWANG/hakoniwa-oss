"""Step 5.5 PR 1 永久 AST 守门与解耦行为测试（Mail 拆仓前置防回潮）。

锁死以下接缝边界：
1. `gcal.py`、`gdrive.py`、`gdrive_ops.py`、`connectors_http.py`、`http_core.py` 绝不再直接导入 `mail` 或 `mail_*`；
2. `google_oauth.py` 绝不反向导入业务域（`mail*`/`gcal*`/`gdrive*`/`gphotos*`/`gallery*`）或路由层（`http_core`/`server`）；
3. `gcal.py` 绝不再手写 `mail_accounts` 裸 SQL（统一经 `google_oauth` 凭据接口读取）；
4. `mail_http.py` 绝不再寄生 `/api/connect/gmail/callback`、`/api/connect/gdrive*`、`/api/subscriptions*`、
   `/api/finance/*`、`/api/attention/rules*`、`/api/nexts/*` 这批非邮箱核心路由；
5. `google_oauth` 三方（`gmail` / `gdrive` / `gphotos`）经共享 `/api/connect/gmail/callback` 平等动态派发，
   即使卸载 `mail` 回调也不会打断 `gdrive` / `gphotos` 授权；
6. 11 组迁出路由在原路径 100% 可达；`hakoniwa calendar sync` 可独立运行；发信 `owner_only=True` 与 `mail_draft` 闸门零退化。
"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hakoniwa"

_SQL_RX = re.compile(r"\b(?:SELECT|FROM|INSERT|UPDATE|DELETE|JOIN|TO_REGCLASS)\b", re.I)

_EXTRACTED_ROUTE_PREFIXES = (
    "/api/connect/gmail/callback",
    "/api/connect/gdrive",
    "/api/subscriptions",
    "/api/finance/",
    "/api/attention/rules",
    "/api/nexts/",
)


def _imported_internal_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name.startswith("hakoniwa."):
                    found.add(name.removeprefix("hakoniwa.").split(".")[0])
                else:
                    found.add(name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                if mod:
                    found.add(mod.split(".")[0])
                else:
                    for alias in node.names:
                        found.add(alias.name.split(".")[0])
            elif mod.startswith("hakoniwa."):
                found.add(mod.removeprefix("hakoniwa.").split(".")[0])
            elif mod == "hakoniwa":
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
    return found


def _raw_sql_hits(py_path: Path, tokens: tuple[str, ...]) -> list[str]:
    src = py_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(py_path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _SQL_RX.search(node.value)
        and any(tok in node.value for tok in tokens)
    ]


def _string_route_literals(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if fn_name == "Route" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                out.add(node.args[0].value)
    return out


# ---------- 1. 永久 AST 守门 ----------

def test_core_google_and_http_modules_do_not_import_mail():
    for rel in ("gcal.py", "gdrive.py", "gdrive_ops.py", "connectors_http.py", "http_core.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(m for m in mods if m == "mail" or m.startswith("mail_") or m == "mailbox")
        assert not bad, f"hakoniwa/{rel} 禁止直接导入 Mail 模块：{bad}"
        assert "google_oauth" in mods, f"hakoniwa/{rel} 应改由 google_oauth 获取共享原语"


def test_google_oauth_remains_pure_leaf_without_domain_or_http_imports():
    mods = _imported_internal_modules(PKG / "google_oauth.py")
    bad = sorted(
        m for m in mods
        if m in ("mail", "mailbox", "gcal", "gdrive", "gphotos", "gallery_sources", "http_core", "server")
        or m.startswith(("mail_", "gcal_", "gdrive_", "gphotos_", "gallery_"))
    )
    assert not bad, f"hakoniwa/google_oauth.py 必须零业务域/路由层导入：{bad}"


def test_gcal_has_no_raw_mail_accounts_sql():
    hits = _raw_sql_hits(PKG / "gcal.py", ("mail_accounts",))
    assert not hits, f"hakoniwa/gcal.py 不允许手写 mail_accounts 裸 SQL，应走 google_oauth 凭据接口：{hits}"


def test_server_does_not_import_google_http_from_mail_http():
    src = (PKG / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="hakoniwa/server.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("mail_http"):
            names = [a.name for a in node.names]
            assert "_google_http" not in names, f"server.py 禁止再从 mail_http 导入 _google_http：{names}"


def test_mail_http_has_no_parasitic_routes_or_non_mail_imports():
    mods = _imported_internal_modules(PKG / "mail_http.py")
    bad_mods = sorted(m for m in mods if m in ("gdrive", "finance", "nexts", "attention", "gphotos", "gallery_sources"))
    assert not bad_mods, f"hakoniwa/mail_http.py 不允许再导入非邮箱核心模块：{bad_mods}"

    ast_routes = _string_route_literals(PKG / "mail_http.py")
    for p in ast_routes:
        assert not any(p.startswith(px) for px in _EXTRACTED_ROUTE_PREFIXES), (
            f"hakoniwa/mail_http.py 不允许再定义非邮箱路由：{p}"
        )

    from hakoniwa import mail_http

    runtime_paths = {getattr(r, "path", "") for r in mail_http.routes()}
    for p in runtime_paths:
        assert not any(p.startswith(px) for px in _EXTRACTED_ROUTE_PREFIXES), (
            f"mail_http.routes() 仍包含应剥离的非邮箱路由：{p}"
        )


def test_all_extracted_routes_mounted_in_core_with_original_paths():
    from hakoniwa import butler_http, config, connectors_http, finance_http, records_http, seal, server

    conn_paths = {getattr(r, "path", "") for r in connectors_http.routes()}
    fin_paths = {getattr(r, "path", "") for r in finance_http.routes()}
    butler_paths = {getattr(r, "path", "") for r in butler_http.routes()}
    rec_paths = {getattr(r, "path", "") for r in records_http.routes()}

    assert {"/api/connect/gmail/callback", "/api/connect/gdrive/start", "/api/connect/gdrive"} <= conn_paths
    assert {
        "/api/subscriptions",
        "/api/subscriptions/manual",
        "/api/subscriptions/mute",
        "/api/finance/import",
        "/api/finance/sync-charges",
    } <= fin_paths
    assert {"/api/attention/rules", "/api/attention/rules/{rule_id:int}"} <= butler_paths
    assert {"/api/nexts/{fact_id:int}/draft", "/api/nexts/{fact_id:int}/close"} <= rec_paths

    s = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=seal.new_key(),
    )
    app = server.build_app(s)
    app_paths = {getattr(r, "path", "") for r in app.routes}
    expected_all = {
        "/api/connect/gmail/start",
        "/api/connect/gmail/callback",
        "/api/connect/gdrive/start",
        "/api/connect/gdrive",
        "/api/connect/gphotos/start",
        "/api/connect/gphotos",
        "/api/subscriptions",
        "/api/subscriptions/manual",
        "/api/subscriptions/mute",
        "/api/finance/import",
        "/api/finance/sync-charges",
        "/api/attention/rules",
        "/api/attention/rules/{rule_id:int}",
        "/api/nexts/{fact_id:int}/draft",
        "/api/nexts/{fact_id:int}/close",
    }
    missing = expected_all - app_paths
    assert not missing, f"核心 app 缺失迁出路由：{sorted(missing)}"


# ---------- 2. 三方 Google OAuth 回调分发与迁出路由实时行为测试 ----------


def test_google_oauth_three_way_callback_dispatch_and_extracted_routes_http(
    settings, fresh_schema, clean, monkeypatch,
):
    """验证 /api/connect/gmail/callback 平等派发给 gmail/gdrive/gphotos，且卸载 gmail 不影响 gdrive/gphotos；同时验证迁出路由原路径可达。"""
    from hakoniwa import auth as auth_mod, gdrive, google_oauth, gphotos, mail, mail_http, server

    assert google_oauth.get_callback_handler(mail.PROVIDER) is not None
    assert google_oauth.get_callback_handler(gdrive.PROVIDER) is not None
    assert google_oauth.get_callback_handler(gphotos.PROVIDER) is not None

    def _google_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(google_oauth.TOKEN_URL):
            body = parse_qs(req.content.decode())
            if (body.get("grant_type") or [""])[0] == "refresh_token":
                return httpx.Response(200, json={"access_token": "tok-refreshed", "expires_in": 3600})
            code = (body.get("code") or [""])[0]
            if code == "code-gmail":
                return httpx.Response(200, json={
                    "access_token": "tok-gmail",
                    "refresh_token": "rt-gmail",
                    "scope": f"{mail.SCOPE} {mail.SEND_SCOPE}",
                })
            if code == "code-gdrive":
                return httpx.Response(200, json={
                    "access_token": "tok-gdrive",
                    "refresh_token": "rt-gdrive",
                    "scope": gdrive.SCOPE_FULL,
                })
            if code == "code-gphotos":
                return httpx.Response(200, json={
                    "access_token": "tok-gphotos",
                    "refresh_token": "rt-gphotos",
                    "scope": gphotos.SCOPE,
                })
        if "/gmail/v1/users/me/profile" in url:
            return httpx.Response(200, json={"emailAddress": "p1.gmail@example.com"})
        if "/drive/v3/about" in url:
            return httpx.Response(200, json={"user": {"emailAddress": "p1.drive@example.com"}})
        if req.url.path.endswith("/albums") and req.method == "POST":
            return httpx.Response(200, json={"id": "alb-p1", "title": "箱庭"})
        if req.url.path.endswith("/albums") and req.method == "GET":
            return httpx.Response(200, json={"albums": [{"id": "alb-p1", "title": "箱庭"}]})
        return httpx.Response(404, json={"error": "unexpected"})

    app = server.build_app(settings)
    spawned: list[Any] = []

    with TestClient(app, base_url="http://testserver") as tc:
        server.state.google_transport = httpx.MockTransport(_google_handler)
        monkeypatch.setattr(server.state.brain, "spawn", lambda fn: spawned.append(fn))

        async def _owner_principal(*args, **kwargs):
            return auth_mod.Principal(kind="owner", name="owner@example.com", scopes=frozenset(auth_mod.SCOPES), via="cookie")

        monkeypatch.setattr(server.state.auth, "principal", _owner_principal)
        hdrs = {"Origin": settings.origin}

        # 配置共享 Google OAuth 客户端
        r_cfg = tc.post(
            "/api/mail/config",
            json={"client_id": "123456-mailp1.apps.googleusercontent.com", "client_secret": "sec-p1"},
            headers=hdrs,
        )
        assert r_cfg.status_code == 200

        # 1) Gmail start + callback
        r_gs = tc.get("/api/connect/gmail/start", follow_redirects=False)
        assert r_gs.status_code == 302
        st_gmail = parse_qs(urlparse(r_gs.headers["location"]).query)["state"][0]
        r_gc = tc.get(f"/api/connect/gmail/callback?code=code-gmail&state={st_gmail}", follow_redirects=False)
        assert r_gc.status_code == 302
        assert r_gc.headers["location"] == "/#/settings?mail=ok"
        assert len(spawned) == 1

        # 2) 模拟拆出 mail_http（卸载 gmail 回调）后，gdrive 与 gphotos 回调依然 100% 正常派发
        mail_http.unregister_oauth_callback()
        try:
            r_ds = tc.get("/api/connect/gdrive/start", follow_redirects=False)
            assert r_ds.status_code == 302
            st_drive = parse_qs(urlparse(r_ds.headers["location"]).query)["state"][0]
            r_dc = tc.get(f"/api/connect/gmail/callback?code=code-gdrive&state={st_drive}", follow_redirects=False)
            assert r_dc.status_code == 200
            assert "p1.drive@example.com" in r_dc.text

            r_ps = tc.get("/api/connect/gphotos/start", follow_redirects=False)
            assert r_ps.status_code == 302
            st_photos = parse_qs(urlparse(r_ps.headers["location"]).query)["state"][0]
            r_pc = tc.get(f"/api/connect/gmail/callback?code=code-gphotos&state={st_photos}", follow_redirects=False)
            assert r_pc.status_code == 200
            assert "谷歌相册连上了" in r_pc.text
        finally:
            mail_http.register_oauth_callback()

        # 3) 验证迁出的非邮箱路由原路径全部可达且行为不变
        assert tc.get("/api/connect/gdrive").status_code == 200
        assert tc.get("/api/subscriptions").status_code == 200

        r_sub = tc.post(
            "/api/subscriptions/manual",
            json={"service": "Cloudflare", "amount": 10, "currency": "USD", "period": "month"},
            headers=hdrs,
        )
        assert r_sub.status_code == 200
        sub_key = r_sub.json()["subscription"]["sub_key"]

        r_mute = tc.post("/api/subscriptions/mute", json={"sub_key": sub_key}, headers=hdrs)
        assert r_mute.status_code == 200

        r_rule = tc.post(
            "/api/attention/rules",
            json={"kind": "mute", "scope": "mail", "sender_domain": "promo.example.com", "note": "test"},
            headers=hdrs,
        )
        assert r_rule.status_code == 200
        rid = r_rule.json()["rule"]["id"]
        assert tc.get("/api/attention/rules").status_code == 200
        assert tc.delete(f"/api/attention/rules/{rid}", headers=hdrs).status_code == 200

        r_fin_imp = tc.post("/api/finance/import", json={"csv": ""}, headers=hdrs)
        assert r_fin_imp.status_code == 400
        r_fin_sync = tc.post("/api/finance/sync-charges", json={}, headers=hdrs)
        assert r_fin_sync.status_code == 200

        r_nd = tc.post("/api/nexts/1/draft", json={"note": ""}, headers=hdrs)
        assert r_nd.status_code == 400
        r_nc = tc.post("/api/nexts/1/close", json={}, headers=hdrs)
        assert r_nc.status_code == 400


# ---------- 3. CLI 日历同步与邮箱同步拆离行为测试 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_cli_calendar_sync_standalone_and_mail_sync_calendar_toggle(
    pool, clean, settings, monkeypatch, capsys,
):
    from hakoniwa import cli, gcal, mail, mailbox

    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    calls: list[str] = []

    async def _fake_gcal_sync(p, sealer, http):
        calls.append("gcal")
        return {"reminders": 0}

    async def _fake_mail_sync(p, sealer, brain):
        calls.append("mail")
        return {"synced": {}, "extracted": {"done": 0}}

    async def _fake_flush(http, conn, sealer):
        calls.append("flush")
        return []

    monkeypatch.setattr(gcal, "sync", _fake_gcal_sync)
    monkeypatch.setattr(mail, "sync_and_extract", _fake_mail_sync)
    monkeypatch.setattr(mailbox, "flush_due_queued", _fake_flush)

    # 1) hakoniwa calendar sync 仅跑日历，不触发收信与发件箱
    await cli.calendar_sync(argparse.Namespace())
    assert calls == ["gcal"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT updated_at FROM settings WHERE key = 'heartbeat.calendar'") is not None
        assert await conn.fetchval("SELECT updated_at FROM settings WHERE key = 'heartbeat.mail'") is None

    # 2) hakoniwa mail sync --no-calendar 仅跑发件箱与收信，不触发日历
    calls.clear()
    await cli.mail_sync(argparse.Namespace(with_calendar=False))
    assert calls == ["flush", "mail"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT updated_at FROM settings WHERE key = 'heartbeat.mail'") is not None

    # 3) hakoniwa mail sync 默认兼容（无参 Namespace）同时跑日历与收信
    calls.clear()
    await cli.mail_sync(argparse.Namespace())
    assert calls == ["flush", "gcal", "mail"]
    capsys.readouterr()


def test_cli_parser_registers_calendar_sync_and_mail_calendar_flags(monkeypatch):
    import asyncio
    import sys
    from hakoniwa import cli

    captured: list[tuple[Any, Any]] = []
    real_run = asyncio.run

    monkeypatch.setattr(cli.asyncio, "run", lambda coro: real_run(coro))

    for argv, expected_fn, expected_cal in (
        (["hakoniwa", "calendar", "sync"], cli.calendar_sync, None),
        (["hakoniwa", "mail", "sync"], cli.mail_sync, True),
        (["hakoniwa", "mail", "sync", "--no-calendar"], cli.mail_sync, False),
        (["hakoniwa", "mail", "sync", "--with-calendar"], cli.mail_sync, True),
    ):
        orig_fn = expected_fn

        async def _capture(a, _orig=orig_fn):
            captured.append((_orig, getattr(a, "with_calendar", None)))

        monkeypatch.setattr(cli, orig_fn.__name__, _capture)
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()
        # restore for next loop iteration
        monkeypatch.setattr(cli, orig_fn.__name__, orig_fn)

    assert len(captured) == 4
    assert captured[0] == (cli.calendar_sync, None)
    assert captured[1] == (cli.mail_sync, True)
    assert captured[2] == (cli.mail_sync, False)
    assert captured[3] == (cli.mail_sync, True)


# ---------- 4. 发信 owner_only=True 与 mail_draft 安全闸门零退化 ----------

def test_send_owner_only_and_mail_draft_safety_gates_preserved(
    settings, fresh_schema, clean, monkeypatch,
):
    from hakoniwa import auth as auth_mod, mcp_tools, seal, server

    # MCP 永不暴露 mail_send，但保留 mail_draft
    mcp_tool_names = set(mcp_tools.mcp._tool_manager._tools.keys())  # noqa: SLF001
    assert "mail_draft" in mcp_tool_names
    assert "mail_send" not in mcp_tool_names
    assert not any("send" in name and "mail" in name for name in mcp_tool_names)

    app = server.build_app(settings)
    import asyncio
    import asyncpg

    sealer = seal.Sealer(settings.seal_key.get_secret_value())

    async def _seed_acct():
        conn = await asyncpg.connect(settings.dsn)
        try:
            await conn.execute(
                """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by)
                   VALUES ('owner@example.com', 'gmail', $1,
                           'https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send',
                           'owner')""",
                sealer.seal("rt-seed"),
            )
        finally:
            await conn.close()

    asyncio.run(_seed_acct())

    with TestClient(app, base_url="http://testserver") as tc:

        # 模拟带 mail + write + sealed 权限的非本人 API Key
        async def _agent_key_principal(*args, **kwargs):
            return auth_mod.Principal(kind="key", name="agent", scopes=frozenset({"read", "write", "mail", "sealed"}), via="key")

        monkeypatch.setattr(server.state.auth, "principal", _agent_key_principal)

        # 1) 非本人调用 POST /api/mailbox/outbox 即使传 send=True 也只能落 pending，绝不能发信或进 queued
        r_comp = tc.post(
            "/api/mailbox/outbox",
            json={"to": ["dest@example.com"], "subject": "hi", "body": "draft body", "send": True, "undo_seconds": 0},
        )
        assert r_comp.status_code == 201
        outbox_item = r_comp.json()
        assert outbox_item["status"] == "pending"
        oid = outbox_item["id"]

        # 2) 非本人调用 send / undo / flush / drafts / ics-rsvp 全部 403 拒绝（owner_only=True）
        assert tc.post(f"/api/mailbox/outbox/{oid}/send", json={}).status_code == 403
        assert tc.post(f"/api/mailbox/outbox/{oid}/undo", json={}).status_code == 403
        assert tc.post("/api/mailbox/outbox/flush", json={}).status_code == 403
        assert tc.post("/api/mailbox/drafts", json={"to": ["dest@example.com"], "subject": "x", "body": "y"}).status_code == 403
        assert tc.post("/api/mailbox/messages/m1/ics-rsvp", json={"status": "accept"}).status_code == 403


# ---------- 5. Step 5.5 PR 2 永久 AST 守门（订阅/人脉/财务/日历所有权反转 + 核心零 UPDATE mail_info） ----------

_WRITE_SQL_RX = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b", re.I)


def _write_sql_hits(py_path: Path, tables: tuple[str, ...]) -> list[str]:
    src = py_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(py_path))
    table_rx = re.compile(r"\b(?:" + "|".join(re.escape(t) for t in tables) + r")\b", re.I)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _WRITE_SQL_RX.search(node.value)
        and table_rx.search(node.value)
    ]


def test_pr2_core_modules_do_not_import_mail():
    for rel in (
        "calendar_hub.py",
        "observatory.py",
        "domain_hooks.py",
        "finance_http.py",
        "subscriptions.py",
        "finance_mail_ingest.py",
    ):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(
            m for m in mods
            if (m == "mail" or m.startswith("mail_") or m == "mailbox")
            and m not in _PR3_ALLOWED_MAIL_BRIDGES
        )
        assert not bad, f"hakoniwa/{rel} 不允许导入 Mail 模块：{bad}"


def test_pr2_mail_has_no_core_finance_or_butler_write_sql():
    mods = _imported_internal_modules(PKG / "mail.py")
    bad_mods = sorted(m for m in mods if m in ("finance", "confirm_cards", "finance_mail_ingest"))
    assert not bad_mods, f"hakoniwa/mail.py 不允许再直接导入核心财务/拍板卡模块：{bad_mods}"

    hits = _write_sql_hits(
        PKG / "mail.py",
        (
            "charges",
            "transactions",
            "butler_items",
            "manual_subscriptions",
            "subscription_mutes",
            "subscription_mail_links",
            "person_contacts",
        ),
    )
    assert not hits, f"hakoniwa/mail.py 不允许直接写核心财务/拍板卡/人脉表：{hits}"


def test_pr2_mailbox_has_no_gcal_import_or_calendar_people_raw_sql():
    mods = _imported_internal_modules(PKG / "mailbox.py")
    bad_mods = sorted(m for m in mods if m in ("gcal", "ics_recurrence"))
    assert not bad_mods, f"hakoniwa/mailbox.py 不允许导入 gcal/ics_recurrence：{bad_mods}"

    hits = _raw_sql_hits(PKG / "mailbox.py", ("calendar_events", "people"))
    assert not hits, f"hakoniwa/mailbox.py 不允许手写 calendar_events / people 裸 SQL：{hits}"


def test_pr2_core_modules_contain_no_raw_update_mail_info_sql():
    update_rx = re.compile(r"\bUPDATE\s+mail_info\b", re.I)
    for rel in ("card_actions.py", "attention.py", "jimoty.py"):
        src = (PKG / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=f"hakoniwa/{rel}")
        hits = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and update_rx.search(node.value)
        ]
        assert not hits, f"hakoniwa/{rel} 不允许手写 UPDATE mail_info 裸 SQL，应调用 mail 显式写方法：{hits}"


# ---------- 6. Step 5.5 PR 2 行为与降级回归测试 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_pr2_subscriptions_and_person_contacts_migration_equivalence(pool, clean, settings):
    from datetime import date
    from hakoniwa import domains, mail, seal, subscriptions

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 12, 16)

    async with pool.acquire() as conn:
        # 1) subscriptions 模块与 mail 薄转发完全等价
        row = await subscriptions.save_manual_subscription(
            conn,
            {"service": "Spotify", "amount": 980, "currency": "JPY", "period": "month", "next_renewal": "2026-12-20"},
        )
        pack_core = await subscriptions.subscriptions(conn, today_d)
        pack_compat = await mail.subscriptions(conn, today_d)
        assert pack_core == pack_compat
        assert any(s["merchant"] == "Spotify" and s["sub_key"] == row["sub_key"] for s in pack_core["subscriptions"])

        muted = await subscriptions.mute_subscription(conn, {"sub_key": row["sub_key"]})
        assert muted["ok"] is True and muted["active"] is False
        pack_after = await subscriptions.subscriptions(conn, today_d)
        assert not any(s["merchant"] == "Spotify" for s in pack_after["subscriptions"])

        # 2) person_contacts 归位 domains，且通过 mail.known_person_emails 保持兼容
        pid = await conn.fetchval(
            "INSERT INTO people(name, contact, created_by) VALUES ($1, $2, 'owner') RETURNING id",
            "Alice",
            sealer.seal("邮箱 alice@example.com / 备用 bob@example.org"),
        )
        await domains.sync_person_contacts(conn, int(pid), "邮箱 alice@example.com / 备用 bob@example.org")
        assert await domains.known_person_emails(conn, sealer) == {"alice@example.com", "bob@example.org"}
        assert await mail.known_person_emails(conn, sealer) == {"alice@example.com", "bob@example.org"}


@pytest.mark.asyncio(loop_scope="session")
async def test_pr2_finance_mail_ingest_hooks_registered_unregistered_and_redlines(pool, clean, settings):
    from datetime import date, datetime, timezone
    from decimal import Decimal
    from hakoniwa import finance_mail_ingest, mail, seal

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 12, 16)
    now_dt = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)

    # 红线 1：_l0_muted_skip 绝不误吞熟人 / 闲置平台 / 含金额账单
    mute_rule = [{"id": 1, "rule_key": "m1", "kind": "mute", "scope": "mail", "sender_domain": "example.com", "sender_email": "", "list_id": "", "source": "", "event_kind": "", "keyword": "", "shadow": False, "active": True}]
    skip_known, _, _ = mail._l0_muted_skip(  # noqa: SLF001
        mute_rule, {"friend@example.com"},
        sender="Friend <friend@example.com>", domain="example.com", list_id="", subject="hello", body="plain",
    )
    assert skip_known is False
    skip_money, _, _ = mail._l0_muted_skip(  # noqa: SLF001
        mute_rule, set(),
        sender="billing@example.com", domain="example.com", list_id="", subject="支付成功", body="金额 ¥12,800",
    )
    assert skip_money is False

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by)
               VALUES ('u@example.com', 'gmail', $1, 'https://www.googleapis.com/auth/gmail.readonly', 'owner')""",
            sealer.seal("rt"),
        )
        await conn.execute(
            """INSERT INTO mail_messages(id, account, sender, sender_domain, subject, received_at, status)
               VALUES ('m-fin-1', 'u@example.com', $1, 'shop.example.com', $2, $3, 'done')""",
            sealer.seal("shop@shop.example.com"), sealer.seal("Receipt"), now_dt,
        )
        await conn.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-01', 'owner')"
        )
        msg_row = {"id": "m-fin-1", "account": "u@example.com", "received_at": now_dt}

        # 1) 注册态：经 mail.save_charge 写入 charges，经 mail.post_extract_events 落账且统计 active charges
        res = await mail.save_charge(
            conn,
            msg_row,
            {
                "merchant": "BigStore",
                "product": "Camera Lens",
                "kind": "one_time",
                "amount": Decimal("88000"),
                "currency": "JPY",
                "period": "none",
                "charged_on": today_d,
                "next_renewal": None,
                "note": "",
                "order_ref": "ORD-PR2-1",
                "auth_stage": "final",
                "category": "购物",
                "book": "个人收支",
            },
        )
        assert res == "saved"
        ev_res = await mail.post_extract_events(conn, sealer, today_d)
        assert ev_res["tx_synced"] == 1
        st_on = await mail.status(conn, sealer, settings)
        assert st_on["charges"] == 1

        # 红线 2：remind_muted_blocks 五类永不静音
        for k in ("bill", "deadline", "school", "renewal", "charge"):
            assert finance_mail_ingest.remind_muted_blocks(k, True) is False
            assert mail.remind_muted_blocks(k, True) is False
        assert mail.remind_muted_blocks("other", True) is True

        # 2) 未注册态：平滑降级且红线仍守住
        finance_mail_ingest.unregister_mail_finance_hooks()
        try:
            assert await mail.save_charge(conn, msg_row, {"merchant": "X", "product": "", "kind": "one_time", "amount": Decimal("10"), "currency": "JPY", "period": "none", "charged_on": today_d, "next_renewal": None, "note": ""}) == "unconfigured"
            assert await mail.post_extract_events(conn, sealer, today_d) == {"tx_synced": 0, "suggestions": 0}
            st_off = await mail.status(conn, sealer, settings)
            assert st_off["charges"] == 0
            for k in ("bill", "deadline", "school", "renewal", "charge"):
                assert mail.remind_muted_blocks(k, True) is False
        finally:
            finance_mail_ingest.register_mail_finance_hooks()


@pytest.mark.asyncio(loop_scope="session")
async def test_pr2_mailbox_ics_and_contacts_hooks_registered_and_degraded(pool, clean, settings):
    from datetime import datetime, timezone
    from hakoniwa import domain_registry, domains, gcal, mailbox, seal

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    ics_text = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:pr2-ics-uid-1@example.com\r\n"
        "DTSTART:20261220T050000Z\r\n"
        "DTEND:20261220T060000Z\r\n"
        "SUMMARY:PR2 Architecture Sync\r\n"
        "ORGANIZER:mailto:host@example.com\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by)
               VALUES ('u@example.com', 'gmail', $1, 'https://www.googleapis.com/auth/gmail.readonly', 'owner')""",
            sealer.seal("rt"),
        )
        await conn.execute(
            """INSERT INTO mail_messages(id, account, sender, sender_domain, subject, received_at, status, sealed_ics)
               VALUES ('m-ics-1', 'u@example.com', $1, 'example.com', $2, $3, 'done', $4)""",
            sealer.seal("host@example.com"),
            sealer.seal("Invite"),
            datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc),
            sealer.seal(ics_text),
        )
        await conn.execute(
            "INSERT INTO people(name, contact, created_by) VALUES ($1, $2, 'owner')",
            "Ken",
            sealer.seal("ken@example.com"),
        )

        # 1) 注册态：contacts 包含 people，ICS 写回 calendar_events
        contacts_on = await mailbox.suggest_contacts(conn, sealer, q="ken", include_people=True)
        assert any(c["email"] == "ken@example.com" and c["source"] == "people" for c in contacts_on)

        insp_on = await mailbox.inspect_message_ics(conn, sealer, sealer.seal(ics_text), account_email="u@example.com")
        assert insp_on is not None and insp_on["conflict_status"] == "free"

        async with httpx.AsyncClient() as http:
            rsvp_on = await mailbox.respond_ics(http, conn, sealer, "m-ics-1", "accept", send_reply=False)
        assert rsvp_on["calendar_updated"] is True
        assert await conn.fetchval("SELECT count(*) FROM calendar_events WHERE uid = 'pr2-ics-uid-1@example.com'") == 1

        # 2) 未注册态：contacts 与 ICS 平滑降级，不报错
        gcal.unregister_mail_calendar_hooks()
        domain_registry.unregister_mail_contacts_hooks()
        try:
            contacts_off = await mailbox.suggest_contacts(conn, sealer, q="ken", include_people=True)
            assert not any(c["source"] == "people" for c in contacts_off)

            insp_off = await mailbox.inspect_message_ics(conn, sealer, sealer.seal(ics_text), account_email="u@example.com")
            assert insp_off is not None and insp_off["conflict_status"] == "unknown" and insp_off["conflicts"] == []

            async with httpx.AsyncClient() as http:
                rsvp_off = await mailbox.respond_ics(http, conn, sealer, "m-ics-1", "tentative", send_reply=False)
            assert rsvp_off["ok"] is True and rsvp_off["calendar_updated"] is False
        finally:
            gcal.register_mail_calendar_hooks()
            domain_registry.register_mail_contacts_hooks(
                domain_registry.MailContactsHooks(
                    list_people_contact_emails_fn=domains.list_people_contact_emails,
                    known_person_emails_fn=domains.known_person_emails,
                )
            )


@pytest.mark.asyncio(loop_scope="session")
async def test_pr2_explicit_mail_info_write_methods_for_card_actions_attention_and_jimoty(pool, clean, settings):
    from datetime import datetime, timedelta, timezone
    from hakoniwa import attention, jimoty, mail, seal

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by)
               VALUES ('u@example.com', 'gmail', $1, 'https://www.googleapis.com/auth/gmail.readonly', 'owner')""",
            sealer.seal("rt"),
        )
        # Seed 1: card_actions reopen_info_done
        await conn.execute(
            """INSERT INTO mail_messages(id, account, sender, sender_domain, subject, received_at, status)
               VALUES ('m-reopen-1', 'u@example.com', $1, 'example.com', $2, $3, 'done')""",
            sealer.seal("a@example.com"), sealer.seal("Action"), t0,
        )
        await conn.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, done_at)
               VALUES ('m-reopen-1', 'u@example.com', $1, $2, 'example.com', 'work', $3, $4, true, now())""",
            t0, sealer.seal("a@example.com"), sealer.seal("sum"), sealer.seal("act"),
        )
        reopened = await mail.reopen_info_done(conn, ["m-reopen-1"])
        assert reopened == 1
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-reopen-1'") is None

        # Seed 2: jimoty collapse & close via MailInfoWriter
        pref = "jmty:post:pr2demo01"
        for mid, ts in (("m-jmty-1", t0), ("m-jmty-2", t0 + timedelta(minutes=5))):
            await conn.execute(
                """INSERT INTO mail_messages(id, account, thread_id, sender, sender_domain, subject, received_at, status)
                   VALUES ($1, 'u@example.com', 'th-j', $2, 'jmty.jp', $3, $4, 'done')""",
                mid, sealer.seal("info@example.com"), sealer.seal("新着メッセージ"), ts,
            )
            await conn.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, order_ref)
                   VALUES ($1, 'u@example.com', $2, $3, 'jmty.jp', 'notice', $4, $5, true, $6)""",
                mid, ts, sealer.seal("info@example.com"), sealer.seal("s"), sealer.seal("a"), pref,
            )
        await jimoty.collapse_older_post_todos(conn, pref, "m-jmty-2", t0 + timedelta(minutes=5))
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-jmty-1'") is not None
        assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-jmty-2'") is None

        closed_ids, closed_tids = await jimoty.close_linked_mail_todos(
            conn, sealer, post_ref=pref, cutoff=t0 + timedelta(minutes=10),
        )
        assert closed_ids == ["m-jmty-2"] and closed_tids == ["th-j"]

        # Seed 3: attention suppress_info_action via MailInfoWriter
        await mail.suppress_info_action(conn, "m-reopen-1")
        row_sup = await conn.fetchrow("SELECT needs_action, important, action_kind FROM mail_info WHERE message_id = 'm-reopen-1'")
        assert row_sup["needs_action"] is False and row_sup["important"] is False and row_sup["action_kind"] == "none"
        assert attention is not None


# ---------- 7. Step 5.5 PR 3：核心只读投影层 mail_projection + 叶子文本原语 + 全面 AST 守门 ----------

_PR3_ALLOWED_MAIL_BRIDGES = frozenset({"mail_text_utils", "mail_projection"})
_PR3_MAIL_TABLES = ("mail_messages", "mail_info", "mail_outbox", "mail_accounts")
_PR3_CORE_MODULES = (
    "private_ai.py",
    "attention.py",
    "sense_distill.py",
    "desk_pack.py",
    "app_insights.py",
    "commitment_miner.py",
    "nijika_mcp.py",
    "cellar.py",
    "matter_hub.py",
    "living_desk.py",
    "chat_bridge_runtime.py",
    "day_techo_analytics.py",
    "review_analysis.py",
    "insight.py",
    "jobs_registry.py",
    "data_sources.py",
    "finance.py",
    "yahoo_mail_ledger.py",
    "event_coalescer.py",
    "finance_http.py",
    "space_bootstrap.py",
    "nijika_bridge.py",
)


def test_pr3_mail_text_utils_and_mail_projection_boundaries():
    text_mods = _imported_internal_modules(PKG / "mail_text_utils.py")
    assert "asyncpg" not in text_mods
    bad_text = sorted(m for m in text_mods if m == "mail" or m == "mailbox" or m.startswith("mail_"))
    assert not bad_text, f"hakoniwa/mail_text_utils.py 必须零 mail* 导入：{bad_text}"
    assert not _raw_sql_hits(PKG / "mail_text_utils.py", _PR3_MAIL_TABLES)

    proj_mods = _imported_internal_modules(PKG / "mail_projection.py")
    bad_proj = sorted(m for m in proj_mods if m == "mail" or m == "mailbox" or m.startswith("mail_"))
    assert not bad_proj, f"hakoniwa/mail_projection.py 必须零 mail*/mailbox 导入：{bad_proj}"


def test_pr3_core_modules_have_no_direct_mail_imports_or_raw_sql():
    for rel in _PR3_CORE_MODULES:
        path = PKG / rel
        mods = _imported_internal_modules(path)
        bad_mods = sorted(
            m for m in mods
            if (m == "mail" or m == "mailbox" or m.startswith("mail_"))
            and m not in _PR3_ALLOWED_MAIL_BRIDGES
        )
        assert not bad_mods, f"hakoniwa/{rel} 禁止直接导入邮箱域模块（仅允许 mail_text_utils / mail_projection）：{bad_mods}"

        sql_hits = _raw_sql_hits(path, _PR3_MAIL_TABLES)
        assert not sql_hits, f"hakoniwa/{rel} 禁止手写 mail_* 裸 SQL（统一走 mail_projection）：{sql_hits}"


def test_pr3_mail_text_utils_leaf_helpers():
    from hakoniwa import mail, mail_text_utils

    assert mail.redact_links is mail_text_utils.redact_links
    assert mail.extract_order_ref is mail_text_utils.extract_order_ref
    long_url = "https://example.com/" + "a" * 80
    assert mail_text_utils.redact_links(f"click {long_url} now") == "click [链接] now"
    assert mail_text_utils.extract_order_ref("Mercari 商品 m12345678901 已发货") == "m12345678901"
    assert mail_text_utils.extract_order_ref("Amazon 订单 123-4567890-1234567") == "123-4567890-1234567"
    assert mail_text_utils.extract_mercari_shops_order_refs("order_AbCd123456 确认") == ["order_AbCd123456"]


@pytest.mark.asyncio(loop_scope="session")
async def test_pr3_mail_projection_registered_and_degraded_states(pool, clean, settings):
    from datetime import date, datetime, timezone
    from hakoniwa import data_sources, domain_registry, jobs_registry, mail, mail_projection, mailbox, mail_search, seal

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by, last_sync, needs_reauth)
               VALUES ('p3@example.com', 'gmail', $1, 'https://www.googleapis.com/auth/gmail.readonly', 'owner', now(), false),
                      ('broken@example.com', 'gmail', $1, 'https://www.googleapis.com/auth/gmail.readonly', 'owner', now(), true)""",
            sealer.seal("rt"),
        )
        await conn.execute(
            """INSERT INTO mail_messages(id, account, thread_id, sender, sender_domain, subject, received_at, status, unread)
               VALUES ('m-p3-1', 'p3@example.com', 'th-p3', $1, 'example.com', $2, $3, 'new', true)""",
            sealer.seal("alice@example.com"), sealer.seal("Need reply"), t0,
        )
        await conn.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important, order_ref)
               VALUES ('m-p3-1', 'p3@example.com', $1, $2, 'example.com', 'work', $3, $4, true, true, 'ORD-P3-1')""",
            t0, sealer.seal("alice@example.com"), sealer.seal("重要待办"), sealer.seal("回复确认"),
        )
        await conn.execute(
            """INSERT INTO mail_outbox(account, to_addrs, subject, body, status, created_by)
               VALUES ('p3@example.com', ARRAY[$1], $2, $3, 'pending', 'agent')""",
            sealer.seal("alice@example.com"), sealer.seal("Re: Need reply"), sealer.seal("收到"),
        )

        # 1) 注册态全链路可用
        summary = await mail_projection.today_summary(conn, sealer, date(2026, 12, 16))
        assert len(summary["todo"]) == 1
        assert len(summary["pending"]) == 1
        assert [r["email"] for r in summary["reauth"]] == ["broken@example.com"]
        assert await mail_projection.count_mail_status(conn) == {"accounts": 2, "pending": 1}
        assert await mail_projection.count_unread_messages(conn) == 1
        assert await mail_projection.list_reauth_account_emails(conn) == ["broken@example.com"]
        msg_row, info_row = await mail_projection.fetch_message_detail(conn, "m-p3-1")
        assert msg_row is not None and info_row is not None and info_row["order_ref"] == "ORD-P3-1"
        h_on = await jobs_registry.health(conn, {})
        assert "mail" in h_on["expected"] and h_on["mail_reauth"] == 1
        mail_src = next(s for s in data_sources.SOURCES if s.key == "mail")
        assert mail_src.latest_sql == "" and mail_src.latest_fn is not None
        assert await mail_src.latest_fn(conn) is not None

        # 2) 未注册/拆仓降级态平滑返回空结构，不抛错
        domain_registry.unregister_mail_projection_provider()
        jobs_registry.register_mail_health_probe(None)
        domain_registry.unregister_source_probe("mail")
        try:
            assert await mail_projection.info(conn, sealer) == []
            assert await mail_projection.info_today(conn, sealer, date(2026, 12, 16)) == {
                "todo": [], "todo_total": 0, "todo_more": 0,
            }
            assert await mail_projection.todo_groups(conn, sealer, date(2026, 12, 16)) == []
            assert await mail_projection.mailbox_today(conn, sealer) == {"pending": [], "unsure": [], "reauth": []}
            assert await mail_projection.outbox(conn, sealer) == {"pending": [], "drafts": [], "queued": [], "recent": []}
            assert await mail_projection.search_indexed_candidates(conn, sealer, "reply") == ([], False)
            h_off = await jobs_registry.health(conn, {})
            assert "mail" not in h_off["expected"] and h_off["mail_reauth"] == 0
            assert await mail_src.latest_fn(conn) is None
        finally:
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


@pytest.mark.asyncio(loop_scope="session")
async def test_pr3_finance_sync_charges_and_mark_dups_via_projection(pool, clean, settings):
    from datetime import date, datetime, timedelta, timezone
    from decimal import Decimal
    from hakoniwa import finance, seal

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=2)

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-12-01', 'test')"
        )
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by)
               VALUES ('fin@example.com', 'gmail', $1, 'https://www.googleapis.com/auth/gmail.readonly', 'owner')""",
            sealer.seal("rt"),
        )
        # 1) 同一 order_ref 的预授权（t0）与确定金额（t1）：sync_charges 经 mail_projection.fetch_message_received_map 保留后到账的那笔
        for mid, ts in (("m-fin-auth", t0), ("m-fin-settle", t1)):
            await conn.execute(
                """INSERT INTO mail_messages(id, account, sender, sender_domain, subject, received_at, status)
                   VALUES ($1, 'fin@example.com', $2, 'mercari.jp', $3, $4, 'done')""",
                mid, sealer.seal("card@example.com"), sealer.seal("メルカード利用"), ts,
            )
        await conn.execute(
            """INSERT INTO charges(message_id, account, merchant, product, amount, currency, charged_on, kind, order_ref)
               VALUES ('m-fin-auth', 'fin@example.com', 'Soda Shop', 'auth', 44800, 'JPY', $1, 'one_time', 'TX-9988'),
                      ('m-fin-settle', 'fin@example.com', 'Soda Shop', 'settled', 42300, 'JPY', $1, 'one_time', 'TX-9988')""",
            date(2026, 12, 16),
        )
        res = await finance.sync_charges(conn, sealer, "test")
        assert res["imported"] == 1
        kept_amt = await conn.fetchval("SELECT amount FROM transactions WHERE source = 'mail' AND dup_of IS NULL")
        assert Decimal(str(kept_amt)) == Decimal("42300")

        # 2) 发卡行通知（smbc-card.com）与同日商家收据（cafe.example.com）：mark_dups 经 mail_projection.fetch_mail_dedup_meta_map 标重
        await conn.execute(
            """INSERT INTO mail_messages(id, account, sender, sender_domain, subject, received_at, status)
               VALUES ('m-card-1', 'fin@example.com', $1, 'smbc-card.com', $2, $3, 'done'),
                      ('m-shop-1', 'fin@example.com', $4, 'cafe.example.com', $5, $6, 'done')""",
            sealer.seal("info@example.com"), sealer.seal("カード利用"), t0,
            sealer.seal("receipt@cafe.example.com"), sealer.seal("领収书"), t1,
        )
        await conn.execute(
            """INSERT INTO charges(message_id, account, merchant, product, amount, currency, charged_on, kind)
               VALUES ('m-card-1', 'fin@example.com', 'Blue Bottle', 'card', 650, 'JPY', $1, 'one_time'),
                      ('m-shop-1', 'fin@example.com', 'Blue Bottle', 'latte', 650, 'JPY', $1, 'one_time')""",
            date(2026, 12, 16),
        )
        await finance.sync_charges(conn, sealer, "test")
        dups = await conn.fetch("SELECT merchant, dup_of FROM transactions WHERE merchant = 'Blue Bottle' ORDER BY id")
        assert len(dups) == 2
        assert sum(1 for r in dups if r["dup_of"] is not None) == 1



# ---------- 8. Step 5.5 PR 4：双模 mail_runtime_adapter + 独立 mail_app + mount_mail_in_core + 外发安全铁闸 ----------

_PR4_ALLOWED_ADAPTER_BRIDGES = frozenset({"mail_runtime_adapter", "mail_projection", "mail_text_utils"})
_PR4_FORBIDDEN_SQL_TABLES = (
    "mail_info",
    "mail_threads",
    "mail_sender_routes",
    "mail_messages",
    "mail_outbox",
    "mail_accounts",
)


def test_pr4_mcp_tools_card_actions_and_butler_http_have_zero_direct_mail_imports_or_raw_sql():
    for rel in ("mcp_tools.py", "card_actions.py", "butler_http.py"):
        path = PKG / rel
        mods = _imported_internal_modules(path)
        bad_mods = sorted(
            m for m in mods
            if (m == "mail" or m == "mailbox" or m.startswith("mail_"))
            and m not in _PR4_ALLOWED_ADAPTER_BRIDGES
        )
        assert not bad_mods, f"hakoniwa/{rel} 禁止直接导入邮箱域模块（仅允许 adapter/projection）：{bad_mods}"

        sql_hits = _raw_sql_hits(path, _PR4_FORBIDDEN_SQL_TABLES)
        assert not sql_hits, f"hakoniwa/{rel} 禁止保留邮箱表裸 SQL（必须走 mail_runtime_adapter / mail_projection）：{sql_hits}"

    assert "mail_runtime_adapter" in _imported_internal_modules(PKG / "mcp_tools.py")
    assert "mail_runtime_adapter" in _imported_internal_modules(PKG / "card_actions.py")


def test_pr4_mail_app_security_redlines_zero_internal_send_and_mount_toggle():
    """验证：
    1. create_mail_app() 路由表绝不含任何 /internal/mail/*send* / *flush* / *queue* 端点；
    2. mount_mail_in_core=True（默认）保持现网零变化；False 时核心彻底卸载全部 /api/mail*、/api/mailbox*、/api/connect/gmail/start；
    3. 独立 mail_app 承接 /health、全部 /internal/mail/* 与全部纯邮箱外部路由（发信仍严格 owner_only=True）。
    """
    from hakoniwa import config, mail_app, seal, server

    valid_key = seal.new_key()
    s_default = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
    )
    assert s_default.mount_mail_in_core is True
    assert s_default.mail_internal_url == ""
    assert s_default.mail_internal_token == ""

    core_default = server.build_app(s_default)
    default_paths = {getattr(r, "path", "") for r in core_default.routes}
    assert "/api/mail" in default_paths
    assert "/api/mailbox" in default_paths
    assert "/api/mailbox/outbox/{outbox_id:int}/send" in default_paths
    assert "/api/connect/gmail/start" in default_paths

    s_detached = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
        mount_mail_in_core=False,
    )
    core_detached = server.build_app(s_detached)
    detached_mail_paths = sorted(
        p for r in core_detached.routes
        if (p := getattr(r, "path", "")).startswith(("/api/mail", "/api/mailbox", "/api/connect/gmail/start"))
    )
    assert not detached_mail_paths, f"mount_mail_in_core=False 时核心不应挂载邮箱路由：{detached_mail_paths}"
    # 公共 OAuth 回调 /api/connect/gmail/callback 仍归属核心 connectors_http，不随邮箱卸载而丢失
    detached_all = {getattr(r, "path", "") for r in core_detached.routes}
    assert "/api/connect/gmail/callback" in detached_all

    standalone = mail_app.create_mail_app(s_detached, internal_token="tok-mail-check")
    standalone_paths = {getattr(r, "path", "") for r in standalone.routes}
    assert "/health" in standalone_paths
    internal_paths = sorted(p for p in standalone_paths if p.startswith("/internal/mail"))
    assert internal_paths == [
        "/internal/mail/cache/invalidate",
        "/internal/mail/card-action",
        "/internal/mail/mcp-op",
        "/internal/mail/projection",
        "/internal/mail/threads/sync",
    ]
    # 绝对红线：/internal/mail/* 绝不允许暴露任何 send / flush / queue 端点
    for p in internal_paths:
        low = p.lower()
        assert "send" not in low and "flush" not in low and "queue" not in low, f"违背外发安全红线：{p}"

    # 真实发信只存在于面向主人的外部路由
    assert "/api/mailbox/outbox/{outbox_id:int}/send" in standalone_paths
    assert "/api/mailbox/outbox/{outbox_id:int}/undo" in standalone_paths
    assert "/api/mailbox/outbox/flush" in standalone_paths


@pytest.mark.asyncio(loop_scope="session")
async def test_pr4_mail_app_internal_token_guard_and_forbidden_send_ops(pool, clean, settings):
    """校验全部 /internal/mail/* 内部端点：未配置拒 403、缺头拒 401、错令牌拒 403，且 mcp-op 严拒任何 send/flush 操作。"""
    from hakoniwa import mail_app, seal

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    endpoints = (
        ("/internal/mail/mcp-op", {"op": "info", "principal": {"kind": "owner", "name": "o", "scopes": ["mail"]}}),
        ("/internal/mail/card-action", {"kind": "check_done", "ids": ["m1"]}),
        ("/internal/mail/projection", {"kind": "today"}),
        ("/internal/mail/threads/sync", {}),
        ("/internal/mail/cache/invalidate", {}),
    )

    # 1) 未配置令牌 -> 全部 403 internal_token_not_configured
    app_no_tok = mail_app.create_mail_app(settings, internal_token="", pool=pool, sealer=sealer, start_realtime=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_no_tok), base_url="http://mail.internal") as ac:
        r_h = await ac.get("/health")
        assert r_h.status_code == 200 and r_h.json()["ok"] is True and r_h.json()["service"] == "hakoniwa-mail"
        for ep, payload in endpoints:
            r = await ac.post(ep, json=payload)
            assert r.status_code == 403 and r.json()["error"] == "internal_token_not_configured", (ep, r.text)

    # 2) 配置令牌后：缺头 -> 401，错令牌 -> 403，合法令牌但企图调用 send/queue_send/flush -> 403 forbidden
    app_tok = mail_app.create_mail_app(settings, internal_token="secret-mail-tok", pool=pool, sealer=sealer, start_realtime=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_tok), base_url="http://mail.internal") as ac:
        for ep, payload in endpoints:
            r_miss = await ac.post(ep, json=payload)
            assert r_miss.status_code == 401 and r_miss.json()["error"] == "internal_unauthorized", (ep, r_miss.text)
            r_bad = await ac.post(ep, json=payload, headers={mail_app.INTERNAL_TOKEN_HEADER: "wrong-tok"})
            assert r_bad.status_code == 403 and r_bad.json()["error"] == "internal_forbidden", (ep, r_bad.text)

        for bad_op in ("send", "mail_send", "queue_send", "flush", "flush_due_queued"):
            r_send = await ac.post(
                "/internal/mail/mcp-op",
                json={
                    "op": bad_op,
                    "principal": {"kind": "owner", "name": "owner", "scopes": ["read", "write", "mail", "sealed"]},
                    "params": {"outbox_id": 1},
                },
                headers={mail_app.INTERNAL_TOKEN_HEADER: "secret-mail-tok"},
            )
            assert r_send.status_code == 403 and r_send.json()["error"] == "forbidden", (bad_op, r_send.text)


@pytest.mark.asyncio(loop_scope="session")
async def test_pr4_dual_mode_e2e_mcp_card_actions_projection_and_graceful_degradation(
    pool, clean, settings, monkeypatch,
):
    """双模端到端回归：进程内直调 vs create_mail_app() 独立 ASGI HTTP 模式（覆盖 mcp-op、card-action、
    projection、threads/sync、cache/invalidate、trusted_input=False 防注入与不可达优雅降级）。"""
    from datetime import date, datetime, timezone
    from hakoniwa import (
        auth as auth_mod,
        card_actions,
        domain_registry,
        jobs_registry,
        mail,
        mail_app,
        mail_projection,
        mail_runtime_adapter,
        mail_search,
        mailbox,
        seal,
        server,
    )

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
    today_d = date(2026, 12, 16)

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by, last_sync, needs_reauth)
               VALUES ('p4@example.com', 'gmail', $1,
                       'https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send',
                       'owner', now(), false)""",
            sealer.seal("rt-p4"),
        )
        await conn.execute(
            """INSERT INTO mail_messages(id, account, thread_id, sender, sender_domain, subject, received_at, status, unread, body, sealed_body)
               VALUES ('m-p4-1', 'p4@example.com', 'th-p4-1', $1, 'acme.jp', $2, $3, 'done', true, '', $4),
                      ('m-p4-2', 'p4@example.com', 'th-p4-2', $5, 'news.jp', $6, $3, 'done', true, '', $7)""",
            sealer.seal("billing@example.com"),
            sealer.seal("Invoice #42"),
            t0,
            sealer.seal("Please pay ¥5,000 before Friday."),
            sealer.seal("promo@example.com"),
            sealer.seal("Weekly Digest"),
            sealer.seal("Newsletter body"),
        )
        await conn.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-p4-1', 'p4@example.com', $1, $2, 'acme.jp', 'bill', $3, $4, true, true),
                      ('m-p4-2', 'p4@example.com', $1, $5, 'news.jp', 'work', $6, $7, true, false)""",
            t0,
            sealer.seal("billing@example.com"),
            sealer.seal("账单 ¥5,000"),
            sealer.seal("周五前付款"),
            sealer.seal("promo@example.com"),
            sealer.seal("周报待确认"),
            sealer.seal("阅读确认"),
        )

    who = auth_mod.Principal(
        kind="key",
        name="p4-agent",
        scopes=frozenset({"read", "write", "mail", "sealed"}),
        via="key",
    )
    tok = "tok-p4-dual"
    s_local = settings.model_copy(update={"mail_internal_url": "", "mail_internal_token": ""})
    s_remote = settings.model_copy(update={"mail_internal_url": "http://mail.internal", "mail_internal_token": tok})

    standalone = mail_app.create_mail_app(s_local, internal_token=tok, pool=pool, sealer=sealer, start_realtime=False)
    asgi_transport = httpx.ASGITransport(app=standalone)

    st_local = SimpleNamespace(settings=s_local, pool=pool, sealer=sealer, google_transport=None)
    st_remote = SimpleNamespace(
        settings=s_remote,
        pool=pool,
        sealer=sealer,
        google_transport=None,
        mail_internal_transport=asgi_transport,
    )

    try:
        # 1) mcp-op 双模等价：info / read / draft（只能写 pending）/ outbox / routes(list/upsert/delete/sweep) / info_done
        info_local = await mail_runtime_adapter.call_mail_mcp_op(st_local, who, op="info", params={"days": 30})
        info_remote = await mail_runtime_adapter.call_mail_mcp_op(st_remote, who, op="info", params={"days": 30})
        assert len(info_local["items"]) == 2
        assert [x["id"] for x in info_local["items"]] == [x["id"] for x in info_remote["items"]]

        read_local = await mail_runtime_adapter.call_mail_mcp_op(st_local, who, op="read", params={"id": "m-p4-1"})
        read_remote = await mail_runtime_adapter.call_mail_mcp_op(st_remote, who, op="read", params={"id": "m-p4-1"})
        assert "¥5,000" in read_local["message"]["body"]
        assert read_local["message"]["body"] == read_remote["message"]["body"]

        draft_remote = await mail_runtime_adapter.call_mail_mcp_op(
            st_remote,
            who,
            op="draft",
            params={"to": "billing@example.com", "subject": "Re: Invoice #42", "body": "Confirmed", "why": "确认账单"},
        )
        assert draft_remote["outbox"]["status"] == "pending"
        outbox_remote = await mail_runtime_adapter.call_mail_mcp_op(st_remote, who, op="outbox", params={"limit": 20})
        assert len(outbox_remote["pending"]) == 1 and "body" not in outbox_remote["pending"][0]

        rt_up = await mail_runtime_adapter.call_mail_mcp_op(
            st_remote,
            who,
            op="routes",
            params={"op": "upsert", "match_type": "domain", "match_value": "news.jp", "route": "bundle"},
        )
        assert rt_up["ok"] is True and len(rt_up["saved"]) == 1
        rt_list = await mail_runtime_adapter.call_mail_mcp_op(st_remote, who, op="routes", params={"op": "list"})
        assert any(r["match_value"] == "news.jp" for r in rt_list["routes"])
        rt_del = await mail_runtime_adapter.call_mail_mcp_op(
            st_remote,
            who,
            op="routes",
            params={"op": "delete", "match_type": "domain", "match_value": "news.jp"},
        )
        assert rt_del["ok"] is True

        # 2) card_actions 双模：远端 ASGI HTTP 模式下完整跑通 mail_done 校验 -> 执行 -> mail_reopen 撤销
        card_actions.set_mail_state(st_remote)
        env = card_actions.Env(sealer=sealer, nenrin=SimpleNamespace(), loop=None, today=today_d)
        async with pool.acquire() as conn:
            msg_done, undo_payload, meta_done = await card_actions.execute(
                conn, env, {"type": "mail_done", "ids": ["m-p4-1"]}, card_actions.BUTLER, "ref-p4",
            )
            assert meta_done["marked"] == 1 and undo_payload == {"type": "mail_reopen", "ids": ["m-p4-1"]}
            assert "处理了" in msg_done
            assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-p4-1'") is not None

            msg_reopen = await card_actions.apply_undo(conn, env, undo_payload)
            assert "放回去了" in msg_reopen
            assert await conn.fetchval("SELECT done_at FROM mail_info WHERE message_id = 'm-p4-1'") is None

        # 3) projection（today / health）+ threads/sync + cache/invalidate 远端 HTTP 通道
        async with pool.acquire() as conn:
            proj_local = await mail_runtime_adapter.today_summary(conn, sealer, today_d, st=st_local)
            proj_remote = await mail_runtime_adapter.today_summary(conn, sealer, today_d, st=st_remote)
            assert len(proj_remote["pending"]) == len(proj_local["pending"]) == 1
            assert len(proj_remote["todo"]) == len(proj_local["todo"]) == 2

            h_local = await mail_runtime_adapter.mail_health_probe(conn, 960.0, st=st_local)
            h_remote = await mail_runtime_adapter.mail_health_probe(conn, 960.0, st=st_remote)
            assert h_remote["total"] == h_local["total"] == 1
            assert h_remote["ok_cnt"] == h_local["ok_cnt"] == 1

            assert await mail_runtime_adapter.sync_threads(conn, st=st_remote) is True
            assert await mail_runtime_adapter.invalidate_sync_cache_async(st=st_remote) is True

        # 4) 不可达优雅降级：投影/健康/同步/缓存失效绝不抛异常拖死核心；mcp-op 与 card_actions 返回明确错误
        def _dead_handler(_req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("mail service offline")

        dead_transport = httpx.MockTransport(_dead_handler)
        st_dead = SimpleNamespace(
            settings=s_remote,
            pool=pool,
            sealer=sealer,
            mail_internal_transport=dead_transport,
        )
        async with pool.acquire() as conn:
            deg_today = await mail_runtime_adapter.today_summary(conn, sealer, today_d, st=st_dead)
            assert deg_today == {"pending": [], "unsure": [], "reauth": [], "todo": [], "todo_total": 0, "todo_more": 0}
            deg_health = await mail_runtime_adapter.mail_health_probe(conn, 960.0, st=st_dead)
            assert deg_health == {"total": 0, "ok_cnt": 0, "stale_errors": 0, "mail_age": None}
            assert await mail_runtime_adapter.sync_threads(conn, st=st_dead) is False
            assert await mail_runtime_adapter.invalidate_sync_cache_async(st=st_dead) is False

            with pytest.raises(mail_runtime_adapter.MailAdapterError) as exc_mcp:
                await mail_runtime_adapter.call_mail_mcp_op(st_dead, who, op="info", params={"days": 7})
            assert exc_mcp.value.status_code == 503 and exc_mcp.value.code == "mail_unreachable"

            card_actions.set_mail_state(st_dead)
            with pytest.raises(card_actions.ActionError, match="不可达"):
                await card_actions.check(conn, env, {"type": "mail_done", "ids": ["m-p4-1"]}, direct=True)
    finally:
        card_actions.set_mail_state(None)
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
        assert jobs_registry is not None and server is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_pr4_mcp_http_remote_mode_untrusted_wake_gates_and_bound_out(pool, clean, settings, monkeypatch):
    """端到端经核心 /mcp + 独立 mail_app 验证：
    1. mail_read / mail_search 均走 _bound_out(..., policy_id='mail')；
    2. trusted_input=False 时 mail_site_message 必拒 403、mail_info_done 仅放行 allowed_mail_done_ids、mail_routes 禁写；
    3. mail_draft 经独立 mail_app 仍只落 pending。
    """
    from datetime import datetime, timezone
    import json as _json
    from hakoniwa import (
        auth as auth_mod,
        domain_registry,
        mail,
        mail_app,
        mail_projection,
        mail_runtime_adapter,
        mail_search,
        mailbox,
        mcp_tools,
        seal,
        server,
    )

    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)
    tok = "tok-p4-mcp-e2e"

    async with pool.acquire() as conn:
        her_key = await auth_mod.create_key(conn, "nijika-p4", ["read", "write", "sealed", "mail", "nijika"])
        await mail.save_client(conn, sealer, "123456-p4mcp.apps.googleusercontent.com", "sec-p4mcp", "owner")
        await conn.execute(
            """INSERT INTO mail_accounts(email, kind, refresh_token, scope, connected_by, last_sync, needs_reauth)
               VALUES ('p4mcp@example.com', 'gmail', $1,
                       'https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send',
                       'owner', now(), false)""",
            sealer.seal("rt-p4mcp"),
        )
        await conn.execute(
            """INSERT INTO mail_messages(id, account, thread_id, sender, sender_domain, subject, received_at, status, unread, body, sealed_body)
               VALUES ('m-allow', 'p4mcp@example.com', 'th-a', $1, 'acme.jp', $2, $3, 'done', true, '', $4),
                      ('m-deny',  'p4mcp@example.com', 'th-d', $1, 'acme.jp', $5, $3, 'done', true, '', $6)""",
            sealer.seal("s@example.com"),
            sealer.seal("Allow Item"),
            t0,
            sealer.seal("Allow body " + ("A" * 100)),
            sealer.seal("Deny Item"),
            sealer.seal("Deny body"),
        )
        await conn.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, important)
               VALUES ('m-allow', 'p4mcp@example.com', $1, $2, 'acme.jp', 'work', $3, $4, true, true),
                      ('m-deny',  'p4mcp@example.com', $1, $2, 'acme.jp', 'work', $5, $6, true, true)""",
            t0,
            sealer.seal("s@example.com"),
            sealer.seal("允许结办"),
            sealer.seal("处理"),
            sealer.seal("禁止越权结办"),
            sealer.seal("处理"),
        )
        # 构造一条不可信外部邮件唤醒的 claimed 任务，限定 allowed_mail_done_ids=['m-allow']
        task_id = await conn.fetchval(
            """INSERT INTO nijika_inbox(sender, bridge_status, task_kind, payload)
               VALUES ('mail', 'claimed', 'agent_note', $1::jsonb) RETURNING id""",
            _json.dumps({
                "context": {
                    "wake": {
                        "source": "mail",
                        "trusted_input": False,
                        "allowed_mail_done_ids": ["m-allow"],
                    }
                }
            }),
        )

    def _fake_gmail_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "oauth2.googleapis.com/token" in url:
            return httpx.Response(200, json={"access_token": "tok-p4mcp", "expires_in": 3600})
        if url.endswith("/gmail/v1/users/me/messages/m-allow") or "/gmail/v1/users/me/messages/m-allow?" in url:
            return httpx.Response(
                200,
                json={
                    "id": "m-allow",
                    "threadId": "th-a",
                    "internalDate": str(int(t0.timestamp() * 1000)),
                    "snippet": "Allow body",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "s@example.com"},
                            {"name": "Subject", "value": "Allow Item"},
                            {"name": "Date", "value": "Wed, 16 Dec 2026 05:00:00 +0000"},
                        ]
                    },
                },
            )
        if "/gmail/v1/users/me/messages" in url and req.method == "GET":
            return httpx.Response(200, json={"messages": [{"id": "m-allow"}]})
        return httpx.Response(404, json={"error": "unexpected"})

    s_remote = settings.model_copy(
        update={
            "mail_internal_url": "http://mail.internal",
            "mail_internal_token": tok,
            "mount_mail_in_core": False,
        }
    )
    standalone = mail_app.create_mail_app(
        settings,
        internal_token=tok,
        pool=None,
        sealer=sealer,
        google_transport=httpx.MockTransport(_fake_gmail_handler),
        start_realtime=False,
    )
    asgi_transport = httpx.ASGITransport(app=standalone)

    bound_calls: list[tuple[str, str]] = []
    real_bound_out = mcp_tools._bound_out  # noqa: SLF001

    async def _spy_bound_out(who_arg, tool_name, payload, *, policy_id, collection="", patrol_target=None):
        bound_calls.append((tool_name, policy_id))
        return await real_bound_out(
            who_arg, tool_name, payload, policy_id=policy_id, collection=collection, patrol_target=patrol_target,
        )

    monkeypatch.setattr(mcp_tools, "_bound_out", _spy_bound_out)

    core_app = server.build_app(s_remote)

    def _mcp_call(tc: TestClient, tool_name: str, arguments: dict[str, Any], *, extra_headers: dict[str, str] | None = None):
        hdrs = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {her_key}",
            **(extra_headers or {}),
        }
        r = tc.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
            headers=hdrs,
        )
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        txt = "".join(c.get("text", "") for c in res.get("content") or [])
        if res.get("isError"):
            return "error", txt
        return "ok", _json.loads(txt)

    try:
        with TestClient(core_app, base_url="http://testserver") as tc:
            standalone.state.mail_state.pool = server.state.pool
            server.state.mail_internal_transport = asgi_transport

            # 0) mail_search 走独立 mail_app 且经过 _bound_out(..., policy_id="mail")
            st_s, out_s = _mcp_call(tc, "mail_search", {"query": "Allow"})
            assert st_s == "ok" and out_s["account"] == "p4mcp@example.com"
            assert ("mail_search", "mail") in bound_calls

            # 1) mail_read 走独立 mail_app 且经过 _bound_out(..., policy_id="mail")
            st_r, out_r = _mcp_call(tc, "mail_read", {"id": "m-allow"})
            assert st_r == "ok" and "Allow body" in out_r["message"]["body"]
            assert ("mail_read", "mail") in bound_calls

            # 2) mail_draft 经独立 mail_app 只落 pending
            st_d, out_d = _mcp_call(
                tc,
                "mail_draft",
                {"to": "s@example.com", "subject": "Draft via remote", "body": "Hello", "why": "测试远端草稿"},
            )
            assert st_d == "ok" and out_d["outbox"]["status"] == "pending"

            wake_hdr = {"x-hakoniwa-bridge-task": str(task_id)}

            # 3) trusted_input=False -> mail_site_message 必拒 403
            st_sm, err_sm = _mcp_call(
                tc,
                "mail_site_message",
                {"op": "message", "platform": "jimoty", "post_title": "t", "body": "b"},
                extra_headers=wake_hdr,
            )
            assert st_sm == "error" and "403" in err_sm

            # 4) trusted_input=False -> mail_info_done 拒绝不在白名单内的 m-deny，放行白名单内的 m-allow
            st_deny, err_deny = _mcp_call(tc, "mail_info_done", {"id": "m-deny"}, extra_headers=wake_hdr)
            assert st_deny == "error" and "403" in err_deny

            st_ok, out_ok = _mcp_call(tc, "mail_info_done", {"id": "m-allow"}, extra_headers=wake_hdr)
            assert st_ok == "ok" and out_ok["marked"] == 1

            # 5) trusted_input=False -> mail_routes 写操作必拒 403
            st_rw, err_rw = _mcp_call(
                tc,
                "mail_routes",
                {"op": "upsert", "match_type": "domain", "match_value": "evil.jp", "route": "archive"},
                extra_headers=wake_hdr,
            )
            assert st_rw == "error" and "403" in err_rw
    finally:
        server.state.mail_internal_transport = None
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
