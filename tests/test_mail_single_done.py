"""Single mail action, two owner views, no mail-provider writes or generation."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import apns, http_core, mail
from test_mailbox import FakeGmail, connect_account
from test_plain_chat import Gateway, running


async def _click(detail, listing, width):
    proc = await asyncio.create_subprocess_exec(
        "node", "tests/space_mail_single_done.mjs", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate(json.dumps({"detail": detail, "list": listing, "width": width}).encode())
    assert proc.returncode == 0
    return json.loads(out)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("target,width", [("first", 390), ("later", 1200)])
async def test_one_visible_action_does_not_close_another_inbound(pool, clean, settings, monkeypatch, target, width):
    fake, gateway = FakeGmail(), Gateway()
    monkeypatch.setattr(http_core.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    monkeypatch.setattr(apns, "enqueue_decide_sync", AsyncMock())
    now = datetime.now(timezone.utc)
    account = "me@example.com"
    actions = {"first": "补交签字", "later": "确认封面", "third": "确认页码"}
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
        await add("later", 2)
        # Already read, with a local sent-reply record. Neither is a completion decision.
        await pool.execute(
            """INSERT INTO mail_outbox(account,to_addrs,cc_addrs,subject,body,reply_to,thread_id,status,created_by,sent_at)
               VALUES ($1,ARRAY['a@example.edu'],ARRAY[]::text[],$2,$3,'first','paper','sent','owner:test',$4)""",
            account, seal.seal("同名材料"), seal.seal("收到"), now - timedelta(hours=3))

        async def todos(client):
            groups = (await client.get("/api/space/decide")).json()["mail_todo"]
            return {mid for g in groups for mid in g["ids"]}

        async def read(client, mid):
            return (await client.get(f"/api/mailbox/threads/paper?message_id={mid}&account={account}")).json()

        listing = (await a.get("/api/mailbox/threads?tab=todo")).json()
        detail = await read(a, target)
        assert await todos(a) == {"first", "later"}
        async def reject_legacy_click():
            # Old detail pages posted every inbound ID even for one displayed action.
            apns.enqueue_decide_sync.reset_mock()
            res = await a.post("/api/mail/info/done", json={"ids": ["first", "later"]})
            assert res.status_code == 409 and res.json()["error"] == "mail_scope_required"
            assert "没有标记任何邮件" in res.json()["detail"]
            apns.enqueue_decide_sync.assert_not_awaited()

        await reject_legacy_click()
        assert await todos(a) == {"first", "later"}
        body = {"ids": [target]}
        if os.environ.get("HAKONIWA_TEST_MAIL_BROWSER") == "1":
            click = await _click(detail, listing, width)
            body = click["body"]
        result = await a.post("/api/mail/info/done", json=body)
        assert result.is_success
        other = "later" if target == "first" else "first"
        second = httpx.ASGITransport(app=a._transport.app, client=("127.0.0.1", 5001))
        async with httpx.AsyncClient(transport=second, base_url=a.base_url) as b:
            remaining = await todos(b)
            after = (await read(b, other))["thread"]
            assert body == {"ids": [target]}
            assert remaining == {other}
            reopened = await read(b, target)
            closed = reopened["thread"]
            assert not closed["action"] and not closed["action_msg_id"] and not closed["due"]
            assert closed["summary"] == "摘要" + target
            # 直接从待办列表打开同一会话，不能再把已处理的最新原信当待办。
            refreshed = (await b.get("/api/mailbox/threads?tab=todo")).json()
            listed = refreshed["threads"]
            assert len(listed) == 1 and listed[0]["has_action"]
            assert listed[0]["action"] != actions[target]
            thread = (await b.get("/api/mailbox/threads/paper")).json()["thread"]
            assert thread["action_msg_id"] == other and thread["action"] == actions[other]
            assert thread["summary"] == "摘要" + other
            assert after["action"] == actions[other]
            assert after["due"] == (due.isoformat() if other == "first" else None)
            assert detail["thread"]["action"] == actions[target]
            if os.environ.get("HAKONIWA_TEST_MAIL_BROWSER") == "1":
                assert actions[target] in click["text"]
                assert click["summary"] == "摘要" + target
                second_width = 1200 if width == 390 else 390
                assert await _click(reopened, refreshed, second_width) == {"summary": "摘要" + target, "due": []}
                assert bool(click["due"]) == (target == "first")
            await add("third", 1)
            await reject_legacy_click()  # Only one of the two stale IDs is still pending.
            assert await todos(b) == {other, "third"}
            assert (await read(b, "third"))["thread"]["action"] == actions["third"]
            assert (await b.post("/api/mail/info/done", json={"ids": [other, "third"], "scope": "group"})).json()["done"] == 2
            assert await todos(a) == set()
        assert not fake.sent and not gateway.calls
