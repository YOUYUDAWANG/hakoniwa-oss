"""箱庭第四阶段 4A：行动生命周期、证据分层、核验租约恢复。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import action_lifecycle, heart
from hakoniwa import card_actions as actions, confirm_cards as items
from hakoniwa.seal import Sealer
from test_butler import TODAY, FakeLLM, make_brain


def test_verify_phase_maps_pending_and_success():
    action = {"type": "dispatch", "task": "x"}
    assert action_lifecycle.verify_phase(action, "accepted", {}) == "pending_verify"
    assert action_lifecycle.verify_phase(action, "accepted", {"state": "needs_review"}) == "pending_verify"
    assert action_lifecycle.verify_phase(action, "accepted", {"state": "done", "verified_by": "butler"}) == "success"
    assert action_lifecycle.verify_phase(action, "done", {"state": "done", "verified_by": "devloop"}) == "pending_verify"
    assert action_lifecycle.verify_phase(action, "accepted", {"state": "done", "verified_by": "butler", "has_receipt": True}) == "success"
    assert action_lifecycle.verify_phase(action, "accepted", {"state": "failed", "verified_by": "butler"}) == "fail"
    assert action_lifecycle.verify_phase(action, "accepted", {"state": "queued"}) == "execute"
    stale = {
        "verify_phase": "verifying",
        "verify_started_at": (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(),
    }
    assert action_lifecycle.verify_phase(action, "accepted", stale) == "pending_verify"


def test_refuse_done_on_tool_ok_self_report():
    """证据分层诚实化：无真实回执且无外部凭据 refs 时如实记为 self_report，有实证才记 external_state。"""
    assert action_lifecycle.infer_evidence_class("") == "tool_ok"
    assert action_lifecycle.infer_evidence_class("我亲自测完了") == "self_report"
    assert action_lifecycle.infer_evidence_class("我亲自测完了", has_external_proof=True) == "external_state"
    assert action_lifecycle.infer_evidence_class("年轮记录 产物记录", "user_goal") == "user_goal"
    assert action_lifecycle.refuse_done_without_world_evidence("done", "tool_ok") is None
    assert action_lifecycle.refuse_done_without_world_evidence("done", "external_state") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_rejects_tool_ok_as_done(pool, clean, settings, file_receipt):
    """无文件哈希回执且无 refs 时如实落为 self_report；挂载真实回执后升级为 external_state。"""
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        iid = await items.create(
            c, seal, run_id=None, key="d:toolok", mode="suggested", kind="派活", title="测",
            why="", action={"type": "dispatch", "project": "年轮", "task": "x"}, status="accepted",
            exec_={"state": "needs_review", "reported_at": "2026-11-14T00:00:00+00:00"},
        )
        with pytest.raises(items.ItemError, match="实际检查依据"):
            await items.butler_verify_dispatch(c, brain.env(), iid, "done", "线上已生效", "")
        with pytest.raises(items.ItemError, match="另一张"):
            await items.butler_verify_dispatch(c, brain.env(), iid, "done", "已打开", "核对文件",
                                               refs=[{"kind": "report", "item_id": iid + 1}])
        self_checked = await items.butler_verify_dispatch(c, brain.env(), iid, "done", "已自述核对", "看了一下输出")
        assert self_checked["action"]["verification"]["evidence_class"] == "self_report"
        assert self_checked["exec"]["has_receipt"] is False
        parsed = actions.parse({"type": "dispatch", "project": "隔离", "task": "交文件", **file_receipt})
        await items.attach_verify_spec(c, iid, parsed["verify_spec"])
        for _ in range(2):
            checked = await items.butler_verify_dispatch(c, brain.env(), iid, "done", "已打开", "核对约定文件")
            assert checked["exec"]["verify_phase"] == "success"
            assert checked["action"]["verification"]["evidence_class"] == "external_state"
        assert await c.fetchval("SELECT count(*) FROM row_history WHERE row_id=$1 AND actor='butler:verify'", iid) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_verify_lease_is_reclaimed(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    started = (datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat()
    async with pool.acquire() as c:
        iid = await items.create(
            c, seal, run_id=None, key="d:lease", mode="suggested", kind="派活", title="租约",
            why="", action={"type": "dispatch", "project": "箱庭", "task": "y"}, status="accepted",
            exec_={
                "state": "needs_review",
                "verify_phase": "verifying",
                "verify_started_at": started,
                "verify_attempt_id": "abc",
            },
        )
        n = await items.reclaim_stale_verify_leases(c)
        assert n >= 1
        it = await items.get(c, seal, iid, TODAY)
        assert it["exec"]["verify_phase"] == "pending_verify"
        todo = await items.needs_verify(c, brain.env(), limit=5)
        assert any(x["id"] == iid for x in todo)


@pytest.mark.asyncio(loop_scope="session")
async def test_verify_writes_back_to_concern(pool, clean, settings, file_receipt):
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        assert await heart.add(c, seal, "user", "c:phase4a", "第四阶段核验写回", "测试", weight=2.0)
        iid = await items.create(
            c, seal, run_id=None, key="d:ck", mode="suggested", kind="派活", title="写回挂念",
            why="", action={"type": "dispatch", "project": "箱庭", "task": "z", "concern_key": "c:phase4a"},
            status="accepted", exec_={"state": "needs_review", **file_receipt}, concern_key="c:phase4a",
        )
        await items.butler_verify_dispatch(
            c, brain.env(), iid, "done", "挂念已同步", "年轮 ref 与 hand_report 一致",
            evidence_class="user_goal",
        )
        row = await c.fetchrow("SELECT view, status FROM concerns WHERE key=$1", "c:phase4a")
        assert row is not None
        view = seal.open(row["view"])
        assert "done" in view and "user_goal" in view
        assert row["status"] == "open"
