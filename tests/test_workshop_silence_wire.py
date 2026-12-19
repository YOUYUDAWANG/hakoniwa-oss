"""Synthetic owner question through the same authenticated MCP route as a chat turn."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import auth, mcp_tools, nijika_bridge as bridge, t3_chat_bridge as receipts
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
async def test_previous_notice_status_on_mcp_wire(pool, clean, settings, monkeypatch):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()),
                         settings=settings, auth=auth.Authenticator(pool, settings))
    monkeypatch.setattr(mcp_tools, "_state", st)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    monkeypatch.setattr(bridge.notify, "push", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    gateway = mcp_tools.KeyAuthMiddleware(mcp_tools.http_app(["testserver"]))
    async with pool.acquire() as c:
        bearer = await auth.create_key(c, "synthetic-bridge", ["nijika", "sealed", "read"])
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {bearer}"}
    detail = {"posted": "不能确认你已读", "silent": "这次启动通知选择静默",
              "unconfirmed": "尚不能确认启动通知是否写回原对话"}
    observed = []
    async with (pool.acquire() as c, mcp_tools.mcp.session_manager.run(),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="http://testserver") as client):
        for reply in ("回执限定字样：不打扰其他人。", "（不打扰）", "回执限定字样\n[silent]", ""):
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            mid, _, owner = await _owner(c, st, tid, "合成委托：检查谱面")
            await receipts.reserve_start_receipt(st, owner, "attempt", "dev", "合成", "谱面",
                                                 watch={"origin": "chat", "tell_thread": tid})
            await receipts.record_start_receipt(st, owner, "attempt", {"outcome": "failed"})
            assert await receipts.inspect_start_receipts(st, reconcile_start=AsyncMock()) == 1
            notice = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
            before = await c.fetchval("SELECT max(id) FROM chat_messages")
            await bridge.complete_task(pool, st.sealer, None,
                                       {"task_id": notice["task_id"], "status": "done", "reply": reply})
            ids = await c.fetch("SELECT id FROM chat_messages WHERE id>$1 AND thread_id=$2", before, tid)
            _, rid, front = await _owner(c, st, tid, "上次那件事后来呢，之前有发给我吗？")
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "hakoniwa_subconscious", "arguments": {"op": "status"},
                               "_meta": {"bridge_task_id": front, "bridge_run_id": rid, "bridge_lane": "chat"}}}
            jobs = await c.fetchval("SELECT count(*) FROM nijika_inbox")
            assert (await client.post("/mcp", json=body)).status_code == 401
            result = await client.post("/mcp", json=body, headers=headers)
            assert result.status_code == 200
            assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == jobs
            wire = result.json()["result"]
            data = wire["structuredContent"]
            assert not wire.get("isError") and json.loads(wire["content"][0]["text"]) == data
            assert data["match"] == "unique" and data["origin"]["origin_message_id"] == mid
            assert data["launch_scope"] == "attempt" and data["status"] == "launch_failed"
            assert not data["release_verified"] and not data["artifacts"]
            assert "回执限定字样" not in json.dumps(wire, ensure_ascii=False)
            pointer = data["delivery_message_id"]
            assert [x["id"] for x in ids] == ([pointer] if pointer is not None else [])
            assert detail[data["notice_delivery"]] in data["summary"]
            observed.append((data["notice_delivery"], len(ids)))
    assert observed == [("posted", 1), ("silent", 0), ("silent", 0), ("unconfirmed", 0)]
    bridge.notify.push.assert_not_awaited()
    bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()
