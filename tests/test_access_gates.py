"""资源闸门（docs/backend-standard.md 规范 5，2026-11-15 阶段 4）：同一份数据，各入口要的作用域一样。

以前：/api/inventory 只要 read 就给密钥位置，MCP 的 hakoniwa_secrets 要 sealed；
MCP 的 butler_ask 只要 sealed，HTTP 的 /api/butler/run 对 key 要 sealed 加 write；
助手上下文里的邮件待办不查 mail，同文件的 recall 查。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import auth, inventory, nenrin, server
from hakoniwa.auth import Principal, create_key

from fakes import FakeNenrin


def _key(*scopes: str) -> Principal:
    return Principal("key", "k", frozenset(scopes))


def test_resource_table():
    assert auth.allows(_key("read", "sealed"), "secrets")
    assert not auth.allows(_key("read", "write"), "secrets")
    assert not auth.allows(_key("read", "sealed", "nijika"), "mail")
    assert auth.allows(frozenset({"mail"}), "mail")          # 助手工具层传的是一组作用域
    assert not auth.allows(_key("sealed"), "butler_turn")
    assert auth.allows(_key("sealed", "write"), "butler_turn")
    assert auth.allows(Principal("owner", "passkey:mac", frozenset()), "butler_turn")   # 本人全有
    with pytest.raises(auth.ScopeError, match="封存"):
        auth.require(_key("read"), "secrets")
    with pytest.raises(KeyError):
        auth.allows(_key("read"), "no_such_resource")   # 写错资源名不默默放行


def test_without_secrets_drops_locations_but_keeps_the_rest():
    snap = {"runs": {"cloud_server": {"counts": {"secret": 2}}},
            "items": {"cloud_server": {"secret": [{"name": "nenrin/.env"}], "service": [{"name": "hakoniwa"}]}},
            "missing": [{"kind": "secret", "name": "a"}, {"kind": "service", "name": "b"}],
            "gone": [{"kind": "secret", "name": "c"}]}
    out = inventory.without_secrets(snap, "密钥位置要封存权限（sealed）")
    assert out["items"] == {"cloud_server": {"service": [{"name": "hakoniwa"}]}}
    assert [m["name"] for m in out["missing"]] == ["b"] and out["gone"] == []
    assert out["withheld"]["secret"].startswith("密钥位置要封存权限")
    assert out["runs"] == snap["runs"]


def _mcp(tc, key, tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


@pytest.mark.asyncio(loop_scope="session")
async def test_inventory_secrets_need_sealed_like_mcp(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        from datetime import datetime, timezone
        await inventory.ingest(c, {"source": "cloud_server", "collected_at": datetime.now(timezone.utc).isoformat(), "via": "test",
                                   "items": inventory.parse_secrets(["~/services/nenrin/.env|600|1731600000|NENRIN_KEY"])})
        reader = await create_key(c, "reader", ["read"])
        sealed = await create_key(c, "sealed-reader", ["read", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        r = tc.get("/api/inventory", headers={"Authorization": f"Bearer {reader}"})
        assert r.status_code == 200, r.text
        body = r.text
        assert "NENRIN_KEY" not in body and ".env" not in body
        assert r.json()["withheld"]["secret"].startswith("密钥位置要封存权限")
        st, err = _mcp(tc, reader, "hakoniwa_secrets", {})
        assert st == "error" and "密钥位置要封存权限" in err

        r = tc.get("/api/inventory", headers={"Authorization": f"Bearer {sealed}"})
        assert r.status_code == 200 and "NENRIN_KEY" in r.text and "withheld" not in r.json()
        st, out = _mcp(tc, sealed, "hakoniwa_secrets", {})
        assert st == "ok" and out["total"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_ask_needs_the_same_scopes_as_http_run(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        sealed_only = await create_key(c, "sealed-only", ["read", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        st, err = _mcp(tc, sealed_only, "butler_ask", {"question": "今天怎么样"})
        assert st == "error" and "sealed 和 write" in err
        r = tc.post("/api/butler/run", json={"job": "ask", "text": "今天怎么样"}, headers={"Authorization": f"Bearer {sealed_only}"})
        assert r.status_code == 403 and "sealed 和 write" in r.json()["detail"]


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_context_mail_todos_need_mail(pool, clean, monkeypatch):
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    from hakoniwa import nijika_mcp, sense_distill
    from hakoniwa.seal import Sealer, new_key

    called = []

    async def fake_block(conn, sealer, today):
        called.append(today)
        return {"items": ["交房租"]}

    monkeypatch.setattr(sense_distill, "mail_todo_block", fake_block)
    tz = ZoneInfo("Asia/Tokyo")
    brain = SimpleNamespace(now_fn=lambda: datetime(2026, 11, 15, 12, tzinfo=tz), today_fn=lambda: date(2026, 11, 15),
                            settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=Sealer(new_key()), brain=brain, settings=brain.settings)

    no_mail = await nijika_mcp.nijika_context_op(st, _key("read", "sealed", "nijika"))
    assert no_mail["mail_todos"] == {"unavailable": auth.RESOURCE_HINTS["mail"]} and not called
    with_mail = await nijika_mcp.nijika_context_op(st, _key("read", "sealed", "nijika", "mail"))
    assert with_mail["mail_todos"] == {"items": ["交房租"]} and called


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_narrows_her_scopes_to_external_caller_key(pool, clean, settings, monkeypatch):
    """规范 5 桥接作用域收窄：没有 mail 权限的外部 key 触发管家回合时，即便桥接主脑自身有 mail 权限，这一轮读信也被服务端挡住。"""
    from hakoniwa import nijika_mcp, sense_distill

    monkeypatch.setattr(sense_distill, "mail_todo_block", lambda *_a, **_kw: _async_val({"items": ["secret-mail"]}))
    sealer = server.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        her_key = await create_key(c, "nijika-full", ["read", "sealed", "mail", "nijika"])
        rc_no_mail = sealer.seal(json.dumps({"_caller_scopes": ["read", "write", "sealed"]}, ensure_ascii=False))
        rid = await c.fetchval(
            """INSERT INTO butler_runs(job, trigger, input, status, request_context)
               VALUES ('ask', 'key:ext-agent', $1, 'running', $2) RETURNING id""",
            sealer.seal("看看最新邮件"),
            rc_no_mail,
        )
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id = $1, last_seen_at = now() WHERE id = 1", rid)

    with TestClient(server.build_app(settings)) as tc:
        # 1) 经 MCP 调 context：mail_todos 因外部调用方无 mail 权限被收窄为 unavailable
        st_ctx, out_ctx = _mcp(tc, her_key, "hakoniwa_nijika_context", {})
        assert st_ctx == "ok" and out_ctx["mail_todos"] == {"unavailable": auth.RESOURCE_HINTS["mail"]}
        # 2) 经 MCP 直调 mail_info / mail_search：同样因外部调用方缺 mail 被拒 403
        st_mail, err_mail = _mcp(tc, her_key, "mail_info", {})
        assert st_mail == "error" and "邮件要 mail 权限" in err_mail
        # 3) 经 MCP 专门检索邮件域 recall：被拒
        st_rec, err_rec = _mcp(tc, her_key, "hakoniwa_nijika_recall", {"query": "账单", "domains": ["mail"]})
        assert st_rec == "error" and "mail" in err_rec
        # 4) 并发后台车道（携带 X-Hakoniwa-Bridge-Lane: bg）绝不被前台外部 key 的 busy_run_id 误收窄
        r_bg = tc.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {her_key}",
                "Accept": "application/json, text/event-stream",
                "X-Hakoniwa-Bridge-Lane": "bg",
            },
            json={"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "mail_info", "arguments": {}}},
        )
        assert r_bg.status_code == 200 and not r_bg.json()["result"].get("isError")
        # 5) 桥接回执传入非法非整数 tokens_in（list）应返回 400 invalid 而非未捕获 500
        r_bad_complete = tc.post(
            "/api/nijika/bridge/complete",
            headers={"Authorization": f"Bearer {her_key}"},
            json={"task_id": 999999, "status": "done", "reply": "ok", "usage": {"tokens_in": [1, 2]}},
        )
        assert r_bad_complete.status_code == 400 and r_bad_complete.json()["error"] == "invalid"

    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id = NULL WHERE id = 1")
    assert isinstance(nijika_mcp, object)


async def _async_val(v):
    return v
