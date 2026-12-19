"""Read-only status and a delayed receipt must agree on the same *original* owner turn."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control_tool, commission_recall, nijika_bridge as bridge, plain_chat, t3_chat_bridge as receipts
from hakoniwa.seal import Sealer
from test_bg_control import HER, _claim, _dispatch
from test_workshop_origin_recall import _owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize("change", ["normal", "rebound", "binding_only", "cancelled", "private", "wake_private", "background", "background_patrol"])
async def test_notice_matches_origin_after_claim(pool, clean, settings, monkeypatch, change):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    brain = SimpleNamespace(settings=settings, live_runs={})
    push, notify = AsyncMock(), AsyncMock()
    monkeypatch.setattr(bridge.notify, "push", push)
    monkeypatch.setattr(bridge.apns, "should_suppress_talk_push", AsyncMock(return_value=False))
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", notify)
    monkeypatch.setattr(bridge, "_T3_WATCH_CLAIM_HOOK", receipts.prepare_t3_watch_claim)
    monkeypatch.setattr(bridge, "_T3_WATCH_COMPLETE_HOOK", receipts.on_t3_watch_task_complete)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        other = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid, owner = await _owner(c, st, tid, "合成委托：配乐检查")
        foreign, _, _ = await _owner(c, st, other, "合成委托：配乐检查")
        if change.startswith("background"):
            notice = await _dispatch(st, monkeypatch, rid, owner, "配乐检查")
            assert (await _claim(pool, st.sealer))["task_id"] == notice
            if change == "background_patrol":
                await bridge.complete_task(pool, st.sealer, None, {"task_id": notice, "status": "error", "error": "合成错误"})
        else:
            watch = {"origin": "chat", "tell_thread": tid}
            await receipts.reserve_start_receipt(st, owner, "start", "dev", "合成", "配乐", watch=watch)
            await receipts.record_start_receipt(st, owner, "start", {"outcome": "failed"})
        # The last user message at inspection is not necessarily the issuing message.
        await _owner(c, st, tid, "顺便聊点别的")
        if change != "background":
            reconcile = AsyncMock()
            assert await receipts.inspect_start_receipts(st, reconcile_start=reconcile) == 1
            reconcile.assert_not_called()
            task = (await bridge.poll_and_claim(pool, st.sealer, host="isolated", lane="bg", wait_sec=0))["task"]
            assert task["job"] == "start_receipt"
            assert task["context"]["receipt_key"] == ("background" if change == "background_patrol" else "start")
            notice = task["task_id"]
        current, run, front = await _owner(c, st, tid, "上次那件事后来呢？")
        monkeypatch.setattr(bridge, "current_mcp_turn_meta",
                            lambda: {"run_id": run, "task_id": front, "lane": "chat"})

        async def lookup():
            async with c.transaction(readonly=True):
                result = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=current)
                explicit = await commission_recall.read(c, st.sealer, thread_id=tid, current_message_id=current,
                                                        origin_message_id=mid)
                wrong = await commission_recall.read(c, st.sealer, thread_id=other, current_message_id=foreign,
                                                     origin_message_id=mid)
                assert wrong["match"] == "not_found"
            control = await bg_control_tool.control_op(st, HER, op="status", task_id=0, origin_message_id=mid)
            assert explicit == control
            assert {k: v for k, v in result.items() if k != "guidance"} == {
                k: v for k, v in control.items() if k != "guidance"
            }
            if result.get("match") == "unique":
                assert "不证明另一句同名请求已接手" in result["guidance"]
                assert "previous_message=true" in result["guidance"]
                assert "不证明另一句同名请求已接手" not in control["guidance"]
                assert "previous_message=true" not in control["guidance"]
                assert result["guidance"] != control["guidance"]
                if result.get("launch_scope") == "attempt":
                    assert "不等于用户已读" in result["guidance"] and "不等于用户已读" in control["guidance"]
            else:
                assert result == control
            return result

        before = await lookup()
        assert before["origin"]["origin_message_id"] == mid
        if not change.startswith("background"):
            assert before["status"] == "launch_failed"
        if change in ("rebound", "binding_only"):
            await receipts.record_start_receipt(st, owner, "start", {"thread_id": "recovered"})
            if change == "rebound":
                assert await receipts.register_start_watch(st, owner, "start", env_id="dev", thread_id="recovered",
                                                           title="配乐", **watch)
        elif change == "cancelled":
            await c.execute("UPDATE nijika_inbox SET bridge_status='cancelled' WHERE id=$1", owner)
        elif change == "private":
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", owner)
        elif change == "wake_private":
            # A stored wake can still carry the isolation decision when the top-level flag is missing.
            await c.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,wake,no_observe}','true') WHERE id=$1", owner)

        marker = "合成配乐检查回报：缺第七段。" if change == "background" else "合成配乐检查：这次启动没有成功。"
        cut = await c.fetchval("SELECT max(id) FROM chat_messages")
        for _ in range(2):
            await bridge.complete_task(pool, st.sealer, brain, {"task_id": notice, "status": "done", "reply": marker})
        got = await lookup()
        rows = await c.fetch("SELECT id,thread_id,parts,role,status FROM chat_messages WHERE id>$1", cut)
        reach = await c.fetch("SELECT message_id FROM her_reach_log WHERE message_id>$1", cut)
        unread = await c.fetch("SELECT id FROM chat_threads WHERE unread_at IS NOT NULL")
        if change != "background":
            push.assert_not_awaited()
            notify.assert_not_awaited()
        if change in ("normal", "background", "background_patrol"):
            assert len(rows) == 1 and rows[0]["thread_id"] == tid and rows[0]["status"] == "done"
            parts = plain_chat._parts(st.sealer, rows[0]["parts"])
            assert rows[0]["role"] == "assistant" and plain_chat._plain(parts) == marker
            assert [p["message_id"] for p in parts if p["type"] == "reply_to"] == [mid]
            assert [r["message_id"] for r in reach] == [rows[0]["id"]]
            assert [r["id"] for r in unread] == [tid]
            if change == "background":
                assert got["receipt"]["state"] == "completed" and got["summary"] == marker
                assert got["delivery_message_id"] == rows[0]["id"]
                push.assert_awaited_once()
                notify.assert_awaited_once()
                assert notify.await_args.kwargs["action_meta"] == {"chat_thread_id": tid, "message_id": rows[0]["id"]}
            elif change == "background_patrol":
                assert got["bridge_status"] == "error" and got["receipt"]["state"] == "unknown"
            else:
                assert got["status"] == "launch_failed" and not got["release_verified"]
        else:
            if change in ("rebound", "binding_only"):
                assert got["status"] == "unconfirmed" and got["origin"]["workshop_thread_id"] == "recovered"
            else:
                assert got["match"] == "not_found"
            assert not rows and not reach and not unread
