"""Wave E 回归测试：观测台去假人设与今日口径、地窖年轮异常显式透出、带回不限日 1 条、成长过滤收窄、低语去 3h 锁、hands/t3_dispatch 去重。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import cellar, confirm_cards, events, growth, hands, observatory, offers, say, t3_dispatch
from hakoniwa.seal import Sealer, new_key

JST = ZoneInfo("Asia/Tokyo")


def test_growth_ops_sources_and_t3_dispatch_dedup():
    for real_src in ("github", "mac", "nijika-home"):
        assert real_src not in growth.OPS_SOURCES
    assert t3_dispatch.set_dispatch_exec_state is hands.set_dispatch_exec_state
    assert observatory.currency_code(" cny ") == "CNY"


@pytest.mark.asyncio(loop_scope="session")
async def test_observatory_rhythm_no_fake_nijika_note_and_today_only_score(pool, clean):
    sealer = Sealer(new_key())
    today = date(2026, 11, 23)
    now = datetime(2026, 11, 23, 15, 0, tzinfo=JST)
    async with pool.acquire() as conn:
        # 写入一条昨天的旧步数（今日无任何步数/睡眠/屏幕记录）
        await conn.execute(
            "INSERT INTO health_metrics(kind, on_date, value, unit, source, created_by) VALUES ('步数', $1, 8000, '步', 'apple_health', 'test')",
            today - timedelta(days=1),
        )
        rhythm = await observatory._build_rhythm_telemetry(conn, sealer, today, now)
    assert rhythm["nijika_note"] == ""
    # 昨日步数不混充今日 score_pct
    assert rhythm["score_pct"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_cellar_search_exposes_nenrin_unavailable_instead_of_silent_empty(pool, clean):
    class BrokenNenrin:
        async def call_tool(self, *_a, **_k):
            raise TimeoutError("nenrin down")

    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        out = await cellar.search_cellar(conn, sealer, query="重构", kind="decision", nenrin=BrokenNenrin())
    assert out["ok"] is True
    assert "nenrin" in out["unavailable"]
    assert "年轮暂不可用" in out["subtitle"]


@pytest.mark.asyncio(loop_scope="session")
async def test_home_brought_allows_multiple_items_per_day(pool, clean, settings):
    sealer = Sealer(new_key())
    env = events.Env(pool, sealer, settings, None, None, None, lambda: date(2026, 11, 23))
    async with pool.acquire() as conn:
        ev1 = {"id": 1, "hash": "aaaa1111bbbb", "payload": {"date": "2026-11-23", "text": "第一件带回来的小玩意"}}
        o1 = await events._home_brought(env, conn, ev1)
        assert o1.status == "routed" and o1.routed_to == "brought:2026-11-23"
        await conn.execute(
            "INSERT INTO events(source, kind, actor, hash, occurred_at, title, payload, status, routed_to) "
            "VALUES ('nijika-home', 'brought', 'nijika', $1, now(), '', '', 'routed', $2)",
            ev1["hash"], o1.routed_to,
        )
        ev2 = {"id": 2, "hash": "cccc2222dddd", "payload": {"date": "2026-11-23", "text": "第二件带回来的小玩意"}}
        o2 = await events._home_brought(env, conn, ev2)
        assert o2.status == "routed" and o2.routed_to.startswith("brought:2026-11-23:")


@pytest.mark.asyncio(loop_scope="session")
async def test_say_quiet_no_3h_cooldown_lock(pool, clean):
    sealer = Sealer(new_key())
    now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO nijika_offers(owner, kind, song_id, line, options, outcome, shown_at) "
            "VALUES ('owner', $1, '', '有 1 件事等你定', '[]'::jsonb, 'ignored', $2)",
            offers.SAY, now - timedelta(minutes=20),
        )
        # 20 分钟前说过一次且被忽略：不再被 3 小时硬锁卡死
        reason = await say.quiet(conn, "owner", now, now - timedelta(minutes=1))
    assert reason == ""
