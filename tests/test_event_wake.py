"""有变化时叫醒她（计划 docs/plans/one-agent-20261115.md 阶段 1.2）。

以前：事件路由只做归档和推送，event_coalescer 的 15 分钟合并和直通写了没接上，要人看的事件压在收件箱里没人处理
（2026-11-15 线上 865 条，新空间里根本看不到这个收件箱）。现在：落进收件箱、要人看的事件交给她，普通的攒 15 分钟一批，
紧急的当场交；她看过的不再留在收件箱；她的回复写进「虹夏找你」那段对话。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from hakoniwa import event_coalescer, events, nijika_bridge, plain_chat, workspaces
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, TODAY, TZ, make_brain


async def _env(pool, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    env = events.Env(pool, brain.sealer, settings, None, brain, None, lambda: TODAY)
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
    return env, brain


async def _event(env, source: str, kind: str, title: str, urgency: str = "normal") -> int:
    async with env.pool.acquire() as c:
        got = await events.ingest(c, env.sealer, source=source, kind=kind, payload={"title": title}, actor="test", title=title, urgency=urgency)
    return int(got["id"])


async def _tasks(pool) -> list:
    async with pool.acquire() as c:
        return await c.fetch("SELECT id, priority, payload FROM nijika_inbox WHERE sender='event_coalescer' ORDER BY id")


@pytest.mark.asyncio(loop_scope="session")
async def test_inbox_events_go_to_her_in_a_batch_and_leave_the_inbox_once_she_saw_them(pool, clean, settings):
    env, brain = await _env(pool, settings)
    a = await _event(env, "shop", "order.shipped", "卡牌订单已发货")
    b = await _event(env, "shop", "order.delayed", "另一单晚到三天")
    await events.route_pending(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM events WHERE status='inbox'") == 2
    assert await _tasks(pool) == []   # 还在攒

    async with pool.acquire() as c:
        soon = datetime.now(timezone.utc) + timedelta(minutes=5)
        assert (await event_coalescer.flush_coalesced_queue(c, env.sealer, now=soon))["flushed_count"] == 0   # 15 分钟还没到
        done = await event_coalescer.flush_coalesced_queue(c, env.sealer, now=soon + timedelta(minutes=11))
    assert done["flushed_count"] == 2
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT persist_history FROM nijika_inbox WHERE sender='event_coalescer' ORDER BY id DESC LIMIT 1") is True
    task = (await nijika_bridge.poll_and_claim(pool, env.sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
    assert task["context"]["tell"] is True and sorted(task["context"]["events_seen"]) == sorted([a, b])
    assert "卡牌订单已发货" in task["prompt"] and plain_chat.SILENT_REPLY in task["prompt"]

    await nijika_bridge.complete_task(pool, env.sealer, brain, {"task_id": task["task_id"], "status": "done",
                                                                 "reply": "晚到的那单我记下了，到了再告诉你。"})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM events WHERE status='inbox'") == 0
        assert await c.fetchval("SELECT count(*) FROM events WHERE status='done' AND note LIKE '%虹夏看过%'") == 2
        her = int(await c.fetchval("SELECT value FROM settings WHERE key=$1", plain_chat.HER_THREAD_KEY))
        assert await c.fetchval("SELECT unread_at IS NOT NULL FROM chat_threads WHERE id=$1", her)


@pytest.mark.asyncio(loop_scope="session")
async def test_urgent_event_goes_to_her_at_once_and_quiet_or_reminders_do_not(pool, clean, settings):
    env, _ = await _env(pool, settings)
    await _event(env, "misc", "alarm", "家里那台电脑的硬盘报警", urgency="urgent")
    await _event(env, "gcal", "starting", "牙医 15:00")            # 日程提醒本身已经推给他了
    await _event(env, "misc", "chatter", "无关紧要的动静", urgency="quiet")
    await events.route_pending(env)
    got = await _tasks(pool)
    assert len(got) == 1 and got[0]["priority"] == "urgent"


def test_night_holds_normal_batches():
    from hakoniwa import proactivity_policy
    night = datetime.combine(TODAY, time(2, 0), TZ)
    assert proactivity_policy.is_quiet_hours_for(night, proactivity_policy.default_policy())


@pytest.mark.asyncio(loop_scope="session")
async def test_night_and_hourly_cap_hold_the_batch(pool, clean, settings):
    env, _ = await _env(pool, settings)
    sealer = Sealer(settings.seal_key.get_secret_value())
    await _event(env, "shop", "order.shipped", "又一单发货")
    await events.route_pending(env)
    night = datetime.combine(TODAY + timedelta(days=1), time(2, 0), TZ)
    assert (await event_coalescer.flush_due(pool, sealer, now=night))["held"] == "night"
    async with pool.acquire() as c:   # 这一小时已经交过 4 批
        for _ in range(event_coalescer.BATCHES_PER_HOUR):
            await nijika_bridge.enqueue_task(c, sealer, task_kind="agent_note", prompt="x", sender="event_coalescer",
                                             context={"signal_kind": "coalesced_batch"}, persist_history=False)
    from hakoniwa import proactivity_policy
    morning = datetime.now(timezone.utc) + timedelta(minutes=20)
    if proactivity_policy.is_quiet_hours_for(morning, proactivity_policy.default_policy()):
        return   # 跑测试时刻 +20 分钟正落在夜里：上面已经验过夜里不交
    assert (await event_coalescer.flush_due(pool, sealer, now=morning))["held"] == "hourly_cap"


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_decision_and_verified_silently_reconcile_open_butler_items(pool, clean, settings):
    """外部会话写入年轮 decision/verified 后：不进收件箱、不推手机；若有在挂「等你定」卡片，静默排一轮低优对账（tell=False），无待定项时零唤醒。"""
    from hakoniwa import confirm_cards
    env, brain = await _env(pool, settings)
    sealer = env.sealer

    async def _ingest_nenrin(fid: int, cat: str, text: str) -> None:
        async with pool.acquire() as c:
            await events.ingest(
                c, sealer, source="nenrin", kind="fact.created",
                payload={"kind": "created", "at": "2026-11-24T11:48:00+00:00",
                         "fact": {"id": fid, "project": "卡牌套利与价格数据", "category": cat, "text": text, "created_by": "antigravity"}},
                actor="nenrin_feed", external_id=f"created:{fid}", title=f"年轮 · {cat}", urgency="normal",
            )

    # 1. 没有在挂待定卡也没有心事时，不入对账队列（零消耗）
    await _ingest_nenrin(4370, "verified", "常规巡检通过")
    await events.route_pending(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM shield_events WHERE source=$1", event_coalescer.RECONCILE_SOURCE) == 0

    # 2. 有在挂「等你定」卡时，外部 decision + verified 仍静默归档（不进 inbox），但合并进 2 分钟静默对账（夜间也放行，tell=False）
    async with pool.acquire() as c:
        iid = await confirm_cards.create(
            c, sealer, run_id=None, key="ebay:tcgplayer-title:deploy", mode="suggested", kind="其他",
            title="eBay 运营台新版要先上线吗？", why="TCGPlayer 卡片资料已测过", action={"type": "none"}, status="open",
        )
    await _ingest_nenrin(4373, "decision", "用户授权部署 eBay 运营台新版")
    await _ingest_nenrin(4379, "verified", "eBay 运营台新版已部署上线并测过")
    await events.route_pending(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM events WHERE status='inbox'") == 0
        assert await c.fetchval("SELECT count(*) FROM shield_events WHERE source=$1 AND disposition='queued'", event_coalescer.RECONCILE_SOURCE) == 2

    # 夜间窗口里也能静默冲出对账任务，且不会进主对话 / 不标未读
    night = (datetime.now(TZ) + timedelta(days=1)).replace(hour=2, minute=5, second=0, microsecond=0)
    flushed = await event_coalescer.flush_due(pool, sealer, now=night)
    assert flushed["flushed_count"] == 2
    task = (await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
    assert task["context"]["signal_kind"] == "nenrin_reconcile"
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT persist_history FROM nijika_inbox WHERE sender='event_coalescer' ORDER BY id DESC LIMIT 1") is False
    assert task["context"]["tell"] is False
    assert f"#{iid}" in task["prompt"] and "eBay 运营台新版要先上线吗" in task["prompt"]
    assert "ref" in task["prompt"] and "ref" in task["prompt"] and "withdraw" in task["prompt"]

    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": task["task_id"], "status": "done", "reply": "（不打扰）"})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1", plain_chat.HER_THREAD_KEY) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_event_prompt_includes_mail_id_and_forbids_duplicate_butler_card(pool, clean, settings):
    """邮件待办唤醒虹夏时带上 mail_id，并明确要求不另建重复的 butler_items 卡片。"""
    env, _ = await _env(pool, settings)
    sealer = env.sealer
    async with pool.acquire() as c:
        res = await event_coalescer.ingest_mail_signal(
            c, sealer, message_id="1a20d46991f7ed3e",
            sender="eBay - kahbran_5 <buyer@example.com>", domain="members.ebay.ca",
            subject="kahbran_5 sent a message", summary="买家想看四角特写",
            mail_kind="personal", known_person=False,
        )
        assert res["disposition"] == "queued"
        await event_coalescer.flush_coalesced_queue(c, sealer, now=datetime.now(timezone.utc) + timedelta(minutes=20))
    task = (await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
    assert "mail_id=1a20d46991f7ed3e" in task["prompt"]
    assert "mail_info_done" in task["prompt"]
    assert "双卡重复" in task["prompt"]
    assert "拟回信草稿（mail_draft）就直接办" not in task["prompt"]
    wake = task["context"]["wake"]
    assert wake["trusted_input"] is False
    assert wake["allowed_mail_done_ids"] == ["1a20d46991f7ed3e"]

    # 紧急邮件单条唤醒同样透传本条 message_id 到 allowed_mail_done_ids
    async with pool.acquire() as c:
        res_u = await event_coalescer.ingest_mail_signal(
            c, sealer, message_id="1a20urgent999",
            sender="security@example.com", domain="example.com",
            subject="安全登录提醒", summary="异地登录验证码",
            mail_kind="security", known_person=True,
        )
        assert res_u["disposition"] == "dispatched"
    task_u = (await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
    assert task_u["context"]["wake"]["trusted_input"] is False
    assert task_u["context"]["wake"]["allowed_mail_done_ids"] == ["1a20urgent999"]


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_batch_can_alert_on_a_change_even_if_no_reply_is_requested(pool, clean, settings, monkeypatch):
    """同批回执可静默，影响行程的来信即使不要求回信仍可单独提醒。"""
    env, brain = await _env(pool, settings)
    push = AsyncMock()
    monkeypatch.setattr(nijika_bridge, "_push_told", push)
    async with pool.acquire() as c:
        for mid, title, summary in (
            ("receipt", "问卷回执重发", "提交成功，无须再操作。"),
            ("move", "研修会场地变更", "改到北馆，14:25 停止入馆。无需回信。"),
        ):
            await event_coalescer.ingest_mail_signal(
                c, env.sealer, message_id=mid, sender="office@example.edu", domain="example.edu",
                subject=title, summary=summary, mail_kind="school",
            )
        await event_coalescer.flush_coalesced_queue(c, env.sealer, now=datetime.now(timezone.utc) + timedelta(minutes=20))
    task = await nijika_bridge.claim_task(pool, env.sealer, host="wsl-nijika", lane="notices")
    assert set(task["context"]["wake"]["allowed_mail_done_ids"]) == {"receipt", "move"}
    assert workspaces.ALERT in task["prompt"] and "原样发到" not in task["prompt"]
    assert "保留待办" in task["prompt"] and "mail_info_done" in task["prompt"]
    notice = "今天改到北馆，14:25 停止入馆。"
    for _ in range(2):
        await nijika_bridge.complete_task(pool, env.sealer, brain, {
            "task_id": task["task_id"], "status": "done", "reply": workspaces.ALERT + notice,
        })
    async with pool.acquire() as c:
        main = await plain_chat.her_thread(c, env.sealer)
        rows = await c.fetch("SELECT parts FROM chat_messages WHERE thread_id=$1", main)
        assert [plain_chat._plain(plain_chat._parts(env.sealer, r["parts"])) for r in rows] == [notice]
    push.assert_awaited_once()
