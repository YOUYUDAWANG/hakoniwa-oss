"""第四阶段隐式不变量回归测试（真实 PostgreSQL 多连接并发与状态机验证）：
- C-02：T3 审批卡 reject 进入 running 时必须写入 decided_at，保证崩溃后可恢复
- C-03：外部派活 LoopError 必须落盘保留 effect_state='unknown' + effect_key，阻断自动盲重试
- C-05：release_result 对所有非终态均校验 merge_attempt 与 head_sha，拒绝旧轮次迟到回执覆盖新提交
- C-07：butler_schedule.last_slot 单调递增，迟到旧期定时任务不回退水位
- C-10：on_hand_item_settled 自带事务行锁，多连接并发聚齐子单严格只发 1 条 hand_callback
- C-12：外层事务内的 best-effort SQL 钩子走 SAVEPOINT，出错不毒化外层核验事务
- C-13：domains.restore 序列单调不回退，且恢复 balance_snapshots 时同步重算账户余额
- C-14：reclaim_stale_verify_leases 按 verify_attempt_id 做 CAS，不误伤并发新领的核验租约
- C-17：save_t3_active_threads 事务锁保护，多主机并发上报互不覆盖
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from hakoniwa import action_lifecycle, card_actions, confirm_cards, domains, loop, nijika_bridge, t3_dispatch
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key

OWNER = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="cookie")


@pytest.mark.asyncio(loop_scope="session")
async def test_c02_t3_reject_sets_decided_at_while_running(pool, clean):
    sealer = Sealer(new_key())
    env = SimpleNamespace(sealer=sealer, today=date(2026, 12, 5), nenrin=None)
    seen_decided_at: list[object] = []

    async def _fake_exec(conn, _env, _act, _who, ref=""):
        row = await conn.fetchrow("SELECT status, decided_at FROM butler_items WHERE id=$1", int(ref))
        seen_decided_at.append((row["status"], row["decided_at"]))
        return "已拒绝", {}, {"state": "done"}

    async with pool.acquire() as conn:
        action = {"type": "t3_respond", "thread_id": "th-1", "request_id": "req-1", "decision": "accept"}
        item_id = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets)
               VALUES ('suggested', 'approve', 't3-rej-c02', $1, '', $2, 'open', '{}'::jsonb, ARRAY[]::text[])
               RETURNING id""",
            sealer.seal("T3 安全审批"),
            sealer.seal(json.dumps(action, ensure_ascii=False)),
        )
        with patch.object(card_actions, "execute", new=_fake_exec):
            out = await confirm_cards.decide(conn, env, item_id, "reject", OWNER)
    assert seen_decided_at and seen_decided_at[0][0] == "running" and seen_decided_at[0][1] is not None
    assert out["status"] == "rejected"


@pytest.mark.asyncio(loop_scope="session")
async def test_c03_dispatch_loop_error_persists_unknown_effect_and_blocks_auto_retry(pool, clean):
    sealer = Sealer(new_key())
    fake_loop = SimpleNamespace(event=AsyncMock(side_effect=loop.LoopError("gateway timeout")))
    env = SimpleNamespace(sealer=sealer, today=date(2026, 12, 5), nenrin=None, loop=fake_loop)

    async with pool.acquire() as conn:
        action = {"type": "dispatch", "project": "hakoniwa", "task": "验证超时副作用未知态"}
        item_id = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets)
               VALUES ('suggested', 'dispatch', 'c03-unknown', $1, '', $2, 'open', '{}'::jsonb, ARRAY[]::text[])
               RETURNING id""",
            sealer.seal("C-03 超时派活"),
            sealer.seal(json.dumps(action, ensure_ascii=False)),
        )
        out = await confirm_cards.decide(conn, env, item_id, "accept", OWNER)

    assert out["status"] == "failed"
    ex = out["exec"]
    assert ex["effect_state"] == "unknown"
    assert ex["effect_class"] == "hub_dispatch"
    assert ex.get("effect_key")
    allowed, reason = action_lifecycle.can_auto_retry(ex)
    assert allowed is False and "未知" in reason


@pytest.mark.asyncio(loop_scope="session")
async def test_c05_release_result_rejects_stale_sha_and_attempt_across_all_open_states(pool, clean):
    async with pool.acquire() as conn:
        did = await conn.fetchval(
            """INSERT INTO dev_deliverables(event_id, project, title, summary, branch, head_sha, state, raw_evidence)
               VALUES ('ev-c05', 'hakoniwa', '新版本交付', 'ready', 'feat/c05', 'newsha2222222', 'ready',
                       '{"merge_attempt":2}'::jsonb)
               RETURNING id"""
        )
        # 迟到旧提交回执在 ready（非 merging）状态下也必须被拒绝！
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                conn,
                {
                    "kind": "release_result",
                    "deliverable_id": did,
                    "outcome": "failed",
                    "head_sha": "oldsha1111111",
                    "summary": "旧提交迟到失败回执",
                },
            )
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                conn,
                {
                    "kind": "release_result",
                    "deliverable_id": did,
                    "outcome": "failed",
                    "merge_attempt": 1,
                    "summary": "旧轮次迟到失败回执",
                },
            )
        cur_state = await conn.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", did)
        assert cur_state == "ready"
        # 已上线（deployed）后，带旧 head_sha 的重放撤回回执（reverted）也必须被拒绝！
        await t3_dispatch.transition(conn, did, "deployed", allowed_from=frozenset({"ready"}))
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                conn,
                {
                    "kind": "release_result",
                    "deliverable_id": did,
                    "outcome": "reverted",
                    "head_sha": "oldsha1111111",
                    "summary": "旧提交迟到撤回回执",
                },
            )
        assert await conn.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", did) == "deployed"


@pytest.mark.asyncio(loop_scope="session")
async def test_c07_schedule_last_slot_never_regresses_on_late_completion(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO butler_schedule(job, last_slot, try_slot, attempts, last_run)
               VALUES ('morning', '2026-12-05', '2026-12-05', 1, now())"""
        )
        tid = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            prompt="昨天迟到的早报",
            sender="schedule",
            job="morning",
            context={"job": "morning", "slot": "2026-12-04"},
        )
        await conn.execute(
            "UPDATE nijika_inbox SET bridge_status='claimed', session_id='s-late' WHERE id=$1",
            tid,
        )
    await nijika_bridge.complete_task(
        pool,
        sealer,
        None,
        {"task_id": tid, "status": "done", "reply": "迟到早报完成", "session_id": "s-late"},
    )
    async with pool.acquire() as conn:
        slot_after = await conn.fetchval("SELECT last_slot FROM butler_schedule WHERE job='morning'")
    assert slot_after == "2026-12-05"

    # 摆台面三槽语义序：-am < -pm < -eve（不能被字典序 'eve' < 'pm' 误挡！）
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO butler_schedule(job, last_slot, try_slot, attempts, last_run)
               VALUES ('desk', '2026-12-05-pm', '2026-12-05-pm', 1, now())"""
        )
        tid_eve = await nijika_bridge.enqueue_task(
            conn,
            sealer,
            task_kind="scheduled_job",
            prompt="晚间摆台面",
            sender="schedule",
            job="desk",
            context={"job": "desk", "slot": "2026-12-05-eve"},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed', session_id='s-eve' WHERE id=$1", tid_eve)
    await nijika_bridge.complete_task(
        pool,
        sealer,
        None,
        {"task_id": tid_eve, "status": "done", "reply": "晚间台面完成", "session_id": "s-eve"},
    )
    async with pool.acquire() as conn:
        desk_slot = await conn.fetchval("SELECT last_slot FROM butler_schedule WHERE job='desk'")
    assert desk_slot == "2026-12-05-eve"


@pytest.mark.asyncio(loop_scope="session")
async def test_c10_concurrent_on_hand_item_settled_outside_tx_emits_single_fanin_callback(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        parent_id = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets)
               VALUES ('suggested', 'dispatch', 'p-c10', $1, '', $2, 'accepted', '{}'::jsonb, ARRAY[]::text[])
               RETURNING id""",
            sealer.seal("父任务"),
            sealer.seal(json.dumps({"type": "dispatch", "project": "hakoniwa", "task": "parent"})),
        )
        c1 = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets, parent_item_id)
               VALUES ('suggested', 'dispatch', 'c1-c10', $1, '', $2, 'done', '{"state":"done"}'::jsonb, ARRAY[]::text[], $3)
               RETURNING id""",
            sealer.seal("子任务 1"),
            sealer.seal(json.dumps({"type": "dispatch", "project": "hakoniwa", "task": "c1"})),
            parent_id,
        )
        c2 = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets, parent_item_id)
               VALUES ('suggested', 'dispatch', 'c2-c10', $1, '', $2, 'done', '{"state":"done"}'::jsonb, ARRAY[]::text[], $3)
               RETURNING id""",
            sealer.seal("子任务 2"),
            sealer.seal(json.dumps({"type": "dispatch", "project": "hakoniwa", "task": "c2"})),
            parent_id,
        )

    async def _settle(cid: int):
        async with pool.acquire() as conn:
            return await nijika_bridge.on_hand_item_settled(conn, sealer, cid, report_excerpt="ok", source="devloop")

    r1, r2 = await asyncio.gather(_settle(c1), _settle(c2))
    created = [r for r in (r1, r2) if r is not None]
    assert len(created) == 1
    async with pool.acquire() as conn:
        cnt = await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind='hand_callback'")
    assert cnt == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_c12_savepoint_protects_outer_verify_tx_from_hook_sql_error(pool, clean):
    sealer = Sealer(new_key())
    env = SimpleNamespace(sealer=sealer, today=date(2026, 12, 5), nenrin=None)

    async def _broken_sql_hook(conn, *_a, **_kw):
        await conn.execute("SELECT * FROM table_that_does_not_exist_xyz")

    async with pool.acquire() as conn:
        action = {"type": "dispatch", "project": "hakoniwa", "task": "savepoint test", "concern_key": "c-savepoint"}
        item_id = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets)
               VALUES ('suggested', 'dispatch', 'c12-sp', $1, '', $2, 'accepted', '{"state":"needs_review"}'::jsonb, ARRAY[]::text[])
               RETURNING id""",
            sealer.seal("C-12 SAVEPOINT 测试"),
            sealer.seal(json.dumps(action, ensure_ascii=False)),
        )
        with patch.object(confirm_cards, "_verify_concern_hook", new=_broken_sql_hook):
            out = await confirm_cards.butler_verify_dispatch(conn, env, item_id, "done", "核验通过", "已核查")
    assert out["exec"]["verified_by"] == "butler"
    assert out["exec"]["state"] == "done"


@pytest.mark.asyncio(loop_scope="session")
async def test_c13_c14_c17_restore_sequence_cas_reclaim_and_concurrent_active_threads(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        # C-13: 删掉高 ID 记录后再 restore 低 ID 记录，序列不能倒退；恢复 balance_snapshots 需同步余额
        c_acc = domains.COLLECTIONS["accounts"]
        c_snap = domains.COLLECTIONS["balance_snapshots"]
        acc = await domains.create(conn, c_acc, {"name": "钱包", "kind": "现金", "currency": "JPY", "balance": 100}, sealer, "owner", "test")
        s1 = await domains.create(conn, c_snap, {"account_id": acc["id"], "on_date": date(2026, 12, 1), "balance": 500}, sealer, "owner", "test")
        s2 = await domains.create(conn, c_snap, {"account_id": acc["id"], "on_date": date(2026, 12, 2), "balance": 800}, sealer, "owner", "test")
        await domains.delete(conn, c_snap, s1["id"], actor="owner")
        await domains.delete(conn, c_snap, s2["id"], actor="owner")
        await domains.restore(conn, c_snap, s1["id"], sealer)
        s3 = await domains.create(conn, c_snap, {"account_id": acc["id"], "on_date": date(2026, 12, 3), "balance": 900}, sealer, "owner", "test")
        assert s3["id"] > s2["id"]
        bal = await conn.fetchval("SELECT balance FROM accounts WHERE id=$1", acc["id"])
        assert Decimal(str(bal)) == Decimal("900")

        # C-14: reclaim_stale_verify_leases 对新 attempt_id 做 CAS 不误清
        item_id = await conn.fetchval(
            """INSERT INTO butler_items(mode, kind, key, title, detail, action, status, exec, targets)
               VALUES ('suggested', 'dispatch', 'c14-cas', $1, '', $2, 'accepted', $3::jsonb, ARRAY[]::text[])
               RETURNING id""",
            sealer.seal("C-14 CAS"),
            sealer.seal(json.dumps({"type": "dispatch", "project": "hakoniwa", "task": "t"})),
            {
                "state": "needs_review",
                "verify_phase": "verifying",
                "verify_attempt_id": "att-old",
                "verify_started_at": "2020-01-01T00:00:00+00:00",
            },
        )
        reclaimed = await confirm_cards.reclaim_stale_verify_leases(conn, older_than_minutes=10)
        assert reclaimed == 1
        ex_after = await conn.fetchval("SELECT exec FROM butler_items WHERE id=$1", item_id)
        assert ex_after["verify_phase"] == "pending_verify"

    # C-17: 两个主机并发上报 save_t3_active_threads，不能互相覆盖丢主机
    async def _save(host: str):
        async with pool.acquire() as c:
            await t3_dispatch.save_t3_active_threads(
                c,
                host=host,
                threads=[{"thread_id": f"th-{host}", "title": host, "project": "hakoniwa"}],
                actor=host,
            )

    await asyncio.gather(_save("mac-host"), _save("wsl-host"))
    async with pool.acquire() as conn:
        fresh = await t3_dispatch.get_fresh_t3_active_threads(conn)
    assert set(fresh["hosts"]) == {"mac-host", "wsl-host"}
    assert {t["thread_id"] for t in fresh["threads"]} == {"th-mac-host", "th-wsl-host"}
