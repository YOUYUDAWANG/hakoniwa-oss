"""真实 PostgreSQL 并发、锁序、终态保护、隔离、崩溃恢复与事务一致性实证测试。

运行方式（独立临时测试库，绝不触碰生产库）：
    HAKONIWA_TEST_DATABASE_URL="postgresql://hakoniwa:hakoniwa_test_pw@127.0.0.1:15488/hakoniwa_test" \
        .venv/bin/python -m pytest tests/property/test_prop_pg_concurrency_and_invariants.py -v
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest

from hakoniwa import auth, chat_scope, domains, t3_dispatch
from hakoniwa.brain import schedule as brain_schedule
from hakoniwa.seal import Sealer, new_key

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_pg_schedule_claim_concurrent_single_winner(clean, pool):
    """不变量（崩溃恢复与防重入）：多连接并发抢占同一 (job, slot)，严格只有 1 个成功。"""
    now = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
    barrier = asyncio.Event()

    async def _try_claim():
        await barrier.wait()
        async with pool.acquire() as conn, conn.transaction():
            return await brain_schedule._claim(conn, "morning", "2026-12-06", now)

    tasks = [asyncio.create_task(_try_claim()) for _ in range(4)]
    await asyncio.sleep(0.02)
    barrier.set()
    results = await asyncio.gather(*tasks)

    assert results.count(True) == 1, f"并发抢占出现多次成功或全部失败: {results}"
    async with pool.acquire() as conn:
        attempts = await conn.fetchval("SELECT attempts FROM butler_schedule WHERE job='morning'")
    assert attempts == 1


async def test_pg_events_skip_locked_concurrent_disjoint_consumption(clean, pool):
    """不变量（并发消费零重复）：4 个并发消费者通过 FOR UPDATE SKIP LOCKED 拉取事件，严格零重复、无遗漏。"""
    now = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        for i in range(12):
            await conn.execute(
                """INSERT INTO events(source, kind, external_id, hash, occurred_at, actor, title, payload, status)
                   VALUES ('test', 'ping', $1, $2, $3, 'pbt', 't', '{}', 'new')""",
                f"ext-{i}",
                f"hash-{i}",
                now,
            )

    async def _worker() -> list[int]:
        claimed: list[int] = []
        while True:
            async with pool.acquire() as conn, conn.transaction():
                rows = await conn.fetch(
                    """SELECT id FROM events
                       WHERE status='new'
                       ORDER BY id ASC
                       FOR UPDATE SKIP LOCKED
                       LIMIT 3"""
                )
                if not rows:
                    break
                ids = [int(r["id"]) for r in rows]
                await conn.execute("UPDATE events SET status='done' WHERE id = ANY($1::bigint[])", ids)
                claimed.extend(ids)
            await asyncio.sleep(0.005)
        return claimed

    per_worker = await asyncio.gather(*(_worker() for _ in range(4)))
    flat = [x for batch in per_worker for x in batch]
    assert len(flat) == 12, f"期望消费 12 条，实际 {len(flat)}"
    assert len(set(flat)) == 12, f"出现重复消费: {per_worker}"


async def test_pg_chat_scope_bidirectional_isolation_real_db(clean, pool):
    """不变量（实库会话隐私双向隔离）：无 scope 请求不可续接带页面 scope 的旧线程，反之亦然。"""
    sealer = Sealer(new_key())
    scope_mail = {"area": "mail", "object": "msg-99"}
    scope_other = {"area": "mail", "object": "msg-100"}
    async with pool.acquire() as conn:
        tid_scoped = await conn.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, status, input, request_context)
               VALUES ('chat', 'web', 'hermes-nijika', 'done', $1, $2) RETURNING id""",
            sealer.seal("私密邮件提问"),
            sealer.seal(json.dumps({"chat_scope": scope_mail}, ensure_ascii=False)),
        )
        tid_plain = await conn.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, status, input, request_context)
               VALUES ('chat', 'web', 'hermes-nijika', 'done', $1, $2) RETURNING id""",
            sealer.seal("主聊提问"),
            sealer.seal(json.dumps({}, ensure_ascii=False)),
        )
        assert await chat_scope.scoped_parent(conn, sealer, tid_scoped, scope_mail) == tid_scoped
        assert await chat_scope.scoped_parent(conn, sealer, tid_plain, None) == tid_plain
        assert await chat_scope.scoped_parent(conn, sealer, tid_plain, scope_mail) is None
        assert await chat_scope.scoped_parent(conn, sealer, tid_scoped, None) is None
        assert await chat_scope.scoped_parent(conn, sealer, tid_scoped, scope_other) is None


async def test_pg_deliverable_deployed_terminal_state_is_immutable(clean, pool):
    """不变量（状态机终态保护 C-04）：已上线（deployed）交付单无论调用方是否漏传 allowed_from，
    均不可被迟到失败/巡检倒写回 ready 或 failed！"""
    async with pool.acquire() as conn:
        did = await conn.fetchval(
            """INSERT INTO dev_deliverables(event_id, project, branch, title, state, head_sha, raw_evidence)
               VALUES ('ev-pbt-1', 'hakoniwa', 'feat/pbt', 'test', 'ready', 'sha111', '{}'::jsonb)
               RETURNING id"""
        )
        await t3_dispatch.transition(
            conn,
            int(did),
            "deployed",
            allowed_from=t3_dispatch.OPEN_STATES,
            deployed_sha="orig111",
            summary="release succeeded",
        )
        # 1) 带 OPEN_STATES 的迟到失败被拒
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.transition(
                conn,
                int(did),
                "failed",
                allowed_from=t3_dispatch.OPEN_STATES,
            )
        # 2) 漏传 allowed_from=None 的巡检/回滚路径同样不可覆写终态 deployed（含同状态字段覆写）！
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.transition(conn, int(did), "ready")
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.transition(conn, int(did), "failed")
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.transition(conn, int(did), "deployed", deployed_sha="deadbeef", summary="tampered")
        row_after = await conn.fetchrow("SELECT state, deployed_sha, summary FROM dev_deliverables WHERE id=$1", int(did))
        assert row_after["state"] == "deployed"
        assert row_after["deployed_sha"] == "orig111"
        assert row_after["summary"] == "release succeeded"


async def test_pg_sweep_stalled_dispatches_skips_concurrently_deployed_without_aborting(clean, pool, monkeypatch):
    """不变量（Grok 4.7 Blocking #5）：巡检一批停滞单时，若其中一单被并发推进到 deployed，
    sweep_stalled_dispatches 必须跳过冲突单并继续完成后续停滞单处理，绝不中断整轮巡检。"""
    from datetime import timedelta

    old_ts = datetime.now(timezone.utc) - timedelta(hours=3)
    async with pool.acquire() as conn:
        did_raced = await conn.fetchval(
            """INSERT INTO dev_deliverables(event_id, project, branch, title, state, head_sha, raw_evidence, created_at, updated_at)
               VALUES ('ev-sweep-1', 'hakoniwa', 'feat/raced', 'raced', 'merging', 'sha1', '{}'::jsonb, $1, $1)
               RETURNING id""",
            old_ts,
        )
        did_stalled = await conn.fetchval(
            """INSERT INTO dev_deliverables(event_id, project, branch, title, state, head_sha, raw_evidence, created_at, updated_at)
               VALUES ('ev-sweep-2', 'hakoniwa', 'feat/stalled', 'stalled', 'merging', 'sha2', '{}'::jsonb, $1, $1)
               RETURNING id""",
            old_ts,
        )

    real_transition = t3_dispatch.transition
    raced_once = False

    async def _raced_transition(conn, deliverable_id, to_state, **kwargs):
        nonlocal raced_once
        if int(deliverable_id) == int(did_raced) and not raced_once:
            raced_once = True
            # 模拟巡检读出候选行后、写库前，真实合并回执抢先落盘为 deployed
            await real_transition(conn, int(did_raced), "deployed", allowed_from=t3_dispatch.OPEN_STATES, deployed_sha="real123")
        return await real_transition(conn, deliverable_id, to_state, **kwargs)

    monkeypatch.setattr(t3_dispatch, "transition", _raced_transition)

    async def _noop_sync(*args, **kwargs):
        return None

    monkeypatch.setattr(t3_dispatch, "_sync_linked_item", _noop_sync)

    async with pool.acquire() as conn:
        counts = await t3_dispatch.sweep_stalled_dispatches(conn, sealer=Sealer(new_key()), loop_client=None)
        st_raced = await conn.fetchrow("SELECT state, deployed_sha FROM dev_deliverables WHERE id=$1", int(did_raced))
        st_stalled = await conn.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", int(did_stalled))

    assert st_raced["state"] == "deployed" and st_raced["deployed_sha"] == "real123"
    assert st_stalled == "failed"
    assert counts["failed"] == 1


async def test_pg_domains_create_rollback_leaves_zero_rows_and_history(clean, pool):
    """不变量（事务原子性）：外层事务回滚时，domains.create 写入的业务行与 row_history 必须一起原子回滚。"""
    sealer = Sealer(new_key())
    c = domains.get_collection("goals")
    async with pool.acquire() as conn:
        with pytest.raises(RuntimeError, match="forced rollback"):
            async with conn.transaction():
                await domains.create(
                    conn, c, {"title": "回滚目标测试", "status": "进行中"}, sealer, "owner:test", "test"
                )
                raise RuntimeError("forced rollback")
        cnt_goals = await conn.fetchval("SELECT count(*) FROM goals WHERE title='回滚目标测试'")
        cnt_hist = await conn.fetchval("SELECT count(*) FROM row_history WHERE tbl='goals'")
    assert cnt_goals == 0 and cnt_hist == 0


async def test_pg_auth_key_scope_attenuation_in_real_db(clean, pool, settings):
    """不变量（实库权限收窄）：仅持 read 作用域的真实 api_key 通过 Authenticator 解析后，绝不可访问高敏资源。"""
    async with pool.acquire() as conn:
        raw_key = await auth.create_key(conn, "pbt-readonly", ["read"])
    authenticator = auth.Authenticator(pool, settings)
    who = await authenticator.principal({"authorization": f"Bearer {raw_key}"}, "127.0.0.1", {})
    assert who.kind == "key" and who.key_id is not None
    assert who.can("read") is True
    for forbidden in ("secrets", "mail", "write", "sealed_data", "butler_turn", "mail_draft", "gdrive", "books"):
        assert auth.allows(who, forbidden) is False, f"只读 key 越权命中 {forbidden}"
