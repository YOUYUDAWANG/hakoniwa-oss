"""Phase B R11 生产级红队全门禁集成测试（R11-01 .. R11-08）。

严格覆盖 R10 独立复审指出的全部 2 项 P0、4 项 P1、1 项 P2 与 8 条生产链验收门禁：
- R11-01 (P0-01): 迟到回执（超 1 小时 / 巡检 blocked / watch 已被清理）在 failed/agent_not_ready、completed/session、start_unconfirmed 下均审计留痕不推进阶段并返回 release_active=True，Worker 释放 active.json 并成功认领执行第 2 条委托；重复服务端明确拒收达阈值原子隔离，而网络异常绝不删 active.json；
- R11-02 (P0-02): 250 旧库线程（waiting_user + task_resume_pending=FALSE + 残留 task_resume_decision='accept'）关联 rejected 审批卡（及合法对照线程、含 open 兄弟卡线程），依次执行 251..256 升级 -> 冲突线程零 accept 意图存活、零错误续跑；同时验证运行期 is_approval_item_decision_compatible() 阻断冲突续跑；
- R11-03 (P1-01): 原始设备快照 environment_id=""、错误 environment_id、缺 raw_agent、缺 started_by_you 经真实 workshop_kettu._sync_snapshot() 落缓存 -> find_delivery_session_in_snapshot() 全部返回 None（零错误绑定、零错误中断），而真实 list_snapshot() 正例可唯一找回；
- R11-04 (P1-02): 仅 gemini-4-hydrogen 可用（gemini-4-neon 下线）时，真实 kettu_pickup.ready() + kettu_worker.run_once(available_models=...) + workshop_kettu.exchange(peek/claim) -> develop 委托照常通过就绪检查并成功认领启动，review 委托保持未领；
- R11-05 (P1-02): list_agents 返回多种畸形载荷（agents/models/efforts/modes 非列表）-> 真实 kettu_desktop.start() 抛出 PreStartError 且零次调用 start_session，kettu_worker.run_once() 回报 pre_start_check_failed 并立即释放 active.json；
- R11-06 (P1-03): 超出 _MAX_UNCONFIRMED_ATTEMPTS 单步原子 os.replace 迁入 quarantine/（无双文件窗口）后，原会话迟到出现并完成 -> _reconcile_quarantine_once() 沿原会话收集回复与 Git 差异回报 completed 并删除隔离文件、零重复 desk.start()；长期不出现则有界标记 manual_verification_required=True；
- R11-07 (P1-04): 服务端返回 recovered_session 后 Worker 调用 get_session 返回 status='starting', model=None -> Worker 绝不写入 active['session'] 或清空未确认计数，仅记 candidate_session；待下一轮 model 匹配后再严格核验绑定；同时验证 find_session_for_request() 同样拦截 starting+model=None；
- R11-08 (P2-01): rpc_call('detail') 失败（设备离线，含携带与不携带 turn_meta.task_id）时 status 仍返回一致 retryable_failed_executions；且多任务混杂 >20 条失败执行器 + 已替代行 + 未知 execution_kind 下，list / overview / status 三处契约与 20 条每任务上限 100% 一致。
"""
from __future__ import annotations

import asyncio
import importlib.util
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


def _load_kettu_pickup_module():
    spec = importlib.util.spec_from_file_location(
        "kettu_pickup_under_test",
        ROOT / "deploy" / "mac" / "kettu_pickup.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
        await conn.execute(
            "UPDATE chat_threads SET task_generation = $2, task_active_message_id = $3 WHERE id = $1",
            tid, set_generation, a_id,
        )
        new_gen = set_generation
    has_tt = await conn.fetchval("SELECT to_regclass('public.task_turns') IS NOT NULL")
    if has_tt:
        await conn.execute(
            "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) "
            "VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
            tid, new_gen, a_id, r_id,
        )
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id, "generation": new_gen}


def _agent_ready_payload(models: list[str] | None = None) -> dict[str, Any]:
    mods = models if models is not None else list(kettu_desktop.PHASE_MODELS.values())
    return {
        "agents": [
            {
                "id": "antigravity",
                "status": "ready",
                "models": [{"id": m, "efforts": ["low", "high"]} for m in mods],
                "modes": ["full-access"],
            }
        ]
    }


async def test_r11_03_05_06_07_snapshot_identity_prestart_quarantine_and_strict_recovery(tmp_path: Path):
    """R11-03 (P1-01) + R11-05 (P1-02) + R11-06 (P1-03) + R11-07 (P1-04):
    纯本地/协议边界全真验证（不依赖数据库）。
    """
    # ==================== R11-03: _sync_snapshot 严守 raw_environment_id / raw_agent / started_by_you ====================
    workshop_kettu.reset_bridge_state()
    repo_root = tmp_path / "repo-r1103"
    _init_repo(repo_root)
    wk_root = tmp_path / "wk-r1103"
    root_u = str(uuid.uuid4())
    req_u = str(uuid.uuid4())
    exp_model = kettu_desktop.PHASE_MODELS["develop"]
    ws_path, _b, _h = kettu_worker._prepare_workspace(
        wk_root, repo_root, {"root": root_u, "request": req_u, "phase": "develop", "project": "箱庭"}
    )
    title_u = workshop_delivery.session_title(req_u, "develop")
    now_ts = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()

    # 1) 原始空 environment_id / 错误 environment_id / 缺 raw_agent / 缺 started_by_you / started_by_you=False -> 全部 None！
    bad_rows = [
        {
            "thread_id": "bad-empty-env", "environment_id": "", "agent": "antigravity",
            "raw_agent": "antigravity", "started_by_you": True, "model": exp_model,
            "project": "箱庭", "title": title_u, "status": "running", "archived": False,
            "worktree_path": str(ws_path),
        },
        {
            "thread_id": "bad-wrong-env", "environment_id": "other-host", "agent": "antigravity",
            "raw_agent": "antigravity", "started_by_you": True, "model": exp_model,
            "project": "箱庭", "title": title_u, "status": "running", "archived": False,
            "worktree_path": str(ws_path),
        },
        {
            "thread_id": "bad-no-raw-agent", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity",
            "started_by_you": True, "model": exp_model,
            "project": "箱庭", "title": title_u, "status": "running", "archived": False,
            "worktree_path": str(ws_path),
        },
        {
            "thread_id": "bad-no-owner", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity",
            "raw_agent": "antigravity", "model": exp_model,
            "project": "箱庭", "title": title_u, "status": "running", "archived": False,
            "worktree_path": str(ws_path),
        },
        {
            "thread_id": "bad-false-owner", "environment_id": workshop_kettu.ENV_ID, "agent": "antigravity",
            "raw_agent": "antigravity", "started_by_you": False, "model": exp_model,
            "project": "箱庭", "title": title_u, "status": "running", "archived": False,
            "worktree_path": str(ws_path),
        },
    ]
    for row in bad_rows:
        workshop_kettu._sync_snapshot({"sampled_at": now_ts, "threads": [row]})
        found = workshop_kettu.find_delivery_session_in_snapshot(
            root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model,
        )
        assert found is None, f"畸形/伪造身份快照绝不允许匹配: row={row['thread_id']} got={found}"

    # 2) 正例：经真实 kettu_desktop.list_snapshot() -> _sync_snapshot() -> 精确找回！
    async def _raw_kettu_list_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "list_agents":
            return {"agents": []}
        assert name == "list_sessions"
        return {
            "sessions": [
                {
                    "id": "sess-r1103-real",
                    "agent": "antigravity",
                    "started_by_you": True,
                    "model": exp_model,
                    "project": str(ws_path),
                    "title": title_u,
                    "status": "running",
                    "archived": False,
                }
            ]
        }

    real_snap = await kettu_desktop.list_snapshot(_raw_kettu_list_call, project_map={"箱庭": repo_root})
    workshop_kettu._sync_snapshot(real_snap)
    assert workshop_kettu.find_delivery_session_in_snapshot(
        root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model,
    ) == "sess-r1103-real"

    # ==================== R11-05: 畸形 list_agents 载荷 -> 全部 PreStartError 且零次 start_session ====================
    malformed_payloads: list[Any] = [
        {"agents": "not-a-list"},
        {"agents": [{"id": "antigravity", "status": "ready", "models": "bad-str"}]},
        {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": exp_model, "efforts": 123}], "modes": 456}]},
        {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": exp_model, "efforts": ["high"]}], "modes": "not-a-list"}]},
        "not-even-a-dict",
    ]
    for idx, bad_payload in enumerate(malformed_payloads):
        start_calls = 0

        async def _malformed_call(name: str, args: dict[str, Any], _p=bad_payload) -> Any:
            nonlocal start_calls
            if name == "list_agents":
                return _p
            if name == "start_session":
                start_calls += 1
            return {}

        with pytest.raises(kettu_desktop.PreStartError) as exc_info:
            await kettu_desktop.start(_malformed_call, workspace=ws_path, request=req_u, phase="develop", prompt="test")
        assert start_calls == 0, f"payload[{idx}] 绝不允许发出 start_session!"
        assert exc_info.value.code in ("pre_start_check_failed", "agent_not_ready", "model_not_ready")

    # 经真实 kettu_worker.run_once() 验证畸形 list_agents 立即回报 pre_start_check_failed 并释放 active.json
    wk_r1105 = tmp_path / "wk-r1105"
    root_05 = str(uuid.uuid4())
    req_05 = str(uuid.uuid4())
    reports_05: list[dict[str, Any]] = []
    start_calls_05 = 0

    async def _ex_05(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {
                "ok": True,
                "job": {"root": root_05, "request": req_05, "phase": "develop", "project": "箱庭", "model": exp_model, "prompt": "do"},
            }
        if body.get("op") == "report":
            reports_05.append(body)
            return {"ok": True}
        return {"ok": False}

    async def _call_05(name: str, args: dict[str, Any]) -> Any:
        nonlocal start_calls_05
        if name == "list_agents":
            return {"agents": [{"id": "antigravity", "status": "ready", "models": "corrupted"}]}
        if name == "start_session":
            start_calls_05 += 1
        return {}

    await kettu_worker.run_once(
        exchange=_ex_05, call=_call_05, root=wk_r1105, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True),
        repos={"箱庭": repo_root},
    )
    assert start_calls_05 == 0
    assert not (wk_r1105 / "active.json").exists(), "启动前畸形失败必须立即释放 active.json"
    assert reports_05 and reports_05[-1]["status"] == "failed"
    assert reports_05[-1]["detail"]["hint"] == "pre_start_check_failed"

    # ==================== R11-07: recovered_session 处于 starting+model=None 严禁绑定，model 就绪后严格核验绑定 ====================
    wk_r1107 = tmp_path / "wk-r1107"
    root_07 = str(uuid.uuid4())
    req_07 = str(uuid.uuid4())
    ws_07, base_07, head_07 = kettu_worker._prepare_workspace(
        wk_r1107, repo_root, {"root": root_07, "request": req_07, "phase": "develop", "project": "箱庭"}
    )
    act_p_07 = wk_r1107 / "active.json"
    act_p_07.write_text(
        json.dumps({"root": root_07, "request": req_07, "phase": "develop", "session": None, "base": base_07, "head": head_07, "project": "箱庭"}),
        encoding="utf-8",
    )
    sid_07 = "sess-r1107-rec"
    # 1) 测试 find_session_for_request() 同样拦截 status='starting', model=None！
    async def _call_find_starting(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "sessions": [{
                "id": sid_07, "agent": "antigravity", "started_by_you": True,
                "project": str(ws_07), "title": workshop_delivery.session_title(req_07, "develop"),
                "status": "starting", "model": None, "archived": False,
            }]
        }

    res_find_07 = await kettu_desktop.find_session_for_request(_call_find_starting, workspace=ws_07, request=req_07, phase="develop")
    assert res_find_07["status"] == "unverified" and res_find_07["found"] is False

    # 2) Tick 1: 服务端返回 recovered_session=sid_07，get_session 返回 status='starting', model=None -> 绝不绑定 session！
    session_state_07 = {"status": "starting", "model": None}

    async def _call_07(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "list_sessions":
            return {"sessions": []}
        if name == "get_session":
            return {
                "id": sid_07, "agent": "antigravity", "started_by_you": True,
                "project": str(ws_07), "title": workshop_delivery.session_title(req_07, "develop"),
                "status": session_state_07["status"], "model": session_state_07["model"], "archived": False,
                "last_reply": "",
            }
        return {}

    async def _ex_07(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "report" and (body.get("detail") or {}).get("hint") == "start_unconfirmed":
            return {"ok": True, "reconciling": True, "keep_active": True, "recovered_session": sid_07}
        return {"ok": True}

    await kettu_worker.run_once(
        exchange=_ex_07, call=_call_07, root=wk_r1107, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    a1_07 = json.loads(act_p_07.read_text("utf-8"))
    assert a1_07["session"] is None, f"starting+model=None 绝不允许绑定 active['session']: {a1_07}"
    assert a1_07.get("candidate_session") == sid_07
    assert int(a1_07.get("unconfirmed_attempts") or 0) == 1

    # 3) Tick 2: model 填充且匹配 -> 严格核验通过 -> 单向绑定 active['session']=sid_07 并清空 candidate_session/unconfirmed_attempts！
    session_state_07["status"] = "running"
    session_state_07["model"] = exp_model
    await kettu_worker.run_once(
        exchange=_ex_07, call=_call_07, root=wk_r1107, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    a2_07 = json.loads(act_p_07.read_text("utf-8"))
    assert a2_07["session"] == sid_07
    assert "candidate_session" not in a2_07
    assert "unconfirmed_attempts" not in a2_07

    # ==================== R11-06: 原子隔离单步 rename + 隔离队列迟到会话完成全交付（零重复 desk.start） ====================
    wk_r1106 = tmp_path / "wk-r1106"
    root_06 = str(uuid.uuid4())
    req_06 = str(uuid.uuid4())
    ws_06, base_06, _head_06 = kettu_worker._prepare_workspace(
        wk_r1106, repo_root, {"root": root_06, "request": req_06, "phase": "develop", "project": "箱庭"}
    )
    # 先在工作树提交一个真实改动供迟到会话完成后收集 diff！
    (ws_06 / "r1106.txt").write_text("quarantine late delivery\n", encoding="utf-8")
    _git(ws_06, "add", "r1106.txt")
    _git(ws_06, "commit", "-m", "late work")
    new_head_06 = _git(ws_06, "rev-parse", "HEAD")

    act_p_06 = wk_r1106 / "active.json"
    act_p_06.write_text(
        json.dumps({"root": root_06, "request": req_06, "phase": "develop", "session": None, "base": base_06, "head": None, "project": "箱庭"}),
        encoding="utf-8",
    )
    late_appeared_06 = False
    start_calls_06 = 0
    completed_reports_06: list[dict[str, Any]] = []
    sid_06 = "sess-r1106-late"

    async def _call_06(name: str, args: dict[str, Any]) -> dict[str, Any]:
        nonlocal start_calls_06
        if name == "start_session":
            start_calls_06 += 1
            raise AssertionError("隔离对账绝不允许重新调用 start_session!")
        if name == "list_sessions":
            if not late_appeared_06:
                return {"sessions": []}
            return {
                "sessions": [{
                    "id": sid_06, "agent": "antigravity", "started_by_you": True,
                    "project": str(ws_06), "title": workshop_delivery.session_title(req_06, "develop"),
                    "status": "ready", "model": exp_model, "archived": False,
                }]
            }
        if name == "get_session":
            return {
                "id": sid_06, "agent": "antigravity", "started_by_you": True,
                "project": str(ws_06), "title": workshop_delivery.session_title(req_06, "develop"),
                "status": "ready", "model": exp_model, "archived": False,
                "last_reply": json.dumps({"summary": "late done", "base": base_06, "head": new_head_06}),
            }
        if name == "get_history":
            return {"turns": []}
        return {}

    async def _ex_06(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {"ok": True, "job": None}
        if body.get("op") == "report":
            if body.get("status") == "completed":
                completed_reports_06.append(body)
                return {"ok": True}
            return {"ok": True, "reconciling": True, "keep_active": True}
        return {"ok": True}

    # 驱动 _MAX_UNCONFIRMED_ATTEMPTS 次 -> 原子迁移到 quarantine/，无双文件并存！
    for _ in range(kettu_worker._MAX_UNCONFIRMED_ATTEMPTS):
        await kettu_worker.run_once(
            exchange=_ex_06, call=_call_06, root=wk_r1106, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    q_path_06 = wk_r1106 / "quarantine" / f"{root_06}_{req_06}.json"
    assert not act_p_06.exists() and q_path_06.exists(), "达到未确认阈值后必须原子迁移至 quarantine 且清除 active.json"

    # 原会话迟到出现并已完成 -> 下一次 run_once 触发 _reconcile_quarantine_once() 自动收尾上报 completed 并删除 q_path！
    late_appeared_06 = True
    await kettu_worker.run_once(
        exchange=_ex_06, call=_call_06, root=wk_r1106, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    assert start_calls_06 == 0
    assert not q_path_06.exists(), "隔离记录成功补齐交付后必须清理隔离文件"
    assert len(completed_reports_06) == 1
    assert completed_reports_06[0]["session"] == sid_06
    assert "r1106.txt" in completed_reports_06[0]["detail"]["git"]["files_changed"]

    # 同时验证有界隔离重试上限：永不出现的隔离记录最终标记 manual_verification_required=True 不无限空转
    root_06b = str(uuid.uuid4())
    req_06b = str(uuid.uuid4())
    kettu_worker._prepare_workspace(
        wk_r1106, repo_root, {"root": root_06b, "request": req_06b, "phase": "develop", "project": "箱庭"}
    )
    q_path_06b = wk_r1106 / "quarantine" / f"{root_06b}_{req_06b}.json"
    q_path_06b.write_text(
        json.dumps({"root": root_06b, "request": req_06b, "phase": "develop", "session": None, "base": base_06, "head": None, "project": "箱庭"}),
        encoding="utf-8",
    )
    late_appeared_06 = False
    for _ in range(kettu_worker._MAX_QUARANTINE_RECONCILE_ATTEMPTS):
        await kettu_worker.run_once(
            exchange=_ex_06, call=_call_06, root=wk_r1106, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    q_done_06b = json.loads(q_path_06b.read_text("utf-8"))
    assert q_done_06b.get("manual_verification_required") is True
    assert int(q_done_06b.get("q_reconcile_attempts") or 0) == kettu_worker._MAX_QUARANTINE_RECONCILE_ATTEMPTS


async def test_r11_01_04_late_receipt_release_reject_quarantine_and_phase_model_filtering(
    settings, monkeypatch, tmp_path: Path
):
    """R11-01 (P0-01) + R11-04 (P1-02):
    - 迟到回执（超 1h / blocked / watch 已清理）审计留痕不推进阶段并返回 release_active=True，Worker 释放后立即可领第 2 条；
    - 服务端明确拒收达阈值原子隔离，网络异常绝不删 active.json；
    - 仅 Hydrogen 可用（Neon 下线）时，真实 kettu_pickup.ready + worker.run_once + exchange(peek/claim) 照常认领 develop 委托。
    """
    kettu_pickup = _load_kettu_pickup_module()
    repo_root = tmp_path / "repo-r1101"
    _init_repo(repo_root)
    wk_root = tmp_path / "wk-r1101"

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        monkeypatch.setattr(workshop_kettu, "_require_key", lambda st, who: None)

        worker_who = Principal("kettu_worker", "worker", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r1101")
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
        exp_dev = kettu_desktop.PHASE_MODELS["develop"]
        exp_rev = kettu_desktop.PHASE_MODELS["review"]

        async def _seed_delivery(title: str, *, phase: str = "develop") -> tuple[int, str, str, int]:
            async with pool.acquire() as c:
                tid = int(
                    await c.fetchval(
                        "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                        "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                        sealer.seal(title),
                    )
                )
                ch = await _insert_turn(c, tid=tid, client_nonce=f"r1101-{uuid.uuid4().hex[:8]}", asst_status="done")
                inbox_id = int(ch["inbox_id"] or 0)
            st_res = await workshop_kettu.start(
                server.state, task=inbox_id, chat=tid, project="箱庭", title=title, goal=f"task {title}",
            )
            assert st_res.get("ok") is True, st_res
            root_id = str(st_res["root"])
            req_id = str(st_res["request"])
            async with pool.acquire() as c:
                eid = int(await c.fetchval("SELECT id FROM task_executions WHERE launch_request_id = $1", root_id))
                if phase != "develop":
                    watches = await workshop_state._load_nijika_watches(c)
                    d_cur = watches[f"{workshop_kettu.ENV_ID}:{root_id}"]["review_policy"]["delivery"]
                    d_cur["phase"] = phase
                    d_cur["model"] = kettu_desktop.PHASE_MODELS[phase]
                    await workshop_state._save_nijika_watches(c, watches)
            return tid, root_id, req_id, eid

        # ---- R11-01(a): 第 1 条委托认领后超 1 小时过期，同时排队第 2 条正常委托 ----
        _tid1, root1, _req1, _eid1 = await _seed_delivery("R11-01 过期委托1", phase="develop")
        claimed1 = await workshop_kettu.exchange(server.state, worker_who, {"op": "claim"})
        assert claimed1.get("ok") is True and claimed1["job"]["root"] == root1
        req1 = str(claimed1["job"]["request"])
        ws1, base1, head1 = kettu_worker._prepare_workspace(wk_root, repo_root, claimed1["job"])
        # 构造过期 2 小时（>= flow.LIMIT）
        async with pool.acquire() as c:
            ws_map = await workshop_state._load_nijika_watches(c)
            w1 = ws_map[f"{workshop_kettu.ENV_ID}:{root1}"]
            w1["review_policy"]["delivery"]["started"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            await workshop_state._save_nijika_watches(c, ws_map)

        # 种下第 2 条待领委托
        _tid2, root2, _req2, _eid2 = await _seed_delivery("R11-01 正常委托2", phase="develop")

        # Worker 本地持久化着第 1 条的迟到回执（failed/agent_not_ready）
        act_p = wk_root / "active.json"
        act_p.write_text(
            json.dumps({
                "root": root1, "request": req1, "phase": "develop", "session": None,
                "base": base1, "head": head1, "project": "箱庭",
                "receipt": {"status": "failed", "detail": {"hint": "agent_not_ready"}},
            }),
            encoding="utf-8",
        )
        started_sessions: list[str] = []

        async def _real_exchange(body: dict[str, Any]) -> dict[str, Any]:
            return await workshop_kettu.exchange(server.state, worker_who, body)

        async def _call_ok(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_agents":
                return _agent_ready_payload()
            if name == "start_session":
                sid = f"sess-r1101-{len(started_sessions) + 1}"
                started_sessions.append(sid)
                return {
                    "id": sid, "agent": "antigravity", "started_by_you": True,
                    "project": args["project"], "model": args["model"],
                    "title": args["title"], "status": "running", "archived": False,
                }
            return {}

        # Tick 1: 上报第 1 条迟到回执 -> 服务端保留审计、不推进阶段、返回 release_active=True -> Worker 立即释放 active.json！
        await kettu_worker.run_once(
            exchange=_real_exchange, call=_call_ok, root=wk_root, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
        assert not act_p.exists(), "迟到回执获服务端 release_active=True 后必须立即释放 active.json！"
        async with pool.acquire() as c:
            w1_after = (await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root1}"]
            d1_after = workshop_delivery.state(w1_after)
            assert d1_after["phase"] == "develop", "迟到回执绝不允许推进阶段！"
            assert d1_after.get("late_receipts") and d1_after["late_receipts"][-1]["reason"] == "expired"

        # 同样验证 blocked 终态收 completed/session 和 watch 被清理后的 pruned terminal 收 start_unconfirmed -> 均返回 release_active=True！
        async with pool.acquire() as c:
            ws_map = await workshop_state._load_nijika_watches(c)
            ws_map[f"{workshop_kettu.ENV_ID}:{root1}"]["review_policy"]["delivery"]["phase"] = "blocked"
            await workshop_state._save_nijika_watches(c, ws_map)
        rep_blocked = await _real_exchange({
            "op": "report", "root": root1, "request": req1, "session": "sess-late-1",
            "status": "completed", "detail": {"messages": [{"text": "{}"}]},
        })
        assert rep_blocked.get("ok") is True and rep_blocked.get("late_receipt") is True and rep_blocked.get("release_active") is True
        async with pool.acquire() as c:
            d1_blk = workshop_delivery.state((await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root1}"])
            assert d1_blk["phase"] == "blocked"
            assert any(r["status"] == "completed" and r["session"] == "sess-late-1" for r in d1_blk.get("late_receipts") or [])
            # 清理 watch 且将 task_executions 标为 stopped -> 验证 pruned-watch 迟到 start_unconfirmed 同样释放！
            ws_map = await workshop_state._load_nijika_watches(c)
            ws_map.pop(f"{workshop_kettu.ENV_ID}:{root1}", None)
            await workshop_state._save_nijika_watches(c, ws_map)
            await c.execute("UPDATE task_executions SET execution_status = 'stopped' WHERE launch_request_id = $1", root1)
        rep_pruned = await _real_exchange({
            "op": "report", "root": root1, "request": req1, "session": "",
            "status": "failed", "detail": {"hint": "start_unconfirmed"},
        })
        assert rep_pruned.get("ok") is True and rep_pruned.get("late_receipt") is True and rep_pruned.get("release_active") is True

        # Tick 2: Worker 已释放槽位 -> 立刻成功认领并启动第 2 条正常委托！
        await kettu_worker.run_once(
            exchange=_real_exchange, call=_call_ok, root=wk_root, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
        assert act_p.exists()
        a2 = json.loads(act_p.read_text("utf-8"))
        assert a2["root"] == root2 and a2["session"] == "sess-r1101-1"

        # ---- R11-01(b): 有界服务端拒收隔离 vs 网络异常不删 active.json ----
        wk_rej = tmp_path / "wk-rej"
        wk_rej.mkdir()
        r_rej, q_rej = str(uuid.uuid4()), str(uuid.uuid4())
        act_rej = wk_rej / "active.json"
        act_rej.write_text(
            json.dumps({
                "root": r_rej, "request": q_rej, "phase": "develop", "session": None,
                "base": None, "head": None, "project": "箱庭",
                "receipt": {"status": "failed", "detail": {"hint": "agent_not_ready"}},
            }),
            encoding="utf-8",
        )

        # 网络异常：绝不删除或隔离 active.json
        async def _ex_net_err(body: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("network_timeout")

        with pytest.raises(RuntimeError, match="network_timeout"):
            await kettu_worker.run_once(
                exchange=_ex_net_err, call=_call_ok, root=wk_rej, repo=repo_root,
                verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
            )
        assert act_rej.exists() and not (wk_rej / "quarantine").exists()

        # 服务端明确拒收达 _MAX_REJECT_ATTEMPTS 次 -> 原子隔离并释放 active.json
        async def _ex_reject(body: dict[str, Any]) -> dict[str, Any]:
            return {"ok": False, "error": "认领人或请求不匹配"}

        for _ in range(kettu_worker._MAX_REJECT_ATTEMPTS):
            await kettu_worker.run_once(
                exchange=_ex_reject, call=_call_ok, root=wk_rej, repo=repo_root,
                verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
            )
        assert not act_rej.exists()
        assert (wk_rej / "quarantine" / f"{r_rej}_{q_rej}.json").exists()

        # ---- R11-04: Neon 下线仅 Hydrogen 可用时，真实 pickup.ready + exchange(peek/claim) + worker.run_once 照常领 develop ----
        await _clean_db(pool, sealer)
        wk_r1104 = tmp_path / "wk-r1104"
        _tid_rev, root_rev, _req_rev, _eid_rev = await _seed_delivery("R11-04 需要 Neon 的 Review", phase="review")
        _tid_dev, root_dev, _req_dev, _eid_dev = await _seed_delivery("R11-04 仅需 Hydrogen 的 Develop", phase="develop")

        # 仅返回 gemini-4-hydrogen（gemini-4-neon 不可用！）
        async def _call_hydrogen_only(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_agents":
                return _agent_ready_payload([exp_dev])
            if name == "start_session":
                assert args["model"] == exp_dev
                return {
                    "id": "sess-r1104-hyd", "agent": "antigravity", "started_by_you": True,
                    "project": args["project"], "model": args["model"],
                    "title": args["title"], "status": "running", "archived": False,
                }
            return {}

        monkeypatch.setattr(kettu_pickup, "check_account", lambda agy, acc: True)
        peek_04 = await _real_exchange({"op": "peek"})
        assert peek_04.get("available") is True
        assert exp_dev in (peek_04.get("models") or []) and exp_rev in (peek_04.get("models") or [])

        avail_models_04 = await kettu_pickup.available_phase_models(_call_hydrogen_only)
        assert avail_models_04 == {exp_dev}
        assert await kettu_pickup.ready(
            _call_hydrogen_only, tmp_path / "agy", "owner@example.com", required_models=peek_04["models"],
        ) is True

        await kettu_worker.run_once(
            exchange=_real_exchange, call=_call_hydrogen_only, root=wk_r1104, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True),
            repos={"箱庭": repo_root}, available_models=lambda: sorted(avail_models_04),
        )
        act_04 = json.loads((wk_r1104 / "active.json").read_text("utf-8"))
        assert act_04["root"] == root_dev and act_04["phase"] == "develop" and act_04["session"] == "sess-r1104-hyd"
        # Review（需 Neon）保持未领取状态
        async with pool.acquire() as c:
            w_rev = (await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root_rev}"]
            assert not workshop_delivery.state(w_rev).get("claimed_at")
        await _clean_db(pool, sealer)


async def test_r11_02_08_legacy_rejected_approval_quarantine_and_offline_retryable_contract(settings, monkeypatch):
    """R11-02 (P0-02) + R11-08 (P2-01):
    - 250 旧库残留 task_resume_decision='accept' + rejected 审批卡经 251..256 升级 -> 零 accept 意图存活、零错误续跑；
      同时覆盖合法对照线程、含 open 兄弟卡线程、以及运行期 is_approval_item_decision_compatible() 拦截；
    - status 在 rpc_call 失败（设备离线，含无 task_id 直查）仍返回一致 retryable_failed_executions；
      以及 >20 条失败执行器跨多任务 + 已替代行 + 未知 execution_kind 契约一致性。
    """
    r2_248_sql = subprocess.check_output(
        ["git", "show", "1a14f349:hakoniwa/migrations/248_task_v2_execution.sql"],
        cwd=str(ROOT), text=True,
    )
    mig_files = [
        "249_phase_b_r3_upgrade.sql",
        "250_phase_b_r5_hardening.sql",
        "251_phase_b_r6_hardening.sql",
        "252_phase_b_r7_hardening.sql",
        "253_phase_b_r8_hardening.sql",
        "254_phase_b_r9_hardening.sql",
        "255_phase_b_r10_hardening.sql",
        "256_phase_b_r11_hardening.sql",
    ]
    migs = [(ROOT / "hakoniwa" / "migrations" / f).read_text("utf-8") for f in mig_files]

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ==================== R11-02: 250 旧库冲突线程 + 合法对照 + open 兄弟卡 经 251..256 升级 ====================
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

            # (A) 冲突旧线程：waiting_user + task_resume_pending=FALSE + 残留 task_resume_decision='accept' + rejected 审批卡！
            tid_conflict = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision, task_resume_item_title) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, FALSE, 'accept', $2) RETURNING id",
                sealer.seal("R11-02 拒绝审批但线程残留accept"), sealer.seal("旧标题"),
            ))
            ch_conf = await _insert_turn(c, tid=tid_conflict, client_nonce="r1102-conf", asst_status="done")
            bi_conf = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, decided_at) "
                "VALUES ($1, 'k-r1102-conf', 'suggested', 'mail_send', $2, '', '', 'rejected', now()) RETURNING id",
                ch_conf["run_id"], sealer.seal("敏感发信审批"),
            ))

            # (B) 合法对照线程：waiting_user + task_resume_pending=TRUE + task_resume_decision='accept' + accepted 审批卡
            tid_valid = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision, task_resume_item_title) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, TRUE, 'accept', $2) RETURNING id",
                sealer.seal("R11-02 合法批准旧线程"), sealer.seal("陈旧标题"),
            ))
            ch_val = await _insert_turn(c, tid=tid_valid, client_nonce="r1102-valid", asst_status="done")
            bi_val = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, decided_at) "
                "VALUES ($1, 'k-r1102-val', 'suggested', 'mail_send', $2, '', '', 'accepted', now()) RETURNING id",
                ch_val["run_id"], sealer.seal("真实审批卡标题"),
            ))

            # (C) 含 open 兄弟卡线程：waiting_user + task_resume_pending=FALSE + accept + accepted 卡但同 run 仍有 open 卡
            tid_open_sib = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision, task_resume_item_title) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, FALSE, 'accept', $2) RETURNING id",
                sealer.seal("R11-02 含open兄弟卡"), sealer.seal("旧标题"),
            ))
            ch_sib = await _insert_turn(c, tid=tid_open_sib, client_nonce="r1102-sib", asst_status="done")
            await c.execute(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, decided_at) "
                "VALUES ($1, 'k-r1102-sib1', 'suggested', 'mail_send', $2, '', '', 'accepted', now()), ($1, 'k-r1102-sib2', 'suggested', 'mail_send', $3, '', '', 'open', NULL)",
                ch_sib["run_id"], sealer.seal("已通过卡"), sealer.seal("仍未决兄弟卡"),
            )

            # 顺序执行 251 -> 252 -> 253 -> 254 -> 255 -> 256
            for sql_step in migs[2:]:
                await c.execute(sql_step)
            # 确认补上 user_decision='reject' 的情形下（再次重跑 256 幂等）依然严格隔离
            await c.execute("UPDATE butler_items SET user_decision = 'reject' WHERE id = $1", bi_conf)
            await c.execute("UPDATE butler_items SET user_decision = 'accept' WHERE id = $1", bi_val)
            await c.execute(migs[-1])  # 256 幂等复验

            # 断言 (A): 零 pending/claimed/message_created accept 意图存活，已被隔离 failed_invalid 且线程清标志保持 waiting_user
            active_conf = await c.fetchval(
                "SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1 AND status IN ('pending','claimed','message_created')",
                tid_conflict,
            )
            assert int(active_conf) == 0, "冲突线程绝不能残留活跃 accept 续跑意图！"
            row_conf_ar = await c.fetchrow("SELECT status, last_error FROM task_approval_resumes WHERE task_thread_id = $1 ORDER BY id DESC LIMIT 1", tid_conflict)
            assert row_conf_ar is not None and row_conf_ar["status"] == "failed_invalid"
            assert row_conf_ar["last_error"] == "decision_conflict_with_approval_item"
            row_conf_th = await c.fetchrow("SELECT task_status, task_resume_pending, task_resume_pending_id, task_resume_decision FROM chat_threads WHERE id = $1", tid_conflict)
            assert row_conf_th["task_status"] == "waiting_user"
            assert row_conf_th["task_resume_pending"] is False and row_conf_th["task_resume_pending_id"] is None
            assert row_conf_th["task_resume_decision"] == ""

            # 断言 (B): 合法旧线程保留 pending 且标题同步为真实审批卡标题
            row_val_ar = await c.fetchrow("SELECT id, status, decision, item_title_sealed FROM task_approval_resumes WHERE task_thread_id = $1", tid_valid)
            assert row_val_ar is not None and row_val_ar["status"] == "pending" and row_val_ar["decision"] == "accept"
            assert sealer.open(row_val_ar["item_title_sealed"]) == "真实审批卡标题"

            # 断言 (C): 含 open 兄弟卡线程零活跃续跑意图
            active_sib = await c.fetchval(
                "SELECT count(*) FROM task_approval_resumes WHERE task_thread_id = $1 AND status IN ('pending','claimed','message_created')",
                tid_open_sib,
            )
            assert int(active_sib) == 0
            # 恢复至最新迁移态（257）避免影响同会话后续测试套件
            await c.execute((ROOT / "hakoniwa" / "migrations" / "257_phase_b_r12_hardening.sql").read_text("utf-8"))

        # 运行真实 drain_pending_approval_resumes：只有合法对照线程 (B) 启动，冲突线程 (A) 零启动！
        resumed_tids: list[int] = []

        async def _fake_send_resume(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                resumed_tids.append(int(tid))
                u_id = int(await lc.fetchval(
                    "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) "
                    "VALUES ($1, 'user', 'user', '', 'done', 'system:task_handoff', $2) RETURNING id",
                    int(tid), extra.get("client_nonce"),
                ))
                r_id = int(await lc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                    "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    int(tid), u_id,
                ))
                a_id = int(await lc.fetchval(
                    "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) "
                    "VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id",
                    int(tid), u_id, r_id,
                ))
                await lc.execute(
                    "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id, payload, bridge_status) "
                    "VALUES ('user_chat', 'owner', 'chat', $1, $1, $2, $3, 'nijika', $4::jsonb, 'pending')",
                    r_id, int(tid), u_id, {"context": {"chat_thread_id": int(tid)}},
                )
                await chat_tasks.on_turn_started(lc, int(tid), a_id)
            return SimpleNamespace(message_id=a_id)

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_send_resume)
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert resumed_tids == [tid_valid], f"只允许合法线程续跑，冲突线程绝不可启动! got={resumed_tids}"

            # 运行期守卫复验：强行种入一条 accept 意图绑定到 rejected 审批卡 -> is_approval_item_decision_compatible() 拦截，零启动！
            async with pool.acquire() as c:
                assert await task_reliability.is_approval_item_decision_compatible(c, bi_conf, "accept") is False
                assert await task_reliability.is_approval_item_decision_compatible(c, bi_conf, "reject") is True
                tid_rt = int(await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0) RETURNING id",
                    sealer.seal("R11-02 运行期决策冲突守卫"),
                ))
                ch_rt = await _insert_turn(c, tid=tid_rt, client_nonce="r1102-rt", asst_status="done")
                bi_rt = int(await c.fetchval(
                    "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                    "VALUES ($1, 'k-r1102-rt', 'suggested', 'mail_send', $2, '', '', 'rejected', 'reject', now()) RETURNING id",
                    ch_rt["run_id"], sealer.seal("运行期已拒审批"),
                ))
                rid_rt = int(await c.fetchval(
                    "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                    "VALUES ($1, $2, $3, $4, 'accept', $5, $6, 'pending') RETURNING id",
                    bi_rt, tid_rt, ch_rt["generation"], ch_rt["asst_id"], sealer.seal("运行期已拒审批"), f"approve_resume:{bi_rt}:{tid_rt}:{ch_rt['generation']}",
                ))
                await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_rt, rid_rt)
            resumed_tids.clear()
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
            assert resumed_tids == [], f"运行期必须拦截拒绝卡按 accept 续跑! got={resumed_tids}"
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)

        # ==================== R11-08: 离线 status 返回一致契约 + >20 失败执行器/跨任务/已替代/未知 kind 边界 ====================
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"*"}))

        async with pool.acquire() as c:
            tid_m1 = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R11-08 多执行器任务1"),
            ))
            ch_m1 = await _insert_turn(c, tid=tid_m1, client_nonce="r1108-m1")
            in_m1 = int(ch_m1["inbox_id"] or 0)

            tid_m2 = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R11-08 多执行器任务2"),
            ))
            ch_m2 = await _insert_turn(c, tid=tid_m2, client_nonce="r1108-m2")
            in_m2 = int(ch_m2["inbox_id"] or 0)

            # 任务 1：种 24 条失败执行器（含 1 条已被 superseded + 1 条未知 execution_kind + 1 条缺 target_key + 21 条正常失败）
            # 有效未替代失败共 23 条 -> 必须严格截断为最新 20 条，且排除被替代行！
            eids_m1: list[int] = []
            for idx in range(21):
                eid_i = await task_execution.record_workshop_launch_intent(
                    c, sealer, task_thread_id=tid_m1, task_generation=1, launch_request_id=f"req-m1-ok-{idx:02d}",
                    source_inbox_id=in_m1, source_run_id=ch_m1["run_id"],
                    environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
                )
                eids_m1.append(eid_i)
            eid_superseded = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_m1, task_generation=1, launch_request_id="req-m1-superseded",
                source_inbox_id=in_m1, source_run_id=ch_m1["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
            )
            eid_unk_kind = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_m1, task_generation=1, launch_request_id="req-m1-unk-kind",
                source_inbox_id=in_m1, source_run_id=ch_m1["run_id"],
                environment_id="kettu-studio", execution_kind="custom_legacy_kind", target_key="箱庭",
            )
            eid_missing_tk = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_m1, task_generation=1, launch_request_id="req-m1-notk",
                source_inbox_id=in_m1, source_run_id=ch_m1["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_delivery", target_key="",
            )
            all_m1 = [*eids_m1, eid_superseded, eid_unk_kind, eid_missing_tk]
            await c.execute(
                "UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1108-offline' WHERE id = ANY($1::bigint[])",
                all_m1,
            )
            await c.execute(
                "UPDATE task_executions SET superseded_by_execution_id = $2 WHERE id = $1",
                eid_superseded, eids_m1[-1],
            )

            # 任务 2：种 22 条失败执行器 -> 同样严格截断为 20 条，且与任务 1 互不串扰！
            eids_m2: list[int] = []
            for idx in range(22):
                eid_j = await task_execution.record_workshop_launch_intent(
                    c, sealer, task_thread_id=tid_m2, task_generation=1, launch_request_id=f"req-m2-ok-{idx:02d}",
                    source_inbox_id=in_m2, source_run_id=ch_m2["run_id"],
                    environment_id="kettu-studio", execution_kind="kettu_delivery", target_key="年轮",
                )
                eids_m2.append(eid_j)
            await c.execute(
                "UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1108-t2' WHERE id = ANY($1::bigint[])",
                eids_m2,
            )

        # 模拟设备离线：rpc_call('detail') 抛出 RuntimeError!
        async def _offline_rpc(action: str, payload: dict[str, Any], **kw):
            raise RuntimeError("Kettu Studio 离线")

        monkeypatch.setattr(workshop_kettu, "rpc_call", _offline_rpc)

        # 1) 携带 turn_meta.task_id -> status(离线)、overview、list 三处 100% 一致且精确 20 条！
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": in_m1, "chat_thread_id": tid_m1, "run_id": ch_m1["run_id"], "lane": "chat"},
        )
        st_offline_with_meta = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1108-offline",
        )
        assert st_offline_with_meta.get("ok") is False
        ov_m1 = await t3_workspace.nijika_t3_op(server.state, owner_who, op="overview")
        tl_all = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="list")
        t1_row = next(t for t in tl_all["tasks"] if int(t["id"]) == tid_m1)
        t2_row = next(t for t in tl_all["tasks"] if int(t["id"]) == tid_m2)

        list_st_1 = st_offline_with_meta["retryable_failed_executions"]
        list_ov_1 = ov_m1["retryable_failed_executions"]
        list_tk_1 = t1_row["retryable_failed_executions"]
        assert len(list_st_1) == task_execution.RETRYABLE_FAILED_LIMIT == 20
        assert len(t2_row["retryable_failed_executions"]) == task_execution.RETRYABLE_FAILED_LIMIT == 20
        assert list_st_1 == list_ov_1 == list_tk_1

        by_id_1 = {int(x["execution_id"]): x for x in list_st_1}
        assert eid_superseded not in by_id_1, "已被替代的失败执行器必须排除！"
        assert eids_m1[0] not in by_id_1, "超出最新 20 条上限的更旧失败执行器应按 id DESC 截断！"
        assert by_id_1[eid_unk_kind]["can_retry"] is False and by_id_1[eid_unk_kind]["retry_blocked_reason"] == "unsupported_execution_kind"
        assert by_id_1[eid_missing_tk]["can_retry"] is False and by_id_1[eid_missing_tk]["retry_blocked_reason"] == "missing_target_key"
        assert by_id_1[eids_m1[-1]]["can_retry"] is True and by_id_1[eids_m1[-1]]["retry_blocked_reason"] == ""

        # 2) 不携带 turn_meta.task_id（直接 owner 查询离线工坊 thread_id）-> 同样按 DB 关联返回完全一致的 retryable_failed_executions！
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {})
        st_offline_no_meta = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1108-offline",
        )
        assert st_offline_no_meta.get("ok") is False
        assert st_offline_no_meta["retryable_failed_executions"] == list_tk_1
        await _clean_db(pool, sealer)
