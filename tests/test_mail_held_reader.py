"""A single captured action, a live reader, a reopened reader and a late response."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from urllib.parse import quote

import httpx
import pytest

from hakoniwa import apns, http_core, mail, mailbox, streams
from test_mailbox import FakeGmail, connect_account
from test_plain_chat import Gateway, running


@pytest.mark.asyncio(loop_scope="session")
async def test_held_mail_reader(pool, clean, settings, monkeypatch):
    events = []
    monkeypatch.setattr(streams, "publish_space_event", lambda name, data: events.append((name, data)))
    monkeypatch.setattr(mailbox, "receive_now", AsyncMock(return_value={"new": 0, "ran": True}))
    fake, gateway = FakeGmail(), Gateway()
    monkeypatch.setattr(http_core.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    monkeypatch.setattr(apns, "enqueue_decide_sync", AsyncMock())
    now = datetime.now(timezone.utc)
    account = "me@example.com"
    actions = {"first": "补交签字", "later": "确认封面"}
    due = now.date() + timedelta(days=2)

    async def add(mid, hours):
        received = now - timedelta(hours=hours)
        async with pool.acquire() as c:
            await mail._store(c, seal, account, {
                "id": mid, "received_at": received, "sender_domain": "example.edu", "subject": "同名材料",
                "body": actions[mid], "full_body": actions[mid], "sender": "A <a@example.edu>", "thread_id": "paper",
                "list_id": "", "unread": False, "box": "inbox", "html": "", "links": [], "attachments": [],
            })
            await c.execute(
                """INSERT INTO mail_info(message_id,account,received_at,sender,sender_domain,kind,summary,action,
                                         needs_action,important,due)
                   VALUES ($1,$2,$3,$4,'example.edu','school',$5,$6,true,true,$7)""",
                mid, account, received, seal.seal("A <a@example.edu>"), seal.seal("摘要" + mid),
                seal.seal(actions[mid]), due if mid == "first" else None)

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as a:
        seal = http_core.state.sealer
        await connect_account(pool, seal)
        await add("first", 4)
        second = httpx.ASGITransport(app=a._transport.app, client=("127.0.0.1", 5001))
        async with httpx.AsyncClient(transport=second, base_url=a.base_url) as b:
            async def listing(params, ref=None):
                headers = {"X-Hakoniwa-Held-Action": ref} if ref else {}
                res = await b.get("/api/mailbox/threads", params=params, headers=headers)
                assert res.is_success
                return res.json()

            async def snapshot():
                detail = (await b.get("/api/mailbox/threads/first", params={"message_id": "first", "account": account})).json()
                board = (await b.get("/api/space/decide")).json()
                return {"listing": await listing({"tab": "todo"}), "detail": detail, "board": board}

            check = f"first|{quote(account, safe='')}|paper"
            assert (await listing({}, check))["held_action_done"] is False
            original = await snapshot()
            assert original["detail"]["thread"]["action_msg_id"] == "first"
            if os.environ.get("HAKONIWA_TEST_MAIL_BROWSER") == "1":
                proc = await asyncio.create_subprocess_exec(
                    "node", "tests/space_mail_held_reader.mjs",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                )
                async def exchange(value):
                    proc.stdin.write((json.dumps(value) + "\n").encode())
                    await proc.stdin.drain()
                    raw = await asyncio.wait_for(proc.stdout.readline(), timeout=65)
                    assert raw
                    return json.loads(raw)

                clicked = await exchange(original)
            else:
                clicked = {"body": {"ids": ["first"]}}
            assert clicked["body"] == {"ids": ["first"]}
            await add("later", 2)
            response = await a.post("/api/mail/info/done", json=clicked["body"])
            assert response.is_success
            assert ("resource_changed", {"collection": "mail"}) in events
            update = await snapshot()
            update["latest"] = (await b.get("/api/mailbox/threads/paper", params={"account": account})).json()
            for mismatch in (None, "first|paper", "first||paper", "first|other%40example.com|paper",
                             check + "|extra", check.replace("first", "missing"), check.replace("paper", "other")):
                assert (await listing({}, mismatch))["held_action_done"] is None
            legacy = {"held_mid": "first", "held_account": account, "held_thread": "paper"}
            assert (await listing(legacy))["held_action_done"] is None
            assert (await listing({}, check.replace("first", "later")))["held_action_done"] is False
            assert update["board"]["mail_todo"][0]["ids"] == ["later"]
            assert not update["detail"]["thread"]["action"]
            assert (await listing({}, check))["held_action_done"] is True
            assert not fake.sent and not gateway.calls
            if os.environ.get("HAKONIWA_TEST_MAIL_BROWSER") != "1":
                return
            display = await exchange({"result": response.json(), "event": {"collection": "mail"}, **update})
            for _ in range(3):
                query = display["query"]
                assert display["ref"] == check and not query.get("fresh")
                checked = await listing(query, display["ref"])
                assert checked["held_action_done"] is True
                display = await exchange(checked)
            assert await proc.wait() == 0
            assert not display[-1]["draft"]  # 新打开的原信不能继承另一封的快捷回信。
            assert display[-1]["old"] == 1 and display[-1]["text"] == "待办：确认封面"
            for state in display[:2]:
                assert state["listing"] == "later" and state["summary"] == "摘要first"
                assert state["board"] == ["确认封面"]
                assert len(state["queries"]) == 1
                assert state["draft"] and state["same"]
                assert state["old"] == 0 and state["due"] == 0
