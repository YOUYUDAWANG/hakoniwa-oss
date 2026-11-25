"""计划阶段 3.7：脉搏头里的「他此刻」：昨晚睡了多久、最近停在哪、电脑最近一小时在用什么，三百字内；查不出的那样不写。"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import events, nijika_bridge
from hakoniwa.seal import Sealer

TZ = ZoneInfo("Asia/Tokyo")


@pytest.mark.asyncio(loop_scope="session")
async def test_pulse_says_what_he_is_doing_now(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 16, 14, 30, tzinfo=TZ)
    async with pool.acquire() as c:
        assert await nijika_bridge._pulse_him_now(c, sealer, now) == ""                      # 什么都没有就不写
        await c.execute("""INSERT INTO health_samples(source, sample_id, kind, on_date, measured_at, value, unit, mode, created_by)
                           VALUES ('test', 's1', 'sleep_hours', '2026-11-16', $1, 7.5, 'h', 'total', 'test')""", now - timedelta(hours=6))
        await c.execute("""INSERT INTO place_visits(client_id, arrived_at, on_date, name, area, created_by)
                           VALUES ('v1', $1, '2026-11-16', $2, '', 'test')""", now - timedelta(hours=3), sealer.seal("研究室"))
        start = now.replace(minute=0)
        await events.ingest(c, sealer, source="mac-collector", kind="activitywatch", actor="test", external_id="aw1", occurred_at=start,
                            payload={"window_start": start.isoformat(), "active_seconds": 1800,
                                     "apps": [{"app": "Visual Studio Code", "seconds": 1500}, {"app": "Zotero", "seconds": 300}]})
        line = await nijika_bridge._pulse_him_now(c, sealer, now)
    assert line.startswith("他此刻：") and len(line) <= 300
    assert "睡了 7.5 小时" in line and "「研究室」（11:30 到）" in line and "Visual Studio Code" in line
