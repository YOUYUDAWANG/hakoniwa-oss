"""Synthetic worker reports and local scalar checks only. No backup files, worker or network."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import confirm_cards, dispatch_recall, hands, http_core, nijika_bridge as bridge
from test_dispatch_recall import _turn
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_failed_program_check_is_not_an_unchecked_report(pool, chat_clean, settings, monkeypatch):
    gateway, pushes = Gateway(), AsyncMock()
    monkeypatch.setattr(bridge, "_push_told", pushes)
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    async with running(settings.model_copy(update={"background_loops": False}), monkeypatch, gateway) as ac, pool.acquire() as c:
        st = http_core.state
        tid = await new_thread(ac)
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")

        async def claim():
            return (await bridge.poll_and_claim(pool, st.sealer, host="lab", lane="bg", wait_sec=0))["task"]

        async def commission(key, title):
            mid, rid = await _turn(c, st.sealer, tid, title)
            iid = await confirm_cards.create(
                c, st.sealer, run_id=rid, key=f"dispatch:{key}", mode="done", kind="派活", title=title, why="",
                action={"type": "dispatch", "task": title, "project": "合成", "to": "synthetic", "mode": "check"},
                status="accepted", exec_={"hand": "synthetic", "mode": "check", "event_id": key, "state": "sent"})
            for _ in range(2):
                assert await hands.save_report(c, st.sealer, key, "执行动作已结束。") == iid
            task = await claim()
            assert task["context"]["item_id"] == iid
            payload = {"task_id": task["task_id"], "status": "done", "reply": "执行方已交回报告。"}
            await bridge.complete_task(pool, st.sealer, None, payload)
            assert (await bridge.complete_task(pool, st.sealer, None, payload))["already_complete"]
            return {"item_id": iid, "origin_message_id": mid}

        async def read(origin):
            result = await dispatch_recall.read_candidate(c, st.sealer, origin, thread_id=tid)
            url = f"/api/chat/threads/{tid}/messages/{origin['origin_message_id']}/progress"
            progress = (await ac.get(url)).json()
            side = (await ac.get(f"/api/chat/side?thread={tid}")).json()["tasks"]
            task, = [t for t in side if t.get("item_id") == origin["item_id"]]
            assert progress["reply"] == "执行方已交回报告。" and result["delivery_message_id"]
            return result["receipt"], progress["line"], task["status_text"], task["phase"]

        first = await commission("one", "核对合成备份")
        twin = await commission("two", "核对合成备份")
        other = await commission("three", "整理合成目录")
        before = await read(first)
        assert before[0]["verify_phase"] == "pending_verify" and before[3] == "waiting"
        iid = first["item_id"]
        # Keep the original condition fixed. Only a synthetic, local fact changes.
        await c.execute("CREATE TEMP TABLE check_fixture (item_id bigint PRIMARY KEY)")
        await confirm_cards.attach_verify_spec(c, iid, [
            {"type": "sql_scalar", "name": "private_fixture", "op": "eq", "expected": 1,
             "sql": "SELECT count(*) FROM check_fixture WHERE item_id=$1", "params": [iid]}])
        for _ in range(2):
            check = await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid)
            assert check["detail"]["failed"] == ["private_fixture"] and check["detail"]["checks"][0]["detail"] == "SELECT=0 (eq 1)"
            assert not check["ok"] and check["state"] == "needs_review"
        failed = await read(first)
        for peer in (twin, other):
            assert (await read(peer))[1:] == before[1:]
        assert await claim() is None and pushes.await_count == 3
        await c.execute("INSERT INTO check_fixture VALUES ($1)", iid)
        assert (await confirm_cards.program_verify_dispatch(c, st.brain.env(), iid))["ok"]
        recovered = await read(first)
        assert not gateway.calls and await claim() is None and pushes.await_count == 3
        assert await c.fetchval("SELECT count(*) FROM hand_reports") == 3
        assert before[0]["report_id"] == failed[0]["report_id"] == recovered[0]["report_id"]
        assert not before[0].get("prior_check_not_passed") and failed[0]["prior_check_not_passed"]
        assert not recovered[0].get("prior_check_not_passed")
        assert "private_fixture" not in str(failed) and "SELECT" not in str(failed)
        assert failed[3] == "waiting" and failed[0]["latest_goal"] == "unverified"
        assert all("核验未通过" in text and "复核" in text for text in failed[1:3])
        assert recovered[3] == "done" and recovered[0]["evidence_source"] == "program_checks"
        assert all("核验通过" in text for text in recovered[1:3])


def test_bad_contract_or_missing_check_is_not_a_failed_check():
    probe = {"name": "fixture", "type": "sql_scalar", "ok": False}
    detail = {"ok": False, "checked_count": 1, "passed_count": 0, "failed": ["fixture"], "checks": [probe]}
    execution = {"state": "needs_review", "verify_detail": detail}
    for invalid in (None, {"error": "verify_spec_invalid", "ok": False, "checks": []}, detail | {"failed": ["other"]},
                    detail | {"checked_count": True}, detail | {"checks": [probe | {"ok": "false"}]}):
        assert not confirm_cards.prior_check_not_passed(execution | {"verify_detail": invalid})
    for final in ({"state": "done"}, {"state": "cancelled"}, {"run_failure": {"reason": "synthetic"}},
                  {"verified_by": "program"}):
        assert not confirm_cards.prior_check_not_passed(execution | final)
