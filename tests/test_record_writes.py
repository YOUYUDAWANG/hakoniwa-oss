"""改记录只走 domains 层（docs/backend-standard.md 规范 6，2026-11-15 阶段 4）。

以前网页接口改记录带操作人、乐观锁并广播页面刷新，MCP 的 hakoniwa_update 三样都没有，管家的单条改、删、合并也不写操作人。
现在 actor 是必填参数，页面刷新在 domains 里统一广播：哪个入口改的，开着的页面都会刷新、修改历史里都写着是谁。"""

from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, nenrin, server, streams
from hakoniwa.auth import Principal, create_key
from hakoniwa import card_actions as actions
from hakoniwa.seal import Sealer

from fakes import FakeNenrin


def _mcp(tc, key, tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


def test_actor_is_required():
    import inspect
    for fn in (domains.update, domains.delete):
        p = inspect.signature(fn).parameters["actor"]
        assert p.kind is p.KEYWORD_ONLY and p.default is p.empty, fn.__name__


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_update_names_who_and_refreshes_pages(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        aris = await create_key(c, "aris", ["read", "write", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        st, out = _mcp(tc, aris, "hakoniwa_add", {"collection": "life_events", "data": {"on_date": "2026-11-15", "title": "去了海边"}})
        assert st == "ok", out
        item = out["item"]
        before = len(streams._SPACE_RECENT)
        st, out = _mcp(tc, aris, "hakoniwa_update", {"collection": "life_events", "id": item["id"], "data": {"title": "去了湘南的海边"}})
        assert st == "ok", out
        assert {"collection": "life_events"} in [e["data"] for e in list(streams._SPACE_RECENT)[before:]]
        # 带上次读到的 updated_at：中间被改过就不改
        st, err = _mcp(tc, aris, "hakoniwa_update", {"collection": "life_events", "id": item["id"],
                                                     "data": {"title": "又改", "_if_updated_at": item["updated_at"]}})
        assert st == "error" and "又被改过" in err
    async with pool.acquire() as c:
        actors = [r["actor"] for r in await c.fetch("SELECT actor FROM row_history WHERE tbl='life_events' AND row_id=$1", item["id"])]
        title = await c.fetchval("SELECT title FROM life_events WHERE id=$1", item["id"])
    assert actors == ["key:aris"] and title == "去了湘南的海边"


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_single_update_and_delete_name_who(pool, clean, settings):
    from datetime import date
    from types import SimpleNamespace

    sealer = Sealer(settings.seal_key.get_secret_value())
    env = SimpleNamespace(sealer=sealer, today=date(2026, 11, 15), nenrin=None, loop=None, settings=settings)
    async with pool.acquire() as c:
        ev = await domains.create(c, domains.COLLECTIONS["life_events"], {"on_date": "2026-11-15", "title": "看展"}, sealer, "owner:test", "web")
        await actions.execute(c, env, {"type": "update", "collection": "life_events", "id": ev["id"], "data": {"detail": "莫奈展"}}, actions.BUTLER, ref="t1")
        owner = Principal("owner", "passkey:mac", frozenset({"read", "write", "sealed"}))   # 采纳建议的是本人
        await actions.execute(c, env, {"type": "delete", "collection": "life_events", "id": ev["id"]}, owner, ref="t2")
        rows = await c.fetch("SELECT op, actor FROM row_history WHERE tbl='life_events' AND row_id=$1 ORDER BY id", ev["id"])
    assert [(r["op"], r["actor"]) for r in rows] == [("update", "butler"), ("delete", "owner:passkey:mac")]


def test_domain_hooks_consistent_between_server_and_cli():
    """阶段 5.3：服务端启动（build_app）与命令行入口（cli.main）共调 install_domain_hooks，钩子数和名单一致。"""
    import json
    import subprocess
    import sys

    def _run(code: str) -> dict:
        out = subprocess.check_output([sys.executable, "-c", code], text=True)
        return json.loads(out)

    srv_hooks = _run(
        "import json; from hakoniwa import domains, server; server.build_app(); print(json.dumps(domains.hook_summary(), sort_keys=True))"
    )
    cli_hooks = _run(
        "import json; from hakoniwa import domains, domain_hooks; domain_hooks.install_domain_hooks(); print(json.dumps(domains.hook_summary(), sort_keys=True))"
    )
    assert srv_hooks == cli_hooks
    assert srv_hooks["changed"] == ["streams.publish_space_event"]
    assert len(srv_hooks["providers"]) == 5
    assert set(srv_hooks["write"]) == {
        "manual_subscriptions:before_create",
        "manual_subscriptions:before_update",
        "manual_subscriptions:prepare_update",
        "people:after_create",
        "people:after_restore",
        "people:after_update",
        "transactions:after_create",
        "transactions:after_update",
        "transactions:before_create",
        "transactions:prepare_create",
        "transactions:prepare_update",
    }
