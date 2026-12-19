"""回归（2026-11-14，年轮问题记录）：虹夏那组工具会解密录音、地点、健康、画像这些封存级内容，还能派活。
以前只要 nijika 或 write，只有 write 的 key（采集器之类）也能读到；现在要 nijika，或 write 加 sealed。
给虹夏留话只往收件箱塞一条、不读东西，write 照旧可用。
同日（年轮问题记录）：桥接也用这条规则；收件箱、制物去掉按名字给 nijika-home-out 开的特例（它改带 nijika 作用域）。"""

from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, server
from hakoniwa.auth import Principal, can_nijika, create_key

from fakes import FakeNenrin


def call(tc, key, tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    r = tc.post("/mcp", json=body, headers=h)
    assert r.status_code == 200, r.text
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


def test_can_nijika_rule():
    key = lambda *s: Principal("key", "k", frozenset(s))
    assert not can_nijika(key("write"))
    assert not can_nijika(key("read", "write", "mail"))
    assert not can_nijika(key("read", "sealed"))
    assert can_nijika(key("nijika"))
    assert can_nijika(key("write", "sealed"))
    assert can_nijika(Principal("owner", "passkey:mac", frozenset()))


@pytest.mark.asyncio(loop_scope="session")
async def test_write_only_key_cannot_read_nijika_tools(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        writer = await create_key(c, "mac-collector", ["write"])
        trusted = await create_key(c, "trusted", ["read", "write", "sealed"])
        brain = await create_key(c, "nijika-brain", ["read", "sealed", "nijika"])

    with TestClient(server.build_app(settings)) as tc:
        blocked = [
            ("hakoniwa_nijika_context", {}),
            ("hakoniwa_nijika_note", {"op": "list"}),
            ("hakoniwa_nijika_portrait", {"op": "read"}),
            ("hakoniwa_nijika_concern", {"op": "list"}),
            ("hakoniwa_nijika_dispatch", {"op": "hands_status"}),
            ("hakoniwa_nijika_desk", {"op": "read"}),
            ("hakoniwa_nijika_wish", {"op": "list"}),
        ]
        for tool, args in blocked:
            st, text = call(tc, writer, tool, args)
            assert st == "error" and "需要 nijika 作用域，或 write 加 sealed" in text, (tool, st, text)

        for key in (trusted, brain):
            st, out = call(tc, key, "hakoniwa_nijika_note", {"op": "list"})
            assert st == "ok", (st, out)

        # 留话只写不读：write 照旧可用
        st, out = call(tc, writer, "hakoniwa_note_to_nijika", {"sender": "采集器", "content": "测试留话"})
        assert st == "ok", (st, out)


@pytest.mark.asyncio(loop_scope="session")
async def test_inbox_making_bridge_need_nijika_or_sealed(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        collector = await create_key(c, "mac-collector", ["write"])
        old_out = await create_key(c, "nijika-home-out", ["write"])        # 以前按名字放行，现在不行
        out = await create_key(c, "nijika-home-out-2", ["write", "nijika"])  # 线上 nijika-home-out 现在的作用域
    making = {"slug": "making:scope-20261114", "title": "小记", "body": "正文", "on_date": "2026-11-14", "kind": "自由时间制物"}
    with TestClient(server.build_app(settings), client=("127.0.0.1", 5000)) as tc:
        for key in (collector, old_out):
            h = {"Authorization": f"Bearer {key}"}
            assert tc.get("/api/nijika/bridge/status", headers=h).status_code == 403
            assert tc.post("/api/nijika/bridge/poll", json={"wait_sec": 0}, headers=h).status_code == 403
            st, text = call(tc, key, "hakoniwa_nijika_inbox", {"action": "poll"})
            assert st == "error", (st, text)
            st, text = call(tc, key, "hakoniwa_nijika_making", making)
            assert st == "error", (st, text)

        h = {"Authorization": f"Bearer {out}"}
        assert tc.get("/api/nijika/bridge/status", headers=h).status_code == 200
        st, res = call(tc, out, "hakoniwa_nijika_inbox", {"action": "poll"})
        assert st == "ok", res
        st, res = call(tc, out, "hakoniwa_nijika_making", making)
        assert st == "ok" and res["created"] is True, res
