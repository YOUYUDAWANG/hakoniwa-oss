"""Stage 3 回归测试：生活态切换唤醒（醒来/出发/回家收口/22:45跑道）、去重与影子模式、回填零通知、bridge 权限隔离、写聊天与推锁屏分离、Hindsight 白名单日摘要。"""

from __future__ import annotations

import os
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import pytest
import pytest_asyncio

from hakoniwa import connectors, db, insight, life_outing, life_state, life_transitions, nijika_bridge
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
TEST_DSN = os.environ.get("HAKONIWA_TEST_DATABASE_URL", "")
_needs_pg = pytest.mark.skipif(not TEST_DSN, reason="需要 HAKONIWA_TEST_DATABASE_URL")


@pytest_asyncio.fixture
async def pg_pool():
    pool = await db.create_pool(TEST_DSN, min_size=1, max_size=4)
    async with pool.acquire() as conn:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    await db.migrate(TEST_DSN)
    try:
        yield pool
    finally:
        await pool.close()


def _sealer() -> Sealer:
    return Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")


class _EmptyNenrin:
    async def changes(self, after=None, limit=500):
        del after, limit
        return {"changes": [], "more": False, "next": None}


@_needs_pg
@pytest.mark.asyncio
async def test_life_transitions_detect_dedupe_shadow_and_backfill_zero_wake(pg_pool):
    sealer = _sealer()
    day = date(2026, 11, 26)
    async with pg_pool.acquire() as conn:
        # 写入真实睡眠（01:00 -> 08:30）
        await connectors.ingest_apple_health(
            conn, sealer,
            {"metrics": [{"kind": "sleep", "value": 7.5, "unit": "小时", "on_date": "2026-11-26",
                          "measured_at": "2026-11-26T01:00:00+09:00",
                          "startDate": "2026-11-26T01:00:00+09:00", "endDate": "2026-11-26T08:30:00+09:00"}]},
            "owner", day,
        )
        # 写入完整 EventKit 日程快照（09:40 组会，09:00 触发出发前缓冲）
        await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="calendar_events",
            payload={
                "installation_id": "ios-1", "snapshot_seq": 1, "part": 0, "total": 1, "truncated": False,
                "items": [{"id": "ev-lab", "title": "及川研组会", "location": "西早稻田63号馆",
                           "start_at": "2026-11-26T09:40:00+09:00", "end_at": "2026-11-26T11:00:00+09:00", "all_day": False}],
            },
        )
        await life_state.recompute_day(conn, sealer, day)

    # 1. 历史回填日期（如 11-25）绝不产生任何唤醒
    res_hist = await life_transitions.evaluate_and_dispatch(
        pg_pool, sealer, {date(2026, 11, 25)}, now_dt=datetime(2026, 11, 26, 9, 0, tzinfo=JST),
    )
    assert res_hist["dispatched"] == 0 and res_hist["detected"] == 0

    # 2. Shadow 模式：只记 shield_events(disposition='shadow')，绝不写入 nijika_inbox
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ($1, 'shadow', 'owner')",
            life_transitions.MODE_SETTING_KEY,
        )
    res_shadow = await life_transitions.evaluate_and_dispatch(
        pg_pool, sealer, {day}, now_dt=datetime(2026, 11, 26, 9, 0, tzinfo=JST),
    )
    assert res_shadow["detected"] == 2  # wake_up + pre_depart
    assert res_shadow["shadow"] == 2 and res_shadow["dispatched"] == 0
    async with pg_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == 0

        # 清空 shadow 记录并切回 live
        await conn.execute("DELETE FROM shield_events")
        await conn.execute("UPDATE settings SET value = 'live' WHERE key = $1", life_transitions.MODE_SETTING_KEY)

    # 3. Live 模式：一次发出，第二次相同时间窗幂等跳过
    res_live1 = await life_transitions.evaluate_and_dispatch(
        pg_pool, sealer, {day}, now_dt=datetime(2026, 11, 26, 9, 0, tzinfo=JST),
    )
    assert res_live1["dispatched"] == 2
    res_live2 = await life_transitions.evaluate_and_dispatch(
        pg_pool, sealer, {day}, now_dt=datetime(2026, 11, 26, 9, 5, tzinfo=JST),
    )
    assert res_live2["dispatched"] == 0 and res_live2["skipped_dedupe"] == 2

    # 4. 22:45 睡前跑道检测：若恰逢深度专注先顺延，断点出现或临近窗口收尾时放行；硬日程出发提醒则绝不顺延
    from datetime import timedelta

    wd_now = datetime(2026, 11, 26, 22, 48, tzinfo=JST)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO space_presence(id, posture, updated_at) VALUES (1, 'workshop', $1) "
            "ON CONFLICT (id) DO UPDATE SET posture = 'workshop', updated_at = EXCLUDED.updated_at",
            wd_now - timedelta(minutes=25),
        )
        await conn.execute(
            "INSERT INTO adhd_sessions(kind, title_sealed, status, started_at) VALUES ('body_doubling', $1, 'active', $2)",
            sealer.seal("赶论文冲刺"), wd_now - timedelta(minutes=35),
        )
        # 用一次未接住记录把晚间休闲态也拉进「深度专注暂不打扰」区间，验证门卫确实接管软状态切换
        from hakoniwa import interrupt_bandit
        st_b = await interrupt_bandit._load_state(conn, for_update=True)
        x_focus, _ = await interrupt_bandit.extract_context(conn, sealer, now=wd_now)
        for _ in range(4):
            interrupt_bandit._apply_update(st_b, x_focus, 0.0)
        await interrupt_bandit._save_state(conn, st_b)

    res_wd_focus = await life_transitions.evaluate_and_dispatch(
        pg_pool, sealer, {day}, now_dt=wd_now,
    )
    assert res_wd_focus["dispatched"] == 0 and res_wd_focus["deferred_by_bandit"] == 1

    # 专注结束出现任务断点：当场放行睡前跑道
    bp_dt = datetime(2026, 11, 26, 22, 58, tzinfo=JST)
    async with pg_pool.acquire() as conn:
        await conn.execute("UPDATE adhd_sessions SET status = 'completed', ended_at = $1", bp_dt - timedelta(minutes=1))
        await conn.execute("UPDATE space_presence SET posture = 'desk', updated_at = $1 WHERE id = 1", bp_dt - timedelta(seconds=20))
    res_wd = await life_transitions.evaluate_and_dispatch(
        pg_pool, sealer, {day}, now_dt=bp_dt,
    )
    assert res_wd["dispatched"] == 1 and res_wd["deferred_by_bandit"] == 0


@_needs_pg
@pytest.mark.asyncio
async def test_nijika_bridge_claim_blocks_private_pulse_for_non_sealed_or_work_scope(pg_pool):
    sealer = _sealer()
    now_jst = datetime.now(JST)
    day = now_jst.date()
    day_s = day.isoformat()
    async with pg_pool.acquire() as conn:
        await connectors.ingest_apple_health(
            conn, sealer,
            {"metrics": [{"kind": "sleep", "value": 6.8, "unit": "小时", "on_date": day_s,
                          "measured_at": f"{day_s}T01:30:00+09:00",
                          "startDate": f"{day_s}T01:30:00+09:00", "endDate": f"{day_s}T08:18:00+09:00"}]},
            "owner", day,
        )
        await life_state.recompute_day(conn, sealer, day)
        # 1) 非 sealed 工程密钥领普通任务：绝不得拿到 pulse_header
        await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="查一下构建状态", sender="ci", priority="normal",
        )
        # 2) 即使是 owner 密钥，scope='work' 的任务也绝不得拿到私域 pulse_header
        await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="改代码", sender="owner", priority="normal",
            context={"scope": "work"},
        )
        # 3) owner 密钥 + 正常私域任务：拿到真实睡眠 pulse_header
        await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="早上好", sender="owner", priority="normal",
        )

    eng_key = Principal(name="eng-bot", kind="api_key", scopes=frozenset({"read", "write"}))
    owner_key = Principal(name="owner", kind="owner", scopes=frozenset({"read", "write", "sealed", "admin"}))

    t1 = await nijika_bridge.claim_task(pg_pool, sealer, host="ci", lane="bg", who=eng_key)
    assert t1 is not None and "pulse_header" not in t1["context"]

    t2 = await nijika_bridge.claim_task(pg_pool, sealer, host="wsl", lane="bg", who=owner_key)
    assert t2 is not None and "pulse_header" not in t2["context"]

    t3 = await nijika_bridge.claim_task(pg_pool, sealer, host="wsl", lane="bg", who=owner_key)
    assert t3 is not None and "6.8" in (t3["context"].get("pulse_header") or "")


@_needs_pg
@pytest.mark.asyncio
async def test_hindsight_life_day_digest_whitelisted_and_strips_sensitive_terms(pg_pool):
    sealer = _sealer()
    day = date(2026, 11, 26)
    async with pg_pool.acquire() as conn:
        await connectors.ingest_apple_health(
            conn, sealer,
            {"metrics": [
                {"kind": "sleep", "value": 7.0, "unit": "小时", "on_date": "2026-11-26",
                 "measured_at": "2026-11-26T01:00:00+09:00",
                 "startDate": "2026-11-26T01:00:00+09:00", "endDate": "2026-11-26T08:00:00+09:00"},
                {"kind": "steps", "value": 6400, "unit": "步", "on_date": "2026-11-26"},
            ]},
            "owner", day,
        )
        await conn.execute(
            """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('v-uni', $1, $2, $3, $4, '', 'owner')""",
            datetime(2026, 11, 26, 10, 0, tzinfo=JST),
            datetime(2026, 11, 26, 14, 0, tzinfo=JST),
            day,
            sealer.seal("早稻田大学"),
        )
        await life_state.recompute_day(conn, sealer, day)

    docs = await insight.collect(pg_pool, _EmptyNenrin(), sealer)
    life_docs = [d for d in docs if d["document_id"] == "life_day:2026-11-26"]
    assert len(life_docs) == 1
    content = life_docs[0]["content"]
    assert "睡眠 7.0 小时" in content
    assert "早稻田大学" in content
    assert "6400" in content
    assert "专注达" not in content
    assert "35.709" not in content


@_needs_pg
@pytest.mark.asyncio
@pytest.mark.parametrize("kind,start_min,first_min,second_min", [
    ("pre_depart", 42, 41, 4),           # 前夜 23:41 和当天 00:04 都在出发窗口
    ("pre_meeting_brief", 12, 54, 4),    # 两次都在会前小抄窗口
])
async def test_calendar_nudge_identifies_occurrence_not_evaluation_day(
    pg_pool, monkeypatch, kind, start_min, first_min, second_min,
):
    from datetime import timedelta, timezone
    from unittest.mock import AsyncMock

    sealer = _sealer()
    start = datetime(2026, 12, 14, 0, start_min, tzinfo=JST)
    before = datetime(2026, 12, 13, 23, first_min, tzinfo=JST)
    after = datetime(2026, 12, 14, 0, second_min, tzinfo=JST)
    monkeypatch.setattr(nijika_bridge, "notify_inbox_wakeup", lambda: None)
    monkeypatch.setattr(nijika_bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(nijika_bridge.apns, "notify_nijika_complete", AsyncMock())

    async def snapshot(seq, *events):
        async with pg_pool.acquire() as conn:
            await life_outing.ingest_eventkit_snapshot(conn, sealer, kind="calendar_events", payload={
                "installation_id": "synthetic", "snapshot_seq": seq,
                "items": [{"id": event_id, "title": "合成行程", "start_at": when.isoformat(), "all_day": False}
                          for event_id, when in events],
            })

    async def evaluate(now):
        out = await life_transitions.evaluate_and_dispatch(pg_pool, sealer, {now.date()}, now_dt=now)
        if out["dispatched"]:
            task = await pg_pool.fetchrow("SELECT id, payload FROM nijika_inbox ORDER BY id DESC LIMIT 1")
            assert task["payload"]["context"]["transition_kind"] == kind
            await nijika_bridge.complete_task(pg_pool, sealer, None, {
                "task_id": task["id"], "status": "done", "reply": "合成行程提醒。",
            })
        return out["dispatched"]

    await snapshot(1, ("A", start.astimezone(timezone.utc)))
    assert await evaluate(before) == 1
    await snapshot(2, ("A", start))  # 表示法变化，不是下一场
    assert await evaluate(after) == 0
    assert await pg_pool.fetchval("SELECT count(*) FROM her_reach_log WHERE held=''") == 1
    await snapshot(3, ("A", start), ("B", start))  # 同时同名，较早那条已经提醒过
    independent = await evaluate(after)
    later = timedelta(hours=4)
    await snapshot(4, ("A", start + later))  # 同日改期，不能沿用旧提醒
    assert await evaluate(after) == 0
    rescheduled = await evaluate(after + later)
    await snapshot(5, ("A", start + timedelta(days=1)))
    assert await evaluate(after + timedelta(days=1)) == 1
    await snapshot(6, ("A", start + timedelta(days=2)))
    await snapshot(7)  # 取消后完整快照里已经没有这场
    assert await evaluate(after + timedelta(days=2)) == 0
    assert (independent, rescheduled) == (1, 1)
    assert await pg_pool.fetchval("SELECT count(DISTINCT delivery_key) FROM her_reach_log WHERE held=''") == 4
    assert nijika_bridge._push_told.await_count == (4 if kind == "pre_depart" else 0)
