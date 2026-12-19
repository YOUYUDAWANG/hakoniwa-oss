"""A dispatch can change while its attachment is being checked. No live hand or model."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control_tool, blobstore, confirm_cards, hands, nijika_bridge as bridge
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_butler import OWNER
from test_desk_dispatch_access import _ask
from test_dispatch_recall import _item, _turn


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("change", ["new_report", "stop", "other", "duplicate", "revoke"])
async def test_dispatch_read_does_not_mix_revision_and_delivery(pool, clean, settings, monkeypatch, change):
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal, settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    async with pool.acquire() as writer:
        tid = await writer.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, run = await _turn(writer, seal, tid, "两份合成原稿")
        first = await _item(writer, seal, run, "first")
        other = await _item(writer, seal, run, "other")
        await bridge.ensure_state_row(writer)
        await writer.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
        assert await hands.save_report(writer, seal, "first", "第一份报告") == first
        await writer.execute("""INSERT INTO chat_files(id,name,mime,size,data,origin)
            VALUES('revision-a',$1,'text/plain',3,$2,'bridge_upload')""", seal.seal("旧稿.txt"), seal.seal_bytes(b"old"))
        task = (await bridge.poll_and_claim(pool, seal, host="isolated", wait_sec=0, lane="bg"))["task"]
        await bridge.complete_task(pool, seal, None, {"task_id": task["task_id"], "status": "done",
                                                     "reply": "原先那版：[查看](/api/chat/files/revision-a)"})
        await _ask(writer, st, tid, first, monkeypatch)

        async def status():
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0)

        before = await status()
        assert before["artifacts"] and before["receipt"]["state"] == "needs_review"
        verify = blobstore.verified_chat_file_name
        reads = 0

        async def change_after_open(reader, candidate, **kwargs):
            nonlocal reads
            name = await verify(reader, candidate, **kwargs)
            assert name and reader.get_server_pid() != writer.get_server_pid()
            reads += 1
            if change == "stop":
                await confirm_cards.verify_dispatch(writer, st.brain.env(), first, "cancelled", "不再继续", OWNER)
            else:
                key = "other" if change == "other" else "first"
                body = "第一份报告" if change == "duplicate" else "修订报告"
                assert await hands.save_report(writer, seal, key, body) == (other if change == "other" else first)
            if change == "revoke":
                await writer.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1",
                                     run, seal.seal('{"no_observe":true}'))
            return name

        with monkeypatch.context() as patch:
            patch.setattr(blobstore, "verified_chat_file_name", change_after_open)
            result = await status()
        assert reads == 1
        if change in ("other", "duplicate"):
            assert result == before
            return
        if change == "revoke":
            assert result["match"] == "not_found"
            assert not {"receipt", "summary", "origin", "artifacts", "delivery_message_id"}.intersection(result)
            return
        assert result["match"] == "incomplete"
        assert result["origin"] == before["origin"] and result["item_id"] == first
        assert not {"receipt", "summary", "artifacts", "delivery_message_id"}.intersection(result)
        latest = await status()
        if change == "stop":
            assert latest["receipt"]["state"] == "cancelled" and latest["receipt"]["latest_goal"] == "not_met_by_this_run"
        else:
            assert latest["receipt"]["report_id"] != before["receipt"]["report_id"]
            assert not latest["delivery_message_id"] and not latest["artifacts"]
        assert await writer.fetchval("SELECT thread_id FROM chat_messages WHERE id=$1", before["delivery_message_id"]) == tid
