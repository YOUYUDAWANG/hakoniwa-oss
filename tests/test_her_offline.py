"""家里离线时显示她不在线（计划 docs/plans/one-agent-20261115.md 阶段 2.4）。

用户 2026-11-15：「4 去掉 显示不在线」（ref）。以前家里离线时由云端的旧大脑代答（回复前面挂「书房离线 · 云端轻装应答」）；
现在话排进她的队列等她回来答，页面上说清她现在不在线、最后在线是什么时候。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from hakoniwa import nijika_bridge, plain_chat


def test_away_line_says_when_she_was_last_seen():
    assert plain_chat.away_line({"online": True, "ever": True, "last_seen_at": "2026-11-15T10:00:00+00:00"}) == ""
    assert plain_chat.away_line({"online": False, "ever": False, "last_seen_at": None}) == ""   # 从没连过（本机开发）不说
    seen = (datetime.now(plain_chat.TOKYO) - timedelta(minutes=3)).replace(second=0, microsecond=0)
    line = plain_chat.away_line({"online": False, "ever": True, "last_seen_at": seen.isoformat()})
    assert line.startswith("虹夏现在不在线") and f"{seen:%H:%M}" in line and "她回来就答" in line
    old = datetime(2026, 11, 1, 22, 40, tzinfo=plain_chat.TOKYO)
    assert "11月1日 22:40" in plain_chat.away_line({"online": False, "ever": True, "last_seen_at": old.isoformat()})


@pytest.mark.asyncio(loop_scope="session")
async def test_presence_follows_the_bridge(pool, clean, settings):
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        assert (await plain_chat.her_presence(c))["ever"] is False
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() WHERE id=1")
        assert (await plain_chat.her_presence(c))["online"] is True
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '2 minutes' WHERE id=1")
        p = await plain_chat.her_presence(c)
    assert p["online"] is False and p["ever"] is True and plain_chat.away_line(p).startswith("虹夏现在不在线")
