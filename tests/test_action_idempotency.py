"""箱庭第四阶段 4B：幂等回执、未知态、高风险禁止自动重试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import action_lifecycle, follow, hands
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer
from test_butler import TODAY, FakeLLM, make_brain


def test_can_auto_retry_blocks_unknown_and_high_risk():
    ok, _ = action_lifecycle.can_auto_retry({"effect_class": "hub_dispatch", "effect_state": "failed", "auto_retry_count": 0})
    assert ok
    ok, why = action_lifecycle.can_auto_retry({"effect_class": "mail", "effect_state": "failed"})
    assert not ok and "高风险" in why
    ok, why = action_lifecycle.can_auto_retry({"effect_class": "hub_dispatch", "effect_state": "unknown"})
    assert not ok and "未知" in why
    ok, why = action_lifecycle.can_auto_retry({"effect_class": "hub_dispatch", "effect_state": "submitted"})
    assert not ok and "已提交" in why


@pytest.mark.asyncio(loop_scope="session")
async def test_duplicate_hand_report_is_idempotent(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        iid = await items.create(
            c, seal, run_id=None, key="d:rr", mode="suggested", kind="派活", title="回执幂等",
            why="", action={"type": "dispatch", "project": "箱庭", "task": "x"}, status="accepted",
            exec_={"event_id": "dispatch-rr-test", "state": "sent", "hand": "codex", "mode": "research"},
        )
        a = await hands.save_report(c, seal, "dispatch-rr-test", "实测退出码 0\n产物齐全", hand="codex", mode="research")
        b = await hands.save_report(c, seal, "dispatch-rr-test", "实测退出码 0\n产物齐全", hand="codex", mode="research")
        assert a == b == iid
        n = await c.fetchval("SELECT count(*) FROM hand_reports WHERE item_id=$1", iid)
        assert n == 1
        it = await items.get(c, seal, iid, TODAY)
        assert it["exec"]["state"] == "needs_review"
        assert it["exec"].get("last_report_receipt", "").startswith("rr:")


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_running_marks_effect_unknown(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        iid = await items.create(
            c, seal, run_id=None, key="d:stale", mode="suggested", kind="派活", title="中断",
            why="", action={"type": "dispatch", "project": "箱庭", "task": "y"}, status="running",
            exec_={"event_id": "dispatch-stale", "effect_state": "submitted", "effect_class": "hub_dispatch"},
        )
        await c.execute(
            "UPDATE butler_items SET decided_at = now() - interval '30 minutes' WHERE id=$1", iid
        )
        n = await follow.stale_running(c, minutes=15)
        assert n >= 1
        it = await items.get(c, seal, iid, TODAY)
        assert it["status"] == "failed"
        assert it["exec"]["effect_state"] == "unknown"
        ok, _ = action_lifecycle.can_auto_retry(it["exec"])
        assert not ok


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_task_does_not_overwrite_terminal(pool, clean, settings):
    from hakoniwa import nijika_bridge

    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        run_id = await c.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask','owner','t','running') RETURNING id"""
        )
        tid = await nijika_bridge.enqueue_task(
            c, seal, task_kind="user_chat", prompt="hi", sender="test",
            priority="normal", run_id=run_id, job="ask", context={}, persist_history=False,
        )
        await c.execute(
            "UPDATE nijika_inbox SET bridge_status='done', reply=$2, replied_at=now() WHERE id=$1",
            tid, seal.seal("先完成的答复"),
        )
    first = await nijika_bridge.complete_task(
        pool, seal, brain, {"task_id": tid, "run_id": run_id, "status": "done", "reply": "后到的覆盖？"},
    )
    assert first.get("already_complete") is True
    async with pool.acquire() as c:
        reply = seal.open(await c.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", tid))
        assert reply == "先完成的答复"
