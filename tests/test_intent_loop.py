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


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("stop", ["origin_cancelled", "concern_dropped"])
async def test_owner_dispatch_resumes_from_fresh_persistent_state(pool, clean, settings, stop):
    from hakoniwa import nijika_bridge

    seal = Sealer(settings.seal_key.get_secret_value())
    objective = "合成目标：拿到可重复核验的测试回执"
    async with pool.acquire() as conn:
        origin = await conn.fetchval(
            "INSERT INTO butler_runs(job,trigger,model,input) VALUES ('ask','owner','fixture',$1) RETURNING id",
            seal.seal(objective),
        )
        first = await nijika_bridge.enqueue_task(conn, seal, task_kind="user_chat", sender="owner", run_id=origin, prompt=objective)
        await conn.execute("UPDATE nijika_inbox SET bridge_status='done', replied_at=now() WHERE id=$1", first)
        await conn.execute("UPDATE butler_runs SET status='done',finished_at=now() WHERE id=$1", origin)
        await heart.add(conn, seal, "user", "c:fixture-resume", "合成目标", "只验合成资料")
        item = await items.create(
            conn, seal, run_id=origin, key="d:fixture-resume", mode="suggested", kind="派活",
            title="生成测试回执", why="", action={"type":"dispatch","project":"fixture","task":"生成合成回执"},
            status="accepted", exec_={"state":"needs_review","hand":"test-holder","auto_dispatched":True},
            concern_key="c:fixture-resume",
        )
        callback = await nijika_bridge.on_hand_item_settled(conn, seal, item, report_excerpt="收到合成回执，尚未独立核验")
        await conn.execute(
            "UPDATE concerns SET waiting_for=$1, next_look=now()+interval '1 day' WHERE key='c:fixture-resume'",
            seal.seal("以独立读回的证据为准"),
        )
    claim = (await nijika_bridge.poll_and_claim(pool, seal, host="fixture", wait_sec=0, lane="bg"))["task"]
    assert claim["task_id"] == callback
    assert objective in claim["prompt"]
    context = claim["context"]["goal_continuity"]
    assert context["state"] == "review" and context["item_id"] == item
    assert context["executor"] == "test-holder" and context["item_state"] == "needs_review"
    assert context["waiting_for"] == "以独立读回的证据为准" and context["next_look"]
    assert "intent_next" in context["on_wake"]
    assert context["origin_run_id"] == origin

    async with pool.acquire() as conn:
        cancelled = await items.create(
            conn, seal, run_id=origin, key="d:cancelled-resume", mode="suggested", kind="派活",
            title="已撤回的测试动作", why="", action={"type":"dispatch","project":"fixture","task":"合成动作"},
            status="accepted", exec_={"state":"needs_review","hand":"test-holder","auto_dispatched":True},
            concern_key="c:fixture-resume",
        )
        cancelled_callback = await nijika_bridge.on_hand_item_settled(conn, seal, cancelled, report_excerpt="迟到回执")
        if stop == "origin_cancelled":
            await conn.execute("UPDATE butler_runs SET cancel_requested=true WHERE id=$1", origin)
        else:
            await conn.execute("UPDATE concerns SET status='dropped' WHERE key='c:fixture-resume'")
    cancelled_claim = (await nijika_bridge.poll_and_claim(pool, seal, host="fixture", wait_sec=0, lane="bg"))["task"]
    assert cancelled_claim is None
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT bridge_status, error FROM nijika_inbox WHERE id=$1", cancelled_callback)
        assert row["bridge_status"] == "cancelled" and "原委托" in row["error"]



@pytest.mark.asyncio(loop_scope="session")
async def test_callback_does_not_add_goal_context_for_key_origin(pool, clean, settings):
    from hakoniwa import nijika_bridge

    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        origin = await conn.fetchval(
            "INSERT INTO butler_runs(job,trigger,model,input) VALUES ('ask','owner','fixture',$1) RETURNING id",
            seal.seal("合成外部回合"),
        )
        first = await nijika_bridge.enqueue_task(
            conn, seal, task_kind="user_chat", sender="key:fixture", run_id=origin, prompt="合成外部回合",
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='done', replied_at=now() WHERE id=$1", first)
        item = await items.create(
            conn, seal, run_id=origin, key="d:external-resume", mode="suggested", kind="派活",
            title="合成外部回执", why="", action={"type":"dispatch","project":"fixture","task":"回执"},
            status="accepted", exec_={"state":"needs_review","auto_dispatched":True},
        )
        callback = await nijika_bridge.on_hand_item_settled(conn, seal, item)
    claim = (await nijika_bridge.poll_and_claim(pool, seal, host="fixture", wait_sec=0, lane="bg"))["task"]
    assert claim["task_id"] == callback
    assert "goal_continuity" not in claim["context"]
