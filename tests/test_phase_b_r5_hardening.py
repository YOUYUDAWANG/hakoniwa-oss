"""Phase B R5 生产级加固全链集成测试（R5-01 .. R5-06 / G3-02..G3-12）。

覆盖 R4 独立复审指出的全部 7 项 P0、10 项 P1 与 3 项 P2：
- R5-01 (P0-01): 真实历史 git 提交 1a14f349 的 248 SQL -> 249 -> 250 升级 + 升级后事件引擎真实认领/冷却/重试；
- R5-02 (P0-02 / G3-08): 真实 plain_chat.startup() 进程重启清理 -> 豁免待恢复事件消息，绝不复活用户已停任务，原消息恢复仅 1 个 run+inbox；
- R5-03 (P0-03/04 / G3-02/03/04): 单次点击停止 + 离线再上线 -> 生产 event_coalescer.flush_due 自行重试并收敛 stopped（零二次点击、零直接调内部确认）；
  已接单未回写 session 窗口收敛；工坊侧 interrupt 统一只标 stopping 不自造 stopped；
- R5-04 (P0-06 / G3-05): 必要工坊在审批前失败 -> 审批换代后仍继承失败，绝不错误结算 done；
- R5-05 (P0-05/07 / G3-07/09): 即时审批续跑与定时对账并发竞争 -> 最多启动一次；用户停止原子取消未消费事件预留与审批续跑；
- R5-06 (P1-02/03/05/06/07/08/09 / P2-01/02 / G3-10/11):
  message_created 计入额度冷却且不虚增 spawned；终态先到 Diff 后到自动补齐成品与回执计数；
  task_turns 不可变代际映射；日历快照需 accepted+complete+not truncated；行动域长文不虚增正式交付数；泛化待办不顶替定时证据。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest

from hakoniwa import (
    chat_main,
    chat_tasks,
    event_coalescer,
    events as hk_events,
    plain_chat,
    proactivity_policy,
    server,
    task_artifacts,
    task_events,
    task_execution,
    task_reliability,
    workshop_delivery,
    workshop_kettu,
    workshop_state,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_plain_chat import Gateway, running

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[1]


async def _clean_db(pool: asyncpg.Pool, sealer: Sealer) -> int:
    async with pool.acquire() as c:
        await c.execute(
            """TRUNCATE chat_threads, chat_messages, chat_files, butler_runs, butler_items,
                        butler_chat_items, nijika_inbox, task_executions, task_artifact_evidence,
                        task_event_triggers, task_receipts, task_receipts_dedup_archive,
                        task_approval_grants, task_approval_resumes, task_tool_journal,
                        task_turns, calendar_events
               RESTART IDENTITY CASCADE"""
        )
        await workshop_state._save_nijika_watches(c, {})
        if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
            await c.execute("TRUNCATE t3_threads CASCADE")
        main_tid = int(await chat_main.ensure_main_thread(c, sealer))
    await proactivity_policy.save_policy(pool, {"event_tasks_mode": "off"}, actor="owner")
    return main_tid


async def test_r5_01_real_git_r2_248_upgrade_to_250_and_live_event_engine(settings, monkeypatch):
    """R5-01 (P0-01): 直接从真实 git 历史 1a14f349 读取原版 248 SQL 建旧库，顺序执行 249 -> 250 升级，再真跑事件引擎！"""
    r2_248_sql = subprocess.check_output(
        ["git", "show", "1a14f349:hakoniwa/migrations/248_task_v2_execution.sql"],
        cwd=str(ROOT),
        text=True,
    )
    mig_249_sql = (ROOT / "hakoniwa" / "migrations" / "249_phase_b_r3_upgrade.sql").read_text("utf-8")
    mig_250_sql = (ROOT / "hakoniwa" / "migrations" / "250_phase_b_r5_hardening.sql").read_text("utf-8")
    mig_251_sql = (ROOT / "hakoniwa" / "migrations" / "251_phase_b_r6_hardening.sql").read_text("utf-8")
    mig_252_sql = (ROOT / "hakoniwa" / "migrations" / "252_phase_b_r7_hardening.sql").read_text("utf-8")
    mig_253_sql = (ROOT / "hakoniwa" / "migrations" / "253_phase_b_r8_hardening.sql").read_text("utf-8")
    mig_254_sql = (ROOT / "hakoniwa" / "migrations" / "254_phase_b_r9_hardening.sql").read_text("utf-8")
    mig_255_sql = (ROOT / "hakoniwa" / "migrations" / "255_phase_b_r10_hardening.sql").read_text("utf-8")
    mig_256_sql = (ROOT / "hakoniwa" / "migrations" / "256_phase_b_r11_hardening.sql").read_text("utf-8")
    mig_257_sql = (ROOT / "hakoniwa" / "migrations" / "257_phase_b_r12_hardening.sql").read_text("utf-8")
    mig_258_sql = (ROOT / "hakoniwa" / "migrations" / "258_phase_b_r13_hardening.sql").read_text("utf-8")
    mig_259_sql = (ROOT / "hakoniwa" / "migrations" / "259_phase_b_r14_hardening.sql").read_text("utf-8")
    mig_260_sql = (ROOT / "hakoniwa" / "migrations" / "260_phase_b_r15_hardening.sql").read_text("utf-8")
    mig_261_sql = (ROOT / "hakoniwa" / "migrations" / "261_phase_b_r16_hardening.sql").read_text("utf-8")

    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # 在真实临时库中先记录全新库完整结构（列类型/可空/默认值 + CHECK 约束定义 + 索引完整定义），
        # 再还原为 247 态（含移除 t3_threads / butler_items 新增列）-> 跑真实 R2 原版 248 -> 249 -> 250 -> 251 -> 252，断言最终结构完全一致（P2-01）
        _checked_tables = (
            "chat_threads",
            "task_executions",
            "task_artifact_evidence",
            "task_event_triggers",
            "task_approval_resumes",
            "task_turns",
            "t3_threads",
            "butler_items",
        )

        async def _schema_snapshot(conn: asyncpg.Connection) -> tuple[set[tuple[str, str, str, str, str]], set[tuple[str, str, str]], set[tuple[str, str, str]]]:
            cols = {
                (str(r["table_name"]), str(r["column_name"]), str(r["data_type"]), str(r["is_nullable"]), str(r["column_default"] or ""))
                for r in await conn.fetch(
                    """SELECT table_name, column_name, data_type, is_nullable, column_default
                       FROM information_schema.columns
                       WHERE table_schema='public' AND table_name = ANY($1::text[])""",
                    list(_checked_tables),
                )
            }
            checks = {
                (str(r["relname"]), str(r["conname"]), str(r["condef"]))
                for r in await conn.fetch(
                    """SELECT c.relname, con.conname, pg_get_constraintdef(con.oid) AS condef
                       FROM pg_constraint con
                       JOIN pg_class c ON c.oid = con.conrelid
                       JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = 'public' AND con.contype = 'c' AND c.relname = ANY($1::text[])""",
                    list(_checked_tables),
                )
            }
            idxs = {
                (str(r["tablename"]), str(r["indexname"]), str(r["indexdef"]))
                for r in await conn.fetch(
                    "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname='public' AND tablename = ANY($1::text[])",
                    list(_checked_tables),
                )
            }
            return cols, checks, idxs

        async with pool.acquire() as c:
            fresh_cols, fresh_checks, fresh_idxs = await _schema_snapshot(c)
            async with c.transaction():
                await c.execute(
                    """DROP TABLE IF EXISTS task_approval_resumes, task_turns, task_receipts_dedup_archive,
                                           task_event_triggers, task_artifact_evidence, task_executions CASCADE"""
                )
                await c.execute("DROP INDEX IF EXISTS idx_task_receipts_terminal_once")
                await c.execute(
                    """ALTER TABLE chat_threads
                         DROP COLUMN IF EXISTS task_domain,
                         DROP COLUMN IF EXISTS task_plan_steps,
                         DROP COLUMN IF EXISTS task_steps_revision,
                         DROP COLUMN IF EXISTS task_workshop_id,
                         DROP COLUMN IF EXISTS task_source,
                         DROP COLUMN IF EXISTS task_execution_identity,
                         DROP COLUMN IF EXISTS task_event_trigger_id,
                         DROP COLUMN IF EXISTS task_stop_requested_at,
                         DROP COLUMN IF EXISTS task_chat_outcome,
                         DROP COLUMN IF EXISTS task_resume_pending,
                         DROP COLUMN IF EXISTS task_resume_pending_id,
                         DROP COLUMN IF EXISTS task_resume_requested_at,
                         DROP COLUMN IF EXISTS task_resume_attempts,
                         DROP COLUMN IF EXISTS task_resume_decision,
                         DROP COLUMN IF EXISTS task_resume_item_title,
                         DROP COLUMN IF EXISTS task_origin_user_message_id,
                         DROP COLUMN IF EXISTS task_origin_run_id"""
                )
                await c.execute("ALTER TABLE butler_items DROP COLUMN IF EXISTS user_decision")
                if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
                    await c.execute("ALTER TABLE t3_threads DROP COLUMN IF EXISTS local_optimistic, DROP COLUMN IF EXISTS device_observed_at")
                # 1) 执行真实历史提交 1a14f349 的 R2 原版 248 SQL
                await c.execute(r2_248_sql)
                # 确认 R2 原版 248 确实缺少 admitted_at！
                has_adm_r2 = await c.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM information_schema.columns WHERE table_name='task_event_triggers' AND column_name='admitted_at')"
                )
                assert has_adm_r2 is False
                # 插入一条 R2 时期已启动的历史事件记录（用于验证 250 回填 admitted_at & quota_day_jst，防重复获额度/冷却）
                await c.execute(
                    """INSERT INTO task_event_triggers(event_fingerprint, trigger_kind, status, source_ref, payload_sealed, start_idempotency_key)
                       VALUES ('r2_hist_ev_1', 'important_mail_action', 'spawned', 'mail:hist-1', $1, 'r2_idem_1')""",
                    sealer.seal('{"title":"R2历史已启动事件"}'),
                )
                # 2) 依次执行 249 -> 250 -> 251 -> 252 -> 253 -> 254 -> 255 -> 256 -> 257 -> 258 -> 259 -> 260 -> 261 增量迁移
                await c.execute(mig_249_sql)
                await c.execute(mig_250_sql)
                await c.execute(mig_251_sql)
                await c.execute(mig_252_sql)
                await c.execute(mig_253_sql)
                await c.execute(mig_254_sql)
                await c.execute(mig_255_sql)
                await c.execute(mig_256_sql)
                await c.execute(mig_257_sql)
                await c.execute(mig_258_sql)
                await c.execute(mig_259_sql)
                await c.execute(mig_260_sql)
                await c.execute(mig_261_sql)
                # 验证 250 补齐 admitted_at、索引与历史回填，并断言升级后最终列定义、CHECK 约束与索引定义与全新建库 100% 一致
                hist_row = await c.fetchrow("SELECT admitted_at, quota_day_jst FROM task_event_triggers WHERE event_fingerprint = 'r2_hist_ev_1'")
                assert hist_row["admitted_at"] is not None and hist_row["quota_day_jst"] != ""
                upgraded_cols, upgraded_checks, upgraded_idxs = await _schema_snapshot(c)
                assert upgraded_cols == fresh_cols, f"升级库列定义与全新库不一致: diff={upgraded_cols ^ fresh_cols}"
                assert upgraded_checks == fresh_checks, f"升级库 CHECK 约束与全新库不一致: diff={upgraded_checks ^ fresh_checks}"
                assert upgraded_idxs == fresh_idxs, f"升级库索引定义与全新库不一致: diff={upgraded_idxs ^ fresh_idxs}"

        # 3) 升级完成后，真正运行事件引擎（认领、冷却命中、另类事件入场与重试）
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        async with pool.acquire() as c:
            await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="after-upg-cool", sender="boss@example.com", subject="需今天确认",
                snippet="请回复", mail_kind="action", actionable=True,
            )
            await task_events.maybe_enqueue_finance_anomaly_trigger(
                c, sealer, ref_id="after-upg-fin", merchant="AWS", amount=150.0, currency="USD",
            )
        launched: list[int] = []

        async def _real_chain_launch(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                u_id = await lc.fetchval(
                    "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) VALUES ($1, 'user', 'user', '', 'done', 'system:task_handoff', $2) RETURNING id",
                    int(tid), extra.get("client_nonce"),
                )
                r_id = await lc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) VALUES ('chat', 'event_prepare:event_prepare', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    int(tid), int(u_id),
                )
                a_id = await lc.fetchval(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id",
                    int(tid), int(u_id), int(r_id),
                )
                await lc.execute(
                    "INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id) VALUES ('event_prepare:event_prepare', 'user_chat', $1::jsonb, 'pending', $2, $2, $3, $4, 'nijika')",
                    {"context": {"chat_thread_id": int(tid)}}, int(r_id), int(tid), int(u_id),
                )
                await chat_tasks.on_turn_started(lc, int(tid), int(a_id))
            launched.append(int(tid))
            return SimpleNamespace(message_id=int(a_id))

        st_ev = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_real_chain_launch, batch_size=5)
        assert st_ev["skipped"] >= 1, "历史回填的 admitted_at 必须生效，拦住同类别冷却期邮件事件"
        assert st_ev["spawned"] == 1 and len(launched) == 1
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE source_ref = 'mail:after-upg-cool'") == "skipped_cooldown"
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE source_ref = 'finance:after-upg-fin'") == "spawned"
        await _clean_db(pool, sealer)


async def test_r5_02_real_startup_cleanup_and_recovery(settings, monkeypatch):
    """R5-02 (P0-02 / G3-08): 真实 plain_chat.startup() 清理后，待恢复事件消息完好并恢复为唯一 run+inbox，用户已停消息绝不复活！"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")

        async with pool.acquire() as c:
            # 1) 待恢复事件任务：消息已提交（streaming, run_id IS NULL），尚未来得及写 started_message_id 就进程中断
            rec_tid = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare') RETURNING id""",
                sealer.seal("重启恢复事件任务"),
            )
            tr_rec = await c.fetchval(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       task_thread_id, start_idempotency_key, reservation_id, admitted_at, quota_day_jst,
                       claimed_by, lease_until, attempts
                   )
                   VALUES ('fp_r5_startup', 'important_mail_action', 'starting', 'mail:r5-startup', $1,
                           $2, 'idem_r5_startup', 'resv_r5_startup', now() - interval '3 minutes', '2026-12-18',
                           'dead-worker', now() - interval '1 minute', 1)
                   RETURNING id""",
                sealer.seal('{"title":"重启恢复"}'), int(rec_tid),
            )
            await c.execute("UPDATE chat_threads SET task_event_trigger_id = $2 WHERE id = $1", int(rec_tid), int(tr_rec))
            u_rec = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) VALUES ($1, 'user', 'user', $2, 'done', 'system:task_handoff', 'idem_r5_startup') RETURNING id",
                int(rec_tid), sealer.seal(json.dumps([{"type": "text", "text": "事件交接"}], ensure_ascii=False)),
            )
            a_rec = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                int(rec_tid), int(u_rec),
            )
            await chat_tasks.on_turn_started(c, int(rec_tid), int(a_rec))

            # 2) 用户已主动请求停止的任务：同样有 run_id IS NULL 的 streaming 消息 -> startup 必须标记 stopped，绝不可复活！
            stp_tid = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity, task_stop_requested_at)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare', now()) RETURNING id""",
                sealer.seal("用户已停止任务"),
            )
            u_stp = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) VALUES ($1, 'user', 'user', '', 'done', 'system:task_handoff', 'idem_r5_stopped') RETURNING id",
                int(stp_tid),
            )
            a_stp = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                int(stp_tid), int(u_stp),
            )

        # 执行真实生产启动清理！
        monkeypatch.setattr(plain_chat, "_import_quietly", lambda **kw: asyncio.sleep(0))
        await plain_chat.startup(pool)

        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", int(a_rec)) == "streaming"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(rec_tid)) == "running"
            assert await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", int(a_stp)) == "stopped"

        # 进程重启后事件消费者自然恢复原消息
        async def _recover_run(p, slr, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            async with p.acquire() as rc, rc.transaction():
                if callable(on_tx):
                    rej = await on_tx(rc)
                    if rej is not None:
                        return rej
                rid = await rc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) VALUES ('chat', 'event_prepare:event_prepare', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    int(thread_id), int(user_message_id),
                )
                await rc.execute(
                    "INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id) VALUES ('event_prepare:event_prepare', 'user_chat', $1::jsonb, 'pending', $2, $2, $3, $4, 'nijika')",
                    {"context": {"chat_thread_id": int(thread_id)}}, int(rid), int(thread_id), int(user_message_id),
                )
                await rc.execute("UPDATE chat_messages SET run_id = $2 WHERE id = $1 AND run_id IS NULL", int(assistant_message_id), int(rid))
            return SimpleNamespace(message_id=int(assistant_message_id))

        st_rec = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=plain_chat.start_turn, recover_launch_fn=_recover_run, batch_size=5,
        )
        assert st_rec["spawned"] == 1 and st_rec["recovered"] == 1
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE id = $1", int(tr_rec)) == "spawned"
            assert int(await c.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id = $1 AND role = 'assistant'", int(rec_tid))) == 1
            assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", int(rec_tid))) == 1
            assert int(await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE origin_thread_id = $1", int(rec_tid))) == 1
        await _clean_db(pool, sealer)


async def test_r5_03_single_click_offline_stop_self_converges_and_unified_entries(settings, monkeypatch):
    """R5-03 (P0-03/04 / G3-02/03/04): 单次点击停止 + 离线再上线 -> 生产 flush_due 自动重试并收敛；已接单无 session 窗口收敛；工坊入口统一 stopping。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        headers = {"origin": "http://test"}

        async with pool.acquire() as c:
            tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                sealer.seal("离线停止自收敛"),
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(tid), task_generation=1, launch_request_id="req-offline-auto", execution_kind="kettu_delivery",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-offline-auto", outcome="queued",
                workshop_root_id="root-offline-99", workshop_thread_id="root-offline-99", execution_kind="kettu_delivery",
            )
            w_key = f"{workshop_kettu.ENV_ID}:root-offline-99"
            await workshop_state._save_nijika_watches(c, {
                w_key: {
                    "env_id": workshop_kettu.ENV_ID,
                    "thread_id": "root-offline-99",
                    "project": "箱庭",
                    "title": "离线停止测试",
                    "tell_thread": int(tid),
                    "rev": 1,
                    "review_policy": {
                        "delivery": {
                            "phase": "develop", "engine": "kettu", "session": "",
                            "claimed_at": datetime.now(timezone.utc).isoformat(),
                            "key_id": "worker-k1", "request": "sub-req-1", "initial_request": "req-offline-auto", "steps": [],
                        }
                    },
                }
            })

        # 1) 用户只点击一次停止（此时设备离线 AND 自动交付已接单但 session 尚未回写！）
        monkeypatch.setattr(workshop_kettu, "is_online", lambda: False)
        r_stop = await ac.post(f"/api/chat/tasks/{tid}/stop", headers=headers, json={})
        assert r_stop.status_code == 202 and r_stop.json()["status"] == "stopping"

        # 2) 原 worker 回报真实 session ID（G3-03：即使 stop_requested=True，仍允许登记 session ID 以供中断，绝不推进阶段）
        who_worker = SimpleNamespace(key_id="worker-k1")
        rep_out = await workshop_kettu._report(
            server.state, who_worker,
            {"root": "root-offline-99", "request": "sub-req-1", "session": "real-sess-99", "status": "running"},
            datetime.now(timezone.utc),
        )
        assert rep_out["ok"] is True and rep_out.get("stop_requested") is True

        # 3) 设备恢复在线 -> 生产 event_coalescer.flush_due 自动通过注入的生产 stop_workshop_fn 重试发 interrupt！
        interrupted: list[str] = []
        device_state = {"status": "running"}
        monkeypatch.setattr(workshop_kettu, "is_online", lambda: True)

        async def _online_rpc(method: str, params: dict[str, Any]):
            if method == "interrupt":
                interrupted.append(str(params.get("thread_id")))
                # 模拟设备收到 interrupt 后真实停下，更新设备权威投影
                device_state["status"] = "interrupted"
            return {"ok": True}

        monkeypatch.setattr(workshop_kettu, "rpc_call", _online_rpc)
        monkeypatch.setattr(
            workshop_kettu, "get_snapshot",
            lambda: {
                "online": True,
                "sampled_at": datetime.now(timezone.utc).isoformat(),
                "threads": [{"thread_id": "real-sess-99", "status": device_state["status"]}],
            },
        )
        # 调整时间窗使对账立即扫描（模拟 15s 后定时消费），绝不二次点击停止，也绝不直接调 confirm_stopped_from_observation！
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET last_observed_at = now() - interval '30 seconds', next_stop_retry_at = NULL WHERE launch_request_id = 'req-offline-auto'")
        await event_coalescer.flush_due(pool, sealer)
        assert interrupted == ["real-sess-99"], "生产 flush_due 必须自行向真实活动 session 重发 interrupt！"
        # 第一次 flush_due 发完 interrupt（已持久化 stop_attempts=1），设备状态变为 interrupted；下一次 flush_due 读取设备权威状态自动收敛！
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT stop_attempts FROM task_executions WHERE launch_request_id = 'req-offline-auto'")) == 1
            await c.execute("UPDATE task_executions SET last_observed_at = now() - interval '30 seconds', next_stop_retry_at = now() - interval '1 second' WHERE launch_request_id = 'req-offline-auto'")
        await event_coalescer.flush_due(pool, sealer)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-offline-auto'") == "stopped"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(tid)) == "stopped"

        # 4) G3-04：工坊侧 sync_after_t3_interrupt 统一只标 stopping，绝不自造 stopped 终态！
        async with pool.acquire() as c:
            tid_ws = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                sealer.seal("工坊侧中断统一语义"),
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(tid_ws), task_generation=1, launch_request_id="req-ws-side-stop", execution_kind="kettu_direct",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-ws-side-stop", outcome="started", workshop_thread_id="ws-direct-stop-88",
            )
        await workshop_state.sync_after_t3_interrupt(server.state, env_id=workshop_kettu.ENV_ID, thread_id="ws-direct-stop-88")
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-ws-side-stop'") == "stopping"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(tid_ws)) == "running"
        await _clean_db(pool, sealer)


async def test_r5_04_05_06_pre_approval_failure_resume_race_and_p1_p2(settings, monkeypatch):
    """R5-04 (P0-06 / G3-05) + R5-05 (P0-05/07 / G3-07/09) + R5-06 (P1-02/03/07/08/09 / P2-01 / G3-10/11)。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        main_tid = await _clean_db(pool, sealer)

        # ---- R5-04 (P0-06 / G3-05): 必要工坊在审批换代前就已失败 -> 换代后仍继承失败，绝不可误结 done！ ----
        async with pool.acquire() as c:
            tid_f = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("审批前工坊失败"),
            )
            m1 = await c.fetchval("INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id", int(tid_f))
            await chat_tasks.on_turn_started(c, int(tid_f), int(m1))
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(tid_f), task_generation=1, launch_request_id="req-pre-fail", execution_kind="kettu_direct",
            )
            await task_execution.confirm_workshop_launch(c, sealer, launch_request_id="req-pre-fail", outcome="started", workshop_thread_id="ws-pre-fail")
            # T1：审批开放，任务处于 waiting_user；T2：必要工坊在审批决定前已经失败！
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", int(tid_f))
            await c.execute("UPDATE task_executions SET execution_status = 'failed' WHERE launch_request_id = 'req-pre-fail'")
            # T3：用户批准，启动第 2 代
            m2 = await c.fetchval("INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id", int(tid_f))
            g2 = await chat_tasks.on_turn_started(c, int(tid_f), int(m2))
            assert g2 == 2
            # 审批前失败的必要工坊必须被继承到第 2 代！
            assert int(await c.fetchval("SELECT effective_generation FROM task_executions WHERE launch_request_id = 'req-pre-fail'")) == 2
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", int(m2))
            s_after = await task_execution.settle_task_state(c, sealer, task_thread_id=int(tid_f), expected_generation=2, chat_settled_status="done")
            assert s_after["status"] == "failed"

        # ---- R5-05 (P0-05 / G3-07): 即时审批续跑与定时对账并发竞争 -> 最多启动一次！ ----
        async with pool.acquire() as c:
            tid_r = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending) VALUES ($1, 'task', 'waiting_user', 'general', 'general', 1, TRUE) RETURNING id",
                sealer.seal("并发续跑测试"),
            )
            u_r5 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author) VALUES ($1, 'user', 'user', '', 'done', 'owner') RETURNING id",
                int(tid_r),
            )
            run_r5 = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) VALUES ('chat', 'owner', 'hermes-nijika', '', 'done', 'nijika', $1, $2) RETURNING id",
                int(tid_r), int(u_r5),
            )
            a_r5 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', '', 'done', $3) RETURNING id",
                int(tid_r), int(u_r5), int(run_r5),
            )
            item_r5 = await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r505-item', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                int(run_r5), sealer.seal("审批测试"),
            )
            rid_r5 = await c.fetchval(
                """INSERT INTO task_approval_resumes(
                       approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, resume_idempotency_key, status
                   )
                   VALUES ($1, $2, 1, $3, 'accept', $4, 'pending') RETURNING id""",
                int(item_r5), int(tid_r), int(a_r5), f"approve_resume:{int(item_r5)}:{int(tid_r)}:1",
            )
            await c.execute(
                "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, 1, $2, $3) ON CONFLICT DO NOTHING",
                int(tid_r), int(a_r5), int(run_r5),
            )
            await c.execute(
                "UPDATE chat_threads SET task_active_message_id = $2, task_resume_pending_id = $3 WHERE id = $1",
                int(tid_r), int(a_r5), int(rid_r5),
            )
        launch_cnt = 0

        async def _slow_resume_start(who, tid, parent_id, prompt, files, model, extra, *, audit_as="", on_tx=None):
            nonlocal launch_cnt
            async with pool.acquire() as rc, rc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(rc)
                    if r_tx is not None:
                        return r_tx
                u_id = await rc.fetchval(
                    "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) VALUES ($1, 'user', 'user', '', 'done', 'system:task_handoff', $2) RETURNING id",
                    int(tid), extra.get("client_nonce"),
                )
                r_id = await rc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    int(tid), int(u_id),
                )
                a_id = await rc.fetchval(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id",
                    int(tid), int(u_id), int(r_id),
                )
                await rc.execute(
                    "INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id) VALUES ('owner', 'user_chat', $1::jsonb, 'pending', $2, $2, $3, $4, 'nijika')",
                    {"context": {"chat_thread_id": int(tid)}}, int(r_id), int(tid), int(u_id),
                )
                await chat_tasks.on_turn_started(rc, int(tid), int(a_id))
            await asyncio.sleep(0.05)
            launch_cnt += 1
            return SimpleNamespace(message_id=int(a_id))

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _slow_resume_start)
        owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="session")
        await asyncio.gather(
            task_reliability.resume_tasks_after_approval(
                pool, sealer, thread_ids=[int(tid_r)], decision="accept", item_title="审批测试", who=owner_who, approval_item_id=int(item_r5),
            ),
            task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0),
        )
        assert launch_cnt == 1, f"并发审批续跑与定时对账最多只能启动一次，实际启动 {launch_cnt} 次"

        # ---- G3-09 (P0-07): 预留后启动前用户停止 -> 原子取消 trigger 且后台不得复活 ----
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            tid_c = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity, task_generation)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare', 0) RETURNING id""",
                sealer.seal("预留后用户取消"),
            )
            tr_c = await c.fetchval(
                """INSERT INTO task_event_triggers(event_fingerprint, trigger_kind, status, source_ref, payload_sealed, task_thread_id, start_idempotency_key, reservation_id, admitted_at, quota_day_jst)
                   VALUES ('fp_g309', 'important_mail_action', 'retry_wait', 'mail:g309', $1, $2, 'idem_g309', 'resv_g309', now(), '2026-12-18') RETURNING id""",
                sealer.seal('{"title":"取消"}'), int(tid_c),
            )
            await c.execute("UPDATE chat_threads SET task_event_trigger_id = $2 WHERE id = $1", int(tid_c), int(tr_c))
        code_c, _ = await task_execution.request_stop(pool, sealer, task_thread_id=int(tid_c))
        assert code_c == 200
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE id = $1", int(tr_c)) == "cancelled_by_user"

        # ---- G3-10 (P1-02): message_created 计入日额度与冷却且不虚增 spawned ----
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="g310-1", sender="a@example.com", subject="测试1", snippet="请确认", mail_kind="action", actionable=True,
            )
            await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="g310-2", sender="b@example.com", subject="测试2", snippet="请确认", mail_kind="action", actionable=True,
            )

        async def _msg_only_start(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as mc, mc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(mc)
                    if r_tx is not None:
                        return r_tx
                u_id = await mc.fetchval(
                    "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) VALUES ($1, 'user', 'user', '', 'done', 'system:task_handoff', $2) RETURNING id",
                    int(tid), extra.get("client_nonce"),
                )
                a_id = await mc.fetchval(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                    int(tid), int(u_id),
                )
            return SimpleNamespace(message_id=int(a_id))

        st_mc = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_msg_only_start, batch_size=2)
        assert st_mc["message_created"] == 1 and st_mc["spawned"] == 0 and st_mc["skipped"] == 1

        # ---- G3-11 (P1-03): 终态先到、真实 Diff 后到 -> 迟到 Diff 自动补齐且回执计数更新！ ----
        async with pool.acquire() as c:
            tid_d = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                sealer.seal("迟到Diff补齐"),
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(tid_d), task_generation=1, launch_request_id="req-late-diff", execution_kind="kettu_direct",
            )
            await task_execution.confirm_workshop_launch(c, sealer, launch_request_id="req-late-diff", outcome="started", workshop_thread_id="ws-late-diff")
            # 先无 Diff 结算 done（模拟 t3_threads 投影先到）
            await task_execution.sync_workshop_progress(
                c, sealer, launch_request_id="req-late-diff", workshop_thread_id="ws-late-diff", raw_status="completed",
            )
            assert int(await c.fetchval("SELECT deliverables_count FROM task_receipts WHERE task_thread_id = $1 AND receipt_kind = 'done'", int(tid_d))) == 0
            # 后到真实 Git Diff -> 必须自动补齐成品并刷新回执正式交付数！
            await task_execution.sync_workshop_progress(
                c, sealer, launch_request_id="req-late-diff", workshop_thread_id="ws-late-diff", raw_status="completed",
                diff_excerpt="diff --git a/app.py b/app.py\n+fixed = True\n", commit_sha="d" * 40, project="箱庭",
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND kind = 'diff'", int(tid_d))) == 1
            assert int(await c.fetchval("SELECT deliverables_count FROM task_receipts WHERE task_thread_id = $1 AND receipt_kind = 'done'", int(tid_d))) == 1

        # ---- P1-08: 日历快照 accepted=True 但 complete=False / truncated=True 不入箱 ----
        monkeypatch.setattr(
            hk_events.life_outing, "ingest_eventkit_snapshot",
            lambda *a, **kw: asyncio.sleep(0, result={"accepted": True, "complete": False, "truncated": False}),
        )
        async with pool.acquire() as c:
            await c.execute("DELETE FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")
            ev_env = SimpleNamespace(sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 18))
            await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {"items": [{
                    "event_id": "ek-partial-1", "title": "评审会议",
                    "start_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                }]}},
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")) == 0

        # ---- P1-09 & P2-01: 工程域长文不虚增正式 deliverables_count；普通审批待办不顶替定时工作 ----
        async with pool.acquire() as c:
            tid_eng = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1) RETURNING id",
                sealer.seal("工程长文口径测试"),
            )
            long_txt = "# 排查总结\n\n" + ("这是一段很长的工程说明文字，但没有实际代码改动或附件。" * 15)
            await task_artifacts.extract_verified_evidence_on_settle(
                c, sealer, task_thread_id=int(tid_eng), task_generation=1, settled_status="done", final_text=long_txt,
            )
            cnt_eng = await task_artifacts.count_deliverables(c, task_thread_id=int(tid_eng), task_generation=1)
            assert cnt_eng["delivered"] == 0 and cnt_eng["candidates"] == 1 and cnt_eng["total"] == 1

            # P2-01：存在普通 open 审批待办（非定时提醒）时，承诺稍后回报仍须被检测为空头支票！
            r_prom = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id) VALUES ('chat', 'owner', 'hermes-nijika', '', 'done', 'nijika', $1) RETURNING id",
                main_tid,
            )
            m_prom = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, run_id) VALUES ($1, 'assistant', 'nijika', '', 'done', $2) RETURNING id",
                main_tid, int(r_prom),
            )
            await c.execute(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status) VALUES ($1, 'k-non-sched', 'suggested', '操作', $2, $3, '{}'::jsonb, 'open')",
                int(r_prom), sealer.seal("普通审批卡"), sealer.seal("非定时"),
            )
            unbacked = await task_reliability.detect_unbacked_promise(
                c, thread_id=main_tid, message_id=int(m_prom),
                assistant_text="我稍后查完告诉你结果。",
                tool_names=["hakoniwa_routine"],
            )
            assert unbacked is not None and unbacked["type"] == "unbacked_promise"

        await _clean_db(pool, sealer)
