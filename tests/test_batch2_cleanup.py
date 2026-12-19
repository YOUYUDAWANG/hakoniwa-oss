"""阶段一第 2 批打假清理回归测试（2026-12-01）：
1. 思考层 native 模式不再误读废弃 hindsight.env 报「未同步」红警；
2. 足迹识别 stationary 静止态不误算步行；
3. confirm_place_alias 缺坐标时直接拒绝，不再默认落到早稻田；
4. 睡前跑道检查需有当日电池信号且 18:00 后充电生效；
5. adhd_sessions 自动清理超时卡死的活跃会话；
6. 成长页移除 rule:* 规矩（ref），并将自留地造物计入「她做的东西你点开的」；
7. 跨场录音趋势返回未截断 total_items / sessions_covered / recent_sessions。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import adhd_sessions, footprint, growth, insight, life_outing, life_state, life_transitions, review_trends
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")


def test_insight_native_status_never_drifts_against_old_hindsight_env(tmp_path, settings):
    fake_env = tmp_path / "hindsight.env"
    fake_env.write_text("HINDSIGHT_API_LLM_BASE_URL=http://old-host\nHINDSIGHT_API_LLM_API_KEY=old-key\n", encoding="utf-8")
    s = settings.model_copy(update={"insight_backend": "native", "insight_env_file": str(fake_env)})
    st = insight.read_runtime_status(s, cfg=None)
    assert st["enabled"] is True
    assert st["backend"] == "native"
    assert st["env_managed"] is False
    assert st["in_sync"] is True
    assert st["drifted"] == []


def test_footprint_motion_mode_recognizes_stationary():
    assert footprint.motion_mode("stationary") == "stationary"
    assert footprint.motion_mode("still") == "stationary"
    assert footprint.motion_mode("", 0.05) == "stationary"
    assert footprint.motion_mode("walking", 1.2) == "walking"
    assert footprint.motion_mode("automotive", 15.0) == "transit"


@pytest.mark.asyncio(loop_scope="session")
async def test_batch2_db_regressions(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 12, 1)
    now_dt = datetime(2026, 12, 1, 12, 0, tzinfo=JST)

    async with pool.acquire() as conn:
        # 1. confirm_place_alias 缺真实坐标时直接拒绝，不再偷偷落早稻田
        with pytest.raises(ValueError, match="真实 GPS 坐标"):
            await life_outing.confirm_place_alias(conn, sealer, name="常去咖啡馆", raw_label="某咖啡馆")

        # 2. 睡前跑道：无电池信号时不假报「尚未插上睡前充电」；18:00 后已充电则跳过
        wd_no_bat = await life_transitions.detect_transitions(conn, sealer, today, now_dt=datetime(2026, 12, 1, 22, 41, tzinfo=JST))
        wd_hit = [x for x in wd_no_bat if x["kind"] == "wind_down"]
        assert len(wd_hit) == 1 and "22:41" in wd_hit[0]["prompt"] and "尚未插上睡前充电" not in wd_hit[0]["prompt"]

        await conn.execute(
            """INSERT INTO events(source, kind, hash, occurred_at, actor, title, payload)
               VALUES ('iphone', 'battery_state', 'bat-1920', $3, 'iphone', $1, $2)""",
            sealer.seal("电池"), sealer.seal('{"state":"charging"}'), datetime(2026, 12, 1, 19, 20, tzinfo=JST),
        )
        await life_state.recompute_day(conn, sealer, today)
        wd_chg = await life_transitions.detect_transitions(conn, sealer, today, now_dt=datetime(2026, 12, 1, 22, 45, tzinfo=JST))
        assert not any(x["kind"] == "wind_down" for x in wd_chg)

        # 3. adhd_sessions 自动关闭 5 天前卡死的活跃会话
        old_start = now_dt - timedelta(days=5)
        old_target = old_start + timedelta(minutes=25)
        sid = await conn.fetchval(
            """INSERT INTO adhd_sessions (kind, status, title_sealed, started_at, target_at)
               VALUES ('body_doubling', 'active', $1, $2, $3) RETURNING id""",
            sealer.seal("五天前的卡死会话"), old_start, old_target,
        )
        snap = await adhd_sessions.get_active_snapshot(conn, sealer, day=today, now_dt=now_dt)
        assert snap["active_sessions"] == []
        assert await conn.fetchval("SELECT status FROM adhd_sessions WHERE id=$1", sid) == "completed"

        # 4. 成长页不再返回 rules，且自留地造物计入 made
        m0 = await growth.metrics(conn, sealer)
        made0 = next(o for o in m0["outcomes"] if o["key"] == "made")
        await conn.execute(
            """INSERT INTO sanctuary_creations(slug, kind, title, code_html, seen_at)
               VALUES ('test-mini-1', 'mini_tool', '小工具', '<div>ok</div>', now()),
                      ('test-mini-2', 'mini_tool', '未看工具', '<div>ok</div>', NULL)"""
        )
        m = await growth.metrics(conn, sealer)
        assert "rules" not in m and "held" not in m
        made = next(o for o in m["outcomes"] if o["key"] == "made")
        assert made["n"] == made0["n"] + 1 and made["d"] == made0["d"] + 2

        # 5. 跨场录音趋势返回 sessions_covered / total_items / recent_sessions
        rs_id = await conn.fetchval(
            """INSERT INTO recording_sessions(session_key, on_date, started_at, ended_at, title)
               VALUES ('s-trend-1', $1, $2, $3, $4) RETURNING id""",
            today, now_dt - timedelta(hours=2), now_dt - timedelta(hours=1), sealer.seal("及川研讨论"),
        )
        await conn.execute(
            """INSERT INTO review_analysis_items(session_id, on_date, dimension, category, summary_sealed, quote_hash)
               VALUES ($1, $2, 'my_gap', '节奏过快', $3, 'qh1')""",
            rs_id, today, sealer.seal('{"point":"解释实验前没先给结论"}'),
        )
        tr = await review_trends.build_audio_trends(conn, sealer, today_d=today, days=30)
        assert tr["sessions_covered"] == 1 and tr["total_items"] == 1
        assert len(tr["recent_sessions"]) == 1 and tr["recent_sessions"][0]["title"] == "及川研讨论"
