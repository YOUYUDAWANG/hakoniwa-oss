"""Step 6.3：主动性数据驱动度量闭环（按来源统计真实接话率 + 候选拦截理由可观测性）验收测试。

覆盖清单：
1. 多来源发送/拦截记录、幂等去重与 SAVEPOINT 容错（写失败绝不污染外层事务）；
2. 真实 2h / 12h 同线程用户接话率、精确中位回复延迟及历史 her_reach_log 融合去重；
3. 低接话率来源识别（发送 ≥ 5 条且 12h 接话率 < 10% 标为 low_engagement_candidate）；
4. event_coalescer 纯运维 ops_split 拦截与 dedupe 拦截、growth.log_reach 无侵入埋点（不进入对话且被统计）；
5. CLI (`hakoniwa proactivity-report`) 与 HTTP (`GET /api/proactivity/metrics`) owner_only 权限守门与参数校验。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import cli, event_coalescer, growth, interrupt_bandit, nijika_bridge, proactivity_metrics as pm, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


async def _mk_thread(conn, sealer: Sealer, title: str = "主对话") -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO chat_threads(title) VALUES ($1) RETURNING id",
            sealer.seal(title),
        )
    )


async def _mk_msg(
    conn,
    sealer: Sealer,
    *,
    thread_id: int,
    role: str,
    speaker: str,
    created_at: datetime,
    text: str = "hello",
) -> int:
    parts = sealer.seal(json.dumps([{"type": "text", "text": text}], ensure_ascii=False))
    return int(
        await conn.fetchval(
            """INSERT INTO chat_messages(thread_id, role, speaker, parts, status, created_at)
               VALUES ($1, $2, $3, $4, 'done', $5) RETURNING id""",
            thread_id,
            role,
            speaker,
            parts,
            created_at,
        )
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_proactivity_metrics_real_reply_rates_median_delay_and_low_engagement(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    async with pool.acquire() as conn:
        t_main = await _mk_thread(conn, sealer, "主线程")
        t_other = await _mk_thread(conn, sealer, "另一线程")

        # 1) 来源 calendar：发出 3 条（1 条 30m 回复 -> 2h+12h；1 条 5h 回复 -> 仅 12h；1 条 15h 后回复 -> 均不计）
        #    另外再记 2 条拦截（quiet_hours / dedupe）
        m_cal_1 = await _mk_msg(conn, sealer, thread_id=t_main, role="assistant", speaker="nijika", created_at=now - timedelta(days=3))
        await _mk_msg(conn, sealer, thread_id=t_main, role="user", speaker="user", created_at=now - timedelta(days=3) + timedelta(minutes=30))

        m_cal_2 = await _mk_msg(conn, sealer, thread_id=t_main, role="assistant", speaker="nijika", created_at=now - timedelta(hours=36))
        await _mk_msg(conn, sealer, thread_id=t_main, role="user", speaker="user", created_at=now - timedelta(hours=31))

        m_cal_3 = await _mk_msg(conn, sealer, thread_id=t_main, role="assistant", speaker="nijika", created_at=now - timedelta(hours=20))
        # 不同线程里的用户发言绝不误计入 m_cal_3 的回复
        await _mk_msg(conn, sealer, thread_id=t_other, role="user", speaker="user", created_at=now - timedelta(hours=19, minutes=30))
        await _mk_msg(conn, sealer, thread_id=t_main, role="user", speaker="user", created_at=now - timedelta(hours=5))  # 15h 后，超出 12h 窗

        assert await pm.record_reach_decision(conn, source="calendar", decision="sent", message_id=m_cal_1, created_at=now - timedelta(days=3))
        # 相同 message_id 重复记录严格幂等，不双计
        assert await pm.record_reach_decision(conn, source="calendar", decision="sent", message_id=m_cal_1, created_at=now - timedelta(days=3))
        assert await pm.record_reach_decision(conn, source="calendar", decision="sent", message_id=m_cal_2, created_at=now - timedelta(hours=36))
        # m_cal_3 仅写在历史 her_reach_log 中，测试兼容融合且不丢样本
        await conn.execute(
            """INSERT INTO her_reach_log(message_id, held, tell_class, sources, created_at)
               VALUES ($1, '', 'event', '["calendar"]'::jsonb, $2)""",
            m_cal_3,
            now - timedelta(hours=20),
        )
        assert await pm.record_reach_decision(conn, source="calendar", decision="suppressed", reason="quiet_hours", topic_key="night", created_at=now - timedelta(hours=10))
        assert await pm.record_reach_decision(conn, source="calendar", decision="suppressed", reason="dedupe", topic_key="dup1", created_at=now - timedelta(hours=9))

        # 2) 来源 promo_feed：发出 6 条均无人回复（>=5 且 12h 接话率 0% < 10% -> low_engagement_candidate）
        for idx in range(6):
            ts_sent = now - timedelta(days=3, hours=-idx * 3)
            mid = await _mk_msg(conn, sealer, thread_id=t_other, role="assistant", speaker="nijika", created_at=ts_sent)
            await pm.record_reach_decision(conn, source="promo_feed", decision="sent", message_id=mid, created_at=ts_sent)

        # 3) 来源 small_src：发出 4 条均无人回复（<5 条，不应触发 low_engagement_candidate 误报）
        for idx in range(4):
            ts_sent = now - timedelta(days=4, hours=-idx * 2)
            mid = await _mk_msg(conn, sealer, thread_id=t_other, role="assistant", speaker="nijika", created_at=ts_sent)
            await pm.record_reach_decision(conn, source="small_src", decision="sent", message_id=mid, created_at=ts_sent)

        # 4) 验证事务内坏写入被 SAVEPOINT 隔离，不破坏外层事务
        async with conn.transaction():
            assert await pm.record_reach_decision(conn, source="bad", decision="invalid_kind") is False
            assert await pm.record_reach_decision(conn, source="bad", decision="sent", message_id=999999999) is False
            assert await conn.fetchval("SELECT 1") == 1

        report = await pm.build_proactivity_report(conn, days=14, now=now)

    assert report["ok"] is True and report["days"] == 14
    by_src = {item["source"]: item for item in report["sources"]}

    cal = by_src["calendar"]
    assert cal["candidates"] == 5 and cal["sent"] == 3 and cal["suppressed"] == 2
    assert cal["sent_tracked"] == 3 and cal["replied_2h"] == 1 and cal["replied_12h"] == 2
    assert cal["reply_rate_2h"] == round(1 / 3, 4)
    assert cal["reply_rate_12h"] == round(2 / 3, 4)
    # 两条有效回复延迟为 1800s (30m) 和 18000s (5h)，中位数 = 9900.0s (165.0m)
    assert cal["median_reply_seconds"] == 9900.0
    assert cal["median_reply_minutes"] == 165.0
    assert cal["suppressed_by_reason"] == {"dedupe": 1, "quiet_hours": 1}
    assert cal["flags"] == []

    promo = by_src["promo_feed"]
    assert promo["sent"] == 6 and promo["sent_tracked"] == 6 and promo["replied_12h"] == 0
    assert promo["reply_rate_12h"] == 0.0
    assert promo["flags"] == ["low_engagement_candidate"]

    small = by_src["small_src"]
    assert small["sent"] == 4 and small["flags"] == []

    assert len(report["alerts"]) == 1
    assert report["alerts"][0]["code"] == "low_engagement_candidate"
    assert report["alerts"][0]["source"] == "promo_feed"

    # 文本摘要渲染无异常且含关键信息
    txt = pm.format_proactivity_report_text(report)
    assert "calendar" in txt and "low_engagement_candidate" in txt and "promo_feed" in txt


@pytest.mark.asyncio(loop_scope="session")
async def test_event_coalescer_ops_split_and_dedupe_and_growth_reach_hook(pool, clean, settings):
    """验证 Wave 2 纯运维分流拦截（ops_split）、去重拦截（dedupe）与 growth.log_reach 埋点无侵入生效且不进主对话。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as conn:
        # 1) 纯运维事件进入 coalescer：被 Wave 2 逻辑分流为 ops_silent（tell=False, persist_history=False），同时被观测记为 ops_split
        r1 = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="watch",
            kind="heartbeat",
            title="cron watchdog ping",
            summary="routine health ok",
            dedupe_key="ops-ping-1",
            now=now - timedelta(minutes=20),
        )
        assert r1["ok"] is True and r1["disposition"] == "queued"

        # 同一 dedupe_key 再次进入 -> dedupe 拦截并记入观测
        r_dup = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="watch",
            kind="heartbeat",
            title="cron watchdog ping",
            summary="routine health ok",
            dedupe_key="ops-ping-1",
            now=now - timedelta(minutes=19),
        )
        assert r_dup["deduplicated"] is True

        flushed = await event_coalescer.flush_coalesced_queue(conn, sealer, now=now, force=True)
        assert flushed["ok"] is True and flushed["flushed_count"] == 1
        # 确认未写入任何主对话消息，且入队信箱任务严格标记 tell=False / signal_kind=ops_silent
        assert await conn.fetchval("SELECT count(*) FROM chat_messages") == 0
        inbox_row = await conn.fetchrow("SELECT payload FROM nijika_inbox WHERE id = $1", flushed["inbox_task_id"])
        ctx = (inbox_row["payload"] or {}).get("context") or {}
        assert ctx.get("signal_kind") == "ops_silent" and ctx.get("tell") is False

        # 2) growth.log_reach 同步记录放行与 ops 拦截
        tid = await _mk_thread(conn, sealer, "主对话")
        mid = await _mk_msg(conn, sealer, thread_id=tid, role="assistant", speaker="nijika", created_at=now - timedelta(minutes=10))
        await growth.log_reach(
            conn,
            sealer,
            message_id=mid,
            held="",
            tell_class="event",
            sources=["calendar"],
            text="提醒：下午有会",
            delivery_key="dk-cal-1",
        )
        await growth.log_reach(
            conn,
            sealer,
            message_id=None,
            held="ops",
            tell_class="ops",
            sources=["watch"],
            text="巡检无异常",
        )

        report = await pm.build_proactivity_report(conn, days=7, now=datetime.now(timezone.utc) + timedelta(minutes=1))

    by_src = {item["source"]: item for item in report["sources"]}
    assert "watch" in by_src
    assert by_src["watch"]["sent"] == 0
    assert by_src["watch"]["suppressed_by_reason"].get("ops_split", 0) >= 2
    assert by_src["watch"]["suppressed_by_reason"].get("dedupe", 0) >= 1
    assert by_src["calendar"]["sent"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_proactivity_metrics_http_owner_only_and_cli_command(pool, clean, settings, monkeypatch, capsys):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        key_read = await create_key(conn, "metrics-reader", ["read", "sealed", "nijika"])
        await pm.record_reach_decision(conn, source="watch", decision="suppressed", reason="ops_split", topic_key="t1")

    s_dev = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s_dev)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8890") as client:
            # 1) 非本人 API key 即使拥有 read+sealed+nijika 也必须被 owner_only 拦截（403）
            r_key = await client.get("/api/proactivity/metrics?days=14", headers={"Authorization": f"Bearer {key_read}"})
            assert r_key.status_code == 403

            # 2) 本人访问（127.0.0.1 + dev_owner=True）返回 200 及完整度量报表
            r_owner = await client.get("/api/proactivity/metrics?days=14")
            assert r_owner.status_code == 200
            data = r_owner.json()
            assert data["ok"] is True and data["days"] == 14
            assert data["totals"]["suppressed"] == 1
            assert data["totals"]["suppressed_by_reason"]["ops_split"] == 1

            # 3) 非法 days 返回 400
            r_bad = await client.get("/api/proactivity/metrics?days=0")
            assert r_bad.status_code == 400
            r_nan = await client.get("/api/proactivity/metrics?days=abc")
            assert r_nan.status_code == 400

    # 4) 未启用 dev_owner 时匿名访问被拒（401）
    s_strict = settings.model_copy(update={"dev_owner": False})
    app_strict = server.build_app(s_strict)
    async with app_strict.router.lifespan_context(app_strict):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_strict), base_url="http://127.0.0.1:8890") as client:
            r_anon = await client.get("/api/proactivity/metrics")
            assert r_anon.status_code == 401

    # 5) CLI `proactivity-report --days 14 --json` 与文本输出
    async def _fake_conn():
        class _OneConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, item):
                return getattr(self._inner, item)

            async def close(self):
                await pool.release(self._inner)

        return _OneConn(await pool.acquire())

    monkeypatch.setattr(cli, "_conn", _fake_conn)
    await cli.proactivity_report_cmd(argparse.Namespace(days=14, json=True))
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["ok"] is True and out_json["totals"]["suppressed"] == 1

    await cli.proactivity_report_cmd(argparse.Namespace(days=14, json=False))
    out_txt = capsys.readouterr().out
    assert "主动性度量报表（近 14 天）" in out_txt and "ops_split" in out_txt


@pytest.mark.asyncio(loop_scope="session")
async def test_event_coalescer_quiet_hours_budget_and_bandit_defer_poll_dedupe(pool, clean, settings, monkeypatch):
    """Wave 42 回归：夜间 quiet_hours / 小时配额 budget / 专注顺延 bandit_defer 轮询防抖，不刷屏且不改原有业务判定。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    tokyo = ZoneInfo("Asia/Tokyo")

    # 1) quiet_hours：无待投递候选时，多次夜间轮询仍返回 held='night' 但记 0 条观测
    night_day1_0100 = datetime(2026, 12, 17, 1, 0, tzinfo=tokyo).astimezone(timezone.utc)
    for delta_sec in (0, 30, 90):
        res = await event_coalescer.flush_due(pool, sealer, now=night_day1_0100 + timedelta(seconds=delta_sec))
        assert res["ok"] is True and res["flushed_count"] == 0 and res["held"] == "night"

    async with pool.acquire() as conn:
        cnt_empty = await conn.fetchval(
            "SELECT count(*) FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='quiet_hours'"
        )
        assert cnt_empty == 0

        # 入队一条普通候选（window_until = 01:15 JST）
        ing = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="shop",
            kind="order.shipped",
            title="包裹已发出",
            summary="普通快递通知",
            dedupe_key="quiet-hours-dedupe-1",
            now=night_day1_0100,
        )
        assert ing["disposition"] == "queued"

    # 尚未满 15 分钟防抖窗时（01:05 JST），候选未到期 -> 仍记 0 条 quiet_hours
    res_not_due = await event_coalescer.flush_due(pool, sealer, now=night_day1_0100 + timedelta(minutes=5))
    assert res_not_due["held"] == "night"
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='quiet_hours'"
        ) == 0

    # 到期后（01:20 ~ 07:20 JST）在同一免打扰窗口内连续轮询多次 -> 仅落库 1 条 quiet_hours
    for poll_at in (
        datetime(2026, 12, 17, 1, 20, tzinfo=tokyo),
        datetime(2026, 12, 17, 1, 20, 30, tzinfo=tokyo),
        datetime(2026, 12, 17, 3, 15, tzinfo=tokyo),
        datetime(2026, 12, 17, 7, 20, tzinfo=tokyo),
    ):
        res_poll = await event_coalescer.flush_due(pool, sealer, now=poll_at.astimezone(timezone.utc))
        assert res_poll["ok"] is True and res_poll["flushed_count"] == 0 and res_poll["held"] == "night"

    async with pool.acquire() as conn:
        rows_day1 = await conn.fetch(
            "SELECT topic_key FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='quiet_hours' ORDER BY id ASC"
        )
        # 默认跨午夜静默窗口（23:30–07:30 JST）：12-17 凌晨 01:20–07:20 归属前一日开始的 night_window:2026-12-16
        assert [r["topic_key"] for r in rows_day1] == ["night_window:2026-12-16"]

    # 次日新的免打扰窗口（2026-12-18 凌晨，归属 2026-12-17 23:30 开始的窗口）存在到期候选时，仍正常记录 1 条新条目，且次日重复轮询不再递增
    for poll_at in (
        datetime(2026, 12, 18, 1, 30, tzinfo=tokyo),
        datetime(2026, 12, 18, 2, 0, tzinfo=tokyo),
        datetime(2026, 12, 18, 6, 45, tzinfo=tokyo),
    ):
        res_day2 = await event_coalescer.flush_due(pool, sealer, now=poll_at.astimezone(timezone.utc))
        assert res_day2["ok"] is True and res_day2["flushed_count"] == 0 and res_day2["held"] == "night"

    async with pool.acquire() as conn:
        rows_both_days = await conn.fetch(
            "SELECT topic_key FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='quiet_hours' ORDER BY id ASC"
        )
        assert [r["topic_key"] for r in rows_both_days] == [
            "night_window:2026-12-16",
            "night_window:2026-12-17",
        ]

        # 2) budget（hourly_cap）：无到期候选时不记账；有到期候选时同小时仅记 1 条，跨小时记新条目
        await conn.execute("DELETE FROM shield_events")
        day_1410 = datetime(2026, 12, 18, 14, 10, tzinfo=tokyo).astimezone(timezone.utc)
        for idx in range(event_coalescer.BATCHES_PER_HOUR):
            tid = await nijika_bridge.enqueue_task(
                conn,
                sealer,
                task_kind="agent_note",
                prompt=f"batch-{idx}",
                sender="event_coalescer",
                context={"signal_kind": "coalesced_batch"},
                persist_history=False,
            )
            await conn.execute(
                "UPDATE nijika_inbox SET created_at = $2 WHERE id = $1",
                tid,
                day_1410 - timedelta(minutes=10 - idx),
            )

    # 无待投递候选 -> 返回 hourly_cap 但记 0 条 budget
    res_cap_empty = await event_coalescer.flush_due(pool, sealer, now=day_1410)
    assert res_cap_empty["held"] == "hourly_cap"
    async with pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='budget'"
        ) == 0
        await event_coalescer.ingest_event(
            conn,
            sealer,
            source="calendar",
            kind="reminder",
            title="下午同步",
            summary="常规提醒",
            dedupe_key="hourly-cap-dedupe-1",
            now=day_1410 - timedelta(minutes=20),
        )

    # 同小时（14:xx JST）多次轮询 -> 仅记 1 条 budget
    for delta_min in (0, 2, 10):
        res_cap = await event_coalescer.flush_due(pool, sealer, now=day_1410 + timedelta(minutes=delta_min))
        assert res_cap["held"] == "hourly_cap"

    async with pool.acquire() as conn:
        budget_h1 = await conn.fetch(
            "SELECT topic_key FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='budget' ORDER BY id ASC"
        )
        assert [r["topic_key"] for r in budget_h1] == ["hourly_cap:2026-12-18T14"]

        # 跨到下一个小时（15:05 JST）且仍在 1 小时配额窗内 -> 正常记第 2 条
        await conn.execute(
            "UPDATE nijika_inbox SET created_at = $1 WHERE sender = 'event_coalescer'",
            datetime(2026, 12, 18, 14, 40, tzinfo=tokyo).astimezone(timezone.utc),
        )
    day_1505 = datetime(2026, 12, 18, 15, 5, tzinfo=tokyo).astimezone(timezone.utc)
    for delta_min in (0, 3):
        assert (await event_coalescer.flush_due(pool, sealer, now=day_1505 + timedelta(minutes=delta_min)))["held"] == "hourly_cap"
    async with pool.acquire() as conn:
        budget_h2 = await conn.fetch(
            "SELECT topic_key FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='budget' ORDER BY id ASC"
        )
        assert [r["topic_key"] for r in budget_h2] == [
            "hourly_cap:2026-12-18T14",
            "hourly_cap:2026-12-18T15",
        ]

        # 3) bandit_defer：同一待发批次在专注期被连续顺延多次 -> 仅记 1 条；新事件加入批次后记新条目
        async def _always_defer(*args, **kwargs):
            return {"deliver": False, "score": -0.5, "forced_max_wait": False}

        monkeypatch.setattr(interrupt_bandit, "should_deliver_now", _always_defer)
        t_defer = datetime(2026, 12, 18, 16, 0, tzinfo=tokyo).astimezone(timezone.utc)
        res_b1 = await event_coalescer.flush_coalesced_queue(conn, sealer, now=t_defer)
        assert res_b1.get("deferred_by_bandit") is True
        res_b2 = await event_coalescer.flush_coalesced_queue(
            conn, sealer, now=t_defer + timedelta(minutes=interrupt_bandit.DEFER_STEP_MINUTES + 1)
        )
        assert res_b2.get("deferred_by_bandit") is True
        assert await conn.fetchval(
            "SELECT count(*) FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='bandit_defer'"
        ) == 1

        # 新事件加入后批次签名变化，顺延记第 2 条
        await event_coalescer.ingest_event(
            conn,
            sealer,
            source="calendar",
            kind="reminder",
            title="晚间会议",
            summary="新增候选",
            dedupe_key="bandit-defer-dedupe-2",
            now=t_defer,
        )
        res_b3 = await event_coalescer.flush_coalesced_queue(
            conn, sealer, now=t_defer + timedelta(minutes=interrupt_bandit.DEFER_STEP_MINUTES * 2 + 10)
        )
        assert res_b3.get("deferred_by_bandit") is True
        assert await conn.fetchval(
            "SELECT count(*) FROM proactivity_reach_decisions WHERE source='coalescer' AND reason='bandit_defer'"
        ) == 2
