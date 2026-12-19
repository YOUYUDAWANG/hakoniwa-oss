"""Invalid explicit privacy scopes cannot downgrade to ordinary conversation."""

import asyncio
import json

import pytest

from hakoniwa import http_core
from test_plain_chat import Gateway, chat_clean, done_message, new_thread, running, turn, use_fake_brain  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_page_scope_survives_product_ingress_and_retry(pool, chat_clean, settings, monkeypatch):
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        brain = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)

        async def post(path, payload):
            task = asyncio.create_task(ac.post(path, json=payload))
            handled = len(brain.starts)
            for _ in range(140):
                if task.done():
                    return await task
                while len(brain.starts) > handled:
                    brain.finish(brain.starts[handled]["run"], answer="合成回应")
                    handled += 1
                await asyncio.sleep(.01)
            await asyncio.wait_for(task, 2)
            return task.result()

        async def counts():
            async with pool.acquire() as c:
                return tuple([await c.fetchval("SELECT count(*) FROM chat_threads"),
                              await c.fetchval("SELECT count(*) FROM chat_messages")])

        routes = (f"/api/chat/threads/{tid}/messages", "/api/chat/bubble",
                  f"/api/chat/threads/{tid}/secret", "/api/chat/bubble/secret")
        for path in routes:
            for bad in ({}, "journal", {"area": True}, {"area": "journal", "object": []}):
                before = await counts()
                n = len(brain.starts)
                response = await post(path, {"text": "SYNTHETIC_SCOPE_ONLY", "fresh": True,
                                             "value": "NOT_A_REAL_CREDENTIAL", "label": "fixture", "scope": bad})
                assert response.status_code == 400 and "页面隐私范围格式不正确" in response.text
                assert len(brain.starts) == n and await counts() == before

        await turn(ac, brain, tid, "合成普通消息", scope=None)
        assert not brain.starts[-1]["context"].get("chat_scope")
        wanted = {"area": "journal", "object": "fixture-page"}
        ev = await turn(ac, brain, tid, "合成隔离消息", scope=wanted)
        assert brain.starts[-1]["context"]["chat_scope"] == wanted
        old = done_message(ev)["id"]
        async with pool.acquire() as c:
            badctx = http_core.state.sealer.seal(json.dumps({"chat_scope": {}}))
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=(SELECT run_id FROM chat_messages WHERE id=$1)", old, badctx)
        before = await counts()
        n = len(brain.starts)
        retry = await post(f"/api/chat/messages/{old}/regenerate", {})
        assert retry.status_code == 400
        assert len(brain.starts) == n and await counts() == before
        assert not gw.calls
