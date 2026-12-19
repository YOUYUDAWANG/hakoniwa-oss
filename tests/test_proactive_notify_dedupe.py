"""主动通知防重放与无进展巡检静默回归测试（隔离 Postgres + 受控假接收端，绝不触碰真人设备）。"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hakoniwa import (
    apns,
    event_coalescer,
    heart,
    life_transitions,
    nijika_bridge,
    notify,
    plain_chat,
    t3_chat_bridge,
    workshop_rules,
)
from hakoniwa.seal import Sealer, new_key

UTC = timezone.utc


def _sealer() -> Sealer:
    return Sealer(new_key())


def _fake_brain(settings: Any) -> Any:
    return SimpleNamespace(settings=settings, live_runs={}, spawn=None, nenrin=None)


async def _register_fake_apns_endpoint(conn: Any, *, token_kind: str = "device", device_id: str = "test-iphone") -> str:
    return str(
        await conn.fetchval(
            """INSERT INTO push_endpoints (installation_id, device_kind, token_kind, environment, activity_id, token_hmac, token_sealed, active, updated_at)
               VALUES ($1, 'ios', $2, 'production', '', $3, $4, true, now())
               RETURNING id""",
            device_id,
            token_kind,
            f"hmac-{token_kind}-{device_id}",
            f"tok-{token_kind}-{device_id}",
        )
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_shield_dedupe_persists_past_6h_and_allows_retry_after_failed_delivery(pool, clean):
    """同一稳定 dedupe_key 超过 6 小时重扫不重发；但若上次任务失败未送达，重试必须放行。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    t_later = t0 + timedelta(hours=8)

    async with pool.acquire() as conn:
        r1 = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="mail",
            kind="deadline",
            title="提交截止提醒",
            summary="请明天前确认",
            urgency="urgent",
            payload={"message_id": "msg-old-1"},
            dedupe_key="mail:msg-old-1",
            now=t0,
        )
        assert r1["deduplicated"] is False
        assert r1["inbox_task_id"] is not None
        # 标记第一次任务成功送达
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status = 'done', reply = $2 WHERE id = $1",
            r1["inbox_task_id"],
            sealer.seal("已提醒"),
        )

        # 8 小时后重扫：必须仍去重，0 新增任务
        r2 = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="mail",
            kind="deadline",
            title="提交截止提醒",
            summary="请明天前确认",
            urgency="urgent",
            payload={"message_id": "msg-old-1"},
            dedupe_key="mail:msg-old-1",
            now=t_later,
        )
        assert r2["deduplicated"] is True
        cnt_done = await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender = 'event_coalescer'")
        assert cnt_done == 1

        # 另一条真正新的提醒：首次入队后模拟执行失败未送达 -> 重试不能被误吞
        r_fail = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="mail",
            kind="deadline",
            title="新合同签字",
            summary="需要今天回复",
            urgency="urgent",
            payload={"message_id": "msg-fail-1"},
            dedupe_key="mail:msg-fail-1",
            now=t0,
        )
        assert r_fail["deduplicated"] is False
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status = 'error', reply = '', error = 'timeout' WHERE id = $1",
            r_fail["inbox_task_id"],
        )
        r_retry = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="mail",
            kind="deadline",
            title="新合同签字",
            summary="需要今天回复",
            urgency="urgent",
            payload={"message_id": "msg-fail-1"},
            dedupe_key="mail:msg-fail-1",
            now=t0 + timedelta(minutes=10),
        )
        assert r_retry["deduplicated"] is False
        assert r_retry["inbox_task_id"] != r_fail["inbox_task_id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_wake_for_event_uses_stable_external_id_across_event_rows(pool, clean):
    """同一源事件（相同 source/kind/external_id）即使以新 event_id 重放，也只入队 1 次。"""
    sealer = _sealer()
    async with pool.acquire() as conn:
        r1 = await event_coalescer.wake_for_event(
            conn,
            sealer,
            event_id=101,
            source="gcal",
            kind="reminder",
            title="组会",
            body="15 分钟后开始",
            urgency="urgent",
            external_id="gcal-evt-999",
        )
        r2 = await event_coalescer.wake_for_event(
            conn,
            sealer,
            event_id=202,
            source="gcal",
            kind="reminder",
            title="组会",
            body="15 分钟后开始",
            urgency="urgent",
            external_id="gcal-evt-999",
        )
        assert r1["deduplicated"] is False
        assert r2["deduplicated"] is True
        cnt = await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender = 'event_coalescer'")
        assert cnt == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_ingest_event_and_sync_live_lane_only_emit_once(pool, clean):
    """并发写入同 dedupe_key 事件与并发触发灵动岛 sync_live_lane，均只投递 1 次。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 2, 0, 25, 1, tzinfo=UTC)

    async def _ingest_one():
        async with pool.acquire() as conn:
            return await event_coalescer.ingest_event(
                conn,
                sealer,
                source="watch",
                kind="alert",
                title="服务异常",
                summary="并发测试",
                urgency="urgent",
                dedupe_key="watch:concurrent-1",
                now=t0,
            )

    res_a, res_b = await asyncio.gather(_ingest_one(), _ingest_one())
    assert sorted([res_a["deduplicated"], res_b["deduplicated"]]) == [False, True]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender = 'event_coalescer'") == 1

    # 复现 00:25:01 线上并发双发 la:start:atelier
    async with pool.acquire() as conn:
        await _register_fake_apns_endpoint(conn, token_kind="live_start", device_id="iphone-la")

    async def _sync_la():
        async with pool.acquire() as conn:
            return await apns.sync_live_lane(
                conn,
                source="atelier",
                active=True,
                mode="generating",
                title="画桌 · 出图中",
                subtitle="正在绘制封面",
                is_running=True,
                active_session_id="atelier-job-1",
                now_dt=t0,
            )

    q1, q2 = await asyncio.gather(_sync_la(), _sync_la())
    assert q1 + q2 == 1
    async with pool.acquire() as conn:
        la_cnt = await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'liveactivity'")
        assert la_cnt == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_life_transitions_dedupe_persists_beyond_18h(pool, clean):
    """同一生活态切换 dedupe_key 超过 18 小时不重发。"""
    sealer = _sealer()
    t0 = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO shield_events
               (source, kind, dedupe_key, tier, disposition, rule_key, title_sealed, occurred_at, flushed_at)
               VALUES ('life_state', 'wake_up', 'life_tr:wake_up:2026-12-01', 'normal', 'dispatched', 'life_transition', $1, $2, $2)""",
            sealer.seal("刚醒来"),
            t0,
        )
        assert await life_transitions._already_emitted(conn, "life_tr:wake_up:2026-12-01", t0 + timedelta(hours=22)) is True


@pytest.mark.asyncio(loop_scope="session")
async def test_notify_webpush_dedupes_by_key_and_retries_after_failure(pool, clean, settings, monkeypatch):
    """notify.notify 按 key 防重 Web Push；但首次全部失败未送达时，下次重试仍可发出。"""
    sent_calls: list[str] = []
    fail_mode = {"fail": True}

    async with pool.acquire() as conn:
        await notify.subscribe(
            conn,
            {"endpoint": "https://push.test/sub/1", "keys": {"p256dh": "k1", "auth": "a1"}},
            device="test-browser",
            actor="owner",
        )

    eff_settings = settings.model_copy(
        update={
            "vapid_public_key": "pub-test",
            "vapid_private_key": settings.seal_key,
            "vapid_subject": "https://hakoniwa.test",
        }
    )

    def _fake_send(_s, _sub, payload_str):
        sent_calls.append(payload_str)
        return 500 if fail_mode["fail"] else 201

    monkeypatch.setattr(notify, "_send", _fake_send)

    # 第 1 次发送失败（500）-> 未送达
    r1 = await notify.notify(
        pool, eff_settings, None, key="evt-webpush-1", title="提醒", body="正文", urgency="urgent"
    )
    assert r1["push"]["sent"] == 0
    assert len(sent_calls) == 1

    # 第 2 次重试成功（201）-> 必须不被误吞，真正发出 1 次
    fail_mode["fail"] = False
    r2 = await notify.notify(
        pool, eff_settings, None, key="evt-webpush-1", title="提醒", body="正文", urgency="urgent"
    )
    assert r2["push"]["sent"] == 1
    assert len(sent_calls) == 2

    # 第 3 次同 key 重放 -> 必须跳过（0 次发送）
    r3 = await notify.notify(
        pool, eff_settings, None, key="evt-webpush-1", title="提醒", body="正文", urgency="urgent"
    )
    assert r3["push"]["sent"] == 0
    assert r3["push"].get("deduplicated") is True
    assert len(sent_calls) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_metadata_jitter_and_watch_dedupe_past_6h(pool, clean):
    """仅 updated_at 抖动不改变稳定签名；watch 去重不因超过 6h 失效。"""
    # 元数据 updated_at 抖动（latest_message/last_run_completed_at 不变）不能改变 watch 稳定签名
    th_v1 = {
        "status": "completed",
        "updated_at": "2026-12-01T15:00:00+00:00",
        "last_run_completed_at": "",
        "latest_message": "Astra 审出 9 个问题，已汇总。",
        "last_error": "",
        "pending_request": None,
    }
    th_v2 = {**th_v1, "updated_at": "2026-12-01T15:25:00+00:00"}
    th_v3 = {**th_v2, "latest_message": "已修复全部 9 个问题并通过测试。"}
    sig1 = workshop_rules._watch_state_sig(th_v1)
    sig2 = workshop_rules._watch_state_sig(th_v2)
    sig3 = workshop_rules._watch_state_sig(th_v3)
    assert sig1 == sig2
    assert sig3 != sig1

    # watch_event_key 已送达超过 6h 后，再次 wake_nijika_for_t3_watch 仍返回 False
    sealer = _sealer()
    st = SimpleNamespace(pool=pool, sealer=sealer)
    watch = {"origin": "chat", "tell_thread": None, "round": 1}
    ok1 = await t3_chat_bridge.wake_nijika_for_t3_watch(
        st,
        env_id="env1",
        env_label="MacBook",
        thread_id="th-old-1",
        project="箱庭",
        title="旧工坊任务",
        status="completed",
        summary="已完成",
        sig=sig1,
        watch=watch,
    )
    assert ok1 is True
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE nijika_inbox
               SET bridge_status = 'done',
                   reply = $1,
                   created_at = now() - interval '10 hours'
               WHERE sender = 't3_workshop'""",
            sealer.seal("已汇报"),
        )
    ok2 = await t3_chat_bridge.wake_nijika_for_t3_watch(
        st,
        env_id="env1",
        env_label="MacBook",
        thread_id="th-old-1",
        project="箱庭",
        title="旧工坊任务",
        status="completed",
        summary="已完成",
        sig=sig1,
        watch=watch,
    )
    assert ok2 is False


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_task_dedupes_replayed_delivery_key_and_unchanged_patrol_while_allowing_real_progress_and_exemptions(
    pool, clean, settings
):
    """主动开口统一校验：
    1) 同稳定 delivery_key 重放 -> 0 聊天 + 0 APNs；
    2) 心事巡检状态无变化 -> 0 聊天 + 0 APNs（记 held='no_change'）；
    3) 心事出现有意义新进展 -> 照常发 1 次聊天 + 1 次 APNs；
    4) 本人问的回复 / user_origin / allow_silence=False / 本人定时例行 -> 绝不误拦。
    """
    sealer = _sealer()
    brain = _fake_brain(settings)

    async with pool.acquire() as conn:
        await _register_fake_apns_endpoint(conn, token_kind="device", device_id="iphone-main")

        # --- 场景 A：同一稳定 delivery_key 重放（即使变成新 inbox 任务）---
        t1 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="agent_note",
            prompt="事件提醒",
            sender="event_coalescer",
            context={"tell": True, "delivery_key": "mail:stable-msg-42"},
        )
        t2 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="agent_note",
            prompt="事件提醒（重扫）",
            sender="event_coalescer",
            context={"tell": True, "delivery_key": "mail:stable-msg-42"},
        )

    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": t1, "status": "done", "reply": "你有一封新邮件需要看一眼。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": t2, "status": "done", "reply": "再提醒一次：那封新邮件需要看一眼。"})

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1
        held_repeat = await conn.fetchval("SELECT count(*) FROM her_reach_log WHERE delivery_key = 'mail:stable-msg-42' AND held = 'repeat'")
        assert held_repeat == 1

        # --- 场景 B：巡检/跟进心事状态无变化 vs 有意义新进展 ---
        cid = await heart.add(conn, sealer, "self", "concern:patrol-1", "跟进服务器证书续期", why="下周到期")
        assert cid is not None
        f1 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            job="follow_up",
            prompt="回看心事 #1",
            sender="schedule",
            context={"job": "follow_up", "slot": f"concern-{cid}-100", "concern_id": cid, "tell": True},
        )
        f2 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            job="follow_up",
            prompt="回看心事 #2（状态未变）",
            sender="schedule",
            context={"job": "follow_up", "slot": f"concern-{cid}-200", "concern_id": cid, "tell": True},
        )

    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": f1, "status": "done", "reply": "证书目前还没到自动续期窗口，我继续盯着。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": f2, "status": "done", "reply": "刚又看了一眼，证书还是原来的状态，先不用你管。"})

    async with pool.acquire() as conn:
        # 第 1 次发出（累计 2 条），第 2 次无进展被静默（仍为 2 条）
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 2
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 2
        assert await conn.fetchval("SELECT count(*) FROM her_reach_log WHERE subject_key = $1 AND held = 'no_change'", f"concern:{cid}") == 1

        # 现在心事发生了有意义的新进展（view/status 更新）
        await conn.execute(
            "UPDATE concerns SET view = $2, status = 'waiting', updated_at = now() WHERE id = $1",
            cid,
            sealer.seal("续期脚本报 DNS 校验失败，需要手动确认 TXT 记录"),
        )
        f3 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            job="follow_up",
            prompt="回看心事 #3（有新进展）",
            sender="schedule",
            context={"job": "follow_up", "slot": f"concern-{cid}-300", "concern_id": cid, "tell": True},
        )

    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": f3, "status": "done", "reply": "续期卡在 DNS TXT 校验了，需要你确认一下。"})

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 3
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 3

        # --- 场景 C：豁免路径（user_origin / allow_silence=False / owner_scheduled）绝不被误拦 ---
        # 豁免静默不等于重放同一投递。分别给真实独立的两个来源自己的 key。
        u1 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="agent_note",
            prompt="用户交办回报 1",
            sender="subconscious",
            context={"tell": True, "user_origin": True, "delivery_key": "sub:fixture-distinct-commission"},
        )
        m1 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="agent_note",
            prompt="T3 待拍板卡",
            sender="t3_workshop",
            context={
                "tell": True,
                "wake": {"allow_silence": False},
                "delivery_key": "t3:fixture-distinct-owner-decision",
                "environment_id": "e1",
                "thread_id": "t1",
                "watch_sig": "waiting:req-1",
                "watch_status": "waiting",
            },
        )
        o1 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            job="routine",
            prompt="吃午饭提醒",
            sender="schedule",
            context={"job": "routine", "slot": "r1-2026-12-02-12:00", "routine_id": 1, "owner_scheduled": True, "tell": True},
        )
        o2 = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            job="routine",
            prompt="吃午饭提醒",
            sender="schedule",
            context={"job": "routine", "slot": "r1-2026-12-03-12:00", "routine_id": 1, "owner_scheduled": True, "tell": True},
        )

    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": u1, "status": "done", "reply": "你交代的事办完了。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": m1, "status": "done", "reply": "工坊等你拍板。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": o1, "status": "done", "reply": "到点啦，记得吃午饭。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": o2, "status": "done", "reply": "到点啦，记得吃午饭。"})

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 7
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 7


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_complete_task_and_non_owner_routine_no_change(pool, clean, settings):
    """并发 complete_task 带同 delivery_key 只发出 1 次；非本人巡检 routine 重复相同内容时静默。"""
    sealer = _sealer()
    brain = _fake_brain(settings)
    async with pool.acquire() as conn:
        await _register_fake_apns_endpoint(conn, token_kind="device", device_id="iphone-conc")
        c1 = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="并发事件 A", sender="event_coalescer",
            context={"tell": True, "delivery_key": "evt:concurrent-complete-1"},
        )
        c2 = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="并发事件 B", sender="event_coalescer",
            context={"tell": True, "delivery_key": "evt:concurrent-complete-1"},
        )

    await asyncio.gather(
        nijika_bridge.complete_task(pool, sealer, brain, {"task_id": c1, "status": "done", "reply": "新事件提醒 A"}),
        nijika_bridge.complete_task(pool, sealer, brain, {"task_id": c2, "status": "done", "reply": "新事件提醒 B"}),
    )

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1

        # 非本人巡检 routine：两期吐出实质相同内容 -> 第 2 期静默；第 3 期出现新内容 -> 照常发出
        p1 = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="scheduled_job", job="routine", prompt="巡检 1", sender="schedule",
            context={"job": "routine", "slot": "r9-2026-12-01-21:30", "routine_id": 9, "owner_scheduled": False, "tell": True},
        )
        p2 = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="scheduled_job", job="routine", prompt="巡检 2", sender="schedule",
            context={"job": "routine", "slot": "r9-2026-12-02-21:30", "routine_id": 9, "owner_scheduled": False, "tell": True},
        )
        p3 = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="scheduled_job", job="routine", prompt="巡检 3", sender="schedule",
            context={"job": "routine", "slot": "r9-2026-12-03-21:30", "routine_id": 9, "owner_scheduled": False, "tell": True},
        )

    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": p1, "status": "done", "reply": "21:30 巡检：一切正常，没有需要处理的新事项。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": p2, "status": "done", "reply": "21:30 巡检：一切正常，没有需要处理的新事项。"})
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": p3, "status": "done", "reply": "刚发现一笔煤炉新订单待确认发货地址，记得看一眼。"})

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 3
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 3
        assert await conn.fetchval("SELECT count(*) FROM her_reach_log WHERE subject_key = 'routine:9' AND held = 'no_change'") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_watch_sig_backward_compat_and_stale_completed_suppression(pool, clean):
    """复现 01:12 事故根因 ①：
    1) 有 last_run_completed_at 时签名保持 completed:<ts> 兼容旧格式，不拼空串哈希 :ffe679bb；
    2) 旧格式与历史 :8hex 尾缀互认同一轮次，绝不因版本升级/重启把 21:02/21:25/23:03 旧回执重扫入队；
    3) 已带旧尾缀的 watch_event_key 与无尾缀签名在同一去重空间内判重。
    """
    th_with_done = {
        "status": "completed",
        "last_run_completed_at": "2026-12-01T12:02:12.770+00:00",
        "updated_at": "2026-12-01T12:32:13.123+00:00",
        "latest_message": "",
        "last_error": "",
    }
    sig = workshop_rules._watch_state_sig(th_with_done)
    assert sig == "completed:2026-12-01T12:02:12"
    assert workshop_rules._watch_sig_same(sig, "completed:2026-12-01T12:02:12") is True
    assert workshop_rules._watch_sig_same(sig, "completed:2026-12-01T12:02:12:ffe679bb") is True
    assert workshop_rules._watch_sig_same(sig, "completed:2026-12-01T12:25:59:ffe679bb") is False

    # 已送达的旧尾缀任务，在升级后用无尾缀签名重扫时，wake_nijika_for_t3_watch 必须返回 False（0 重放）
    sealer = _sealer()
    st = SimpleNamespace(pool=pool, sealer=sealer)
    async with pool.acquire() as conn:
        await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="agent_note",
            prompt="旧回执",
            sender="t3_workshop",
            job="t3_watch_update",
            context={
                "environment_id": "env-mac",
                "thread_id": "th-oci-maint",
                "watch_sig": "completed:2026-12-01T12:02:12:ffe679bb",
                "watch_status": "completed",
                "tell": True,
            },
        )
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status = 'done', reply = $1 WHERE sender = 't3_workshop'",
            sealer.seal("已汇报过"),
        )
    ok_replay = await t3_chat_bridge.wake_nijika_for_t3_watch(
        st,
        env_id="env-mac",
        env_label="MacBook",
        thread_id="th-oci-maint",
        project="箱庭",
        title="OCI 服务器维护评估",
        status="completed",
        summary="已完成",
        sig="completed:2026-12-01T12:02:12",
        watch={"origin": "chat", "tell_thread": 64, "round": 1},
    )
    assert ok_replay is False


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_long_final_reply_preserves_verification_tail_and_does_not_claim_untested(pool, clean):
    """复现 01:28 本原单 ref 错报「还没看到测试结果」：
    长终答前半段 1700 字讲排查与改动、末尾讲「187 passed / 已上线 2c3d5a6d」，
    摘录必须保留首尾验证结论，绝不能误标「尚未看到实测/测试结果」。
    """
    sealer = _sealer()
    st = SimpleNamespace(pool=pool, sealer=sealer)
    long_prefix = "一、排查背景与代码改动说明。" + ("已修改事件护盾与灵动岛锁。" * 130)
    tail_verify = "\n### 三、怎么验证的\n隔离环境跑过 187 passed，零失败，并上线读回版本 2c3d5a6d 正常。"
    full_reply = long_prefix + tail_verify
    assert len(long_prefix) > 1600

    clipped = workshop_rules._clip_final_excerpt(full_reply)
    assert "187 passed" in clipped
    assert "2c3d5a6d" in clipped

    ok = await t3_chat_bridge.wake_nijika_for_t3_watch(
        st,
        env_id="env-mac",
        env_label="MacBook",
        thread_id="th-self-report",
        project="箱庭",
        title="查清并止住旧通知重播",
        status="completed",
        summary=clipped[:280],
        sig="completed:2026-12-01T16:13:53",
        watch={"origin": "chat", "tell_thread": 64, "round": 1},
        detail_excerpt=clipped,
    )
    assert ok is True
    async with pool.acquire() as conn:
        raw_content = await conn.fetchval(
            "SELECT content FROM nijika_inbox WHERE sender = 't3_workshop' ORDER BY id DESC LIMIT 1"
        )
    prompt_plain = sealer.open(raw_content)
    assert "187 passed" in prompt_plain
    assert "尚未看到实测/测试结果" not in prompt_plain


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_backlog_coalesces_into_single_digest_skips_stale_and_keeps_waiting_separate(pool, clean, settings):
    """复现 01:28「腹泻式」连刷：
    1) 队列积压 3 条已完成回执（其中 1 条已被更新轮次替代）+ 1 条待拍板 waiting 卡；
    2) 认领时自动跳过过时中间进展、把剩余 2 条有效已完成回执合并成 1 次汇总出队（主对话只发 1 条）；
    3) 真正 waiting 待拍板卡不被合批、照常独立出队送达；
    4) 合并汇总完成后，两件子项的 delivered_sig 与 her_reach_log 均已落账，重启/重扫 0 次重播。
    """
    sealer = _sealer()
    brain = _fake_brain(settings)
    nijika_bridge.set_t3_watch_claim_hook(t3_chat_bridge.prepare_t3_watch_claim)
    nijika_bridge.set_t3_watch_complete_hook(t3_chat_bridge.on_t3_watch_task_complete)

    async with pool.acquire() as conn:
        # 写入 t3_threads：th-stale 已经有更新的完成时间（16:30 > 16:10），th-a 和 th-b 是最新终态
        for tid, st_val, done_iso in (
            ("th-stale", "completed", "2026-12-01T16:30:00+00:00"),
            ("th-a", "completed", "2026-12-01T16:20:00+00:00"),
            ("th-b", "completed", "2026-12-01T16:25:00+00:00"),
            ("th-wait", "waiting", None),
        ):
            await conn.execute(
                """INSERT INTO t3_threads
                   (environment_id, environment_label, thread_id, project, title_sealed, status,
                    settled, archived, last_run_completed_at, updated_at, synced_at)
                   VALUES ('env-mac', 'MacBook', $1, '箱庭', $2, $3, false, false, $4, now(), now())""",
                tid,
                sealer.seal(f"标题-{tid}"),
                st_val,
                datetime.fromisoformat(done_iso) if done_iso else None,
            )

        # 入队：1 条过时旧进展 + 2 条真实新完成 + 1 条 waiting 待拍板卡
        t_stale = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", sender="t3_workshop", job="t3_watch_update",
            prompt="过时旧轮次摘要",
            context={
                "lane": "bg", "environment_id": "env-mac", "thread_id": "th-stale",
                "project": "箱庭", "item_title": "旧进展任务", "watch_status": "completed",
                "watch_sig": "completed:2026-12-01T16:10:00", "watch_event_key": "t3w:stale1",
                "delivery_key": "t3w:stale1", "tell": True, "tell_thread": 64,
                "wake": {"allow_silence": True},
            },
        )
        t_a = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", sender="t3_workshop", job="t3_watch_update",
            prompt="【单件工坊进展】任务 A 已完成，12 passed。",
            context={
                "lane": "bg", "environment_id": "env-mac", "thread_id": "th-a",
                "project": "箱庭", "item_title": "新任务 A", "watch_status": "completed",
                "qa_verified": True,
                "watch_sig": "completed:2026-12-01T16:20:00", "watch_event_key": "t3w:key-a",
                "delivery_key": "t3w:key-a", "subject_key": "t3:env-mac:th-a", "state_hash": "ha",
                "tell": True, "tell_thread": 64, "wake": {"allow_silence": True},
            },
        )
        t_b = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", sender="t3_workshop", job="t3_watch_update",
            prompt="【单件工坊进展】任务 B 已完成，已上线验证。",
            context={
                "lane": "bg", "environment_id": "env-mac", "thread_id": "th-b",
                "project": "煤炉管家", "item_title": "新任务 B", "watch_status": "completed",
                "qa_verified": True,
                "watch_sig": "completed:2026-12-01T16:25:00", "watch_event_key": "t3w:key-b",
                "delivery_key": "t3w:key-b", "subject_key": "t3:env-mac:th-b", "state_hash": "hb",
                "tell": True, "tell_thread": 64, "wake": {"allow_silence": True},
            },
        )
        t_wait = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", sender="t3_workshop", job="t3_watch_update",
            prompt="【单件工坊进展】等你拍板选择方案。",
            context={
                "lane": "bg", "environment_id": "env-mac", "thread_id": "th-wait",
                "project": "箱庭", "item_title": "待拍板任务", "watch_status": "waiting",
                "watch_sig": "waiting:req-99", "watch_event_key": "t3w:key-wait",
                "delivery_key": "t3w:key-wait", "tell": True, "tell_thread": 64,
                "wake": {"allow_silence": False},
                "extra_parts": [{"type": "t3_question", "id": "q1"}],
            },
        )

    # 第 1 次 bg 认领：跳过 t_stale，把 t_a + t_b 合并为 1 条汇总任务
    claimed_1 = await nijika_bridge._claim_one(pool, sealer, host="wsl-test", lane="bg")
    assert claimed_1 is not None
    assert claimed_1["task_id"] == t_a
    assert "新任务 A" in claimed_1["prompt"] and "新任务 B" in claimed_1["prompt"]
    assert "旧进展任务" not in claimed_1["prompt"]
    assert len(claimed_1["context"].get("merged_watches") or []) == 1

    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": claimed_1["task_id"], "status": "done", "reply": "两件事都跑完了：任务 A 过了 12 项测试，任务 B 已上线。"},
    )

    # 第 2 次 bg 认领：应只剩待拍板的 waiting 卡，不会再领到 t_b 或 t_stale
    claimed_2 = await nijika_bridge._claim_one(pool, sealer, host="wsl-test", lane="bg")
    assert claimed_2 is not None
    assert claimed_2["task_id"] == t_wait
    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": claimed_2["task_id"], "status": "done", "reply": "待拍板任务等你选一下方案。"},
    )

    # 第 3 次 bg 认领：队列彻底清空
    assert await nijika_bridge._claim_one(pool, sealer, host="wsl-test", lane="bg") is None

    async with pool.acquire() as conn:
        st_stale = await conn.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id = $1", t_stale)
        assert st_stale == "cancelled"
        # 主对话总共只有 2 条消息（1 条合并汇总 + 1 条 waiting 拍板卡），绝不是 4 条腹泻刷屏
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 2
        # 被合并掉的 t_b 对应的 delivery_key 也已落账 her_reach_log，防止重放
        assert await conn.fetchval("SELECT count(*) FROM her_reach_log WHERE delivery_key = 't3w:key-b' AND held = ''") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_waseda_two_emails_same_procedure_dedupes_across_kinds_and_preserves_original_items(
    pool, clean, settings
):
    """复现早稻田学位记真实样本（11/20 1a1f7949089fc387 + 12/03 1a239cd3ce3ace3e）：
    1) 同一学校同一手续、同一 12/11 截止，即使模型分类不同（school vs deadline）且标题加了【再送】【12月11日まで】前缀，
       已送达后第二封再送不再二次唤醒虹夏/发主对话/推 APNs，同时两封原邮件与截止日原样保留；
    2) 兼容升级前旧数据（历史 shield_events.matter_key 为空，但 mail_messages + mail_info + shield_events 已存在）；
    3) 首次失败未送达时，重扫或再送必须放行可恢复，送达后再次重放为 0 次重弹；
    4) 真正的新事项（早稻田进路报告）、截止日变更（12/18）、无截止非再送常规来信、等回复逾期提醒、以及约定好的心事提醒
       均正常送达且只发一次，绝不误吞。
    """
    sealer = _sealer()
    brain = _fake_brain(settings)
    t_nov = datetime(2026, 11, 20, 6, 12, tzinfo=UTC)
    t_dec = datetime(2026, 12, 3, 2, 50, tzinfo=UTC)
    due_1211 = date(2026, 12, 11)
    subj_orig = "学位記（卒業・修了証書）の氏名表記の確認・変更について"
    subj_resend = "【再送】【12月11日まで】学位記（卒業・修了証書）の氏名表記の確認・変更について"

    async def _seed_mail_rows(conn, *, mid: str, received_at: datetime, subject: str, kind: str, due: date | None, done_at: datetime | None = None):
        await conn.execute(
            """INSERT INTO mail_accounts (email, refresh_token, scope, connected_by)
               VALUES ('school', $1, 'readonly', 'owner:test')
               ON CONFLICT (email) DO NOTHING""",
            sealer.seal("rt-school"),
        )
        await conn.execute(
            """INSERT INTO mail_messages (id, account, msgid, thread_id, received_at, sender, sender_domain, subject, body, status)
               VALUES ($1, 'school', $2, $1, $3, $4, 'example.com', $5, '', 'done')
               ON CONFLICT (id) DO NOTHING""",
            mid, f"<{mid}@example.com>", received_at,
            sealer.seal("Waseda University <office@example.com>"),
            sealer.seal(subject),
        )
        await conn.execute(
            """INSERT INTO mail_info (message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important, done_at)
               VALUES ($1, 'school', $2, $3, 'example.com', $4, $5, $6, $7, $8, true, $9)
               ON CONFLICT (message_id) DO NOTHING""",
            mid, received_at, sealer.seal("Waseda University <office@example.com>"),
            kind, sealer.seal("确认学位记姓名"), sealer.seal("12/11 前确认"), done_at is None, due, done_at,
        )

    # --- A. 升级后新链路：11/20 原信送达后，12/03 学校再送（分类变 deadline、标题加前缀）0 次重弹 ---
    async with pool.acquire() as conn:
        await _register_fake_apns_endpoint(conn, token_kind="device", device_id="iphone-waseda")
        await _seed_mail_rows(conn, mid="1a1f7949089fc387", received_at=t_nov, subject=subj_orig, kind="school", due=due_1211)
        r1 = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="1a1f7949089fc387",
            sender="Waseda University <office@example.com>",
            domain="example.com",
            subject=subj_orig,
            summary="12月11日前确认学位记姓名",
            mail_kind="school",
            due=due_1211,
            known_person=True,
            now=t_nov,
        )
        assert r1["deduplicated"] is False and r1["inbox_task_id"] is not None

    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": r1["inbox_task_id"], "status": "done", "reply": "早稻田学位记姓名确认 12/11 截止，已帮你盯住。"},
    )

    async with pool.acquire() as conn:
        await _seed_mail_rows(conn, mid="1a239cd3ce3ace3e", received_at=t_dec, subject=subj_resend, kind="deadline", due=due_1211)
        r2 = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="1a239cd3ce3ace3e",
            sender="Waseda University <office@example.com>",
            domain="example.com",
            subject=subj_resend,
            summary="【再送】12月11日前确认学位记姓名",
            mail_kind="deadline",
            due=due_1211,
            known_person=True,
            now=t_dec,
        )
        assert r2["deduplicated"] is True
        assert r2["woke_brain"] is False
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender = 'event_coalescer'") == 1
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1
        # 两封原信与截止日均完整保留，绝不删改源事项
        preserved = await conn.fetch("SELECT message_id, due FROM mail_info WHERE message_id = ANY($1::text[]) ORDER BY message_id", ["1a1f7949089fc387", "1a239cd3ce3ace3e"])
        assert [(row["message_id"], row["due"]) for row in preserved] == [
            ("1a1f7949089fc387", due_1211),
            ("1a239cd3ce3ace3e", due_1211),
        ]

        # 即使绕过 coalescer 直接入队带相同稳定 subject_key/state_hash 的任务，complete_task 仍必须防重（0 聊天 + 0 APNs）
        mkey = event_coalescer.mail_matter_key("example.com", subj_resend, due_1211)
        assert mkey
        t_bypass = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="绕过测试", sender="event_coalescer",
            context={"tell": True, "delivery_key": "evt:mail:bypass-dup", "subject_key": mkey, "state_hash": mkey},
        )
    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": t_bypass, "status": "done", "reply": "再次提醒早稻田学位记姓名确认。"},
    )
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == 1
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE push_type = 'alert'") == 1

    # --- B. 兼容升级前历史行：55 封同截止日无关域名邮件 + 1 封坏密文(InvalidTag) 均不能挤出或弄崩历史兄弟信；纯 done_at 也生效 ---
    async with pool.acquire() as conn:
        due_legacy = date(2026, 12, 15)
        subj_legacy = "修士論文提出要項の確認について"
        await _seed_mail_rows(conn, mid="legacy-orig-1", received_at=t_nov, subject=subj_legacy, kind="school", due=due_legacy, done_at=t_nov)
        # 55 封其他域名同截止日邮件，验证 SQL 先按同域过滤不会被挤出窗口
        for idx in range(55):
            mid_noise = f"noise-due-{idx}"
            await conn.execute(
                """INSERT INTO mail_messages (id, account, msgid, thread_id, received_at, sender, sender_domain, subject, body, status)
                   VALUES ($1, 'school', $2, $1, $3, $4, 'amazon.co.jp', $5, '', 'done') ON CONFLICT (id) DO NOTHING""",
                mid_noise, f"<{mid_noise}@amazon.co.jp>", t_nov + timedelta(minutes=idx + 1),
                sealer.seal("Amazon <order@example.com>"), sealer.seal(f"订单通知 {idx}"),
            )
            await conn.execute(
                """INSERT INTO mail_info (message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important)
                   VALUES ($1, 'school', $2, $3, 'amazon.co.jp', 'order', $4, '', false, $5, false) ON CONFLICT (message_id) DO NOTHING""",
                mid_noise, t_nov + timedelta(minutes=idx + 1), sealer.seal("Amazon <order@example.com>"),
                sealer.seal("订单"), due_legacy,
            )
        # 1 封同域换钥坏密文（触发 cryptography InvalidTag），不得抛错回滚
        other_sealer = _sealer()
        await conn.execute(
            """INSERT INTO mail_messages (id, account, msgid, thread_id, received_at, sender, sender_domain, subject, body, status)
               VALUES ('bad-cipher-waseda', 'school', '<bad@example.com>', 'bad-cipher-waseda', $1, $2, 'example.com', $3, '', 'done')
               ON CONFLICT (id) DO NOTHING""",
            t_nov + timedelta(hours=2), other_sealer.seal("bad@example.com"), other_sealer.seal("坏密文主题"),
        )
        await conn.execute(
            """INSERT INTO mail_info (message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important)
               VALUES ('bad-cipher-waseda', 'school', $1, $2, 'example.com', 'school', '', '', false, $3, false)
               ON CONFLICT (message_id) DO NOTHING""",
            t_nov + timedelta(hours=2), other_sealer.seal("bad@example.com"), due_legacy,
        )
        # 注意：此处故意不写 shield_events 行，纯靠 legacy-orig-1 的 done_at 非空命中！
        r_leg = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="legacy-resend-2",
            sender="Waseda University <office@example.com>",
            domain="example.com",
            subject=f"【再送】{subj_legacy}",
            summary="同手续再送",
            mail_kind="deadline",
            due=due_legacy,
            known_person=True,
            now=t_dec,
        )
        assert r_leg["deduplicated"] is True and r_leg["woke_brain"] is False

    # --- C. 失败但未送达（即使 error 附带中途断线残缺 reply！）必须可恢复，送达后再次重放 0 次重弹 ---
    async with pool.acquire() as conn:
        due_retry = date(2026, 12, 20)
        subj_retry = "奨学金継続願の提出手続きについて"
        r_fail = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="retry-orig-1",
            sender="office@example.com",
            domain="example.com",
            subject=subj_retry,
            summary="需要提交",
            mail_kind="school",
            due=due_retry,
            known_person=True,
            now=t_nov,
        )
        assert r_fail["deduplicated"] is False and r_fail["inbox_task_id"] is not None
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status = 'error', reply = $2, error = 'stream_disconnected' WHERE id = $1",
            r_fail["inbox_task_id"],
            sealer.seal("我看了一下这封奖学金邮件，正准备"),
        )
        r_rec = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="retry-resend-2",
            sender="office@example.com",
            domain="example.com",
            subject=f"【再送】{subj_retry}",
            summary="再次通知",
            mail_kind="deadline",
            due=due_retry,
            known_person=True,
            now=t_dec,
        )
        assert r_rec["deduplicated"] is False and r_rec["inbox_task_id"] is not None
    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": r_rec["inbox_task_id"], "status": "done", "reply": "奖学金续期申请 12/20 截止。"},
    )
    async with pool.acquire() as conn:
        r_rec_dup = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="retry-resend-3",
            sender="office@example.com",
            domain="example.com",
            subject=f"【再送】{subj_retry}",
            summary="第三次通知",
            mail_kind="deadline",
            due=due_retry,
            known_person=True,
            now=t_dec + timedelta(hours=1),
        )
        assert r_rec_dup["deduplicated"] is True and r_rec_dup["woke_brain"] is False

    # --- D. 不误吞：同日不同业务标签、模板订单同送达日、真新事项、下学期无截止再送、改截止日、存量排队按条过滤 ---
    async with pool.acquire() as conn:
        # 0a) 同一学校同一天截止，仅前置业务括号标签不同（【奨学金】 vs 【学位記】）-> 绝不能碰撞误吞！
        r_br1 = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="br-scholar-1",
            sender="office@example.com",
            domain="example.com",
            subject="【奨学金】12月11日締切の書類提出について",
            summary="奖学金材料",
            mail_kind="school",
            due=due_1211,
            known_person=True,
            now=t_dec,
        )
        r_br2 = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="br-diploma-2",
            sender="office@example.com",
            domain="example.com",
            subject="【学位記】12月11日締切の書類提出について",
            summary="学位记材料",
            mail_kind="school",
            due=due_1211,
            known_person=True,
            now=t_dec + timedelta(minutes=5),
        )
        assert r_br1["deduplicated"] is False and r_br2["deduplicated"] is False
        assert event_coalescer.mail_matter_key("example.com", "【奨学金A】提出手続きについて", due_1211) != event_coalescer.mail_matter_key("example.com", "【奨学金B】提出手続きについて", due_1211)
        assert event_coalescer.mail_matter_key("example.com", "【奨学金A/B】提出手続きについて", due_1211) != event_coalescer.mail_matter_key("example.com", "【奨学金AB】提出手続きについて", due_1211)
        assert event_coalescer.mail_matter_key("example.com", "Re: 確認事項の件", due_1211) == ""

        # 0b) 模板主题相同的两笔不同订单（即使解析出相同 due=12/11）-> 绝不误吞！
        r_ord_due1 = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="ord-due-1",
            sender="order@example.com",
            domain="amazon.co.jp",
            subject="ご注文の確認とお届け予定日のお知らせ",
            summary="第一单预计 12/11 送达",
            mail_kind="order",
            due=due_1211,
            known_person=True,
            now=t_dec,
        )
        r_ord_due2 = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="ord-due-2",
            sender="order@example.com",
            domain="amazon.co.jp",
            subject="ご注文の確認とお届け予定日のお知らせ",
            summary="第二单预计 12/11 送达",
            mail_kind="order",
            due=due_1211,
            known_person=True,
            now=t_dec + timedelta(hours=1),
        )
        assert r_ord_due1["deduplicated"] is False and r_ord_due2["deduplicated"] is False

        # 1) 同学校不同手续（进路报告）
        r_new = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="1a23f37e6e827a09",
            sender="office@example.com",
            domain="example.com",
            subject="卒業・修了予定者の進路報告について",
            summary="请提交毕业去向",
            mail_kind="school",
            due=None,
            known_person=True,
            now=t_dec + timedelta(days=1),
        )
        assert r_new["deduplicated"] is False and r_new["woke_brain"] is True

        # 2) 30 天内无截止但带【再送】的同一进路报告 -> 应去重；60 天后下学期同主题不再被旧账吞掉
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status = 'done', reply = $2 WHERE id = $1",
            r_new["inbox_task_id"], sealer.seal("已提醒进路报告"),
        )
        r_new_resend = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="1a23f37e6e827a09-resend",
            sender="office@example.com",
            domain="example.com",
            subject="【再送】卒業・修了予定者の進路報告について",
            summary="请提交毕业去向",
            mail_kind="school",
            due=None,
            known_person=True,
            now=t_dec + timedelta(days=2),
        )
        assert r_new_resend["deduplicated"] is True and r_new_resend["woke_brain"] is False
        r_next_term = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="1a23f37e6e827a09-next-term",
            sender="office@example.com",
            domain="example.com",
            subject="【再送】卒業・修了予定者の進路報告について",
            summary="下学期提醒",
            mail_kind="school",
            due=None,
            known_person=True,
            now=t_dec + timedelta(days=60),
        )
        assert r_next_term["deduplicated"] is False and r_next_term["woke_brain"] is True
        # 验证 growth.prepare_proactive_delivery 也同步遵循 30 天窗口：60 天前旧 her_reach_log 不误拦下学期再送
        old_nodue_mk = event_coalescer.mail_matter_key("example.com", "卒業・修了予定者の進路報告について", None)
        await conn.execute(
            """INSERT INTO her_reach_log (message_id, held, tell_class, sources, body, delivery_key, subject_key, state_hash, created_at)
               VALUES (NULL, '', 'event', '["mail"]'::jsonb, '', 'evt:mail:old-term', $1, $1, now() - interval '60 days')""",
            old_nodue_mk,
        )
        t_next_term = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="下学期进路报告", sender="event_coalescer",
            context={"tell": True, "delivery_key": "evt:mail:next-term-deliver", "subject_key": old_nodue_mk, "state_hash": old_nodue_mk},
        )
    before_nt = await pool.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'")
    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": t_next_term, "status": "done", "reply": "新学期毕业去向填报开始啦。"},
    )
    assert await pool.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'") == before_nt + 1

    async with pool.acquire() as conn:
        # 2b) 历史兄弟信 mail_info.sender_domain 为空但 mail_messages.sender_domain 有值时也能命中
        due_fb = date(2026, 12, 29)
        subj_fb = "学位授与式当日の集合場所のご案内"
        await conn.execute(
            """INSERT INTO mail_messages (id, account, msgid, thread_id, received_at, sender, sender_domain, subject, body, status)
               VALUES ('legacy-fb-1', 'school', '<legacy-fb-1@example.com>', 'legacy-fb-1', $1, $2, 'example.com', $3, '', 'done')
               ON CONFLICT (id) DO NOTHING""",
            t_nov, sealer.seal("Waseda <office@example.com>"), sealer.seal(subj_fb),
        )
        await conn.execute(
            """INSERT INTO mail_info (message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important, done_at)
               VALUES ('legacy-fb-1', 'school', $1, $2, '', 'school', $3, '', false, $4, true, $1)
               ON CONFLICT (message_id) DO NOTHING""",
            t_nov, sealer.seal("Waseda <office@example.com>"), sealer.seal("摘要"), due_fb,
        )
        r_fb_dup = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="legacy-fb-2",
            sender="Waseda <office@example.com>",
            domain="example.com",
            subject=f"【再送】{subj_fb}",
            summary="再送",
            mail_kind="deadline",
            due=due_fb,
            known_person=True,
            now=t_dec,
        )
        assert r_fb_dup["deduplicated"] is True and r_fb_dup["woke_brain"] is False

        # 2c) 旧队列里同批含「无截止原信 + 无截止再送」：原信保留、再送压掉
        subj_nq = "学生証更新手続きのご案内について"
        await _seed_mail_rows(conn, mid="queued-nodue-orig", received_at=t_dec, subject=subj_nq, kind="school", due=None)
        await _seed_mail_rows(conn, mid="queued-nodue-resend", received_at=t_dec, subject=f"【再送】{subj_nq}", kind="school", due=None)
        for qmid, qttl in (("queued-nodue-orig", subj_nq), ("queued-nodue-resend", f"【再送】{subj_nq}")):
            await conn.execute(
                """INSERT INTO shield_events (source, kind, dedupe_key, matter_key, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, window_until, occurred_at)
                   VALUES ('mail', 'school', $1, '', 'normal', 'queued', '', $2, $3, $4, $5, $5)""",
                f"mail:{qmid}", sealer.seal(qttl), sealer.seal("摘要"),
                sealer.seal(f'{{"message_id":"{qmid}","sender":"office@example.com"}}'),
                t_dec,
            )
        flushed_nq = await event_coalescer.flush_coalesced_queue(conn, sealer, now=t_dec + timedelta(minutes=20), force=True)
        nq_prompt = sealer.open(await conn.fetchval("SELECT content FROM nijika_inbox WHERE id = $1", flushed_nq["inbox_task_id"]))
        assert "queued-nodue-orig" in nq_prompt and "queued-nodue-resend" not in nq_prompt

        # 3) 同一学位记主题但截止日变更（12/11 -> 12/18）-> 绝不误吞
        r_new_due = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="waseda-due-changed",
            sender="office@example.com",
            domain="example.com",
            subject=subj_orig,
            summary="截止日延期至 12/18",
            mail_kind="deadline",
            due=date(2026, 12, 18),
            known_person=True,
            now=t_dec + timedelta(days=2),
        )
        assert r_new_due["deduplicated"] is False and r_new_due["woke_brain"] is True

        # 4) 升级前存量已排队的同事项两条 + 1 条独立事项一起 flush：仅压掉重复条，保留原条和独立条
        due_q = date(2026, 12, 27)
        subj_q = "研究倫理講習の受講確認手続きについて"
        subj_q_other = "健康診断証明書の発行スケジュールについて"
        await _seed_mail_rows(conn, mid="queued-dup-1", received_at=t_dec, subject=subj_q, kind="school", due=due_q)
        await _seed_mail_rows(conn, mid="queued-dup-2", received_at=t_dec, subject=f"【再送】{subj_q}", kind="deadline", due=due_q)
        await _seed_mail_rows(conn, mid="queued-indep-3", received_at=t_dec, subject=subj_q_other, kind="school", due=due_q)
        for qmid, qttl in (("queued-dup-1", subj_q), ("queued-dup-2", f"【再送】{subj_q}"), ("queued-indep-3", subj_q_other)):
            await conn.execute(
                """INSERT INTO shield_events (source, kind, dedupe_key, matter_key, tier, disposition, rule_key, title_sealed, summary_sealed, payload_sealed, window_until, occurred_at)
                   VALUES ('mail', 'school', $1, '', 'normal', 'queued', '', $2, $3, $4, $5, $5)""",
                f"mail:{qmid}", sealer.seal(qttl), sealer.seal("摘要"),
                sealer.seal(f'{{"message_id":"{qmid}","sender":"office@example.com"}}'),
                t_dec,
            )
        flushed_q = await event_coalescer.flush_coalesced_queue(conn, sealer, now=t_dec + timedelta(minutes=20), force=True)
        assert flushed_q["inbox_task_id"] is not None
        q_prompt = sealer.open(await conn.fetchval("SELECT content FROM nijika_inbox WHERE id = $1", flushed_q["inbox_task_id"]))
        assert "queued-dup-1" in q_prompt
        assert "queued-dup-2" not in q_prompt
        assert "queued-indep-3" in q_prompt
        assert await conn.fetchval("SELECT disposition FROM shield_events WHERE dedupe_key = 'mail:queued-dup-2'") == "auto_fixed"

        # 6) 并发同时进入同一手续两封不同 message_id 的邮件：按 matter_key 串行加锁，严格只入队 1 条，0 死锁
        due_conc = date(2026, 12, 22)
        subj_conc = "博士課程進学手続きに関するご案内"

        async def _ingest_conc(mid: str, subj: str, kind: str):
            async with pool.acquire() as c_in:
                return await event_coalescer.ingest_mail_signal(
                    c_in, sealer,
                    message_id=mid,
                    sender="office@example.com",
                    domain="example.com",
                    subject=subj,
                    summary="12/22 前提交",
                    mail_kind=kind,
                    due=due_conc,
                    known_person=True,
                    now=t_dec,
                )

        c_res1, c_res2 = await asyncio.gather(
            _ingest_conc("conc-mail-1", subj_conc, "school"),
            _ingest_conc("conc-mail-2", f"【再送】{subj_conc}", "deadline"),
        )
        assert sorted([c_res1["deduplicated"], c_res2["deduplicated"]]) == [False, True]

        # 7) 普通层级（非 urgent）邮件经 15 分钟合并队列 flush 后也带上稳定 subject_key/state_hash
        due_norm = date(2026, 12, 25)
        subj_norm = "図書館返却期限のご案内について"
        rn = await event_coalescer.ingest_mail_signal(
            conn, sealer,
            message_id="norm-mail-1",
            sender="lib@example.com",
            domain="example.com",
            subject=subj_norm,
            summary="请于 12/25 前归还",
            mail_kind="school",
            due=due_norm,
            known_person=False,
            now=t_dec,
        )
        assert rn["deduplicated"] is False and rn["disposition"] == "queued"
        flushed = await event_coalescer.flush_coalesced_queue(conn, sealer, now=t_dec + timedelta(minutes=20), force=True)
        assert flushed["inbox_task_id"] is not None
        norm_ctx = await conn.fetchval("SELECT payload->'context' FROM nijika_inbox WHERE id = $1", flushed["inbox_task_id"])
        import json as _json
        norm_ctx_d = _json.loads(norm_ctx) if isinstance(norm_ctx, str) else norm_ctx
        exp_norm_mk = event_coalescer.mail_matter_key("example.com", subj_norm, due_norm)
        assert norm_ctx_d.get("subject_key") == exp_norm_mk
        assert norm_ctx_d.get("state_hash") == exp_norm_mk

        # 8) 明确约定的待发心事（类似线上 concerns#130，next_look=12-08）正常送达且只发一次
        cid = await heart.add(conn, sealer, "self", "school:diploma-name-202703", "早稻田学位记姓名确认", why="12/11 截止")
        assert cid is not None
        fc_task = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="scheduled_job", job="follow_up",
            prompt="回看早稻田学位记心事", sender="schedule",
            context={"job": "follow_up", "slot": f"concern-{cid}-20261208", "concern_id": cid, "tell": True},
        )
    before_msgs = await pool.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'")
    await nijika_bridge.complete_task(
        pool, sealer, brain,
        {"task_id": fc_task, "status": "done", "reply": "早稻田学位记 12/11 截止，还剩三天，确认过了就告诉我一声。"},
    )
    after_msgs = await pool.fetchval("SELECT count(*) FROM chat_messages WHERE role = 'assistant'")
    assert after_msgs == before_msgs + 1


@pytest.mark.asyncio(loop_scope="session")
async def test_webpush_told_dedupe_apns_collapse_and_mixed_bracket_silent_sentinel(
    pool, clean, settings, monkeypatch
):
    """验证推送层与静默哨兵缺口：
    1) _push_told 重试/重放同 message_id：Web Push 与 APNs 各只发 1 次；
    2) notify.push 带 dedupe_key 首次失败释放 told，重试成功 1 次，再次重放 0 次；
    3) APNs alert 未显式传 collapse_id 时从 dedupe_key 派生稳定 collapse_id，防重试双弹；
    4) plain_chat.is_silent 识别混排括号「（不打扰)」（线上 her:1674 实证）且不误杀正常语句；
    5) push-sw.js 不再对所有带 tag 通知强开 renotify: !!d.tag。
    """
    sent_calls: list[str] = []
    fail_mode = {"fail": True}

    async with pool.acquire() as conn:
        await _register_fake_apns_endpoint(conn, token_kind="device", device_id="iphone-push-dedupe")
        await notify.subscribe(
            conn,
            {"endpoint": "https://push.test/sub/her-dedupe", "keys": {"p256dh": "k2", "auth": "a2"}},
            device="test-mac-chrome",
            actor="owner",
        )

    eff_settings = settings.model_copy(
        update={
            "vapid_public_key": "pub-test",
            "vapid_private_key": settings.seal_key,
            "vapid_subject": "https://hakoniwa.test",
        }
    )
    brain = _fake_brain(eff_settings)

    def _fake_send(_s, _sub, payload_str):
        sent_calls.append(payload_str)
        return 500 if fail_mode["fail"] else 201

    monkeypatch.setattr(notify, "_send", _fake_send)

    # 1) notify.push(dedupe_key=...) 失败可恢复 -> 成功一次 -> 重放 0 次
    r_fail = await notify.push(pool, eff_settings, template="her_message", tag="her-777", dedupe_key="her:777")
    assert r_fail["sent"] == 0 and len(sent_calls) == 1
    fail_mode["fail"] = False
    r_ok = await notify.push(pool, eff_settings, template="her_message", tag="her-777", dedupe_key="her:777")
    assert r_ok["sent"] == 1 and len(sent_calls) == 2
    r_dup = await notify.push(pool, eff_settings, template="her_message", tag="her-777", dedupe_key="her:777")
    assert r_dup["sent"] == 0 and r_dup.get("deduplicated") is True and len(sent_calls) == 2

    # 2) _push_told 重放同 message_id：Web Push 与 APNs 均只送 1 次
    told = {"thread_id": 64, "message_id": 888, "first": "提醒"}
    await nijika_bridge._push_told(pool, None, brain, told, template="her_message", text="早稻田学位记提醒")
    await nijika_bridge._push_told(pool, None, brain, told, template="her_message", text="早稻田学位记提醒")
    assert len(sent_calls) == 3  # 仅新增 1 次
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM push_deliveries WHERE dedupe_key LIKE 'her:888:%'") == 1

        # 3) APNs alert 无显式 collapse_id 时自动派生稳定且各不相同的 _apns_collapse_id（<= 64 字节）
        q = await apns.enqueue_for_active_endpoints(
            conn,
            push_type="alert",
            dedupe_key="decision:item-99",
            template_key="decision",
            title="箱庭",
            body="有件事等你确认",
        )
        q2 = await apns.enqueue_for_active_endpoints(
            conn,
            push_type="alert",
            dedupe_key="decision:item-100",
            template_key="decision",
            title="箱庭",
            body="另一件事等你确认",
        )
        assert q == 1 and q2 == 1
        row_p = await conn.fetchval("SELECT payload_json FROM push_deliveries WHERE dedupe_key LIKE 'decision:item-99:%'")
        row_p2 = await conn.fetchval("SELECT payload_json FROM push_deliveries WHERE dedupe_key LIKE 'decision:item-100:%'")
        import json as _json
        parsed_p = _json.loads(row_p) if isinstance(row_p, str) else row_p
        parsed_p2 = _json.loads(row_p2) if isinstance(row_p2, str) else row_p2
        cid1, cid2 = parsed_p.get("_apns_collapse_id"), parsed_p2.get("_apns_collapse_id")
        assert cid1 and cid2 and cid1 != cid2 and len(cid1) <= 64 and len(cid2) <= 64

        # 3b) webpush:* 去重占位绝不挤占 loop.py 每日中台预算（TOLD_DAILY_BUDGET=8）
        from hakoniwa import loop as loop_mod
        for idx in range(9):
            await conn.execute(
                "INSERT INTO told(key) VALUES ($1) ON CONFLICT (key) DO NOTHING",
                f"webpush:her:budget-{idx}",
            )
    fake_loop = SimpleNamespace(s=SimpleNamespace(timezone="Asia/Tokyo"))
    assert await loop_mod._reserve(pool, fake_loop, "event-urgent-budget-check", True) == "reserved"

    # 3c) 部分订阅成功 + 后续订阅抛异常时不得释放 told 占位（防已收到设备重弹）；发送前被 CancelledError 取消时必须释放
    async with pool.acquire() as conn:
        await notify.subscribe(
            conn,
            {"endpoint": "https://push.test/sub/her-dedupe-b", "keys": {"p256dh": "k3", "auth": "a3"}},
            device="test-second-browser",
            actor="owner",
        )
    sub_hits: list[str] = []

    def _partial_fail(_s, sub, _payload):
        sub_hits.append(sub["endpoint"])
        if len(sub_hits) == 1:
            return 201
        raise OSError("network reset on sub B")

    monkeypatch.setattr(notify, "_send", _partial_fail)
    with pytest.raises(OSError):
        await notify.push(pool, eff_settings, template="her_message", tag="her-partial", dedupe_key="her:partial-1")
    # 重试必须命中去重，绝不给 sub A 重发第二遍
    r_after_partial = await notify.push(pool, eff_settings, template="her_message", tag="her-partial", dedupe_key="her:partial-1")
    assert r_after_partial.get("deduplicated") is True and len(sub_hits) == 2

    # 发送前（尚未进入线程发包）被 CancelledError 取消：占位必须释放，恢复后可正常发出 1 次
    async def _cancel_before_vapid(_conn, _sealer=None):
        raise asyncio.CancelledError()

    monkeypatch.setattr(notify, "get_db_vapid", _cancel_before_vapid)
    unconfigured_settings = settings.model_copy(update={"vapid_public_key": "", "vapid_subject": ""})
    with pytest.raises(asyncio.CancelledError):
        await notify.push(pool, unconfigured_settings, template="her_message", tag="her-cancel-pre", dedupe_key="her:cancel-pre")
    monkeypatch.setattr(notify, "_send", _fake_send)
    r_after_pre_cancel = await notify.push(pool, eff_settings, template="her_message", tag="her-cancel-pre", dedupe_key="her:cancel-pre")
    assert r_after_pre_cancel["sent"] >= 1

    # 已进入线程发送中（结果未知）被 CancelledError 取消：保留占位防后台线程成功后二次重弹
    def _cancel_mid_flight(_s, _sub, _payload):
        raise asyncio.CancelledError()

    monkeypatch.setattr(notify, "_send", _cancel_mid_flight)
    with pytest.raises(asyncio.CancelledError):
        await notify.push(pool, eff_settings, template="her_message", tag="her-cancel-mid", dedupe_key="her:cancel-mid")
    monkeypatch.setattr(notify, "_send", _fake_send)
    r_after_mid_cancel = await notify.push(pool, eff_settings, template="her_message", tag="her-cancel-mid", dedupe_key="her:cancel-mid")
    assert r_after_mid_cancel.get("deduplicated") is True

    # 4) 混排括号静默哨兵（线上 her:1674 实证）
    assert plain_chat.is_silent("（不打扰)") is True
    assert plain_chat.is_silent("(不打扰）") is True
    assert plain_chat.is_silent("（静默)") is True
    assert plain_chat.is_silent("就不打扰你休息啦") is False
    assert plain_chat.is_silent("早稻田学位记 12/11 截止，不打扰你了记得看") is False

    # 5) push-sw.js 不再强开 renotify: !!d.tag
    sw_src = (Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "push-sw.js").read_text(encoding="utf-8")
    assert "renotify: !!d.tag" not in sw_src
    assert "Boolean(d.renotify)" in sw_src
