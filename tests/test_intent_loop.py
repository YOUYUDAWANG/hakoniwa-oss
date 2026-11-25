"""箱庭第四阶段 4C：目标未达成不结案、卡住重评、意图快照。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import domains, heart, intent_loop, trajectory
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer
from test_butler import TODAY, FakeLLM, make_brain


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_chat_holds_goal_across_days_until_explicit_resume(pool, clean, settings):
    """暂停的挂念仍禁止自动派活（显式暂停受尊重；不再靠 chat_bridge 隐形正则偷改目标状态）。"""
    from hakoniwa import card_actions as actions
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        gid = await c.fetchval("""INSERT INTO goals(title,area,target_date,created_by,source)
            VALUES('论文','学习',$1,'fixture','test') RETURNING id""", TODAY)
        now_t = datetime.now(timezone.utc)
        await heart.add(c, brain.sealer, "user", f"goal:{gid}", "论文", "虚构场景")
        await heart.set_paused(c, brain.sealer, None, f"goal:{gid}", True, now_t)
        assert await heart.is_concern_paused(c, f"goal:{gid}")
        with pytest.raises(actions.ActionError, match="暂停"):
            await actions.check(c, brain.env(), {"type": "dispatch", "concern_key": f"goal:{gid}"}, direct=False)
        await heart.set_paused(c, brain.sealer, None, f"goal:{gid}", False, now_t)
        assert not await heart.is_concern_paused(c, f"goal:{gid}")


def test_goal_progress_distinguishes_action_vs_goal():
    a = intent_loop.goal_progress_after_verify(outcome="done", evidence_class="external_state", concern_status="open")
    assert a["goal_progress"] == "action_done" and a["intent_status"] == "open"
    g = intent_loop.goal_progress_after_verify(outcome="done", evidence_class="user_goal", concern_status="open")
    assert g["goal_progress"] == "likely_achieved" and g["intent_status"] == "open"
    p = intent_loop.goal_progress_after_verify(outcome="done", evidence_class="user_goal", concern_status="paused")
    assert p["intent_status"] == "paused"


@pytest.mark.asyncio(loop_scope="session")
async def test_external_state_done_keeps_concern_open(pool, clean, settings, file_receipt):
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        assert await heart.add(c, seal, "user", "c:4c-open", "修好日历同步", "测试", weight=2.0)
        iid = await items.create(
            c, seal, run_id=None, key="d:4c1", mode="suggested", kind="派活", title="改同步",
            why="", action={"type": "dispatch", "project": "箱庭", "task": "fix", "concern_key": "c:4c-open"},
            status="accepted", exec_={"state": "needs_review", **file_receipt}, concern_key="c:4c-open",
        )
        await items.butler_verify_dispatch(
            c, brain.env(), iid, "done", "线上探针过了", "hand_report 与线上探针一致",
            evidence_class="external_state",
        )
        row = await c.fetchrow("SELECT status, waiting_for FROM concerns WHERE key=$1", "c:4c-open")
        assert row["status"] == "open"
        assert "核验完成" in seal.open(row["waiting_for"])


@pytest.mark.asyncio(loop_scope="session")
async def test_file_receipt_does_not_prove_user_goal(pool, clean, settings, file_receipt):
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        assert await heart.add(c, seal, "user", "c:4c-goal", "日程写回谷歌", "测试", weight=2.0)
        iid = await items.create(
            c, seal, run_id=None, key="d:4c2", mode="suggested", kind="派活", title="验收目标",
            why="", action={"type": "dispatch", "project": "箱庭", "task": "goal", "concern_key": "c:4c-goal"},
            status="accepted", exec_={"state": "needs_review", **file_receipt}, concern_key="c:4c-goal",
        )
        await items.butler_verify_dispatch(
            c, brain.env(), iid, "done", "新建日程已出现在谷歌日历", "亲手点开谷歌日历看到事件",
            evidence_class="user_goal",
        )
        row = await c.fetchrow("SELECT status FROM concerns WHERE key=$1", "c:4c-goal")
        assert row["status"] == "open"


@pytest.mark.asyncio(loop_scope="session")
async def test_repeated_failures_trigger_reassess(pool, clean, settings):
    """Wave B 解绑：反复失败只记入 snapshot.stuck 提示，不再把挂念强行锁进 waiting + 6h 冷却。"""
    seal = Sealer(settings.seal_key.get_secret_value())
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        assert await heart.add(c, seal, "user", "c:4c-stuck", "反复失败的目标", "测试", weight=2.0)
        for i in range(3):
            iid = await items.create(
                c, seal, run_id=None, key=f"d:stuck{i}", mode="suggested", kind="派活", title=f"试{i}",
                why="", action={"type": "dispatch", "project": "箱庭", "task": f"t{i}", "concern_key": "c:4c-stuck"},
                status="accepted", exec_={"state": "needs_review"}, concern_key="c:4c-stuck",
            )
            await items.butler_verify_dispatch(
                c, brain.env(), iid, "failed", f"第{i}次失败", f"hand_report 显示失败 {i}",
                evidence_class="external_state",
            )
        row = await c.fetchrow("SELECT status FROM concerns WHERE key=$1", "c:4c-stuck")
        assert row["status"] == "open"
        snap = await intent_loop.snapshot_intent(c, seal, concern_key="c:4c-stuck", today=TODAY)
        assert snap["stuck"] is True
