"""原对话的最新一段才能消费回执未读；两个本人登录共享同一份记录。"""
from unittest.mock import AsyncMock

import httpx
import pytest

from hakoniwa import chat_main, http_core, nijika_bridge, plain_chat
from hakoniwa.seal import SealError
from test_bg_control import _claim, _dispatch
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["read", "head", "failed", "before_page", "after_page"])
async def test_original_result_read_snapshot(pool, chat_clean, settings, monkeypatch, case):
    monkeypatch.setattr(nijika_bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(nijika_bridge.apns, "notify_nijika_complete", AsyncMock())
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway, owner=False) as a:
        st = http_core.state
        a.cookies.set("hk_session", await _owner_session(pool, settings))
        a.headers["Origin"] = st.settings.origin
        phone = await _owner_session(pool, settings)
        assert phone != a.cookies["hk_session"]
        tid, other = await new_thread(a), await new_thread(a)
        path = f"/api/chat/threads/{tid}"
        async with pool.acquire() as c:
            user = await c.fetchval("""INSERT INTO chat_messages(thread_id,role,speaker,parts,status)
                VALUES($1,'user','user',$2,'done') RETURNING id""", tid,
                plain_chat._seal_parts(st.sealer, [{"type": "text", "text": "合成委托：检查两场排练"}]))
            rid = await c.fetchval("""INSERT INTO butler_runs(job,trigger,model,input,status,origin_thread_id,origin_message_id)
                VALUES('ask','owner','hermes-nijika',$1,'running',$2,$3) RETURNING id""", st.sealer.seal("检查排练"), tid, user)
            await c.execute("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id)
                VALUES($1,$2,'assistant','nijika',$3,'done',$4)""", tid, user,
                plain_chat._seal_parts(st.sealer, [{"type": "text", "text": "在核对。"}]), rid)
            qid = await c.fetchval("""INSERT INTO nijika_inbox(sender,task_kind,bridge_status,run_id,payload)
                VALUES('owner','user_chat','claimed',$1,$2) RETURNING id""", rid,
                {"context": {"chat_thread_id": tid, "actor": "owner:test", "wake": {"trusted_input": True}}})

        async def deliver(label):
            task = await _dispatch(st, monkeypatch, rid, qid, "核对合成" + label)
            assert (await _claim(pool, st.sealer))["task_id"] == task
            await nijika_bridge.complete_task(pool, st.sealer, None, {"task_id": task, "status": "done", "reply": label + "已核对。"})
            async with pool.acquire() as c:
                return await c.fetchval("SELECT max(id) FROM chat_messages WHERE thread_id=$1", tid)

        async def unread(client):
            return (await client.get("/api/chat/unread")).json()["threads"]

        first = await deliver("第一场")
        assert await unread(a) == 1
        if case == "read":
            for url in ("/api/chat/threads", "/api/chat/current", f"/api/chat/threads/by-root/{rid}",
                        f"/api/chat/side?thread={tid}&collaboration=1", f"/api/chat/watch-reply/{first}",
                        f"{path}?before_id={first}", f"/api/chat/threads/{other}"):
                assert (await a.get(url)).status_code == 200, url
                assert await unread(a) == 1, url
        elif case == "head":
            probe = await a.head(path)
            assert probe.status_code == 200 and not probe.content
            assert await unread(a) == 1
        elif case == "failed":
            with monkeypatch.context() as m:
                m.setattr(plain_chat, "_fresh_items", AsyncMock(side_effect=SealError("合成组装失败")))
                assert (await a.get(path)).status_code == 503
            assert await unread(a) == 1
        elif case == "before_page":
            assert (await a.get(path)).json()["messages"][-1]["id"] == first
            assert await unread(a) == 0

        latest = first
        with monkeypatch.context() as m:
            if case.endswith("_page"):
                original = chat_main.slice_thread_messages

                async def overlapping(*args, **kwargs):
                    nonlocal latest
                    if case == "before_page":
                        latest = await deliver("第二场")
                    page = await original(*args, **kwargs)
                    if case == "after_page":
                        latest = await deliver("第二场")
                    return page

                m.setattr(chat_main, "slice_thread_messages", overlapping)
            opened = (await a.get(path, params={"limit": 40})).json()
        if case.endswith("_page"):
            assert latest > first
        expected = first if case == "after_page" else latest
        assert opened["messages"][-1]["id"] == expected
        assert not opened["thread"]["unread"] and all("read_stamp" not in row for row in opened["messages"])
        assert any("第一场已核对" in str(msg["parts"]) for msg in opened["messages"])
        # 离线的 B 用自己的登录回到首页，未读只应来自 A 取完这一页之后才到达的结果。
        async with httpx.AsyncClient(transport=a._transport, base_url=str(a.base_url), cookies={"hk_session": phone}) as b:
            boot = (await b.get("/api/space/bootstrap")).json()
            assert boot["auth"]["logged_in"]
            assert boot["chat_unread"]["threads"] == int(case == "after_page")
            assert await unread(b) == int(case == "after_page")
            recovered = (await b.get(path)).json()
            assert recovered["thread"]["unread"] is False
            assert recovered["messages"][-1]["id"] == latest
            assert await unread(a) == 0
            assert gateway.calls == []
