"""Phase B R13 生产级红队全门禁集成测试（R13-01 .. R13-06）。

严格覆盖 R12 独立复审（GPT-6.3 Astra round 15）指出的全部残余 P0/P1/P2 与反例：
- R13-01 (P0-01 + P1 隔离异常轮转 + 正常观察与失败分离):
  1) active.json 已绑定会话遭遇持续 desk.inspect_session() 异常 -> 绝不误判 stopped、绝不重调 desk.start()、保留原证据，达 _MAX_INSPECT_ERROR_ATTEMPTS 后原子移交 quarantine/ 立即释放槽位并成功认领第 2 单；
  2) 隔离队列 Q1 持续 inspect 异常与 Q2 并存 -> 异常路径同样刷新 q_last_attempt_at，严格交替公平轮转（零队首饥饿）；
  3) 已释放会话（released_by_server=True）连续正常运行 20 轮（>12）-> q_observe_polls 递增且 q_reconcile_attempts 清零，绝不提前中止观察；第 21 轮进入 ready 后立即发送最终审计回执并清理隔离文件；
- R13-02 (P0-02 同线程跨代审批错绑 + 恢复分支缺原消息 + 258 迁移):
  1) 同线程第 1 代旧消息+旧批准卡冒充第 2 代续跑 -> 409 拦截并落库 failed_invalid（零启动）；
  2) 恢复分支缺少 origin_message_id 或 origin_message_id == recovering_assistant_id -> 409 拦截并落库 failed_invalid（零启动）；
  3) 仅同线程同代际且 task_turns.task_generation 精确匹配的真实审批卡放行；
  4) 258 迁移同样精准隔离历史跨代/缺原消息意图并保留合法意图；
- R13-03 (P1 认领单事务原子化 + 按请求独立归属核验):
  1) 故障注入令 claimed_requests 更新失败 -> _store(is_claim=True) 整体回滚，watch 未被半写入认领，后续正常认领成功；
  2) 历史步骤 req1 (wk-1) 与现任步骤 req2 (wk-2) 在缺失 claimed_requests 映射下 -> 现任 wk-2 绝不能冒领旧 req1 的释放许可，仅原认领者 wk-1 允许释放；
- R13-04 (P1 kettu_desktop.list_snapshot 保留原始环境冲突):
  原始会话带 environment_id/raw_environment_id 冲突经完整 list_snapshot() -> _sync_snapshot() -> find_delivery_session_in_snapshot() 全部返回 None；
- R13-05 (P1 全模型列表 efforts 强校验):
  未选中模型含非法 efforts 元素 -> kettu_desktop.start() 抛 PreStartError（零 start_session）且 kettu_pickup.available_phase_models() 返回空集；
- R13-06 (P2 失效 task_id 不降级 owner 直查):
  owner 携带无法解析的 turn_meta.task_id=999999 查 status（在线与离线）-> 返回 []，绝不降级成 owner 直查；无 task_id 的真实 owner 直查正常返回。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest

from hakoniwa import (
    chat_main,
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


def _load_kettu_pickup_module():
    spec = importlib.util.spec_from_file_location(
        "kettu_pickup_r13_test",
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
    asst_status: str = "done",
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
        new_gen = int(
            await conn.fetchval(
                "UPDATE chat_threads SET task_generation = $3, task_active_message_id = $2 WHERE id = $1 RETURNING task_generation",
                tid, a_id, int(set_generation),
            )
        )
    await conn.execute(
        "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) "
        "VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
        tid, new_gen, a_id, r_id,
    )
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id, "generation": new_gen}


def _agent_ready_payload() -> dict[str, Any]:
    return {
        "agents": [
            {
                "id": "antigravity",
                "status": "ready",
                "models": [{"id": m, "efforts": ["low", "high"]} for m in kettu_desktop.PHASE_MODELS.values()],
                "modes": ["agent-full-access"],
            }
        ]
    }


async def test_r13_01_04_05_inspect_error_quarantine_fair_observe_list_snapshot_and_all_models(tmp_path: Path):
    """R13-01 (P0-01 设备异常有界释放 + 隔离异常公平轮转 + 正常观察>12轮不早停) + R13-04 + R13-05."""
    kettu_pickup = _load_kettu_pickup_module()
    repo_root = tmp_path / "repo-r13"
    _init_repo(repo_root)
    exp_dev = kettu_desktop.PHASE_MODELS["develop"]

    # ==================== R13-01(a): active.json 持续 inspect_session 异常 -> 5 轮原子移交 quarantine 并领第 2 单 ====================
    wk_insp = tmp_path / "wk-r13-inspect"
    r1, q1 = str(uuid.uuid4()), str(uuid.uuid4())
    r2, q2 = str(uuid.uuid4()), str(uuid.uuid4())
    ws1, base1, head1 = kettu_worker._prepare_workspace(wk_insp, repo_root, {"root": r1, "request": q1, "phase": "develop", "project": "箱庭"})
    act_p = wk_insp / "active.json"
    act_p.write_text(json.dumps({
        "root": r1, "request": q1, "phase": "develop", "session": "sess-archived-broken",
        "base": base1, "head": head1, "project": "箱庭",
    }), encoding="utf-8")

    started_sids: list[str] = []
    reports_seen: list[dict[str, Any]] = []
    job2_claimed = False

    async def _ex_insp(body: dict[str, Any]) -> dict[str, Any]:
        nonlocal job2_claimed
        if body.get("op") == "report":
            reports_seen.append(body)
            return {"ok": True}
        if body.get("op") == "claim" and not job2_claimed:
            job2_claimed = True
            return {"ok": True, "job": {"root": r2, "request": q2, "phase": "develop", "project": "箱庭", "model": exp_dev, "prompt": "second job"}}
        return {"ok": True, "job": None}

    async def _call_insp(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "get_session" and args.get("id") == "sess-archived-broken":
            raise RuntimeError("session archived or worktree gone")
        if name == "list_agents":
            return _agent_ready_payload()
        if name == "start_session":
            sid = f"sess-r13-new-{len(started_sids)+1}"
            started_sids.append(sid)
            return {
                "id": sid, "agent": "antigravity", "started_by_you": True,
                "project": args["project"], "model": args["model"],
                "title": args["title"], "status": "running", "archived": False,
            }
        return {}

    for _ in range(kettu_worker._MAX_INSPECT_ERROR_ATTEMPTS):
        await kettu_worker.run_once(
            exchange=_ex_insp, call=_call_insp, root=wk_insp, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    q1_path = wk_insp / "quarantine" / f"{r1}_{q1}.json"
    assert not act_p.exists(), "持续设备检查异常达阈值后必须释放 active.json！"
    assert q1_path.exists()
    q1_data = json.loads(q1_path.read_text("utf-8"))
    assert q1_data["session"] == "sess-archived-broken" and "archived" in q1_data.get("inspect_last_error", "")
    assert reports_seen == [], "检查异常绝不可伪造 stopped/failed 上报！"
    assert started_sids == [], "检查异常绝不可重新启动原委托！"

    # 下一轮立刻成功认领并启动第 2 单！
    await kettu_worker.run_once(
        exchange=_ex_insp, call=_call_insp, root=wk_insp, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    assert act_p.exists() and json.loads(act_p.read_text("utf-8"))["root"] == r2
    assert started_sids == ["sess-r13-new-1"]

    # ==================== R13-01(b): 隔离队列 Q1 持续抛 inspect 异常 vs Q2 -> 公平交替零饥饿 ====================
    wk_qexc = tmp_path / "wk-r13-qexc"
    q_dir = wk_qexc / "quarantine"
    q_dir.mkdir(parents=True, exist_ok=True)
    ra, qa = str(uuid.uuid4()), str(uuid.uuid4())
    rb, qb = str(uuid.uuid4()), str(uuid.uuid4())
    wsa, ba, _ = kettu_worker._prepare_workspace(wk_qexc, repo_root, {"root": ra, "request": qa, "phase": "develop", "project": "箱庭"})
    wsb, bb, _ = kettu_worker._prepare_workspace(wk_qexc, repo_root, {"root": rb, "request": qb, "phase": "develop", "project": "箱庭"})
    pa = q_dir / f"{ra}_{qa}.json"
    pb = q_dir / f"{rb}_{qb}.json"
    pa.write_text(json.dumps({
        "root": ra, "request": qa, "phase": "develop", "session": "sess-boom",
        "base": ba, "head": None, "project": "箱庭", "released_by_server": True,
    }), encoding="utf-8")
    pb.write_text(json.dumps({
        "root": rb, "request": qb, "phase": "develop", "session": "sess-ok",
        "base": bb, "head": None, "project": "箱庭", "released_by_server": True,
    }), encoding="utf-8")

    hit_order: list[str] = []

    async def _call_qexc(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "get_session":
            sid = str(args.get("id") or "")
            hit_order.append(sid)
            if sid == "sess-boom":
                raise RuntimeError("boom inspect error")
            return {
                "id": "sess-ok", "agent": "antigravity", "started_by_you": True,
                "project": str(wsb), "title": workshop_delivery.session_title(qb, "develop"),
                "status": "running", "model": exp_dev, "archived": False, "last_reply": "",
            }
        return {}

    async def _ex_noop(body: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "job": None}

    for _ in range(6):
        await kettu_worker.run_once(
            exchange=_ex_noop, call=_call_qexc, root=wk_qexc, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    assert hit_order.count("sess-boom") == 3 and hit_order.count("sess-ok") == 3, f"异常记录绝不能饿死 Q2: {hit_order}"
    assert hit_order[0] != hit_order[1]

    # ==================== R13-01(c): released_by_server 正常持续观察 20 轮 (>12) 不早停，第 21 轮 ready 正常收尾 ====================
    wk_obs = tmp_path / "wk-r13-obs"
    ro, qo = str(uuid.uuid4()), str(uuid.uuid4())
    wso, bo, _ = kettu_worker._prepare_workspace(wk_obs, repo_root, {"root": ro, "request": qo, "phase": "develop", "project": "箱庭"})
    po = wk_obs / "quarantine" / f"{ro}_{qo}.json"
    po.parent.mkdir(parents=True, exist_ok=True)
    po.write_text(json.dumps({
        "root": ro, "request": qo, "phase": "develop", "session": "sess-long-run",
        "base": bo, "head": None, "project": "箱庭", "released_by_server": True,
    }), encoding="utf-8")

    obs_status = "running"
    final_receipts: list[dict[str, Any]] = []

    async def _call_obs(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "get_session":
            return {
                "id": "sess-long-run", "agent": "antigravity", "started_by_you": True,
                "project": str(wso), "title": workshop_delivery.session_title(qo, "develop"),
                "status": obs_status, "model": exp_dev, "archived": False, "last_reply": "",
            }
        return {}

    async def _ex_obs(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {"ok": True, "job": None}
        if body.get("op") == "report":
            final_receipts.append(body)
            return {"ok": True, "release_active": True}
        return {"ok": True}

    for _ in range(20):
        await kettu_worker.run_once(
            exchange=_ex_obs, call=_call_obs, root=wk_obs, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    q_mid = json.loads(po.read_text("utf-8"))
    assert q_mid.get("manual_verification_required") is not True, "正常观察 20 轮绝不可提前标 manual_verification_required!"
    assert int(q_mid.get("q_observe_polls") or 0) == 20 and int(q_mid.get("q_reconcile_attempts") or 0) == 0

    obs_status = "ready"
    await kettu_worker.run_once(
        exchange=_ex_obs, call=_call_obs, root=wk_obs, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    assert not po.exists() and len(final_receipts) == 1 and final_receipts[0]["status"] == "completed"

    # ==================== R13-04: list_snapshot() 保留原始环境冲突 -> 绝不匹配 ====================
    workshop_kettu.reset_bridge_state()
    for bad_env_fields in (
        {"environment_id": "other-host"},
        {"raw_environment_id": "kettu-studio", "environment_id": "other-host"},
        {"raw_environment_id": "other-host"},
    ):
        async def _call_env_conflict(name: str, args: dict[str, Any], _ef=bad_env_fields) -> dict[str, Any]:
            if name == "list_agents":
                return {"agents": []}
            return {
                "sessions": [{
                    "id": "sess-env-conf",
                    "agent": "antigravity",
                    "started_by_you": True,
                    "model": exp_dev,
                    "project": str(ws1),
                    "title": workshop_delivery.session_title(q1, "develop"),
                    "status": "running",
                    "archived": False,
                    **_ef,
                }]
            }

        snap = await kettu_desktop.list_snapshot(_call_env_conflict, project_map={"箱庭": repo_root})
        workshop_kettu._sync_snapshot(snap)
        assert workshop_kettu.find_delivery_session_in_snapshot(
            root=r1, request=q1, phase="develop", project="箱庭", expected_model=exp_dev,
        ) is None, f"list_snapshot 绝不能抹平原始环境冲突: {bad_env_fields}"

    # ==================== R13-05: 未选中模型含非法 efforts -> 零 start_session 且 available_phase_models 返回空集 ====================
    start_calls_05 = 0

    async def _call_other_model_bad(name: str, args: dict[str, Any]) -> dict[str, Any]:
        nonlocal start_calls_05
        if name == "list_agents":
            return {
                "agents": [{
                    "id": "antigravity",
                    "status": "ready",
                    "models": [
                        {"id": exp_dev, "efforts": ["high"]},
                        {"id": "other-unused-model", "efforts": [123]},
                    ],
                    "modes": ["agent-full-access"],
                }]
            }
        if name == "start_session":
            start_calls_05 += 1
        return {}

    with pytest.raises(kettu_desktop.PreStartError):
        await kettu_desktop.start(_call_other_model_bad, workspace=ws1, request=q1, phase="develop", prompt="test")
    assert start_calls_05 == 0
    assert await kettu_pickup.available_phase_models(_call_other_model_bad) == set()


async def test_r13_02_03_06_cross_gen_approval_atomic_claim_and_invalid_task_id_status(settings, monkeypatch):
    """R13-02 (P0-02 同线程跨代审批错绑 + 258) + R13-03 (单事务认领回滚 + 按请求独立归属) + R13-06 (失效 task_id 不降级)."""
    mig_258_sql = (ROOT / "hakoniwa" / "migrations" / "258_phase_b_r13_hardening.sql").read_text("utf-8")

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ==================== R13-02: 同线程跨代审批错绑 + 恢复分支缺原消息 + 258 迁移 ====================
        async with pool.acquire() as c:
            # 线程 1：同线程第 1 代有批准卡 bi1，但线程已进入第 2 代 m2；攻击意图声明 origin_generation=2 却引用第 1 代旧消息 m1 + bi1！
            tid_xgen = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R13-02 同线程跨代错绑"),
            ))
            ch_g1 = await _insert_turn(c, tid=tid_xgen, client_nonce="r1302-g1", asst_status="done", set_generation=1)
            bi_g1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1302-g1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_g1["run_id"], sealer.seal("第1代旧批准卡"),
            ))
            ch_g2 = await _insert_turn(c, tid=tid_xgen, client_nonce="r1302-g2", asst_status="done", set_generation=2)
            rid_xgen = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, 2, $3, 'accept', $4, $5, 'pending') RETURNING id",
                bi_g1, tid_xgen, ch_g1["asst_id"], sealer.seal("拿第1代冒充第2代"), f"approve_resume:{bi_g1}:{tid_xgen}:2",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_xgen, rid_xgen)

            # 线程 2：恢复分支缺少 origin_message_id（仅同线程有旧 run 的批准卡）-> 必须拦截！
            tid_rec_null = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R13-02 恢复分支缺原消息"),
            ))
            ch_rn1 = await _insert_turn(c, tid=tid_rec_null, client_nonce="r1302-rn1", asst_status="done", set_generation=1)
            bi_rn1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1302-rn1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_rn1["run_id"], sealer.seal("旧run审批"),
            ))
            idem_rn = f"approve_resume:{bi_rn1}:{tid_rec_null}:1"
            ch_rn2 = await _insert_turn(c, tid=tid_rec_null, client_nonce=idem_rn, author="system:task_handoff", create_run_inbox=False, asst_status="streaming", set_generation=2)
            rid_rec_null = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES ($1, $2, 1, NULL, 'accept', $3, $4, 'pending', $5) RETURNING id",
                bi_rn1, tid_rec_null, sealer.seal("缺origin_mid"), idem_rn, ch_rn2["asst_id"],
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_rec_null, rid_rec_null)

            # 线程 3：唯一合法第 2 代正例！
            tid_ok2 = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R13-02 合法第2代"),
            ))
            await _insert_turn(c, tid=tid_ok2, client_nonce="r1302-ok-g1", asst_status="done", set_generation=1)
            ch_ok_g2 = await _insert_turn(c, tid=tid_ok2, client_nonce="r1302-ok-g2", asst_status="done", set_generation=2)
            bi_ok_g2 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1302-ok2', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_ok_g2["run_id"], sealer.seal("第2代真实批准卡"),
            ))
            rid_ok2 = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, 2, $3, 'accept', $4, $5, 'pending') RETURNING id",
                bi_ok_g2, tid_ok2, ch_ok_g2["asst_id"], sealer.seal("第2代真实批准卡"), f"approve_resume:{bi_ok_g2}:{tid_ok2}:2",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_ok2, rid_ok2)

            assert await task_reliability.is_approval_item_decision_compatible(
                c, bi_g1, "accept", task_thread_id=tid_xgen, origin_message_id=ch_g1["asst_id"], expected_generation=2,
            ) is False
            assert await task_reliability.is_approval_item_decision_compatible(
                c, bi_rn1, "accept", task_thread_id=tid_rec_null, origin_message_id=None, expected_generation=1,
            ) is False
            assert await task_reliability.is_approval_item_decision_compatible(
                c, bi_ok_g2, "accept", task_thread_id=tid_ok2, origin_message_id=ch_ok_g2["asst_id"], expected_generation=2,
            ) is True

        launched: list[int] = []

        async def _fake_start(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                launched.append(int(tid))
                ch_n = await _insert_turn(lc, tid=int(tid), client_nonce=str(extra["client_nonce"]), author="system:task_handoff", asst_status="streaming")
                return SimpleNamespace(message_id=ch_n["asst_id"])

        async def _fake_recover(pool_a, sealer_a, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            async with pool_a.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                launched.append(int(thread_id))
                return SimpleNamespace(message_id=assistant_message_id)

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start)
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_fake_recover)
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)

        assert launched == [tid_ok2], f"跨代冒充与缺原消息恢复分支必须 409 拦截! got={launched}"
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_xgen)) == "failed_invalid"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_rec_null)) == "failed_invalid"
            # 同样验证 258 迁移本身可直接隔离存量跨代错绑记录！
            await c.execute("UPDATE task_approval_resumes SET status = 'pending' WHERE id = ANY($1::bigint[])", [rid_xgen, rid_rec_null])
            await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_xgen, rid_xgen)
            await c.execute(mig_258_sql)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_xgen)) == "failed_invalid"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_rec_null)) == "failed_invalid"
            assert bool(await c.fetchval("SELECT task_resume_pending FROM chat_threads WHERE id = $1", tid_xgen)) is False

        # ==================== R13-03: 认领单事务原子回滚 + 历史步骤按请求独立核验 ====================
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        monkeypatch.setattr(workshop_kettu, "_require_key", lambda st, who: None)
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
        wk1 = Principal("kettu_worker", "wk-1", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r13-1")
        wk2 = Principal("kettu_worker", "wk-2", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r13-2")

        async with pool.acquire() as c:
            tid_clm = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R13-03 原子认领测试"),
            ))
            ch_clm = await _insert_turn(c, tid=tid_clm, client_nonce="r1303-clm")
            in_clm = int(ch_clm["inbox_id"] or 0)
        st_clm = await workshop_kettu.start(server.state, task=in_clm, chat=tid_clm, project="箱庭", title="原子认领", goal="atomic claim")
        root_clm = str(st_clm["root"])

        # 1) 故障注入：用临时触发器令 task_executions.claimed_requests 更新抛错 -> 整个 _store(is_claim=True) 事务必须回滚，watch 未被半写认领！
        async with pool.acquire() as c:
            await c.execute("""
                CREATE OR REPLACE FUNCTION _r13_fail_claim_update() RETURNS trigger AS $$
                BEGIN
                    IF NEW.claimed_requests <> OLD.claimed_requests THEN
                        RAISE EXCEPTION 'injected_claimed_requests_failure';
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql;
                CREATE TRIGGER trg_r13_fail_claim BEFORE UPDATE ON task_executions
                FOR EACH ROW EXECUTE FUNCTION _r13_fail_claim_update();
            """)
        try:
            with pytest.raises(Exception, match="injected_claimed_requests_failure"):
                await workshop_kettu.exchange(server.state, wk1, {"op": "claim"})
        finally:
            async with pool.acquire() as c:
                await c.execute("DROP TRIGGER IF EXISTS trg_r13_fail_claim ON task_executions; DROP FUNCTION IF EXISTS _r13_fail_claim_update();")

        # 回滚后 watch 必须仍处于未认领状态，下一次正常 claim 成功领到！
        async with pool.acquire() as c:
            w_unclaimed = (await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root_clm}"]
            assert not workshop_delivery.state(w_unclaimed).get("claimed_at"), "事务回滚后 watch 绝不能残留 claimed_at!"
        clm_ok = await workshop_kettu.exchange(server.state, wk1, {"op": "claim"})
        assert clm_ok.get("ok") is True and clm_ok["job"]["root"] == root_clm
        req_step1 = str(clm_ok["job"]["request"])

        # 2) 模拟旧格式 watch（无 claimed_requests 映射）：step 1 由 wk1 认领，step 2 (req_step2) 由 wk2 认领，并令交付过期！
        req_step2 = str(uuid.uuid4())
        async with pool.acquire() as c:
            wmap = await workshop_state._load_nijika_watches(c)
            d_cur = wmap[f"{workshop_kettu.ENV_ID}:{root_clm}"]["review_policy"]["delivery"]
            d_cur.pop("claimed_requests", None)
            d_cur["steps"] = [{"role": "develop", "run": req_step1, "thread": "s1", "key_id": "wk-r13-1"}]
            d_cur["phase"] = "review"
            d_cur["request"] = req_step2
            d_cur["key_id"] = "wk-r13-2"
            d_cur["started"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            await workshop_state._save_nijika_watches(c, wmap)

        # 现任领取者 wk2 试图冒领历史 req_step1 的释放 -> 必须拒绝！
        assert (await workshop_kettu.exchange(
            server.state, wk2,
            {"op": "report", "root": root_clm, "request": req_step1, "session": "s1", "status": "running", "detail": {}},
        )).get("ok") is False
        # 原 step 1 认领者 wk1 上报 req_step1 -> 允许审计释放！
        rep_wk1_ok = await workshop_kettu.exchange(
            server.state, wk1,
            {"op": "report", "root": root_clm, "request": req_step1, "session": "s1", "status": "running", "detail": {}},
        )
        assert rep_wk1_ok.get("ok") is True and rep_wk1_ok.get("release_active") is True

        # ==================== R13-06: owner 携带无法解析的 task_id 查 status（在线与离线）-> 绝不降级成 owner 直查 ====================
        await _clean_db(pool, sealer)
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"*"}))
        async with pool.acquire() as c:
            tid_st = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R13-06 工坊所属任务"),
            ))
            ch_st = await _insert_turn(c, tid=tid_st, client_nonce="r1306-st")
            eid_st = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_st, task_generation=1, launch_request_id="req-r1306-st",
                source_inbox_id=ch_st["inbox_id"], source_run_id=ch_st["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1306' WHERE id = $1", eid_st)

        # 离线 + 无效 task_id=999999 -> []
        async def _offline_rpc(action: str, payload: dict[str, Any], **kw):
            raise RuntimeError("offline")

        monkeypatch.setattr(workshop_kettu, "rpc_call", _offline_rpc)
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": 999999, "lane": "chat"})
        res_off_bad = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1306")
        assert res_off_bad["retryable_failed_executions"] == []

        # 在线 + 无效 task_id=999999 -> []
        monkeypatch.setattr(workshop_kettu, "rpc_call", lambda action, payload, **kw: asyncio.sleep(0, result={"meta": {"status": "failed"}, "messages": []}))
        res_on_bad = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1306")
        assert res_on_bad["retryable_failed_executions"] == []

        # 真正的无 task_id owner 直查 -> 正常返回 [eid_st]！
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {})
        res_direct = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1306")
        assert [x["execution_id"] for x in res_direct["retryable_failed_executions"]] == [eid_st]
        await _clean_db(pool, sealer)
