"""Stage 4 回归测试：APNs 公开模板白名单、token 加密与分代 410 安全失活、429 退避、ADHD 跨端会话、走神仅陪做期生效、2分钟微点火与无字能量锚点。"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio

from hakoniwa import adhd_sessions, apns, db
from hakoniwa.config import Settings
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
TEST_DSN = os.environ.get("HAKONIWA_TEST_DATABASE_URL", "")
_needs_pg = pytest.mark.skipif(not TEST_DSN, reason="需要 HAKONIWA_TEST_DATABASE_URL")


@pytest_asyncio.fixture
async def pg_pool():
    pool = await db.create_pool(TEST_DSN, min_size=1, max_size=4)
    async with pool.acquire() as conn:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    await db.migrate(TEST_DSN)
    try:
        yield pool
    finally:
        await pool.close()


def _sealer() -> Sealer:
    return Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")


def test_apns_public_payload_interactive_categories_and_sensitive_redaction():
    p_alert = apns.build_public_payload(
        "alert",
        template_key="t3_waiting",
        title="工坊待拍板 · 箱庭",
        subtitle="升级 iOS 通知与灵动岛",
        body="请确认是否部署测试版（**不要写** 录音 和 专注达）",
        category="HAKONIWA_T3_APPROVE",
        thread_id="t3-abc",
        collapse_id="t3-abc",
        action_meta={"thread_id": "abc", "env_id": "mac-1", "request_id": "req-9", "t3_event": "waiting"},
        url="hakoniwa://t3?env=mac-1&thread=abc",
    )
    assert p_alert["aps"]["alert"]["title"] == "工坊待拍板 · 箱庭"
    assert p_alert["aps"]["alert"]["subtitle"] == "升级 iOS 通知与灵动岛"
    assert "请确认是否部署测试版" in p_alert["aps"]["alert"]["body"]
    assert p_alert["aps"]["category"] == "HAKONIWA_T3_APPROVE"
    assert p_alert["aps"]["thread-id"] == "t3-abc"
    assert p_alert["aps"]["interruption-level"] == "time-sensitive"
    assert p_alert["_apns_collapse_id"] == "t3-abc"
    assert p_alert["thread_id"] == "abc" and p_alert["request_id"] == "req-9"
    # 录音/采集与医疗词仍严格过滤（ref）
    blob = json.dumps(p_alert, ensure_ascii=False)
    for forbidden in ("录音", "专注达", "**"):
        assert forbidden not in blob

    # 非法模板与非法分类回落安全默认值，绝不泄露敏感词
    p_unknown = apns.build_public_payload("alert", template_key="专注达 18mg 吃药了", category="FAKE_CAT")
    assert "专注达" not in json.dumps(p_unknown, ensure_ascii=False)
    assert "category" not in p_unknown["aps"]

    # 灵动岛支持 workshop / generating 及富上下文，但拒绝非法 mode
    p_la = apns.build_public_payload(
        "liveactivity", live_event="start", live_mode="workshop",
        session_id="sess-1", is_running=True, needs_attention=True,
        live_title="工坊待拍板 · 箱庭", live_subtitle="等待确认计划（含录音词测试）",
        session_kind="t3", active_session_id="th-1", deep_link="hakoniwa://t3?thread=th-1",
        progress=0.5, badge_count=2,
    )
    assert p_la["aps"]["event"] == "start"
    cs = p_la["aps"]["content-state"]
    assert cs["mode"] == "workshop"
    assert cs["title"] == "工坊待拍板 · 箱庭"
    assert "录音" not in cs["subtitle"]
    assert cs["sessionKind"] == "t3" and cs["badgeCount"] == 2 and cs["progress"] == 0.5
    assert p_la["aps"]["attributes-type"] == "HakoniwaCaptureAttributes"

    p_bad_la = apns.build_public_payload("liveactivity", live_event="update", live_mode="录音中")
    assert p_bad_la["aps"]["content-state"]["mode"] == "standby"


@_needs_pg
@pytest.mark.asyncio
async def test_apns_endpoint_generation_410_protection_and_retry_backoff(pg_pool):
    sealer = _sealer()
    settings = Settings(apns_team_id="", apns_key_id="K123", apns_bundle_id="org.hakoniwa.hibi")
    now = datetime(2026, 11, 26, 18, 30, tzinfo=JST)

    async with pg_pool.acquire() as conn:
        ep1 = await apns.register_endpoint(
            conn, sealer, installation_id="iphone-17p", token="a" * 64, token_kind="device", environment="production",
        )
        assert ep1["generation"] == 1
        # token 密文入库，绝不明文落库
        raw_stored = await conn.fetchval("SELECT token_sealed FROM push_endpoints WHERE id=$1::uuid", ep1["endpoint_id"])
        assert raw_stored.startswith("enc:") and ("a" * 64) not in raw_stored

        # 排队一条 200 成功、一条 429 重试
        n1 = await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="k-ok", template_key="her_message", now_dt=now,
        )
        n2 = await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="k-retry", template_key="depart", now_dt=now,
        )
        # 同 dedupe_key 幂等去重
        n1_dup = await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="k-ok", template_key="her_message", now_dt=now,
        )
        assert n1 == 1 and n2 == 1 and n1_dup == 0

    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if len(calls) == 1:
            return httpx.Response(200, headers={"apns-id": "apns-ok-1"})
        return httpx.Response(429, json={"reason": "TooManyRequests"})

    res = await apns.process_outbox(pg_pool, sealer, settings, transport=httpx.MockTransport(handler), now_dt=now)
    assert res["sent"] == 1 and res["retry"] == 1

    # 测试 410 分代保护：投递是 generation 1，但若期间未轮换 -> 失活；若期间已轮换为 generation 2 -> 绝不误杀
    async with pg_pool.acquire() as conn:
        await apns.enqueue_for_active_endpoints(conn, push_type="alert", dedupe_key="k-410", template_key="event", now_dt=now)

    def handler_410(req: httpx.Request) -> httpx.Response:
        del req
        return httpx.Response(410, json={"reason": "Unregistered"})

    res410 = await apns.process_outbox(pg_pool, sealer, settings, transport=httpx.MockTransport(handler_410), now_dt=now)
    assert res410["dropped"] == 1
    async with pg_pool.acquire() as conn:
        active_after = await conn.fetchval("SELECT active FROM push_endpoints WHERE id=$1::uuid", ep1["endpoint_id"])
        assert active_after is False

        # 重新换发新 token -> generation 递增到 2 并重新激活
        ep2 = await apns.register_endpoint(
            conn, sealer, installation_id="iphone-17p", token="b" * 64, token_kind="device", environment="production",
        )
        assert ep2["generation"] == 2 and ep2["active"] is True


@_needs_pg
@pytest.mark.asyncio
async def test_adhd_sessions_body_doubling_scope_micro_ignition_and_energy_arc(pg_pool):
    sealer = _sealer()
    day = date(2026, 11, 26)
    t0 = datetime(2026, 11, 26, 9, 0, tzinfo=JST)
    async with pg_pool.acquire() as conn:
        # 登记 live_start + live_activity 端点
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="c" * 64, token_kind="live_start")
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="d" * 64, token_kind="live_activity", activity_id="act-1")

        # 写一条 dossiers.half_step 供 2 分钟微点火直接复用
        await conn.execute(
            """INSERT INTO dossiers(slug, title, status, priority, project, narrative_sealed, half_step_sealed)
               VALUES ('waseda-paper', '及川研实验报告', 'active', 1, '研究', $1, $2)""",
            sealer.seal("准备下周二组会"),
            sealer.seal("先打开 eval.py 跑通 1 组基线对照"),
        )

        # 1. 开启 body_doubling 25 分钟会话 -> 自动入队 liveactivity start 推送
        sess = await adhd_sessions.start_session(
            conn, sealer, kind="body_doubling", title="写实验报告", duration_min=25, now_dt=t0,
        )
        assert sess["live_mode"] == "focus"
        la_cnt = await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type='liveactivity'")
        assert la_cnt == 1

        # 2. 延后 +10 分钟 -> target_at 推进、revision 递增且更新灵动岛
        ext = await adhd_sessions.extend_session(
            conn, sealer, sess["session_id"], add_minutes=10, now_dt=t0 + timedelta(minutes=3),
        )
        assert ext["added_minutes"] == 10 and ext["revision"] == 2

        # 3. 陪做期间允许接收前景 App 类别并识别轻度漂移
        fc_ok = await adhd_sessions.report_session_focus_category(
            conn, sealer, session_id=sess["session_id"], category="video", app_name="YouTube", now_dt=t0 + timedelta(minutes=5),
        )
        assert fc_ok["accepted"] is True and fc_ok["gentle_nudge"] is True

        # 4. 结束会话并留 1 行断点 -> 之后再报走神类别必须被拒（非陪做期严禁抓包）
        await adhd_sessions.end_session(
            conn, sealer, sess["session_id"], status="completed", resume_note="eval.py 跑完第 2 组，下一步画图", now_dt=t0 + timedelta(minutes=25),
        )
        fc_after = await adhd_sessions.report_session_focus_category(
            conn, sealer, session_id=sess["session_id"], category="video", app_name="YouTube", now_dt=t0 + timedelta(minutes=30),
        )
        assert fc_after["accepted"] is False and fc_after["reason"] == "no_active_body_doubling"

        # 5. 手表无字能量锚点 + 11:00 快照（处于高专注窗，零药名/零医学词）
        await adhd_sessions.record_energy_anchor(conn, sealer, source="watch", recorded_at=datetime(2026, 11, 26, 8, 30, tzinfo=JST))
        snap = await adhd_sessions.get_active_snapshot(conn, sealer, day=day, now_dt=datetime(2026, 11, 26, 11, 0, tzinfo=JST))
        assert snap["resume_checkpoint"]["note"] == "eval.py 跑完第 2 组，下一步画图"
        assert snap["micro_ignition"]["half_step"] == "先打开 eval.py 跑通 1 组基线对照"
        assert snap["micro_ignition"]["duration_sec"] == 120
        assert snap["energy_arc"]["anchored"] is True and snap["energy_arc"]["phase"] == "golden"
        snap_str = json.dumps(snap, ensure_ascii=False)
        for forbidden in ("专注达", "择思达", "利他林", "ADHD", "Concerta", "吃药", "服药"):
            assert forbidden not in snap_str


@_needs_pg
@pytest.mark.asyncio
async def test_live_activity_single_slot_supersede_priority_and_collapse_headers(pg_pool):
    """回归：多通道灵动岛优先级调度（T3 待拍板 > 专注 > 生图 > T3 运行 > 虹夏）、单槽旧令牌自动失活、end 后自动失活与 collapse-id 头透传。"""
    sealer = _sealer()
    settings = Settings(apns_team_id="", apns_key_id="K123", apns_bundle_id="org.hakoniwa.hibi")
    t0 = datetime(2026, 12, 1, 15, 0, tzinfo=JST)

    async with pg_pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="1" * 64, token_kind="device", environment="sandbox")
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="2" * 64, token_kind="live_start", environment="sandbox")

        # 1. 无活跃 live_activity 时，生图开始 -> 走 live_start push-to-start
        q1 = await apns.sync_live_lane(
            conn, source="atelier", active=True, mode="generating",
            title="曲绘生成中", subtitle="星屑 · 0/2", progress=0.1, session_kind="atelier", now_dt=t0,
        )
        assert q1 == 1
        # 相同状态幂等不重发
        q1_dup = await apns.sync_live_lane(
            conn, source="atelier", active=True, mode="generating",
            title="曲绘生成中", subtitle="星屑 · 0/2", progress=0.1, session_kind="atelier", now_dt=t0 + timedelta(seconds=2),
        )
        assert q1_dup == 0

        # 2. 注册两次 live_activity：新的自动把旧的标为 superseded，并给旧活动补发一条 ev=end 避免手机端残留孤儿岛
        ep_a = await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="3" * 64, token_kind="live_activity", activity_id="act-old", environment="sandbox", now_dt=t0 + timedelta(seconds=5))
        ep_b = await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="4" * 64, token_kind="live_activity", activity_id="act-new", environment="sandbox", now_dt=t0 + timedelta(seconds=6))
        old_active = await conn.fetchval("SELECT active FROM push_endpoints WHERE id=$1::uuid", ep_a["endpoint_id"])
        assert old_active is False

        # 3. 此时 T3 出现待拍板（优先级 100 > atelier 70）-> 走 live_activity update 抢占展示
        q2 = await apns.sync_live_lane(
            conn, source="t3", active=True, mode="workshop",
            title="工坊待拍板 · 箱庭", subtitle="升级通知与灵动岛", needs_attention=True,
            session_kind="t3", badge_count=1, now_dt=t0 + timedelta(seconds=10),
        )
        assert q2 == 1

        # 4. 清除 T3 -> 自动回退展示仍在跑的 atelier
        q3 = await apns.sync_live_lane(conn, source="t3", active=False, now_dt=t0 + timedelta(seconds=20))
        assert q3 == 1
        # 清除 atelier -> 全部通道空，发 end 收岛
        q4 = await apns.sync_live_lane(conn, source="atelier", active=False, end_title="曲绘已完成", now_dt=t0 + timedelta(seconds=30))
        assert q4 == 1

        # 5. 带 collapse_id 的交互通知
        await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="col-1", template_key="decision",
            title="等你拍板", body="合并箱庭改动", category="HAKONIWA_DECIDE",
            collapse_id="decide-42", action_meta={"decision_id": "42"}, now_dt=t0 + timedelta(seconds=35),
        )

    seen_headers: list[dict[str, str]] = []
    seen_bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(req.headers))
        seen_bodies.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, headers={"apns-id": f"id-{len(seen_headers)}"})

    res = await apns.process_outbox(pg_pool, sealer, settings, limit=20, transport=httpx.MockTransport(handler), now_dt=t0 + timedelta(seconds=40))
    assert res["sent"] == 6
    # 验证被顶替的旧活动 ep_a 确实收到了一条 ev=end 收岛推送
    assert any((b.get("aps") or {}).get("event") == "end" and (b.get("aps") or {}).get("content-state", {}).get("title") == "已更新" for b in seen_bodies)
    # 验证 collapse-id 通过 HTTP 头发送且不残留内部字段在 JSON body 里
    alert_idx = next(i for i, b in enumerate(seen_bodies) if b.get("decision_id") == "42")
    assert seen_headers[alert_idx].get("apns-collapse-id") == "decide-42"
    assert "_apns_collapse_id" not in seen_bodies[alert_idx]
    assert seen_bodies[alert_idx]["aps"]["category"] == "HAKONIWA_DECIDE"

    # 验证 liveactivity end 发送成功后，对应 live_activity 端点已自动失活
    async with pg_pool.acquire() as conn:
        b_row = await conn.fetchrow("SELECT active, invalidated_reason FROM push_endpoints WHERE id=$1::uuid", ep_b["endpoint_id"])
        assert b_row["active"] is False and b_row["invalidated_reason"] == "ended"


def test_life_state_routes_allow_sealed_write_api_key_and_block_readonly_key():
    """回归：手机端 hibi API Key（read+write+sealed，非浏览器 owner）必须能注册 APNs 端点，只读 sealed key 必须 403。"""
    from starlette.responses import JSONResponse
    from hakoniwa import life_state
    from hakoniwa.auth import Principal

    seen_flags: dict[str, bool] = {}

    def fake_api_wrap(scope: str, owner_only: bool = False):
        def deco(fn):
            seen_flags[fn.__name__] = owner_only
            return fn
        return deco

    routes = life_state.build_routes(
        api_wrap=fake_api_wrap,
        state=None,
        body_fn=None,
        json_fn=lambda code, data: JSONResponse(data, status_code=code),
        today_fn=lambda: date(2026, 11, 26),
        now_fn=lambda: datetime(2026, 11, 26, 19, 0, tzinfo=JST),
    )
    by_path = {r.path: r.endpoint for r in routes}
    for path in (
        "/api/life/push/endpoints",
        "/api/life/push/live-state",
        "/api/life/adhd/active",
        "/api/life/adhd/sessions",
        "/api/life/adhd/sessions/{session_id:str}/extend",
        "/api/life/adhd/energy-anchor",
    ):
        assert seen_flags[by_path[path].__name__] is False

    # 只读 sealed key 调 POST /api/life/push/endpoints 应直接 403
    import asyncio
    ro_key = Principal(name="ro", kind="api_key", scopes=frozenset({"read", "sealed"}))
    resp = asyncio.run(by_path["/api/life/push/endpoints"](None, ro_key))
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_apns_register_reinstall_dedup_and_device_410_cascades_live_endpoints():
    """回归（任务 2）：同 token_hmac 换 installation_id 重装自动去重；device 410/BadDeviceToken 按同 installation_id 联动清理 live_start/live_activity。"""
    sealer = _sealer()
    settings = Settings(apns_team_id="", apns_key_id="K123", apns_bundle_id="org.hakoniwa.hibi")
    now = datetime(2026, 12, 1, 16, 0, tzinfo=JST)

    exec_calls: list[tuple[str, tuple]] = []

    class _RegConn:
        async def execute(self, sql, *args):
            exec_calls.append((sql, args))
            return "UPDATE 1"

        async def fetchrow(self, sql, *args):
            exec_calls.append((sql, args))
            return {"id": "ep-new-1", "generation": 1, "active": True}

    await apns.register_endpoint(_RegConn(), sealer, installation_id="inst-new", token="a" * 64, token_kind="device")
    assert any("invalidated_reason = 'reinstalled'" in sql and args[1] == "device" and args[2] == "inst-new" for sql, args in exec_calls)

    exec_calls.clear()
    await apns.register_endpoint(_RegConn(), sealer, installation_id="inst-new", token="b" * 64, token_kind="live_start")
    assert any("invalidated_reason = 'reinstalled'" in sql and args[1] == "live_start" and args[2] == "inst-new" for sql, args in exec_calls)

    # 验证 process_outbox：device 端点 410 失活 -> 同 installation_id 的 live_start/live_activity 联动标 device_unregistered
    class _FakeTx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    outbox_sqls: list[tuple[str, tuple]] = []
    claimed_row = {
        "id": "deliv-1",
        "endpoint_id": "ep-dev-1",
        "push_type": "alert",
        "payload_json": json.dumps({"aps": {"alert": {"title": "箱庭", "body": "测试"}}}),
        "attempts": 0,
        "expires_at": now + timedelta(hours=1),
        "token_sealed": sealer.seal("c" * 64),
        "environment": "production",
        "generation": 1,
        "active": True,
        "installation_id": "inst-uninstalled",
        "token_kind": "device",
    }
    inval_return = {"val": "ep-dev-1"}

    class _OutboxConn:
        def transaction(self):
            return _FakeTx()

        async def fetch(self, sql, *args):
            return [claimed_row]

        async def fetchval(self, sql, *args):
            outbox_sqls.append((sql, args))
            return inval_return["val"]

        async def execute(self, sql, *args):
            outbox_sqls.append((sql, args))
            return "UPDATE 1"

    class _OutboxPool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return _OutboxConn()

                async def __aexit__(self_inner, *a):
                    return False

            return _Ctx()

    res = await apns.process_outbox(
        _OutboxPool(),
        sealer,
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(410, json={"reason": "Unregistered"})),
        now_dt=now,
    )
    assert res["dropped"] == 1
    assert any(
        "invalidated_reason = 'device_unregistered'" in sql
        and "('live_start', 'live_activity')" in sql
        and args == ("inst-uninstalled",)
        for sql, args in outbox_sqls
    )

    # 分代保护：若期间 device 已换发新 token（generation 不匹配 -> RETURNING id 为 None），绝不联动误杀新安装的 live 端点
    outbox_sqls.clear()
    inval_return["val"] = None
    await apns.process_outbox(
        _OutboxPool(),
        sealer,
        settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(400, json={"reason": "BadDeviceToken"})),
        now_dt=now,
    )
    assert not any("device_unregistered" in sql for sql, _ in outbox_sqls)


@pytest.mark.asyncio
async def test_apns_get_current_live_session_id_and_running_update_debounce(monkeypatch):
    """回归（任务 1.3）：读取当前灵动岛 session_id + running->running 45s 冗余 update 节流（waiting/focus/atelier 进度跳变仍立刻推）。"""
    t0 = datetime(2026, 12, 1, 16, 0, tzinfo=JST)
    state_store: dict[str, str] = {}
    enqueued: list[dict] = []

    class _LaneConn:
        async def fetchval(self, sql, *args):
            if "FROM settings" in sql:
                return state_store.get(args[0])
            if "FROM push_endpoints" in sql:
                return 1  # 已有活跃 live_activity，走 update 分支
            return None

        async def execute(self, sql, *args):
            if "INSERT INTO settings" in sql:
                state_store[args[0]] = args[1]
            return "INSERT 0 1"

    async def _fake_enqueue(_conn, **kw):
        enqueued.append(kw)
        return 1

    monkeypatch.setattr(apns, "enqueue_for_active_endpoints", _fake_enqueue)
    conn = _LaneConn()

    # 1. 首次 t3 running 推送
    q1 = await apns.sync_live_lane(
        conn, source="t3", active=True, mode="workshop", title="工坊 · 音栖",
        subtitle="歌词同步 · 共 2 条运行中", is_running=True, needs_attention=False,
        session_kind="t3", active_session_id="th-yinqi", now_dt=t0,
    )
    assert q1 == 1
    assert await apns.get_current_live_session_id(conn, source="t3", now_dt=t0 + timedelta(seconds=10)) == "th-yinqi"
    assert await apns.get_current_live_session_id(conn, source="t3", now_dt=t0 + timedelta(hours=2)) == ""

    # 2. 25 秒后同 t3 running 微变 -> 45s 防抖跳过
    q2 = await apns.sync_live_lane(
        conn, source="t3", active=True, mode="workshop", title="工坊 · 音栖",
        subtitle="歌词同步 · 共 3 条运行中", is_running=True, needs_attention=False,
        session_kind="t3", active_session_id="th-yinqi", badge_count=3, now_dt=t0 + timedelta(seconds=25),
    )
    assert q2 == 0 and len(enqueued) == 1

    # 3. 50 秒后（>= 45s）-> 正常发送 update
    q3 = await apns.sync_live_lane(
        conn, source="t3", active=True, mode="workshop", title="工坊 · 音栖",
        subtitle="歌词同步 · 共 3 条运行中", is_running=True, needs_attention=False,
        session_kind="t3", active_session_id="th-yinqi", badge_count=3, now_dt=t0 + timedelta(seconds=50),
    )
    assert q3 == 1 and len(enqueued) == 2

    # 4. 5 秒后出现 waiting（needs_attention=True）-> 毫秒级立刻推
    q4 = await apns.sync_live_lane(
        conn, source="t3", active=True, mode="workshop", title="工坊待拍板 · 箱庭",
        subtitle="等你确认", is_running=False, needs_attention=True,
        session_kind="t3", active_session_id="th-hk", now_dt=t0 + timedelta(seconds=55),
    )
    assert q4 == 1 and len(enqueued) == 3

    # 5. focus 倒计时更新（< 45s）-> 毫秒级立刻推；清掉 t3 waiting 先让 focus 胜出
    await apns.sync_live_lane(conn, source="t3", active=False, now_dt=t0 + timedelta(seconds=56))
    qf1 = await apns.sync_live_lane(
        conn, source="focus", active=True, mode="focus", title="专注中",
        is_running=True, target_ts=(t0 + timedelta(minutes=25)).timestamp(), now_dt=t0 + timedelta(seconds=60),
    )
    qf2 = await apns.sync_live_lane(
        conn, source="focus", active=True, mode="focus", title="专注中",
        is_running=True, target_ts=(t0 + timedelta(minutes=35)).timestamp(), now_dt=t0 + timedelta(seconds=65),
    )
    assert qf1 == 1 and qf2 == 1

    # 6. atelier 关键进度跳变（< 45s）-> 毫秒级立刻推
    await apns.sync_live_lane(conn, source="focus", active=False, now_dt=t0 + timedelta(seconds=66))
    qa1 = await apns.sync_live_lane(
        conn, source="atelier", active=True, mode="generating", title="曲绘生成中",
        subtitle="1/4", is_running=True, progress=0.25, now_dt=t0 + timedelta(seconds=70),
    )
    qa2 = await apns.sync_live_lane(
        conn, source="atelier", active=True, mode="generating", title="曲绘生成中",
        subtitle="2/4", is_running=True, progress=0.5, now_dt=t0 + timedelta(seconds=78),
    )
    assert qa1 == 1 and qa2 == 1


@_needs_pg
@pytest.mark.asyncio
async def test_apns_her_message_burst_passive_collapse_and_presence_active(pg_pool):
    """回归：passive 推送不带响铃；同线程 10 分钟内续发 her_message 自动折叠并静音；前台活跃时不重复打扰。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 1, 18, 0, tzinfo=JST)

    p_passive = apns.build_public_payload(
        "alert", template_key="her_message", title="虹夏", body="补一句",
        thread_id="chat-7", collapse_id="chat-7", interruption_level="passive",
    )
    assert p_passive["aps"]["interruption-level"] == "passive"
    assert "sound" not in p_passive["aps"]
    assert p_passive["_apns_collapse_id"] == "chat-7"

    async with pg_pool.acquire() as conn:
        await apns.register_endpoint(
            conn, sealer, installation_id="iphone-burst", token="b" * 64, token_kind="device", environment="sandbox",
        )
        # 1) 同线程首条 her_message：正常 active + 响铃，自动附 collapse_id
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="her:101", template_key="her_message",
            title="虹夏", body="第一句", thread_id="chat-7", now_dt=t0,
        ) == 1
        # 2) 2 分钟后同线程续发：自动降级 passive（无 sound）且同 collapse_id 替换原横幅
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="her:102", template_key="her_message",
            title="虹夏", body="第二句", thread_id="chat-7", now_dt=t0 + timedelta(minutes=2),
        ) == 1
        # 3) 高优告警（t3_waiting / decision）不受节流影响
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="t3:wait:1", template_key="t3_waiting",
            title="工坊待拍板", body="等你确认", thread_id="chat-7", now_dt=t0 + timedelta(minutes=3),
        ) == 1
        # 4) 15 分钟后同线程来信恢复 active + sound
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="her:103", template_key="her_message",
            title="虹夏", body="隔一阵再来", thread_id="chat-7", now_dt=t0 + timedelta(minutes=15),
        ) == 1

        rows = {
            r["dedupe_key"].split(":")[0] + ":" + r["dedupe_key"].split(":")[1]: json.loads(r["payload_json"])
            for r in await conn.fetch("SELECT dedupe_key, payload_json FROM push_deliveries")
        }
        assert rows["her:101"]["aps"]["interruption-level"] == "active"
        assert rows["her:101"]["aps"]["sound"] == "default"
        assert rows["her:101"]["_apns_collapse_id"] == "chat-7"

        assert rows["her:102"]["aps"]["interruption-level"] == "passive"
        assert "sound" not in rows["her:102"]["aps"]
        assert rows["her:102"]["_apns_collapse_id"] == "chat-7"

        assert rows["t3:wait"]["aps"]["interruption-level"] == "time-sensitive"
        assert rows["t3:wait"]["aps"]["sound"] == "default"

        assert rows["her:103"]["aps"]["interruption-level"] == "active"
        assert rows["her:103"]["aps"]["sound"] == "default"

        # 5) space_presence 前台活跃判断
        await conn.execute(
            "INSERT INTO space_presence (id, posture, updated_at) VALUES (1, 'talk', $1) "
            "ON CONFLICT (id) DO UPDATE SET posture = EXCLUDED.posture, updated_at = EXCLUDED.updated_at",
            t0,
        )
        assert await apns.is_user_active_in_space(conn, within_seconds=90, only_postures=("talk",), now_dt=t0 + timedelta(seconds=30)) is True
        assert await apns.is_user_active_in_space(conn, within_seconds=90, only_postures=("desk",), now_dt=t0 + timedelta(seconds=30)) is False
        assert await apns.is_user_active_in_space(conn, within_seconds=90, only_postures=("talk",), now_dt=t0 + timedelta(minutes=3)) is False


def test_apns_quiet_hours_and_probe_decision_filter():
    """回归（2026-12-07 降噪）：23:30–07:30 JST 夜间静默边界与探针/自检脏卡片过滤。"""
    assert apns.is_quiet_hours(datetime(2026, 12, 7, 23, 29, tzinfo=JST)) is False
    assert apns.is_quiet_hours(datetime(2026, 12, 7, 23, 30, tzinfo=JST)) is True
    assert apns.is_quiet_hours(datetime(2026, 12, 7, 3, 15, tzinfo=JST)) is True
    assert apns.is_quiet_hours(datetime(2026, 12, 7, 7, 29, tzinfo=JST)) is True
    assert apns.is_quiet_hours(datetime(2026, 12, 7, 7, 30, tzinfo=JST)) is False

    for dirty in ("probe", "PROBE", "noop", "noop-check", "pending-cards-check", "probe:daily", "selftest:1"):
        assert apns.is_probe_decision_title(dirty) is True
    for real in ("煤炉这张卡继续交易还是取消？", "在虹夏的屏幕登录 Flow", "早稻田学费扣款失败", ""):
        assert apns.is_probe_decision_title(real) is False


@_needs_pg
@pytest.mark.asyncio
async def test_apns_noise_reduction_quiet_hours_decision_dedupe_and_chat_done_guards(pg_pool):
    """回归（2026-12-07 降噪全链路）：夜间降级 passive、探针卡拦截、建卡双杀消重、跨线程连发静音与 chat-done 严格门控。"""
    sealer = _sealer()
    day_t = datetime(2026, 12, 7, 14, 0, tzinfo=JST)
    night_t = datetime(2026, 12, 7, 3, 10, tzinfo=JST)

    async with pg_pool.acquire() as conn:
        await apns.register_endpoint(
            conn, sealer, installation_id="iphone-quiet", token="d" * 64, token_kind="device", environment="sandbox",
        )
        # 1) 探针脏卡片直接跳过，不入队
        assert await apns.notify_decision_card(conn, 9001, kind="叩问", title="noop-check", why="noop-check", action_type="inquire") == 0
        assert await apns.notify_decision_card(conn, 9002, kind="叩问", title="probe", why="probe", action_type="inquire") == 0

        # 2) 白天推一张真实卡片 -> 45 秒内紧随的 her:* 建卡口播自动跳过（消除双杀），3 分钟后的正常生活消息放行
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="butler-open:9010", template_key="decision",
            title="等你拍板", body="煤炉订单处理", thread_id="hakoniwa-decide", now_dt=day_t,
        ) == 1
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="her:9011", template_key="her_message",
            title="小夏", body="我把煤炉那张卡放进等你定了", thread_id="chat-1", now_dt=day_t + timedelta(seconds=45),
        ) == 0
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="her:9012", template_key="her_message",
            title="小夏", body="学校刚回了封新邮件", thread_id="chat-2", now_dt=day_t + timedelta(minutes=3),
        ) == 1
        # 跨线程 5 分钟内再发一条 her_message 自动降级 passive
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="her:9013", template_key="her_message",
            title="小夏", body="顺手补一句", thread_id="chat-3", now_dt=day_t + timedelta(minutes=6),
        ) == 1

        # 3) 夜间（03:10 JST）：即使是 t3_waiting / decision 也自动降级 passive（无 sound）；test 模板保留 active
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="t3:night:1", template_key="t3_waiting",
            title="工坊待拍板", body="深夜等待确认", now_dt=night_t,
        ) == 1
        assert await apns.enqueue_for_active_endpoints(
            conn, push_type="alert", dedupe_key="push-test:night:1", template_key="test",
            title="箱庭", body="手动联通测试", now_dt=night_t,
        ) == 1

        rows = {
            ":".join(r["dedupe_key"].split(":")[:2]): json.loads(r["payload_json"])
            for r in await conn.fetch("SELECT dedupe_key, payload_json FROM push_deliveries")
        }
        assert "her:9011" not in rows
        assert rows["her:9012"]["aps"]["interruption-level"] == "active"
        assert rows["her:9013"]["aps"]["interruption-level"] == "passive"
        assert "sound" not in rows["her:9013"]["aps"]
        assert rows["t3:night"]["aps"]["interruption-level"] == "passive"
        assert "sound" not in rows["t3:night"]["aps"]
        assert rows["push-test:night"]["aps"]["interruption-level"] == "active"

        # 4) 在线判定补充检查 nijika_inbox 最近 owner 聊天记录（即便 space_presence 已过期）
        await conn.execute(
            "INSERT INTO space_presence (id, posture, updated_at) VALUES (1, 'talk', $1) "
            "ON CONFLICT (id) DO UPDATE SET posture = EXCLUDED.posture, updated_at = EXCLUDED.updated_at",
            day_t - timedelta(minutes=20),
        )
        t_old = await conn.fetchval(
            "INSERT INTO nijika_inbox (sender, priority, content, task_kind, bridge_status, created_at) "
            "VALUES ('owner', 'normal', '', 'user_chat', 'claimed', $1) RETURNING id",
            day_t - timedelta(minutes=5),
        )
        t_recent = await conn.fetchval(
            "INSERT INTO nijika_inbox (sender, priority, content, task_kind, bridge_status, created_at) "
            "VALUES ('owner', 'normal', '', 'user_chat', 'done', $1) RETURNING id",
            day_t - timedelta(minutes=1),
        )
        # 排除自身后仍看到 1 分钟前有 owner 发信 -> 判在线
        assert await apns.is_user_active_in_space(conn, within_seconds=180, exclude_inbox_id=t_old, now_dt=day_t) is True
        # 排除最近那条后，只剩 5 分钟前的旧消息 -> 判离开
        assert await apns.is_user_active_in_space(conn, within_seconds=180, exclude_inbox_id=t_recent, now_dt=day_t) is False

    # 5) notify_nijika_complete：非 owner 代理（key:grokbot）与不足 3 分钟的常规对话均不发 chat-done
    now_utc = datetime.now(timezone.utc)
    async with pg_pool.acquire() as conn:
        await conn.execute("DELETE FROM push_deliveries")
        await conn.execute("DELETE FROM nijika_inbox")
        await conn.execute("UPDATE space_presence SET updated_at = $1 WHERE id = 1", now_utc - timedelta(minutes=30))
        bot_tid = await conn.fetchval(
            "INSERT INTO nijika_inbox (sender, priority, content, task_kind, bridge_status, created_at) "
            "VALUES ('key:grokbot', 'normal', '', 'user_chat', 'claimed', $1) RETURNING id",
            now_utc - timedelta(minutes=6),
        )
        short_tid = await conn.fetchval(
            "INSERT INTO nijika_inbox (sender, priority, content, task_kind, bridge_status, created_at) "
            "VALUES ('owner', 'normal', '', 'user_chat', 'claimed', $1) RETURNING id",
            now_utc - timedelta(seconds=60),
        )
        long_tid = await conn.fetchval(
            "INSERT INTO nijika_inbox (sender, priority, content, task_kind, bridge_status, created_at) "
            "VALUES ('owner', 'normal', '', 'user_chat', 'claimed', $1) RETURNING id",
            now_utc - timedelta(minutes=5),
        )
    await apns.notify_nijika_complete(
        pg_pool, task_id=bot_tid,
        inbox_row={"task_kind": "user_chat", "sender": "key:grokbot", "created_at": now_utc - timedelta(minutes=6)},
        raw_status="done", reply_text="代理回复", told=None, ctx_dict={}, resolved_run_id=None,
    )
    await apns.notify_nijika_complete(
        pg_pool, task_id=short_tid,
        inbox_row={"task_kind": "user_chat", "sender": "owner", "created_at": now_utc - timedelta(seconds=60)},
        raw_status="done", reply_text="一分钟回好了", told=None, ctx_dict={}, resolved_run_id=None,
    )
        # 5b) 若刚才有 owner 60s 内发过消息（short_tid），即便 long_tid 耗时 5 分钟也判定在线不弹
    await apns.notify_nijika_complete(
        pg_pool, task_id=long_tid,
        inbox_row={"task_kind": "user_chat", "sender": "owner", "created_at": now_utc - timedelta(minutes=5)},
        raw_status="done", reply_text="长任务整理好了但你正聊着", told=None, ctx_dict={}, resolved_run_id=None,
    )
    async with pg_pool.acquire() as conn:
        keys_while_active = [r["dedupe_key"] for r in await conn.fetch("SELECT dedupe_key FROM push_deliveries WHERE push_type = 'alert'")]
        await conn.execute("DELETE FROM nijika_inbox WHERE id = $1", short_tid)
    assert not any(k.startswith(f"chat-done:{long_tid}:") for k in keys_while_active)

    # 5c) 确认用户确实离开超过 3 分钟后，超长任务才发 chat-done
    await apns.notify_nijika_complete(
        pg_pool, task_id=long_tid,
        inbox_row={"task_kind": "user_chat", "sender": "owner", "created_at": now_utc - timedelta(minutes=5)},
        raw_status="done", reply_text="长任务整理好了", told=None, ctx_dict={}, resolved_run_id=None,
    )
    async with pg_pool.acquire() as conn:
        keys = [r["dedupe_key"] for r in await conn.fetch("SELECT dedupe_key FROM push_deliveries WHERE push_type = 'alert'")]
    assert not any(k.startswith(f"chat-done:{bot_tid}:") for k in keys)
    assert not any(k.startswith(f"chat-done:{short_tid}:") for k in keys)
    assert any(k.startswith(f"chat-done:{long_tid}:") for k in keys)


def test_t3_workshop_receipt_push_public_defaults():
    """回归（2026-12-07 降噪）：t3_workshop 普通进展/完成/卡住回执默认不发锁屏推送，仅 waiting 拍板放行。"""
    import inspect
    from hakoniwa import nijika_bridge, t3_chat_bridge, t3_workspace

    src_bridge = inspect.getsource(nijika_bridge.complete_task)
    assert 'str(inbox_row["sender"] or "") != "t3_workshop"' in src_bridge
    src_chat_bridge = inspect.getsource(t3_chat_bridge)
    assert '"push_public": must_deliver' in src_chat_bridge
    assert '"push_public": False' in src_chat_bridge
    src_ws = inspect.getsource(t3_workspace._wake_nijika_for_t3_watch)
    assert '"push_public": must_deliver' in src_ws


def test_t3_quick_reply_only_carries_the_visible_question_version():
    request = {"request_id": "a", "request_version": "d" * 64, "questions": [{"id": "q", "question": "字号？"}]}
    version = apns.t3_visible_request_version(request, "字号？", approval=False)
    assert version == request["request_version"]
    alert = apns.build_public_payload("alert", template_key="t3_waiting", body="字号？",
                                      action_meta={**request, "request_version": version})
    assert alert["request_version"] == version and "questions" not in alert
    assert not apns.t3_visible_request_version(request, "请核对", approval=False)
    assert not apns.t3_visible_request_version({**request, "questions": request["questions"] * 2}, "字号？", approval=False)
    assert not apns.t3_visible_request_version({**request, "request_version": ""}, "字号？", approval=False)
    for prompt in ["录音详情", "字" * 180]:
        assert not apns.t3_visible_request_version({**request, "prompt": prompt}, prompt, approval=True)
    assert apns.t3_visible_request_version({**request, "prompt": "继续吗？"}, "继续吗？", approval=True) == version
