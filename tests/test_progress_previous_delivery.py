"""An earlier delivery can be partially readable even after a changed verdict."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, chat_main, confirm_cards, hands, http_core, nijika_bridge as bridge, plain_chat
from test_butler import OWNER
from test_dispatch_recall import _item, _turn
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_dispatch_partial_originals_survive_changed_verdict(pool, chat_clean, settings, monkeypatch):
    gateway, push = Gateway(), AsyncMock()
    monkeypatch.setattr(bridge, "_push_told", push)
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    settings = settings.model_copy(update={"background_loops": False})
    async with running(settings, monkeypatch, gateway, owner=False) as ac, pool.acquire() as c:
        st = http_core.state
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        seal = st.sealer
        tid = await chat_main.ensure_main_thread(c, seal)
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        mid, rid = await _turn(c, seal, tid, "核对合成展签")
        iid = await _item(c, seal, rid, "one")
        twin, other = await _turn(c, seal, tid, "核对合成展签")
        await _item(c, seal, other, "two")
        await c.executemany(
            """INSERT INTO chat_files(id,name,mime,size,data,origin)
               VALUES($1,$2,'text/plain',3,$3,'bridge_upload')""",
            [(key, seal.seal(key + ".txt"), seal.seal_bytes(data))
             for key, data in (("card-a", b"one"), ("card-b", b"two"), ("card-c", b"tri"))],
        )
        assert await hands.save_report(c, seal, "one", "仅限内部的合成工作报告") == iid
        task = (await bridge.poll_and_claim(pool, seal, host="lab", lane="bg", wait_sec=0))["task"]
        assert task["context"]["item_id"] == iid
        reply = "当时交回：" + " ".join(f"[展签](/api/chat/files/card-{key})" for key in "abc")
        await bridge.complete_task(pool, seal, None, {"task_id": task["task_id"], "status": "done", "reply": reply})
        check = await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid, verify_spec=[
            {"type": "sql_scalar", "name": "report", "op": "eq", "expected": 1,
             "sql": "SELECT count(*) FROM hand_reports WHERE item_id=$1", "params": [iid]}])
        assert check["ok"]

        async def progress(message=mid):
            response = await ac.get(f"/api/chat/threads/{tid}/messages/{message}/progress")
            assert response.status_code == 200 and "仅限内部" not in response.text
            return response.json()

        async def snapshot():
            return await c.fetchrow("""SELECT (SELECT count(*) FROM nijika_inbox) AS tasks,
                (SELECT count(*) FROM chat_messages) AS messages, unread_at FROM chat_threads WHERE id=$1""", tid)

        before = await snapshot()
        complete = await progress()
        assert len(complete["files"]) == 3 and "程序核验通过" in complete["line"]
        await c.execute("UPDATE chat_files SET data=$1 WHERE id='card-b'", seal.seal_bytes(b"two")[:-1])
        assert (await ac.get("/api/chat/files/card-b")).status_code == 503
        with monkeypatch.context() as budget:
            budget.setattr(plain_chat, "MAX_MEDIA_UPLOAD", 3)
            partial = await progress()
            first, = partial["files"]
            assert (await ac.get(first["url"])).content == b"one"
            await confirm_cards.verify_dispatch(c, st.brain.env(), iid, "cancelled", "合成改判", OWNER)
            changed = await progress()
            assert changed == await progress()
            assert "已取消" in changed["line"] and "核验通过" not in changed["line"]
            assert changed["files"] == [first] and changed["reply"] == complete["reply"]
        reopened = await progress()
        assert len(reopened["files"]) == 2 and (await ac.get(reopened["files"][1]["url"])).content == b"tri"
        assert "未核实" not in reopened["line"] and "已取消" in reopened["line"]
        with monkeypatch.context() as budget:
            budget.setattr(plain_chat, "MAX_MEDIA_UPLOAD", 2)
            none_checked = await progress()
            assert not none_checked["files"] and "当时的附件：1 份暂时打不开，2 份未核实。" in none_checked["line"]
        await c.execute("UPDATE chat_files SET data=NULL WHERE id IN ('card-a','card-c')")
        gone = await progress()
        assert not gone["files"] and "当时的附件：3 份暂时打不开。" in gone["line"]
        other_progress = await progress(twin)
        assert not other_progress["files"] and "还没收到结果" in other_progress["line"]
        assert await snapshot() == before and push.await_count == 1 and not gateway.calls
        assert "3 份可打开" in complete["line"]
        for state in (partial, changed):
            assert "当时的附件：1 份可打开，1 份暂时打不开，1 份未核实。" in state["line"]
        assert "当时的附件：2 份可打开，1 份暂时打不开。" in reopened["line"]
