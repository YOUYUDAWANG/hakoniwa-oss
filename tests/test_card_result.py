"""An execution ending, a verified result and a readable file are different facts."""
import pytest

from hakoniwa import blobstore, nijika_bridge as bridge, plain_chat
from test_bg_control import _claim
from test_card_followup import _answer
from test_card_next import _hand_off
from test_plain_chat import chat_clean  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("delivery", ["silent", "text", "files"])
async def test_answer_card_result_evidence(pool, chat_clean, settings, monkeypatch, delivery):
    async with _answer(pool, settings, monkeypatch, main=True) as (st, client, reply, task, _):
        run, tid = reply["run"], reply["thread"]
        bg = await _hand_off(st, monkeypatch, run, task, "只做一张封面")
        assert (await _claim(pool, st.sealer))["task_id"] == bg
        raw = b"synthetic draft"
        await pool.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
                           VALUES('first-proof',$1,'text/plain',$2,$3,'bridge_upload')""",
                           st.sealer.seal("初稿.txt"), len(raw), st.sealer.seal_bytes(raw))
        text = "全部已完成，已验过。"  # The worker’s own words are not verification.
        if delivery != "text":
            text += "：[初稿](/api/chat/files/first-proof)"
            await bridge.apply_progress(pool, None, {"task_id": bg, "tool_done": {"id": "demo", "tool": "write_file"}})
        if delivery == "silent":
            text += "\n（不打扰）"
        await bridge.complete_task(pool, st.sealer, None, {"task_id": bg, "status": "done", "reply": text})
        mid = await pool.fetchval("SELECT origin_message_id FROM butler_runs WHERE id=$1", run)
        count = await pool.fetchval("SELECT count(*) FROM nijika_inbox")

        async def passive():
            with monkeypatch.context() as guard:
                def fail(*a, **kw):
                    pytest.fail("Opening history or refreshing the card must not read the file")
                guard.setattr(blobstore, "get", fail)
                guard.setattr(type(st.sealer), "open_bytes", fail)
                desk = (await client.get(f"/api/butler/runs/{run}")).json()
                assert desk["answer"] == "请到主对话再说一遍。"
                messages = (await client.get(f"/api/chat/threads/{tid}?limit=20")).json()["messages"]
                answer, = [m for m in messages if m["parent_id"] == mid and m.get("card_followup")]
                assert answer["card_followup"] == desk["card_followup"]["line"]
                return answer["card_followup"]

        async def active():
            response = await client.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            return response.json()

        brief, verified = await passive(), await active()
        for line in (brief, verified["line"]):
            assert "执行已结束" in line and "成果待核实" in line and "已完成" not in line
        assert "原件" in brief and "可打开" not in brief
        if delivery == "silent":
            assert "不能确认有结果发回" in verified["line"]
            assert not verified["reply"] and not verified["files"]
        elif delivery == "text":
            assert verified["reply"] == text and not verified["files"]
            assert "未查到随附原件" in verified["line"]
        else:
            file, = verified["files"]
            assert "1 份" in verified["line"] and "可打开" in verified["line"]
            assert (await client.get(file["url"])).content == raw
            with monkeypatch.context() as limit:
                limit.setattr(plain_chat, "MAX_MEDIA_UPLOAD", len(raw)-1)
                limited = await active()
                assert "原件未核实" in limited["line"] and "打不开" not in limited["line"] and not limited["files"]
            await pool.execute("UPDATE chat_files SET data=NULL WHERE id='first-proof'")
            lost = await active()
            assert not lost["files"] and "暂时打不开" in lost["line"] and "可打开" not in lost["line"]
            assert (await client.get(file["url"])).status_code == 404
            assert await passive() == brief
        assert await pool.fetchval("SELECT count(*) FROM nijika_inbox") == count
