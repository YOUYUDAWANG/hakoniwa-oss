"""Opening an original message is a scoped lookup, never a second chat turn."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import auth, bg_control, bg_recall, hands, http_core, nijika_bridge as bridge, plain_chat
from test_bg_control import _claim, _ctl, _dispatch
from test_butler import FakeLLM, make_brain
from test_dispatch_recall import _item, _turn
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
async def test_return_to_message_after_amendment_and_delivery(pool, clean, settings, monkeypatch):
    llm = FakeLLM()
    brain, _ = await make_brain(pool, settings, llm)
    seal = brain.sealer
    st = SimpleNamespace(pool=pool, brain=brain, sealer=seal, settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    app = Starlette(routes=plain_chat.routes())
    async with (pool.acquire() as c,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac):
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, front = await _owner(c, st, tid, "给我看看初稿")
        url = f"/api/chat/threads/{tid}/messages/{mid}/progress"

        async def progress():
            reply = await ac.get(url)
            assert reply.status_code == 200 and not reply.json()["files"] and not reply.json().get("reply")
            assert "fixture_only" not in reply.text
            return reply.json()["line"]

        assert await progress() == "没找到与这句话明确关联的委托。"
        bid = await _dispatch(st, monkeypatch, rid, front, "初稿")
        assert await progress() == "还在排队。"
        assert (await _claim(pool, seal))["task_id"] == bid
        assert await progress() == "已接手，还没收到结果。"
        await bg_control.on_progress(c, bid, {"tool_start": {"tool": "fixture_only"}})
        assert await progress() == "已收到步骤开始记录，还没收到这一步的结束回执。"
        await bg_control.on_progress(c, bid, {"tool_done": {"tool": "fixture_only", "ok": False}})
        assert await progress() == "已有步骤返回，最终结果还没收到。"
        assert (await _ctl(st, "amend", bid, "只要夜景"))["ok"]
        assert await progress() == "已记录改口。已接手，还没收到结果。"
        await bridge.complete_task(pool, seal, None, {"task_id": bid, "status": "done",
            "reply": "旧稿", "unconsumed_steer": "只要夜景"})
        new, new_run = await _turn(c, seal, tid, "给我看看初稿")
        await _item(c, seal, new_run, "later")
        await hands.save_report(c, seal, "later", "没有发给用户的报告")
        await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                           VALUES('later',$1,'text/plain',5,$2,'bridge_upload')""",
                        seal.seal("新稿.txt"), seal.seal_bytes(b"later"))
        task = (await bridge.poll_and_claim(pool, seal, host="isolated", lane="bg", wait_sec=0))["task"]
        await bridge.complete_task(pool, seal, None, {"task_id": task["task_id"], "status": "done",
            "reply": "第二份已交回：[文件](/api/chat/files/later)"})
        count = await c.fetchval("SELECT count(*) FROM nijika_inbox")
        old = await ac.get(url)
        assert old.status_code == 200, old.text
        assert "旧" in old.json()["line"] and "改" in old.json()["line"] and not old.json()["files"]
        assert old.headers["cache-control"] == "no-store"
        later = f"/api/chat/threads/{tid}/messages/{new}/progress"
        reply = await ac.get(later)
        assert "没有发给用户的报告" not in reply.text and "第二份已交回" in reply.text
        assert "待核实" in reply.json()["line"] and "([附件])" not in reply.text
        file, = reply.json()["files"]
        assert file["name"] == "新稿.txt" and (await ac.get(file["url"])).content == b"later"
        await c.execute("UPDATE chat_files SET data=NULL WHERE id='later'")
        lost = (await ac.get(later)).json()
        assert not lost["files"] and "暂时" in lost["line"]
        await _item(c, seal, new_run, "twin")
        assert "不止" in (await ac.get(later)).json()["line"]
        opts = dict(thread_id=tid, current_message_id=0, origin_message_id=mid)
        choices, _ = await bg_recall.find_candidates(c, seal, **opts)
        assert len(choices) == 1
        await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", rid,
                        seal.seal('{"wake":{"no_observe":true}}'))
        denied = await ac.get(url)
        assert (await bg_recall.find_candidates(c, seal, **opts))[0] == []
        assert (await bg_recall.read_candidate(c, seal, choices[0], thread_id=tid))["match"] == "not_found"
        assert denied.status_code == 200 and "旧稿" not in denied.text and not denied.json()["files"]
        for wrong in ((tid+1, mid), (tid, 0), (tid, mid+1), (tid, 2**64)):
            assert (await ac.get("/api/chat/threads/%d/messages/%d/progress" % wrong)).status_code == 404
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == count and not llm.requests
