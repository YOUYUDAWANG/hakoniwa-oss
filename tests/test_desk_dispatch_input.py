"""A scoped question follows the selected dispatch to its own readable file, never its twin's."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request

from hakoniwa import auth, hands, http_core, mcp_tools, nijika_bridge as bridge, plain_chat
from test_bg_control import HER
from test_bubble_scope import _online
from test_butler import OWNER, FakeLLM, make_brain
from test_context_builder import _daemon
from test_dispatch_recall import _item, _turn


@pytest.mark.asyncio(loop_scope="session")
async def test_selected_item_prompt_status_and_file_agree(pool, clean, settings, monkeypatch):
    llm = FakeLLM()
    brain, _ = await make_brain(pool, settings, llm)
    seal = brain.sealer
    st = SimpleNamespace(pool=pool, brain=brain, sealer=seal, settings=settings,
                         auth=auth.Authenticator(pool, settings.model_copy(update={"dev_owner": True})))
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(mcp_tools, "_state", st)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(brain, "_kick_chat_title", lambda *_: None)
    await _online(pool, brain)
    app = Starlette(routes=plain_chat.routes())
    async with (pool.acquire() as c,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac):
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid = await _turn(c, seal, tid, "两份原稿都给我看看")
        selected = await _item(c, seal, rid, "first")
        await _item(c, seal, rid, "second")
        for key in ("first", "second"):
            await hands.save_report(c, seal, key, "内部回报")
            await c.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                               VALUES($1,$2,'text/plain',$3,$4,'bridge_upload')""",
                            key, seal.seal("原稿.txt"), len(key), seal.seal_bytes(key.encode()))
            task = (await bridge.poll_and_claim(pool, seal, host="isolated", lane="bg", wait_sec=0))["task"]
            await bridge.complete_task(pool, seal, None, {"task_id": task["task_id"], "status": "done",
                                                         "reply": f"合成初稿：[查看](/api/chat/files/{key})"})

        obj = f"item:{selected}"
        extra = await plain_chat._extra({"scope": {"area": "desk", "object": obj},
                                         "focus": {"kind": "butler_item", "id": obj, "title": "同名研究"}}, OWNER)
        current = await c.fetchval("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
             VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done') RETURNING id""",
                                   tid, plain_chat._seal_parts(seal, [{"type": "text", "text": "上次那件事后来呢？"}]))
        reply = await c.fetchval("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
             VALUES ($1,$2,'assistant','nijika',$3,'streaming') RETURNING id""", tid, current, plain_chat._seal_parts(seal, []))
        job = plain_chat.Job(message_id=reply, thread_id=tid, user_id=current, model="hermes-nijika",
                             actor=OWNER.actor, scopes=tuple(OWNER.scopes), pool=pool, sealer=seal, extra=extra)
        await plain_chat._start_nijika(job)
        front = (await bridge.poll_and_claim(pool, seal, host="isolated", lane="chat", wait_sec=0, env=brain))["task"]
        assert front["run_id"] == job.run_id
        prompt = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=front["prompt"], context=front["context"])
        assert obj in prompt and "本轮页面话题" in prompt and "内部回报" not in prompt
        assert "pulse_header" not in front["context"] and front["context"]["page_clock"] in prompt

        req = Request({"type": "http", "state": {"principal": HER}, "headers": []})
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=req, meta={
            "bridge_task_id": front["task_id"], "bridge_run_id": job.run_id, "bridge_lane": "chat"}))

        async def status():
            token = bridge.set_mcp_turn_meta(None)
            try:
                return await mcp_tools.hakoniwa_subconscious(ctx, op="status")
            finally:
                bridge.reset_mcp_turn_meta(token)

        count = await c.fetchval("SELECT count(*) FROM nijika_inbox")
        out = await status()
        assert out["match"] == "unique" and out["item_id"] == selected and out["origin"]["origin_message_id"] == mid
        assert out["delivery_message_id"] and out["receipt"]["latest_goal"] == "unverified"
        file, = out["artifacts"]
        assert (await ac.get(file["url"])).content == b"first"
        await c.execute("UPDATE chat_files SET data=NULL WHERE id='first'")
        lost = await status()
        assert lost["delivery_message_id"] == out["delivery_message_id"]
        assert lost["artifacts"] == [] and lost["unavailable_artifacts"] == 1
        assert (await ac.get(file["url"])).status_code == 404
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == count and not llm.requests
