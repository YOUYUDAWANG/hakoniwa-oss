"""虹夏挂念（concerns）与 WSL 双端容灾状态测试（Wave I 对齐单主脑架构）。"""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from starlette.testclient import TestClient

from hakoniwa import heart, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from test_butler import TODAY, TZ, FakeLLM, make_brain

NOON = datetime.combine(TODAY, time(12, 0), TZ)


@pytest.mark.asyncio(loop_scope="session")
async def test_concerns_crud_mark_and_pause(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        cid = await heart.add(c, sealer, "user", "user:1", "留意一下导师那封信", "我自己加的")
        assert cid is not None
        assert await heart.add(c, sealer, "user", "user:1", "重复的", "") is None
        with pytest.raises(heart.HeartError):
            await heart.add(c, sealer, "user", "user:2", "  ", "")

        pinned = await heart.user_mark(c, sealer, cid, "pin", "", NOON)
        assert pinned["user_mark"] == "pin" and pinned["weight"] >= heart.THINK_AT

        fixed = await heart.user_mark(c, sealer, cid, "correct", "不是等结果，是等我回复能不能周四见面", NOON)
        assert fixed["correction"].startswith("不是等结果") and fixed["next_look"] is None

        with pytest.raises(heart.HeartError):
            await heart.user_mark(c, sealer, cid, "correct", "", NOON)

        paused = await heart.set_paused(c, sealer, cid, "", True, NOON, "暂缓")
        assert paused["status"] == "paused"
        assert await heart.is_concern_paused(c, "user:1") is True

        resumed = await heart.set_paused(c, sealer, cid, "", False, NOON, "恢复")
        assert resumed["status"] == "open"
        assert await heart.is_concern_paused(c, "user:1") is False

        muted = await heart.user_mark(c, sealer, cid, "mute", "", NOON)
        assert muted["status"] == "dropped"
        assert (await heart.user_mark(c, sealer, cid, "clear", "", NOON))["status"] == "open"
        with pytest.raises(heart.HeartError):
            await heart.user_mark(c, sealer, 9999, "pin", "", NOON)


@pytest.mark.asyncio(loop_scope="session")
async def test_heart_api_is_owner_only_and_hides_heart_runs_from_chat_list(pool, clean, settings):
    async with pool.acquire() as c:
        agent = await create_key(c, "sealed-agent", ["read", "write", "sealed"])
        await c.execute("INSERT INTO butler_runs(job, trigger, model, status) SELECT 'glance', 'heart', 'm', 'done' FROM generate_series(1, 20)")
        await c.execute("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('morning', 'schedule', 'm', 'done')")
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/heart", headers={"Authorization": f"Bearer {agent}"}).status_code == 403
        first = tc.get("/api/heart").json()
        assert first["enabled"] is False and first["mode"] == "single_brain" and first["concerns"] == []
        assert tc.post("/api/heart", json={"enabled": "yes"}).status_code == 400
        assert tc.post("/api/heart", json={"enabled": True}).json() == {"enabled": True}
        assert tc.post("/api/heart/concerns", json={"title": ""}).status_code == 400
        cid = tc.post("/api/heart/concerns", json={"title": "留意一下导师那封信", "why": "他好像在等我"}).json()["id"]
        assert tc.post(f"/api/heart/concerns/{cid}", json={"mark": "whatever"}).status_code == 400
        out = tc.post(f"/api/heart/concerns/{cid}", json={"mark": "correct", "text": "其实是等我回复周四见面"}).json()
        assert out["correction"] == "其实是等我回复周四见面" and out["origin_label"] == "你让她留意的"
        now_ = tc.get("/api/heart").json()
        assert now_["enabled"] is True and [c["id"] for c in now_["concerns"]] == [cid]
        assert tc.post("/api/heart", json={"enabled": False}).json() == {"enabled": False}
        runs = tc.get("/api/butler").json()["runs"]
        assert [r["job"] for r in runs] == ["morning"]


@pytest.mark.asyncio(loop_scope="session")
async def test_schedule_retires_heavy_evening_when_heart_disabled(pool, clean, settings):
    from hakoniwa.brain import schedule as butler_schedule

    llm = FakeLLM(["不应触发晚课"])
    brain, _ = await make_brain(pool, settings, llm, clock=time(22, 40))
    assert not hasattr(butler_schedule, "run_heart")

    sat_night = datetime(2026, 11, 14, 22, 40, tzinfo=TZ)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO butler_schedule(job, last_slot, try_slot, attempts) VALUES ('evening', '', '2026-11-13', 3)")
        await c.execute(
            "INSERT INTO butler_runs(job, trigger, model, status, error, started_at) VALUES ('evening', 'schedule', 'm', 'failed', 'ReadTimeout', $1)",
            sat_night - timedelta(hours=20),
        )
        assert [m["job"] for m in await butler_schedule.missed(c, sat_night)] == ["evening"]
        await heart.set_enabled(c, False, "cutover")
        assert await butler_schedule.heart_enabled(c) is False
        assert await butler_schedule.evening_enabled(c) is False
        assert await butler_schedule.missed(c, sat_night) == []
    ran = await butler_schedule.tick(brain, sat_night)
    assert [j for j, _, _ in ran] == []
    await brain.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_status_uses_bridge_heartbeat_and_ops_exposes_sources_down(pool, clean, settings):
    """回归（2026-12-04 #11-6 & #13-3）：
    1. WSL 桥心跳在线但空闲 >18h 无 butler_runs / events 时，heart.wsl_status 不得误判 wsl_unreachable；
       桥心跳超时断连后如实标 stale=True、reason='wsl_unreachable'。
    2. /api/butler/ops 返回超期采集源 sources_down（如 wallet 停报 96 小时），供机器页『运行与维护』展示。"""
    from datetime import timezone
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO nijika_bridge_state(id, host, last_seen_at)
               VALUES (1, 'wsl-niji', now())
               ON CONFLICT (id) DO UPDATE SET host='wsl-niji', last_seen_at=now()"""
        )
        st_online = await heart.wsl_status(c, NOON)
        assert st_online["online"] is True
        assert st_online["stale"] is False and st_online["active"] is False and st_online["reason"] == "standby"

        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '5 minutes' WHERE id = 1")
        st_offline = await heart.wsl_status(c, NOON)
        assert st_offline["online"] is False
        assert st_offline["stale"] is True and st_offline["active"] is True and st_offline["reason"] == "wsl_unreachable"

        # 构造 wallet 采集源 96 小时未上报且期望周期 86400s
        old_ts = datetime.now(timezone.utc) - timedelta(hours=96)
        await c.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ('source.expect.wallet', '86400', 'owner') "
            "ON CONFLICT (key) DO UPDATE SET value='86400'"
        )
        await c.execute(
            "INSERT INTO events(source, kind, hash, received_at, occurred_at, actor, title, payload, urgency) "
            "VALUES ('wallet', 'tx', 'w96', $1, $1, 'iphone', '', '{}', 'quiet')",
            old_ts,
        )

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        ops = tc.get("/api/butler/ops").json()
        down = {item["source"]: item for item in ops.get("sources_down", [])}
        assert "wallet" in down
        assert down["wallet"]["label"] == "Apple Pay 流水"
        assert 95 <= down["wallet"]["hours"] <= 97
