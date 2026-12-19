"""Two synthetic clients closing the same captured set. No provider or push writes."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import apns, http_core, mail
from test_mailbox import FakeGmail, connect_account
from test_plain_chat import Gateway, running


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["partial", "already", "unknown", "withdrawn", "mixed", "normal", "simultaneous"])
async def test_mail_done_receipt(pool, clean, settings, monkeypatch, case):
    gateway, fake, sync = Gateway(), FakeGmail(), AsyncMock()
    monkeypatch.setattr(http_core.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    monkeypatch.setattr(apns, "enqueue_decide_sync", sync)

    async def add(mid):
        await pool.execute(
            """WITH msg AS (
                    INSERT INTO mail_messages(id, account, received_at, sender_domain, status, thread_id)
                    VALUES ($1, 'me@example.com', now(), 'example.edu', 'done', 'paper')
                    RETURNING id, account, received_at, sender_domain
               )
               INSERT INTO mail_info(message_id, account, received_at, sender_domain, kind, needs_action)
               SELECT id, account, received_at, sender_domain, 'school', true FROM msg""", mid)

    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as a:
        await connect_account(pool, http_core.state.sealer)
        ids = ["A", "B"] if case in ("partial", "already", "normal", "simultaneous") else ["A"]
        if case == "mixed":
            ids = ["A", "B", "C", "D"]
        for mid in ids:
            await add(mid)
        await pool.execute(
            """INSERT INTO butler_items(key,mode,kind,title,why,action,undo,status)
               VALUES ($1,'suggested','提醒','test','test',$2,$2,'open')""",
            mail.todo_key("example.edu", "school"), http_core.state.sealer.seal("{}"))
        second = httpx.ASGITransport(app=a._transport.app, client=("127.0.0.1", 5001))
        async with httpx.AsyncClient(transport=second, base_url=a.base_url) as b:
            card, = (await b.get("/api/space/decide")).json()["mail_todo"]
            assert set(card["ids"]) == set(ids)
            await add("new")
            if case in ("partial", "already", "mixed"):
                assert (await a.post("/api/mail/info/A/done")).is_success
            if case == "already":
                assert (await a.post("/api/mail/info/B/done")).is_success
            if case in ("unknown", "mixed"):
                await pool.execute("DELETE FROM mail_info WHERE message_id=$1", "C" if case == "mixed" else "A")
            if case in ("withdrawn", "mixed"):
                await pool.execute("UPDATE mail_info SET needs_action=false WHERE message_id=$1", "D" if case == "mixed" else "A")
            sync.reset_mock()
            path, body = "/api/mail/info/done", {"ids": card["ids"]}
            if len(ids) > 1:
                body["scope"] = "group"
            if case == "simultaneous":
                reverse = {"ids": list(reversed(card["ids"])), "scope": "group"}
                results = await asyncio.gather(a.post(path, json=reverse), b.post(path, json=body))
                res, repeated = sorted(results, key=lambda r: r.status_code)
                assert repeated.status_code == 404 and repeated.json()["done"] == 0
                assert repeated.json()["already_done"] == 2
            else:
                res = await b.post(path, json=body)
            rec = res.json()
            done, already, unavailable = {
                "normal": (2, 0, 0), "simultaneous": (2, 0, 0), "partial": (1, 1, 0), "already": (0, 2, 0),
                "unknown": (0, 0, 1), "withdrawn": (0, 0, 1), "mixed": (1, 1, 2),
            }[case]
            assert res.status_code == (200 if done else 404)
            assert rec["ok"] == bool(done) and rec["done"] == done
            assert f"本次标记 {done} 封" in rec["detail"]
            if already:
                assert f"{already} 封此前已处理" in rec["detail"]
            if unavailable:
                assert f"{unavailable} 封不再是待办或未找到" in rec["detail"]
            assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM mail_info WHERE (NOT needs_action OR message_id='new') AND done_at IS NOT NULL)")
            assert rec["already_done"] == already and rec["unavailable"] == unavailable
            assert sync.await_count == int(done > 0)
            assert await pool.fetchval("SELECT status FROM butler_items WHERE key=$1", mail.todo_key("example.edu", "school")) == "open"
            remaining = (await a.get("/api/space/decide")).json()["mail_todo"]
            assert [mid for group in remaining for mid in group["ids"]] == ["new"]
            assert not fake.sent and not gateway.calls
