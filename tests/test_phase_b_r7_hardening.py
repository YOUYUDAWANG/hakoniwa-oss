"""Phase B R7 生产级红队全门禁集成测试（R7-01 .. R7-10）。

严格覆盖 R6 独立复审提出的全部 4 项 P0、5 项 P1 与 1 项 P2：
- R7-01 (P0-01): 同项目两项独立必要工单，A 失败、B 成功 -> 绝不可自动替代 A，整体不得 done；
- R7-02 (P0-01): 明确指定 supersedes_execution_id 重试 A（同时拒收跨环境/已失败/低代际等非法替代）-> B 成功后解除阻塞并保留 A 历史；
- R7-03 (P0-02): 设备创建 session 但回执丢失（worker 上报 failed + start_unconfirmed）且用户停止 -> 保持 reconciling，绝不伪造 stopped；同时校验伪造/串话 session 被拒；
- R7-04 (P0-03): 原审批/事件恢复消息尚未建立 run，用户抢先进入下一代（gen 3）-> 原消息绝不重新启动、旧意图 cancelled 且旧占位停止；严禁捕获 TypeError 降级绕过 on_tx；
- R7-05 (P0-04): 工坊 reserve_start_receipt 与任务 request_stop 双连接确定性并发交错 -> 停止提交后禁止新增未受控执行器，且外部 RPC 前 is_launch_authorized 二次拦截；
- R7-06 (P1-01): 审批写入 running 中断、外部副作用回执 unknown / 拒绝回执 uncertain -> 持久化 user_decision，绝不盲目自动续跑或靠 failed 猜批准；
- R7-07 (P1-02): 拒绝决定提交后立即崩溃（跳过 butler_http 后半段）-> 拒绝指纹已同事务落库，且审批续跑新代际自动继承拒绝约束（用户主动新轮次才解除）；
- R7-08 (P1-03): 审批晋升与用户停止双连接并发（统一 chat_threads -> task_approval_resumes 锁序零死锁），且旧消费者租约过期后回写命中 0 行；
- R7-09 (P1-04): 任务在异步启动链首次对账前快速完成 -> 事件与审批意图如实晋升 spawned/completed 保留启动事实，绝不误标 cancelled_by_user；
- R7-10 (P1-05): 经过真实 nijika_bridge.complete_task() 使用真实 inbox 原用户消息 ID（role='user'）回传迟到附件 -> 唯一归属原代，多分支歧义则保文件不错登。
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest

from hakoniwa import (
    chat_main,
    chat_tasks,
    confirm_cards,
    event_coalescer,
    nijika_bridge,
    proactivity_policy,
    server,
    task_artifacts,
    task_events,
    task_execution,
    task_reliability,
    workshop_kettu,
    workshop_state,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_plain_chat import Gateway, running

pytestmark = pytest.mark.anyio


async def _clean_db(pool: asyncpg.Pool, sealer: Sealer) -> int:
    async with pool.acquire() as c:
        await c.execute(
            """TRUNCATE chat_threads, chat_messages, chat_files, butler_runs, butler_items,
                        butler_chat_items, nijika_inbox, task_executions, task_artifact_evidence,
                        task_event_triggers, task_receipts, task_receipts_dedup_archive,
                        task_approval_grants, task_approval_resumes, task_approval_denials,
                        task_tool_journal, task_turns
               RESTART IDENTITY CASCADE"""
        )
        await workshop_state._save_nijika_watches(c, {})
        if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
            await c.execute("TRUNCATE t3_threads CASCADE")
        main_tid = int(await chat_main.ensure_main_thread(c, sealer))
    await proactivity_policy.save_policy(pool, {"event_tasks_mode": "off"}, actor="owner")
    return main_tid


async def _insert_turn(
    conn: asyncpg.Connection,
    *,
    tid: int,
    client_nonce: str,
    author: str = "system:task_handoff",
    create_run_inbox: bool = True,
) -> dict[str, int | None]:
    u_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) "
            "VALUES ($1, 'user', 'user', '', 'done', $2, $3) RETURNING id",
            tid,
            author,
            client_nonce,
        )
    )
    r_id: int | None = None
    in_id: int | None = None
    if create_run_inbox:
        r_id = int(
            await conn.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                tid,
                u_id,
            )
        )
    a_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) "
            "VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id",
            tid,
            u_id,
            r_id,
        )
    )
    if create_run_inbox and r_id is not None:
        in_id = int(
            await conn.fetchval(
                "INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id) "
                "VALUES ('owner', 'user_chat', $1::jsonb, 'claimed', $2, $2, $3, $4, 'nijika') RETURNING id",
                {"context": {"chat_thread_id": tid}},
                r_id,
                tid,
                u_id,
            )
        )
    await chat_tasks.on_turn_started(conn, tid, a_id)
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id}


async def test_r7_01_02_03_independent_workshop_explicit_retry_and_start_unconfirmed(settings, monkeypatch):
    """R7-01 (同项目独立工单不自动替代) + R7-02 (显式替代与合法性校验) + R7-03 (start_unconfirmed 绝不伪造 stopped)。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ---- R7-01: 同项目两项独立必要工单，A 失败、B 成功 -> 整体不得 done ----
        async with pool.acquire() as c:
            tid_ind = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("同项目独立双工单"),
                )
            )
            await _insert_turn(c, tid=tid_ind, client_nonce="r701-g1")
            eid_mig = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_ind, task_generation=1, launch_request_id="req-r701-mig",
                execution_kind="kettu_delivery", target_key="箱庭", summary="数据库迁移",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed' WHERE id = $1", eid_mig)
            ch_g2 = await _insert_turn(c, tid=tid_ind, client_nonce="r701-g2")
            # 新建同项目独立前端工单 B（未传 supersedes_execution_id）
            eid_ui = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_ind, task_generation=2, launch_request_id="req-r701-ui",
                execution_kind="kettu_delivery", target_key="箱庭", summary="前端界面微调",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'done' WHERE id = $1", eid_ui)
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_g2["asst_id"])
            res_ind = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid_ind, expected_generation=2, chat_settled_status="done",
            )
            assert res_ind["status"] == "failed", f"同项目独立工单 B 成功绝不可洗白 A 的失败: {res_ind}"
            assert await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_mig) is None

        # ---- R7-02: 显式指定 B 重试 A -> 校验环境/代际资格，成功后解除 A 阻塞并保留历史 ----
        async with pool.acquire() as c:
            tid_ret = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("显式重试工单"),
                )
            )
            await _insert_turn(c, tid=tid_ret, client_nonce="r702-g1")
            eid_a = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_ret, task_generation=1, launch_request_id="req-r702-a",
                environment_id="kettu-studio", execution_kind="kettu_delivery", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed' WHERE id = $1", eid_a)
            ch_r2 = await _insert_turn(c, tid=tid_ret, client_nonce="r702-g2")
            # 跨环境非法替代必须原子拒绝（R8 P1-01：绝不静默退化为独立开单）
            with pytest.raises(ValueError, match="invalid_supersedes_execution_id"):
                async with c.transaction():
                    await task_execution.record_workshop_launch_intent(
                        c, sealer, task_thread_id=tid_ret, task_generation=2, launch_request_id="req-r702-wrongenv",
                        environment_id="other-host", execution_kind="kettu_delivery", target_key="箱庭",
                        supersedes_execution_id=eid_a,
                    )
            assert await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_a) is None
            assert int(await c.fetchval("SELECT count(*) FROM task_executions WHERE launch_request_id = 'req-r702-wrongenv'")) == 0
            # 同环境显式替代成功
            eid_b = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_ret, task_generation=2, launch_request_id="req-r702-b",
                environment_id="kettu-studio", execution_kind="kettu_delivery", target_key="箱庭",
                supersedes_execution_id=eid_a,
            )
            assert int(await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_a)) == eid_b
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_a) == "failed"
            await c.execute("UPDATE task_executions SET execution_status = 'done' WHERE id = $1", eid_b)
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_r2["asst_id"])
            res_ret = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid_ret, expected_generation=2, chat_settled_status="done",
            )
            assert res_ret["status"] == "done"

        # ---- R7-03: 设备启动回执丢失（worker 上报 failed + start_unconfirmed）后用户停止 -> 绝不可认定为 stopped！ ----
        async with pool.acquire() as c:
            tid_unc = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                    sealer.seal("启动回执丢失停止测试"),
                )
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_unc, task_generation=1, launch_request_id="req-r703",
                execution_kind="kettu_delivery",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-r703", outcome="queued",
                workshop_root_id="root-r703", workshop_thread_id="root-r703", execution_kind="kettu_delivery",
            )
            w_key = f"{workshop_kettu.ENV_ID}:root-r703"
            await workshop_state._save_nijika_watches(c, {
                w_key: {
                    "env_id": workshop_kettu.ENV_ID,
                    "thread_id": "root-r703",
                    "project": "箱庭",
                    "title": "启动回执丢失",
                    "tell_thread": tid_unc,
                    "stop_requested": True,
                    "rev": 2,
                    "review_policy": {
                        "delivery": {
                            "phase": "develop", "engine": "kettu", "session": "",
                            "claimed_at": datetime.now(timezone.utc).isoformat(),
                            "key_id": "worker-r7", "request": "sub-r703", "initial_request": "req-r703",
                            "steps": [{"thread": "old-step-sess"}],
                        }
                    },
                }
            })
            await c.execute("UPDATE chat_threads SET task_stop_requested_at = now() WHERE id = $1", tid_unc)
            await c.execute("UPDATE task_executions SET execution_status = 'stopping', stop_requested_at = now() WHERE launch_request_id = 'req-r703'")

        who_w = SimpleNamespace(key_id="worker-r7")
        # 1) 历史步骤重复 session 在停止分支也必须被 session 一致性校验拦截
        bad_rep = await workshop_kettu._report(
            server.state, who_w,
            {"root": "root-r703", "request": "sub-r703", "session": "old-step-sess", "status": "failed", "detail": {"hint": "stopped"}},
            datetime.now(timezone.utc),
        )
        assert bad_rep["ok"] is False

        # 2) worker 重启后上报 failed + start_unconfirmed（session=""）-> 必须进入 reconciling，绝不可标 stopped！
        unc_rep = await workshop_kettu._report(
            server.state, who_w,
            {"root": "root-r703", "request": "sub-r703", "session": "", "status": "failed", "detail": {"hint": "start_unconfirmed"}},
            datetime.now(timezone.utc),
        )
        assert unc_rep["ok"] is True
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-r703'") == "reconciling"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_unc) == "running"
        await _clean_db(pool, sealer)


async def test_r7_04_05_stale_recovery_guard_and_reserve_vs_stop_concurrency(settings, monkeypatch):
    """R7-04 (用户抢先开新轮次后旧审批/事件消息绝不恢复，且不吞 TypeError 绕过 on_tx) + R7-05 (reserve 与 stop 并发互斥 + RPC 前二次校验)。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ---- R7-04: 审批续跑建了 gen 2 消息尚未建 run，用户抢先开启 gen 3 -> 旧消息绝不得重新启动！ ----
        async with pool.acquire() as c:
            tid_sup = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("旧消息恢复防越代"),
                )
            )
            ch1 = await _insert_turn(c, tid=tid_sup, client_nonce="r704-g1")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch1["asst_id"])
            # 模拟第 2 代审批续跑消息已创建但 run_id IS NULL，租约已过期
            ch2 = await _insert_turn(c, tid=tid_sup, client_nonce=f"approve_resume:704:{tid_sup}:1", create_run_inbox=False)
            rid_704 = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, origin_message_id,
                           decision, resume_idempotency_key, status, started_message_id, lease_until
                       )
                       VALUES (704, $1, 1, $2, 'accept', $3, 'message_created', $4, now() - interval '30 seconds')
                       RETURNING id""",
                    tid_sup, ch1["asst_id"], f"approve_resume:704:{tid_sup}:1", ch2["asst_id"],
                )
            )
            await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_sup, rid_704)
            # 用户主动发新消息开启第 3 代！
            ch3 = await _insert_turn(c, tid=tid_sup, client_nonce="r704-user-g3", author="owner")
            assert int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_sup)) == 3

        real_recover = chat_tasks._runtime_hooks["recover_launch"]
        recover_called: list[int] = []

        async def _spy_recover(*a, **kw):
            recover_called.append(int(kw["assistant_message_id"]))
            return await real_recover(*a, **kw)

        st_r704 = await task_reliability.reconcile_pending_resumes(
            pool, sealer, min_age_seconds=0, recover_launch_fn=_spy_recover,
        )
        assert st_r704["resumed"] == 0 and recover_called == []
        async with pool.acquire() as c:
            row_704 = await c.fetchrow("SELECT status, last_error FROM task_approval_resumes WHERE id = $1", rid_704)
            assert row_704["status"] == "cancelled" and row_704["last_error"] == "superseded_by_new_turn"
            assert await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch2["asst_id"]) == "stopped"
            assert await c.fetchval("SELECT run_id FROM chat_messages WHERE id = $1", ch2["asst_id"]) is None
            # 直接调用生产 _recover_message_launch 尝试恢复 gen 2 消息也必须被拒
            direct_rec = await real_recover(
                pool, sealer,
                who=Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="task_resume"),
                thread_id=tid_sup,
                user_message_id=ch2["user_id"],
                assistant_message_id=ch2["asst_id"],
                extra={},
            )
            assert direct_rec is None

        # 确认 runtime TypeError 不会被吞掉后绕过 on_tx 重调！
        async with pool.acquire() as c:
            tid_te = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("TypeError不降级测试"),
                )
            )
            ch_te = await _insert_turn(c, tid=tid_te, client_nonce=f"approve_resume:705:{tid_te}:0", create_run_inbox=False)
            rid_te = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision,
                           resume_idempotency_key, status, started_message_id, lease_until
                       )
                       VALUES (705, $1, 0, 'accept', $2, 'message_created', $3, now() - interval '30 seconds')
                       RETURNING id""",
                    tid_te, f"approve_resume:705:{tid_te}:0", ch_te["asst_id"],
                )
            )
            await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_te, rid_te)
        te_calls = 0

        async def _raising_typeerror_recover(*a, **kw):
            nonlocal te_calls
            te_calls += 1
            assert "on_tx" in kw, "绝不能去掉 on_tx 降级重试！"
            raise TypeError("internal_bug_not_signature")

        await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_raising_typeerror_recover)
        assert te_calls == 1, f"TypeError 不得触发无 on_tx 二次重调，实际调用 {te_calls} 次"

        # ---- R7-05: 工坊 reserve_start_receipt 与任务 request_stop 并发交错 -> 停止提交后禁止新增未受控执行器 ----
        async with pool.acquire() as c:
            tid_ws = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("开单与停止互斥测试"),
                )
            )
            ch_ws = await _insert_turn(c, tid=tid_ws, client_nonce="r705-g1")
            inbox_id = int(ch_ws["inbox_id"])

        # 确定性屏障：在独立连接上先由 stop 事务持有 chat_threads FOR UPDATE，同时 reserve_start_receipt 并发进入并等待线程锁，
        # stop 提交后 reserve_start_receipt 获得锁并立即看到 task_stop_requested_at -> 零新增执行器！
        stop_holding_lock = asyncio.Event()
        release_stop = asyncio.Event()

        async def _stop_with_barrier() -> None:
            async with pool.acquire() as sc, sc.transaction():
                await sc.fetchrow("SELECT id FROM chat_threads WHERE id = $1 FOR UPDATE", tid_ws)
                stop_holding_lock.set()
                await release_stop.wait()
                await sc.execute("UPDATE chat_threads SET task_stop_requested_at = now(), task_status = 'stopped' WHERE id = $1", tid_ws)

        stop_t = asyncio.create_task(_stop_with_barrier())
        await asyncio.wait_for(stop_holding_lock.wait(), timeout=5.0)
        reserve_t = asyncio.create_task(
            workshop_state.reserve_start_receipt(
                server.state, inbox_id, "req-r705-race", workshop_kettu.ENV_ID, "箱庭", "竞态工单",
            )
        )
        await asyncio.sleep(0.05)  # 让 reserve_t 进入等待 chat_threads FOR UPDATE
        release_stop.set()
        await asyncio.wait_for(stop_t, timeout=5.0)
        res_race = await asyncio.wait_for(reserve_t, timeout=5.0)
        assert isinstance(res_race, dict) and res_race.get("ok") is False and res_race.get("stopped") is True
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_executions WHERE task_thread_id = $1", tid_ws)) == 0

        # 额外验证：若停止发生在 reserve 之后、外部 RPC 之前，is_launch_authorized 必须返回 False 拦截外发！
        async with pool.acquire() as c:
            tid_rpc = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("RPC前二次校验"),
                )
            )
            ch_rpc = await _insert_turn(c, tid=tid_rpc, client_nonce="r705-rpc")
        prior_ok = await workshop_state.reserve_start_receipt(
            server.state, int(ch_rpc["inbox_id"]), "req-r705-rpc", workshop_kettu.ENV_ID, "箱庭", "预留后停止",
        )
        assert prior_ok is None
        await task_execution.request_stop(pool, sealer, task_thread_id=tid_rpc)
        async with pool.acquire() as c:
            assert await task_execution.is_launch_authorized(c, launch_request_id="req-r705-rpc") is False
        await _clean_db(pool, sealer)


async def test_r7_06_07_08_09_10_running_crash_denial_inheritance_lock_order_fast_done_and_bridge_files(settings, monkeypatch):
    """R7-06 (running/uncertain 中断不误猜批准) + R7-07 (拒绝崩溃保指纹且跨代继承) + R7-08 (双连接无死锁 + 过期租约禁回写) + R7-09 (快速完成保留 spawned/completed) + R7-10 (真实 nijika_bridge.complete_task 原用户消息 ID 附件归属)。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="session")

        # ---- R7-06: running 中断 / 外部回执 unknown / 拒绝回执 uncertain 绝不盲目自动续跑或猜 accept ----
        async with pool.acquire() as c:
            tid_u = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("未知回执防盲续跑"),
                )
            )
            ch_u = await _insert_turn(c, tid=tid_u, client_nonce="r706-g1")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_u["asst_id"])
            item_run = int(
                await confirm_cards.create(
                    c, sealer, run_id=ch_u["run_id"], key="r706-running", mode="suggested", status="open",
                    kind="确认", title="running中断事项", why="测试", action={"type": "none", "body": "ok"},
                )
            )
            # 模拟 accept 写入 status='running', user_decision='accept' 后中断
            await c.execute(
                "UPDATE butler_items SET status = 'running', user_decision = 'accept', decided_at = now() - interval '60 seconds' WHERE id = $1",
                item_run,
            )
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", tid_u)
        st_u1 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_u1["resumed"] == 0
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid_u)) == 0
            # 模拟拒绝回执不确定写入 status='failed', user_decision='reject', exec={'state':'uncertain'} -> 绝不可猜成 accept！
            await c.execute(
                "UPDATE butler_items SET status = 'failed', user_decision = 'reject', exec = '{\"state\":\"uncertain\"}'::jsonb WHERE id = $1",
                item_run,
            )
        st_u2 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_u2["resumed"] == 0
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid_u)) == 0
            # 模拟无 user_decision 且 status='failed' 的历史坏记录 -> 同样绝不可猜 accept！
            await c.execute(
                "UPDATE butler_items SET status = 'failed', user_decision = '', exec = '{\"state\":\"failed\"}'::jsonb WHERE id = $1",
                item_run,
            )
        st_u3 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_u3["resumed"] == 0
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid_u)) == 0

        # ---- R7-07: 拒绝决定提交后立即崩溃 -> 拒绝指纹同事务落库，且审批续跑换代后自动继承拒绝约束 ----
        async with pool.acquire() as c:
            tid_den = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("拒绝指纹崩溃与跨代继承"),
                )
            )
            ch_d1 = await _insert_turn(c, tid=tid_den, client_nonce="r707-g1")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_d1["asst_id"])
            act_payload = {"type": "none", "target": "batch-tag-cleanup"}
            item_den = int(
                await confirm_cards.create(
                    c, sealer, run_id=ch_d1["run_id"], key="r707-den", mode="suggested", status="open",
                    kind="确认", title="批量清理标签", why="测试拒绝指纹", action=act_payload,
                )
            )
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", tid_den)
            # 仅执行 confirm_cards.decide(..., "reject")，模拟 butler_http 立即崩溃（不调用 record_approval_decision）
            await confirm_cards.decide(c, server.state.brain.env(), item_den, "reject", owner_who)
            # 崩溃瞬间：拒绝指纹已同事务存在！
            pol_g1 = await task_reliability.check_approval_policy(
                c, task_thread_id=tid_den, task_generation=1,
                item_or_action={"kind": "确认", "title": "批量清理标签", "action": act_payload},
            )
            assert pol_g1["verdict"] == "blocked_denied"

        async def _resume_start_g2(who, tid, parent_id, prompt, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as rc, rc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(rc)
                    if r_tx is not None:
                        return r_tx
                ch = await _insert_turn(rc, tid=int(tid), client_nonce=str(extra.get("client_nonce") or ""), author="system:task_handoff")
            return SimpleNamespace(message_id=ch["asst_id"])

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _resume_start_g2)
        st_den = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_den["resumed"] == 1
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_den)) == 2
            # 审批自动续跑进入 gen 2 后，拒绝指纹必须被自动继承，防止模型重复申请同类操作！
            pol_g2 = await task_reliability.check_approval_policy(
                c, task_thread_id=tid_den, task_generation=2,
                item_or_action={"kind": "确认", "title": "批量清理标签", "action": act_payload},
            )
            assert pol_g2["verdict"] == "blocked_denied"
            # 用户主动发新消息开启 gen 3 -> 解除旧轮次拒绝锁定
            await _insert_turn(c, tid=tid_den, client_nonce="r707-user-g3", author="owner")
            pol_g3 = await task_reliability.check_approval_policy(
                c, task_thread_id=tid_den, task_generation=3,
                item_or_action={"kind": "确认", "title": "批量清理标签", "action": act_payload},
            )
            assert pol_g3["verdict"] == "require_human"

        # ---- R7-08: 审批晋升与用户停止双连接并发（零死锁） + 旧消费者租约过期后拒绝状态回写 ----
        async with pool.acquire() as c:
            tid_lk = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("双连接锁序并发测试"),
                )
            )
            ch_lk = await _insert_turn(c, tid=tid_lk, client_nonce=f"approve_resume:708:{tid_lk}:0")
            rid_lk = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision,
                           resume_idempotency_key, status, started_message_id, lease_until
                       )
                       VALUES (708, $1, 0, 'accept', $2, 'message_created', $3, now() + interval '60 seconds')
                       RETURNING id""",
                    tid_lk, f"approve_resume:708:{tid_lk}:0", ch_lk["asst_id"],
                )
            )
            await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_lk, rid_lk)

        # 并发运行 reconcile_pending_resumes（晋升）与 request_stop（停止）：必须零死锁且状态自洽
        await asyncio.gather(
            task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0),
            task_execution.request_stop(pool, sealer, task_thread_id=tid_lk),
        )
        async with pool.acquire() as c:
            st_lk = await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_lk)
            assert st_lk in ("completed", "cancelled")

        # 旧消费者租约已过期（即使尚未被别人认领）时抛错 -> 条件回写因 lease_until > now() 失败，绝不覆盖！
        async with pool.acquire() as c:
            tid_exp = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 1) RETURNING id",
                    sealer.seal("过期租约禁回写"),
                )
            )
            rid_exp = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision,
                           resume_idempotency_key, status, claim_owner, attempts, revision, lease_until
                       )
                       VALUES (709, $1, 1, 'accept', $2, 'claimed', 'old-w', 1, 2, now() - interval '10 seconds')
                       RETURNING id""",
                    tid_exp, f"approve_resume:709:{tid_exp}:1",
                )
            )
            rec_exp = dict(await c.fetchrow("SELECT * FROM task_approval_resumes WHERE id = $1", rid_exp))

        async def _fail_after_expire(*a, **kw):
            raise RuntimeError("expired_consumer_boom")

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fail_after_expire)
        out_exp = await task_reliability._execute_claimed_resume(
            pool, sealer, rec_exp, claim_owner="old-w", who=owner_who, max_attempts=3,
        )
        assert out_exp == "failed"
        async with pool.acquire() as c:
            row_exp = await c.fetchrow("SELECT status, claim_owner, revision, last_error FROM task_approval_resumes WHERE id = $1", rid_exp)
            assert row_exp["status"] == "claimed" and row_exp["claim_owner"] == "old-w" and int(row_exp["revision"]) == 2

        # ---- R7-09: 任务在异步启动链首次对账前快速完成 -> 事件与审批意图必须如实晋升 spawned/completed，绝不误标 cancelled_by_user！ ----
        async with pool.acquire() as c:
            tid_fast = int(
                await c.fetchval(
                    """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity, task_generation)
                       VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare', 0) RETURNING id""",
                    sealer.seal("快速完成保启动事实"),
                )
            )
            ch_fast = await _insert_turn(c, tid=tid_fast, client_nonce="idem_r709_fast")
            tr_fast = int(
                await c.fetchval(
                    """INSERT INTO task_event_triggers(
                           event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                           task_thread_id, start_idempotency_key, reservation_id, admitted_at, quota_day_jst,
                           started_message_id, lease_until
                       )
                       VALUES ('fp_r709', 'important_mail_action', 'message_created', 'mail:r709', $1,
                               $2, 'idem_r709_fast', 'resv_r709', now(), '2026-12-18',
                               $3, now() + interval '60 seconds')
                       RETURNING id""",
                    sealer.seal('{"title":"快速完成"}'), tid_fast, ch_fast["asst_id"],
                )
            )
            rid_fast = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision,
                           resume_idempotency_key, status, started_message_id, lease_until
                       )
                       VALUES (710, $1, 0, 'accept', 'idem_r709_fast', 'message_created', $2, now() + interval '60 seconds')
                       RETURNING id""",
                    tid_fast, ch_fast["asst_id"],
                )
            )
            # 在首次对账前任务就已经正常 done 了！
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_fast["asst_id"])
            await c.execute("UPDATE chat_threads SET task_status = 'done', task_chat_outcome = 'done', task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_fast, rid_fast)

            rec_ev_fast = await task_events.reconcile_interrupted_triggers(c)
            assert rec_ev_fast["recovered_spawned"] == 1
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE id = $1", tr_fast) == "spawned"

        st_res_fast = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_res_fast["resumed"] == 1
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_fast) == "completed"
            assert await c.fetchval("SELECT COALESCE(task_resume_pending, FALSE) FROM chat_threads WHERE id = $1", tid_fast) is False

        # ---- R7-10: 经过真实 nijika_bridge.complete_task() 使用真实 inbox.origin_message_id (role='user') 回传迟到附件 ----
        async with pool.acquire() as c:
            tid_br = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'research', 'research', 0) RETURNING id",
                    sealer.seal("真实桥接用户消息ID归属"),
                )
            )
            ch_b1 = await _insert_turn(c, tid=tid_br, client_nonce="r710-g1")
            # 线程随后推进到第 2 代
            ch_b2 = await _insert_turn(c, tid=tid_br, client_nonce="r710-g2")
            assert int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_br)) == 2
            # 构造一条真实 nijika_inbox 行：run_id=NULL，origin_message_id=ch_b1["user_id"]（真实生产中就是 role='user' 的 ID！）
            inbox_late = int(
                await c.fetchval(
                    """INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_thread_id, origin_message_id, persona_id)
                       VALUES ('owner', 'user_chat', $1::jsonb, 'claimed', NULL, $2, $3, 'nijika')
                       RETURNING id""",
                    {"context": {"chat_thread_id": tid_br, "main_thread": False, "task_thread": True}},
                    tid_br,
                    ch_b1["user_id"],
                )
            )

        # 真实生成合法 PNG 字节经由真实 nijika_bridge.complete_task() 落库 chat_files 并按 origin_message_id (role='user') 精确归属原代！
        import io as _io
        from PIL import Image as _Image
        _buf = _io.BytesIO()
        _Image.new("RGB", (4, 4), (120, 180, 240)).save(_buf, format="PNG")
        png_b64 = base64.b64encode(_buf.getvalue()).decode("ascii")
        br_res = await nijika_bridge.complete_task(
            pool,
            sealer,
            server.state.brain,
            {
                "task_id": inbox_late,
                "status": "done",
                "reply": "附件已生成：\n![gen1](/tmp/gen1_chart.png)",
                "reply_images": [{"path": "/tmp/gen1_chart.png", "name": "gen1_chart.png", "b64": png_b64}],
            },
        )
        assert br_res.get("ok") is True
        async with pool.acquire() as c:
            # 精确归入第 1 代，零污染第 2 代！
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = 1", tid_br)) == 1
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = 2", tid_br)) == 0

            # 歧义反例：同一 user message 下挂出 2 条 assistant 分支 -> 绝不猜测，保文件不登记！
            a_branch2 = int(
                await c.fetchval(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', '', 'done') RETURNING id",
                    tid_br, ch_b1["user_id"],
                )
            )
            await c.execute("INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id) VALUES ($1, 2, $2)", tid_br, a_branch2)
            saved_amb = await task_artifacts.record_bridge_reply_files(
                c, sealer,
                ctx_dict={"chat_thread_id": tid_br},
                image_rows=[("fid_amb", sealer.seal("amb.pdf"), "application/pdf", 100, b"x")],
                reply_text="见 /api/chat/files/fid_amb",
                run_id=None,
                origin_message_id=ch_b1["user_id"],
            )
            assert saved_amb == []
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = 2", tid_br)) == 0

        await _clean_db(pool, sealer)
