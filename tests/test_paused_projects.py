"""用户暂停的项目不拿来催（2026-11-09 vision「询问现在值得推进什么：尊重暂停决定」）。

年轮里的项目可以设成 paused / archived；原来总览、处境的「等你确认」和管家查待办的工具都把这些项目的待办照样列出来。"""

from __future__ import annotations

import httpx
import pytest

from fakes import NEXTS, PROJECTS, FakeNenrin
from hakoniwa import overview, pulse
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer
from test_butler import TODAY

HELD_NEXT = {"id": 31, "version": 1, "project": "停掉的副业", "category": "next", "text": "待用户：确认要不要续租仓库", "evidence_date": "2026-11-01",
             "source_kind": "agent_report", "created_by": "cursor", "created_at": "2026-11-01T00:00:00+00:00", "expires_at": None, "durability": "dated"}
HELD_PROJECT = {"name": "停掉的副业", "status": "paused", "kind": "work", "private": False, "summary": "", "facts": 4, "latest": "2026-10-01"}


def _fake() -> FakeNenrin:
    return FakeNenrin(projects=[*PROJECTS, HELD_PROJECT], nexts=[*NEXTS, HELD_NEXT])


@pytest.mark.asyncio(loop_scope="session")
async def test_overview_and_pulse_skip_waiting_items_of_paused_projects(pool, clean, settings):
    fake = _fake()
    n = NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    sealer = Sealer(settings.seal_key.get_secret_value())
    try:
        o = await overview.build(pool, n, sealer, TODAY, True)
        assert [w["id"] for w in o["waiting"]] == [11], "暂停项目的「待用户」不该进等你确认"
        p = await pulse.build(pool, n, sealer, TODAY, True)
        assert "停掉的副业" not in str(p), "处境里不该再拿暂停的项目说事"
    finally:
        await n.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_overview_lists_data_sources_that_stopped(pool, clean, settings):
    """回归（2026-11-09）：Mac 采集器 22 小时没来数据，只在设置·信息流里看得到；今天页和管家的总览都不知道，早报也不会提。
    配了 source.expect.<名> 却超时的来源要进总览的 sources_down（今天页的「服务状态」和管家都读它）。"""
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('source.expect.mac', '7200', 't'), ('source.expect.github', '86400', 't')")
        sealer = Sealer(settings.seal_key.get_secret_value())
        from hakoniwa import events
        await events.ingest(c, sealer, source="mac", kind="heartbeat", actor="key:mac", external_id="hb1", payload={})
        await events.ingest(c, sealer, source="github", kind="push", actor="key:gh", external_id="p1", payload={})
        await c.execute("UPDATE events SET received_at = now() - interval '22 hours' WHERE source='mac'")
    n = NenrinClient(settings, transport=httpx.MockTransport(FakeNenrin().handler))
    try:
        o = await overview.build(pool, n, sealer, TODAY, False)
    finally:
        await n.aclose()
    assert o["sources_down"] == [{"source": "mac", "label": "Mac 采集器（日记、照片）", "hours": 22}]
