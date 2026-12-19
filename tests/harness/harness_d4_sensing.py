"""D4 感知与触达维度确定性回归套件（ACT-404 / ACT-405）。

覆盖六大关键契约与红线：
1. <3.5h 睡眠残片防误报（手表夜间断电残片不触发失眠张力）
2. fresh/stale/partial/missing/unconfigured 五态枚举完整性
3. SSE : keepalive 注释帧心跳刷新（根治 nenrin_feed 假 503）
4. 2026-11-07 mail_since 隔离、ext_id 幂等防重与 voided 自动清除
5. Web Push urgent-only 门禁（锁屏只推紧急）与 404/410 订阅失效清理
6. iOS Hibi daylog 分段 Sealer 封存加密与幂等更新
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

import json
from datetime import date, datetime, timedelta, timezone

import httpx
from pydantic import SecretStr
import pytest

from fakes import FakeNenrin
from hakoniwa import db, daylog, domains, events, finance, gcal, notify, pulse
from hakoniwa.config import Settings
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer


def _sealer(settings: Settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


# =========================================================================
# 1. <3.5h 睡眠残片防误报
# =========================================================================

def test_sleep_complete_boundary_cutoff():
    """单日 < 3.5 小时判定为手表半夜断电的残片（partial），不算作完整夜晚。"""
    assert domains.sleep_complete(3.49, "小时") is False
    assert domains.sleep_complete(2.5, "小时") is False
    assert domains.sleep_complete(0.8, "小时") is False
    assert domains.sleep_complete(3.49, "h") is False
    assert domains.sleep_complete(3.5, "小时") is True
    assert domains.sleep_complete(3.5, "h") is True
    assert domains.sleep_complete(7.2, "小时") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_sleep_fragment_no_false_alarm(pool, clean, settings):
    """连续两天只录到 3.49h / 2.44h 残片，pulse 不应误报失眠张力，reach 盲区应正确提示。"""
    sealer = _sealer(settings)
    today = date(2026, 11, 11)
    async with pool.acquire() as c:
        # 写入 3.49h 和 2.44h 睡眠样本（在昨天和今天）
        await c.execute(
            """INSERT INTO health_samples(source, sample_id, kind, on_date, measured_at, value, unit, mode, created_by) VALUES
               ('apple_health', 's1', '睡眠', '2026-11-10', '2026-11-10 07:00:00+09', 3.49, '小时', 'total', 'apple_health'),
               ('apple_health', 's2', '睡眠', '2026-11-11', '2026-11-11 07:00:00+09', 2.44, '小时', 'total', 'apple_health')"""
        )
        await c.execute(
            """INSERT INTO health_metrics(on_date, kind, value, unit, source, created_by) VALUES
               ('2026-11-10', '睡眠', 3.49, '小时', 'apple_health', 'apple_health'),
               ('2026-11-11', '睡眠', 2.44, '小时', 'apple_health', 'apple_health')"""
        )

        dig = await domains.health_digest(c, today)
        slp = dig["sleep"]
        assert slp["valid_nights"] == 0
        assert slp["partial_nights"] == 2
        assert slp["avg_7d"] is None
        assert slp["state"] == "partial"

        n = NenrinClient(settings, transport=httpx.MockTransport(FakeNenrin().handler))
        try:
            p = await pulse.build(pool, n, sealer, today, sealed=True)
        finally:
            await n.aclose()
        # pulse sensing 结构中应反映 partial
        assert p["sensing"]["sleep"]["state"] == "partial"
        # 绝不产出因误判 3.0 小时均值而触发的假失眠高危张力
        insomnia_tensions = [t for t in p["tensions"] if "失眠" in t.get("title", "") or "睡眠" in t.get("title", "")]
        assert len(insomnia_tensions) == 0


# =========================================================================
# 2. fresh/stale/partial/missing/unconfigured 五态枚举
# =========================================================================

@pytest.mark.asyncio(loop_scope="session")
async def test_sensing_five_state_enum(pool, clean, settings):
    """感知域 5 种状态严格枚举与流转。"""
    today = date(2026, 11, 11)
    async with pool.acquire() as c:
        # A. 睡眠 5 态
        # 1. unconfigured: 从未导入过任何睡眠样本
        d0 = await domains.health_digest(c, today)
        assert d0["sleep"]["state"] == "unconfigured"

        # 2. missing: 配置了数据源（health_samples 存在），但无指标行（未汇总或无数据）
        await c.execute(
            """INSERT INTO health_samples(source, sample_id, kind, on_date, measured_at, value, unit, mode, created_by)
               VALUES ('apple_health', 's_cfg', '睡眠', '2026-10-01', '2026-10-01 07:00:00+09', 7.0, '小时', 'total', 'apple_health')"""
        )
        d1 = await domains.health_digest(c, today)
        assert d1["sleep"]["state"] == "missing"

        # 3. stale: 历史上有汇总数据，但距今 > 3 天
        await c.execute(
            """INSERT INTO health_metrics(on_date, kind, value, unit, source, created_by)
               VALUES ('2026-11-01', '睡眠', 7.5, '小时', 'apple_health', 'apple_health')"""
        )
        d_stale = await domains.health_digest(c, today)
        assert d_stale["sleep"]["state"] == "stale"

        # 4. partial: 近 7 天有，但全是 < 3.5h 残片
        await c.execute("DELETE FROM health_metrics")
        await c.execute(
            """INSERT INTO health_metrics(on_date, kind, value, unit, source, created_by)
               VALUES ('2026-11-10', '睡眠', 2.0, '小时', 'apple_health', 'apple_health')"""
        )
        d2 = await domains.health_digest(c, today)
        assert d2["sleep"]["state"] == "partial"

        # 5. fresh: 近 7 天有 >= 2 晚完整睡眠且最近一晚在 2 天内
        await c.execute(
            """INSERT INTO health_metrics(on_date, kind, value, unit, source, created_by) VALUES
               ('2026-11-09', '睡眠', 7.0, '小时', 'apple_health', 'apple_health'),
               ('2026-11-10', '睡眠', 8.0, '小时', 'apple_health', 'apple_health')
               ON CONFLICT (on_date, kind) WHERE source='apple_health'
               DO UPDATE SET value=EXCLUDED.value"""
        )
        d3 = await domains.health_digest(c, today)
        assert d3["sleep"]["state"] == "fresh"
        assert d3["sleep"]["valid_nights"] == 2
        assert d3["sleep"]["avg_7d"] == 7.5

        # B. 日历 3 态
        # 1. unconfigured: 没有授权 calendar.readonly 的有效账号
        assert await pulse._calendar_state(pool) == "unconfigured"

        # 2. fresh: 有账号且最后同步在 6 小时内
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, needs_reauth)
               VALUES ('cal@example.com', 'tok', $1, 'owner', false)""",
            gcal.SCOPE,
        )
        await c.execute(
            """INSERT INTO calendar_sync(account, calendar_id, summary, last_sync, events_seen)
               VALUES ('cal@example.com', 'primary', 'Cal', now(), 5)"""
        )
        assert await pulse._calendar_state(pool) == "fresh"

        # 3. stale: 最后同步 > 6 小时
        await c.execute("UPDATE calendar_sync SET last_sync = now() - interval '7 hours'")
        assert await pulse._calendar_state(pool) == "stale"


# =========================================================================
# 3. SSE : keepalive 注释帧心跳刷新
# =========================================================================

@pytest.mark.asyncio(loop_scope="session")
async def test_sse_keepalive_heartbeat_refresh(pool, clean, settings):
    """收到 SSE ': keepalive' 注释帧时，节流刷新 nenrin_feed 心跳。"""
    async with pool.acquire() as c:
        hb_before = await db.heartbeats(c)
        assert "nenrin_feed" not in hb_before

    # 构造模拟流：发送注释帧并配合时间推进触发节流刷新
    async def mock_lines():
        yield ": keepalive"
        yield ": ping"

    t = [0.0]

    def mock_clock():
        t[0] += 35.0
        return t[0]

    env = events.Env(pool=pool, sealer=_sealer(settings), settings=settings, nenrin=None)  # type: ignore[arg-type]
    await events.consume_nenrin_stream(env, mock_lines(), clock=mock_clock)

    async with pool.acquire() as c:
        hb_after = await db.heartbeats(c)
        assert "nenrin_feed" in hb_after
        assert hb_after["nenrin_feed"] > 0


# =========================================================================
# 4. mail_since 老账隔离与 ext_id 幂等防重
# =========================================================================

@pytest.mark.asyncio(loop_scope="session")
async def test_mail_since_isolation_and_idempotency(pool, clean, settings):
    """严格尊重 2026-11-07 用户决策：mail_since 之前老账不入流水；mail_since 之后幂等归集；voided_by 自动撤销。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        # A. 未配置 mail_since 时拒绝盲目灌入
        await c.execute("DELETE FROM settings WHERE key=$1", finance.MAIL_SINCE_KEY)
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('u@example.com', 't', 's', 'owner') ON CONFLICT DO NOTHING")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m_old', 'u@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
               VALUES ('m_old', 'u@example.com', 'OldVendor', '', 'one_time', 990, 'JPY', 'none', '2026-11-01', NULL, '')"""
        )
        res_unconfigured = await finance.sync_charges(c, sealer, "test")
        assert res_unconfigured["imported"] == 0
        assert "warning" in res_unconfigured
        assert await c.fetchval("SELECT count(*) FROM transactions") == 0

        # B. 配置 mail_since = 2026-11-07
        await c.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, '2026-11-07', 'owner')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            finance.MAIL_SINCE_KEY,
        )

        # 写入 3 笔扣费：
        # 1. 2026-11-06 (老账，应被隔离)
        # 2. 2026-11-07 (有效新增，应入库)
        # 3. 2026-11-08 (有效新增，应入库)
        # 4. 2026-11-09 (已被 voided_by 标记，应被过滤)
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m_1106', 'u@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m_1107', 'u@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m_1108', 'u@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m_void', 'u@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")

        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note) VALUES
               ('m_1106', 'u@example.com', 'Shop1106', '', 'one_time', 100, 'JPY', 'none', '2026-11-06', NULL, ''),
               ('m_1107', 'u@example.com', 'Shop1107', '', 'one_time', 200, 'JPY', 'none', '2026-11-07', NULL, ''),
               ('m_1108', 'u@example.com', 'Shop1108', '', 'one_time', 300, 'JPY', 'none', '2026-11-08', NULL, ''),
               ('m_void', 'u@example.com', 'ShopVoid', '', 'one_time', 400, 'JPY', 'none', '2026-11-09', NULL, '')"""
        )
        await c.execute("UPDATE charges SET voided_by='cancelled_ref' WHERE message_id='m_void'")

        sync1 = await finance.sync_charges(c, sealer, "test")
        assert sync1["imported"] == 2
        assert sync1["skipped"] == 0
        assert sync1["voided"] == 0

        merchants = [r["merchant"] for r in await c.fetch("SELECT merchant FROM transactions ORDER BY on_date")]
        assert merchants == ["Shop1107", "Shop1108"]

        # C. 幂等去重测试：再次运行，imported=0, skipped=2
        sync2 = await finance.sync_charges(c, sealer, "test")
        assert sync2["imported"] == 0
        assert sync2["skipped"] == 2
        assert sync2["voided"] == 0

        # D. 作废联动测试：将 11-08 设为作废
        await c.execute("UPDATE charges SET voided_by='refund_order_ref' WHERE message_id='m_1108'")
        sync3 = await finance.sync_charges(c, sealer, "test")
        assert sync3["voided"] == 1
        assert await c.fetchval("SELECT count(*) FROM transactions") == 1
        assert await c.fetchval("SELECT merchant FROM transactions") == "Shop1107"

        # 验证作废删除在 row_history 留存 op='delete' 审计快照
        m1108_id = await c.fetchval("SELECT id FROM charges WHERE message_id='m_1108'")
        hist = await c.fetchrow("SELECT tbl, op, actor, before FROM row_history WHERE tbl='transactions' AND before->>'ext_id'=$1", f"charge:{m1108_id}")
        assert hist is not None
        assert hist["op"] == "delete"
        assert hist["actor"] == "test"
        assert hist["before"]["merchant"] == "Shop1108"


# =========================================================================
# 5. Web Push urgent-only 门禁与失效订阅清理
# =========================================================================

@pytest.mark.asyncio(loop_scope="session")
async def test_web_push_urgent_only_and_cleanup(pool, clean, settings, monkeypatch):
    """门禁保证：仅 urgent 事件触发 Web Push，normal 与 quiet 绝不打扰手机锁屏；410 订阅自动清理。"""
    async with pool.acquire() as c:
        # 添加一个有效订阅
        sub_info = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/fake_token_1",
            "keys": {"p256dh": "fake_p256dh", "auth": "fake_auth"},
        }
        await notify.subscribe(c, sub_info, "iPhone 15", "test")
        assert await c.fetchval("SELECT count(*) FROM push_subscriptions") == 1

        pushed_messages: list[dict] = []

        def mock_webpush(subscription_info, data, vapid_private_key, vapid_claims, ttl, timeout):
            parsed = json.loads(data)
            pushed_messages.append(parsed)
            # 模拟 FCM 端点返回 410 Gone（设备已卸载或取消授权）
            if "fake_token_1" in subscription_info["endpoint"] and parsed.get("tag") == "expired_trigger":
                class MockResp:
                    status_code = 410
                from pywebpush import WebPushException
                raise WebPushException("Gone", response=MockResp())
            class OkResp:
                status_code = 201
            return OkResp()

        monkeypatch.setattr("pywebpush.webpush", mock_webpush)

        # 模拟生成 VAPID 密钥环境
        vapid_keys = notify.generate_vapid()
        app_settings = settings.model_copy(update={
            "vapid_private_key": SecretStr(vapid_keys["private"]),
            "vapid_public_key": vapid_keys["public"],
            "vapid_subject": "mailto:test@example.com",
        })

        # 1. normal 级别事件：绝不调用 push
        res_normal = await notify.notify(
            pool, app_settings, loop=None, key="norm_1", title="普通动态", body="日常信息", urgency="normal"
        )
        assert "push" not in res_normal
        assert len(pushed_messages) == 0

        # 2. quiet 级别事件：绝不调用 push
        res_quiet = await notify.notify(
            pool, app_settings, loop=None, key="quiet_1", title="静默事件", body="悄悄记录", urgency="quiet"
        )
        assert "push" not in res_quiet
        assert len(pushed_messages) == 0

        # 3. urgent 级别事件：允许触发 Web Push
        res_urgent = await notify.notify(
            pool, app_settings, loop=None, key="urg_1", title="紧急议程", body="30 分钟后开会", urgency="urgent"
        )
        assert "push" in res_urgent
        assert res_urgent["push"]["sent"] == 1
        assert len(pushed_messages) == 1
        assert pushed_messages[0]["title"] == "紧急议程"

        # 4. 410 失效清理
        res_expired = await notify.notify(
            pool, app_settings, loop=None, key="expired_trigger", title="失效设备触发", body="测试 410 清理", urgency="urgent"
        )
        assert res_expired["push"]["removed"] == 1
        # push_subscriptions 表中已被安全移除
        assert await c.fetchval("SELECT count(*) FROM push_subscriptions") == 0


# =========================================================================
# 6. iOS Hibi daylog 分段 Sealer 封存加密与幂等更新
# =========================================================================

@pytest.mark.asyncio(loop_scope="session")
async def test_daylog_sealed_idempotency_and_visibility(pool, clean, settings):
    """daylog 录音分段 100% 密文存储，断网重推幂等更新，解密可读。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        rec = {
            "id": "hibi-segment-1",
            "device": "AppleWatch",
            "started_at": "2026-11-11T16:00:00+09:00",
            "ended_at": "2026-11-11T16:05:00+09:00",
            "on_date": "2026-11-11",
            "lang": "zh-CN",
            "transcript": "今天完成了 D4 感知链路的全部工程实现与回归测试",
            "flagged": False,
        }

        # 1. 首次入库
        out1 = await daylog.ingest(c, sealer, {"recordings": [rec]}, "hibi")
        assert out1["recordings_inserted"] == 1
        assert out1["recordings_updated"] == 0

        # 2. 校验库中存储为密文
        raw_row = await c.fetchrow("SELECT transcript FROM day_recordings WHERE client_id='hibi-segment-1'")
        assert raw_row["transcript"].startswith("enc:v1:")
        assert "全部工程实现" not in raw_row["transcript"]

        # 3. 幂等更新：补全重点标记，同一 id 不生成新行
        rec_update = dict(rec)
        rec_update["flagged"] = True
        out2 = await daylog.ingest(c, sealer, {"recordings": [rec_update]}, "hibi")
        assert out2["recordings_inserted"] == 0
        assert out2["recordings_updated"] == 1
        assert await c.fetchval("SELECT count(*) FROM day_recordings") == 1

        # 4. 解密验证
        day_data = await daylog.day(c, sealer, date(2026, 11, 11))
        assert len(day_data["recordings"]) == 1
        assert day_data["recordings"][0]["transcript"] == "今天完成了 D4 感知链路的全部工程实现与回归测试"
        assert day_data["recordings"][0]["flagged"] is True

        # 5. 可见性指标
        cov = await daylog.coverage(c)
        assert cov["connected"] is True
        assert cov["recordings_total"] == 1
        assert cov["recordings_7d"] == 1


def test_setup_apply_refuses_random_key_without_seal_key(monkeypatch):
    """ACT-405: setup 脚本在 --apply 模式下缺少 seal_key 时严禁回退随机密钥以防永久丢失数据。"""
    import scripts.p23_sense_setup as p23_setup
    from hakoniwa.config import Settings

    s = Settings(database_url=SecretStr("postgresql://dummy"), seal_key=SecretStr(""))
    monkeypatch.setattr(p23_setup.config, "get_settings", lambda: s)
    with pytest.raises(RuntimeError, match="严禁回退随机密钥"):
        import asyncio
        asyncio.run(p23_setup.run(apply=True, dsn="postgresql://dummy", seal_key=""))
