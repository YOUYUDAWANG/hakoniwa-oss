"""Step 4A · 1A 切主前置核心安全基建回归测试（真实 PostgreSQL）。

覆盖三大核心验收场景：
1. 严格只读运行模式（`Settings.read_only_mode=True` / `HAKONIWA_READ_ONLY_MODE=true`）：
   - `server.build_app()` 启动 lifespan 不执行 `migrate()`、不启动任何后台写入/调度/路由/感知/工坊/年轮变更流/通道协程；
   - `/health` 显式透出 `read_only: true`（默认模式为 `read_only: false`）；
   - GET 读接口、只读旁观登录（`/api/auth/view`）与显式 `read_only_safe=True` 的纯只读 POST 查询正常返回 200 且零写库；
   - 常规写接口（含 `api()` 与非 `api()` 写入口如 Webhook / OAuth / PM）一律返回 `503 {"error": "read_only_mode", "detail": "当前节点处于只读备库/演练模式，禁止写入"}`。
2. 持久化主节点代际号（`cluster_epoch` 迁移 242 + `hakoniwa/cluster_epoch.py` + `hakoniwa epoch show/advance` CLI）：
   - 迁移 242 初始化单行 `(1, 1, 'oci')` 并强制 `CHECK (id = 1)`；
   - `advance_epoch` 原子递增与 `expected_epoch` CAS 防错切（并发/过期期望抛 `EpochConflictError`）；
   - CLI `hakoniwa epoch show` 与 `hakoniwa epoch advance --owner ... --expected ...` 正常输出与冲突退出码 2。
3. 旧主硬隔离（fencing）：
   - 模拟旧主节点持有 `epoch=1`，新主将库推进至 `epoch=2` 后：
     - 旧主 `brain/schedule.py`（`tick`、`follow_ups`、`auto_verify`、`business_sync`）立即拦截，零任务入队、零副作用；
     - 旧主 `events.route_pending` 与 `events.pull_nenrin` 立即拦截，新事件保持 `new` 未被路由；
     - 旧主受控 HTTP 写入口（`http_core.api()`）立即返回 `503 stale_epoch` 且不写业务表与 `audit_log`；
     - 持有新 `epoch=2` 的新主照常执行写入与调度。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import httpx
import pytest
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from hakoniwa import (
    atelier,
    cli,
    cluster_epoch,
    event_coalescer,
    events,
    gcal,
    gdrive_ops,
    http_core,
    loop,
    mail,
    mailbox,
    mcp_tools,
    music_song_art,
    nenrin,
    nijika_bridge,
    notify,
    plain_chat,
    sense_sync,
    server,
    t3_workspace,
    viewer,
)
from mcp.server.mcpserver.exceptions import ToolError
from hakoniwa.auth import Principal, create_key
from hakoniwa.brain import schedule as butler_schedule
from hakoniwa.chat_bridge_runtime import Brain
from hakoniwa.config import Settings
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin


@pytest.mark.asyncio(loop_scope="session")
async def test_read_only_mode_skips_migrate_and_background_loops_and_blocks_writes(
    pool, clean, settings, monkeypatch
):
    fake, hub = FakeNenrin(), FakeHub()
    real_n, real_l = nenrin.NenrinClient, loop.LoopClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_l(s, transport=httpx.MockTransport(hub.handler)))

    # 为所有不应在 read_only_mode=True 启动的写钩子/后台循环埋雷
    triggered: list[str] = []

    def _trap(name: str):
        async def _boom(*_a, **_kw):
            triggered.append(name)
            raise AssertionError(f"read_only_mode=True 严禁调用 {name}")
        return _boom

    monkeypatch.setattr(server, "migrate", _trap("migrate"))
    monkeypatch.setattr(atelier, "startup", _trap("atelier.startup"))
    monkeypatch.setattr(gdrive_ops, "startup", _trap("gdrive_ops.startup"))
    monkeypatch.setattr(music_song_art, "backfill_atelier", _trap("music_song_art.backfill_atelier"))
    monkeypatch.setattr(music_song_art, "resume_pending", _trap("music_song_art.resume_pending"))
    monkeypatch.setattr(plain_chat, "startup", _trap("plain_chat.startup"))
    monkeypatch.setattr(butler_schedule, "run_schedule", _trap("run_schedule"))
    monkeypatch.setattr(events, "run_router", _trap("run_router"))
    monkeypatch.setattr(events, "run_nenrin_feed", _trap("run_nenrin_feed"))
    monkeypatch.setattr(sense_sync, "run_sense_sync", _trap("run_sense_sync"))
    monkeypatch.setattr(t3_workspace, "run_workshop_sync", _trap("run_workshop_sync"))
    monkeypatch.setattr(loop, "run_channel", _trap("run_channel"))
    monkeypatch.setattr(loop, "run_watch", _trap("run_watch"))
    monkeypatch.setattr(mail, "run_mail", _trap("run_mail"))
    monkeypatch.setattr(Brain, "recover", _trap("brain.recover"))

    async with pool.acquire() as c:
        writer_key = await create_key(c, "ro-test-writer", ["read", "write", "sealed"])
        view_token = await viewer.create(c, "ro-drill-viewer", days=1)

    ro_settings = settings.model_copy(
        update={
            "read_only_mode": True,
            "dev_owner": True,
            "background_loops": True,
            "origin": "http://testserver",
            "loop_url": "http://hub.test",
            "loop_channel_key": SecretStr("ch"),
            "loop_source_key": SecretStr("src"),
        }
    )

    with TestClient(server.build_app(ro_settings), client=("127.0.0.1", 5000)) as tc:
        # 1) /health 显式透出 read_only: true 且 loop 为 false
        rh = tc.get("/health")
        assert rh.status_code == 200
        assert rh.json()["ok"] is True
        assert rh.json()["read_only"] is True
        assert rh.json()["loop"] is False

        # 2) GET 读接口正常工作（不因只读事务或审计写库失败）
        assert tc.get("/").status_code == 200
        r_me = tc.get("/api/me", headers={"Authorization": f"Bearer {writer_key}"})
        assert r_me.status_code == 200
        r_today = tc.get("/api/today", headers={"Authorization": f"Bearer {writer_key}"})
        assert r_today.status_code == 200, r_today.text
        r_events = tc.get("/api/events", headers={"Authorization": f"Bearer {writer_key}"})
        assert r_events.status_code == 200

        # 3) 只读旁观登录（/api/auth/view）仍放行且不写 audit_log
        r_view = tc.post(
            viewer.EXCHANGE_PATH,
            json={"token": view_token},
            headers={"Origin": "http://testserver"},
        )
        assert r_view.status_code == 200 and r_view.json()["read_only"] is True

        # 4) 各类写入口（api() 路由、非 api() Webhook、PM 推进、PUT/DELETE/PATCH）均返回 503 read_only_mode
        expected_body = {
            "error": "read_only_mode",
            "detail": "当前节点处于只读备库/演练模式，禁止写入",
        }
        auth_hdr = {"Authorization": f"Bearer {writer_key}"}
        for method, path, body in (
            ("POST", "/api/c/journal", {"body": "should not write", "on_date": "2026-12-16"}),
            ("POST", "/api/ingest", {"source": "test", "kind": "ping", "payload": {}}),
            ("POST", "/api/hands/pause", {"paused": True}),
            ("POST", "/api/connectors/github", {"zen": "hi"}),
            ("POST", "/api/pm/projects/hakoniwa/advance", {}),
            ("PUT", "/api/music/audio/track-1", {}),
            ("PATCH", "/api/space/calendar/events", {}),
            ("DELETE", "/api/music/playlist/1", None),
        ):
            r = tc.request(method, path, json=body, headers=auth_hdr)
            assert r.status_code == 503, f"{method} {path} -> {r.status_code} {r.text}"
            assert r.json() == expected_body, f"{method} {path} -> {r.json()}"

    # 5) 全程未触发任何迁移、启动恢复或后台循环，也未写入业务表或 audit_log
    assert triggered == []
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM journal") == 0
        assert await c.fetchval("SELECT count(*) FROM events") == 0
        assert await c.fetchval("SELECT count(*) FROM audit_log") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_api_read_only_safe_post_query_allowed_while_writes_blocked(pool, clean, monkeypatch):
    """api(..., read_only_safe=True) 的纯只读 POST 查询在 read_only_mode=True 下放行且受只读事务约束。"""
    who = Principal("key", "agent", frozenset({"read", "write"}))

    class _Auth:
        async def principal(self, headers, client_host=None, cookies=None):
            return who

    ro_cfg = SimpleNamespace(origin="http://testserver", read_only_mode=True, expected_epoch=None)
    monkeypatch.setattr(http_core.state, "pool", pool, raising=False)
    monkeypatch.setattr(http_core.state, "auth", _Auth(), raising=False)
    monkeypatch.setattr(http_core.state, "settings", ro_cfg, raising=False)
    monkeypatch.setattr(http_core.state, "pinned_epoch", None, raising=False)

    async def ro_search(request, _who):
        body = await http_core._body(request)
        async with pool.acquire() as conn:
            ro_flag = await conn.fetchval("SHOW default_transaction_read_only")
        return http_core._json(200, {"q": body.get("q"), "db_ro": ro_flag})

    async def write_op(request, _who):
        return http_core._json(200, {"written": True})

    app = Starlette(
        routes=[
            Route("/ro-search", http_core.api("read", read_only_safe=True)(ro_search), methods=["POST"]),
            Route("/write-op", http_core.api("write")(write_op), methods=["POST"]),
        ],
        middleware=[server.Middleware(http_core.ReadOnlyGuard)],
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        r_ok = await c.post("/ro-search", json={"q": "hello"})
        assert r_ok.status_code == 200
        assert r_ok.json() == {"q": "hello", "db_ro": "on"}

        r_blocked = await c.post("/write-op", json={"x": 1})
        assert r_blocked.status_code == 503
        assert r_blocked.json() == {
            "error": "read_only_mode",
            "detail": "当前节点处于只读备库/演练模式，禁止写入",
        }
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM audit_log") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_cluster_epoch_atomic_advance_cas_and_cli(pool, clean, settings, monkeypatch, capsys):
    # 1) 迁移 242 初始化单行 (1, 1, 'oci') 且强制 id = 1 单行约束
    async with pool.acquire() as conn:
        cur = await cluster_epoch.current_epoch(conn)
        assert cur["id"] == 1 and cur["epoch"] == 1 and cur["owner_node"] == "oci"
        assert cur["updated_at"]
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("INSERT INTO cluster_epoch(id, epoch, owner_node) VALUES (2, 1, 'bad')")

        # 2) CAS 匹配成功递增
        adv = await cluster_epoch.advance_epoch(conn, "macstudio", expected_epoch=1)
        assert adv["epoch"] == 2 and adv["previous_epoch"] == 1 and adv["owner_node"] == "macstudio"

        # 3) 过期 expected_epoch CAS 失败（防双主错切），库内状态不变
        with pytest.raises(cluster_epoch.EpochConflictError) as exc_info:
            await cluster_epoch.advance_epoch(conn, "oci-stale", expected_epoch=1)
        assert exc_info.value.expected == 1
        assert exc_info.value.actual == 2
        assert exc_info.value.owner_node == "macstudio"
        still = await cluster_epoch.current_epoch(conn)
        assert still["epoch"] == 2 and still["owner_node"] == "macstudio"

        # 4) 并发 CAS 竞争：两个协程同时以 expected_epoch=2 推进，恰好 1 个成功、1 个冲突
        async def _race(owner: str):
            async with pool.acquire() as c2:
                return await cluster_epoch.advance_epoch(c2, owner, expected_epoch=2)

        results = await asyncio.gather(_race("node-a"), _race("node-b"), return_exceptions=True)
        oks = [r for r in results if isinstance(r, dict)]
        errs = [r for r in results if isinstance(r, cluster_epoch.EpochConflictError)]
        assert len(oks) == 1 and oks[0]["epoch"] == 3
        assert len(errs) == 1 and errs[0].actual == 3

    # 5) CLI `hakoniwa epoch show` 与 `hakoniwa epoch advance --owner ... --expected ...`
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    await cli.epoch_show(SimpleNamespace())
    shown = json.loads(capsys.readouterr().out)
    assert shown["epoch"] == 3

    await cli.epoch_advance(SimpleNamespace(owner="macstudio-v2", expected=3))
    advanced = json.loads(capsys.readouterr().out)
    assert advanced["epoch"] == 4 and advanced["owner_node"] == "macstudio-v2"

    # CLI CAS 冲突退出码为 2
    with pytest.raises(SystemExit) as sysexit:
        await cli.epoch_advance(SimpleNamespace(owner="stale-node", expected=3))
    assert sysexit.value.code == 2
    err_payload = json.loads(capsys.readouterr().err)
    assert err_payload["error"] == "epoch_conflict" and err_payload["actual"] == 4


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_primary_epoch_fences_scheduler_router_and_http_writes(
    pool, clean, settings, monkeypatch
):
    """模拟旧主持有 epoch=1，新主将库推进至 epoch=2 后，旧主的周期调度、事件路由与 HTTP 写入口全部立刻拦截。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    morning_now = datetime(2026, 12, 16, 8, 30, tzinfo=tz)

    # 准备调度前提（桥在线、开启 schedule）和一条未路由事件
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE nijika_bridge_state SET host='wsl', session_id='s1', last_seen_at=now(), updated_at=now() WHERE id=1"
        )
        ev_res = await events.ingest(
            conn,
            sealer,
            source="mac-collector",
            kind="activitywatch",
            payload={"host": "mbp", "active_seconds": 120},
            actor="collector",
            external_id="epoch-fence-ev-1",
        )
        ev_id = int(ev_res["id"])
        # 放一条到点回看心事，验证 follow_ups 也不会执行
        await conn.execute(
            """INSERT INTO concerns(key, origin, title, why, status, next_look)
               VALUES ('self:epoch-fence', 'self', $1, $2, 'open', $3)""",
            sealer.seal("待跟进事项"),
            sealer.seal("测试防双跑"),
            datetime(2026, 12, 16, 8, 0, tzinfo=tz),
        )

    # 构造旧主 Brain（pinned_epoch=1）与旧主 events.Env（pinned_epoch=1）
    old_settings = settings.model_copy(update={"node_role": "primary", "expected_epoch": 1})
    old_nenrin = nenrin.NenrinClient(old_settings)
    old_brain = Brain(
        pool,
        sealer,
        old_nenrin,
        None,
        old_settings,
        lambda: date(2026, 12, 16),
        lambda: morning_now,
    )
    old_brain.pinned_epoch = 1
    old_env = events.Env(pool, sealer, old_settings, None, old_brain, None, lambda: date(2026, 12, 16), pinned_epoch=1)

    # 新主将库推进至 epoch=2
    async with pool.acquire() as conn:
        adv = await cluster_epoch.advance_epoch(conn, "macstudio", expected_epoch=1)
        assert adv["epoch"] == 2
        assert await cluster_epoch.is_writer_active(conn, 1) is False
        assert await cluster_epoch.is_writer_active(conn, 2) is True
        with pytest.raises(cluster_epoch.StaleEpochError):
            await cluster_epoch.assert_writer_epoch(conn, 1)

    # 1) 旧主周期调度被立即拦截：tick / follow_ups / auto_verify / business_sync 均零任务、零副作用
    ran_tick = await butler_schedule.tick(old_brain, morning_now, retire_legacy=True)
    ran_follow = await butler_schedule.follow_ups(old_brain, morning_now)
    ran_verify = await butler_schedule.auto_verify(old_brain)
    ran_biz = await butler_schedule.business_sync(old_brain)
    assert ran_tick == []
    assert ran_follow == []
    assert ran_verify == []
    assert ran_biz == {"skipped": "stale_epoch"}

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM butler_runs") == 0
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == 0
        assert await conn.fetchval("SELECT count(*) FROM butler_schedule") == 0
        assert await conn.fetchval("SELECT count(*) FROM concerns WHERE next_look IS NOT NULL") == 1

    # 2) 旧主事件路由被立即拦截：事件保持 status='new'，零路由副作用
    routed_old = await events.route_pending(old_env)
    assert routed_old == {"routed": 0, "inbox": 0, "ignored": 0, "failed": 0, "notified": 0}
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM events WHERE id=$1", ev_id) == "new"

    # 3) 新主（pinned_epoch=2）路由事件与周期调度均正常生效（反向证明旧主返回空确实是 epoch 拦截而非无事可做）
    new_settings = settings.model_copy(update={"node_role": "primary", "expected_epoch": 2})
    new_nenrin = nenrin.NenrinClient(new_settings)
    new_brain = Brain(
        pool,
        sealer,
        new_nenrin,
        None,
        new_settings,
        lambda: date(2026, 12, 16),
        lambda: morning_now,
    )
    new_brain.pinned_epoch = 2
    ran_new_tick = await butler_schedule.tick(new_brain, morning_now, retire_legacy=True)
    assert any(job == "morning" for job, _slot, _rid in ran_new_tick), ran_new_tick
    new_env = events.Env(pool, sealer, new_settings, None, new_brain, None, lambda: date(2026, 12, 16), pinned_epoch=2)
    routed_new = await events.route_pending(new_env)
    assert routed_new["routed"] == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM events WHERE id=$1", ev_id) == "routed"
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='morning'") == 1
    await new_nenrin.aclose()

    # 4) 端到端 HTTP 验证：旧主服务启动认领 epoch=2，随后新主推进到 epoch=3 -> 旧主写接口立即 503 stale_epoch
    fake = FakeNenrin()
    real_n = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as conn:
        api_key = await create_key(conn, "epoch-http-key", ["read", "write", "sealed"])
    primary_settings = settings.model_copy(update={"dev_owner": True, "node_role": "primary"})
    with TestClient(server.build_app(primary_settings), client=("127.0.0.1", 5000)) as tc:
        # 默认模式 /health 透出 read_only: false
        rh = tc.get("/health")
        assert rh.status_code == 200 and rh.json()["read_only"] is False
        assert server.state.pinned_epoch == 2

        # epoch 一致时，写接口正常工作（dev_owner=True 为本人身份）
        r_ok = tc.post("/api/hands/pause", json={"paused": True})
        assert r_ok.status_code == 200 and r_ok.json() == {"paused": True}

        # 新主将库推进到 epoch=3
        async with pool.acquire() as conn:
            adv3 = await cluster_epoch.advance_epoch(conn, "macstudio-new", expected_epoch=2)
            assert adv3["epoch"] == 3
            audit_before = await conn.fetchval("SELECT count(*) FROM audit_log")

        # 旧主写接口（本人与 API key 两条路径）均立刻返回 503 stale_epoch，且零业务写入、零 audit_log 写入
        r_stale = tc.post("/api/hands/pause", json={"paused": False})
        assert r_stale.status_code == 503
        assert r_stale.json()["error"] == "stale_epoch"

        r_stale_key = tc.post(
            "/api/ingest",
            json={"source": "test", "kind": "ping", "payload": {}},
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert r_stale_key.status_code == 503
        assert r_stale_key.json()["error"] == "stale_epoch"

        # 旧主只读 GET 接口不受写护栏阻断
        assert tc.get("/api/me", headers={"Authorization": f"Bearer {api_key}"}).status_code == 200

        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT value FROM settings WHERE key='hands.paused'") == "true"
            assert await conn.fetchval("SELECT count(*) FROM events WHERE source='test'") == 0
            assert await conn.fetchval("SELECT count(*) FROM audit_log") == audit_before

    # lifespan 关闭后 pinned_epoch 自动清空，避免污染后续进程/测试
    await old_nenrin.aclose()
    assert server.state.pinned_epoch is None


def test_settings_env_parsing_for_readonly_and_epoch(monkeypatch):
    monkeypatch.setenv("HAKONIWA_READ_ONLY_MODE", "true")
    monkeypatch.setenv("HAKONIWA_NODE_ROLE", " PRIMARY ")
    monkeypatch.setenv("HAKONIWA_EXPECTED_EPOCH", "")
    s = Settings(_env_file=None)
    assert s.read_only_mode is True
    assert s.node_role == "primary"
    assert s.expected_epoch is None

    monkeypatch.setenv("HAKONIWA_EXPECTED_EPOCH", "7")
    monkeypatch.setenv("HAKONIWA_NODE_ID", " macstudio ")
    s2 = Settings(_env_file=None)
    assert s2.expected_epoch == 7
    assert s2.node_id == "macstudio"


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_mail_sync_blocked_in_readonly_standby_and_stale_node(
    pool, clean, settings, monkeypatch, capsys
):
    """① read_only_mode=True、node_role=standby 或 node_id/epoch 失权时，CLI 写入口（mail_sync）立即拦截，零发信、零日历、零心跳。"""
    side_effects: list[str] = []

    async def _boom_flush(*_a, **_kw):
        side_effects.append("outbox_flush")
        raise AssertionError("禁止在只读/备库/失权节点发信")

    async def _boom_gcal(*_a, **_kw):
        side_effects.append("gcal_sync")
        raise AssertionError("禁止在只读/备库/失权节点同步日历")

    async def _boom_mail(*_a, **_kw):
        side_effects.append("mail_sync")
        raise AssertionError("禁止在只读/备库/失权节点收信")

    monkeypatch.setattr(mailbox, "flush_due_queued", _boom_flush)
    monkeypatch.setattr(gcal, "sync", _boom_gcal)
    monkeypatch.setattr(mail, "sync_and_extract", _boom_mail)

    # 1) read_only_mode=True 立即拒绝
    monkeypatch.setattr(cli, "get_settings", lambda: settings.model_copy(update={"read_only_mode": True}))
    with pytest.raises(SystemExit) as e1:
        await cli.mail_sync(SimpleNamespace())
    assert e1.value.code == 3
    assert json.loads(capsys.readouterr().err)["error"] == "read_only_mode"

    # 2) node_role='standby'（即便未显式设 read_only_mode）默认等同只读拒写
    monkeypatch.setattr(cli, "get_settings", lambda: settings.model_copy(update={"read_only_mode": False, "node_role": "standby"}))
    with pytest.raises(SystemExit) as e2:
        await cli.mail_sync(SimpleNamespace())
    assert e2.value.code == 3
    assert json.loads(capsys.readouterr().err)["error"] == "read_only_mode"

    # 3) node_id 与库中 owner_node 不一致时（已切主到 macstudio，旧主 oci 跑 timer）立即拦截
    async with pool.acquire() as conn:
        await cluster_epoch.advance_epoch(conn, "macstudio", expected_epoch=1)
    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: settings.model_copy(update={"read_only_mode": False, "node_role": "primary", "node_id": "oci"}),
    )
    with pytest.raises(SystemExit) as e3:
        await cli.mail_sync(SimpleNamespace())
    assert e3.value.code == 3
    assert json.loads(capsys.readouterr().err)["error"] == "stale_epoch"

    assert side_effects == []
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM settings WHERE key LIKE 'heartbeat.%'") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_node_id_sovereignty_refuses_startup_recovery_and_standby_blocks_http_writes(
    pool, clean, settings, monkeypatch
):
    """② node_id='oci' 但库 owner_node='macstudio' 时启动失权直接抛 StaleEpochError 拒启写恢复；
    且 node_role='standby' 默认等同只读拒写。"""
    async with pool.acquire() as conn:
        await cluster_epoch.advance_epoch(conn, "macstudio", expected_epoch=1)

    recovered: list[str] = []

    def _trap(name: str):
        async def _boom(*_a, **_kw):
            recovered.append(name)
            raise AssertionError(f"失权启动严禁执行恢复任务 {name}")
        return _boom

    monkeypatch.setattr(atelier, "startup", _trap("atelier.startup"))
    monkeypatch.setattr(gdrive_ops, "startup", _trap("gdrive_ops.startup"))
    monkeypatch.setattr(music_song_art, "backfill_atelier", _trap("backfill_atelier"))
    monkeypatch.setattr(music_song_art, "resume_pending", _trap("resume_pending"))
    monkeypatch.setattr(Brain, "recover", _trap("brain.recover"))
    monkeypatch.setattr(plain_chat, "startup", _trap("plain_chat.startup"))

    stale_primary = settings.model_copy(update={"node_role": "primary", "node_id": "oci", "read_only_mode": False})
    with pytest.raises(cluster_epoch.StaleEpochError) as exc_info:
        with TestClient(server.build_app(stale_primary)):
            pass
    assert exc_info.value.owner_node == "macstudio"
    assert exc_info.value.expected_owner == "oci"
    assert recovered == []
    assert server.state.pinned_epoch is None

    # node_role='standby'（read_only_mode=False）自动视为只读：不跑迁移/恢复、/health read_only=true、写接口 503
    monkeypatch.setattr(server, "migrate", _trap("migrate"))
    standby_cfg = settings.model_copy(update={"node_role": "standby", "read_only_mode": False, "dev_owner": True})
    with TestClient(server.build_app(standby_cfg), client=("127.0.0.1", 5000)) as tc:
        rh = tc.get("/health")
        assert rh.status_code == 200 and rh.json()["read_only"] is True
        r_post = tc.post("/api/hands/pause", json={"paused": True})
        assert r_post.status_code == 503 and r_post.json()["error"] == "read_only_mode"
    assert recovered == []


@pytest.mark.asyncio(loop_scope="session")
async def test_events_router_stale_returns_before_apns_and_mcp_write_guard(
    pool, clean, settings, monkeypatch
):
    """③ 事件路由期间失权立刻返回绝不触发 APNs 推送；MCP 写类工具统一受只读与 epoch 校验，只读工具不受影响。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    apns_calls: list[str] = []

    async def _boom_apns(*_a, **_kw):
        apns_calls.append("flush_apns_outbox")
        raise AssertionError("失权后严禁执行 APNs 推送冲刷")

    async def _boom_notify(*_a, **_kw):
        apns_calls.append("notify")
        raise AssertionError("失权后严禁执行 notify 推送")

    monkeypatch.setattr(event_coalescer, "flush_apns_outbox", _boom_apns)
    monkeypatch.setattr(notify, "notify", _boom_notify)

    # 模拟 route_pending 执行完毕但紧接着被新主切主（epoch 1 -> 2）：_router_tick 必须立刻 return False，不碰 APNs/心跳
    orig_route_pending = events.route_pending

    async def _route_then_failover(env, limit=50):
        out = await orig_route_pending(env, limit=limit)
        async with pool.acquire() as c:
            await cluster_epoch.advance_epoch(c, "macstudio", expected_epoch=1)
        return out

    monkeypatch.setattr(events, "route_pending", _route_then_failover)
    old_env = events.Env(
        pool,
        sealer,
        settings.model_copy(update={"node_role": "primary", "expected_epoch": 1}),
        None,
        None,
        None,
        lambda: date(2026, 12, 16),
        pinned_epoch=1,
    )
    ok = await events._router_tick(old_env)
    assert ok is False
    assert apns_calls == []
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT value FROM settings WHERE key='heartbeat.router'") is None

    # MCP 写类工具在 read_only_mode / stale_epoch 下被拦截，只读工具（hakoniwa_schema）不受影响
    from starlette.requests import Request
    who_rw = Principal("key", "agent-mcp", frozenset({"read", "write", "sealed"}))
    req = Request({"type": "http", "method": "POST", "path": "/mcp", "headers": [], "state": {"principal": who_rw}})
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=req, meta=None))

    # a) read_only_mode=True：写工具拒绝，只读工具放行
    ro_state = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=settings.model_copy(update={"read_only_mode": True}),
        pinned_epoch=None,
    )
    monkeypatch.setattr(mcp_tools, "_state", ro_state)
    with pytest.raises(ToolError, match="read_only_mode"):
        await mcp_tools.mcp.call_tool("hakoniwa_add", {"collection": "journal", "data": {"body": "x"}}, context=ctx)
    schema_out = await mcp_tools.mcp.call_tool("hakoniwa_schema", {}, context=ctx)
    assert schema_out is not None

    # b) stale_epoch（pinned=1，库当前=2）：写工具拒绝，只读工具放行
    stale_state = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=settings.model_copy(update={"read_only_mode": False, "node_role": "primary", "expected_epoch": 1}),
        pinned_epoch=1,
    )
    monkeypatch.setattr(mcp_tools, "_state", stale_state)
    with pytest.raises(ToolError, match="stale_epoch"):
        await mcp_tools.mcp.call_tool("hakoniwa_add", {"collection": "journal", "data": {"body": "x"}}, context=ctx)
    schema_out2 = await mcp_tools.mcp.call_tool("hakoniwa_schema", {}, context=ctx)
    assert schema_out2 is not None

