"""等虹夏回话（2026-11-15 查聊天失败率）。

11-14 08:13 起的 24 小时里，他自己发的 12 轮有 7 轮没成：
- 3 轮从入队起满 300 秒就被判超时（其中一轮在队里排了 3 分 37 秒，真正开始干活 83 秒就被掐）；
- 2 轮是评测脚本往线上常驻进程发不带任务号的打断，把他正在等的那一轮掐了；
- 这些被掐的都写成了「用户停下了这一轮」，可他一次都没点停止（cancel_requested 全是 false）。
用户 2026-11-08：上限只防失控、不当预算（年轮 ref）。"""

from __future__ import annotations

import asyncio
import importlib.util
import types
from pathlib import Path

import pytest

from hakoniwa import nijika_bridge
from hakoniwa.seal import Sealer


async def _chat(conn, sealer, *, claimed: bool) -> tuple[int, int]:
    rid = await conn.fetchval("INSERT INTO butler_runs(job, trigger, model, input, status) VALUES ('ask', 'owner', 'hermes-nijika', '', 'running') RETURNING id")
    tid = await nijika_bridge.enqueue_task(conn, sealer, task_kind="user_chat", prompt="歌词是错的", run_id=rid)
    if claimed:
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid)
    return rid, tid


@pytest.mark.asyncio(loop_scope="session")
async def test_queueing_does_not_eat_into_the_working_time(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        _, tid = await _chat(c, sealer, claimed=True)
        # 排队排了 4 分钟才领走、刚开始干活：不算超时（原来从入队起满 300 秒就掐）
        await c.execute("UPDATE nijika_inbox SET created_at = now() - interval '4 minutes', claimed_at = now(), updated_at = now() WHERE id=$1", tid)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(nijika_bridge.watch_task(pool, tid, poll=0.05), timeout=0.4)
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", tid)
    assert await asyncio.wait_for(nijika_bridge.watch_task(pool, tid, poll=0.05), timeout=2) == "done"


@pytest.mark.asyncio(loop_scope="session")
async def test_gives_up_only_on_legacy_stall_or_queue_timeout_and_preserves_long_leased_runs(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        _, stalled = await _chat(c, sealer, claimed=True)
        await c.execute("UPDATE nijika_inbox SET claimed_at = now() - make_interval(secs => $2), updated_at = now() - make_interval(secs => $2) WHERE id=$1", stalled, nijika_bridge.BRIDGE_STALL_SEC + 60)
        _, busy = await _chat(c, sealer, claimed=True)   # 跑了 45 分钟，且持续续租（lease_expires_at > now）：绝不因固定总时长被误杀
        await c.execute("UPDATE nijika_inbox SET claimed_at = now() - interval '45 minutes', updated_at = now() - interval '5 seconds', claimed_by_boot='boot-long', lease_expires_at=now() + interval '60 seconds' WHERE id=$1", busy)
        _, queued = await _chat(c, sealer, claimed=False)
        await c.execute("UPDATE nijika_inbox SET created_at = now() - interval '16 minutes', updated_at = now() - interval '16 minutes' WHERE id=$1", queued)
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() WHERE id = 1")   # 她在线：排了 16 分钟没人领才算
    w = lambda tid: asyncio.wait_for(nijika_bridge.watch_task(pool, tid, poll=0.05), timeout=2)
    assert await w(stalled) == "stalled"
    assert await w(queued) == "queue_timeout"
    with pytest.raises(TimeoutError):
        await w(busy)
    stats = await nijika_bridge.reap_expired_inbox_leases(pool, sealer)
    assert stats["requeued"] == 1 and stats["queue_timed_out"] == 1 and stats["side_effect_unknown"] == 0
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", busy) == "claimed"
        assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", stalled) == "pending"
        assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", queued) == "error"


@pytest.mark.asyncio(loop_scope="session")
async def test_queued_words_wait_for_her_while_she_is_offline(pool, clean, settings):
    """计划阶段 2.4（用户 2026-11-15：「4 去掉 显示不在线」）：家里离线时话排着等她，不按 15 分钟排队超时判失败；
    离线超过两天还没回来才算没人接。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        _, queued = await _chat(c, sealer, claimed=False)
        await c.execute("UPDATE nijika_inbox SET created_at = now() - interval '40 minutes' WHERE id=$1", queued)
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '35 minutes' WHERE id = 1")
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(nijika_bridge.watch_task(pool, queued, poll=0.05), timeout=1)
    got = await asyncio.wait_for(nijika_bridge.watch_task(pool, queued, poll=0.05, offline_hold=60), timeout=2)
    assert got == "queue_timeout"


@pytest.mark.asyncio(loop_scope="session")
async def test_only_real_progress_counts_not_heartbeats(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid, tid = await _chat(c, sealer, claimed=True)
        await c.execute("UPDATE nijika_inbox SET updated_at = now() - interval '3 minutes' WHERE id=$1", tid)
    await nijika_bridge.apply_progress(pool, None, {"task_id": tid, "run_id": rid, "phase": "thinking", "text_delta": ""})   # 心跳
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT now() - updated_at > interval '2 minutes' FROM nijika_inbox WHERE id=$1", tid)
    await nijika_bridge.apply_progress(pool, None, {"task_id": tid, "run_id": rid, "phase": "tool", "tool_start": {"tool": "mcp__alife__hakoniwa_list"}})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT now() - updated_at < interval '5 seconds' FROM nijika_inbox WHERE id=$1", tid)


@pytest.mark.asyncio(loop_scope="session")
async def test_cancelled_by_someone_else_is_not_written_as_the_user_stopping(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid, tid = await _chat(c, sealer, claimed=True)
        mine, mine_tid = await _chat(c, sealer, claimed=True)
        await c.execute("UPDATE butler_runs SET cancel_requested = true WHERE id=$1", mine)
    await nijika_bridge.complete_task(pool, sealer, None, {"task_id": tid, "run_id": rid, "status": "cancelled", "reply": ""})
    await nijika_bridge.complete_task(pool, sealer, None, {"task_id": mine_tid, "run_id": mine, "status": "cancelled", "reply": ""})
    async with pool.acquire() as c:
        other = await c.fetchrow("SELECT status, error FROM butler_runs WHERE id=$1", rid)
        own = await c.fetchrow("SELECT status, error FROM butler_runs WHERE id=$1", mine)
    assert other["status"] == "failed" and "不是你点的停止" in other["error"]
    assert own["status"] == "cancelled" and own["error"] == "用户停下了这一轮"


async def test_daemon_ignores_interrupts_without_a_task_id():
    """评测脚本「清场」发的不带任务号的打断，不再掐正在跑的真实对话；带着任务号的照常停。"""
    path = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_daemon_interrupt_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    hit: list[str] = []
    sent: list[dict] = []

    async def write(_w, obj):
        sent.append(obj)

    me = types.SimpleNamespace(
        active_chat_task_id=314, active_bg_task_id=None, bg_agent=None, agent="chat-agent", active_task_id=314,
        _interrupted_tasks=set(), _cancelled_before_start=set(),
        _interrupt_agent=lambda a: hit.append(a), _write_jsonl=write,
    )
    me._task_agent = types.MethodType(mod.NijikaHermesDaemon._task_agent, me)
    await mod.NijikaHermesDaemon._handle_interrupt(me, None, {"cmd": "interrupt"})
    assert hit == [] and sent[-1]["ok"] is False
    await mod.NijikaHermesDaemon._handle_interrupt(me, None, {"cmd": "interrupt", "task_id": 314})
    assert hit == ["chat-agent"] and sent[-1]["matched"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_pulse_tells_her_todays_agenda_and_what_expires_soon(pool, clean, settings):
    """回归（2026-11-15 查聊天慢）：[实时脉搏] 里没有今天的日程和快到期的事，问一句「今天有什么」她就翻一圈工具。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from hakoniwa import living_desk
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 15, 8, 1, tzinfo=ZoneInfo("Asia/Tokyo"))
    living_desk._renewal_cache.update(day=now.date(), at=0.0, items=[{"name": "ChatGPT Team", "entity_id": 701, "renews_on": "2026-11-16", "days_left": 1}])
    async with pool.acquire() as c:
        empty = await nijika_bridge._build_pulse_header(c, sealer, now_dt=now)
        assert "今天日程：" not in empty and "ChatGPT Team 明天续费" in empty
        assert "沿用上次记录，尚未重新核实" in empty
        await c.execute("INSERT INTO manual_subscriptions(service, amount, currency, period, next_renewal) VALUES ('谷歌 20X Ultra', 420, 'CNY', 'month', '2026-11-17')")
        await c.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, location, start_at, end_at, all_day)
               VALUES ('local:p1', 'local', 'local', 'p1', 'confirmed', $1, '', $2, $3, false)""",
            sealer.seal("场贩取货"), datetime(2026, 11, 15, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo")), datetime(2026, 11, 15, 13, 0, tzinfo=ZoneInfo("Asia/Tokyo")))
        pulse = await nijika_bridge._build_pulse_header(c, sealer, now_dt=now)
    assert pulse.startswith("[实时脉搏] 2026-11-15")
    assert "谷歌 20X Ultra 后天扣费" in pulse
    assert "12:00 场贩取货" in pulse
    living_desk._renewal_cache.update(day=None, at=0.0, items=[])
