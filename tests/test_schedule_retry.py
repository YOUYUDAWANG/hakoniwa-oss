"""定时任务交给助手跑（桥接）时：同一期失败或被取消后隔半小时再试、最多三次、试满了今天页看得到；设置页的时刻清单由后端给。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, nijika_bridge, server
from hakoniwa.brain import schedule
from hakoniwa.chat_bridge_runtime import SCHEDULED

from fakes import FakeNenrin
from test_butler import FakeLLM, TODAY, TZ, make_brain

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_slot_backs_off_after_cancel_or_error_and_stops_after_three_tries(pool, clean, settings):
    """回归（2026-11-15 线上）：助手调度 2026-11-14-am 这一期 75 分钟里被入队 43 次（42 次被取消、1 次出错），每次新开一轮。
    入队前只认 pending / claimed / done，上一条是 error 或 cancelled 时下一拍（60 秒后）就重排；attempts 不累加，
    所以永远到不了上限，今天页的「没跑成」也看不到它。"""
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]), clock=time(18, 5))
    t0 = datetime.combine(TODAY, time(18, 5), TZ)   # 周日 18:05：这个钟点只有助手调度的下午这一期到点
    slot = f"{TODAY.isoformat()}-pm"
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='agent_host_15-nijika', last_seen_at=now() WHERE id=1")

    async def tick(minutes: int):
        return [(j, s) for j, s, _ in await schedule.tick(brain, t0 + timedelta(minutes=minutes), retire_legacy=True)]

    async def state():
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT try_slot, last_slot, attempts FROM butler_schedule WHERE job='hands'")
            queued = await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind='scheduled_job' AND job='hands'")
            runs = await c.fetchval("SELECT count(*) FROM butler_runs WHERE job='hands'")
            return row["attempts"], queued, runs

    async def claim_and_finish(status: str, error: str = ""):
        task = (await nijika_bridge.poll_and_claim(pool, brain.sealer, host="agent_host_15-nijika", wait_sec=0, lane="bg"))["task"]
        assert task is not None and task["job"] == "hands" and task["context"]["slot"] == slot
        await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": task["task_id"], "status": status, "error": error})

    # 第一次：入队，还在排队时不重复入队
    assert await tick(0) == [("hands", slot)]
    assert await tick(1) == []
    # 她那边这一轮被打断了（不是用户点的）。以前：下一拍就重排
    await claim_and_finish("cancelled")
    for m in (2, 3, 10, 29):
        assert await tick(m) == []
    assert await state() == (1, 1, 1)

    # 满半小时再试第二次；这次出错收场，同样要等
    assert await tick(31) == [("hands", slot)]
    await claim_and_finish("error", "网关忙")
    assert await tick(32) == [] and await tick(50) == []
    assert await state() == (2, 2, 2)

    # 第三次：还在排队时不算「没跑成」
    assert await tick(62) == [("hands", slot)]
    async with pool.acquire() as c:
        assert await schedule.missed(c, datetime.now(TZ)) == []
        third_run = await c.fetchval("SELECT max(id) FROM butler_runs WHERE job='hands'")
    assert await brain.cancel(third_run) is True   # 用户自己点了停下：还没被领走的任务直接取消

    # 三次用完：这一期不再排，次数如实记着，今天页列为「没跑成」
    assert await tick(63) == [] and await tick(80) == []
    assert await state() == (3, 3, 3)
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT try_slot, last_slot FROM butler_schedule WHERE job='hands'")
        assert row["try_slot"] == slot and row["last_slot"] != slot
        got = await schedule.missed(c, datetime.now(TZ))
    assert [(x["job"], x["slot"], x["when"]) for x in got] == [("hands", slot, f"{TODAY.month}月{TODAY.day}日下午")]
    assert got[0]["label"] == "助手调度" and got[0]["error"] == "用户停下了这一轮"


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_page_shows_the_schedule_the_backend_really_runs(pool, clean, settings, monkeypatch):
    """设置页原来写死「早报 08:00、晚间 22:30、周日 20:00、月报 1 日 09:00」，可晚间整理和「找你聊」已经不定时跑了，
    项目巡检、摆台面、助手调度又没写上。清单改由后端给，页面照着显示。"""
    plan = schedule.plan()
    jobs = [p["job"] for p in plan]
    assert set(jobs) == set(SCHEDULED) - set(schedule.RETIRED_SCHEDULE_JOBS) and len(jobs) == len(set(jobs))
    assert "evening" not in jobs and "reach" not in jobs
    by_job = {p["job"]: p for p in plan}
    assert by_job["morning"] == {"job": "morning", "label": "早报", "when": "08:00"}
    assert by_job["desk"]["when"] == "08:40、14:00、19:30" and by_job["weekly"]["when"] == "周日 20:00"

    # 清单上的每个时刻都是 slot() 里一期真正开始的时刻：到点有这一期，早一分钟还没有
    day_for = {"": date(2026, 11, 7), "周日": date(2026, 11, 8), "每月 1 日": date(2026, 11, 1), "1 月 1 日": date(2027, 1, 1)}
    assert set(schedule.STARTS) == set(SCHEDULED)
    for job, (day, starts) in schedule.STARTS.items():
        opened = []
        for t in starts:
            at = datetime.combine(day_for[day], t, TZ)
            assert schedule.slot(job, at) is not None, (job, t)
            assert schedule.slot(job, at - timedelta(minutes=1)) != schedule.slot(job, at), (job, t)
            opened.append(schedule.slot(job, at))
        assert len(set(opened)) == len(starts), job

    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/butler").json()["schedule_plan"] == plan
        assert tc.get("/api/butler/config").json()["schedule_plan"] == plan

    page = (ROOT / "hakoniwa" / "static" / "space" / "settings-models.js").read_text(encoding="utf-8")
    assert "schedulePlanHint(data.schedule_plan)" in page
    assert "22:30" not in page and "08:00" not in page   # 页面里不再写死一份时刻
