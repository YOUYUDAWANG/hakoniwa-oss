"""Phase B R9 生产级红队全门禁集成测试（R9-01 .. R9-08）。

严格覆盖 R8 独立复审提出的全部 4 项 P0、4 项 P1 与 8 条生产链验收门禁：
- R9-01 (P0-01): 已启动会话模型缺失、标题变更、列表暂时为空、多候选 -> 严禁生成 not_started 或假停止，始终保持 reconciling 与 active.json；
- R9-02 (P0-02): 不同工作树同短标题、相同请求前八位、路径后缀相似、多候选、历史 step 排除、Worker 与补偿器并发登记 -> 零错误 session 绑定、零错误中断、不覆盖 Worker 新鲜事实；
- R9-03 (P0-03): 停止事务已提交、watch 尚未同步的精确并发窗口，设备调用自动交付 peek/claim -> available=False、job=None、零真实启动；同时验证正常未停后台交付在原聊天已 done 后仍可合法领取；
- R9-04 (P0-04): 外部审批 running 或 effect_state='unknown' 时最后一个必要工坊完成（含调用方显式传 has_open_approval=False）-> 任务绝不进入 done、绝不发完成回执；审批落定后仅唯一续跑一次；
- R9-05 (P1-01): task_events.process_pending_triggers() 建出真实 run+inbox 后启动函数抛异常（普通尝试与最后一次尝试）-> 优先晋升 spawned 且唯一启动链；
- R9-06 (P1-02): 失败工坊完全从业务查询（nijika_t3_op overview + hakoniwa_task_op list + start 返回值，零 SQL 取 ID）取得 supersedes_execution_id 并通过生产入口精准重试；
- R9-07 (P1-03): 250 旧库携带 4 类数据（唯一合法在途、多候选歧义、单候选证据不足、已完整启动）升级 251->252->253->254 -> 无悬空 pending、无盲续跑、合法与已完成均正确收敛；
- R9-08 (P1-04): 活动 run 已绑定但 task_turns 缺失或代际不符 -> reserve_start_receipt / is_launch_authorized / authorize_and_mark_rpc_claimed 全部拦截，零新增执行器、零外发。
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
    chat_main,
    chat_tasks,
    event_coalescer,
    kettu_desktop,
    kettu_worker,
    nijika_bridge,
    proactivity_policy,
    server,
    t3_workspace,
    task_events,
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
    insert_task_turn: bool = True,
    inbox_status: str = "claimed",
) -> dict[str, int | None]:
    u_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) "
            "VALUES ($1, 'user', 'user', '', 'done', $2, $3) RETURNING id",
            tid, author, client_nonce,
        )
    )
    r_id: int | None = None
    in_id: int | None = None
    if create_run_inbox:
        r_id = int(
            await conn.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                tid, u_id,
            )
        )
    a_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parent_id, parts, status, run_id) "
            "VALUES ($1, 'assistant', 'nijika', $2, '', $3, $4) RETURNING id",
            tid, u_id, asst_status, r_id,
        )
    )
    if create_run_inbox and r_id is not None:
        in_id = int(
            await conn.fetchval(
                "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id, payload, bridge_status) "
                "VALUES ('user_chat', 'owner', 'chat', $1, $1, $2, $3, 'nijika', $4::jsonb, $5) RETURNING id",
                r_id, tid, u_id,
                {"context": {"chat_thread_id": tid, "chat_message_id": a_id, "origin_message_id": u_id, "wake": {"trusted_input": True}}},
                inbox_status,
            )
        )
    if set_generation is None:
        new_gen = int(
            await conn.fetchval(
                "UPDATE chat_threads SET task_generation = task_generation + 1, task_active_message_id = $2 WHERE id = $1 RETURNING task_generation",
                tid, a_id,
            )
        )
    else:
        new_gen = int(
            await conn.fetchval(
                "UPDATE chat_threads SET task_generation = $3, task_active_message_id = $2 WHERE id = $1 RETURNING task_generation",
                tid, a_id, int(set_generation),
            )
        )
    if insert_task_turn:
        await conn.execute(
            "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, $2, $3, $4)",
            tid, new_gen, a_id, r_id,
        )
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id, "gen": new_gen}


async def test_r9_01_02_session_lookup_no_false_not_started_and_no_wrong_snapshot_binding(settings, monkeypatch, tmp_path: Path):
    """R9-01 (P0-01) + R9-02 (P0-02): 会话查找绝不误判 not_started；服务端快照绝不凭短标题/子串绑定错会话，且并发不覆盖 Worker 新鲜登记。"""
    # ---- R9-01: 直接测 kettu_desktop.find_session_for_request() 与 kettu_worker._recover_unconfirmed_session() ----
    repo = tmp_path / "repo"
    _init_repo(repo)
    ws = tmp_path / "jobs" / "root-uuid-1" / "aaaaaaaa-1111-2222-3333-444444444444"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / ".git").write_text("gitdir: /tmp/fake\n", encoding="utf-8")
    req_id = "aaaaaaaa-1111-2222-3333-444444444444"
    exp_title = workshop_delivery.session_title(req_id, "develop")
    exp_model = kettu_desktop.PHASE_MODELS["develop"]

    async def _call_returning(sessions: list[dict[str, Any]]):
        async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            assert name == "list_sessions"
            return {"sessions": sessions}
        return await kettu_desktop.find_session_for_request(_call, workspace=ws, request=req_id, phase="develop")

    # 1) 模型缺失（运行中但 model=None）-> 必须是 unverified，绝不能 confirmed_absent=True！
    r_no_model = await _call_returning([{
        "id": "sess-nomodel", "started_by_you": True, "archived": False,
        "agent": kettu_desktop.AGENT, "project": str(ws.resolve()),
        "title": exp_title, "mode": {"id": "default"}, "status": "running", "model": None,
    }])
    assert r_no_model["status"] == "unverified" and r_no_model["found"] is False and r_no_model["confirmed_absent"] is False

    # 2) 标题已变更 -> 必须是 unverified，绝不能 confirmed_absent=True！
    r_renamed = await _call_returning([{
        "id": "sess-renamed", "started_by_you": True, "archived": False,
        "agent": kettu_desktop.AGENT, "project": str(ws.resolve()),
        "title": "用户手动重命名的会话", "mode": {"id": "default"}, "status": "running", "model": {"id": exp_model},
    }])
    assert r_renamed["status"] == "unverified" and r_renamed["found"] is False and r_renamed["confirmed_absent"] is False

    # 3) 列表暂时为空 -> 必须是 not_found_unconfirmed，绝不能 confirmed_absent=True！
    r_empty = await _call_returning([])
    assert r_empty["status"] == "not_found_unconfirmed" and r_empty["found"] is False and r_empty["confirmed_absent"] is False

    # 4) 同工作树多候选 -> ambiguous，绝不能绑定或 confirmed_absent=True！
    r_multi = await _call_returning([
        {"id": "s1", "started_by_you": True, "archived": False, "agent": kettu_desktop.AGENT, "project": str(ws.resolve()), "title": exp_title, "mode": {"id": "default"}, "status": "running", "model": {"id": exp_model}},
        {"id": "s2", "started_by_you": True, "archived": False, "agent": kettu_desktop.AGENT, "project": str(ws.resolve()), "title": "other", "mode": {"id": "default"}, "status": "running", "model": {"id": exp_model}},
    ])
    assert r_multi["status"] == "ambiguous" and r_multi["found"] is False and r_multi["confirmed_absent"] is False

    # 5) Worker 在上述三种情形下都必须上报 start_unconfirmed 并保留 active.json，绝不生成 not_started！
    active_p = tmp_path / "active.json"
    active_obj = {"root": "root-uuid-1", "request": req_id, "phase": "develop", "session": None, "base": None, "head": None, "project": "箱庭"}
    active_p.write_text(json.dumps(active_obj), encoding="utf-8")
    seen_hints: list[str] = []

    async def _fake_exchange(body: dict[str, Any]) -> dict[str, Any]:
        seen_hints.append(str((body.get("detail") or {}).get("hint") or ""))
        return {"ok": True, "reconciling": True, "keep_active": True}

    async def _call_empty(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"sessions": []}

    rec, done = await kettu_worker._recover_unconfirmed_session(_fake_exchange, _call_empty, ws, active_p, dict(active_obj))
    assert rec is False and done is True
    assert seen_hints == ["start_unconfirmed"], f"绝不允许输出 not_started: {seen_hints}"
    assert active_p.exists(), "必须保留 active.json 等待后续核实"

    # ---- R9-02: 服务端 find_delivery_session_in_snapshot 五大边界 + 并发不覆盖 Worker 新鲜登记 ----
    workshop_kettu.reset_bridge_state()
    root_u = str(uuid.uuid4())
    req_u = "12345678-aaaa-bbbb-cccc-111111111111"
    req_same_prefix = "12345678-dddd-eeee-ffff-222222222222"
    short_title = workshop_delivery.session_title(req_u, "develop")
    now_ts = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()

    def _push_threads(thrs: list[dict[str, Any]]) -> None:
        enriched = [
            {
                "raw_environment_id": workshop_kettu.ENV_ID,
                "raw_agent": "antigravity",
                "started_by_you": True,
                **t,
            }
            for t in thrs
        ]
        workshop_kettu._sync_snapshot({"sampled_at": now_ts, "threads": enriched})

    # 1) 不同工作树 + 相同短标题 -> None
    _push_threads([{
        "thread_id": "other-sess", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity",
        "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False,
        "worktree_path": f"/path/to/user/kettu-jobs/jobs/other-root/{req_same_prefix}",
    }])
    assert workshop_kettu.find_delivery_session_in_snapshot(root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model) is None

    # 2) 相同前八位不同完整 request -> None
    _push_threads([{
        "thread_id": "prefix-sess", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity",
        "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False,
        "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_u}/{req_same_prefix}",
    }])
    assert workshop_kettu.find_delivery_session_in_snapshot(root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model) is None

    # 3) 路径后缀相似（-copy / 子目录 / 非 jobs 父目录）-> 全部 None
    _push_threads([
        {"thread_id": "sfx-1", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity", "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False, "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_u}/{req_u}-copy"},
        {"thread_id": "sfx-2", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity", "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False, "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_u}/{req_u}/nested"},
        {"thread_id": "sfx-3", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity", "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False, "worktree_path": f"/path/to/user/other/{root_u}/{req_u}"},
    ])
    assert workshop_kettu.find_delivery_session_in_snapshot(root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model) is None

    # 4) 同路径多候选（且无唯一标题收敛）+ 历史 step 排除 -> None
    _push_threads([
        {"thread_id": "dup-1", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity", "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False, "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_u}/{req_u}"},
        {"thread_id": "dup-2", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity", "model": exp_model, "project": "箱庭", "title": short_title, "status": "running", "archived": False, "worktree_path": f"/path/to/user/kettu-jobs/jobs/{root_u}/{req_u}"},
    ])
    assert workshop_kettu.find_delivery_session_in_snapshot(root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model) is None
    assert workshop_kettu.find_delivery_session_in_snapshot(
        root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model, excluded_sessions={"dup-1", "dup-2"},
    ) is None

    # 5) 并发保护：Worker 已在持锁回写前登记新鲜 session -> 对账器绝不覆盖！
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        async with pool.acquire() as c:
            tid_conc = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R9-02 并发不覆盖测试"),
                )
            )
            ch_c = await _insert_turn(c, tid=tid_conc, client_nonce="r902-conc", asst_status="done")
            eid_c = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_conc, task_generation=1, launch_request_id=root_u,
                source_inbox_id=ch_c["inbox_id"], source_run_id=ch_c["run_id"],
                environment_id=workshop_kettu.ENV_ID, execution_kind="kettu_delivery", target_key="箱庭",
            )
            await c.execute(
                "UPDATE task_executions SET workshop_thread_id=$2, workshop_root_id=$2, execution_status='reconciling', stop_requested_at=now() WHERE id=$1",
                eid_c, root_u,
            )
            d_init = {
                "engine": "kettu", "phase": "develop", "request": req_u, "initial_request": root_u,
                "model": exp_model, "project_id": "箱庭", "claimed_at": datetime.now(timezone.utc).isoformat(),
                "start_unconfirmed": True, "steps": [],
            }
            await workshop_state._save_nijika_watches(c, {
                f"{workshop_kettu.ENV_ID}:{root_u}": {
                    "env_id": workshop_kettu.ENV_ID, "thread_id": root_u, "project": "箱庭",
                    "stop_requested": True, "review_policy": {"delivery": d_init},
                }
            })

        # 钩住 find_delivery_session_in_snapshot：返回 cand-from-snap 的同时模拟 Worker 刚抢先落库 worker-fresh-sid！
        def _racy_find(**kw):
            return "cand-from-snap"

        orig_find = task_execution._KETTU_HOOKS.get("find_delivery_session_in_snapshot")
        orig_lock = workshop_state._lock_nijika_watches
        injected = False

        async def _inject_worker_write(conn_arg):
            nonlocal injected
            await orig_lock(conn_arg)
            if not injected:
                injected = True
                w_now = await workshop_state._load_nijika_watches(conn_arg)
                w_now[f"{workshop_kettu.ENV_ID}:{root_u}"]["review_policy"]["delivery"]["session"] = "worker-fresh-sid"
                await workshop_state._save_nijika_watches(conn_arg, w_now)

        monkeypatch.setitem(task_execution._KETTU_HOOKS, "find_delivery_session_in_snapshot", _racy_find)
        monkeypatch.setattr(workshop_state, "_lock_nijika_watches", _inject_worker_write)
        try:
            await task_execution.reconcile_pending_executions(pool, sealer, min_age_seconds=0)
            async with pool.acquire() as c:
                w_after = (await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root_u}"]
                assert w_after["review_policy"]["delivery"]["session"] == "worker-fresh-sid"
        finally:
            monkeypatch.setitem(task_execution._KETTU_HOOKS, "find_delivery_session_in_snapshot", orig_find)
        await _clean_db(pool, sealer)


async def test_r9_03_04_delivery_claim_stop_barrier_and_settle_blocks_on_unknown_approval(settings, monkeypatch):
    """R9-03 (P0-03) + R9-04 (P0-04): 停止已提交 watch 未同步窗口自动交付 claim 返回 job=None；审批 running/unknown 时工坊完成绝不提前 done。"""
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        monkeypatch.setattr(workshop_kettu, "_require_key", lambda st, who: None)
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
        worker_who = Principal("kettu_worker", "studio-worker", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r903")

        # ---- R9-03: 并发屏障停在 request_stop 事务已提交、mark_watch_stop_requested 尚未执行前 ----
        async with pool.acquire() as c:
            tid_d = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R9-03 自动交付 claim 停止竞态"),
                )
            )
            ch_d = await _insert_turn(c, tid=tid_d, client_nonce="r903-g1", asst_status="done")
            inbox_d = int(ch_d["inbox_id"] or 0)
        st_d = await workshop_kettu.start(server.state, task=inbox_d, chat=tid_d, project="箱庭", title="交付竞态", goal="测试停止窗口")
        assert st_d.get("ok") is True
        root_d = str(st_d["root"])
        # 模拟原聊天回合已正常完成（inbox bridge_status='done'），工坊仍在排队待领取
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET bridge_status = 'done' WHERE id = $1", inbox_d)

        stop_tx_done = asyncio.Event()
        allow_watch_stop = asyncio.Event()

        async def _barrier_stop_ws(*, workshop_thread_id: str, environment_id: str, execution_kind: str) -> dict[str, Any]:
            stop_tx_done.set()
            await allow_watch_stop.wait()
            return await chat_tasks.stop_workshop_execution(
                server.state, workshop_thread_id=workshop_thread_id, environment_id=environment_id, execution_kind=execution_kind,
            )

        stop_task = asyncio.create_task(
            task_execution.request_stop(pool, sealer, task_thread_id=tid_d, stop_workshop_fn=_barrier_stop_ws)
        )
        await asyncio.wait_for(stop_tx_done.wait(), timeout=5.0)
        # 此时：DB 停止事务已提交，但 watch["stop_requested"] 仍为 False！
        peek_res = await workshop_kettu.exchange(server.state, worker_who, {"op": "peek"})
        assert peek_res == {"ok": True, "available": False}
        claim_res = await workshop_kettu.exchange(server.state, worker_who, {"op": "claim"})
        assert claim_res == {"ok": True, "job": None}, f"停止已提交绝不能派发自动交付 job: {claim_res}"
        allow_watch_stop.set()
        await asyncio.wait_for(stop_task, timeout=5.0)
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = $1", root_d)) == "stopped"

        # 对照验证：未停止的后台交付在原聊天已 done（inbox bridge_status='done'）后仍可合法被 claim！
        async with pool.acquire() as c:
            tid_ok = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R9-03 正常后台交付跨回合领取"),
                )
            )
            ch_ok = await _insert_turn(c, tid=tid_ok, client_nonce="r903-ok", asst_status="done")
            inbox_ok = int(ch_ok["inbox_id"] or 0)
        st_ok = await workshop_kettu.start(server.state, task=inbox_ok, chat=tid_ok, project="箱庭", title="正常跨回合交付", goal="继续交付")
        assert st_ok.get("ok") is True
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_inbox SET bridge_status = 'done' WHERE id = $1", inbox_ok)
        claim_ok = await workshop_kettu.exchange(server.state, worker_who, {"op": "claim"})
        assert claim_ok.get("ok") is True and isinstance(claim_ok.get("job"), dict) and claim_ok["job"]["root"] == st_ok["root"]

        # ---- R9-04: 外部审批 running / unknown 时最后一个必要工坊完成 -> 任务不得 done、不发完成回执 ----
        for mode_case in ("running_card", "unknown_effect_card"):
            async with pool.acquire() as c:
                tid_s = int(
                    await c.fetchval(
                        "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_chat_outcome) "
                        "VALUES ($1, 'task', 'waiting_user', 'engineering', 'engineering', 0, 'done') RETURNING id",
                        sealer.seal(f"R9-04 {mode_case}"),
                    )
                )
                ch_s = await _insert_turn(c, tid=tid_s, client_nonce=f"r904-{mode_case}", asst_status="done")
                run_s = int(ch_s["run_id"] or 0)
                if mode_case == "running_card":
                    item_s = int(
                        await c.fetchval(
                            """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision)
                               VALUES ($1, $2, 'suggested', '派活', $3, $4, '{}'::jsonb, 'running', 'accept') RETURNING id""",
                            run_s, f"k-r904-{mode_case}", sealer.seal("运行中审批"), sealer.seal("原因"),
                        )
                    )
                else:
                    item_s = int(
                        await c.fetchval(
                            """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, exec)
                               VALUES ($1, $2, 'suggested', '派活', $3, $4, '{}'::jsonb, 'failed', 'accept', '{"state":"unknown","effect_state":"unknown","effect_key":"ek-r904"}'::jsonb)
                               RETURNING id""",
                            run_s, f"k-r904-{mode_case}", sealer.seal("未知回执审批"), sealer.seal("原因"),
                        )
                    )
                eid_s = await task_execution.record_workshop_launch_intent(
                    c, sealer, task_thread_id=tid_s, task_generation=1, launch_request_id=f"req-r904-{mode_case}",
                    source_inbox_id=ch_s["inbox_id"], source_run_id=run_s,
                    environment_id=workshop_kettu.ENV_ID, execution_kind="kettu_direct", target_key="箱庭",
                )
                await c.execute("UPDATE task_executions SET workshop_thread_id=$2, execution_status='running' WHERE id=$1", eid_s, f"ws-r904-{mode_case}")
                # 最后一个必要工坊完成！
                await task_execution.sync_workshop_progress(
                    c, sealer,
                    workshop_thread_id=f"ws-r904-{mode_case}",
                    launch_request_id=f"req-r904-{mode_case}",
                    raw_status="done",
                    milestone_summary="工坊已完成",
                )
                # 即使调用方显式传入 has_open_approval=False，也不得覆盖 DB 真实未决审批！
                res_force = await task_execution.settle_task_state(
                    c, sealer, task_thread_id=tid_s, expected_generation=1, has_open_approval=False,
                )
                assert res_force["status"] == "waiting_user", f"{mode_case} 绝不能进入 done: {res_force}"
                assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_s)) == "waiting_user"
                assert int(await c.fetchval("SELECT count(*) FROM task_receipts WHERE task_thread_id = $1", tid_s)) == 0

                # 查明审批结果后，仅允许唯一一次续跑
                await c.execute(
                    "UPDATE butler_items SET status='accepted', exec='{\"state\":\"sent\",\"effect_state\":\"applied\"}'::jsonb, decided_at=now()-interval '60 seconds' WHERE id=$1",
                    item_s,
                )
            launched_r904: list[int] = []

            async def _fake_start_r904(who, tid_arg, parent_id, text, files, model, extra, audit_as="chat", on_tx=None):
                del who, parent_id, text, files, model, audit_as
                async with pool.acquire() as c2, c2.transaction():
                    if callable(on_tx):
                        g = await on_tx(c2)
                        if g is not None:
                            return g
                    ch_n = await _insert_turn(c2, tid=int(tid_arg), client_nonce=str(extra.get("client_nonce") or f"n-{len(launched_r904)}"), author="system:task_handoff")
                    launched_r904.append(int(ch_n["run_id"] or 0))
                    return SimpleNamespace(message_id=ch_n["asst_id"], assistant_id=ch_n["asst_id"])

            orig_st = task_reliability._hooks.get("start_turn")
            monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start_r904)
            try:
                rec1 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
                rec2 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
                assert rec1["resumed"] == 1 and rec2["resumed"] == 0 and len(launched_r904) == 1
            finally:
                monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)
        await _clean_db(pool, sealer)


async def test_r9_05_06_07_08_event_exc_spawned_business_retry_id_254_migration_and_task_turns_gate(settings, monkeypatch):
    """R9-05 (P1-01) + R9-06 (P1-02) + R9-07 (P1-03) + R9-08 (P1-04)。"""
    r2_248_sql = subprocess.check_output(
        ["git", "show", "1a14f349:hakoniwa/migrations/248_task_v2_execution.sql"],
        cwd=str(ROOT), text=True,
    )
    mig_249_sql = (ROOT / "hakoniwa" / "migrations" / "249_phase_b_r3_upgrade.sql").read_text("utf-8")
    mig_250_sql = (ROOT / "hakoniwa" / "migrations" / "250_phase_b_r5_hardening.sql").read_text("utf-8")
    mig_251_sql = (ROOT / "hakoniwa" / "migrations" / "251_phase_b_r6_hardening.sql").read_text("utf-8")
    mig_252_sql = (ROOT / "hakoniwa" / "migrations" / "252_phase_b_r7_hardening.sql").read_text("utf-8")
    mig_253_sql = (ROOT / "hakoniwa" / "migrations" / "253_phase_b_r8_hardening.sql").read_text("utf-8")
    mig_254_sql = (ROOT / "hakoniwa" / "migrations" / "254_phase_b_r9_hardening.sql").read_text("utf-8")

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="test")

        # ---- R9-05: 事件建出真实 run+inbox 后启动函数抛异常（普通尝试与末次尝试）-> 必须晋升 spawned 且唯一链路 ----
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        for attempt_case, init_attempts in (("normal_attempt", 0), ("final_attempt", task_events.MAX_START_ATTEMPTS - 1)):
            async with pool.acquire() as c:
                tr_id = int(
                    await c.fetchval(
                        """INSERT INTO task_event_triggers(
                               event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                               start_idempotency_key, attempts
                           ) VALUES ($1, 'important_mail_action', 'pending', $2, $3, $4, $5)
                           RETURNING id""",
                        f"fp-r905-{attempt_case}",
                        f"mail:r905-{attempt_case}",
                        sealer.seal(json.dumps({"title": f"事件建链后抛错 {attempt_case}", "goal": "核对"}, ensure_ascii=False)),
                        f"ev-idem-r905-{attempt_case}",
                        init_attempts,
                    )
                )

            async def _launch_then_raise(who, tid_arg, parent_id, text, files, model, extra, audit_as="chat", on_tx=None):
                del who, parent_id, text, files, model, audit_as
                async with pool.acquire() as c2, c2.transaction():
                    if callable(on_tx):
                        g = await on_tx(c2)
                        if g is not None:
                            return g
                    await _insert_turn(c2, tid=int(tid_arg), client_nonce=str(extra["client_nonce"]), author="system:task_handoff", create_run_inbox=True)
                raise RuntimeError("crash_after_db_launch_committed")

            st_ev = await task_events.process_pending_triggers(
                pool, sealer, start_turn_fn=_launch_then_raise,
                now=datetime.now(timezone.utc) + timedelta(hours=3 if init_attempts > 0 else 0),
            )
            assert st_ev["spawned"] == 1, f"{attempt_case}: {st_ev}"
            async with pool.acquire() as c:
                tr_row = await c.fetchrow("SELECT status, task_thread_id, started_run_id, started_inbox_id FROM task_event_triggers WHERE id = $1", tr_id)
                assert tr_row["status"] == "spawned", f"{attempt_case}: 必须晋升 spawned 绝不误标 retry_wait/start_failed: {dict(tr_row)}"
                assert tr_row["started_run_id"] is not None and tr_row["started_inbox_id"] is not None
                assert int(await c.fetchval("SELECT count(*) FROM butler_runs WHERE origin_thread_id = $1", tr_row["task_thread_id"])) == 1
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "off"}, actor="owner")

        # ---- R9-06: 零 SQL 取 ID，从真实业务查询取得失败执行器 ID 后经 MCP 入口显式重试 ----
        async with pool.acquire() as c:
            tid_biz = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R9-06 业务查询获取重试ID"),
                )
            )
            ch_biz = await _insert_turn(c, tid=tid_biz, client_nonce="r906-g1")
            inbox_biz = int(ch_biz["inbox_id"] or 0)
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": inbox_biz, "chat_thread_id": tid_biz, "run_id": ch_biz["run_id"], "lane": "chat"})
        monkeypatch.setattr(t3_workspace, "_resolve_origin_chat_thread", lambda st, tm: asyncio.sleep(0, result=tid_biz))
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
        monkeypatch.setattr(t3_workspace.quota_unified, "shadow_advice", lambda *a, **kw: asyncio.sleep(0, result={}))

        # 1) 通过真实工坊入口创建首次交付 -> 返回结果直接带 execution_id
        first_deliv = await t3_workspace.nijika_t3_op(server.state, owner_who, op="deliver", project="箱庭", title="首次交付", prompt="实现功能")
        assert first_deliv.get("ok") is True and isinstance(first_deliv.get("execution_id"), int)
        # 模拟该次交付失败
        async with pool.acquire() as c:
            await task_execution.sync_workshop_progress(
                c, sealer, workshop_thread_id=str(first_deliv["root"]), launch_request_id=str(first_deliv["root"]),
                raw_status="failed", milestone_summary="首次交付验收未通过",
            )
        # 2) 从真实业务查询接口（nijika_t3_op overview 与 hakoniwa_task_op list）获取可重试失败执行器，零 SQL 取 ID！
        ov = await t3_workspace.nijika_t3_op(server.state, owner_who, op="overview")
        assert ov.get("ok") is True
        retry_list = ov.get("retryable_failed_executions") or []
        assert len(retry_list) == 1 and retry_list[0]["can_retry"] is True and retry_list[0]["target_key"] == "箱庭"
        biz_failed_eid = int(retry_list[0]["execution_id"])
        assert biz_failed_eid == int(first_deliv["execution_id"])

        task_list_res = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="list")
        assert task_list_res.get("ok") is True
        matched_task = next(t for t in task_list_res["tasks"] if int(t["id"]) == tid_biz)
        assert any(int(x["execution_id"]) == biz_failed_eid for x in matched_task["retryable_failed_executions"])

        # 3) 使用业务查询拿到的 biz_failed_eid 经真实生产入口重试！
        retry_res = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="deliver", project="箱庭", title="业务入口显式重试", prompt="修复并重验",
            supersedes_execution_id=biz_failed_eid,
        )
        assert retry_res.get("ok") is True and isinstance(retry_res.get("execution_id"), int) and retry_res["execution_id"] != biz_failed_eid
        # 替代后原失败执行器不再出现在可重试列表
        ov_after = await t3_workspace.nijika_t3_op(server.state, owner_who, op="overview")
        assert not any(int(x["execution_id"]) == biz_failed_eid for x in (ov_after.get("retryable_failed_executions") or []))

        # ---- R9-08: 活动 run 已绑定但 task_turns 缺失或代际不符 -> 全部拦截，零新增执行器 ----
        async with pool.acquire() as c:
            tid_tt = int(
                await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal("R9-08 task_turns 缺失与错代"),
                )
            )
            # Case A: 活动 assistant 已绑定 run 且与 inbox.run_id 相等，但 task_turns 缺失！
            ch_miss = await _insert_turn(c, tid=tid_tt, client_nonce="r908-miss", create_run_inbox=True, insert_task_turn=False)
        res_miss = await workshop_state.reserve_start_receipt(
            server.state, int(ch_miss["inbox_id"] or 0), "req-r908-miss", workshop_kettu.ENV_ID, "箱庭", "缺失轮次映射",
        )
        assert isinstance(res_miss, dict) and res_miss.get("ok") is False and res_miss.get("stale_turn") is True

        # Case B: task_turns 存在但代际不符（task_turns.gen=1 而 thread.gen=2）
        async with pool.acquire() as c:
            await c.execute(
                "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, 1, $2, $3)",
                tid_tt, ch_miss["asst_id"], ch_miss["run_id"],
            )
            await c.execute("UPDATE chat_threads SET task_generation = 2 WHERE id = $1", tid_tt)
        res_badgen = await workshop_state.reserve_start_receipt(
            server.state, int(ch_miss["inbox_id"] or 0), "req-r908-badgen", workshop_kettu.ENV_ID, "箱庭", "错代轮次映射",
        )
        assert isinstance(res_badgen, dict) and res_badgen.get("ok") is False and res_badgen.get("stale_turn") is True
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_executions WHERE task_thread_id = $1", tid_tt)) == 0
            # 同时验证 authorize_and_mark_rpc_claimed 对已建执行器但 task_turns 损坏的情况也严格拦下！
            await c.execute(
                """INSERT INTO task_executions(
                       task_thread_id, task_generation, effective_generation, environment_id, launch_source,
                       source_inbox_id, source_run_id, launch_request_id, execution_kind, execution_status, target_key
                   ) VALUES ($1, 2, 2, 'kettu-studio', 'mcp_t3_starts', $2, $3, 'req-r908-claim', 'kettu_direct', 'starting', '箱庭')""",
                tid_tt, ch_miss["inbox_id"], ch_miss["run_id"],
            )
            assert await task_execution.is_launch_authorized(c, launch_request_id="req-r908-claim") is False
            async with c.transaction():
                auth_c = await task_execution.authorize_and_mark_rpc_claimed(c, launch_request_id="req-r908-claim")
            assert auth_c["authorized"] is False and auth_c["reason"] == "active_turn_mismatch"

        # ---- R9-07: 250 旧库四类在途数据顺序升级 251 -> 252 -> 253 -> 254 ----
        await _clean_db(pool, sealer)
        async with pool.acquire() as c, c.transaction():
            await c.execute(
                """DROP TABLE IF EXISTS task_approval_resumes, task_turns, task_receipts_dedup_archive,
                                       task_event_triggers, task_artifact_evidence, task_executions CASCADE"""
            )
            await c.execute("DROP INDEX IF EXISTS idx_task_receipts_terminal_once")
            await c.execute(
                """ALTER TABLE chat_threads
                     DROP COLUMN IF EXISTS task_domain, DROP COLUMN IF EXISTS task_plan_steps,
                     DROP COLUMN IF EXISTS task_steps_revision, DROP COLUMN IF EXISTS task_workshop_id,
                     DROP COLUMN IF EXISTS task_source, DROP COLUMN IF EXISTS task_execution_identity,
                     DROP COLUMN IF EXISTS task_event_trigger_id, DROP COLUMN IF EXISTS task_stop_requested_at,
                     DROP COLUMN IF EXISTS task_chat_outcome, DROP COLUMN IF EXISTS task_resume_pending,
                     DROP COLUMN IF EXISTS task_resume_pending_id, DROP COLUMN IF EXISTS task_resume_requested_at,
                     DROP COLUMN IF EXISTS task_resume_attempts, DROP COLUMN IF EXISTS task_resume_decision,
                     DROP COLUMN IF EXISTS task_resume_item_title, DROP COLUMN IF EXISTS task_origin_user_message_id,
                     DROP COLUMN IF EXISTS task_origin_run_id"""
            )
            await c.execute("ALTER TABLE butler_items DROP COLUMN IF EXISTS user_decision")
            if await c.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL"):
                await c.execute("ALTER TABLE t3_threads DROP COLUMN IF EXISTS local_optimistic, DROP COLUMN IF EXISTS device_observed_at")
            await c.execute(r2_248_sql)
            await c.execute(mig_249_sql)
            await c.execute(mig_250_sql)

            # (1) 唯一合法在途（附带真实同线程已通过审批卡）
            tid_u = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE) RETURNING id",
                sealer.seal("R9-07 1-合法在途"),
            ))
            ch_u_orig = await _insert_turn(c, tid=tid_u, client_nonce="r907-u-orig", author="owner", create_run_inbox=True, asst_status="done", set_generation=1)
            bi_u = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, decided_at) "
                "VALUES ($1, 'k-r907-u', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', now()) RETURNING id",
                ch_u_orig["run_id"], sealer.seal("R9-07 合法审批"),
            ))
            idem_u = f"approve_resume:{bi_u}:{tid_u}:1"
            ch_u = await _insert_turn(c, tid=tid_u, client_nonce=idem_u, author="system:task_handoff", create_run_inbox=False, set_generation=2)
            rid_u = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, resume_idempotency_key, status, lease_until, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, 'claimed', now()-interval '60s', $5) RETURNING id",
                bi_u, tid_u, ch_u_orig["asst_id"], idem_u, ch_u["asst_id"],
            ))

            # (2) 多候选歧义
            tid_m = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 1, TRUE, 'accept') RETURNING id",
                sealer.seal("R9-07 2-多候选"),
            ))
            await c.execute(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status) "
                "VALUES (201, $1, 1, 'accept', $2, 'pending'), (202, $1, 1, 'accept', $3, 'pending')",
                tid_m, f"approve_resume:201:{tid_m}:1", f"approve_resume:202:{tid_m}:1",
            )

            # (3) 单候选但证据不足（代际不匹配且无匹配消息）
            tid_s = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 3, TRUE, 'accept') RETURNING id",
                sealer.seal("R9-07 3-单候选证据不足"),
            ))
            await c.execute(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status) "
                "VALUES (301, $1, 1, 'accept', $2, 'pending')",
                tid_s, f"approve_resume:301:{tid_s}:1",
            )

            # (4) 实际已完整建出 user+assistant+run+inbox 启动链的旧意图
            tid_c = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 1, TRUE) RETURNING id",
                sealer.seal("R9-07 4-已完整启动"),
            ))
            idem_c = f"approve_resume:401:{tid_c}:1"
            await _insert_turn(c, tid=tid_c, client_nonce=idem_c, author="system:task_handoff", create_run_inbox=True, set_generation=2)
            rid_c = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status, lease_until) "
                "VALUES (401, $1, 1, 'accept', $2, 'claimed', now()-interval '60s') RETURNING id",
                tid_c, idem_c,
            ))

            # 顺序升级 251 -> 252 -> 253 -> 254
            await c.execute(mig_251_sql)
            await c.execute(mig_252_sql)
            await c.execute(mig_253_sql)
            await c.execute(mig_254_sql)

            # 验证 4 类结果：无悬空 pending！
            tu = await c.fetchrow("SELECT task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_u)
            assert tu["task_resume_pending"] is True and int(tu["task_resume_pending_id"]) == rid_u

            tm = await c.fetchrow("SELECT task_status, task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_m)
            assert tm["task_resume_pending"] is False and tm["task_resume_pending_id"] is None and tm["task_status"] == "waiting_user"
            assert [r["status"] for r in await c.fetch("SELECT status FROM task_approval_resumes WHERE task_thread_id = $1", tid_m)] == ["failed_invalid", "failed_invalid"]

            ts = await c.fetchrow("SELECT task_status, task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_s)
            assert ts["task_resume_pending"] is False and ts["task_resume_pending_id"] is None and ts["task_status"] == "waiting_user"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE task_thread_id = $1", tid_s)) == "failed_invalid"

            tc = await c.fetchrow("SELECT task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_c)
            assert tc["task_resume_pending"] is False and tc["task_resume_pending_id"] is None
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_c)) == "completed"
            await c.execute((ROOT / "hakoniwa" / "migrations" / "257_phase_b_r12_hardening.sql").read_text("utf-8"))

        # 升级后再跑补偿：不会盲目重激活多候选/单候选隔离记录，也不会重派已完成记录！
        started_any: list[int] = []

        async def _forbid_new_start(who, tid_arg, *a, **kw):
            started_any.append(int(tid_arg))
            raise AssertionError(f"隔离/已完成线程绝不可被盲目启动: tid={tid_arg}")

        async def _ok_recover(pool_arg, sealer_arg, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            del sealer_arg, who, extra
            assert int(thread_id) == tid_u and int(assistant_message_id) == int(ch_u["asst_id"] or 0)
            async with pool_arg.acquire() as rc, rc.transaction():
                if callable(on_tx):
                    g = await on_tx(rc)
                    if g is not None:
                        return g
                r_id = int(await rc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                    "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    thread_id, user_message_id,
                ))
                await rc.execute("UPDATE chat_messages SET run_id=$2 WHERE id=$1", assistant_message_id, r_id)
                await rc.execute("UPDATE task_turns SET run_id=$2 WHERE assistant_message_id=$1", assistant_message_id, r_id)
                await rc.execute(
                    "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, payload, bridge_status) VALUES ('user_chat', 'owner', 'chat', $1, $2::jsonb, 'pending')",
                    r_id, {"context": {"chat_thread_id": thread_id, "chat_message_id": assistant_message_id}},
                )
                return SimpleNamespace(message_id=assistant_message_id, assistant_id=assistant_message_id)

        orig_st2 = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _forbid_new_start)
        try:
            rec_r9 = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_ok_recover)
            assert rec_r9["resumed"] == 1 and started_any == []
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st2)
        await _clean_db(pool, sealer)
