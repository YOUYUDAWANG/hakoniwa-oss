"""Stage 1 回归测试：统一生活态真源、5 处睡眠同值、28 天午夜环形基线、私域习惯目标观察、HealthKit 墓碑删除与去假成功结案。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import (
    connectors,
    day_page,
    desk_pack,
    domains,
    heart,
    life_state,
    life_state_math,
    nijika_bridge,
    review_hub,
    sense_sync,
    server,
)
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 26)


def test_circular_midnight_bedtime_baseline_and_cold_start():
    # 23:50 (-10) 与 00:10 (+10) 的中位数应是 00:00 (0)，绝不是中午 12:00
    prior = [
        {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.2, "bedtime_min": -10, "wake_min": 430}, "metrics": {}},
        {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.0, "bedtime_min": 10, "wake_min": 430}, "metrics": {}},
        {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.4, "bedtime_min": -10, "wake_min": 440}, "metrics": {}},
        {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.1, "bedtime_min": 10, "wake_min": 440}, "metrics": {}},
        {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.3, "bedtime_min": -10, "wake_min": 435}, "metrics": {}},
        {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.2, "bedtime_min": 10, "wake_min": 435}, "metrics": {}},
    ]
    cur = {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.5, "bedtime_min": -20, "wake_min": 430}, "metrics": {}}
    base = life_state_math.compute_personal_baseline(prior, cur)
    assert base["bedtime_min"]["status"] == "ready"
    assert base["bedtime_min"]["median"] == 0.0
    assert base["bedtime_min"]["median_clock"] == "00:00"
    assert base["bedtime_min"]["delta"] == -20.0

    # 冷启动（不足 5 天）不造伪异常
    cold = life_state_math.compute_personal_baseline(prior[:2], cur)
    assert cold["sleep_hours"]["status"] == "insufficient_history"
    assert cold["sleep_hours"]["delta"] is None

    # MAD = 0 时不除零，robust_z 为 None
    flat = life_state_math.robust_metric_baseline([7.0, 7.0, 7.0, 7.0, 7.0], 7.5, unit="小时")
    assert flat["status"] == "ready" and flat["mad"] == 0.0 and flat["robust_z"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_five_surfaces_agree_on_overnight_sleep_and_pulse_sees_chinese_kind(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    now_dt = datetime(2026, 11, 26, 10, 0, tzinfo=JST)
    # 跨午夜整觉：23:40→03:20 (3.67h) + 20m 清醒间隙 + 03:40→07:40 (4.0h) = 7.67h 实际睡眠，另加午睡 0.75h
    payload = {
        "source": "Apple Watch",
        "metrics": [
            {"kind": "sleep_analysis", "value": 3.67, "unit": "小时", "on_date": "2026-11-26", "measured_at": "2026-11-25T23:40:00+09:00", "id": "sl-1", "mode": "delta"},
            {"kind": "sleep_analysis", "value": 4.0, "unit": "小时", "on_date": "2026-11-26", "measured_at": "2026-11-26T03:40:00+09:00", "id": "sl-2", "mode": "delta"},
            {"kind": "sleep_analysis", "value": 0.75, "unit": "小时", "on_date": "2026-11-26", "measured_at": "2026-11-26T14:00:00+09:00", "id": "nap-1", "mode": "delta"},
            {"kind": "heart_rate_variability", "value": 52.0, "unit": "ms", "on_date": "2026-11-26", "measured_at": "2026-11-26T07:50:00+09:00", "id": "hrv-1", "mode": "point"},
        ],
    }
    async with pool.acquire() as c:
        res = await connectors.ingest_apple_health(c, sealer, payload, "owner", DAY)
        assert res["inserted"] == 4
        # 事务内已标脏
        assert await c.fetchval("SELECT count(*) FROM life_dirty WHERE local_day = $1", DAY) == 1

    # 模拟路由进程消费脏窗
    batch = await life_state.process_dirty_batch(pool, sealer, now_dt=now_dt)
    assert batch["processed"] >= 1

    async with pool.acquire() as c:
        # 1) 统一生活态读口
        st = await life_state.read_state(c, sealer, day=DAY, now_dt=now_dt)
        sl = st["now"]["sleep"]
        assert sl["hours"] == pytest.approx(7.67, abs=0.05)
        assert sl["bedtime_clock"] == "23:40" and sl["wake_clock"] == "07:40"
        assert sl["nap_hours"] == pytest.approx(0.75, abs=0.02)
        assert len(st["now"]["sleep_7d_dots"]) == 7

        # 2) 虹夏脉搏头（彻底修复英文 ILIKE '%sleep%' 漏读 bug）
        pulse_line = await nijika_bridge._pulse_him_now(c, sealer, now_dt)
        assert "23:40→07:40" in pulse_line and "7.7 小时" in pulse_line

        # 3) 台面 rhythm
        rhythm = await desk_pack._rhythm(c, sealer, DAY, now_dt)
        assert rhythm["sleep"]["hours"] == sl["hours"] and rhythm["sleep"]["bedtime"] == "23:40"

        # 4) 日页 body
        dp = await day_page.collect(c, sealer, settings, DAY, now=now_dt)
        assert dp["body"]["睡眠"]["value"] == pytest.approx(sl["hours"], abs=0.05)
        assert dp["body"]["睡眠"]["bedtime"] == "23:40"

        # 5) 一日复盘
        rev = await review_hub.build_daily_review(c, sealer, settings, on_d=DAY, today_d=DAY, now_dt=now_dt)
        assert rev["kpis"]["sleep"]["hours"] == pytest.approx(sl["hours"], abs=0.1)


@pytest.mark.asyncio(loop_scope="session")
async def test_private_habit_goal_observations_and_healthkit_tombstone(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        g = await domains.create(
            c, domains.COLLECTIONS["goals"],
            {"title": "零点前睡、八点前起", "area": "健康", "status": "进行中"},
            sealer, "owner", "test",
        )
        gid = int(g["id"])
        await life_state.update_goal_measure_spec(
            c, sealer, gid, {"kind": "sleep_schedule", "bed_before": "00:00", "wake_before": "08:00"}, today_d=DAY,
        )
        # 普通 read 集合看不到私域测量规格，也不会往 goal_logs 写任何健康细节
        public_goals = await domains.list_items(c, domains.COLLECTIONS["goals"], sealer, limit=10)
        assert "measure_spec_sealed" not in public_goals[0]
        assert await c.fetchval("SELECT count(*) FROM goal_logs") == 0

        # 无睡眠数据时标 insufficient_evidence，不判失败/0%
        await life_state.recompute_day(c, sealer, DAY)
        st_empty = await life_state.read_state(c, sealer, day=DAY, include=("momentum",))
        day_obs = st_empty["momentum"]["goals"][0]["days"][-1]["result"]
        assert day_obs["status"] == "insufficient_evidence"

        # 导入合规整觉 -> met
        await connectors.ingest_apple_health(c, sealer, {
            "source": "Apple Watch",
            "metrics": [
                {"kind": "sleep_analysis", "value": 7.5, "unit": "小时", "on_date": "2026-11-26", "measured_at": "2026-11-25T23:50:00+09:00", "id": "sl-ok", "mode": "delta"},
            ],
        }, "owner", DAY)
        await life_state.recompute_day(c, sealer, DAY)
        st_met = await life_state.read_state(c, sealer, day=DAY, include=("momentum",))
        assert st_met["momentum"]["goals"][0]["days"][-1]["result"]["status"] == "met"
        assert await c.fetchval("SELECT count(*) FROM goal_logs") == 0

        # 用户人工纠正：后续重算绝不覆盖
        await life_state.record_goal_override(c, sealer, gid, DAY, {"status": "met", "note": "摘表睡但确实十一点半睡了"})
        await life_state.recompute_day(c, sealer, DAY)
        st_ov = await life_state.read_state(c, sealer, day=DAY, include=("momentum",))
        assert st_ov["momentum"]["goals"][0]["days"][-1]["result"]["source"] == "user_override"
        assert st_ov["momentum"]["goals"][0]["days"][-1]["user_corrected"] is True

        # HealthKit deletedObjects 墓碑：删除睡眠样本后彻底清除，且旧批量重放不得复活
        del_res = await connectors.ingest_apple_health(c, sealer, {"deleted": ["sl-ok"]}, "owner", DAY)
        assert del_res["deleted"] == 1
        assert await c.fetchval("SELECT count(*) FROM health_samples WHERE sample_id = 'id:sl-ok'") == 0
        assert await c.fetchval("SELECT count(*) FROM health_metrics WHERE on_date = $1 AND kind = '睡眠'", DAY) == 0
        replay = await connectors.ingest_apple_health(c, sealer, {
            "source": "Apple Watch",
            "metrics": [
                {"kind": "sleep_analysis", "value": 7.5, "unit": "小时", "on_date": "2026-11-26", "measured_at": "2026-11-25T23:50:00+09:00", "id": "sl-ok", "mode": "delta"},
            ],
        }, "owner", DAY)
        assert replay["inserted"] == 0 and replay["unchanged"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_life_state_http_requires_sealed_and_sense_sync_does_not_close_life_concerns(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await heart.add(c, sealer, "life", "life:sleep:2026-11-25", "手动挂念不应被空源误关", "why", 2.0)
    await sense_sync.sync_once(pool, sealer, DAY, datetime(2026, 11, 26, 10, 0, tzinfo=JST))
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT status FROM concerns WHERE key = 'life:sleep:2026-11-25'") == "open"

    # 验证 /api/life/state 权限隔离：普通 read key 必须被 403 拒绝，owner/sealed 可读取并带 ETag
    s = settings.model_copy(update={"dev_owner": False})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        r_anon = tc.get("/api/life/state")
        assert r_anon.status_code in (401, 403)
    s_owner = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s_owner), client=("127.0.0.1", 5000)) as tc:
        r_ok = tc.get(f"/api/life/state?day={DAY.isoformat()}")
        assert r_ok.status_code == 200
        etag = r_ok.headers.get("etag")
        assert etag
        r_304 = tc.get(f"/api/life/state?day={DAY.isoformat()}", headers={"If-None-Match": etag})
        assert r_304.status_code == 304


@pytest.mark.asyncio(loop_scope="session")
async def test_sleep_is_readable_the_moment_the_watch_reports_before_the_dirty_window_is_consumed(pool, clean, settings):
    """手表早上推上来昨晚的觉以后，不等后台把这一天的投影重算落库，各处读到的就已经是这一觉；
    读的时候也不替后台把脏窗消费掉。前几天没戴手表的日子照实显示没有记录，不拿别的日子去凑。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    quiet_days = [DAY - timedelta(days=i) for i in (3, 2, 1)]
    async with pool.acquire() as c:
        for d in quiet_days:                       # 前几天没戴手表：投影已经算过，是没有记录
            await life_state.recompute_day(c, sealer, d, tz_id="Asia/Tokyo")
        payload = {"source": "Apple Watch", "metrics": [
            {"kind": "sleep_analysis", "value": 7.5, "unit": "小时", "on_date": DAY.isoformat(),
             "measured_at": "2026-11-25T23:30:00+09:00", "id": "sl-late", "mode": "delta"}]}
        await connectors.ingest_apple_health(c, sealer, payload, "owner", DAY)
        assert await c.fetchrow("SELECT 1 FROM life_days WHERE local_day = $1", DAY) is None       # 今天的投影还没落库
        assert {r["local_day"] for r in await c.fetch("SELECT local_day FROM life_dirty")} == {DAY, DAY + timedelta(days=1)}

        now_dt = datetime(2026, 11, 26, 10, 0, tzinfo=JST)
        sl = await life_state.get_day_sleep(c, sealer, DAY, tz_id="Asia/Tokyo")
        assert sl["hours"] == pytest.approx(7.5) and sl["completeness"] == "complete" and sl["bedtime_clock"] == "23:30"
        assert "23:30→07:00" in await life_state.sleep_summary_for_pulse(c, sealer, now_dt)
        assert (await life_state.read_state(c, sealer, day=DAY, now_dt=now_dt))["now"]["sleep"]["hours"] == pytest.approx(7.5)
        for d in quiet_days:                       # 没戴手表的那几天不因为今天导入了就变成有记录
            assert (await life_state.get_day_sleep(c, sealer, d, tz_id="Asia/Tokyo"))["completeness"] == "missing"
        assert {r["local_day"] for r in await c.fetch("SELECT local_day FROM life_dirty")} == {DAY, DAY + timedelta(days=1)}   # 读不消费脏窗

        assert (await life_state.process_dirty_batch(pool, sealer, now_dt=now_dt))["processed"] == 2
        assert await c.fetchval("SELECT count(*) FROM life_dirty") == 0
        assert (await life_state.get_day_sleep(c, sealer, DAY, tz_id="Asia/Tokyo"))["hours"] == pytest.approx(7.5)   # 落库前后读数一样
