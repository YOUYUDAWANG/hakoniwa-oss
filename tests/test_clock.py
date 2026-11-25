"""「今天」只有一个切日函数（docs/backend-standard.md 规范 4，2026-11-15）。

回归：服务器在 UTC，后台好几处用裸的服务器日期或按 UTC 取日，东京 0 点到 9 点之间比用户的「今天」早一天
（年轮证据日期、目标进展日期等）；「今天群里你说过 N 句」实际从昨天 09:00 JST 起算。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import clock, events, finance, follow, sense_distill
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
# 东京 2026-11-16 凌晨 1 点 = UTC 2026-11-15 16:00：服务器的日期还是 15 号
TOKYO_1AM = datetime(2026, 11, 15, 16, 0, tzinfo=timezone.utc)


class _Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return TOKYO_1AM.astimezone(tz) if tz else TOKYO_1AM.replace(tzinfo=None)


@pytest.fixture
def tokyo_1am(monkeypatch):
    monkeypatch.setattr(clock, "datetime", _Frozen)


def test_clock_cuts_the_day_in_the_users_timezone(tokyo_1am):
    assert TOKYO_1AM.date() == date(2026, 11, 15)               # 服务器（UTC）的日期
    assert clock.today("Asia/Tokyo") == date(2026, 11, 16)      # 用户的今天
    assert clock.today() == date(2026, 11, 16)                  # 不传时区读配置，默认 Asia/Tokyo
    assert clock.now().utcoffset() == timedelta(hours=9)
    assert clock.start_of_day(date(2026, 11, 16)) == datetime(2026, 11, 16, 0, 0, tzinfo=JST)
    assert finance.tokyo_today() == date(2026, 11, 16)          # mail.py 还在调的旧名字也走同一个函数


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_log_from_nenrin_without_evidence_date_uses_users_today(pool, clean, tokyo_1am):
    """别的 agent 写的 verified 事实没带证据日期：目标进展记在用户的今天，不是服务器的日期。"""
    async with pool.acquire() as c:
        gid = await c.fetchval("INSERT INTO goals(title, created_by) VALUES ('切日回归目标', 'owner') RETURNING id")
        await follow.sync_goal_facts(c, [], [{"id": 501, "text": "切日回归目标 做完了一步", "category": "verified", "created_by": "external"}])
        assert await c.fetchval("SELECT on_date FROM goal_logs WHERE goal_id=$1", gid) == date(2026, 11, 16)


@pytest.mark.asyncio(loop_scope="session")
async def test_said_today_counts_from_midnight_in_users_timezone(pool, clean, settings):
    """qq_said_digest 按用户时区（东京）切日，昨天零点之前的群聊不混进两天窗口。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 16)

    async def said(at: datetime, text: str) -> None:
        async with pool.acquire() as c:
            r = await events.ingest(c, sealer, source="qq", kind="said", payload={"text": text}, actor="qqtalk", external_id=text)
            await c.execute("UPDATE events SET received_at=$2 WHERE id=$1", r["id"], at)

    # 前天深夜 23:00 JST（UTC 14:00）：按东京切日已落在「昨天 00:00 JST」之前，不应进入两天摘要
    for i in range(2):
        await said(datetime(2026, 11, 14, 23, i, tzinfo=JST), f"前天的第 {i} 句")
    # 昨天凌晨 00:30 JST（UTC 仍是 14 号 15:30）+ 今天凌晨 00:30 JST（UTC 仍是 15 号 15:30）：都应进窗口
    for i in range(3):
        await said(datetime(2026, 11, 15, 0, 30 + i, tzinfo=JST), f"昨天的第 {i} 句")
    for i in range(3):
        await said(datetime(2026, 11, 16, 0, 30 + i, tzinfo=JST), f"今天的第 {i} 句")
    async with pool.acquire() as c:
        digest = await sense_distill.qq_said_digest(c, sealer, today, limit=10)
    assert len(digest["said"]) == 6
    assert all("前天" not in row["text"] for row in digest["said"])
