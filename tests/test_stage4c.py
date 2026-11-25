"""2026-11-08 用户决定：管家的偏好、习惯类笔记自动写进年轮「用户画像与偏好」，改了取代，删了写撤回；人、健康、钱、日记的观察不共享。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hakoniwa import nijika_mcp
from test_butler import FakeLLM, make_brain


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_notes_go_to_nenrin_and_supersede(pool, clean, settings):
    brain, fake = await make_brain(pool, settings, FakeLLM())
    fake.known_projects.add("用户画像与偏好")
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, settings=settings, brain=brain)
    r1 = await nijika_mcp._mcp_note_write(st, "pref:早报长度", "早报控制在 250 字以内", share=True)
    r2 = await nijika_mcp._mcp_note_write(st, "pref:早报长度", "早报控制在 200 字以内", share=True)
    r3 = await nijika_mcp._mcp_note_write(st, "obs:示例联系人关系", "和示例联系人最近少联系了", share=True)
    r4 = await nijika_mcp._mcp_note_write(st, "obs:示例联系人关系", "和示例联系人最近少联系了")
    r5 = await nijika_mcp._mcp_note_write(st, "pref:早报长度", "")
    assert r1["ok"] and r1["nenrin"]["fact"] == 101 and r1["created"] == "pref:早报长度"
    assert r2["ok"] and r2["nenrin"]["fact"] == 102 and r2["updated"] == "pref:早报长度"
    assert not r3["ok"] and "pref:" in r3["error"]
    assert r4["ok"] and "nenrin" not in r4
    assert r5["ok"] and r5["deleted"] and r5["nenrin"]["fact"] == 103
    w = fake.writes
    assert [x["project"] for x in w] == ["用户画像与偏好"] * 3 and all(x["category"] == "background" and x["source_kind"] == "agent_report" for x in w)
    assert "250 字" in w[0]["text"] and "supersedes" not in w[0]
    assert w[1]["supersedes"] == 101 and w[1]["expected_version"] == 1 and "200 字" in w[1]["text"]
    assert w[2]["supersedes"] == 102 and "已撤回" in w[2]["text"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM butler_notes") == 1   # 只剩本地那条观察
        assert await c.fetchval("SELECT nenrin_fact FROM butler_notes WHERE key='obs:示例联系人关系'") is None
    await brain.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_note_survives_nenrin_down(pool, clean, settings):
    brain, fake = await make_brain(pool, settings, FakeLLM())
    fake.down = True
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, settings=settings, brain=brain)
    r = await nijika_mcp._mcp_note_write(st, "habit:晚睡", "常在凌晨两点后睡", share=True)
    assert r["ok"] and r["nenrin"]["ok"] is False and "年轮没收" in r["nenrin"]["error"]
    async with pool.acquire() as c:
        assert brain.sealer.open(await c.fetchval("SELECT body FROM butler_notes WHERE key='habit:晚睡'")) == "常在凌晨两点后睡"   # 本地照记
    await brain.nenrin.aclose()
