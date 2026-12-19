"""Phase B R6 生产级红队硬门禁集成测试（R6-01 .. R6-12 + P1-B + P1-05）。

全部使用真实临时 PostgreSQL 数据库、真实生产路由与确定性并发屏障（严禁 sleep-only 假测试）：
- R6-01 (P0-A): HTTP 审批选择 later -> DB 约束拒写 later、多次定时消费与重启后零批准提示、零自动续跑、任务保持 waiting_user；
- R6-02 (P0-B): 审批决定提交后立即崩溃（跳过后续 HTTP 事务）-> 同事务持久化意图 & 孤立已决审批兜底均能恢复且仅消费一次；
- R6-03 (P0-C): 审批续跑换代（gen 1 -> gen 2）后延迟建立 run/inbox -> 绝不补造第二条 approve_resume:0:<tid>:2 意图；
- R6-04 (P0-C): 启动回调返回非 Response job 但数据库无真实完整链 -> 意图绝不得 completed；
- R6-05 (P0-D): 事件与审批续跑均处于 message_created 时用户停止 -> 两者原子取消、占位消息停机、后台不可复活；
- R6-06 (P0-D / P1-B): 确定性并发屏障下用户停止后旧消费者延迟成功或抛错 -> 取消结果不可逆、成功/失败指标不虚增；已入场取消/失败记录仍计入日配额与冷却；
- R6-07 (P0-E): 设备离线且 sync_after_t3_interrupt 本地乐观写入 interrupted -> 保持 stopping，直到真实在线新鲜设备观测确认；
- R6-08 (P0-E): 旧终态快照 sampled_at 早于本次 stop_requested_at / created_at -> 严禁认作本次终态；
- R6-09 (P1-C): iOS 两片/乱序/重复/截断/改期日历快照 -> 首片重要会议不漏、截断不生效、改期可重入、note 不泄明文；
- R6-10 (P1-D): 迟到附件缺少 run 时无法映射 task_turns -> 绝不错登最新代；携带原回合 assistant_message_id 时精确归属原代；
- R6-11 (P1-E): 必要工坊失败后普通换代不豁免，明确替代（supersedes_execution_id / 同 project target_key）并成功后解除阻塞并保留历史；
- R6-12 (P1-A / P1-05): 非法来源/空来源/宽泛 mail_search 全拦截（含基础工具与 hakoniwa_task），仅精确绑定 mail_read 放行；邮件草稿密文损坏/旧明文与合法空正文严格区分。
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest

from hakoniwa import (
    chat_main,
    chat_tasks,
    confirm_cards,
    event_coalescer,
    events as hk_events,
    mcp_tools,
    plain_chat,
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
                        task_approval_grants, task_approval_resumes, task_tool_journal,
                        task_turns, calendar_events, iphone_snapshots
               RESTART IDENTITY CASCADE"""
        )
        await workshop_state._save_nijika_watches(c, {})
        if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
            await c.execute("TRUNCATE t3_threads CASCADE")
        main_tid = int(await chat_main.ensure_main_thread(c, sealer))
    await proactivity_policy.save_policy(pool, {"event_tasks_mode": "off"}, actor="owner")
    return main_tid


async def _insert_real_turn_chain(
    conn: asyncpg.Connection,
    *,
    tid: int,
    client_nonce: str,
    trigger: str = "owner",
    create_run_inbox: bool = True,
) -> dict[str, int | None]:
    u_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) "
            "VALUES ($1, 'user', 'user', '', 'done', 'system:task_handoff', $2) RETURNING id",
            tid,
            client_nonce,
        )
    )
    r_id: int | None = None
    in_id: int | None = None
    if create_run_inbox:
        r_id = int(
            await conn.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                "VALUES ('chat', $1, 'hermes-nijika', '', 'running', 'nijika', $2, $3) RETURNING id",
                trigger,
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
                "VALUES ($1, 'user_chat', $2::jsonb, 'pending', $3, $3, $4, $5, 'nijika') RETURNING id",
                trigger,
                {"context": {"chat_thread_id": tid}},
                r_id,
                tid,
                u_id,
            )
        )
    await chat_tasks.on_turn_started(conn, tid, a_id)
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id}


async def test_r6_01_02_03_04_approval_semantics_atomic_crash_and_no_fake_completion(settings, monkeypatch):
    """R6-01 (later 零续跑) + R6-02 (decide 后崩溃原子恢复且仅消费一次) + R6-03 (换代延迟建链不造二意图) + R6-04 (无链不 completed)。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        headers = {"origin": "http://test"}

        # ---- R6-01: HTTP 选择 later -> DB 约束拒写 later、多次定时消费与重启后零批准提示、零续跑 ----
        async with pool.acquire() as c:
            tid_lat = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("稍后再说审批测试"),
                )
            )
            ch0 = await _insert_real_turn_chain(c, tid=tid_lat, client_nonce="init-lat")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch0["asst_id"])
            item_lat = int(
                await confirm_cards.create(
                    c, sealer, run_id=ch0["run_id"], key="r6-01-lat", mode="suggested", status="open",
                    kind="确认", title="低危延迟事项", why="测试稍后再说", action={"type": "none", "body": "ok"},
                )
            )
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", tid_lat)

            # DB 级 CHECK 必须拒绝直接写入 decision='later'
            with pytest.raises(asyncpg.CheckViolationError):
                await c.execute(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key
                       ) VALUES ($1, $2, 1, 'later', 'bad-later-nonce')""",
                    item_lat,
                    tid_lat,
                )

        # 真实 HTTP 请求 decision='later'
        r_lat = await ac.post(f"/api/butler/items/{item_lat}/decide", headers=headers, json={"decision": "later"})
        assert r_lat.status_code == 200, r_lat.text
        assert r_lat.json()["resumed_task_threads"] == []

        # 多次定时补偿 + 真实重启清理 -> 零续跑意图、零新增消息/run/inbox、任务保持 waiting_user
        for _ in range(3):
            st_lat = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert st_lat["resumed"] == 0
        await plain_chat.startup(pool)
        st_lat_after = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_lat_after["resumed"] == 0
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid_lat)) == 0
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_lat) == "waiting_user"
            assert await c.fetchval("SELECT COALESCE(task_resume_pending, FALSE) FROM chat_threads WHERE id = $1", tid_lat) is False
            assert int(await c.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id = $1 AND role = 'assistant'", tid_lat)) == 1
            assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", tid_lat)) == 1
            assert int(await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE origin_thread_id = $1", tid_lat)) == 1

        # ---- R6-02: 审批决定提交后立即终止进程（跳过 butler_http 后半段）-> 原决定恢复且仅消费一次 ----
        async with pool.acquire() as c:
            tid_crash = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("审批提交后崩溃测试"),
                )
            )
            ch_c = await _insert_real_turn_chain(c, tid=tid_crash, client_nonce="init-crash")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_c["asst_id"])
            item_crash = int(
                await confirm_cards.create(
                    c, sealer, run_id=ch_c["run_id"], key="r6-02-crash", mode="suggested", status="open",
                    kind="确认", title="崩溃恢复事项", why="测试断点A", action={"type": "none", "body": "ok"},
                )
            )
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", tid_crash)
            owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="session")
            # 只执行 confirm_cards.decide()，模拟在 butler_http.py:826 返回后立即进程崩溃（不调用 on_confirm_item_decided 与 resume_tasks_after_approval）
            decided_item = await confirm_cards.decide(c, server.state.brain.env(), item_crash, "reject", owner_who)
            assert decided_item["status"] == "rejected"
            # 同事务已经原子写入 task_approval_resumes（decision='reject'）！
            res_row = await c.fetchrow(
                "SELECT id, decision, status FROM task_approval_resumes WHERE approval_item_id = $1 AND task_thread_id = $2",
                item_crash, tid_crash,
            )
            assert res_row is not None and res_row["decision"] == "reject" and res_row["status"] == "pending"

        prompts_seen: list[str] = []

        async def _real_resume_start(who, tid, parent_id, prompt, files, model, extra, *, audit_as="", on_tx=None):
            prompts_seen.append(prompt)
            async with pool.acquire() as rc, rc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(rc)
                    if r_tx is not None:
                        return r_tx
                ch = await _insert_real_turn_chain(rc, tid=int(tid), client_nonce=str(extra.get("client_nonce") or ""))
            return SimpleNamespace(message_id=ch["asst_id"])

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _real_resume_start)
        st_rec1 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        st_rec2 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_rec1["resumed"] == 1 and st_rec2["resumed"] == 0
        assert len(prompts_seen) == 1 and "审批已拒绝" in prompts_seen[0]

        # 额外核验极端孤立断点 A（若连 task_approval_resumes 与 task_resume_pending 都不存在，仅 butler_items 已决）仍可由权威 butler_items.status 恢复
        async with pool.acquire() as c:
            tid_orph = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("孤立已决审批恢复"),
                )
            )
            ch_o = await _insert_real_turn_chain(c, tid=tid_orph, client_nonce="init-orph")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_o["asst_id"])
            item_orph = int(
                await confirm_cards.create(
                    c, sealer, run_id=ch_o["run_id"], key="r6-02-orph", mode="suggested", status="open",
                    kind="确认", title="孤立已决测试", why="测试极端断点A", action={"type": "none", "body": "ok"},
                )
            )
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", tid_orph)
            await c.execute("UPDATE butler_items SET status = 'rejected', decided_at = now() - interval '30 seconds' WHERE id = $1", item_orph)
        prompts_seen.clear()
        st_orph = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_orph["resumed"] == 1 and len(prompts_seen) == 1 and "审批已拒绝" in prompts_seen[0]

        # ---- R6-03: 续跑进入新代际后延迟建立 run/inbox -> 绝不补造第二条合成意图 ----
        async with pool.acquire() as c:
            tid_g = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                    sealer.seal("换代延迟建链防重造"),
                )
            )
            ch_g1 = await _insert_real_turn_chain(c, tid=tid_g, client_nonce="init-g1")
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_g1["asst_id"])
            item_g = int(
                await confirm_cards.create(
                    c, sealer, run_id=ch_g1["run_id"], key="r6-03-gen", mode="suggested", status="open",
                    kind="确认", title="延迟建链事项", why="测试R6-03", action={"type": "none", "body": "ok"},
                )
            )
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", tid_g)
            await confirm_cards.decide(c, server.state.brain.env(), item_g, "accept", owner_who)

        delayed_asst: dict[str, int] = {}

        async def _msg_only_resume_start(who, tid, parent_id, prompt, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as rc, rc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(rc)
                    if r_tx is not None:
                        return r_tx
                # 建 user+assistant 并推进 task_generation -> 2，但故意暂不建 butler_runs/nijika_inbox
                ch = await _insert_real_turn_chain(rc, tid=int(tid), client_nonce=str(extra.get("client_nonce") or ""), create_run_inbox=False)
                delayed_asst["user_id"] = int(ch["user_id"])
                delayed_asst["asst_id"] = int(ch["asst_id"])
            return SimpleNamespace(message_id=delayed_asst["asst_id"])

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _msg_only_resume_start)
        await task_reliability.resume_tasks_after_approval(
            pool, sealer, thread_ids=[tid_g], decision="accept", item_title="延迟建链事项", who=owner_who, approval_item_id=item_g,
        )
        # 此时线程已推进到第 2 代、task_resume_pending 仍为 TRUE、原意图为 message_created；再跑多轮定时对账绝不可补造第二条意图！
        for _ in range(3):
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_g)) == 2
            res_all = await c.fetch("SELECT id, status, resume_idempotency_key FROM task_approval_resumes WHERE task_thread_id = $1", tid_g)
            assert len(res_all) == 1 and res_all[0]["status"] == "message_created"
            assert not res_all[0]["resume_idempotency_key"].startswith("approve_resume:0:")
            # 补齐 run+inbox 后，对账一次晋升为 completed 并清 pending
            r_late = int(
                await c.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                    "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    tid_g, delayed_asst["user_id"],
                )
            )
            await c.execute("UPDATE chat_messages SET run_id = $2 WHERE id = $1", delayed_asst["asst_id"], r_late)
            await c.execute("UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1", delayed_asst["asst_id"], r_late)
            await c.execute(
                "INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id) "
                "VALUES ('owner', 'user_chat', '{}'::jsonb, 'pending', $1, $1, $2, $3, 'nijika')",
                r_late, tid_g, delayed_asst["user_id"],
            )
        st_prom = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st_prom["resumed"] == 1
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_approval_resumes WHERE task_thread_id = $1", tid_g) == "completed"
            assert await c.fetchval("SELECT COALESCE(task_resume_pending, FALSE) FROM chat_threads WHERE id = $1", tid_g) is False
            assert await c.fetchval("SELECT task_resume_pending_id FROM chat_threads WHERE id = $1", tid_g) is None

        # ---- R6-04: 启动回调返回 job 对象但数据库无真实完整链 -> 意图绝不得 completed ----
        async with pool.acquire() as c:
            tid_fake = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 1) RETURNING id",
                    sealer.seal("无DB链防假完成"),
                )
            )
            rid_fake = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status
                       ) VALUES (904, $1, 1, 'accept', $2, 'pending') RETURNING id""",
                    tid_fake, f"approve_resume:904:{tid_fake}:1",
                )
            )
            await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_fake, rid_fake)

        async def _no_db_chain_start(who, tid, parent_id, prompt, files, model, extra, *, audit_as="", on_tx=None):
            return SimpleNamespace(message_id=99999)

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _no_db_chain_start)
        res_fake = await task_reliability.resume_tasks_after_approval(
            pool, sealer, thread_ids=[tid_fake], decision="accept", item_title="无链测试", who=owner_who, approval_item_id=904, max_attempts=2,
        )
        assert res_fake == []
        async with pool.acquire() as c:
            st_fake = await c.fetchrow("SELECT status, last_error FROM task_approval_resumes WHERE id = $1", rid_fake)
            assert st_fake["status"] == "pending" and st_fake["last_error"] == "missing_launch_chain"
        await _clean_db(pool, sealer)


async def test_r6_05_06_stop_message_created_and_fencing_concurrency_barriers(settings, monkeypatch):
    """R6-05 (message_created 态双意图原子取消) + R6-06 (并发屏障下旧消费者延迟成功/抛错绝不覆盖取消且不增指标 + P1-B 不可变入场配额)。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")

        # ---- R6-05: 事件与审批续跑均处于 message_created 时用户停止 -> 两者原子取消 + 占位消息 stopped ----
        async with pool.acquire() as c:
            tid_mc = int(
                await c.fetchval(
                    """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity, task_generation)
                       VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare', 0) RETURNING id""",
                    sealer.seal("message_created停止测试"),
                )
            )
            ch_mc = await _insert_real_turn_chain(c, tid=tid_mc, client_nonce="idem_r605_ev", create_run_inbox=False)
            tr_mc = int(
                await c.fetchval(
                    """INSERT INTO task_event_triggers(
                           event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                           task_thread_id, start_idempotency_key, reservation_id, admitted_at, quota_day_jst,
                           started_message_id, claimed_by, lease_until, attempts, revision
                       )
                       VALUES ('fp_r605', 'important_mail_action', 'message_created', 'mail:r605', $1,
                               $2, 'idem_r605_ev', 'resv_r605', now(), '2026-12-18',
                               $3, 'w-old', now() + interval '90 seconds', 1, 2)
                       RETURNING id""",
                    sealer.seal('{"title":"r605"}'), tid_mc, ch_mc["asst_id"],
                )
            )
            rid_mc = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key,
                           status, claim_owner, lease_until, attempts, started_message_id, revision
                       )
                       VALUES (605, $1, 1, 'accept', 'idem_r605_res', 'message_created', 'w-res', now() + interval '90 seconds', 1, $2, 2)
                       RETURNING id""",
                    tid_mc, ch_mc["asst_id"],
                )
            )
            await c.execute("UPDATE chat_threads SET task_event_trigger_id = $2, task_resume_pending = TRUE, task_resume_pending_id = $3 WHERE id = $1", tid_mc, tr_mc, rid_mc)

        code_s, _ = await task_execution.request_stop(pool, sealer, task_thread_id=tid_mc)
        assert code_s == 200
        async with pool.acquire() as c:
            tr_after = await c.fetchrow("SELECT status, claimed_by, revision FROM task_event_triggers WHERE id = $1", tr_mc)
            ar_after = await c.fetchrow("SELECT status, claim_owner, revision FROM task_approval_resumes WHERE id = $1", rid_mc)
            msg_after = await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_mc["asst_id"])
            assert tr_after["status"] == "cancelled_by_user" and tr_after["claimed_by"] == "" and int(tr_after["revision"]) == 3
            assert ar_after["status"] == "cancelled" and ar_after["claim_owner"] == "" and int(ar_after["revision"]) == 3
            assert msg_after == "stopped"

        # ---- R6-06 + P1-B: 确定性并发屏障——旧消费者延迟成功或抛错均不可覆盖用户取消，且成功/失败指标不增加；取消后入场记录仍占冷却与配额 ----
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="r606-race-1", sender="vip@example.com", subject="竞态测试1", snippet="请处理", mail_kind="action", actionable=True,
            )

        entered_start = asyncio.Event()
        allow_finish = asyncio.Event()
        captured_tid: list[int] = []

        async def _barrier_success_start(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            captured_tid.append(int(tid))
            entered_start.set()
            await allow_finish.wait()
            # 模拟旧消费者在用户停止后才“延迟返回成功”且试图绕过 on_tx（直接返回非 Response）
            return SimpleNamespace(message_id=77701)

        consumer_task = asyncio.create_task(
            task_events.process_pending_triggers(pool, sealer, start_turn_fn=_barrier_success_start, batch_size=1)
        )
        await asyncio.wait_for(entered_start.wait(), timeout=5.0)
        # 在旧消费者持租约期间，用户点击停止
        code_r606, _ = await task_execution.request_stop(pool, sealer, task_thread_id=captured_tid[0])
        assert code_r606 == 200
        allow_finish.set()
        st_race = await asyncio.wait_for(consumer_task, timeout=5.0)
        assert st_race["spawned"] == 0 and st_race["message_created"] == 0 and st_race["failed"] == 0
        async with pool.acquire() as c:
            tr_r606 = await c.fetchrow("SELECT status, admitted_at FROM task_event_triggers WHERE source_ref = 'mail:r606-race-1'")
            assert tr_r606["status"] == "cancelled_by_user" and tr_r606["admitted_at"] is not None

        # P1-B 验证：刚刚已入场但被用户取消的 mail 事件，其 admitted_at 不可变，必须依然触发同类别冷却！
        async with pool.acquire() as c:
            await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="r606-cool-2", sender="vip@example.com", subject="冷却验证2", snippet="请处理", mail_kind="action", actionable=True,
            )
        st_cool = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_barrier_success_start, batch_size=1)
        assert st_cool["skipped"] == 1 and st_cool["admitted"] == 0
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE source_ref = 'mail:r606-cool-2'") == "skipped_cooldown"

        # 旧消费者在用户停止后延迟抛错 -> 绝不可把 cancelled_by_user 改写成 retry_wait/start_failed，且 failed 指标必须为 0
        async with pool.acquire() as c:
            await task_events.maybe_enqueue_finance_anomaly_trigger(
                c, sealer, ref_id="r606-err-1", merchant="GCP", amount=200.0, currency="USD",
            )
        entered_err = asyncio.Event()
        allow_err = asyncio.Event()
        err_tid: list[int] = []

        async def _barrier_error_start(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            err_tid.append(int(tid))
            entered_err.set()
            await allow_err.wait()
            raise RuntimeError("late_timeout_after_user_stop")

        err_task = asyncio.create_task(
            task_events.process_pending_triggers(pool, sealer, start_turn_fn=_barrier_error_start, batch_size=1)
        )
        await asyncio.wait_for(entered_err.wait(), timeout=5.0)
        await task_execution.request_stop(pool, sealer, task_thread_id=err_tid[0])
        allow_err.set()
        st_err = await asyncio.wait_for(err_task, timeout=5.0)
        assert st_err["failed"] == 0 and st_err["spawned"] == 0
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE source_ref = 'finance:r606-err-1'") == "cancelled_by_user"
        await _clean_db(pool, sealer)


async def test_r6_07_08_offline_local_optimistic_and_stale_snapshot_guards(settings, monkeypatch):
    """R6-07 (设备离线 + 本地乐观 interrupted 绝不伪造停止) + R6-08 (旧终态快照早于本次启动/停止绝不认作本次终态)。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ---- R6-07: 设备离线，本地投影已由 sync_after_t3_interrupt 写成 interrupted -> 必须保持 stopping ----
        async with pool.acquire() as c:
            tid_off = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                    sealer.seal("离线本地投影防伪造"),
                )
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_off, task_generation=1, launch_request_id="req-r607", execution_kind="kettu_direct",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-r607", outcome="started", workshop_thread_id="ws-r607",
            )
            await c.execute(
                "INSERT INTO t3_threads(environment_id, thread_id, status, local_optimistic) VALUES ($1, 'ws-r607', 'running', FALSE)",
                workshop_kettu.ENV_ID,
            )

        # 工坊侧中断 -> 写入 t3_threads.status='interrupted', local_optimistic=TRUE 且 task_executions='stopping'
        await workshop_state.sync_after_t3_interrupt(server.state, env_id=workshop_kettu.ENV_ID, thread_id="ws-r607")
        # 设备离线 + 快照不可用
        monkeypatch.setattr(workshop_kettu, "is_online", lambda: False)
        monkeypatch.setattr(
            workshop_kettu, "get_snapshot",
            lambda: {"online": False, "sampled_at": datetime.now(timezone.utc).isoformat(), "threads": [{"thread_id": "ws-r607", "status": "interrupted"}]},
        )
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET last_observed_at = now() - interval '30 seconds', next_stop_retry_at = NULL WHERE launch_request_id = 'req-r607'")
        await event_coalescer.flush_due(pool, sealer)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-r607'") == "stopping"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_off) == "running"

        # ---- R6-08: 设备在线，但快照 sampled_at 早于本次 stop_requested_at -> 严禁采信旧终态！ ----
        monkeypatch.setattr(workshop_kettu, "is_online", lambda: True)
        monkeypatch.setattr(workshop_kettu, "rpc_call", lambda *a, **kw: asyncio.sleep(0, result={"ok": True}))
        stale_iso = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        monkeypatch.setattr(
            workshop_kettu, "get_snapshot",
            lambda: {"online": True, "sampled_at": stale_iso, "threads": [{"thread_id": "ws-r607", "status": "interrupted"}]},
        )
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET last_observed_at = now() - interval '30 seconds', next_stop_retry_at = now() - interval '1 second' WHERE launch_request_id = 'req-r607'")
        await event_coalescer.flush_due(pool, sealer)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-r607'") == "stopping"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_off) == "running"

        # 只有在线且 sampled_at 晚于 stop_requested_at 的真实设备观测才确认收敛 stopped！
        fresh_iso = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
        monkeypatch.setattr(
            workshop_kettu, "get_snapshot",
            lambda: {"online": True, "sampled_at": fresh_iso, "threads": [{"thread_id": "ws-r607", "status": "interrupted"}]},
        )
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET last_observed_at = now() - interval '30 seconds', next_stop_retry_at = now() - interval '1 second' WHERE launch_request_id = 'req-r607'")
        await event_coalescer.flush_due(pool, sealer)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-r607'") == "stopped"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_off) == "stopped"
        await _clean_db(pool, sealer)


async def test_r6_09_10_11_12_multipart_calendar_late_files_supersede_and_security(settings, monkeypatch):
    """R6-09 (两片/乱序/截断/改期日历) + R6-10 (无 run 迟到附件防错登) + R6-11 (失败工坊显式替代) + R6-12 (event_prepare 严格来源校验 & P1-05 草稿密文校验)。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        ev_env = SimpleNamespace(sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 18))
        t_meet = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(second=0, microsecond=0)

        # ---- R6-09: 两片日历快照（重要会议仅在首片），含乱序、重复、截断阻断与改期重触发 ----
        async with pool.acquire() as c:
            # 1) 两片正常顺序：part 0 有重要会议，part 1 仅普通日程
            out0 = await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 10, "total": 2, "part": 0, "truncated": False,
                    "items": [{"event_id": "m-part0", "title": "架构评审会议", "start_at": t_meet.isoformat(), "attendees": ["Alice"]}],
                }},
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")) == 0
            out1 = await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 10, "total": 2, "part": 1, "truncated": False,
                    "items": [{"event_id": "plain-part1", "title": "买牛奶", "start_at": t_meet.isoformat()}],
                }},
            )
            assert "merged_items" not in (out1.note or "") and "架构评审会议" not in (out1.note or "")
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")) == 1
            # 重复收到 part 1 不重复入箱
            await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 10, "total": 2, "part": 1, "truncated": False,
                    "items": [{"event_id": "plain-part1", "title": "买牛奶", "start_at": t_meet.isoformat()}],
                }},
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")) == 1

            # 2) 首片 truncated=True + 次片 truncated=False -> 整代视为截断，绝不触发！
            t_meet_trunc = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(second=0, microsecond=0)
            await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 11, "total": 2, "part": 0, "truncated": True,
                    "items": [{"event_id": "m-trunc", "title": "截断测试会议", "start_at": t_meet_trunc.isoformat()}],
                }},
            )
            await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 11, "total": 2, "part": 1, "truncated": False,
                    "items": [],
                }},
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")) == 1

            # 3) 乱序（先 part 1 后 part 0）+ 改期（新开始时间）-> 恢复后准确生成新候选！
            t_meet_resched = t_meet + timedelta(hours=2)
            await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 12, "total": 2, "part": 1, "truncated": False,
                    "items": [{"event_id": "plain-part1", "title": "买牛奶", "start_at": t_meet.isoformat()}],
                }},
            )
            await hk_events._iphone_eventkit_snapshot(
                ev_env, c,
                {"kind": "calendar_events", "payload": {
                    "installation_id": "ios-r609", "snapshot_seq": 12, "total": 2, "part": 0, "truncated": False,
                    "items": [{"event_id": "m-part0", "title": "架构评审会议", "start_at": t_meet_resched.isoformat(), "attendees": ["Alice"]}],
                }},
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")) == 2

        # ---- R6-10: 旧回合迟到附件缺少 run 时绝不错登最新代；携带原回合 assistant_message_id 时精确归原代 ----
        async with pool.acquire() as c:
            tid_att = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'research', 'research', 0) RETURNING id",
                    sealer.seal("迟到附件代际测试"),
                )
            )
            ch_a1 = await _insert_real_turn_chain(c, tid=tid_att, client_nonce="att-g1")
            ch_a2 = await _insert_real_turn_chain(c, tid=tid_att, client_nonce="att-g2")
            assert int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_att)) == 2

            fake_img = [("fid_no_run", sealer.seal("old_report.pdf"), "application/pdf", 1234, b"pdf")]
            # 既无 run_id 又无 assistant_message_id -> 绝不可错登到第 2 代！
            saved_unknown = await task_artifacts.record_bridge_reply_files(
                c, sealer, ctx_dict={"chat_thread_id": tid_att}, image_rows=fake_img,
                reply_text="见附件 /api/chat/files/fid_no_run", run_id=None, assistant_message_id=None,
            )
            assert saved_unknown == []
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = 2", tid_att)) == 0

            # 无 run_id 但有明确的第 1 代 assistant_message_id -> 精确归入第 1 代！
            saved_g1 = await task_artifacts.record_bridge_reply_files(
                c, sealer, ctx_dict={"chat_thread_id": tid_att}, image_rows=fake_img,
                reply_text="见附件 /api/chat/files/fid_no_run", run_id=None, assistant_message_id=ch_a1["asst_id"],
            )
            assert len(saved_g1) == 1
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = 1", tid_att)) == 1
            assert int(await c.fetchval("SELECT count(*) FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = 2", tid_att)) == 0

        # ---- R6-11 / R7-01 & R7-02: 同项目独立新工坊绝不自动替代旧失败；仅显式 supersedes_execution_id 才解除旧履约阻塞并保留历史 ----
        async with pool.acquire() as c:
            tid_sup = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("工坊失败替代测试"),
                )
            )
            ch_s1 = await _insert_real_turn_chain(c, tid=tid_sup, client_nonce="sup-g1")
            eid_a = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_sup, task_generation=1, launch_request_id="req-sup-a",
                execution_kind="kettu_delivery", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed' WHERE id = $1", eid_a)
            # 普通换代（gen 2）开启同项目独立工单 B（未传 supersedes_execution_id）-> 绝不可自动替代 A！
            ch_s2 = await _insert_real_turn_chain(c, tid=tid_sup, client_nonce="sup-g2")
            eid_indep = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_sup, task_generation=2, launch_request_id="req-sup-indep",
                execution_kind="kettu_delivery", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'done' WHERE id = $1", eid_indep)
            assert await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_a) is None
            sum_indep = await task_execution.summarize_required_executions(c, task_thread_id=tid_sup, task_generation=2)
            assert sum_indep["has_failed"] is True

            # 明确指定 supersedes_execution_id=eid_a 的重试工坊 B 成功后 -> 原子登记 A 被 B 替代，保留 A 历史，解除阻塞并成功结案！
            eid_b = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_sup, task_generation=2, launch_request_id="req-sup-b",
                execution_kind="kettu_delivery", target_key="箱庭", supersedes_execution_id=eid_a,
            )
            assert int(await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_a)) == eid_b
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_a) == "failed"
            await c.execute("UPDATE task_executions SET execution_status = 'done' WHERE id = $1", eid_b)
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", ch_s2["asst_id"])
            settled_sup = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid_sup, expected_generation=2, chat_settled_status="done",
            )
            assert settled_sup["status"] == "done"

        # ---- R6-12: event_prepare 严格来源与读取约束 + P1-05 权威草稿密文核验 ----
        # 1) 空来源/格式错误来源 -> 连 hakoniwa_task 和基础只读工具也一律拒绝！
        for bad_binding in [
            {"trigger_kind": "important_mail_action", "event_source_ref": ""},
            {"trigger_kind": "important_mail_action", "event_source_ref": "mail:"},
            {"trigger_kind": "important_mail_action", "event_source_ref": "wrong_prefix:123"},
            {"trigger_kind": "unknown_kind", "event_source_ref": "mail:123"},
        ]:
            for tool_n, tool_a in [
                ("hakoniwa_task", {"op": "update"}),
                ("hakoniwa_nijika_context", {}),
                ("mail_read", {"id": "123"}),
            ]:
                ok_b, _ = mcp_tools._event_prepare_tool_allowed(bad_binding, tool_n, tool_a)
                assert ok_b is False, f"非法来源 {bad_binding} 不应放行 {tool_n}"

        # 2) 合法邮件触发源 -> 禁止宽泛 mail_search、禁止读非绑定邮件、允许精确读绑定邮件
        good_mail = {"trigger_kind": "important_mail_action", "event_source_ref": "mail:msg-bound-42"}
        assert mcp_tools._event_prepare_tool_allowed(good_mail, "mail_search", {"query": ""})[0] is False
        assert mcp_tools._event_prepare_tool_allowed(good_mail, "mail_read", {"id": ""})[0] is False
        assert mcp_tools._event_prepare_tool_allowed(good_mail, "mail_read", {"id": "msg-other-99"})[0] is False
        assert mcp_tools._event_prepare_tool_allowed(good_mail, "mail_read", {"id": "msg-bound-42"})[0] is True
        assert mcp_tools._event_prepare_tool_allowed(good_mail, "hakoniwa_task", {"op": "update"})[0] is True

        # 3) P1-05：严格区分合法空正文、正常密文、损坏密文与未封存旧明文
        assert task_artifacts.open_authoritative_mail_field(sealer, "") == (True, "", "empty")
        sealed_s = sealer.seal("真实邮件标题")
        assert task_artifacts.open_authoritative_mail_field(sealer, sealed_s) == (True, "真实邮件标题", "sealed_ok")
        assert task_artifacts.open_authoritative_mail_field(sealer, "enc:v1:corrupted_garbage!!!") == (False, "", "corrupted_cipher")
        assert task_artifacts.open_authoritative_mail_field(sealer, "enc:corrupted_garbage!!!") == (False, "", "corrupted_cipher")
        assert task_artifacts.open_authoritative_mail_field(sealer, "unsealed legacy plaintext") == (False, "", "unsealed_legacy")

        await _clean_db(pool, sealer)
