"""Phase 3 回归测试：主动打扰策略单一真源、权限隔离、多端版本冲突、投递闸门、APNs 重试持久静音与 ASR 超时失败语义。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from hakoniwa import (
    apns,
    event_coalescer,
    growth,
    http_core,
    nijika_bridge,
    notify,
    plain_chat,
    proactivity_policy,
    viewer,
)
from hakoniwa.auth import Principal, SCOPES
from hakoniwa.brain import schedule
from hakoniwa.seal import Sealer, new_key

TOKYO = ZoneInfo("Asia/Tokyo")


def test_policy_cross_midnight_and_same_day_windows():
    pol = proactivity_policy.default_policy()
    assert pol["quiet_start"] == "23:30" and pol["quiet_end"] == "07:30"

    # 跨午夜窗口：23:45 与次日 01:20 属于同一个窗口 night_window:2026-12-16
    t_late = datetime(2026, 12, 16, 23, 45, tzinfo=TOKYO)
    t_early = datetime(2026, 12, 17, 1, 20, tzinfo=TOKYO)
    t_day = datetime(2026, 12, 17, 10, 0, tzinfo=TOKYO)
    assert proactivity_policy.is_quiet_hours_for(t_late, pol) is True
    assert proactivity_policy.is_quiet_hours_for(t_early, pol) is True
    assert proactivity_policy.is_quiet_hours_for(t_day, pol) is False
    assert proactivity_policy.quiet_window_key(t_late, pol) == "night_window:2026-12-16"
    assert proactivity_policy.quiet_window_key(t_early, pol) == "night_window:2026-12-16"

    # 同日窗口：13:00–14:30
    nap_pol = {**pol, "quiet_start": "13:00", "quiet_end": "14:30"}
    assert proactivity_policy.is_quiet_hours_for(datetime(2026, 12, 17, 13, 30, tzinfo=TOKYO), nap_pol) is True
    assert proactivity_policy.is_quiet_hours_for(datetime(2026, 12, 17, 15, 0, tzinfo=TOKYO), nap_pol) is False

    # 关闭静默时段
    off_pol = {**pol, "quiet_hours_enabled": False}
    assert proactivity_policy.is_quiet_hours_for(t_late, off_pol) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_policy_api_blocks_viewer_and_handles_version_conflict(pool, clean, settings, monkeypatch):
    """A5 P0: 只读旁观不可读也不可写策略；P1: 多端 expected_version 冲突返回 409 并带最新快照。"""
    from hakoniwa.server import build_app

    app = build_app(settings.model_copy(update={"background_loops": False, "dev_owner": True}))
    async with app.router.lifespan_context(app):
        async with pool.acquire() as conn:
            token = await viewer.create(conn, name="guest-view", days=1)

        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            # 1) viewer cookie: GET 和 PUT 都必须 403
            r_vget = await ac.get("/api/proactivity/policy", cookies={viewer.COOKIE: token})
            assert r_vget.status_code == 403
            r_vput = await ac.put(
                "/api/proactivity/policy",
                cookies={viewer.COOKIE: token},
                json={"hourly_batch_cap": 2},
            )
            assert r_vput.status_code == 403

            # 2) owner GET -> 默认 v1（清空 client cookies 后用本机 dev_owner 身份）
            ac.cookies.clear()
            r_get = await ac.get("/api/proactivity/policy")
            assert r_get.status_code == 200
            p1 = r_get.json()["policy"]
            assert p1["version"] == 1
            assert p1["quiet_start"] == "23:30" and p1["quiet_end"] == "07:30"

            # 3) owner PUT -> 升级到 v2
            r_put = await ac.put(
                "/api/proactivity/policy",
                json={"expected_version": 1, "dnd_minutes": 60, "hourly_batch_cap": 3},
            )
            assert r_put.status_code == 200
            p2 = r_put.json()["policy"]
            assert p2["version"] == 2
            assert p2["dnd_active"] is True
            assert p2["hourly_batch_cap"] == 3

            # 4) 另一设备拿旧版本号 expected_version=1 提交 -> 409 冲突并返回最新 v2
            r_conf = await ac.put(
                "/api/proactivity/policy",
                json={"expected_version": 1, "hourly_batch_cap": 6},
            )
            assert r_conf.status_code == 409
            body = r_conf.json()
            assert body["error"] == "version_conflict"
            assert body["policy"]["version"] == 2
            assert body["policy"]["hourly_batch_cap"] == 3

            # 5) 非法参数校验（相同起止时间 / 越界上限 / 缺少 expected_version / 未知字段 / 布尔 dnd_minutes）-> 400
            r_bad = await ac.put(
                "/api/proactivity/policy",
                json={"expected_version": 2, "quiet_start": "22:00", "quiet_end": "22:00"},
            )
            assert r_bad.status_code == 400
            r_bad_cap = await ac.put(
                "/api/proactivity/policy",
                json={"expected_version": 2, "hourly_batch_cap": 99},
            )
            assert r_bad_cap.status_code == 400
            r_no_ver = await ac.put(
                "/api/proactivity/policy",
                json={"hourly_batch_cap": 5},
            )
            assert r_no_ver.status_code == 400
            r_unk = await ac.put(
                "/api/proactivity/policy",
                json={"expected_version": 2, "unknown_key": 1},
            )
            assert r_unk.status_code == 400
            r_bool_dnd = await ac.put(
                "/api/proactivity/policy",
                json={"expected_version": 2, "dnd_minutes": False},
            )
            assert r_bool_dnd.status_code == 400

            # 6) P0-6: viewer 读线程带 read_only=True；bubble 显式 thread_id 严格拒绝不存在/已归档/Agent 线程
            async with pool.acquire() as conn:
                arch_tid = await conn.fetchval(
                    "INSERT INTO chat_threads(archived, created_by) VALUES (true, 'owner') RETURNING id"
                )
                agent_tid = await conn.fetchval(
                    "INSERT INTO chat_threads(archived, created_by) VALUES (false, 'agent:grokbot') RETURNING id"
                )
                ok_tid = await conn.fetchval(
                    "INSERT INTO chat_threads(archived, created_by) VALUES (false, 'owner') RETURNING id"
                )
            r_vth = await ac.get(f"/api/chat/threads/{ok_tid}?before_id=1", cookies={viewer.COOKIE: token})
            assert r_vth.status_code == 200 and r_vth.json().get("read_only") is True
            ac.cookies.clear()
            r_missing = await ac.post("/api/chat/bubble", json={"text": "hi", "thread_id": 999999})
            assert r_missing.status_code == 404
            r_arch = await ac.post("/api/chat/bubble", json={"text": "hi", "thread_id": int(arch_tid)})
            assert r_arch.status_code == 409
            r_agent = await ac.post("/api/chat/bubble", json={"text": "hi", "thread_id": int(agent_tid)})
            assert r_agent.status_code == 409


@pytest.mark.asyncio(loop_scope="session")
async def test_growth_policy_respects_db_check_and_exempts_owner_and_urgent(pool, clean):
    """A1/A2 P0: held 严格落在 DB CHECK 允许值 ('quiet')，绝不回滚事务；绝不误杀本人委托与紧急项。"""
    sealer = Sealer(new_key())
    day_now = datetime(2026, 12, 17, 14, 0, tzinfo=TOKYO).astimezone(timezone.utc)

    # 关闭事件汇总、关闭自主回看、开启专注 DND
    await proactivity_policy.save_policy(
        pool,
        {"allow_event_batches": False, "allow_autonomous_followup": False, "dnd_minutes": 60},
        actor="owner",
        now=day_now,
    )

    async with pool.acquire() as conn:
        auto_cid = await conn.fetchval(
            "INSERT INTO concerns(key, origin, title) VALUES ('self:p3-auto', 'self', $1) RETURNING id",
            sealer.seal("自主观察事项"),
        )
        user_cid = await conn.fetchval(
            "INSERT INTO concerns(key, origin, title) VALUES ('user:p3-owner', 'user', $1) RETURNING id",
            sealer.seal("本人亲口托付的事项"),
        )

        # 1) 普通事件汇总 -> held='quiet'，且能直接落入 her_reach_log 不撞 CHECK 约束
        held_evt, cls_evt, srcs_evt, dk, sk, sh = await growth.prepare_proactive_delivery(
            conn,
            sealer,
            ctx={"items": [{"source": "gcal", "kind": "reminder"}]},
            sender="event_coalescer",
            job="",
            reply_text="提醒一下日程变动",
        )
        assert held_evt == "quiet" and cls_evt == "event"
        await growth.log_reach(
            conn, sealer, message_id=None, held=held_evt, tell_class=cls_evt, sources=srcs_evt,
            text="提醒一下日程变动", delivery_key=dk, subject_key=sk, state_hash=sh,
        )

        # 2) 自主 follow_up -> held='quiet'
        held_auto, cls_auto, srcs_auto, *_ = await growth.prepare_proactive_delivery(
            conn,
            sealer,
            ctx={"concern_id": int(auto_cid)},
            sender="schedule",
            job="follow_up",
            reply_text="我顺手回头看了一眼",
        )
        assert held_auto == "quiet" and cls_auto == "follow_up"

        # 3) 本人委托 follow_up (origin='user') -> 绝不拦截，仍归类 reply_back
        held_user, cls_user, *_ = await growth.prepare_proactive_delivery(
            conn,
            sealer,
            ctx={"concern_id": int(user_cid)},
            sender="schedule",
            job="follow_up",
            reply_text="你交代我盯的事有结果了",
        )
        assert held_user == "" and cls_user == "reply_back"

        # 4) P0-1: 真实生产者形状的紧急事件（仅 signal_kind='urgent_event'，无 ctx['urgency']）必须豁免
        held_urg, *_ = await growth.prepare_proactive_delivery(
            conn,
            sealer,
            ctx={"signal_kind": "urgent_event", "source": "mail", "kind": "urgent"},
            sender="event_coalescer",
            job="",
            reply_text="紧急：支付失败",
        )
        assert held_urg == ""

        # 5) P0-2: 本人委托的 t3_workshop 完成回执（即使仅带 goto）绝不被 DND 吞掉
        held_t3, *_ = await growth.prepare_proactive_delivery(
            conn,
            sealer,
            ctx={"watch_status": "done", "extra_parts": [{"type": "goto", "page": "workshop"}]},
            sender="t3_workshop",
            job="watch_done",
            reply_text="工坊任务跑完了",
        )
        assert held_t3 == ""

        # 6) P1-7: DND 拦截写入 her_reach_log.held='quiet'，但 proactivity_reach_decisions 精确记录 reason='dnd_active'
        await proactivity_policy.save_policy(
            pool,
            {"allow_event_batches": True, "dnd_minutes": 45},
            actor="owner",
            now=day_now,
        )
        orig_now = proactivity_policy.clock.now
        proactivity_policy.clock.now = lambda: day_now
        try:
            held_dnd, cls_d, srcs_d, dk_d, sk_d, sh_d = await growth.prepare_proactive_delivery(
                conn,
                sealer,
                ctx={"items": [{"source": "shop", "kind": "shipped"}]},
                sender="event_coalescer",
                job="",
                reply_text="普通包裹发货了",
            )
            assert held_dnd == "quiet" and cls_d == "event"
            await growth.log_reach(
                conn, sealer, message_id=None, held=held_dnd, tell_class=cls_d, sources=srcs_d,
                text="普通包裹发货了", delivery_key=dk_d, subject_key=sk_d, state_hash=sh_d,
            )
            metric_reason = await conn.fetchval(
                "SELECT reason FROM proactivity_reach_decisions ORDER BY id DESC LIMIT 1"
            )
            assert metric_reason == "dnd_active"
        finally:
            proactivity_policy.clock.now = orig_now


@pytest.mark.asyncio(loop_scope="session")
async def test_coalescer_dnd_category_pause_and_atomic_hourly_cap(pool, clean):
    """A3 + P1: DND 暂留队列、长期关类别不留洪峰、单次 flush 多分组严格遵守 hourly_batch_cap。"""
    sealer = Sealer(new_key())
    day_now = datetime(2026, 12, 17, 14, 0, tzinfo=TOKYO).astimezone(timezone.utc)

    async def _queue_ev(source: str, kind: str, dk: str):
        async with pool.acquire() as c:
            await c.execute(
                """INSERT INTO shield_events(source, kind, dedupe_key, tier, disposition, title_sealed, summary_sealed, payload_sealed, window_until, occurred_at)
                   VALUES ($1, $2, $3, 'normal', 'queued', $4, $5, $6, $7, $8)""",
                source, kind, dk,
                sealer.seal(f"title-{dk}"),
                sealer.seal(f"summary-{dk}"),
                sealer.seal("{}"),
                day_now - timedelta(minutes=1),
                day_now - timedelta(minutes=2),
            )

    # 1) 开启 DND -> 事件留在 queued，held='dnd'
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 30}, actor="owner", now=day_now)
    await _queue_ev("gcal", "reminder", "p3-dnd-1")
    res_dnd = await event_coalescer.flush_due(pool, sealer, now=day_now)
    assert res_dnd["flushed_count"] == 0 and res_dnd["held"] == "dnd"
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT disposition FROM shield_events WHERE dedupe_key='p3-dnd-1'") == "queued"

    # 2) 解除 DND + 设 hourly_batch_cap=1，同时放 1 条普通非邮件 + 1 条邮件（会被拆成 2 个分组）
    # 单次 flush 绝不能超额发出 2 批，必须严格 <= 1 批
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 0, "hourly_batch_cap": 1}, actor="owner", now=day_now)
    await _queue_ev("mail", "mail.reply", "p3-mail-1")
    res_cap = await event_coalescer.flush_due(pool, sealer, now=day_now)
    assert res_cap["ok"] is True
    assert len(res_cap.get("inbox_task_ids") or []) == 1

    # 3) 长期关闭 allow_event_batches -> 剩余到期普通事件直接标记 shielded，重新开启后不会洪峰补发
    await proactivity_policy.save_policy(pool, {"allow_event_batches": False, "hourly_batch_cap": 4}, actor="owner", now=day_now)
    res_off = await event_coalescer.flush_due(pool, sealer, now=day_now)
    assert res_off["flushed_count"] == 0 and res_off["held"] == "category_paused"
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM shield_events WHERE disposition='queued'") == 0
        assert await c.fetchval("SELECT count(*) FROM shield_events WHERE disposition='shielded' AND rule_key='policy:event_batches_off'") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_schedule_follow_up_policy_preserves_owner_concerns(pool, clean, settings, monkeypatch):
    """A3: 自主回看关闭或 DND 期间，本人委托 concern (origin='user') 照常触发，自主 concern 受策略约束。"""
    sealer = Sealer(new_key())
    day_now = datetime(2026, 12, 17, 15, 0, tzinfo=TOKYO).astimezone(timezone.utc)
    brain = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, now_fn=lambda: day_now, live_runs={})

    monkeypatch.setattr(schedule, "_epoch_active", AsyncMock(return_value=True))
    monkeypatch.setattr(nijika_bridge, "bridge_is_online", AsyncMock(return_value=True))

    async with pool.acquire() as c:
        auto_id = await c.fetchval(
            "INSERT INTO concerns(key, origin, title, next_look) VALUES ('self:p3-s1', 'self', $1, $2) RETURNING id",
            sealer.seal("自主挂念"), day_now - timedelta(minutes=5),
        )
        owner_id = await c.fetchval(
            "INSERT INTO concerns(key, origin, title, next_look) VALUES ('user:p3-u1', 'user', $1, $2) RETURNING id",
            sealer.seal("本人托付"), day_now - timedelta(minutes=5),
        )

    # DND 期间：自主挂念保留 next_look 等待解除，本人委托照常出队
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 60, "allow_autonomous_followup": True}, actor="owner", now=day_now)
    ran = await schedule.follow_ups(brain, day_now)
    assert [cid for cid, _ in ran] == [int(owner_id)]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT next_look IS NOT NULL FROM concerns WHERE id=$1", auto_id) is True

    # 长期关闭自主回看：清除到期自主挂念 next_look，防止日后重开集中轰炸
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 0, "allow_autonomous_followup": False}, actor="owner", now=day_now)
    ran2 = await schedule.follow_ups(brain, day_now)
    assert ran2 == []
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT next_look IS NULL FROM concerns WHERE id=$1", auto_id) is True


@pytest.mark.asyncio(loop_scope="session")
async def test_apns_retry_persists_passive_downgrade_after_dnd_and_notify_respects_dnd(pool, clean, settings, monkeypatch):
    """P1 APNs 重试不复活响铃 + A4 Web Push 遵守 DND / 静默时段。"""
    seal = Sealer(new_key())
    day_now = datetime(2026, 12, 17, 14, 0, tzinfo=TOKYO).astimezone(timezone.utc)

    # 先正常入队一条 active alert（此时尚未开启 DND）
    async with pool.acquire() as c:
        await apns.register_endpoint(c, seal, installation_id="p3-dev", token="e" * 64, token_kind="device", environment="sandbox")
        assert await apns.enqueue_for_active_endpoints(
            c, push_type="alert", dedupe_key="p3-retry-dnd", template_key="her_message",
            collapse_id="decide-2",
            thread_id="chat-99", url="hakoniwa://chat?thread=99", body="测试重试静音持久化", now_dt=day_now,
        ) == 1

    # 开启 DND 后出箱遭遇 503 重试：本次降级为 passive 且写回 payload_json，同时完整保留 _apns_collapse_id
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 30}, actor="owner", now=day_now)
    attempts: list[dict] = []
    seen_collapse: list[str] = []

    def capture(request):
        seen_collapse.append(request.headers.get("apns-collapse-id", ""))
        attempts.append(json.loads(request.content))
        return httpx.Response(503 if len(attempts) == 1 else 200)

    r1 = await apns.process_outbox(pool, seal, settings, now_dt=day_now, transport=httpx.MockTransport(capture))
    assert r1["retry"] == 1
    assert attempts[0]["aps"]["interruption-level"] == "passive" and "sound" not in attempts[0]["aps"]
    assert seen_collapse[0] == "decide-2"
    async with pool.acquire() as c:
        stored_raw = await c.fetchval("SELECT payload_json FROM push_deliveries WHERE dedupe_key LIKE 'p3-retry-dnd%'")
        stored_obj = json.loads(stored_raw) if isinstance(stored_raw, str) else dict(stored_raw)
        assert stored_obj.get("_apns_collapse_id") == "decide-2"

    # 解除 DND 后重试：绝不能恢复响铃，且折叠键必须完好保留！
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 0}, actor="owner", now=day_now + timedelta(seconds=5))
    r2 = await apns.process_outbox(pool, seal, settings, now_dt=day_now + timedelta(minutes=2), transport=httpx.MockTransport(capture))
    assert r2["sent"] == 1 and len(attempts) == 2
    assert attempts[1]["aps"]["interruption-level"] == "passive" and "sound" not in attempts[1]["aps"]
    assert seen_collapse[1] == "decide-2"

    # A4: Web Push 在 DND 期间抑制非测试推送；测试推送放行；静默时段下带 silent=True
    sent_wp: list[dict] = []
    monkeypatch.setattr(notify, "_send", lambda _s, _sub, body: (sent_wp.append(json.loads(body)), 201)[1])
    eff_s = settings.model_copy(update={"vapid_public_key": "pub", "vapid_private_key": SecretStr("priv"), "vapid_subject": "https://hakoniwa.test"})
    async with pool.acquire() as c:
        await notify.subscribe(c, {"endpoint": "https://push.test/p3", "keys": {"p256dh": "k", "auth": "a"}}, "mac", "owner")

    await proactivity_policy.save_policy(pool, {"dnd_minutes": 30}, actor="owner")
    r_dnd_wp = await notify.push(pool, eff_s, template="her_message", dedupe_key="p3-wp-dnd")
    assert r_dnd_wp.get("suppressed") == "dnd" and r_dnd_wp["sent"] == 0
    r_test_wp = await notify.push(pool, eff_s, template="test")
    assert r_test_wp["sent"] == 1

    # 解除 DND，设为全天覆盖当前时刻的静默窗口（例如 00:00-23:59 -> 若恰巧 23:59 则改用 mock clock）
    night_t = datetime(2026, 12, 17, 23, 45, tzinfo=TOKYO).astimezone(timezone.utc)
    monkeypatch.setattr(proactivity_policy.clock, "now", lambda: night_t)
    await proactivity_policy.save_policy(pool, {"dnd_minutes": 0, "quiet_hours_enabled": True, "quiet_start": "23:30", "quiet_end": "07:30"}, actor="owner", now=night_t)
    r_quiet_wp = await notify.push(pool, eff_s, template="her_message", dedupe_key="p3-wp-quiet")
    assert r_quiet_wp["sent"] == 1
    assert sent_wp[-1].get("silent") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_asr_polling_exhaustion_returns_timeout_error(monkeypatch):
    """P1: ASR 202 排队轮询耗尽后必须返回明确超时错误，绝不返回空文本成功。"""
    monkeypatch.setattr(
        http_core.state,
        "settings",
        SimpleNamespace(asr_url="http://asr.local", asr_key=SecretStr("k")),
    )

    class _FakeResp:
        status_code = 202
        text = '{"status":"queued","id":"job-1"}'

        def json(self):
            return {"status": "queued", "id": "job-1"}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(plain_chat.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(plain_chat.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(plain_chat.voice, "_poll_moss", AsyncMock(return_value=("processing", None)))

    text, err = await plain_chat._transcribe_audio_bytes(b"fake-audio", "test.webm")
    assert text == ""
    assert err and "超时" in err
