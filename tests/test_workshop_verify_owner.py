"""End-to-end workshop receipts: an authenticated older bridge turn cannot cancel its replacement."""

import json

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import confirm_cards, nenrin, nijika_bridge, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin


@pytest.mark.asyncio(loop_scope="session")
async def test_workshop_late_bridge_receipt_cannot_cancel_replacement(pool, clean, settings, monkeypatch, file_receipt):
    fake = FakeNenrin()
    real_client = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_client(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as conn:
        bridge_key = await create_key(conn, "fixture-bridge", ["nijika"])
        other_key = await create_key(conn, "fixture-writer", ["write", "sealed"])

        async def item(key):
            item_id = await confirm_cards.create(
                conn, sealer, run_id=None, key=key, kind="派活", mode="done",
                title="合成核验", why="fixture",
                action={"type": "dispatch", "project": "fixture", "task": "check fixture"},
                status="accepted", exec_={"state": "needs_review", "auto_dispatched": True},
            )
            await confirm_cards.attach_verify_spec(conn, item_id, file_receipt["verify_spec"])
            return item_id

        async def claim(item_id, attempt, session):
            run_id = await conn.fetchval(
                "INSERT INTO butler_runs(job,trigger,model,status) VALUES('verify','schedule','synthetic','running') RETURNING id"
            )
            task_id = await nijika_bridge.enqueue_task(
                conn, sealer, task_kind="scheduled_job", sender="schedule", job="verify", prompt="fixture",
                run_id=run_id, context={"slot": f"item-{item_id}", "verify_attempt_id": attempt},
            )
            await conn.execute(
                "UPDATE nijika_inbox SET bridge_status='claimed',claimed_at=now(),session_id=$2 WHERE id=$1",
                task_id, session,
            )
            return {"x-hakoniwa-bridge-task": str(task_id), "x-hakoniwa-bridge-run": str(run_id),
                    "x-hakoniwa-bridge-session": session}, task_id

        target = await item("fixture:current-verify")
        sibling = await item("fixture:unrelated-verify")
        late_headers, _ = await claim(target, "old", "fixture-old-session")
        current_headers, current_id = await claim(target, "new", "fixture-new-session")
        _, sibling_id = await claim(sibling, "other", "fixture-other-session")
        for item_id, task_id, label in ((target, current_id, "new"), (sibling, sibling_id, "other")):
            await conn.execute(
                "UPDATE butler_items SET exec=exec || $2::jsonb WHERE id=$1",
                item_id, {"verify_phase": "verifying", "verify_attempt_id": label, "verify_inbox_id": task_id},
            )

    with TestClient(server.build_app(settings), client=("127.0.0.1", 5000)) as tc:
        def call(item_id, outcome, headers, key=bridge_key):
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "hakoniwa_nijika_dispatch", "arguments": {
                    "op": "verify_dispatch", "item_id": item_id,
                    "outcome": outcome, "summary": "fixture verdict", "evidence": "fixture evidence",
                }}}
            resp = tc.post("/mcp", json=body, headers={
                "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {key}", **headers,
            })
            assert resp.status_code == 200, resp.status_code
            result = resp.json()["result"]
            assert not result.get("isError"), result
            return result.get("structuredContent") or json.loads("".join(x.get("text", "") for x in result["content"]))

        assert not call(target, "cancelled", late_headers)["ok"]
        assert not call(target, "cancelled", current_headers, other_key)["ok"]
        assert not call(sibling, "cancelled", current_headers)["ok"]
        assert call(target, "done", current_headers)["ok"]

    async with pool.acquire() as conn:
        states = {r["id"]: (r["exec"]["verify_phase"], r["exec"].get("verify_inbox_id")) for r in
                  await conn.fetch("SELECT id,exec FROM butler_items WHERE id=ANY($1::bigint[])", [target, sibling])}
        assert states == {target: ("success", None), sibling: ("verifying", sibling_id)}
        assert await conn.fetchval(
            "SELECT count(*) FROM row_history WHERE tbl='butler_items' AND actor='butler:verify' AND row_id=ANY($1::bigint[])",
            [target, sibling],
        ) == 1
