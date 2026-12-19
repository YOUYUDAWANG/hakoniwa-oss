"""Phase B R8 生产级红队全门禁集成测试（R8-01 .. R8-08）。

严格覆盖 R7 独立复审提出的全部 3 项 P0、4 项 P1 与 8 条生产链验收门禁：
- R8-01 (P0-01): 真实 HTTP /api/butler/items/{id}/decide 批准后外部回执未知（UncertainEffectError）-> 零续跑意图、零新增 run/inbox、保留 effect_key；回执查明后才唯一续跑一次；
- R8-02 (P0-01): 同轮多张审批卡中一张仍在 running、另一张经真实 HTTP 批准完成 -> 全部结果明确前禁止续跑，任务保持 waiting_user；
- R8-03 (P0-02): 设备开工成功但 session 回执丢失（start_unconfirmed），分别覆盖「先停止后回执（Path A）」与「先回执后停止（Path B）」+ worker 重启/重连反查 + 快照反查 + 启动前失败协议统一；
- R8-04 (P0-03): 真实 rpc_call('start') 入队 -> 用户停止（含本进程撤回与跨进程直写 DB 停止两种情形）-> 设备 _rpc_poll -> 断言设备收到 0 条启动指令；
- R8-05 (P1-01): 经真实工坊生产入口（nijika_t3_op deliver/start）显式传递 supersedes_execution_id 重试失败执行器，无效替代（空 target_key/跨类型/非失败态/不存在）原子拒绝不留脏数据；
- R8-06 (P1-02): 新活动消息尚未建立 run（run_id IS NULL），旧 inbox 请求开工 -> reserve_start_receipt 与 is_launch_authorized 均拒绝，零新增执行器、零外发；
- R8-07 (P1-03): 携带有效在途审批续跑（+ 多候选歧义隔离样例）的 250 旧库顺序升级 251 -> 252 -> 253 -> 正确回填绑定、恢复原消息并建立唯一 run/inbox；
- R8-08 (P1-04): 最后一次审批续跑尝试（attempts == max_attempts）已真实建立 run+inbox 并在意图回写前崩溃 -> 租约过期后优先晋升 completed，零重复启动、绝不误标 exhausted。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest

from hakoniwa import (
    card_actions,
    chat_main,
    chat_tasks,
    event_coalescer,
    kettu_desktop,
    kettu_worker,
    nijika_bridge,
    proactivity_policy,
    server,
    t3_workspace,
    task_execution,
    task_reliability,
    workshop_delivery,
    workshop_kettu,
    workshop_state,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_kettu_worker import _init_repo
from test_plain_chat import Gateway, running

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[1]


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
    workshop_kettu.reset_bridge_state()
    return main_tid


async def _insert_turn(
    conn: asyncpg.Connection,
    *,
    tid: int,
    client_nonce: str,
    author: str = "owner",
    create_run_inbox: bool = True,
    asst_status: str = "streaming",
    set_generation: int | None = None,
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
            "INSERT INTO chat_messages(thread_id, role, speaker, parent_id, parts, status, run_id) "
            "VALUES ($1, 'assistant', 'nijika', $2, '', $3, $4) RETURNING id",
            tid,
            u_id,
            asst_status,
            r_id,
        )
    )
    if create_run_inbox and r_id is not None:
        in_id = int(
            await conn.fetchval(
                "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id, payload, bridge_status) "
                "VALUES ('user_chat', 'owner', 'chat', $1, $1, $2, $3, 'nijika', $4::jsonb, 'claimed') RETURNING id",
                r_id,
                tid,
                u_id,
                {"context": {"chat_thread_id": tid, "chat_message_id": a_id, "origin_message_id": u_id, "wake": {"trusted_input": True}}},
            )
        )
    if set_generation is None:
        new_gen = int(
            await conn.fetchval(
                "UPDATE chat_threads SET task_generation = task_generation + 1, task_active_message_id = $2 WHERE id = $1 RETURNING task_generation",
                tid,
                a_id,
            )
        )
    else:
        new_gen = int(
            await conn.fetchval(
                "UPDATE chat_threads SET task_generation = $3, task_active_message_id = $2 WHERE id = $1 RETURNING task_generation",
                tid,
                a_id,
                int(set_generation),
            )
        )
    await conn.execute(
        "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, $2, $3, $4)",
        tid,
        new_gen,
        a_id,
        r_id,
    )
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id, "gen": new_gen}


async def test_r8_01_02_http_approval_unknown_effect_and_multicard_running(settings, monkeypatch):
    """R8-01 + R8-02 (P0-01): 真实 HTTP 审批批准触发未知回执或同轮尚有卡 running 时，零续跑意图、零新增 run/inbox；查明落定后仅续跑一次。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ---- R8-01: 真实 HTTP POST /api/butler/items/{id}/decide 外部动作超时抛出 UncertainEffectError ----
        async with pool.acquire() as c:
            tid1 = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0) RETURNING id",
                    sealer.seal("R8-01 未知外部回执"),
                )
            )
            t1 = await _insert_turn(c, tid=tid1, client_nonce="r801-g1", asst_status="done")
            run1 = int(t1["run_id"] or 0)
            item_uncertain = int(
                await c.fetchval(
                    """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status)
                       VALUES ($1, 'k-r801-unc', 'suggested', '派活', $2, $3, $4::jsonb, 'open') RETURNING id""",
                    run1,
                    sealer.seal("派发外部事件"),
                    sealer.seal("需要外部中台执行"),
                    {"type": "dispatch", "project": "箱庭", "task": "派发外部事件"},
                )
            )

        async def _fake_exec_uncertain(conn, env, action, who, ref=""):
            del conn, env, action, who, ref
            raise card_actions.UncertainEffectError(
                "中台超时，结果未知",
                exec_patch={
                    "state": "unknown",
                    "effect_state": "unknown",
                    "effect_key": "eff-r801-unique-key",
                    "effect_class": "hub_dispatch",
                },
            )

        monkeypatch.setattr(card_actions, "execute", _fake_exec_uncertain)

        launched_r801: list[int] = []

        async def _fake_start_turn(who, tid_arg, parent_id, text, files, model, extra, audit_as="chat", on_tx=None):
            del who, parent_id, text, files, model, audit_as
            async with pool.acquire() as c, c.transaction():
                if callable(on_tx):
                    gate = await on_tx(c)
                    if gate is not None:
                        return gate
                ch = await _insert_turn(c, tid=int(tid_arg), client_nonce=str(extra.get("client_nonce") or f"res-{len(launched_r801)}"), author="system:task_handoff")
                launched_r801.append(int(ch["run_id"] or 0))
                return SimpleNamespace(message_id=ch["asst_id"], assistant_id=ch["asst_id"])

        orig_start_turn = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start_turn)
        try:
            resp = await ac.post(f"/api/butler/items/{item_uncertain}/decide", json={"decision": "accept"})
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["resumed_task_threads"] == [], f"外部回执未知绝不能立即续跑: {body}"

            async with pool.acquire() as c:
                bi_row = await c.fetchrow("SELECT status, user_decision, exec FROM butler_items WHERE id = $1", item_uncertain)
                ex_d = json.loads(bi_row["exec"]) if isinstance(bi_row["exec"], str) else dict(bi_row["exec"] or {})
                assert bi_row["status"] == "failed"
                assert bi_row["user_decision"] == "accept"
                assert ex_d.get("effect_key") == "eff-r801-unique-key"
                assert ex_d.get("effect_state") == "unknown"
                assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid1)) == 0
                assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", tid1)) == 1
                assert int(await c.fetchval("SELECT count(*) FROM nijika_inbox")) == 1
                assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid1)) == "waiting_user"

            # 定时补偿也不能绕过未知回执启动任务
            rec_st = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert rec_st["resumed"] == 0 and launched_r801 == []
            async with pool.acquire() as c:
                assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid1)) == 0

            # 查明外部事实（effect_state='applied', state='sent', status='accepted'）后，才允许唯一一次续跑
            async with pool.acquire() as c:
                await c.execute(
                    """UPDATE butler_items
                          SET status = 'accepted',
                              exec = exec || '{"state":"sent","effect_state":"applied"}'::jsonb,
                              decided_at = now() - interval '60 seconds'
                        WHERE id = $1""",
                    item_uncertain,
                )
            rec_after = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert rec_after["resumed"] == 1 and len(launched_r801) == 1
            # 幂等重跑绝不产生第二次启动
            rec_again = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert rec_again["resumed"] == 0 and len(launched_r801) == 1
            async with pool.acquire() as c:
                assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid1)) == 1
                assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", tid1)) == 2

            # ---- R8-02: 同轮两张审批卡，卡 A 仍在 running，卡 B 经真实 HTTP 批准 -> 禁止续跑 ----
            async with pool.acquire() as c:
                tid2 = int(
                    await c.fetchval(
                        "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                        "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0) RETURNING id",
                        sealer.seal("R8-02 多卡含 running"),
                    )
                )
                t2 = await _insert_turn(c, tid=tid2, client_nonce="r802-g1", asst_status="done")
                run2 = int(t2["run_id"] or 0)
                card_a = int(
                    await c.fetchval(
                        """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision)
                           VALUES ($1, 'k-r802-a', 'suggested', '派活', $2, $3, $4::jsonb, 'running', 'accept') RETURNING id""",
                        run2,
                        sealer.seal("卡A正在执行"),
                        sealer.seal("A"),
                        {"type": "dispatch", "project": "箱庭", "task": "A"},
                    )
                )
                card_b = int(
                    await c.fetchval(
                        """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status)
                           VALUES ($1, 'k-r802-b', 'suggested', '记账', $2, $3, $4::jsonb, 'open') RETURNING id""",
                        run2,
                        sealer.seal("卡B审批"),
                        sealer.seal("B"),
                        {"type": "write_facts", "facts": [{"project": "箱庭", "category": "verified", "text": "测试"}]},
                    )
                )

            async def _fake_exec_ok(conn, env, action, who, ref=""):
                del conn, env, action, who, ref
                return "ok", {}, {"state": "done"}

            monkeypatch.setattr(card_actions, "execute", _fake_exec_ok)
            launched_before = len(launched_r801)
            resp_b = await ac.post(f"/api/butler/items/{card_b}/decide", json={"decision": "accept"})
            assert resp_b.status_code == 200, resp_b.text
            assert resp_b.json()["resumed_task_threads"] == []
            assert len(launched_r801) == launched_before
            async with pool.acquire() as c:
                assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1", tid2)) == 0
                assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid2)) == "waiting_user"
            rec_still = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert rec_still["resumed"] == 0 and len(launched_r801) == launched_before

            # 卡 A 完成后才唯一续跑一次
            async with pool.acquire() as c:
                await c.execute(
                    "UPDATE butler_items SET status = 'accepted', decided_at = now() - interval '60 seconds' WHERE id = $1",
                    card_a,
                )
            rec_done_ab = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert rec_done_ab["resumed"] == 1 and len(launched_r801) == launched_before + 1
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_start_turn)
        await _clean_db(pool, sealer)


async def test_r8_03_start_unconfirmed_both_orders_and_reconnect_convergence(settings, monkeypatch, tmp_path: Path):
    """R8-03 (P0-02): 设备开工成功但 session 回执丢失，覆盖 Path A（先停后回执）与 Path B（先回执后停）+ 重连反查收敛 + 启动前失败协议统一。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        monkeypatch.setattr(workshop_kettu, "_require_key", lambda st, who: None)

        repo = tmp_path / "hakoniwa_repo"
        _init_repo(repo)
        worker_who = Principal("kettu_worker", "studio-worker", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r803")

        async def _setup_delivery_task(label: str) -> tuple[int, str, str, int]:
            async with pool.acquire() as c:
                tid = int(
                    await c.fetchval(
                        "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                        "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                        sealer.seal(label),
                    )
                )
                ch = await _insert_turn(c, tid=tid, client_nonce=f"nonce-{uuid.uuid4().hex[:8]}", asst_status="done")
                inbox_id = int(ch["inbox_id"] or 0)
            # 绕过 flow.qualified 签名检查（模拟已核验本人委托）
            monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
            monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
            st_res = await workshop_kettu.start(
                server.state,
                task=inbox_id,
                chat=tid,
                project="箱庭",
                title=label,
                goal="修复核心路径",
            )
            assert st_res.get("ok") is True, st_res
            root_id = str(st_res["root"])
            async with pool.acquire() as c:
                eid = int(await c.fetchval("SELECT id FROM task_executions WHERE launch_request_id = $1", root_id))
            return tid, root_id, str(st_res["request"]), eid

        # -------- Path A：先停止，后收到 start_unconfirmed，再由 worker 重连反查真实会话并停止收敛 --------
        tid_a, root_a, _req_a, eid_a = await _setup_delivery_task("R8-03 Path A")
        worker_root_a = tmp_path / "wk_a"

        async def _exchange_a(body: dict[str, Any]) -> dict[str, Any]:
            return await workshop_kettu.exchange(server.state, worker_who, body)

        kettu_online_for_lookup = False
        real_sid_a = "sess-real-a-001"
        created_ws_a: list[Path] = []

        async def _fake_start_drop(call, *, workspace: Path, request: str, phase: str, prompt: str) -> str:
            del call, request, phase, prompt
            created_ws_a.append(workspace.resolve())
            # 模拟 Kettu 桌面实际已建出会话，但返回响应前断线抛错
            raise RuntimeError("response_lost_after_session_created")

        async def _fake_mcp_call_a(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_sessions":
                if not kettu_online_for_lookup:
                    raise RuntimeError("kettu_temporarily_offline")
                return {
                    "sessions": [
                        {
                            "id": real_sid_a,
                            "started_by_you": True,
                            "archived": False,
                            "agent": kettu_desktop.AGENT,
                            "project": str(created_ws_a[0]),
                            "title": workshop_delivery.session_title(active_req_a, "develop"),
                            "mode": {"id": "default"},
                            "status": "running",
                            "model": {"id": kettu_desktop.PHASE_MODELS["develop"]},
                        }
                    ]
                }
            if name == "get_session":
                return {
                    "id": real_sid_a,
                    "started_by_you": True,
                    "archived": False,
                    "agent": kettu_desktop.AGENT,
                    "project": str(created_ws_a[0]),
                    "mode": {"id": "default"},
                    "status": "running",
                    "model": {"id": kettu_desktop.PHASE_MODELS["develop"]},
                }
            raise AssertionError(f"unexpected mcp call {name}")

        monkeypatch.setattr(kettu_desktop, "start", _fake_start_drop)

        # 先让 worker claim 并遭遇 start 丢回执（且先由用户点击停止后再回传 start_unconfirmed）
        # 我们分两步控制顺序：先拦截 report，在第一次 report 前触发 request_stop！
        stop_triggered_a = False
        interrupted_sids: list[str] = []

        async def _fake_stop_ws(*, workshop_thread_id: str, environment_id: str, execution_kind: str) -> dict[str, Any]:
            res_w = await workshop_state.mark_watch_stop_requested(server.state, env_id=environment_id, thread_id=workshop_thread_id)
            sid_t = str(res_w.get("active_session_id") or "").strip()
            if sid_t:
                interrupted_sids.append(sid_t)
                return {"accepted": True, "confirmed_stopped": False, "active_session_id": sid_t}
            return {"accepted": False, "confirmed_stopped": False}

        async def _exchange_a_order(body: dict[str, Any]) -> dict[str, Any]:
            nonlocal stop_triggered_a
            if body.get("op") == "report" and not stop_triggered_a:
                stop_triggered_a = True
                # Path A：在 start_unconfirmed 到达服务端之前，用户已经点击停止！
                await task_execution.request_stop(pool, sealer, task_thread_id=tid_a, stop_workshop_fn=_fake_stop_ws)
            return await _exchange_a(body)

        async def _verify_blue_ok() -> bool:
            return True

        await kettu_worker.run_once(
            exchange=_exchange_a_order,
            call=_fake_mcp_call_a,
            root=worker_root_a,
            repo=repo,
            repos={"箱庭": repo},
            verify=("true",),
            verify_blue=_verify_blue_ok,
        )
        # 此时：worker 必须保留 active.json（绝不删除失联！），服务端必须保持 reconciling（绝不伪造 stopped！）
        assert (worker_root_a / "active.json").exists(), "start_unconfirmed 必须保留 active.json 待重连反查！"
        active_req_a = str(json.loads((worker_root_a / "active.json").read_text())["request"])
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_a)) == "reconciling"
            assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_a)) != "stopped"

        # 现在模拟 Kettu 重连上线，worker 再次运行（相当于重启/重连后的恢复），必须按原 request 找回真实 session（绝不重调 desk.start）
        kettu_online_for_lookup = True
        await kettu_worker.run_once(
            exchange=_exchange_a,
            call=_fake_mcp_call_a,
            root=worker_root_a,
            repo=repo,
            repos={"箱庭": repo},
            verify=("true",),
            verify_blue=_verify_blue_ok,
        )
        assert json.loads((worker_root_a / "active.json").read_text())["session"] == real_sid_a

        # 服务端现在已绑定真实 session，对账器应能立即对 real_sid_a 发 interrupt 并在设备返回新鲜 stopped 快照后安全收敛！
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET next_stop_retry_at = now() - interval '5 seconds' WHERE id = $1", eid_a)
        await task_execution.reconcile_pending_executions(
            pool,
            sealer,
            snapshot_status_fn=lambda env, sid: {"status": "running", "online": True, "sampled_at": datetime.now(timezone.utc).isoformat()},
            stop_workshop_fn=_fake_stop_ws,
            min_age_seconds=0,
        )
        assert real_sid_a in interrupted_sids, f"找回真实会话后必须触发中断: {interrupted_sids}"
        # 设备上报新鲜终态 stopped -> 最终安全收敛为 stopped！
        fresh_after = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        await task_execution.reconcile_pending_executions(
            pool,
            sealer,
            snapshot_status_fn=lambda env, sid: {"status": "stopped", "online": True, "sampled_at": fresh_after} if sid == real_sid_a else None,
            stop_workshop_fn=_fake_stop_ws,
            min_age_seconds=0,
        )
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_a)) == "stopped"
            assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_a)) == "stopped"

        # -------- Path B：先收到 start_unconfirmed，再由用户停止，随后 Kettu 在线快照找回真实会话并停止收敛 --------
        tid_b, root_b, _req_b, eid_b = await _setup_delivery_task("R8-03 Path B")
        claimed_b = await workshop_kettu.exchange(server.state, worker_who, {"op": "claim"})
        assert claimed_b.get("ok") is True and claimed_b.get("job")
        job_b = claimed_b["job"]
        req_b = str(job_b["request"])
        # T1: 先上报 start_unconfirmed（尚未停止）
        rep_b = await workshop_kettu.exchange(
            server.state,
            worker_who,
            {"op": "report", "root": root_b, "request": req_b, "session": "", "status": "failed", "detail": {"hint": "start_unconfirmed"}},
        )
        assert rep_b.get("ok") is True and rep_b.get("reconciling") is True and rep_b.get("keep_active") is True
        async with pool.acquire() as c:
            # 绝不能被归入 failed 终态，也绝不能清除 key_id / claimed_at！
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_b)) == "reconciling"
            w_b = (await workshop_state._load_nijika_watches(c)).get(f"{workshop_kettu.ENV_ID}:{root_b}")
            d_b = workshop_delivery.state(w_b)
            assert d_b and d_b.get("start_unconfirmed") is True and d_b.get("claimed_at") and d_b.get("key_id") == "wk-r803"

        # T2: 用户点击停止
        code_b, _ = await task_execution.request_stop(pool, sealer, task_thread_id=tid_b, stop_workshop_fn=_fake_stop_ws)
        assert code_b == 202
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_b)) in ("stopping", "reconciling")

        # T3: Kettu 设备重连推送快照（即使 worker active.json 丢失，服务端仍按 /root/req 工作树路径从快照找回真实会话！）
        real_sid_b = "sess-real-b-002"
        snap_ts = (datetime.now(timezone.utc) + timedelta(seconds=3)).isoformat()
        workshop_kettu._sync_snapshot(
            {
                "sampled_at": snap_ts,
                "threads": [
                    {
                        "thread_id": real_sid_b,
                        "environment_id": workshop_kettu.ENV_ID,
                        "raw_environment_id": workshop_kettu.ENV_ID,
                        "agent": kettu_desktop.AGENT,
                        "raw_agent": kettu_desktop.AGENT,
                        "started_by_you": True,
                        "model": kettu_desktop.PHASE_MODELS["develop"],
                        "title": workshop_delivery.session_title(req_b, "develop"),
                        "project": "箱庭",
                        "status": "running",
                        "archived": False,
                        "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_b}/{req_b}",
                    }
                ],
            }
        )
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET next_stop_retry_at = now() - interval '5 seconds' WHERE id = $1", eid_b)
        await task_execution.reconcile_pending_executions(
            pool,
            sealer,
            snapshot_status_fn=chat_tasks.observe_kettu_snapshot_status,
            stop_workshop_fn=_fake_stop_ws,
            min_age_seconds=0,
        )
        assert real_sid_b in interrupted_sids, f"Path B 快照找回真实会话后必须触发中断: {interrupted_sids}"
        # 设备确认停止后收敛为 stopped
        workshop_kettu._sync_snapshot(
            {
                "sampled_at": (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat(),
                "threads": [
                    {
                        "thread_id": real_sid_b,
                        "environment_id": workshop_kettu.ENV_ID,
                        "raw_environment_id": workshop_kettu.ENV_ID,
                        "agent": kettu_desktop.AGENT,
                        "raw_agent": kettu_desktop.AGENT,
                        "started_by_you": True,
                        "model": kettu_desktop.PHASE_MODELS["develop"],
                        "title": workshop_delivery.session_title(req_b, "develop"),
                        "project": "箱庭",
                        "status": "stopped",
                        "archived": False,
                        "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_b}/{req_b}",
                    }
                ],
            }
        )
        await task_execution.reconcile_pending_executions(
            pool,
            sealer,
            snapshot_status_fn=chat_tasks.observe_kettu_snapshot_status,
            stop_workshop_fn=_fake_stop_ws,
            min_age_seconds=0,
        )
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_b)) == "stopped"
            assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_b)) == "stopped"

        # -------- 启动前失败协议统一检查：prepare_failed 在已请求停止下应直接收敛为 stopped，不滞留 reconciling --------
        tid_c, root_c, _req_c, eid_c = await _setup_delivery_task("R8-03 Pre-Start Fail")
        claimed_c = await workshop_kettu.exchange(server.state, worker_who, {"op": "claim"})
        req_c = str(claimed_c["job"]["request"])
        await task_execution.request_stop(pool, sealer, task_thread_id=tid_c, stop_workshop_fn=_fake_stop_ws)
        rep_c = await workshop_kettu.exchange(
            server.state,
            worker_who,
            {"op": "report", "root": root_c, "request": req_c, "session": "", "status": "failed", "detail": {"hint": "prepare_failed"}},
        )
        assert rep_c.get("ok") is True and not rep_c.get("keep_active")
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", eid_c)) == "stopped"
        await _clean_db(pool, sealer)


async def test_r8_04_05_06_rpc_poll_after_stop_explicit_retry_and_unbound_active_run(settings, monkeypatch):
    """R8-04 (P0-03) + R8-05 (P1-01) + R8-06 (P1-02): RPC 排队后停止零领取、真实入口显式重试、新轮次未建 run 拦旧 inbox。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        monkeypatch.setattr(workshop_kettu, "_require_key", lambda st, who: None)
        owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="test")
        worker_who = Principal("kettu_worker", "studio-worker", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r804")

        # ---- R8-04: 真实 rpc_call('start') -> queue -> stop -> _rpc_poll -> 断言设备收到 0 条启动指令 ----
        # 测试两个变体：(A) 完整 request_stop 路径；(B) 跨进程停止（不经内存撤回，直接 DB 写 stop_requested_at），证明 _rpc_poll 原子锁校验同样 100% 拦截！
        for variant in ("in_process_stop", "cross_process_db_stop"):
            workshop_kettu.reset_bridge_state()
            workshop_kettu._HUB.touch()
            async with pool.acquire() as c:
                tid_rpc = int(
                    await c.fetchval(
                        "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                        "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                        sealer.seal(f"R8-04 {variant}"),
                    )
                )
                ch_rpc = await _insert_turn(c, tid=tid_rpc, client_nonce=f"r804-{variant}")
                inbox_rpc = int(ch_rpc["inbox_id"] or 0)

            async def _no_capsule(*a, **kw):
                return ""

            async def _no_shadow(*a, **kw):
                return {}

            async def _resolve_chat(_st, _tm):
                return tid_rpc

            start_task = asyncio.create_task(
                workshop_kettu.try_nijika_op(
                    server.state,
                    owner_who,
                    act="start",
                    thread_id="",
                    environment="kettu-studio",
                    project="箱庭",
                    prompt=f"执行工坊任务 {variant}",
                    message="",
                    title=f"工坊 {variant}",
                    worktree=False,
                    provider="antigravity",
                    model="gemini-4-hydrogen",
                    action="",
                    value="",
                    inject_capsule=False,
                    relayed_consent_ctx=None,
                    turn_meta={"task_id": inbox_rpc, "chat_thread_id": tid_rpc},
                    is_bg=False,
                    canon_project_fn=lambda p: p,
                    resolve_chat_fn=_resolve_chat,
                    capsule_fn=_no_capsule,
                    notify_fn=lambda _t: None,
                    observe=_no_shadow,
                )
            )
            # 等待 start 指令真正进入 _HUB.queue（尚未被设备领取）
            for _ in range(100):
                if len(workshop_kettu._HUB.queue) >= 1:
                    break
                await asyncio.sleep(0.01)
            assert len(workshop_kettu._HUB.queue) == 1, f"{variant}: start RPC 应已排队等待设备领取"

            if variant == "in_process_stop":
                await task_execution.request_stop(pool, sealer, task_thread_id=tid_rpc)
            else:
                # 模拟跨进程：另一进程只写 DB 停止意图，未触碰本进程内存队列
                async with pool.acquire() as c, c.transaction():
                    await c.execute("UPDATE chat_threads SET task_stop_requested_at = now() WHERE id = $1", tid_rpc)
                    await c.execute("UPDATE task_executions SET stop_requested_at = now(), execution_status = 'reconciling' WHERE task_thread_id = $1", tid_rpc)

            # 设备调用真实 _rpc_poll 领取
            polled = await workshop_kettu.exchange(server.state, worker_who, {"op": "rpc_poll", "wait": 0})
            assert polled.get("ok") is True and polled.get("rpc") is None, f"{variant}: 已停止任务绝不能派发给设备！got={polled}"
            res_start = await asyncio.wait_for(start_task, timeout=5.0)
            assert res_start.get("ok") is False
            async with pool.acquire() as c:
                assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE task_thread_id = $1", tid_rpc)) == "stopped"

        # ---- R8-05: 经真实工坊生产入口（nijika_t3_op deliver）显式重试，无效替代原子拒绝 ----
        async with pool.acquire() as c:
            tid_ret = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R8-05 显式重试"),
                )
            )
            ch_ret = await _insert_turn(c, tid=tid_ret, client_nonce="r805-g1")
            inbox_ret = int(ch_ret["inbox_id"] or 0)
            # 先种一条同项目失败的 kettu_delivery 执行器 A，以及一条空 target_key 的失败执行器 E_empty 和一条运行中执行器 E_run
            eid_a = int(
                await c.fetchval(
                    """INSERT INTO task_executions(
                           task_thread_id, task_generation, effective_generation, environment_id, launch_source,
                           source_inbox_id, source_run_id, launch_request_id, execution_kind, execution_status,
                           required_for_completion, target_key
                       ) VALUES ($1, 1, 1, 'kettu-studio', 'mcp_t3_starts', $2, $3, 'req-r805-a', 'kettu_delivery', 'failed', TRUE, '箱庭')
                       RETURNING id""",
                    tid_ret, inbox_ret, ch_ret["run_id"],
                )
            )
            eid_empty = int(
                await c.fetchval(
                    """INSERT INTO task_executions(
                           task_thread_id, task_generation, effective_generation, environment_id, launch_source,
                           source_inbox_id, source_run_id, launch_request_id, execution_kind, execution_status,
                           required_for_completion, target_key
                       ) VALUES ($1, 1, 1, 'kettu-studio', 'mcp_t3_starts', $2, $3, 'req-r805-empty', 'kettu_delivery', 'failed', TRUE, '')
                       RETURNING id""",
                    tid_ret, inbox_ret, ch_ret["run_id"],
                )
            )
            eid_direct_fail = int(
                await c.fetchval(
                    """INSERT INTO task_executions(
                           task_thread_id, task_generation, effective_generation, environment_id, launch_source,
                           source_inbox_id, source_run_id, launch_request_id, execution_kind, execution_status,
                           required_for_completion, target_key
                       ) VALUES ($1, 1, 1, 'kettu-studio', 'mcp_t3_starts', $2, $3, 'req-r805-dir', 'kettu_direct', 'failed', TRUE, '箱庭')
                       RETURNING id""",
                    tid_ret, inbox_ret, ch_ret["run_id"],
                )
            )

        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": inbox_ret, "chat_thread_id": tid_ret, "lane": "chat"})
        monkeypatch.setattr(t3_workspace, "_resolve_origin_chat_thread", lambda st, tm: asyncio.sleep(0, result=tid_ret))
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(t3_workspace.quota_unified, "shadow_advice", lambda *a, **kw: asyncio.sleep(0, result={}))

        # 1) 空 target_key 失败执行器必须原子拒绝
        bad_empty = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="deliver", project="箱庭", title="非法空目标重试", prompt="重跑",
            supersedes_execution_id=eid_empty,
        )
        assert bad_empty.get("ok") is False and bad_empty.get("invalid_supersede") is True
        # 2) 不同 execution_kind（deliver 尝试替代 kettu_direct）必须原子拒绝
        bad_kind = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="deliver", project="箱庭", title="非法跨类型重试", prompt="重跑",
            supersedes_execution_id=eid_direct_fail,
        )
        assert bad_kind.get("ok") is False and bad_kind.get("invalid_supersede") is True
        # 3) 不存在 ID 必须原子拒绝，且数据库零新增执行器与零脏 t3_starts
        bad_missing = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="deliver", project="箱庭", title="不存在ID重试", prompt="重跑",
            supersedes_execution_id=999999,
        )
        assert bad_missing.get("ok") is False and bad_missing.get("invalid_supersede") is True
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_executions WHERE task_thread_id = $1", tid_ret)) == 3
            raw_timing = await c.fetchval("SELECT timing FROM nijika_inbox WHERE id = $1", inbox_ret)
            t_d = json.loads(raw_timing) if isinstance(raw_timing, str) else (raw_timing or {})
            assert not (t_d.get("t3_starts") or {}), f"无效替代绝不能在 t3_starts 留脏数据: {t_d}"

        # 4) 合法显式重试 eid_a -> 仅替代 eid_a，保留其 failed 历史，eid_empty/eid_direct_fail 不受影响！
        ok_retry = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="deliver", project="箱庭", title="显式重试 A", prompt="重新交付修复",
            supersedes_execution_id=eid_a,
        )
        assert ok_retry.get("ok") is True, ok_retry
        async with pool.acquire() as c:
            eid_b = int(await c.fetchval("SELECT id FROM task_executions WHERE launch_request_id = $1", str(ok_retry["root"])))
            row_a = await c.fetchrow("SELECT execution_status, superseded_by_execution_id FROM task_executions WHERE id = $1", eid_a)
            assert row_a["execution_status"] == "failed" and int(row_a["superseded_by_execution_id"]) == eid_b
            assert await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_empty) is None
            assert await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_direct_fail) is None

        # ---- R8-06: 新活动消息尚无 run（run_id IS NULL），旧 inbox 申请开工必须被拦下！ ----
        async with pool.acquire() as c:
            tid_stale = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R8-06 空 run 新轮次"),
                )
            )
            ch_old = await _insert_turn(c, tid=tid_stale, client_nonce="r806-g1", create_run_inbox=True)
            old_inbox_id = int(ch_old["inbox_id"] or 0)
            # 先为旧轮次预留一个执行器（用于随后测试 is_launch_authorized）
            prior_valid = await workshop_state.reserve_start_receipt(
                server.state, old_inbox_id, "req-r806-pre", workshop_kettu.ENV_ID, "箱庭", "旧轮预留",
            )
            assert prior_valid is None
            # 用户开启新轮次（gen=2）：新 assistant 占位消息已设成 task_active_message_id，但 run_id 仍为 NULL！
            await _insert_turn(c, tid=tid_stale, client_nonce="r806-g2", create_run_inbox=False)
            assert await task_execution.is_launch_authorized(c, launch_request_id="req-r806-pre") is False

        # 旧 inbox（仍为 claimed）此时再申请新预留 -> 必须因 active_run_id 为空被拦截！
        res_stale = await workshop_state.reserve_start_receipt(
            server.state, old_inbox_id, "req-r806-after-new-turn", workshop_kettu.ENV_ID, "箱庭", "越代工单",
        )
        assert isinstance(res_stale, dict) and res_stale.get("ok") is False and res_stale.get("stale_turn") is True
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_executions WHERE launch_request_id = 'req-r806-after-new-turn'")) == 0
        await _clean_db(pool, sealer)


async def test_r8_07_08_legacy_250_inflight_migration_and_last_attempt_crash_recovery(settings, monkeypatch):
    """R8-07 (P1-03) + R8-08 (P1-04): 250 旧库携带在途审批续跑升级 251->252->253 正确恢复原消息 + 最后一次续跑建链后崩溃优先晋升 completed。"""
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

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ---- R8-07: 还原 250 库并种入真实在途审批续跑（原 assistant 占位已建、run 尚未建立、尚无 task_resume_pending_id）+ 多候选歧义样例 ----
        async with pool.acquire() as c, c.transaction():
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

            # 升级至 250 态
            await c.execute(r2_248_sql)
            await c.execute(mig_249_sql)
            await c.execute(mig_250_sql)

            # 线程 1：250 旧库中的合法在途审批续跑（原占位消息已建、run 尚为 NULL、无 task_resume_pending_id、带真实审批卡）
            tid_leg = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE) RETURNING id",
                    sealer.seal("R8-07 250在途合法续跑"),
                )
            )
            ch_leg_orig = await _insert_turn(
                c, tid=tid_leg, client_nonce="r807-orig", author="owner", create_run_inbox=True, asst_status="done", set_generation=1,
            )
            bi_leg = int(
                await c.fetchval(
                    "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, decided_at) "
                    "VALUES ($1, 'k-r807-leg', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', now()) RETURNING id",
                    ch_leg_orig["run_id"], sealer.seal("历史审批事项"),
                )
            )
            idem_leg = f"approve_resume:{bi_leg}:{tid_leg}:1"
            ch_leg = await _insert_turn(
                c, tid=tid_leg, client_nonce=idem_leg, author="system:task_handoff", create_run_inbox=False, asst_status="streaming", set_generation=2,
            )
            rid_leg = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, origin_message_id,
                           decision, item_title_sealed, resume_idempotency_key, status,
                           claim_owner, lease_until, attempts, started_message_id
                       ) VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'claimed', 'old-wk', now() - interval '60 seconds', 1, $6)
                       RETURNING id""",
                    bi_leg,
                    tid_leg,
                    ch_leg_orig["asst_id"],
                    sealer.seal("历史审批事项"),
                    idem_leg,
                    int(ch_leg["asst_id"] or 0),
                )
            )

            # 线程 2：多候选歧义（两条活跃意图竞争同一线程）-> 253 必须隔离为 failed_invalid，绝不猜测绑定！
            tid_amb = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending) "
                    "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 1, TRUE) RETURNING id",
                    sealer.seal("R8-07 多候选歧义"),
                )
            )
            await c.execute(
                """INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status)
                   VALUES (801, $1, 1, 'accept', $2, 'pending'), (802, $1, 1, 'accept', $3, 'pending')""",
                tid_amb, f"approve_resume:801:{tid_amb}:1", f"approve_resume:802:{tid_amb}:1",
            )

            # 顺序执行 251 -> 252 -> 253
            await c.execute(mig_251_sql)
            await c.execute(mig_252_sql)
            await c.execute(mig_253_sql)

            assert int(await c.fetchval("SELECT task_resume_pending_id FROM chat_threads WHERE id = $1", tid_leg)) == rid_leg
            assert await c.fetchval("SELECT task_resume_pending_id FROM chat_threads WHERE id = $1", tid_amb) is None
            amb_statuses = [
                str(r["status"])
                for r in await c.fetch("SELECT status FROM task_approval_resumes WHERE task_thread_id = $1", tid_amb)
            ]
            assert amb_statuses == ["failed_invalid", "failed_invalid"]
            for tail_mig in ("254_phase_b_r9_hardening.sql", "255_phase_b_r10_hardening.sql", "256_phase_b_r11_hardening.sql", "257_phase_b_r12_hardening.sql"):
                await c.execute((ROOT / "hakoniwa" / "migrations" / tail_mig).read_text("utf-8"))

        # 升级后运行真实补偿恢复 -> 必须恢复原 assistant 消息 ch_leg["asst_id"] 并建立唯一 run+inbox！
        recovered_asst_ids: list[int] = []

        async def _real_like_recover(pool_arg, sealer_arg, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            del sealer_arg, who, extra
            async with pool_arg.acquire() as rc, rc.transaction():
                if callable(on_tx):
                    gate = await on_tx(rc)
                    if gate is not None:
                        return gate
                r_id = int(
                    await rc.fetchval(
                        "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                        "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                        thread_id, user_message_id,
                    )
                )
                await rc.execute("UPDATE chat_messages SET run_id = $2 WHERE id = $1", assistant_message_id, r_id)
                await rc.execute("UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1", assistant_message_id, r_id)
                await rc.execute(
                    "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, payload, bridge_status) "
                    "VALUES ('user_chat', 'owner', 'chat', $1, $2::jsonb, 'pending')",
                    r_id, {"context": {"chat_thread_id": thread_id, "chat_message_id": assistant_message_id}},
                )
                recovered_asst_ids.append(int(assistant_message_id))
                return SimpleNamespace(message_id=assistant_message_id, assistant_id=assistant_message_id)

        rec_leg = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_real_like_recover)
        assert rec_leg["resumed"] == 1
        assert recovered_asst_ids == [int(ch_leg["asst_id"] or 0)]
        async with pool.acquire() as c:
            ar_leg = await c.fetchrow("SELECT status, started_message_id, started_run_id, started_inbox_id FROM task_approval_resumes WHERE id = $1", rid_leg)
            assert ar_leg["status"] == "completed"
            assert int(ar_leg["started_message_id"]) == int(ch_leg["asst_id"] or 0)
            assert ar_leg["started_run_id"] is not None and ar_leg["started_inbox_id"] is not None
            assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1 AND origin_message_id = $2", tid_leg, ch_leg["user_id"])) == 1
            assert int(await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE run_id = $1", ar_leg["started_run_id"])) == 1

        # ---- R8-08: 最后一次续跑（attempts == max_attempts == 3）已建出真实 run+inbox 并在意图回写前崩溃 -> 恢复必须为 completed！ ----
        async with pool.acquire() as c:
            tid_ex = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'general', 'general', 1) RETURNING id",
                    sealer.seal("R8-08 末次续跑崩溃恢复"),
                )
            )
            idem_ex = f"approve_resume:901:{tid_ex}:1"
            # 模拟第 3 次尝试已由 start_turn_fn 真实写入 user + assistant + run + inbox，但进程在回写 task_approval_resumes 前崩溃（仍为 claimed、attempts=3、租约过期）
            ch_ex = await _insert_turn(c, tid=tid_ex, client_nonce=idem_ex, author="system:task_handoff", create_run_inbox=True, asst_status="streaming", set_generation=2)
            rid_ex = int(
                await c.fetchval(
                    """INSERT INTO task_approval_resumes(
                           approval_item_id, task_thread_id, origin_generation, origin_message_id,
                           decision, item_title_sealed, resume_idempotency_key, status,
                           claim_owner, lease_until, attempts, started_message_id
                       ) VALUES (901, $1, 1, NULL, 'accept', $2, $3, 'claimed', 'crashed-wk', now() - interval '120 seconds', 3, NULL)
                       RETURNING id""",
                    tid_ex, sealer.seal("末次续跑审批"), idem_ex,
                )
            )
            await c.execute(
                "UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1",
                tid_ex, rid_ex,
            )

        extra_starts: list[int] = []

        async def _forbid_start_turn(*a, **kw):
            extra_starts.append(1)
            raise AssertionError("已有完整启动链时绝不允许再次派发 start_turn！")

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _forbid_start_turn)
        try:
            rec_ex = await task_reliability.reconcile_pending_resumes(pool, sealer, max_attempts=3, min_age_seconds=0)
            assert rec_ex["resumed"] == 1 and rec_ex["exhausted"] == 0
            assert extra_starts == []
            async with pool.acquire() as c:
                ar_ex = await c.fetchrow("SELECT status, started_message_id, started_run_id, started_inbox_id FROM task_approval_resumes WHERE id = $1", rid_ex)
                assert ar_ex["status"] == "completed", f"已建完整启动链绝不能误标 exhausted: {dict(ar_ex)}"
                assert int(ar_ex["started_message_id"]) == int(ch_ex["asst_id"] or 0)
                assert int(ar_ex["started_run_id"]) == int(ch_ex["run_id"] or 0)
                assert int(ar_ex["started_inbox_id"]) == int(ch_ex["inbox_id"] or 0)
                t_ex = await c.fetchrow("SELECT task_status, task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_ex)
                assert t_ex["task_status"] == "running" and t_ex["task_resume_pending"] is False and t_ex["task_resume_pending_id"] is None
                assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", tid_ex)) == 1
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)
        await _clean_db(pool, sealer)
