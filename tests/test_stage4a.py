"""阶段 4-1（2026-11-08）：收信和盯梢改成 timer 调命令行；后台任务写心跳；/health/deep 看谁停了。"""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from hakoniwa import db, loop, mail, nenrin, server
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin


@pytest.mark.asyncio(loop_scope="session")
async def test_heartbeats_are_written_and_aged(pool, clean):
    async with pool.acquire() as c:
        assert await db.heartbeats(c) == {}
        await db.heartbeat(c, "mail", "ok")
        await db.heartbeat(c, "mail", "busy")   # 同名覆盖，不堆行
        ages = await db.heartbeats(c)
        assert set(ages) == {"mail"} and 0 <= ages["mail"] < 5
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key LIKE 'heartbeat.%'") == 1
        assert await c.fetchval("SELECT value FROM settings WHERE key='heartbeat.mail'") == "busy"


@pytest.mark.asyncio(loop_scope="session")
async def test_health_deep_reports_stale_loops(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quota_runs")   # 清库的夹具不清这张表；别的测试留下的 HG 推送记录会被当成「同步停了」
    with TestClient(server.build_app(settings)) as tc:
        assert tc.get("/health").json()["ok"]
        r = tc.get("/health/deep")
        # 2026-11-15：从没写过心跳的任务先等它一个阈值，不是一上来就算停了（不然新登记的任务一上线健康检查就红）
        assert r.status_code == 200 and r.json()["ok"] and r.json()["stale"] == []
        assert {"schedule", "follow"} <= set(r.json()["waiting"])   # 刚起来还没心跳：在等第一次
        assert "mail" not in r.json()["expected"]   # 没连邮箱就不要求收信心跳
        assert {"router", "nenrin_feed"} <= set(r.json()["expected"])   # 2026-11-08：事件调度器和年轮变更流也要有心跳
        # 等满了阈值还是没有心跳：算停了
        async with pool.acquire() as c:
            await c.execute("UPDATE settings SET updated_at = now() - interval '1 hour' WHERE key LIKE 'jobs.expected_since.%'")
        r = tc.get("/health/deep")
        assert r.status_code == 503 and r.json()["ok"] is False
        assert set(r.json()["stale"]) >= {"schedule", "follow", "sense_sync"}
        assert "backup" in r.json()["waiting"]   # 一天一次的，等一小时还不算停
        async with pool.acquire() as c:
            for name in ("schedule", "follow", "router", "nenrin_feed", "sense_sync"):
                await db.heartbeat(c, name)
        r = tc.get("/health/deep")
        assert r.status_code == 200 and r.json()["ok"] and r.json()["stale"] == []
        # 连了邮箱但一直没收成：mail 进 expected 并且算停了；last_sync 新就算活
        async with pool.acquire() as c:
            sealer = Sealer(settings.seal_key.get_secret_value())
            await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, last_sync) VALUES ('me@example.com', $1, 'r', 'owner:test', now() - interval '2 days')", sealer.seal("rt"))
        r = tc.get("/health/deep")
        assert r.status_code == 503 and r.json()["stale"] == ["mail"]
        async with pool.acquire() as c:
            await c.execute("UPDATE mail_accounts SET last_sync = now()")
        assert tc.get("/health/deep").json()["ok"]
        # 老心跳算停
        async with pool.acquire() as c:
            await c.execute("UPDATE settings SET updated_at = now() - interval '1 hour' WHERE key='heartbeat.schedule'")
        assert tc.get("/health/deep").json()["stale"] == ["schedule"]


@pytest.mark.asyncio(loop_scope="session")
async def test_background_loops_off_by_default_but_channel_stays(pool, clean, settings, monkeypatch):
    """默认不在主进程里跑收信和盯梢（交给 timer），中台通道照旧在进程里。"""
    started: list[str] = []
    fake, hub = FakeNenrin(), FakeHub()
    real_n, real_l = nenrin.NenrinClient, loop.LoopClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_l(s, transport=httpx.MockTransport(hub.handler)))

    async def fake_run_mail(*a, **k):
        started.append("mail")

    async def fake_run_watch(*a, **k):
        started.append("watch")

    async def fake_run_channel(*a, **k):
        started.append("channel")
    monkeypatch.setattr(mail, "run_mail", fake_run_mail)
    monkeypatch.setattr(loop, "run_watch", fake_run_watch)
    monkeypatch.setattr(loop, "run_channel", fake_run_channel)
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_source_key": SecretStr("src"), "loop_channel_key": SecretStr("ch")})
    with TestClient(server.build_app(s)):
        pass
    assert "channel" in started and "mail" not in started and "watch" not in started
    started.clear()
    with TestClient(server.build_app(s.model_copy(update={"background_loops": True}))):
        pass
    assert {"channel", "mail", "watch"} <= set(started)
