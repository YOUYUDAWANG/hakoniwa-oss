"""Synthetic watch events only: exercise the real event rule and delivery boundary, no device."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import events, life_transitions, nijika_bridge
from hakoniwa.seal import Sealer, new_key

JST = ZoneInfo("Asia/Tokyo")
pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_sitting_dedupes_by_segment_and_retries_undelivered(pool, clean, settings, monkeypatch):
    sealer = Sealer(new_key())
    env = events.Env(pool, sealer, settings.model_copy(update={"timezone": "Asia/Tokyo"}))
    monkeypatch.setattr(nijika_bridge, "notify_inbox_wakeup", lambda: None)
    monkeypatch.setattr(nijika_bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(nijika_bridge.apns, "notify_nijika_complete", AsyncMock())
    first = datetime(2026, 12, 13, 11, 48, tzinfo=JST)
    across = first + timedelta(seconds=1353)

    async def record(at, activity="静坐", source="watch"):
        async with pool.acquire() as c:
            await events.find_rule(source, "watch_sensor")(env, c, {"payload": {
                "captured_at": at.timestamp(), "activity_state": activity, "heart_rate": 92,
            }})

    async def check(at, *, fail=False):
        out = await life_transitions.evaluate_and_dispatch(pool, sealer, [at.date()], now_dt=at)
        if not out["dispatched"]:
            return None
        task = await pool.fetchrow("SELECT id, delivery_key FROM nijika_inbox ORDER BY id DESC LIMIT 1")
        assert task["delivery_key"].startswith("life_tr:fatigue:")
        if fail:
            await pool.execute("UPDATE nijika_inbox SET bridge_status='error',reply='' WHERE id=$1", task["id"])
        else:
            await nijika_bridge.complete_task(pool, sealer, None, {
                "task_id": task["id"], "status": "done", "reply": "起来走走吧。",
            })
        return task["delivery_key"]

    for minutes in range(100, -1, -10):
        await record(first - timedelta(minutes=minutes))
    original = await check(first)
    assert original
    await record(first + timedelta(minutes=11), source="iphone")
    await record(across)
    duplicate = await check(across)
    # An observed interruption starts a new episode, even in the same three-hour block.
    await record(across + timedelta(minutes=1), "步行中")
    for minutes in range(2, 93, 10):
        await record(across + timedelta(minutes=minutes))
    later = across + timedelta(minutes=92)
    failed = await check(later, fail=True)
    retried = await check(later + timedelta(seconds=1))
    assert (duplicate is None, bool(failed), failed == retried, retried != original) == (True, True, True, True)
    assert not await check(later + timedelta(seconds=2))
    assert await pool.fetchval("SELECT count(*) FROM her_reach_log WHERE held=''") == 2
    assert await pool.fetchval("SELECT count(*) FROM chat_messages WHERE role='assistant'") == 2
    assert not nijika_bridge._push_told.await_count

@pytest.mark.parametrize("invalid", ["stale", "unknown", "reversed", "naive", "missing", "foreign"])
async def test_uncertain_watch_data_cannot_extend_a_sitting_segment(pool, clean, settings, invalid):
    import json

    sealer = Sealer(new_key())
    env = events.Env(pool, sealer, settings.model_copy(update={"timezone": "Asia/Tokyo"}))
    now = datetime(2026, 12, 13, 13, 30, tzinfo=JST)
    start = now - timedelta(minutes=105)
    prev = {"activity_state": "静坐", "heart_rate": 92, "stationary_since": start.isoformat(),
            "captured_at": (now - timedelta(minutes=3)).isoformat()}
    if invalid == "stale":
        prev["captured_at"] = (now - timedelta(minutes=21)).isoformat()
    elif invalid == "unknown":
        prev["activity_state"] = ""
    elif invalid == "reversed":
        prev["stationary_since"] = (now - timedelta(minutes=1)).isoformat()
    elif invalid == "naive":
        prev["stationary_since"] = start.replace(tzinfo=None).isoformat()
    elif invalid == "missing":
        del prev["stationary_since"]
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO settings(key,value,updated_by,updated_at)
            VALUES('life.watch_sensor_latest',$1,$2,$3)""", sealer.seal(json.dumps(prev)),
            "other" if invalid == "foreign" else "watch_sensor", datetime.fromisoformat(prev["captured_at"]))

        async def fatigue():
            rows = await life_transitions.detect_transitions(c, sealer, now.date(), now_dt=now)
            return any(row["kind"] == "fatigue_nudge" for row in rows)

        assert not await fatigue()
        await events.find_rule("watch", "watch_sensor")(env, c, {"payload": {
            "captured_at": now.timestamp(), "activity_state": "静坐", "heart_rate": 92,
        }})
        assert not await fatigue()
