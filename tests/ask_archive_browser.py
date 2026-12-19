"""Explicit browser regression: pytest tests/ask_archive_browser.py (isolated PG + Node Playwright)."""
import asyncio
import json
import socket
from pathlib import Path

import pytest
import uvicorn

from hakoniwa import hands, http_core, nijika_bridge, plain_chat
from test_dispatch_recall import _item, _turn
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, new_thread, running, until  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_renamed_archived_commission_reopens_from_another_login(pool, chat_clean, settings, monkeypatch):
    async def no_push(*args, **kwargs):
        pass

    monkeypatch.setattr(nijika_bridge, "_push_told", no_push)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    s = settings.model_copy(update={"origin": base, "allowed_hosts": f"testserver,127.0.0.1:{port}"})
    gateway = Gateway()
    async with running(s, monkeypatch, gateway, owner=False) as web:
        seal = http_core.state.sealer
        tokens = [await _owner_session(pool, s) for _ in range(2)]
        assert tokens[0] != tokens[1]
        web.cookies.set("hk_session", tokens[0])
        web.headers["origin"] = base
        tid, other = await new_thread(web), await new_thread(web)
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET title=$1 WHERE id=$2", seal.seal("白昼草稿"), tid)
            await c.execute("UPDATE chat_threads SET title=$1 WHERE id=$2", seal.seal("别的话题"), other)
            mid, rid = await _turn(c, seal, tid, "雨桥展签原始委托")
            await _turn(c, seal, other, "另一件无关的事")
            iid = await _item(c, seal, rid, "archive-event")
            await _turn(c, seal, tid, "趁等待说起了别的话题")
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            assert await hands.save_report(c, seal, "archive-event", "合成内部回报") == iid
            raw = b"synthetic archive result"
            await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                                VALUES('archive-test',$1,'text/plain',$2,$3,'bridge_upload')""",
                            seal.seal("展签.txt"), len(raw), seal.seal_bytes(raw))
            task = (await nijika_bridge.poll_and_claim(pool, seal, host="test", wait_sec=0, lane="bg"))["task"]
            await nijika_bridge.complete_task(pool, seal, None, {"task_id": task["task_id"], "status": "done",
                "reply": "雨桥展签已送到：[展签下载](/api/chat/files/archive-test)"})
            parts = plain_chat._parts(seal, await c.fetchval(
                "SELECT parts FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", tid))
            assert any(p["type"] == "reply_to" and p["message_id"] == mid for p in parts)
            # The original is just outside the first page, tied on updated_at with every other row.
            await c.execute("""INSERT INTO chat_threads(title,archived,updated_at)
                               SELECT $1,TRUE,(SELECT updated_at FROM chat_threads WHERE id=$2)
                               FROM generate_series(1,100)""", seal.seal("其他存档"), tid)
            before = await c.fetchrow("SELECT status,exec,action FROM butler_items WHERE id=$1", iid)

        srv = uvicorn.Server(uvicorn.Config(web._transport.app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
        serving = asyncio.create_task(srv.serve())
        try:
            await until(lambda: srv.started, 15)
            proc = await asyncio.create_subprocess_exec("node", str(Path(__file__).with_suffix(".mjs")), stdin=asyncio.subprocess.PIPE)
            try:
                await asyncio.wait_for(proc.communicate(json.dumps(dict(base=base, tokens=tokens, tid=tid)).encode()), 90)
                assert proc.returncode == 0
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    await proc.wait()
            async with pool.acquire() as c:
                assert await c.fetchrow("SELECT status,exec,action FROM butler_items WHERE id=$1", iid) == before
                row = await c.fetchrow("SELECT title,archived FROM chat_threads WHERE id=$1", tid)
                assert not row["archived"] and seal.open(row["title"]) == "夜景展签"
            assert not gateway.calls and not gateway.title_calls
        finally:
            srv.should_exit = True
            await serving
