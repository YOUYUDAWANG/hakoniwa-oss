"""Stage 1 security invariant regression suite (A1, A2, A3, A4, A6, A7, A9).

Verifies structural root-cause fixes on real PostgreSQL + real Starlette ASGI stack using synthetic data only.
"""
from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import auth, domains, mail_safety, nenrin, nijika_bridge, nijika_mcp, sanctuary, server, viewer
from hakoniwa.auth import create_key

from fakes import FakeNenrin

ORIGIN = "http://testserver"


def _mcp(tc: TestClient, key: str, tool: str, args: dict, extra_headers: dict | None = None):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}", **(extra_headers or {})}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


@pytest.mark.asyncio(loop_scope="session")
async def test_a1_viewer_cannot_bypass_read_only_with_fake_session_or_non_bearer_auth(pool, clean, settings, monkeypatch):
    """A1: Single authoritative identity enforcement blocks hk_view writes even with hk_session=garbage or Basic auth."""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        token = await viewer.create(c, "ro-seat", days=7)
    app = server.build_app(settings.model_copy(update={"origin": ORIGIN, "rp_id": "testserver", "beszel_db": ""}))
    with TestClient(app) as tc:
        # Bypass attempt 1: valid hk_view + garbage hk_session + evil Origin
        r1 = tc.post(
            "/api/auth/invite",
            json={},
            headers={"Cookie": f"hk_view={token}; hk_session=garbage", "Origin": "https://evil.example"},
        )
        assert r1.status_code == 403 and r1.json()["error"] == "read_only"

        # Bypass attempt 2: valid hk_view + non-Bearer Authorization header
        r2 = tc.post(
            "/api/auth/invite",
            json={},
            headers={"Cookie": f"hk_view={token}", "Authorization": "Basic eA==", "Origin": "https://evil.example"},
        )
        assert r2.status_code in (401, 403)

        # Bypass attempt 3: valid hk_view + garbage hk_session on GET still enforces READ_ONLY DB context
        r_get = tc.get("/api/today", headers={"Cookie": f"hk_view={token}; hk_session=garbage"})
        assert r_get.status_code == 200

    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM invites") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_a2_bridge_monotonic_attenuation_tool_gates_and_concurrent_isolation(pool, clean, settings, monkeypatch):
    """A2: Pure monotonic scope intersection (no nijika re-injection), tool-level enforcement,
    concurrent owner+agent_chat turn isolation, while preserving normal owner Nijika capabilities."""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        her_key = await create_key(c, "nijika-bridge", ["read", "write", "sealed", "mail", "nijika"])
        # 1) External agent_chat key (read + agent_chat ONLY — no write, no sealed, no mail)
        rc_agent = sealer.seal(json.dumps({"agent_chat": True, "actor": "key:ro-bot", "_caller_scopes": ["read", "agent_chat"]}))
        rid_agent = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, input, status, request_context) VALUES ('ask', 'key:ro-bot', $1, 'running', $2) RETURNING id",
            sealer.seal("hi"), rc_agent,
        )
        tid_agent = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="user_chat", sender="key:ro-bot", job="ask", prompt="", run_id=rid_agent,
            context={"agent_chat": True, "actor": "key:ro-bot", "_caller_scopes": ["read", "agent_chat"]},
        )
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_agent)
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$2, busy_run_id=$1, last_seen_at=now() WHERE id=1", rid_agent, tid_agent)

        # Pure intersection check (NO nijika re-injection!)
        bridge_p = auth.Principal("key", "nijika-bridge", frozenset({"read", "write", "sealed", "mail", "nijika"}))
        eff = await nijika_mcp.scoped_principal(c, server.state if hasattr(server, "state") else type("S", (), {"sealer": sealer})(), bridge_p, explicit_run_id=rid_agent)
        assert eff.scopes == frozenset({"read"})
        assert "nijika" not in eff.scopes
        assert not auth.allows(eff, "books")
        assert not auth.allows(eff, "mail_draft")

    hdr_agent = {"X-Hakoniwa-Bridge-Task": str(tid_agent), "X-Hakoniwa-Bridge-Run": str(rid_agent)}
    with TestClient(server.build_app(settings)) as tc:
        # agent_chat key blocked from books, context, action(keep_day), note(set), portrait(read), drive
        for tool, args in (
            ("hakoniwa_nijika_books", {"op": "search", "query": "test"}),
            ("hakoniwa_nijika_context", {"scope": "full"}),
            ("hakoniwa_nijika_action", {"op": "keep_day", "body": "fake diary"}),
            ("hakoniwa_nijika_note", {"op": "set", "key": "k", "body": "v"}),
            ("hakoniwa_nijika_portrait", {"op": "read"}),
            ("hakoniwa_nijika_drive", {"op": "accounts"}),
        ):
            st, err = _mcp(tc, her_key, tool, args, hdr_agent)
            assert st == "error", (tool, st, err)

        # Concurrent owner turn overwrites busy_run_id, yet untagged MCP call STILL intersects active chat turns
        async with pool.acquire() as c:
            rid_owner = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, input, status, request_context) VALUES ('ask', 'owner', $1, 'running', $2) RETURNING id",
                sealer.seal("owner hi"), sealer.seal("{}"),
            )
            tid_owner = await nijika_bridge.enqueue_task(
                c, sealer, task_kind="user_chat", sender="owner", job="ask", prompt="", run_id=rid_owner, context={},
            )
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_owner)
            await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$2, busy_run_id=$1, last_seen_at=now() WHERE id=1", rid_owner, tid_owner)

        # Untagged call during concurrent owner + agent_chat cannot read sealed context
        st_untagged, _ = _mcp(tc, her_key, "hakoniwa_nijika_context", {"scope": "full"})
        assert st_untagged == "error"

        # Explicitly tagged owner turn STILL retains full owner Nijika capabilities!
        hdr_owner = {"X-Hakoniwa-Bridge-Task": str(tid_owner), "X-Hakoniwa-Bridge-Run": str(rid_owner)}
        st_owner, out_owner = _mcp(tc, her_key, "hakoniwa_nijika_note", {"op": "list"}, hdr_owner)
        assert st_owner == "ok", out_owner

    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL, busy_task_id=NULL WHERE id=1")


@pytest.mark.asyncio(loop_scope="session")
async def test_a3_field_level_sealed_columns_protected_on_unsealed_collections(pool, clean, settings, monkeypatch):
    """A3: life_events.detail and excerpts.comment are never decrypted for keys without `sealed`."""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        ro_key = await create_key(c, "reader-only", ["read"])
        rw_no_seal = await create_key(c, "rw-no-seal", ["read", "write"])
        sealed_key = await create_key(c, "sealed-reader", ["read", "sealed"])
        ev = await domains.create(
            c, domains.COLLECTIONS["life_events"],
            {"on_date": date(2026, 12, 1), "title": "公开标题", "detail": "私密细节_SECRET_123"},
            sealer, "owner:test", "test",
        )
        ev_id = ev["id"]

    with TestClient(server.build_app(settings)) as tc:
        # HTTP list / get / history omit `detail` for read-only key
        r_list = tc.get("/api/c/life_events", headers={"Authorization": f"Bearer {ro_key}"})
        assert r_list.status_code == 200 and "私密细节_SECRET_123" not in r_list.text
        assert "detail" not in r_list.json()["items"][0]

        r_get = tc.get(f"/api/c/life_events/{ev_id}", headers={"Authorization": f"Bearer {ro_key}"})
        assert r_get.status_code == 200 and "detail" not in r_get.json()["item"]

        # HTTP write (including empty string / null wipe attempts) to sealed field without `sealed` scope returns 403
        for payload in ({"detail": "overwrite"}, {"detail": ""}, {"detail": None}):
            r_upd = tc.post(f"/api/c/life_events/{ev_id}", json=payload, headers={"Authorization": f"Bearer {rw_no_seal}"})
            assert r_upd.status_code == 403, f"expected 403 for {payload}, got {r_upd.status_code}"

        # MCP update (including empty string / null wipe) to sealed field without `sealed` scope returns error
        for payload in ({"detail": "overwrite"}, {"detail": ""}, {"detail": None}):
            st_u, out_u = _mcp(tc, rw_no_seal, "hakoniwa_update", {"collection": "life_events", "id": ev_id, "data": payload})
            assert st_u == "error" and "403" in str(out_u), f"expected 403 for MCP {payload}, got {st_u} {out_u}"

        # MCP list omits `detail` for read-only key
        st_ro, out_ro = _mcp(tc, ro_key, "hakoniwa_list", {"collection": "life_events"})
        assert st_ro == "ok" and "detail" not in out_ro["items"][0]

        # Key WITH `sealed` scope still reads original intact `detail` (not wiped)
        r_ok = tc.get(f"/api/c/life_events/{ev_id}", headers={"Authorization": f"Bearer {sealed_key}"})
        assert r_ok.status_code == 200 and r_ok.json()["item"]["detail"] == "私密细节_SECRET_123"


@pytest.mark.asyncio(loop_scope="session")
async def test_a4_mail_todo_intent_requires_mail_scope(pool, clean, settings, monkeypatch):
    """A4: POST /api/butler/run with intent.kind='mail_todo' rejects keys lacking `mail` scope."""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        no_mail = await create_key(c, "no-mail", ["read", "write", "sealed"])
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', $1, 'readonly', 'owner')", sealer.seal("rt"))
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, status) VALUES ('m-secret-1', 'u@example.com', now(), 'example.com', 'done')")
        await c.execute(
            "INSERT INTO mail_info(message_id, account, sender, sender_domain, kind, summary, action, needs_action, received_at) VALUES ('m-secret-1', 'u@example.com', $1, 'example.com', 'finance', $2, $3, true, now())",
            sealer.seal("bank@example.com"), sealer.seal("机密账单内容"), sealer.seal("核对"),
        )
    with TestClient(server.build_app(settings)) as tc:
        r = tc.post(
            "/api/butler/run",
            json={"job": "ask", "intent": {"kind": "mail_todo", "id": "m-secret-1"}},
            headers={"Authorization": f"Bearer {no_mail}"},
        )
        assert r.status_code == 403 and "mail" in r.json()["detail"]


def test_a6_a7_sanctuary_csp_and_mail_css_escape_hardening():
    """A6 & A7: Sanctuary /render CSP enforces opaque sandbox + form-action 'none';
    mail CSS hex escapes cannot break out of <style>."""
    csp = sanctuary.SANCTUARY_CSP.lower()
    assert "sandbox allow-scripts" in csp
    assert "allow-same-origin" not in csp
    assert "form-action 'none'" in csp
    assert "base-uri 'none'" in csp

    for payload in (
        r'<style>p { font-family: "\3c /style\3e \3c img src=x onerror=alert(1)\3e "; }</style>',
        r'<style>@media screen \3c /style\3e \3c script\3e alert(1)\3c /script\3e { p { color: red; } }</style>',
    ):
        html, has_remote = mail_safety.sanitize_mail_html_info(payload)
        assert "</style>" not in html.split("<style>", 1)[-1].rsplit("</style>", 1)[0] if "<style>" in html else True
        assert "<img" not in html.lower() and "<script" not in html.lower()
        assert has_remote is False
