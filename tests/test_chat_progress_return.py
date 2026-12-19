"""A real background return in temporary PostgreSQL; no worker, model, or device push."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import apns, auth, blobstore, http_core, nijika_bridge as bridge, plain_chat
from test_bg_control import _claim, _dispatch
from test_butler import FakeLLM, make_brain
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
async def test_posted_bg_result_in_chat_and_on_recent_receipt(pool, clean, settings, monkeypatch):
    llm = FakeLLM()
    brain, _ = await make_brain(pool, settings, llm)
    seal = brain.sealer
    st = SimpleNamespace(pool=pool, brain=brain, sealer=seal, settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    app = Starlette(routes=plain_chat.routes())
    async with (pool.acquire() as c,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac):
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, front = await _owner(c, st, tid, "发一份夜景方案")
        bid = await _dispatch(st, monkeypatch, rid, front, "夜景方案")
        assert (await _claim(pool, seal))["task_id"] == bid
        await _owner(c, st, tid, "中途聊点别的")
        await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                           VALUES('night-file',$1,'text/plain',5,$2,'bridge_upload')""",
                        seal.seal("夜景.txt"), seal.seal_bytes(b"night"))
        await bridge.apply_progress(pool, None, {"task_id": bid, "tool_done": {"id": "sample", "tool": "write_file"}})
        await bridge.complete_task(pool, seal, None, {"task_id": bid, "status": "done",
            "reply": "结果给你：[夜景方案](/api/chat/files/night-file)"})
        get = f"/api/chat/threads/{tid}/messages/{mid}/progress"
        side = f"/api/chat/side?thread={tid}&collaboration=1"
        count = await c.fetchval("SELECT count(*) FROM nijika_inbox")
        progress = (await ac.get(get)).json()
        assert "结果给你" in progress["reply"]
        assert progress["files"] == [{"name": "夜景.txt", "url": "/api/chat/files/night-file"}]
        assert (await ac.get(progress["files"][0]["url"])).content == b"night"
        delivered, = await c.fetch("""SELECT m.id,m.parts FROM her_reach_log l JOIN chat_messages m ON l.message_id=m.id
            JOIN nijika_inbox i ON i.delivery_key=l.delivery_key WHERE i.id=$1 AND m.thread_id=$2 AND l.held=''""", bid, tid)
        assert any(p.get("message_id") == mid for p in plain_chat._parts(seal, delivered["parts"]) if p["type"] == "reply_to")
        unread = await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid)

        async def receipts():
            with monkeypatch.context() as guard:
                def forbid(*a, **kw):
                    pytest.fail("A sidebar poll must not read file contents")
                guard.setattr(type(seal), "open_bytes", forbid)
                guard.setattr(blobstore, "get", forbid)
                return (await ac.get(side)).json()["collaboration_receipts"]

        recent, = await receipts()
        assert recent["files"] == [{"name": "夜景.txt", "file_id": "night-file"}]
        assert (await ac.get(f'/api/chat/files/{recent["files"][0]["file_id"]}')).content == b"night"
        assert await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid) == unread
        await c.execute("UPDATE chat_files SET data=NULL WHERE id='night-file'")
        assert (await receipts())[0]["files"] == []
        await c.execute("UPDATE chat_files SET data=$1 WHERE id='night-file'", seal.seal_bytes(b"night"))
        assert (await receipts())[0]["files"] == recent["files"]
        # The same filename or URL elsewhere is not proof of delivery by this commission.
        await c.execute("""INSERT INTO chat_messages(thread_id,role,speaker,parts,status)
            VALUES($1,'assistant','nijika',$2,'done')""", tid, delivered["parts"])
        await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", delivered["id"],
                        plain_chat._seal_parts(seal, [{"type": "text", "text": "https://other.invalid/api/chat/files/night-file"}]))
        assert (await receipts())[0]["files"] == []
        await c.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", delivered["id"], delivered["parts"])
        await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", rid,
                        seal.seal('{"wake":{"no_observe":true}}'))
        assert await receipts() == [] and (await ac.get(get)).json()["files"] == []
        assert await c.fetchval("SELECT parts FROM chat_messages WHERE id=$1", delivered["id"]) == delivered["parts"]
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == count and not llm.requests


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("silent", [False, True])
async def test_progress_checks_only_the_published_result(pool, clean, settings, monkeypatch, silent):
    """A stored receipt isn't necessary for delivery; it isn't sufficient either."""
    brain, _ = await make_brain(pool, settings, FakeLLM())
    seal = brain.sealer
    st = SimpleNamespace(pool=pool, brain=brain, sealer=seal, settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    app = Starlette(routes=plain_chat.routes())
    async with (pool.acquire() as c,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac):
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, front = await _owner(c, st, tid, "再看一份夜景")
        bid = await _dispatch(st, monkeypatch, rid, front, "夜景")
        assert (await _claim(pool, seal))["task_id"] == bid
        await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                           VALUES('sky',$1,'text/plain',3,$2,'bridge_upload')""",
                        seal.seal("原稿.txt"), seal.seal_bytes(b"sky"))
        reply = "夜间草案：[文件](/api/chat/files/sky)"
        if silent:
            await bridge.apply_progress(pool, None, {"task_id": bid, "tool_done": {"id": "1", "tool": "write_file"}})
            reply += "\n（不打扰）"
        for _ in range(2):
            await bridge.complete_task(pool, seal, None, {"task_id": bid, "status": "done", "reply": reply})
        get = f"/api/chat/threads/{tid}/messages/{mid}/progress"
        progress = (await ac.get(get)).json()
        assert (await ac.get(get)).json() == progress
        assert await c.fetchval("""SELECT count(*) FROM her_reach_log l JOIN nijika_inbox i
                                ON i.delivery_key=l.delivery_key WHERE i.id=$1 AND l.held=''""", bid) == int(not silent)
        assert await c.fetchval("SELECT payload #> '{control,receipt}' IS NOT NULL FROM nijika_inbox WHERE id=$1", bid) is silent
        if silent:
            assert not progress["files"] and not progress["reply"]
            assert "不能确认" in progress["line"] and "原件" not in progress["line"]
        else:
            file, = progress["files"]
            assert file["name"] == "原稿.txt" and (await ac.get(file["url"])).content == b"sky"
            await c.execute("UPDATE chat_files SET data=NULL WHERE id='sky'")
            assert "暂时打不开" in (await ac.get(get)).json()["line"]
