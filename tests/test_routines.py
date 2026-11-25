"""计划阶段 4.3：她定期做的事。一张表存「每天或周几、几点、做什么」，到点交给她（scheduled_job，job=routine，带 tell），
她做完要说的话写回对话；她当面被交代时直接建（routine_add），能撤销；设置里写死的那几样也列出来，能停。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import routines, server
from hakoniwa import card_actions as actions

from test_butler import FakeLLM, make_brain

TZ = ZoneInfo("Asia/Tokyo")


def test_times_weekdays_and_slot():
    assert routines.clean_times(["8:30", "21:00", "08:30"]) == ["08:30", "21:00"]
    assert routines.clean_weekdays(["周一", 3]) == [0, 3]
    with pytest.raises(routines.RoutineError):
        routines.clean_times("25:00")
    mon = datetime(2026, 11, 16, 8, 40, tzinfo=TZ)                                   # 周一
    assert routines.slot(["08:30"], [], "", mon) == "2026-11-16-08:30"
    assert routines.slot(["08:30"], [], "2026-11-16-08:30", mon) is None              # 这一期交过了
    assert routines.slot(["08:30"], [1], "", mon) is None                             # 只在周二
    assert routines.slot(["08:30"], [], "", mon.replace(hour=11)) is None             # 过了补交的两小时
    assert routines.slot(["23:30"], [], "", datetime(2026, 11, 17, 0, 10, tzinfo=TZ)) == "2026-11-16-23:30"   # 过了零点还能补
    assert routines.when_text(["08:30"], [0, 3]) == "周一、周四 08:30"


@pytest.mark.asyncio(loop_scope="session")
async def test_due_routine_goes_to_her_once(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    sealer = brain.sealer
    async with pool.acquire() as c:
        r = await routines.create(c, sealer, title="看煤炉新订单", prompt="看一眼煤炉今天的新订单，有要发货的提醒他", times=["08:30"],
                                  created_by="owner", pin_key="mercari")
    now = datetime(2026, 11, 16, 8, 31, tzinfo=TZ)
    ran = await routines.tick(brain, now)
    assert [(rid, s) for rid, s, _ in ran] == [(r["id"], "2026-11-16-08:30")]
    assert await routines.tick(brain, now + timedelta(minutes=1)) == []                # 同一期不重复交
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT job, payload FROM nijika_inbox WHERE task_kind='scheduled_job' ORDER BY id DESC LIMIT 1")
        ctx = json.loads(sealer.open(row["payload"]))["context"] if isinstance(row["payload"], str) else row["payload"]["context"]
        assert row["job"] == "routine" and ctx["tell"] is True and ctx["tell_topic"] == "mercari" and ctx["routine_id"] == r["id"]
        await routines.update(c, sealer, r["id"], enabled=False)
    assert await routines.tick(brain, datetime(2026, 11, 17, 8, 31, tzinfo=TZ)) == []  # 停了就不交


@pytest.mark.asyncio(loop_scope="session")
async def test_schedule_loop_hands_routines_to_her_only_when_she_is_around(pool, clean, settings):
    """定时循环每分钟那一趟要带上例行（11-16 第一版漏接了：表和接口都有，到点却没人交）。她离线超过两小时不交、不占这一期。"""
    from hakoniwa.brain import schedule
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        r = await routines.create(c, brain.sealer, title="看煤炉新订单", prompt="看一眼新订单", times=["08:30"], created_by="owner")
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '3 hours' WHERE id = 1")
    now = datetime(2026, 11, 16, 8, 31, tzinfo=TZ)
    assert not [j for j, _, _ in await schedule.tick(brain, now, retire_legacy=True) if j.startswith("routine")]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT last_slot FROM routines WHERE id=$1", r["id"]) == ""
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() WHERE id = 1")
    ran = await schedule.tick(brain, now, retire_legacy=True)
    assert [(j, s) for j, s, _ in ran if j.startswith("routine")] == [(f"routine:{r['id']}", "2026-11-16-08:30")]


@pytest.mark.asyncio(loop_scope="session")
async def test_routine_add_when_he_said_it_and_undo(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    a = actions.parse({"type": "routine_add", "title": "睡前看明天日程", "prompt": "看明天的日程，有早的提醒他", "times": ["22:00"]})
    assert actions.direct_allowed(a, said=True) is None
    assert actions.direct_allowed(a, said=False)                                        # 她自己想到的先问
    async with pool.acquire() as c:
        text, undo, _ = await actions.execute(c, brain.env(), a, actions.BUTLER, ref="routine:t", said=True)
        assert "22:00" in text and undo["type"] == "routine_remove"
        assert [x["title"] for x in await routines.listing(c, brain.sealer)] == ["睡前看明天日程"]
        await actions.apply_undo(c, brain.env(), undo)
        assert await routines.listing(c, brain.sealer) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_list_and_switches(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        r = await routines.create(c, brain.sealer, title="周报", prompt="写周报", times=["20:00"], weekdays=[6], created_by="owner")
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        got = tc.get("/api/routines", headers=h).json()
        assert [x["title"] for x in got["mine"]] == ["周报"] and got["mine"][0]["when"] == "周日 20:00"
        assert {b["job"] for b in got["builtin"]} >= {"morning"} and all(b["enabled"] for b in got["builtin"])
        assert tc.post(f"/api/routines/{r['id']}", json={"times": ["21:30"]}, headers=h).json()["routine"]["times"] == ["21:30"]
        assert tc.post("/api/routines/builtin/morning", json={"enabled": False}, headers=h).status_code == 200
        assert not next(b for b in tc.get("/api/routines", headers=h).json()["builtin"] if b["job"] == "morning")["enabled"]
        assert tc.delete(f"/api/routines/{r['id']}", headers=h).status_code == 200
        assert tc.get("/api/routines", headers=h).json()["mine"] == []
    async with pool.acquire() as c:
        assert "morning" in await routines.stopped_builtin(c)


def test_settings_pages_frontend():
    """设置里两页的前端（hakoniwa/static/space/her-sources.js、her-routines.js，space-settings.js 里加的两个分页）。"""
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run(["node", str(root / "tests" / "space_settings_her_behavior.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    js = (root / "hakoniwa" / "static" / "space" / "space-settings.js").read_text(encoding="utf-8")
    assert "renderHerSources()" in js and "renderHerRoutines()" in js
