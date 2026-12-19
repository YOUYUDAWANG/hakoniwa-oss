"""A shared feedback alias cannot close two independently recorded issues."""

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, server
from hakoniwa.auth import create_key

from fakes import FakeNenrin
from test_nijika_bridge import mcp_call


@pytest.mark.asyncio(loop_scope="session")
async def test_feedback_resolution_requires_one_specific_signal(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as conn:
        bridge_key = await create_key(conn, "fixture-bridge", ["nijika"])
    s = settings.model_copy(update={"dev_owner": True})

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        def report(key, summary):
            response = tc.post("/api/growth/friction", json={
                "kind": "nijika_idea", "module": "space", "key": key, "summary": summary,
            })
            assert response.status_code == 200, response.status_code
            assert response.json()["ok"], response.json()
            return response.json()["signal"]["id"]

        def resolve(**target):
            status, result = mcp_call(tc, bridge_key, "hakoniwa_nijika_growth", {
                "op": "resolve_improvement", "status": "dismissed", **target,
            })
            assert status == "ok", result
            return result

        first = report("fixture-shared", "合成问题甲")
        second = report("nijika:fixture-shared", "合成问题乙")
        third = report("fixture-single", "合成问题丙")
        assert len({first, second, third}) == 3
        assert not resolve(key="fixture-shared")["ok"]
        assert resolve(item_id=first)["id"] == first
        assert resolve(key="fixture-single")["id"] == third

    async with pool.acquire() as conn:
        result = {r["id"]: r["status"] for r in await conn.fetch(
            "SELECT id,status FROM space_friction_signals WHERE id=ANY($1::bigint[])", [first, second, third],
        )}
    assert result == {first: "dismissed", second: "open", third: "dismissed"}


@pytest.mark.asyncio(loop_scope="session")
async def test_feedback_retry_names_the_actual_receipt_state(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as conn:
        bridge_key = await create_key(conn, "fixture-bridge", ["nijika"])

    with TestClient(server.build_app(settings), client=("127.0.0.1", 5000)) as tc:
        def call(op, **values):
            status, result = mcp_call(tc, bridge_key, "hakoniwa_nijika_growth", {"op": op, **values})
            assert status == "ok" and result["ok"], result
            return result

        closed_ids = set()
        for closed, wording in [("shipped", "已结案"), ("dismissed", "已忽略")]:
            payload = {"key": f"synthetic:{closed}", "text": "合成：重复使用时选项卡没有响应", "kind": "space"}
            first = call("propose_improvement", **payload)
            signal_id = first["signal"]["id"]
            closed_ids.add(signal_id)
            assert first["signal"]["status"] == "open"
            assert "改进池" in first["note"]
            call("resolve_improvement", item_id=signal_id, status=closed)
            replay = call("propose_improvement", **payload)
            assert (replay["signal"]["id"], replay["signal"]["status"], replay["signal"]["hits"]) == (
                signal_id, closed, first["signal"]["hits"],
            )
            assert wording in replay["note"]
            assert "未重新收件" in replay["note"]
            assert "优先消费" not in replay["note"]

        recurrence = call("propose_improvement", key="synthetic:shipped:new-occurrence",
                          text="合成：新版本亲测同一现象再次出现", kind="space")
        visible = {entry["id"] for entry in call("status")["friction_open"]}
        assert recurrence["signal"]["id"] in visible
        assert not visible & closed_ids
        call("resolve_improvement", item_id=recurrence["signal"]["id"], status="dismissed")


@pytest.mark.asyncio(loop_scope="session")
async def test_feedback_audit_does_not_keep_unsealed_caller_text(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as conn:
        bridge_key = await create_key(conn, "fixture-bridge", ["nijika"])
    key, text, invalid_op = "SYNTHETIC-FEEDBACK-KEY", "SYNTHETIC-FEEDBACK-SUMMARY", "SYNTHETIC-UNKNOWN-OP"
    with TestClient(server.build_app(settings), client=("127.0.0.1", 5000)) as tc:
        status, receipt = mcp_call(tc, bridge_key, "hakoniwa_nijika_growth", {
            "op": "propose_improvement", "key": key, "text": text, "kind": "space",
        })
        assert status == "ok" and receipt["ok"]
        status, invalid = mcp_call(tc, bridge_key, "hakoniwa_nijika_growth", {"op": invalid_op, "text": text})
        assert status == "ok" and not invalid["ok"]
        mcp_call(tc, bridge_key, "hakoniwa_nijika_growth", {
            "op": "resolve_improvement", "item_id": receipt["signal"]["id"], "status": "dismissed",
        })

    async with pool.acquire() as conn:
        rows = await conn.fetch("""SELECT action, params::text AS params, result::text AS result, ok
                                   FROM audit_log WHERE action LIKE 'mcp:nijika_growth:%' ORDER BY id""")
    assert len(rows) == 3
    assert rows[0]["action"] == "mcp:nijika_growth:propose_improvement" and rows[0]["ok"]
    observed = " ".join(row["action"] + row["params"] + row["result"] for row in rows).casefold()
    assert all(marker.casefold() not in observed for marker in (key, text, invalid_op))
    assert rows[1]["action"] == "mcp:nijika_growth:invalid" and not rows[1]["ok"]
