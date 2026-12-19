"""Phase B R4 独立生产链路硬集成测试（R4-01 .. R4-10 + P1/P2 全覆盖）。

铁律：
- R4-01：禁止替换 workshop_delivery.qualified，真实走主聊 -> hakoniwa_task(spawn) -> 任务次对话 -> workshop_kettu.route() -> qualified() -> register_start_watch()；
- R4-02/R4-03：设备离线 / RPC 超时 / RPC 已受理 / 自动交付审查中停止，绝不自造已停止终态；
- R4-04：跨审批继承必要执行器（effective_generation）三组终态（failed / stopped / done）；
- R4-05：自动交付权威完成后执行器同步丢失 -> reconcile_pending_executions 自动恢复；
- R4-06：真实 Principal("event_prepare") 走真实 butler_runs(trigger='event_prepare:event_prepare')，可调 hakoniwa_task(update/complete)，受资源级隔离约束；
- R4-07：真实 plain_chat.start_turn()（零替身事务！）中关闭策略 -> 事务回滚后独立短事务正确落定 skipped_policy + stopped；
- R4-08：消息已提交、run/inbox 未建前崩溃 -> reconcile 不误判 spawned，recover_launch_fn 恢复原消息，最终仅一个真实 run+inbox；
- R4-09：自动交付 consume() 保存真实 Git Diff 与审查报告分离；直连工坊不自获 acceptance_verified；
- R4-10：模拟 R2 旧版 248 表结构 + 历史重复终态回执 -> 执行 249_phase_b_r3_upgrade.sql 完整升级验证。
"""
from __future__ import annotations

import asyncio
import json
import secrets
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest

from hakoniwa import (
    chat_main,
    chat_tasks,
    events as hk_events,
    finance_mail_ingest,
    mcp_tools,
    nijika_bridge,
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


async def _reset_state(pool: asyncpg.Pool, sealer: Sealer) -> int:
    async with pool.acquire() as c:
        await c.execute(
            """TRUNCATE chat_threads, chat_messages, chat_files, butler_runs, butler_items,
                        butler_chat_items, nijika_inbox, task_executions, task_artifact_evidence,
                        task_event_triggers, task_receipts, task_receipts_dedup_archive,
                        task_approval_grants, task_tool_journal, calendar_events
               RESTART IDENTITY CASCADE"""
        )
        await workshop_state._save_nijika_watches(c, {})
        main_tid = int(await chat_main.ensure_main_thread(c, sealer))
    await proactivity_policy.save_policy(pool, {"event_tasks_mode": "off"}, actor="owner")
    return main_tid


async def _seed_real_main_turn(pool: asyncpg.Pool, sealer: Sealer, main_tid: int) -> dict[str, int]:
    """写入完整真实的主聊本人回合（user author='' -> butler_runs owner -> nijika_inbox claimed -> assistant）。"""
    async with pool.acquire() as c:
        u_mid = await c.fetchval(
            """INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, finished_at)
               VALUES ($1, 'user', 'user', $2, 'done', '', now()) RETURNING id""",
            main_tid,
            sealer.seal(json.dumps([{"type": "text", "text": "帮我把箱庭的自动交付链路修好"}], ensure_ascii=False)),
        )
        req_ctx = {"chat_thread_id": main_tid, "main_thread": True, "wake": {"trusted_input": True}}
        run_id = await c.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, input, status, request_context, persona_id, origin_thread_id, origin_message_id)
               VALUES ('chat', 'owner', 'hermes-nijika', $1, 'running', $2, 'nijika', $3, $4) RETURNING id""",
            sealer.seal("帮我把箱庭的自动交付链路修好"),
            sealer.seal(json.dumps(req_ctx, ensure_ascii=False)),
            main_tid,
            int(u_mid),
        )
        asst_mid = await c.fetchval(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id)
               VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id""",
            main_tid,
            int(u_mid),
            int(run_id),
        )
        inbox_id = await c.fetchval(
            """INSERT INTO nijika_inbox(
                   sender, task_kind, payload, bridge_status, run_id, origin_run_id,
                   origin_thread_id, origin_message_id, persona_id
               )
               VALUES ('owner', 'user_chat', $1::jsonb, 'claimed', $2, $2, $3, $4, 'nijika')
               RETURNING id""",
            {"context": req_ctx},
            int(run_id),
            main_tid,
            int(u_mid),
        )
    return {"user_mid": int(u_mid), "asst_mid": int(asst_mid), "run_id": int(run_id), "inbox_id": int(inbox_id)}


async def _seed_real_task_turn_from_handoff(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    task_tid: int,
    trigger: str = "owner",
    sender: str = "owner",
    user_author: str = "system:task_handoff",
    extra_ctx: dict[str, Any] | None = None,
) -> dict[str, int]:
    """在真实任务次对话（system:task_handoff）上建立真实 user/assistant/butler_runs/nijika_inbox。"""
    async with pool.acquire() as c:
        u_mid = await c.fetchval(
            """INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, finished_at)
               VALUES ($1, 'user', 'user', $2, 'done', $3, now()) RETURNING id""",
            task_tid,
            sealer.seal(json.dumps([{"type": "text", "text": "任务交接执行"}], ensure_ascii=False)),
            user_author,
        )
        req_ctx = {
            "chat_thread_id": task_tid,
            "task_thread": True,
            "wake": {"trusted_input": True},
            **(extra_ctx or {}),
        }
        run_id = await c.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, input, status, request_context, persona_id, origin_thread_id, origin_message_id)
               VALUES ('chat', $1, 'hermes-nijika', $2, 'running', $3, 'nijika', $4, $5) RETURNING id""",
            trigger,
            sealer.seal("任务交接执行"),
            sealer.seal(json.dumps(req_ctx, ensure_ascii=False)),
            task_tid,
            int(u_mid),
        )
        asst_mid = await c.fetchval(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id)
               VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id""",
            task_tid,
            int(u_mid),
            int(run_id),
        )
        gen = await chat_tasks.on_turn_started(c, task_tid, int(asst_mid))
        inbox_id = await c.fetchval(
            """INSERT INTO nijika_inbox(
                   sender, task_kind, payload, bridge_status, run_id, origin_run_id,
                   origin_thread_id, origin_message_id, persona_id
               )
               VALUES ($1, 'user_chat', $2::jsonb, 'claimed', $3, $3, $4, $5, 'nijika')
               RETURNING id""",
            sender,
            {"context": req_ctx},
            int(run_id),
            task_tid,
            int(u_mid),
        )
    return {"user_mid": int(u_mid), "asst_mid": int(asst_mid), "run_id": int(run_id), "inbox_id": int(inbox_id), "gen": int(gen or 0)}


async def test_r4_01_02_03_09_real_delegation_honest_stop_and_real_diff(settings, monkeypatch):
    """R4-01（零 mock qualified 真实主聊派单->自动交付）+ R4-02（离线/超时/受理停止保 202）+ R4-03（自动交付审查期停止真实活动 session）+ R4-09（真实 Git Diff 与审查摘要分离）。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        main_tid = await _reset_state(pool, sealer)
        headers = {"origin": "http://test"}
        owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed", "nijika"}), via="session")

        main_seed = await _seed_real_main_turn(pool, sealer, main_tid)
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": main_seed["inbox_id"], "run_id": main_seed["run_id"], "lane": "main"},
        )

        # ---- R4-01: 真实 hakoniwa_task(spawn) -> 任务次对话(system:task_handoff) -> 真实 workshop_kettu.route() -> 真实 workshop_delivery.qualified() ----
        async def _fake_launch_task(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            res_seed = await _seed_real_task_turn_from_handoff(pool, sealer, task_tid=int(tid))
            return SimpleNamespace(message_id=res_seed["asst_mid"], _seed=res_seed)

        monkeypatch.setitem(chat_tasks._runtime_hooks, "start_turn", _fake_launch_task)
        sp = await chat_tasks.hakoniwa_task_op(
            server.state,
            owner_who,
            op="spawn",
            title="修复自动交付链路",
            goal="走真实 Kettu 自动交付并验收",
            specialist="engineering",
        )
        assert sp["ok"] is True
        task_tid = int(sp["task_thread_id"])

        async with pool.acquire() as c:
            task_inbox_id = await c.fetchval(
                "SELECT id FROM nijika_inbox WHERE origin_thread_id = $1 ORDER BY id DESC LIMIT 1",
                task_tid,
            )
            assert task_inbox_id is not None
            # 确认任务次对话首轮用户消息保留 system:task_handoff（绝未伪装 author=''）
            u_auth = await c.fetchval(
                "SELECT author FROM chat_messages WHERE thread_id = $1 AND role = 'user' ORDER BY id DESC LIMIT 1",
                task_tid,
            )
            assert u_auth == "system:task_handoff"
            # 真实 qualified() 零 mock 必须通过！
            assert await workshop_delivery.qualified(c, int(task_inbox_id), task_tid, sealer) is True

        # 通过真实 workshop_kettu.route() 发起自动交付（内部走真实 qualified -> reserve_start_receipt -> register_start_watch）
        deliv_proj = next(iter(workshop_kettu.DELIVERY_PROJECTS))
        routed = await workshop_kettu.route(
            server.state,
            task=int(task_inbox_id),
            chat=task_tid,
            project=deliv_proj,
            environment="kettu-studio",
            provider="",
            model="",
            value="",
            title="修复自动交付链路",
            goal="完成 R4 真实 Git Diff 与审查验收",
            observe=None,
        )
        assert routed["ok"] is True, f"真实自动交付 route 失败: {routed}"
        root_req = str(routed["root"])
        w_key = f"{workshop_kettu.ENV_ID}:{root_req}"

        # 验证 event_prepare 任务严格被真实 qualified() 拒绝
        async with pool.acquire() as c:
            ep_tid = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare') RETURNING id""",
                sealer.seal("事件预备任务"),
            )
        ep_seed = await _seed_real_task_turn_from_handoff(
            pool, sealer, task_tid=int(ep_tid), trigger="event_prepare:event_prepare", sender="event_prepare:event_prepare"
        )
        async with pool.acquire() as c:
            assert await workshop_delivery.qualified(c, ep_seed["inbox_id"], int(ep_tid), sealer) is False

        # ---- R4-09: 自动交付 consume() 保存真实 Git Diff，与审查摘要严格分离；直连工坊不自获 acceptance_verified ----
        base_sha = "1" * 40
        head_sha = "2" * 40
        real_git_diff = (
            "diff --git a/hakoniwa/demo.py b/hakoniwa/demo.py\n"
            "--- a/hakoniwa/demo.py\n+++ b/hakoniwa/demo.py\n@@ -1 +1 @@\n-old = 1\n+new = 2\n"
        )
        async with pool.acquire() as c:
            watch_init = (await workshop_state._load_nijika_watches(c))[w_key]
        d_copy = dict(watch_init["review_policy"]["delivery"])
        d_copy["steps"] = list(d_copy.get("steps") or [])
        dev_detail = {
            "meta": {"latest_run_id": "run-dev-1", "thread_id": "kettu-sess-dev-1", "model": "gemini-4-hydrogen", "provider": "antigravity"},
            "messages": [{"role": "assistant", "run_id": "run-dev-1", "text": f"```json\n{json.dumps({'base': base_sha, 'head': head_sha, 'result': 'ready', 'evidence': '已实现核心改动并跑通单测'})}\n```"}],
            "activities": [
                {"run_id": "run-dev-1", "type": "command_execution", "command": "git rev-parse HEAD", "status": "completed", "exit_code": 0, "detail": head_sha},
                {"run_id": "run-dev-1", "type": "command_execution", "command": "pytest -q", "status": "completed", "exit_code": 0, "detail": "12 passed"},
            ],
            "git": {"diff_excerpt": real_git_diff, "diff_truncated": False, "files_changed": ["hakoniwa/demo.py"], "branch": "feat/r4-demo"},
        }
        workshop_delivery.consume(d_copy, dev_detail, sealer, deliv_proj)
        assert d_copy["phase"] == "review"
        assert d_copy["git_diff_sealed"] != ""
        assert await workshop_delivery._store(server.state, w_key, watch_init, d_copy) is True

        for stage_role, run_id_s, ev_text in [
            ("review", "run-rev-1", "独立审查结论：逻辑闭环无 P0/P1"),
            ("accept", "run-acc-1", "独立验收通过：12 passed"),
        ]:
            async with pool.acquire() as c:
                cur_w = (await workshop_state._load_nijika_watches(c))[w_key]
            d_next = dict(cur_w["review_policy"]["delivery"])
            d_next["steps"] = list(d_next.get("steps") or [])
            st_detail = {
                "meta": {"latest_run_id": run_id_s, "thread_id": f"kettu-sess-{stage_role}", "model": "gemini-4-carbon", "provider": "antigravity"},
                "messages": [{"role": "assistant", "run_id": run_id_s, "text": f"```json\n{json.dumps({'base': base_sha, 'head': head_sha, 'result': 'pass', 'evidence': ev_text})}\n```"}],
                "activities": [
                    {"run_id": run_id_s, "type": "command_execution", "command": "git rev-parse HEAD", "status": "completed", "exit_code": 0, "detail": head_sha},
                    {"run_id": run_id_s, "type": "command_execution", "command": "pytest -q", "status": "completed", "exit_code": 0, "detail": "12 passed"},
                ],
            }
            workshop_delivery.consume(d_next, st_detail, sealer, deliv_proj)
            assert await workshop_delivery._store(server.state, w_key, cur_w, d_next) is True

        async with pool.acquire() as c:
            gen_t = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", task_tid))
            arts = await c.fetch(
                "SELECT kind, verification_level, delivery_state, source_ref, payload_sealed FROM task_artifact_evidence WHERE task_thread_id = $1 AND task_generation = $2 ORDER BY id ASC",
                task_tid, gen_t,
            )
            diff_art = next((a for a in arts if a["kind"] == "diff"), None)
            rep_art = next((a for a in arts if a["kind"] == "markdown" and a["source_ref"].startswith("kettu_review:")), None)
            assert diff_art is not None and rep_art is not None
            diff_content = sealer.open(diff_art["payload_sealed"])
            rep_content = sealer.open(rep_art["payload_sealed"])
            assert "diff --git a/hakoniwa/demo.py" in diff_content
            assert "独立审查结论" not in diff_content
            assert "独立审查结论" in rep_content and "独立验收通过" in rep_content
            assert diff_art["verification_level"] == "acceptance_verified" and diff_art["delivery_state"] == "delivered"

            # 验证直连工坊 eff_st=='done' 无独立验收时只能得 source_verified，不能自获 acceptance_verified
            dir_tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                sealer.seal("直连工坊测试"),
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(dir_tid), task_generation=1, launch_request_id="req-direct-1", execution_kind="kettu_direct",
            )
            await task_execution.sync_workshop_progress(
                c, sealer, launch_request_id="req-direct-1", workshop_thread_id="ws-direct-1",
                raw_status="completed", diff_excerpt=real_git_diff, commit_sha=head_sha,
                project="hakoniwa", acceptance_verified=False,
            )
            dir_vlevel = await c.fetchval(
                "SELECT verification_level FROM task_artifact_evidence WHERE task_thread_id = $1 AND kind = 'diff'",
                int(dir_tid),
            )
            assert dir_vlevel == "source_verified"

        # ---- R4-02 & R4-03: 离线/超时/受理/自动交付审查期停止测试 ----
        async with pool.acquire() as c:
            stop_tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                sealer.seal("停止协调测试"),
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(stop_tid), task_generation=1, launch_request_id="req-stop-deliv", execution_kind="kettu_delivery",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-stop-deliv", outcome="queued",
                workshop_root_id="root-deliv-77", workshop_thread_id="root-deliv-77", execution_kind="kettu_delivery",
            )
            w_stop_key = f"{workshop_kettu.ENV_ID}:root-deliv-77"
            await workshop_state._save_nijika_watches(c, {
                w_stop_key: {
                    "env_id": workshop_kettu.ENV_ID,
                    "thread_id": "root-deliv-77",
                    "project": "hakoniwa",
                    "title": "自动交付审查中",
                    "tell_thread": int(stop_tid),
                    "rev": 2,
                    "review_policy": {
                        "delivery": {
                            "phase": "review", "engine": "kettu", "session": "kettu-real-review-sess-77",
                            "claimed_at": datetime.now(timezone.utc).isoformat(), "task": int(task_inbox_id),
                            "initial_request": "req-stop-deliv", "steps": [],
                        }
                    },
                }
            })
            if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
                await c.execute(
                    "INSERT INTO t3_threads(environment_id, thread_id, status) VALUES ($1, $2, 'running') ON CONFLICT (environment_id, thread_id) DO UPDATE SET status='running'",
                    workshop_kettu.ENV_ID, "kettu-real-review-sess-77",
                )

        # 场景 1：Kettu 离线 -> 必须返回 202，数据库严禁出现假 stopped / 假 interrupted！
        monkeypatch.setattr(workshop_kettu, "is_online", lambda: False)
        r_off = await ac.post(f"/api/chat/tasks/{stop_tid}/stop", headers=headers, json={})
        assert r_off.status_code == 202 and r_off.json()["status"] == "stopping"
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(stop_tid)) == "running"
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-stop-deliv'") == "stopping"
            if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
                assert await c.fetchval(
                    "SELECT status FROM t3_threads WHERE environment_id = $1 AND thread_id = $2",
                    workshop_kettu.ENV_ID, "kettu-real-review-sess-77",
                ) == "running"
            w_after = (await workshop_state._load_nijika_watches(c))[w_stop_key]
            assert w_after.get("stop_requested") is True

        # 场景 2：Kettu 在线但 interrupt RPC 超时异常 -> 仍保持 202，且 interrupt 目标必须是真实活动 session（非根委托 UUID）！
        interrupted_targets: list[str] = []
        monkeypatch.setattr(workshop_kettu, "is_online", lambda: True)

        async def _rpc_timeout(method: str, params: dict[str, Any]):
            if method == "interrupt":
                interrupted_targets.append(str(params.get("thread_id")))
                raise TimeoutError("studio timeout")
            return {}

        monkeypatch.setattr(workshop_kettu, "rpc_call", _rpc_timeout)
        r_to = await ac.post(f"/api/chat/tasks/{stop_tid}/stop", headers=headers, json={})
        assert r_to.status_code == 202
        assert interrupted_targets == ["kettu-real-review-sess-77"]
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-stop-deliv'") == "stopping"

        # 场景 3：Kettu 在线且 RPC 返回受理（ok）-> 仍保持 202（绝不凭 RPC 返回值自证已停止）
        async def _rpc_ok(method: str, params: dict[str, Any]):
            if method == "interrupt":
                interrupted_targets.append(str(params.get("thread_id")))
            return {"ok": True}

        monkeypatch.setattr(workshop_kettu, "rpc_call", _rpc_ok)
        r_acc = await ac.post(f"/api/chat/tasks/{stop_tid}/stop", headers=headers, json={})
        assert r_acc.status_code == 202
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(stop_tid)) == "running"
            w_locked = (await workshop_state._load_nijika_watches(c))[w_stop_key]
            assert await workshop_delivery._store(
                server.state, w_stop_key, w_locked, dict(w_locked["review_policy"]["delivery"], phase="accept")
            ) is False

            # 仅在设备权威观测确认已停止后，任务才真正结算 stopped！
            exec_id = int(await c.fetchval("SELECT id FROM task_executions WHERE launch_request_id = 'req-stop-deliv'"))
            async with c.transaction():
                settled_stop = await task_execution.confirm_stopped_from_observation(
                    c, sealer, task_thread_id=int(stop_tid), execution_id=exec_id, observed_status="interrupted",
                )
            assert settled_stop is not None and settled_stop["status"] == "stopped"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(stop_tid)) == "stopped"


async def test_r4_04_05_inherited_execution_and_reconcile_recovery(settings, monkeypatch):
    """R4-04（跨审批继承执行器 failed/stopped/done 三组终态）+ R4-05（同步失败后 reconcile_pending_executions 自动恢复）+ P1-02（审批续跑失败自动补偿）。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _reset_state(pool, sealer)

        # ---- R4-04: 跨代继承执行器的三组终态（failed / stopped / done） ----
        for outcome_raw, expected_task_status in [
            ("failed", "failed"),
            ("stopped", "stopped"),
            ("done", "done"),
        ]:
            async with pool.acquire() as c:
                tid = await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal(f"跨代继承-{outcome_raw}"),
                )
                m1 = await c.fetchval("INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id", int(tid))
                g1 = await chat_tasks.on_turn_started(c, int(tid), int(m1))
                assert g1 == 1
                lreq = f"req-inherit-{outcome_raw}"
                await task_execution.record_workshop_launch_intent(
                    c, sealer, task_thread_id=int(tid), task_generation=1, launch_request_id=lreq, execution_kind="kettu_direct",
                )
                await task_execution.confirm_workshop_launch(
                    c, sealer, launch_request_id=lreq, outcome="started", workshop_thread_id=f"ws-inh-{outcome_raw}",
                )
                m2 = await c.fetchval("INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id", int(tid))
                g2 = await chat_tasks.on_turn_started(c, int(tid), int(m2))
                assert g2 == 2
                eff_g = await c.fetchval("SELECT effective_generation FROM task_executions WHERE launch_request_id = $1", lreq)
                assert int(eff_g) == 2

                await task_execution.sync_workshop_progress(
                    c, sealer, launch_request_id=lreq, workshop_thread_id=f"ws-inh-{outcome_raw}",
                    raw_status=outcome_raw, milestone_summary=f"工坊终态 {outcome_raw}",
                )
                await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", int(m2))
                settled = await task_execution.settle_task_state(
                    c, sealer, task_thread_id=int(tid), expected_generation=2, chat_settled_status="done",
                )
                assert settled["status"] == expected_task_status, f"outcome={outcome_raw} 期望 {expected_task_status}，实际 {settled}"
                assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(tid)) == expected_task_status

        # ---- R4-05: 权威交付完成后执行器同步丢失 -> reconcile_pending_executions 自动恢复完成 ----
        async with pool.acquire() as c:
            rec_tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) VALUES ($1, 'task', 'running', 'engineering', 'engineering', 1, 'done') RETURNING id",
                sealer.seal("对账补偿测试"),
            )
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=int(rec_tid), task_generation=1, launch_request_id="req-reconcile-loss", execution_kind="kettu_delivery",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-reconcile-loss", outcome="queued",
                workshop_root_id="ws-rec-loss", workshop_thread_id="ws-rec-loss", execution_kind="kettu_delivery",
            )
            await c.execute(
                "UPDATE task_executions SET last_observed_at = now() - interval '60 seconds' WHERE launch_request_id = 'req-reconcile-loss'"
            )
            diff_txt = "diff --git a/x.py b/x.py\n+ok = True\n"
            await workshop_state._save_nijika_watches(c, {
                f"{workshop_kettu.ENV_ID}:ws-rec-loss": {
                    "env_id": workshop_kettu.ENV_ID,
                    "thread_id": "ws-rec-loss",
                    "project": "hakoniwa",
                    "title": "对账补偿测试",
                    "tell_thread": int(rec_tid),
                    "rev": 5,
                    "review_policy": {
                        "delivery": {
                            "phase": "done", "engine": "kettu", "head": "c" * 40,
                            "initial_request": "req-reconcile-loss",
                            "git_diff_sealed": sealer.seal(diff_txt),
                            "git_files_changed": 1, "git_branch": "feat/rec",
                            "steps": [{"role": "accept", "head": "c" * 40, "result": "pass", "evidence": sealer.seal("验收通过")}],
                        }
                    },
                }
            })
        rec_stats = await task_execution.reconcile_pending_executions(pool, sealer)
        assert rec_stats["updated"] >= 1 and rec_stats["settled"] >= 1
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-reconcile-loss'") == "done"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(rec_tid)) == "done"
            assert await c.fetchval("SELECT count(*) FROM task_receipts WHERE task_thread_id = $1 AND receipt_kind = 'done'", int(rec_tid)) == 1

        # ---- P1-02: 审批续跑失败后持久化重试并最终通过 reconcile_pending_resumes 恢复 ----
        async with pool.acquire() as c:
            res_tid = await c.fetchval(
                """INSERT INTO chat_threads(
                       title, thread_kind, task_status, task_specialist, task_domain, task_generation,
                       task_resume_pending, task_resume_requested_at, task_resume_attempts, task_resume_decision
                   )
                   VALUES ($1, 'task', 'running', 'general', 'general', 1, TRUE, now() - interval '60 seconds', 0, 'accept')
                   RETURNING id""",
                sealer.seal("审批续跑补偿测试"),
            )
            u_r4 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author) VALUES ($1, 'user', 'user', '', 'done', 'owner') RETURNING id",
                int(res_tid),
            )
            run_r4 = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) VALUES ('chat', 'owner', 'hermes-nijika', '', 'done', 'nijika', $1, $2) RETURNING id",
                int(res_tid), int(u_r4),
            )
            a_r4 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', '', 'done', $3) RETURNING id",
                int(res_tid), int(u_r4), int(run_r4),
            )
            await c.execute(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r405-item', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now())",
                int(run_r4), sealer.seal("R4审批事项"),
            )
            await c.execute(
                "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, 1, $2, $3) ON CONFLICT DO NOTHING",
                int(res_tid), int(a_r4), int(run_r4),
            )
            await c.execute("UPDATE chat_threads SET task_active_message_id = $2 WHERE id = $1", int(res_tid), int(a_r4))
        calls_resume: list[int] = []

        async def _flaky_resume(who, tid, parent_id, prompt, files, model, extra, *, audit_as="", on_tx=None):
            calls_resume.append(int(tid))
            if len(calls_resume) == 1:
                raise RuntimeError("transient_busy")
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
            return SimpleNamespace(message_id=int(a_id))

        monkeypatch.setitem(task_reliability._hooks, "start_turn", _flaky_resume)
        st1 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st1["checked"] == 1 and st1["resumed"] == 0
        async with pool.acquire() as c:
            r1 = await c.fetchrow("SELECT task_resume_pending, task_resume_attempts FROM chat_threads WHERE id = $1", int(res_tid))
            assert r1["task_resume_pending"] is True and int(r1["task_resume_attempts"]) == 1
        st2 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        assert st2["resumed"] == 1
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT task_resume_pending FROM chat_threads WHERE id = $1", int(res_tid)) is False


async def test_r4_06_07_08_event_principal_policy_abort_and_crash_recovery(settings, monkeypatch):
    """R4-06（真实 event_prepare 身份可调 update/complete + 资源级隔离）+ R4-07（真实 plain_chat.start_turn 策略关闭回滚后正确落定）+ R4-08（消息已提交 run 缺失崩溃恢复原消息仅一个 run）。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _reset_state(pool, sealer)

        # ---- R4-06: 真实 event_prepare Principal + 真实 trigger='event_prepare:event_prepare' ----
        async with pool.acquire() as c:
            other_tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain) VALUES ($1, 'task', 'running', 'general', 'general') RETURNING id",
                sealer.seal("其他本人私密任务"),
            )
            tr_id = await c.fetchval(
                """INSERT INTO task_event_triggers(event_fingerprint, trigger_kind, status, source_ref, payload_sealed, start_idempotency_key)
                   VALUES ('fp_r4_06', 'important_mail_action', 'spawned', 'mail:msg-target-42', $1, 'idem_r4_06') RETURNING id""",
                sealer.seal('{"title":"邮件处理"}'),
            )
            ev_tid = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity, task_event_trigger_id)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare', $2) RETURNING id""",
                sealer.seal("事件邮件预备"),
                int(tr_id),
            )
            await c.execute("UPDATE task_event_triggers SET task_thread_id = $2 WHERE id = $1", int(tr_id), int(ev_tid))

        ep_seed = await _seed_real_task_turn_from_handoff(
            pool, sealer, task_tid=int(ev_tid), trigger="event_prepare:event_prepare", sender="event_prepare:event_prepare"
        )
        ep_who = Principal("event_prepare", "event_prepare", frozenset({"read", "sealed"}), via="event_prepare")
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": ep_seed["inbox_id"], "run_id": ep_seed["run_id"], "lane": "task"},
        )
        r_upd = await chat_tasks.hakoniwa_task_op(
            server.state, ep_who, op="update", progress="正在核对触发邮件",
            plan_steps=[{"id": "step_1", "label": "核对原邮件", "status": "active"}],
        )
        assert r_upd["ok"] is True, f"event_prepare update 被拒: {r_upd}"
        rev_after = r_upd["steps_revision"]
        # P2-02: expected_steps_revision 冲突保护
        r_conflict = await chat_tasks.hakoniwa_task_op(
            server.state, ep_who, op="update", plan_steps=[{"id": "step_1", "label": "过期改写", "status": "done"}],
            expected_steps_revision=rev_after - 1,
        )
        assert r_conflict["ok"] is False and r_conflict["error"] == "steps_revision_conflict"

        r_comp = await chat_tasks.hakoniwa_task_op(
            server.state, ep_who, op="complete", summary="已备好回复要点",
            deliverables=[{"kind": "note", "title": "回信要点", "detail": "建议同意下周二"}],
        )
        assert r_comp["ok"] is True
        r_sp = await chat_tasks.hakoniwa_task_op(server.state, ep_who, op="spawn", title="越权新任务", goal="越权")
        assert r_sp["ok"] is False
        r_ls = await chat_tasks.hakoniwa_task_op(server.state, ep_who, op="list")
        assert r_ls["ok"] is True and [t["thread_id"] for t in r_ls["tasks"]] == [int(ev_tid)]
        assert int(other_tid) not in [t["thread_id"] for t in r_ls["tasks"]]

        # 资源级隔离：仅允许读触发源邮件 msg-target-42，拒绝其他邮件 ID，且严禁 mail_draft 副作用
        binding = await mcp_tools._resolve_active_task_binding()
        assert binding is not None and binding["event_source_ref"] == "mail:msg-target-42"
        ok_self, _ = mcp_tools._event_prepare_tool_allowed(binding, "mail_read", {"id": "msg-target-42"})
        ok_other, _ = mcp_tools._event_prepare_tool_allowed(binding, "mail_read", {"id": "msg-secret-99"})
        ok_draft_any, _ = mcp_tools._event_prepare_tool_allowed(binding, "mail_draft", {"reply_to": "msg-target-42", "body": "ok"})
        assert ok_self is True and ok_other is False and ok_draft_any is False

        # ---- R4-07: 使用真实 plain_chat.start_turn()（零 mock start_turn！）在启动事务中关闭策略 ----
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            await c.execute(
                """INSERT INTO task_event_triggers(event_fingerprint, trigger_kind, status, source_ref, payload_sealed, start_idempotency_key)
                   VALUES ('fp_r4_07', 'important_mail_action', 'pending', 'mail:r4-07', $1, 'idem_r4_07')""",
                sealer.seal('{"title":"策略关闭回滚测试"}'),
            )

        orig_load_pol = proactivity_policy.load_policy
        load_calls = 0

        async def _flip_off_on_second_call(conn, *, now=None):
            nonlocal load_calls
            load_calls += 1
            pol = await orig_load_pol(conn, now=now)
            if load_calls >= 2:
                return {**pol, "event_tasks_mode": "off"}
            return pol

        monkeypatch.setattr(proactivity_policy, "load_policy", _flip_off_on_second_call)
        st_r407 = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=plain_chat.start_turn, batch_size=1,
        )
        assert st_r407["skipped"] == 1 and st_r407["spawned"] == 0
        async with pool.acquire() as c:
            tr7 = await c.fetchrow("SELECT status, reservation_id, task_thread_id FROM task_event_triggers WHERE event_fingerprint = 'fp_r4_07'")
            assert tr7["status"] == "skipped_policy" and tr7["reservation_id"] == ""
            th7 = await c.fetchrow("SELECT task_status, task_generation, task_active_message_id FROM chat_threads WHERE id = $1", int(tr7["task_thread_id"]))
            assert th7["task_status"] == "stopped" and int(th7["task_generation"]) == 0 and th7["task_active_message_id"] is None
            msg_cnt7 = await c.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id = $1", int(tr7["task_thread_id"]))
            assert int(msg_cnt7) == 0

        # ---- R4-08: 消息提交后、run 建立前发生中断 -> 恢复原消息，最终仅一个真实运行 ----
        monkeypatch.setattr(proactivity_policy, "load_policy", orig_load_pol)
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            tid8 = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare') RETURNING id""",
                sealer.seal("崩溃恢复原消息"),
            )
            tr8 = await c.fetchval(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       task_thread_id, start_idempotency_key, reservation_id, admitted_at, quota_day_jst,
                       claimed_by, lease_until, attempts
                   )
                   VALUES ('fp_r4_08', 'important_mail_action', 'message_created', 'mail:r4-08', $1,
                           $2, 'idem_r4_08', 'resv_r4_08', now() - interval '5 minutes', '2026-12-18',
                           'old-worker', now() - interval '2 minutes', 1)
                   RETURNING id""",
                sealer.seal('{"title":"崩溃恢复原消息"}'),
                int(tid8),
            )
            await c.execute("UPDATE chat_threads SET task_event_trigger_id = $2 WHERE id = $1", int(tid8), int(tr8))
            u8 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) VALUES ($1, 'user', 'user', $2, 'done', 'system:task_handoff', 'idem_r4_08') RETURNING id",
                int(tid8), sealer.seal(json.dumps([{"type": "text", "text": "原消息"}], ensure_ascii=False)),
            )
            a8 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                int(tid8), int(u8),
            )
            await chat_tasks.on_turn_started(c, int(tid8), int(a8))
            rec8 = await task_events.reconcile_interrupted_triggers(c)
            assert rec8["recovered_spawned"] == 0 and rec8["requeued"] == 1
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE id = $1", int(tr8)) == "retry_wait"

        recovered_calls: list[tuple[int, int]] = []

        async def _real_like_recover(p, slr, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            recovered_calls.append((int(user_message_id), int(assistant_message_id)))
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

        st8 = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=plain_chat.start_turn, recover_launch_fn=_real_like_recover, batch_size=2,
        )
        assert st8["spawned"] == 1
        assert recovered_calls == [(int(u8), int(a8))]
        async with pool.acquire() as c:
            tr8_after = await c.fetchrow("SELECT status, task_thread_id, started_message_id, started_run_id, started_inbox_id FROM task_event_triggers WHERE id = $1", int(tr8))
            assert tr8_after["status"] == "spawned"
            assert int(tr8_after["task_thread_id"]) == int(tid8)
            assert int(tr8_after["started_message_id"]) == int(a8)
            assert tr8_after["started_run_id"] is not None and tr8_after["started_inbox_id"] is not None
            assert int(await c.fetchval("SELECT count(*) FROM chat_messages WHERE thread_id = $1 AND role = 'assistant'", int(tid8))) == 1
            assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", int(tid8))) == 1
            assert int(await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE origin_thread_id = $1", int(tid8))) == 1


async def test_r4_10_r2_248_upgrade_and_p1_p2_invariants(settings, monkeypatch):
    """R4-10（模拟 R2 旧版 248 数据库升级到 249）+ P1-03/04/05 + P2-01/03 回归验证。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        main_tid = await _reset_state(pool, sealer)

        # ---- R4-10: 模拟已执行过 R2 版 248（缺 R3 列 + 有重复终态回执）-> 执行 249_phase_b_r3_upgrade.sql 升级验证 ----
        mig249 = (Path(__file__).resolve().parents[1] / "hakoniwa" / "migrations" / "249_phase_b_r3_upgrade.sql").read_text("utf-8")
        async with pool.acquire() as c:
            async with c.transaction():
                await c.execute("DROP INDEX IF EXISTS idx_task_receipts_terminal_once")
                await c.execute(
                    """ALTER TABLE chat_threads
                         DROP COLUMN IF EXISTS task_chat_outcome,
                         DROP COLUMN IF EXISTS task_resume_pending,
                         DROP COLUMN IF EXISTS task_resume_requested_at,
                         DROP COLUMN IF EXISTS task_resume_attempts,
                         DROP COLUMN IF EXISTS task_resume_decision,
                         DROP COLUMN IF EXISTS task_resume_item_title,
                         DROP COLUMN IF EXISTS task_origin_user_message_id,
                         DROP COLUMN IF EXISTS task_origin_run_id"""
                )
                await c.execute(
                    """ALTER TABLE task_executions
                         DROP COLUMN IF EXISTS source_run_id,
                         DROP COLUMN IF EXISTS effective_generation"""
                )
                await c.execute(
                    """ALTER TABLE task_artifact_evidence
                         DROP COLUMN IF EXISTS verification_level,
                         DROP COLUMN IF EXISTS delivery_state"""
                )
                await c.execute(
                    """ALTER TABLE task_event_triggers
                         DROP COLUMN IF EXISTS reservation_id,
                         DROP COLUMN IF EXISTS quota_day_jst,
                         DROP COLUMN IF EXISTS started_message_id,
                         DROP COLUMN IF EXISTS started_run_id,
                         DROP COLUMN IF EXISTS started_inbox_id"""
                )
                hist_tid = await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) VALUES ($1, 'task', 'done', 'general', 'general', 1) RETURNING id",
                    sealer.seal("R2 历史任务"),
                )
                await c.execute(
                    "INSERT INTO task_executions(task_thread_id, task_generation, launch_request_id, execution_status) VALUES ($1, 1, 'r2-hist-exec', 'done')",
                    int(hist_tid),
                )
                await c.execute(
                    "INSERT INTO task_receipts(task_thread_id, task_generation, receipt_kind, summary_sealed) VALUES ($1, 1, 'failed', $2), ($1, 1, 'done', $3)",
                    int(hist_tid), sealer.seal("旧失败"), sealer.seal("真完成"),
                )
                await c.execute(mig249)
                assert await c.fetchval("SELECT task_chat_outcome FROM chat_threads WHERE id = $1", int(hist_tid)) == "done"
                assert int(await c.fetchval("SELECT effective_generation FROM task_executions WHERE launch_request_id = 'r2-hist-exec'")) == 1
                kept_rcpts = await c.fetch("SELECT receipt_kind FROM task_receipts WHERE task_thread_id = $1", int(hist_tid))
                assert [r["receipt_kind"] for r in kept_rcpts] == ["done"]
                arch_cnt = int(await c.fetchval("SELECT count(*) FROM task_receipts_dedup_archive WHERE task_thread_id = $1", int(hist_tid)))
                assert arch_cnt == 1

        # ---- P1-03: 正文自由链接不可冒充已核验文件交付 ----
        async with pool.acquire() as c:
            fid_other = secrets.token_urlsafe(12)
            await c.execute(
                "INSERT INTO chat_files(id, name, mime, size, data, text) VALUES ($1, $2, 'text/plain', 10, $3, '')",
                fid_other, sealer.seal("他人隐私.txt"), sealer.seal_bytes(b"secret"),
            )
            p13_tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) VALUES ($1, 'task', 'running', 'general', 'general', 1) RETURNING id",
                sealer.seal("附件归属测试"),
            )
            ext = await task_artifacts.extract_verified_evidence_on_settle(
                c, sealer, task_thread_id=int(p13_tid), task_generation=1, settled_status="done",
                final_text=f"请看 /api/chat/files/{fid_other}",
                parts=[{"type": "text", "text": f"请看 /api/chat/files/{fid_other}"}],
            )
            assert not any(a["kind"] == "file" for a in ext), "绝不可从自由正文 URL 提取他人附件冒充交付"

        # ---- P1-05: 财务订阅续费循环不因未初始化变量报错；外币不误标为 JPY；未接受日历快照不入箱 ----
        monkeypatch.setattr(finance_mail_ingest.finance, "sync_charges", lambda *a, **kw: asyncio.sleep(0, result={"imported": 1}))
        monkeypatch.setattr(
            finance_mail_ingest.subscriptions, "subscriptions",
            lambda *a, **kw: asyncio.sleep(0, result={"subscriptions": [{
                "merchant": "GitHub", "product": "Pro", "amount": 10, "currency": "USD",
                "lapsed": False, "days_left": 3, "last_charged": "2026-11-21", "next_renewal": "2026-12-21",
            }]}),
        )
        monkeypatch.setattr(
            finance_mail_ingest.finance, "eligible_big_charges",
            lambda *a, **kw: asyncio.sleep(0, result=[{
                "id": 9902, "merchant": "OpenAI", "product": "API",
                "amount": 200.0, "currency": "USD", "charged_on": date(2026, 12, 18),
            }]),
        )
        async with pool.acquire() as c:
            out_fin = await finance_mail_ingest.post_extract_events(c, sealer, date(2026, 12, 18))
            assert out_fin["suggestions"] >= 2
            tr_usd = await c.fetchrow("SELECT payload_sealed FROM task_event_triggers WHERE source_ref = 'finance:charge-big:9902'")
            assert tr_usd is not None
            usd_data = json.loads(sealer.open(tr_usd["payload_sealed"]))["data"]
            assert usd_data["currency"] == "USD" and usd_data["amount"] == 200.0 and usd_data["amount_jpy"] is None

        monkeypatch.setattr(
            hk_events.life_outing, "ingest_eventkit_snapshot",
            lambda *a, **kw: asyncio.sleep(0, result={"accepted": False, "reason": "incomplete"}),
        )
        async with pool.acquire() as c:
            await c.execute("DELETE FROM task_event_triggers WHERE trigger_kind = 'schedule_prep'")
            ev_env = SimpleNamespace(sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 18))
            await hk_events._iphone_eventkit_snapshot(
                ev_env,
                c,
                {
                    "kind": "calendar_events",
                    "payload": {"items": [{
                        "event_id": "ek-unaccepted-1",
                        "title": "架构评审会议",
                        "start_at": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
                    }]},
                },
            )
            assert int(await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE source_ref = 'schedule:ek-unaccepted-1'")) == 0

        # ---- P2-01 & P2-03: 候选不计入正式 deliverables_count；hakoniwa_task(list) 不放行空头支票 ----
        async with pool.acquire() as c:
            p21_tid = await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) VALUES ($1, 'task', 'running', 'general', 'general', 1) RETURNING id",
                sealer.seal("候选计数分离"),
            )
            await task_artifacts.record_evidence(
                c, sealer, task_thread_id=int(p21_tid), task_generation=1, kind="note", title="模型候选",
                provenance="model_candidate", verification_level="unverified", delivery_state="candidate",
            )
            await task_artifacts.record_evidence(
                c, sealer, task_thread_id=int(p21_tid), task_generation=1, kind="email_draft", title="待核验草稿",
                provenance="verified_server", verification_level="pending_verify", delivery_state="candidate",
            )
            cnts = await task_artifacts.count_deliverables(c, task_thread_id=int(p21_tid), task_generation=1)
            assert cnts["delivered"] == 0 and cnts["candidates"] == 2 and cnts["total"] == 2

            m_main = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'done') RETURNING id",
                main_tid,
            )
            unbacked = await task_reliability.detect_unbacked_promise(
                c, thread_id=main_tid, message_id=int(m_main),
                assistant_text="我稍后查完告诉你结果。",
                tool_names=["hakoniwa_task"],
            )
            assert unbacked is not None and unbacked["type"] == "unbacked_promise"
        await _reset_state(pool, sealer)
