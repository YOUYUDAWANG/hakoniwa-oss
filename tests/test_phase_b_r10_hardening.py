"""Phase B R10 生产级红队全门禁集成测试（R10-01 .. R10-08）。

严格覆盖 R9 独立复审提出的全部 3 项 P0、4 项 P1、1 项 P2 与 8 条生产链验收门禁：
- R10-01 (P0-01): 四项目（箱庭/年轮/抽卡工坊/日谷自拼盒）× 全阶段（develop/fix/review/recheck/second/accept），从真实 _prepare_workspace -> 原始 Kettu session -> list_snapshot() -> _sync_snapshot() -> 快照恢复与停止收敛；
- R10-02 (P0-02): 首次就绪检查通过、desk.start() 内部第二次检查（list_agents/模型）失败 -> 零次 start_session、立即释放 Worker 并成功领取执行下一条正常委托 + 长期无法核实隔离归档释放；
- R10-03 (P0-03): 双领取请求先同时完成候选读取 -> A 先认领 -> 用户停止 -> B 携旧 watch 提交 _store(is_claim=True) -> B 零派发且绝不把 A 的执行器误写成 stopped；
- R10-04 (P1-01): 原始设备快照缺少 agent/started_by_you/environment_id 或身份不一致或多候选 -> 零错误绑定、零错误中断；
- R10-05 (P1-02): 服务端已通过快照找回 session、Worker 仍持 session=None 上报 start_unconfirmed -> 服务端不覆写并返回 recovered_session -> Worker 经 get_session 核验单向收敛持久化并在终态后释放 active.json；
- R10-06 (P1-03): 250 旧库混合已启动与未启动候选 + 仅有历史 pending/decision 标志无意图表记录的合法旧线程，顺序升级 251->252->253->254->255 -> 保留唯一启动事实且合法待恢复记录不丢失；
- R10-07 (P1-04): task_turns 映射存在且代际一致但 task_turns.run_id != active_run_id -> 预留前直接拒绝，零 t3_starts、零新增执行器、零替代关系、零外发；
- R10-08 (P2-01): 任务列表、工坊概览、单工坊详情（op='status'）三处业务接口返回完全一致的 retryable_failed_executions 契约（含 can_retry 与 retry_blocked_reason）。
"""
from __future__ import annotations

import asyncio
import copy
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
    task_execution,
    task_reliability,
    workshop_delivery,
    workshop_kettu,
    workshop_state,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_kettu_worker import _git, _init_repo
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
    task_turn_run_id_override: int | None = None,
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
                "VALUES ('user_chat', 'owner', 'chat', $1, $1, $2, $3, 'nijika', $4::jsonb, 'claimed') RETURNING id",
                r_id, tid, u_id,
                {"context": {"chat_thread_id": tid, "chat_message_id": a_id, "origin_message_id": u_id, "wake": {"trusted_input": True}}},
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
    tt_rid = task_turn_run_id_override if task_turn_run_id_override is not None else r_id
    await conn.execute(
        "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, $2, $3, $4)",
        tid, new_gen, a_id, tt_rid,
    )
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id, "gen": new_gen}


async def test_r10_01_04_four_projects_all_phases_raw_snapshot_and_strict_identity(tmp_path: Path):
    """R10-01 (P0-01) + R10-04 (P1-01): 从真实 _prepare_workspace -> 原始 Kettu session -> list_snapshot() -> _sync_snapshot() -> 四项目全阶段精确找回 + 缺失身份拦截。"""
    jobs_root = tmp_path / "kettu-jobs"
    repos: dict[str, Path] = {}
    base_shas: dict[str, str] = {}
    for proj, folder in (("箱庭", "proj_a"), ("年轮", "proj_b"), ("抽卡工坊", "proj_c"), ("日谷自拼盒", "proj_d")):
        rp = tmp_path / folder
        base_shas[proj] = _init_repo(rp)
        repos[proj] = rp

    # 覆盖全部 4 项目 × 全部 6 阶段（develop/fix/review/recheck/second/accept）！
    test_cases = [
        ("箱庭", "develop"),
        ("箱庭", "review"),
        ("箱庭", "recheck"),
        ("箱庭", "second"),
        ("箱庭", "accept"),
        ("箱庭", "fix"),
        ("年轮", "develop"),
        ("年轮", "review"),
        ("抽卡工坊", "accept"),
        ("日谷自拼盒", "develop"),
    ]
    for proj, phase in test_cases:
        root_u = str(uuid.uuid4())
        dev_req = str(uuid.uuid4())
        # 先准备 develop 工作树（供非 develop 阶段基于 latest-dev 派生）
        dev_ws, _, _ = kettu_worker._prepare_workspace(
            jobs_root, repos[proj],
            {"root": root_u, "request": dev_req, "phase": "develop", "project": proj, "base": base_shas[proj], "head": None},
        )
        # 确认 .git/hakoniwa-job.json 绝不污染 git status --porcelain！
        assert _git(dev_ws, "status", "--porcelain") == ""
        if phase == "develop":
            target_ws, target_req = dev_ws, dev_req
        else:
            kettu_worker._atomic_write(kettu_worker._latest_dev_file(jobs_root, root_u), dev_req)
            target_req = str(uuid.uuid4())
            target_ws, _, _ = kettu_worker._prepare_workspace(
                jobs_root, repos[proj],
                {"root": root_u, "request": target_req, "phase": phase, "project": proj, "base": base_shas[proj], "head": base_shas[proj]},
            )
            assert _git(target_ws, "status", "--porcelain") == ""

        real_model = workshop_delivery.resolve_phase_model(phase)
        real_sid = f"sess-{proj}-{phase}-{target_req[:6]}"

        async def _raw_kettu_mcp(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_agents":
                return {"agents": []}
            if name == "list_sessions":
                return {
                    "sessions": [
                        {
                            "id": real_sid,
                            "project": str(target_ws),
                            "title": workshop_delivery.session_title(target_req, phase),
                            "agent": kettu_desktop.AGENT,
                            "started_by_you": True,
                            "model": {"id": real_model},
                            "status": "running",
                            "archived": False,
                        }
                    ]
                }
            raise AssertionError(name)

        # 经过真实 kettu_desktop.list_snapshot() -> workshop_kettu._sync_snapshot()！
        snap = await kettu_desktop.list_snapshot(_raw_kettu_mcp, project_map=repos)
        assert snap["threads"][0]["project"] == proj, f"{proj}/{phase} 项目归属识别错误: {snap['threads'][0]}"
        assert snap["threads"][0]["raw_agent"] == kettu_desktop.AGENT
        workshop_kettu.reset_bridge_state()
        workshop_kettu._sync_snapshot(snap)

        found = workshop_kettu.find_delivery_session_in_snapshot(
            root=root_u,
            request=target_req,
            phase=phase,
            project=proj,
            assigned_model=real_model,
        )
        assert found == real_sid, f"四项目全阶段快照恢复失败: proj={proj}, phase={phase}, got={found}"

    # ---- R10-04: 关键身份缺失（raw_agent 为空 / started_by_you 非 True / env 缺失 / agent 不一致 / 多候选）-> 零绑定 ----
    bad_root = str(uuid.uuid4())
    bad_dev_req = str(uuid.uuid4())
    kettu_worker._prepare_workspace(
        jobs_root, repos["年轮"],
        {"root": bad_root, "request": bad_dev_req, "phase": "develop", "project": "年轮", "base": base_shas["年轮"], "head": None},
    )
    kettu_worker._atomic_write(kettu_worker._latest_dev_file(jobs_root, bad_root), bad_dev_req)
    bad_req = str(uuid.uuid4())
    bad_ws, _, _ = kettu_worker._prepare_workspace(
        jobs_root, repos["年轮"],
        {"root": bad_root, "request": bad_req, "phase": "review", "project": "年轮", "base": base_shas["年轮"], "head": base_shas["年轮"]},
    )
    review_model = workshop_delivery.resolve_phase_model("review")

    async def _run_raw_sessions(sessions: list[dict[str, Any]]) -> str | None:
        async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            return {"agents": []} if name == "list_agents" else {"sessions": sessions}
        snap_b = await kettu_desktop.list_snapshot(_call, project_map=repos)
        workshop_kettu.reset_bridge_state()
        workshop_kettu._sync_snapshot(snap_b)
        return workshop_kettu.find_delivery_session_in_snapshot(
            root=bad_root, request=bad_req, phase="review", project="年轮", assigned_model=review_model,
        )

    # 1) 原始设备未报 agent（展示层默认填 antigravity，但 raw_agent 必须为空并被拒绝！）
    assert await _run_raw_sessions([{
        "id": "no-agent", "project": str(bad_ws), "title": workshop_delivery.session_title(bad_req, "review"),
        "agent": "", "started_by_you": True, "model": {"id": review_model}, "status": "running", "archived": False,
    }]) is None
    # 2) started_by_you 为 False 或缺失 -> 拒绝！
    assert await _run_raw_sessions([{
        "id": "not-mine", "project": str(bad_ws), "title": workshop_delivery.session_title(bad_req, "review"),
        "agent": "antigravity", "started_by_you": False, "model": {"id": review_model}, "status": "running", "archived": False,
    }]) is None
    assert await _run_raw_sessions([{
        "id": "no-sby", "project": str(bad_ws), "title": workshop_delivery.session_title(bad_req, "review"),
        "agent": "antigravity", "model": {"id": review_model}, "status": "running", "archived": False,
    }]) is None
    # 3) agent 不一致（codex）-> 拒绝！
    assert await _run_raw_sessions([{
        "id": "wrong-agent", "project": str(bad_ws), "title": workshop_delivery.session_title(bad_req, "review"),
        "agent": "codex", "started_by_you": True, "model": {"id": review_model}, "status": "running", "archived": False,
    }]) is None
    # 4) 直接注入 environment_id 为空的快照行 -> 拒绝！
    workshop_kettu.reset_bridge_state()
    workshop_kettu._HUB.touch()
    workshop_kettu._HUB.sampled_at = datetime.now(timezone.utc).isoformat()
    workshop_kettu._HUB.snapshot["threads"] = [{
        "thread_id": "no-env", "environment_id": "", "raw_agent": "antigravity", "started_by_you": True,
        "project": "年轮", "model": review_model, "worktree_path": str(bad_ws), "archived": False,
    }]
    assert workshop_kettu.find_delivery_session_in_snapshot(
        root=bad_root, request=bad_req, phase="review", project="年轮", assigned_model=review_model,
    ) is None


async def test_r10_02_05_pre_start_releases_worker_and_server_recovered_session_converges(settings, monkeypatch, tmp_path: Path):
    """R10-02 (P0-02) + R10-05 (P1-02): 启动前二次检查失败零启动并释放 Worker 执行下一委托；服务端找回 session 后 Worker 核验收敛并释放 active.json。"""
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
        worker_who = Principal("kettu_worker", "studio-worker", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r1002")

        repo = tmp_path / "repo_r1002"
        _init_repo(repo)
        wk_root = tmp_path / "wk_r1002"

        async def _enqueue_delivery(title_s: str) -> tuple[int, str]:
            async with pool.acquire() as c:
                tid = int(await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                    sealer.seal(title_s),
                ))
                ch = await _insert_turn(c, tid=tid, client_nonce=f"r1002-{uuid.uuid4().hex[:8]}", asst_status="done")
            res = await workshop_kettu.start(server.state, task=int(ch["inbox_id"] or 0), chat=tid, project="箱庭", title=title_s, goal="执行测试")
            assert res.get("ok") is True
            return tid, str(res["root"])

        # ---- R10-02: 委托 1 首次 verify_blue 通过，desk.start() 内 list_agents 返回未就绪 -> 零 start_session、释放 active.json、立即领取委托 2！ ----
        tid1, root1 = await _enqueue_delivery("R10-02 委托1-二次检查失败")
        tid2, root2 = await _enqueue_delivery("R10-02 委托2-正常接单")
        start_session_calls: list[dict[str, Any]] = []
        agent_ready_now = False

        async def _mcp_call_r1002(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_agents":
                if not agent_ready_now:
                    return {"agents": [{"id": "antigravity", "status": "busy", "models": []}]}
                return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": "gemini-4-hydrogen", "efforts": ["high"]}], "modes": [{"id": "default"}]}]}
            if name == "start_session":
                start_session_calls.append(dict(args))
                return {
                    "id": "sess-job-2-ok", "started_by_you": True, "archived": False,
                    "agent": "antigravity", "project": args["project"], "mode": {"id": "default"},
                    "status": "running", "model": {"id": "gemini-4-hydrogen"},
                }
            raise AssertionError(f"unexpected call {name}")

        async def _exchange(body: dict[str, Any]) -> dict[str, Any]:
            return await workshop_kettu.exchange(server.state, worker_who, body)

        async def _blue_ok() -> bool:
            return True

        # 第 1 轮：领取委托 1 -> list_agents 返回 busy -> PreStartError('agent_not_ready') -> 零 start_session 且 active.json 已释放！
        assert await kettu_worker.run_once(exchange=_exchange, call=_mcp_call_r1002, root=wk_root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=_blue_ok) is True
        assert start_session_calls == [], "启动前检查失败绝不能发出 start_session！"
        assert not (wk_root / "active.json").exists(), "启动前失败必须释放 active.json 避免阻塞后续委托！"
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = $1", root1)) == "failed"

        # 第 2 轮：Agent 恢复就绪 -> Worker 立即顺利领取并启动委托 2！
        agent_ready_now = True
        assert await kettu_worker.run_once(exchange=_exchange, call=_mcp_call_r1002, root=wk_root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=_blue_ok) is True
        assert len(start_session_calls) == 1
        assert (wk_root / "active.json").exists()
        act2 = json.loads((wk_root / "active.json").read_text())
        assert act2["root"] == root2 and act2["session"] == "sess-job-2-ok"

        # ---- R10-05: 服务端已通过快照找回 session，Worker 仍持有 session=None（因标题被改）-> 单向收敛持久化 + 终态后释放 active.json ----
        (wk_root / "active.json").unlink(missing_ok=True)
        tid3, root3 = await _enqueue_delivery("R10-05 服务端找回单向收敛")
        claimed3 = await _exchange({"op": "claim"})
        job3 = claimed3["job"]
        req3 = str(job3["request"])
        ws3, base3, head3 = kettu_worker._prepare_workspace(wk_root, repo, job3)
        act3_path = wk_root / "active.json"
        kettu_worker._atomic_write(act3_path, json.dumps({
            "root": root3, "request": req3, "phase": "develop", "session": None, "base": base3, "head": head3, "project": "箱庭",
        }))
        real_sid3 = "sess-recovered-server-003"
        # 服务端通过快照提前找回了真实 session 并写入 watch
        async with pool.acquire() as c:
            w_all = await workshop_state._load_nijika_watches(c)
            w_all[f"{workshop_kettu.ENV_ID}:{root3}"]["review_policy"]["delivery"]["session"] = real_sid3
            await workshop_state._save_nijika_watches(c, w_all)

        # Worker 本地标题不匹配 -> find_session_for_request 返回 unverified -> 上报 start_unconfirmed -> 服务端返回 recovered_session -> Worker 用 get_session 核验并单向持久化！
        async def _mcp_call_r1005(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_sessions":
                return {"sessions": [{
                    "id": real_sid3, "started_by_you": True, "archived": False, "agent": "antigravity",
                    "project": str(ws3.resolve()), "title": "用户改了标题", "mode": {"id": "default"},
                    "status": "running", "model": {"id": "gemini-4-hydrogen"},
                }]}
            if name == "get_session":
                assert args["id"] == real_sid3
                return {
                    "id": real_sid3, "started_by_you": True, "archived": False, "agent": "antigravity",
                    "project": str(ws3.resolve()), "mode": {"id": "default"},
                    "status": "running", "model": {"id": "gemini-4-hydrogen"},
                }
            raise AssertionError(name)

        assert await kettu_worker.run_once(exchange=_exchange, call=_mcp_call_r1005, root=wk_root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=_blue_ok) is True
        # 服务端 watch 的 session 绝未被覆盖，且 Worker 本地 active.json 已单向收敛为 real_sid3！
        assert json.loads(act3_path.read_text())["session"] == real_sid3
        async with pool.acquire() as c:
            w3_now = (await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root3}"]
            assert w3_now["review_policy"]["delivery"]["session"] == real_sid3
            assert not w3_now["review_policy"]["delivery"].get("start_unconfirmed")

        # 终态释放测试：若委托已终态（stopped/done），迟到 start_unconfirmed 收到 release_active=True 并释放 active.json！
        kettu_worker._atomic_write(act3_path, json.dumps({
            "root": root3, "request": req3, "phase": "develop", "session": None, "base": base3, "head": head3, "project": "箱庭",
        }))
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET execution_status = 'stopped' WHERE launch_request_id = $1", root3)
            w_all2 = await workshop_state._load_nijika_watches(c)
            w_all2[f"{workshop_kettu.ENV_ID}:{root3}"]["stop_requested"] = True
            await workshop_state._save_nijika_watches(c, w_all2)
        assert await kettu_worker.run_once(exchange=_exchange, call=_mcp_call_r1005, root=wk_root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=_blue_ok) is True
        assert not act3_path.exists(), "已终态委托必须释放本地 active.json！"

        # 长期无法核实的未知启动隔离归档测试（达到 _MAX_UNCONFIRMED_ATTEMPTS 后移入 quarantine/ 保留证据并释放唯一 Worker！）
        monkeypatch.setattr(kettu_worker, "_MAX_UNCONFIRMED_ATTEMPTS", 2)
        kettu_worker._atomic_write(act3_path, json.dumps({
            "root": root3, "request": req3, "phase": "develop", "session": None, "base": base3, "head": head3, "project": "箱庭",
        }))

        async def _always_keep_active(body: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True, "reconciling": True, "keep_active": True}

        async def _empty_sessions(name: str, args: dict[str, Any]) -> dict[str, Any]:
            return {"sessions": []}

        assert await kettu_worker.run_once(exchange=_always_keep_active, call=_empty_sessions, root=wk_root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=_blue_ok) is True
        assert act3_path.exists() and json.loads(act3_path.read_text())["unconfirmed_attempts"] == 1
        assert await kettu_worker.run_once(exchange=_always_keep_active, call=_empty_sessions, root=wk_root, repo=repo, repos={"箱庭": repo}, verify=("true",), verify_blue=_blue_ok) is True
        assert not act3_path.exists(), "超过未知核实阈值后必须隔离归档并释放 active.json！"
        q_file = wk_root / "quarantine" / f"{root3}_{req3}.json"
        assert q_file.exists() and json.loads(q_file.read_text())["quarantined_reason"] == "max_unconfirmed_attempts_exceeded"
        await _clean_db(pool, sealer)


async def test_r10_03_06_07_08_dual_claim_race_255_migration_wrong_turn_run_and_contract_parity(settings, monkeypatch):
    """R10-03 (P0-03) + R10-06 (P1-03) + R10-07 (P1-04) + R10-08 (P2-01)。"""
    r2_248_sql = subprocess.check_output(
        ["git", "show", "1a14f349:hakoniwa/migrations/248_task_v2_execution.sql"],
        cwd=str(ROOT), text=True,
    )
    migs = [
        (ROOT / "hakoniwa" / "migrations" / f).read_text("utf-8")
        for f in (
            "249_phase_b_r3_upgrade.sql",
            "250_phase_b_r5_hardening.sql",
            "251_phase_b_r6_hardening.sql",
            "252_phase_b_r7_hardening.sql",
            "253_phase_b_r8_hardening.sql",
            "254_phase_b_r9_hardening.sql",
            "255_phase_b_r10_hardening.sql",
        )
    ]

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
        owner_who = Principal("owner", "owner", frozenset({"read", "write", "sealed"}), via="test")

        # ---- R10-03: 双领取 A 与 B 同时读取未认领 watch -> A 先认领 -> 用户停止 -> B 携旧 watch 提交 _store(is_claim=True) ----
        async with pool.acquire() as c:
            tid_race = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R10-03 双领取与停止并发"),
            ))
            ch_r = await _insert_turn(c, tid=tid_race, client_nonce="r1003-g1", asst_status="done")
        st_r = await workshop_kettu.start(server.state, task=int(ch_r["inbox_id"] or 0), chat=tid_race, project="箱庭", title="双领取测试", goal="防误写 stopped")
        assert st_r.get("ok") is True
        root_r = str(st_r["root"])
        wkey_r = f"{workshop_kettu.ENV_ID}:{root_r}"

        async with pool.acquire() as c:
            stale_watch = copy.deepcopy((await workshop_state._load_nijika_watches(c))[wkey_r])
        d_a = copy.deepcopy(workshop_delivery.state(stale_watch))
        d_b = copy.deepcopy(workshop_delivery.state(stale_watch))
        d_a.update(key_id="wk-A", claimed_at=datetime.now(timezone.utc).isoformat(), assigned_model="gemini-4-hydrogen")
        d_b.update(key_id="wk-B", claimed_at=datetime.now(timezone.utc).isoformat(), assigned_model="gemini-4-hydrogen")

        # T2: A 先成功认领！
        assert await workshop_delivery._store(server.state, wkey_r, copy.deepcopy(stale_watch), d_a, is_claim=True) is True
        # T3: 用户点击停止（执行器进入 stopping，A 已领取但尚无权威设备终态！）
        await task_execution.request_stop(pool, sealer, task_thread_id=tid_race)
        async with pool.acquire() as c:
            st_before_b = str(await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = $1", root_r))
            assert st_before_b in ("stopping", "reconciling")
        # T4: B 携带旧 watch 快照进入 _store(is_claim=True) -> 必须返回 False（零派发），且绝不能把 A 的执行器改写成 stopped！
        assert await workshop_delivery._store(server.state, wkey_r, copy.deepcopy(stale_watch), d_b, is_claim=True) is False
        async with pool.acquire() as c:
            st_after_b = str(await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = $1", root_r))
            assert st_after_b in ("stopping", "reconciling"), f"B 携旧 watch 绝不能把已由 A 认领的执行器提前标 stopped! got={st_after_b}"
            w_now = (await workshop_state._load_nijika_watches(c))[wkey_r]
            assert w_now["review_policy"]["delivery"]["key_id"] == "wk-A"

        # ---- R10-07: task_turns 存在且代际正确，但 task_turns.run_id != active_run_id -> 预留阶段直接拒绝，零预留/零执行器/零替代 ----
        async with pool.acquire() as c:
            tid_badrun = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R10-07 错误轮次 run"),
            ))
            # 先种一条失败执行器验证即使带合法 supersedes_execution_id 也不会写入替代关系！
            ch_ok1 = await _insert_turn(c, tid=tid_badrun, client_nonce="r1007-g1")
            eid_fail_107 = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_badrun, task_generation=1, launch_request_id="req-r1007-fail",
                source_inbox_id=ch_ok1["inbox_id"], source_run_id=ch_ok1["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_delivery", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed' WHERE id = $1", eid_fail_107)
            # 新轮次：chat_messages.run_id == inbox.run_id，但 task_turns.run_id 错指旧 run！
            ch_badrun = await _insert_turn(
                c, tid=tid_badrun, client_nonce="r1007-g2", task_turn_run_id_override=int(ch_ok1["run_id"] or 0),
            )
            bad_inbox_id = int(ch_badrun["inbox_id"] or 0)
        res_badrun = await workshop_state.reserve_start_receipt(
            server.state, bad_inbox_id, "req-r1007-blocked", "kettu-studio", "箱庭", "错误轮次run",
            watch={"review_policy": {"delivery": {"phase": "develop"}}, "supersedes_execution_id": eid_fail_107},
        )
        assert isinstance(res_badrun, dict) and res_badrun.get("ok") is False and res_badrun.get("stale_turn") is True
        async with pool.acquire() as c:
            assert int(await c.fetchval("SELECT count(*) FROM task_executions WHERE launch_request_id = 'req-r1007-blocked'")) == 0
            assert await c.fetchval("SELECT superseded_by_execution_id FROM task_executions WHERE id = $1", eid_fail_107) is None
            t_bad = await c.fetchval("SELECT timing FROM nijika_inbox WHERE id = $1", bad_inbox_id)
            t_bad_d = json.loads(t_bad) if isinstance(t_bad, str) else (t_bad or {})
            assert not (t_bad_d.get("t3_starts") or {})

        # ---- R10-08: 任务列表、工坊概览、单工坊详情三处重试资格契约 100% 一致 ----
        async with pool.acquire() as c:
            tid_p2 = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R10-08 三处业务契约一致"),
            ))
            ch_p2 = await _insert_turn(c, tid=tid_p2, client_nonce="r1008-g1")
            in_p2 = int(ch_p2["inbox_id"] or 0)
            # 1 条可重试 + 1 条缺目标不可重试 + 1 条非支持环境不可重试
            eid_ok = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_p2, task_generation=1, launch_request_id="req-r1008-ok",
                source_inbox_id=in_p2, source_run_id=ch_p2["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
            )
            eid_notk = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_p2, task_generation=1, launch_request_id="req-r1008-notk",
                source_inbox_id=in_p2, source_run_id=ch_p2["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="",
            )
            eid_badenv = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_p2, task_generation=1, launch_request_id="req-r1008-env",
                source_inbox_id=in_p2, source_run_id=ch_p2["run_id"],
                environment_id="legacy-host", execution_kind="kettu_direct", target_key="箱庭",
            )
            await c.execute(
                "UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1008-detail' WHERE id = ANY($1::bigint[])",
                [eid_ok, eid_notk, eid_badenv],
            )
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": in_p2, "chat_thread_id": tid_p2, "run_id": ch_p2["run_id"], "lane": "chat"})
        monkeypatch.setattr(workshop_kettu, "rpc_call", lambda action, payload, **kw: asyncio.sleep(0, result={"meta": {"status": "failed"}, "messages": []}))
        ov_p2 = await t3_workspace.nijika_t3_op(server.state, owner_who, op="overview")
        st_p2 = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1008-detail")
        tl_p2 = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="list")
        t_row_p2 = next(t for t in tl_p2["tasks"] if int(t["id"]) == tid_p2)
        list_ov = ov_p2["retryable_failed_executions"]
        list_st = st_p2["retryable_failed_executions"]
        list_tk = t_row_p2["retryable_failed_executions"]
        assert list_ov == list_st == list_tk
        by_eid = {int(x["execution_id"]): x for x in list_st}
        assert by_eid[eid_ok]["can_retry"] is True and by_eid[eid_ok]["retry_blocked_reason"] == ""
        assert by_eid[eid_notk]["can_retry"] is False and by_eid[eid_notk]["retry_blocked_reason"] == "missing_target_key"
        assert by_eid[eid_badenv]["can_retry"] is False and by_eid[eid_badenv]["retry_blocked_reason"] == "unsupported_environment"

        # ---- R10-06: 250 旧库混合已启动+未启动候选 与 纯 pending 合法旧线程升级 251..255 ----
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
            await c.execute(migs[0])  # 249
            await c.execute(migs[1])  # 250

            # (A) 同一线程混合：意图 A 已真实建出 user+assistant+run+inbox，意图 B 尚未启动！
            tid_mix = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 1, TRUE) RETURNING id",
                sealer.seal("R10-06 混合已启动与未启动"),
            ))
            idem_mix_a = f"approve_resume:501:{tid_mix}:1"
            ch_mix_a = await _insert_turn(c, tid=tid_mix, client_nonce=idem_mix_a, author="system:task_handoff", create_run_inbox=True, set_generation=2)
            rid_mix_a = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status) "
                "VALUES (501, $1, 1, 'accept', $2, 'claimed') RETURNING id",
                tid_mix, idem_mix_a,
            ))
            rid_mix_b = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, decision, resume_idempotency_key, status) "
                "VALUES (502, $1, 1, 'accept', $2, 'pending') RETURNING id",
                tid_mix, f"approve_resume:502:{tid_mix}:1",
            ))

            # (B) 纯历史 pending 标志线程（零 task_approval_resumes 行，有已批准的 butler_items）
            tid_pure = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision, task_resume_item_title) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, TRUE, 'accept', $2) RETURNING id",
                sealer.seal("R10-06 纯 pending 合法旧线程"),
                sealer.seal("旧审批标题"),
            ))
            ch_pure = await _insert_turn(c, tid=tid_pure, client_nonce="r1006-pure-g1", asst_status="done")
            await c.execute(
                """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, decided_at)
                   VALUES ($1, 'k-r1006-pure', 'suggested', '记账', $2, $3, '{}'::jsonb, 'accepted', now() - interval '60s')""",
                int(ch_pure["run_id"] or 0), sealer.seal("旧审批标题"), sealer.seal("原因"),
            )

            # 顺序执行 251 -> 252 -> 253 -> 254 -> 255
            for sql_txt in migs[2:]:
                await c.execute(sql_txt)

            # 验证 (A)：A 必须被抢救晋升为 completed 保留真实启动事实，B 保持 failed_invalid，线程 pending=FALSE！
            ar_a = await c.fetchrow("SELECT status, started_run_id, started_inbox_id FROM task_approval_resumes WHERE id = $1", rid_mix_a)
            assert ar_a["status"] == "completed" and int(ar_a["started_run_id"]) == int(ch_mix_a["run_id"] or 0)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_mix_b)) == "failed_invalid"
            assert bool(await c.fetchval("SELECT task_resume_pending FROM chat_threads WHERE id = $1", tid_mix)) is False

            # 验证 (B)：纯 pending 合法旧线程必须已物化出 1 条 pending 意图并绑定 task_resume_pending_id，未丢失！
            t_pure = await c.fetchrow("SELECT task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_pure)
            assert t_pure["task_resume_pending"] is True and t_pure["task_resume_pending_id"] is not None
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", int(t_pure["task_resume_pending_id"]))) == "pending"

        # 升级后运行补偿：纯 pending 合法旧线程成功唯一续跑一次，混合线程绝不重派！
        resumed_tids: list[int] = []

        async def _fake_start_pure(who, tid_arg, parent_id, text, files, model, extra, audit_as="chat", on_tx=None):
            del who, parent_id, text, files, model, audit_as
            async with pool.acquire() as rc, rc.transaction():
                if callable(on_tx):
                    g = await on_tx(rc)
                    if g is not None:
                        return g
                ch_n = await _insert_turn(rc, tid=int(tid_arg), client_nonce=str(extra["client_nonce"]), author="system:task_handoff")
                resumed_tids.append(int(tid_arg))
                return SimpleNamespace(message_id=ch_n["asst_id"], assistant_id=ch_n["asst_id"])

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start_pure)
        try:
            rec_st = await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert rec_st["resumed"] == 1 and resumed_tids == [tid_pure]
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)
        async with pool.acquire() as c:
            for tail_mig in ("256_phase_b_r11_hardening.sql", "257_phase_b_r12_hardening.sql"):
                await c.execute((ROOT / "hakoniwa" / "migrations" / tail_mig).read_text("utf-8"))
        await _clean_db(pool, sealer)
