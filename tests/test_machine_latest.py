"""计划阶段 3.2：她读得到电脑和服务器现在的状态（设备汇总的 machines），只给最新值和异常，带数据时间。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from hakoniwa import domains, machine_metrics
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_latest_machine_state_and_issues(pool, clean, settings):
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        for node, at, cpu, disk in (("cloud_server", now - timedelta(minutes=1), 12.0, 93.5), ("cloud_server", now - timedelta(minutes=30), 99.0, 50.0),
                                    ("macbook", now - timedelta(minutes=40), 5.0, 40.0)):
            await c.execute("INSERT INTO machine_samples(node_id, sampled_at, cpu_pct, mem_pct, disk_pct) VALUES ($1, $2, $3, 40, $4)", node, at, cpu, disk)
        got = {m["node"]: m for m in await machine_metrics.latest_by_node(c, now)}
        dig = await domains.devices_digest(c, Sealer(settings.seal_key.get_secret_value()), date.today())
    assert got["cloud_server"]["cpu_pct"] == 12.0 and got["cloud_server"]["issues"] == ["磁盘 94%"]          # 只看最新那条，旧的 99% 不算
    assert got["macbook"]["stale"] is True and "分钟前起没有新数据" in got["macbook"]["issues"][0]
    assert set(dig["machines_with_issues"]) == {"cloud_server", "macbook"} and dig["machines"][0]["at"]
