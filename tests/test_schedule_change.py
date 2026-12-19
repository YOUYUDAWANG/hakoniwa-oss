"""计划阶段 4.2：她改、删他日程里的事。他当面说了就直接做，能撤销：改的撤回改前的样子，删的撤销是恢复原样。
箱庭里建的（包括已经推到 Google 的）能改能删；从 Google 拉下来的和日历页一样只读。动作里只改本地、排队推送，不在事务里调 Google。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from fakes import FakeNenrin
from hakoniwa import gcal
from hakoniwa import card_actions as actions
from hakoniwa.seal import Sealer

TOKYO = ZoneInfo("Asia/Tokyo")


def _env(settings) -> actions.Env:
    return actions.Env(sealer=Sealer(settings.seal_key.get_secret_value()), nenrin=FakeNenrin(), loop=None, today=date(2026, 11, 16))


async def _do(c, env, raw):
    a = actions.parse(raw)
    return await actions.execute(c, env, a, actions.BUTLER, ref="t", said=True)


async def _row(c, rid):
    return await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)


def test_parse_and_who_may():
    a = actions.parse({"type": "schedule_update", "id": "hk-1@hakoniwa", "time": "16:00"})
    assert a == {"type": "schedule_update", "id": "hk-1@hakoniwa", "time": "16:00"}
    assert actions.parse({"type": "calendar_delete", "id": "x"}) == {"type": "schedule_delete", "id": "x"}   # 模型常猜的叫法
    with pytest.raises(actions.ActionError, match="至少要改一样"):
        actions.parse({"type": "schedule_update", "id": "x"})
    with pytest.raises(actions.ActionError, match="要带 id"):
        actions.parse({"type": "schedule_delete"})
    assert actions.direct_allowed(a, said=True) is None
    assert actions.direct_allowed(a, said=False) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_move_an_event_she_wrote_and_undo(pool, clean, settings):
    env = _env(settings)
    async with pool.acquire() as c:
        _, add_undo, done = await _do(c, env, {"type": "schedule_add", "title": "和导师对稿", "date": "2026-11-18", "time": "15:00", "end": "16:00", "location": "研究室"})
        rid = done["id"]
        uid = (await _row(c, rid))["uid"]
        text, undo, _ = await _do(c, env, {"type": "schedule_update", "id": uid, "date": "2026-11-19", "time": "10:30"})
        assert "2026-11-19 10:30–11:30" in text and "原来是 2026-11-18 15:00–16:00" in text   # 只给开始时间：时长照旧
        row = await _row(c, rid)
        assert row["start_at"] == datetime(2026, 11, 19, 10, 30, tzinfo=TOKYO) and row["sync_state"] == "pending_push"
        assert env.sealer.open(row["location"]) == "研究室"                                   # 没写的字段不动
        assert "改回原样" in await actions.apply_undo(c, env, undo)
        back = await _row(c, rid)
        assert back["start_at"] == datetime(2026, 11, 18, 15, 0, tzinfo=TOKYO) and back["end_at"] == datetime(2026, 11, 18, 16, 0, tzinfo=TOKYO)
        # 只改日期：钟点照旧；改了以后他又在日历页改过，她那一下就不撤了
        _, undo2, _ = await _do(c, env, {"type": "schedule_update", "id": rid, "date": "2026-11-20"})
        assert (await _row(c, rid))["start_at"] == datetime(2026, 11, 20, 15, 0, tzinfo=TOKYO)
        await c.execute("UPDATE calendar_events SET start_at = start_at + interval '1 hour', end_at = end_at + interval '1 hour' WHERE id=$1", rid)
        with pytest.raises(actions.ActionError, match="后来又被改过"):
            await actions.apply_undo(c, env, undo2)
        assert add_undo["type"] == "remove_schedule"


@pytest.mark.asyncio(loop_scope="session")
async def test_delete_then_undo_restores_it(pool, clean, settings):
    env = _env(settings)
    async with pool.acquire() as c:
        _, _, done = await _do(c, env, {"type": "schedule_add", "title": "交稿", "date": "2026-11-21"})
        rid = done["id"]
        text, undo, _ = await _do(c, env, {"type": "schedule_delete", "id": rid})
        assert "「交稿」" in text and "全天" in text
        gone = await _row(c, rid)
        assert gone["status"] == "cancelled" and gone["sync_state"] == "local_only"           # 还没推过：不用排远端删除
        assert "恢复了" in await actions.apply_undo(c, env, undo)
        back = await _row(c, rid)
        assert back["status"] == "confirmed" and back["all_day"] and env.sealer.open(back["summary"]) == "交稿"
        with pytest.raises(actions.ActionError, match="已经又在日程里了"):
            await actions.apply_undo(c, env, undo)


@pytest.mark.asyncio(loop_scope="session")
async def test_pushed_to_google_delete_and_undo(pool, clean, settings):
    """已经推到 Google 的（行号换成了 邮箱/primary/…，source_kind 还是 local）：删排队远端删除；远端还没删就原地恢复，
    远端已经删了就照原样新建一条推过去。"""
    env = _env(settings)
    start = datetime(2026, 11, 22, 9, 0, tzinfo=TOKYO)
    rid = "me@example.com/primary/g123"
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, location, description, start_at, end_at, all_day,
                                           uid, sync_state, source_kind)
               VALUES ($1, 'me@example.com', 'primary', 'g123', 'confirmed', $2, '', '', $3, $4, false, 'hk-abc@hakoniwa', 'synced', 'local')""",
            rid, env.sealer.seal("体检"), start, start + timedelta(hours=1))
        _, undo, _ = await _do(c, env, {"type": "schedule_delete", "id": "hk-abc@hakoniwa"})
        assert (await _row(c, rid))["sync_state"] == "pending_delete"
        await actions.apply_undo(c, env, undo)                                                  # 远端还没删：原地恢复，排队推送
        row = await _row(c, rid)
        assert row["status"] == "confirmed" and row["sync_state"] == "pending_push"

        _, undo, _ = await _do(c, env, {"type": "schedule_delete", "id": rid})
        await gcal._mark_cancelled_synced(c, rid)                                               # 远端已经删掉了
        await actions.apply_undo(c, env, undo)
        assert (await _row(c, rid))["status"] == "cancelled"
        again = await c.fetchrow("SELECT * FROM calendar_events WHERE status='confirmed' AND account=$1", gcal.LOCAL_ACCOUNT)
        assert env.sealer.open(again["summary"]) == "体检" and again["start_at"] == start and again["sync_state"] == "pending_push"


@pytest.mark.asyncio(loop_scope="session")
async def test_google_synced_ones_stay_readonly(pool, clean, settings):
    env = _env(settings)
    start = datetime(2026, 11, 23, 9, 0, tzinfo=TOKYO)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, start_at, end_at, all_day, sync_state, organizer_self)
               VALUES ('me@example.com/work/x', 'me@example.com', 'work', 'x', 'confirmed', $1, $2, $3, false, 'synced', false)""",
            env.sealer.seal("部门会议"), start, start + timedelta(hours=1))
        before = dict(await _row(c, "me@example.com/work/x"))
        for raw in ({"type": "schedule_update", "id": "x", "time": "11:00"}, {"type": "schedule_delete", "id": "me@example.com/work/x"}):
            with pytest.raises(actions.ActionError, match="他人组织的谷歌日历邀请"):
                await _do(c, env, raw)
        assert dict(await _row(c, "me@example.com/work/x")) == before
        with pytest.raises(actions.ActionError, match="找不到"):
            await _do(c, env, {"type": "schedule_delete", "id": "nope"})


@pytest.mark.asyncio(loop_scope="session")
async def test_cancel_after_reminder_queued(pool, clean, settings, monkeypatch):
    from unittest.mock import AsyncMock
    from hakoniwa import events

    env = _env(settings)
    send = AsyncMock(return_value={"push": {"sent": True}})
    monkeypatch.setattr(events.notify, "notify", send)
    async with pool.acquire() as c:
        _, _, created = await _do(c, env, {"type": "schedule_add", "title": "提醒验收", "date": "2026-11-18", "time": "15:00"})
        now = datetime(2026, 11, 18, 14, 50, tzinfo=TOKYO)
        assert await gcal.remind(c, env.sealer, now) == 1
        await _do(c, env, {"type": "schedule_delete", "id": created["id"]})
        await events.route_pending(events.Env(pool, env.sealer, settings))
        assert await c.fetchval("SELECT status FROM events WHERE kind='starting'") == "ignored"
        send.assert_not_awaited()
