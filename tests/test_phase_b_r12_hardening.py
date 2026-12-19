"""Phase B R12 生产级红队全门禁集成测试（R12-01 .. R12-08）。

严格覆盖 R11 独立复审（GPT-6.3 Astra round 14）指出的全部残余 P0/P1/P2 与全部强制门禁：
- R12-01 (P0-01):
  1) running 与 awaiting_permission 状态下收到服务端 release_active=True -> 单步原子移交 quarantine/（释放唯一 active.json 槽位），立即认领并启动下一条委托，同时保留原会话持续观察直至终态清理（零重复 desk.start()）；
  2) 当前阶段仍活跃时收到本认领者已认领旧步骤（superseded request）迟到回执 -> 审计留痕、不推进当前阶段并返回 release_active=True，非本认领者拒绝；
  3) watch 清理后凭 task_executions.claimed_requests 严格核验 (root, request, key_id) -> 匹配者释放，错请求或错认领者拒绝；
- R12-02 (P0-02):
  1) 运行期 is_approval_item_decision_compatible() 与 _execute_claimed_resume() 严格 fail-closed：approval_item_id=0、审批卡不存在、跨线程/跨轮次错绑、明确拒绝卡全部 409 拦截并隔离为 failed_invalid（零启动），仅真实同线程同轮次同决定审批卡放行；
  2) reconcile_pending_resumes() Step 1b 绝不再生成 approval_item_id=0；
  3) 257 迁移将历史存量 approval_item_id=0、缺卡、错绑卡全部隔离为 failed_invalid 并清理 task_resume_pending*；
- R12-03 (P1-01): 快照双环境字段冲突（raw_environment_id != environment_id）经真实 _sync_snapshot() -> find_delivery_session_in_snapshot() 一律返回 None；
- R12-05 (P1-02): list_agents 列表内混入非法元素（agents/models/efforts/modes 含非 dict/非 str/不可哈希/缺失 high 档）-> kettu_desktop.start() 全数抛出 PreStartError 且零次调用 start_session；
- R12-06 (P1-03):
  1) 隔离队列公平轮转：永久拒收的 Q1 与待恢复的 Q2 共存时严格交替调度（零队首饥饿），Q1 达上限标 manual_verification_required=True；
  2) 真实端到端交付闭环：隔离后的迟到会话带完整合宪回执（result='ready' + evidence + base/head）经真实 workshop_kettu.exchange(op='report') -> 真实 workshop_delivery.consume() 真正推进阶段 develop -> review（绝非 blocked！）；
- R12-08 (P2-01): 任务 A 上下文查询任务 B 所属工坊的 status（在线与离线）-> 返回空列表 []（绝不串单返回 A 或泄漏 B），任务 B 自身或 owner 直查返回 B 自己的失败执行器。
"""
from __future__ import annotations

import asyncio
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
    asst_status: str = "done",
) -> dict[str, int]:
    u_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) "
            "VALUES ($1, 'user', 'user', '', 'done', $2, $3) RETURNING id",
            tid, author, client_nonce,
        )
    )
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
    in_id = int(
        await conn.fetchval(
            "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id, payload, bridge_status) "
            "VALUES ('user_chat', 'owner', 'chat', $1, $1, $2, $3, 'nijika', $4::jsonb, 'claimed') RETURNING id",
            r_id, tid, u_id,
            {"context": {"chat_thread_id": tid, "chat_message_id": a_id, "origin_message_id": u_id, "wake": {"trusted_input": True}}},
        )
    )
    new_gen = int(
        await conn.fetchval(
            "UPDATE chat_threads SET task_generation = task_generation + 1, task_active_message_id = $2 WHERE id = $1 RETURNING task_generation",
            tid, a_id,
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


async def test_r12_03_05_06_env_conflict_malformed_elements_and_fair_quarantine(tmp_path: Path):
    """R12-03 (P1-01) + R12-05 (P1-02) + R12-06a (P1-03 公平轮转消除队首饥饿)."""
    workshop_kettu.reset_bridge_state()
    repo_root = tmp_path / "repo-r12-local"
    _init_repo(repo_root)
    wk_root = tmp_path / "wk-r12-local"
    root_u = str(uuid.uuid4())
    req_u = str(uuid.uuid4())
    exp_model = kettu_desktop.PHASE_MODELS["develop"]
    ws_path, base_sha, _ = kettu_worker._prepare_workspace(
        wk_root, repo_root, {"root": root_u, "request": req_u, "phase": "develop", "project": "箱庭"}
    )
    title_u = workshop_delivery.session_title(req_u, "develop")
    now_ts = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()

    # ==================== R12-03: 双环境字段冲突一律拒绝 ====================
    conflict_rows = [
        {"thread_id": "conf-1", "raw_environment_id": workshop_kettu.ENV_ID, "environment_id": "other-host"},
        {"thread_id": "conf-2", "raw_environment_id": workshop_kettu.ENV_ID, "environment_id": ""},
        {"thread_id": "conf-3", "raw_environment_id": "other-host", "environment_id": workshop_kettu.ENV_ID},
        {"thread_id": "conf-4", "raw_environment_id": "", "environment_id": workshop_kettu.ENV_ID},
    ]
    for crow in conflict_rows:
        row = {
            **crow,
            "agent": "antigravity",
            "raw_agent": "antigravity",
            "started_by_you": True,
            "model": exp_model,
            "project": "箱庭",
            "title": title_u,
            "status": "running",
            "archived": False,
            "worktree_path": str(ws_path),
        }
        workshop_kettu._sync_snapshot({"sampled_at": now_ts, "threads": [row]})
        assert workshop_kettu.find_delivery_session_in_snapshot(
            root=root_u, request=req_u, phase="develop", project="箱庭", expected_model=exp_model,
        ) is None, f"双环境字段冲突绝不允许匹配: {crow}"

    # ==================== R12-05: 列表内非法元素零次到达 start_session ====================
    valid_model = {"id": exp_model, "efforts": ["low", "high"]}
    valid_agent = {"id": "antigravity", "status": "ready", "models": [valid_model], "modes": ["agent-full-access"]}
    bad_element_payloads: list[dict[str, Any]] = [
        {"agents": ["bad-element", valid_agent]},
        {"agents": [{**valid_agent, "models": [123, valid_model]}]},
        {"agents": [{**valid_agent, "models": [{"id": "", "efforts": ["high"]}, valid_model]}]},
        {"agents": [{**valid_agent, "models": [{"id": exp_model, "efforts": [123, "high"]}]}]},
        {"agents": [{**valid_agent, "models": [{"id": exp_model, "efforts": ["low"]}]}]},
        {"agents": [{**valid_agent, "modes": [123, "agent-full-access"]}]},
        {"agents": [{**valid_agent, "modes": [{"id": ["unhashable"]}, "agent-full-access"]}]},
    ]
    for idx, payload in enumerate(bad_element_payloads):
        start_calls = 0

        async def _call_bad(name: str, args: dict[str, Any], _p=payload) -> Any:
            nonlocal start_calls
            if name == "list_agents":
                return _p
            if name == "start_session":
                start_calls += 1
            return {}

        with pytest.raises(kettu_desktop.PreStartError):
            await kettu_desktop.start(_call_bad, workspace=ws_path, request=req_u, phase="develop", prompt="test")
        assert start_calls == 0, f"bad_element_payloads[{idx}] 不得调用 start_session!"

    # ==================== R12-06a: 隔离队列公平轮转（零队首饥饿） ====================
    wk_fair = tmp_path / "wk-r12-fair"
    q_dir = wk_fair / "quarantine"
    q_dir.mkdir(parents=True, exist_ok=True)
    r1, q1 = str(uuid.uuid4()), str(uuid.uuid4())
    r2, q2 = str(uuid.uuid4()), str(uuid.uuid4())
    kettu_worker._prepare_workspace(wk_fair, repo_root, {"root": r1, "request": q1, "phase": "develop", "project": "箱庭"})
    kettu_worker._prepare_workspace(wk_fair, repo_root, {"root": r2, "request": q2, "phase": "develop", "project": "箱庭"})

    # Q1 更老且永久被服务端拒收；Q2 较新待对账 -> 严禁 Q1 霸占 25 次而 Q2 得 0 次！
    p1 = q_dir / f"{r1}_{q1}.json"
    p2 = q_dir / f"{r2}_{q2}.json"
    p1.write_text(json.dumps({
        "root": r1, "request": q1, "phase": "develop", "session": None, "base": base_sha, "head": None, "project": "箱庭",
        "receipt": {"status": "failed", "detail": {"hint": "agent_not_ready"}},
    }), encoding="utf-8")
    p2.write_text(json.dumps({
        "root": r2, "request": q2, "phase": "develop", "session": None, "base": base_sha, "head": None, "project": "箱庭",
    }), encoding="utf-8")

    served_roots: list[str] = []

    async def _ex_fair(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {"ok": True, "job": None}
        if body.get("op") == "report":
            served_roots.append(str(body.get("root") or ""))
            if body.get("root") == r1:
                return {"ok": False, "error": "permanent_reject"}
            return {"ok": True, "reconciling": True, "keep_active": True}
        return {"ok": True}

    async def _call_fair(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"sessions": []}

    for _ in range(6):
        await kettu_worker.run_once(
            exchange=_ex_fair, call=_call_fair, root=wk_fair, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    assert served_roots.count(r1) == 3 and served_roots.count(r2) == 3, f"隔离队列必须公平轮转，实测={served_roots}"
    assert served_roots[0] != served_roots[1], f"相邻两轮必须交替处理不同隔离记录: {served_roots}"

    # 继续跑满上限，验证 Q1 与 Q2 都优雅进入 manual_verification_required=True 不无限空转
    for _ in range(kettu_worker._MAX_QUARANTINE_RECONCILE_ATTEMPTS * 2):
        await kettu_worker.run_once(
            exchange=_ex_fair, call=_call_fair, root=wk_fair, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    assert json.loads(p1.read_text("utf-8")).get("manual_verification_required") is True
    assert json.loads(p2.read_text("utf-8")).get("manual_verification_required") is True


async def test_r12_01_06b_running_waiting_release_ownership_and_real_consume_quarantine(
    settings, monkeypatch, tmp_path: Path
):
    """R12-01 (P0-01) + R12-06b (P1-03 真实 workshop_delivery.consume() 阶段推进)."""
    repo_root = tmp_path / "repo-r12-01"
    _init_repo(repo_root)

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

        worker_1 = Principal("kettu_worker", "wk-1", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r12-1")
        worker_other = Principal("kettu_worker", "wk-2", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r12-other")
        exp_dev = kettu_desktop.PHASE_MODELS["develop"]

        async def _seed_delivery(title: str) -> tuple[int, str, str, int]:
            async with pool.acquire() as c:
                tid = int(
                    await c.fetchval(
                        "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                        "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                        sealer.seal(title),
                    )
                )
                ch = await _insert_turn(c, tid=tid, client_nonce=f"r1201-{uuid.uuid4().hex[:8]}")
                inbox_id = int(ch["inbox_id"])
            st_res = await workshop_kettu.start(
                server.state, task=inbox_id, chat=tid, project="箱庭", title=title, goal=f"goal {title}",
            )
            assert st_res.get("ok") is True, st_res
            root_id = str(st_res["root"])
            req_id = str(st_res["request"])
            async with pool.acquire() as c:
                eid = int(await c.fetchval("SELECT id FROM task_executions WHERE launch_request_id = $1", root_id))
            return tid, root_id, req_id, eid

        # ---- R12-01(a): running 与 awaiting_permission 收到服务端 release_active=True -> 立即移交 quarantine 释放 active.json 并领第 2 单！ ----
        for dev_status in ("running", "awaiting_permission"):
            await _clean_db(pool, sealer)
            wk_dir = tmp_path / f"wk-rel-{dev_status}"
            _t1, root1, _q1, _e1 = await _seed_delivery(f"R12-01 过期单-{dev_status}")
            c1 = await workshop_kettu.exchange(server.state, worker_1, {"op": "claim"})
            req1 = str(c1["job"]["request"])
            ws1, base1, head1 = kettu_worker._prepare_workspace(wk_dir, repo_root, c1["job"])
            # 令第 1 单超 1 小时过期 -> 服务端应对 running/waiting 返回 release_active=True！
            async with pool.acquire() as c:
                wmap = await workshop_state._load_nijika_watches(c)
                wmap[f"{workshop_kettu.ENV_ID}:{root1}"]["review_policy"]["delivery"]["started"] = (
                    datetime.now(timezone.utc) - timedelta(hours=2)
                ).isoformat()
                await workshop_state._save_nijika_watches(c, wmap)

            _t2, root2, _q2, _e2 = await _seed_delivery(f"R12-01 新单-{dev_status}")
            sid1 = f"sess-orig-{dev_status}"
            act_p = wk_dir / "active.json"
            act_p.write_text(json.dumps({
                "root": root1, "request": req1, "phase": "develop", "session": sid1,
                "base": base1, "head": head1, "project": "箱庭",
            }), encoding="utf-8")

            orig_sess_status = dev_status
            started_new: list[str] = []

            async def _ex_w1(body: dict[str, Any]) -> dict[str, Any]:
                return await workshop_kettu.exchange(server.state, worker_1, body)

            async def _call_rel(name: str, args: dict[str, Any], _ws1=ws1, _sid1=sid1, _req1=req1) -> dict[str, Any]:
                if name == "list_agents":
                    return _agent_ready_payload()
                if name == "get_session":
                    if args.get("id") == _sid1:
                        return {
                            "id": _sid1, "agent": "antigravity", "started_by_you": True,
                            "project": str(_ws1), "title": workshop_delivery.session_title(_req1, "develop"),
                            "status": orig_sess_status, "model": exp_dev, "archived": False,
                            "last_reply": "",
                        }
                    return {
                        "id": args.get("id"), "agent": "antigravity", "started_by_you": True,
                        "project": str(args.get("project") or ""), "status": "running", "model": exp_dev, "archived": False,
                    }
                if name == "get_history":
                    return {"turns": []}
                if name == "start_session":
                    sid_n = f"sess-new-{dev_status}-{len(started_new)+1}"
                    started_new.append(sid_n)
                    return {
                        "id": sid_n, "agent": "antigravity", "started_by_you": True,
                        "project": args["project"], "model": args["model"],
                        "title": args["title"], "status": "running", "archived": False,
                    }
                return {}

            # Tick 1: 上报 running / awaiting_permission -> 服务端 release_active=True -> 立即移交 quarantine 并释放 active.json！
            await kettu_worker.run_once(
                exchange=_ex_w1, call=_call_rel, root=wk_dir, repo=repo_root,
                verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
            )
            q_p1 = wk_dir / "quarantine" / f"{root1}_{req1}.json"
            assert not act_p.exists(), f"{dev_status} 收到 release_active=True 必须立即释放 active.json！"
            assert q_p1.exists() and json.loads(q_p1.read_text("utf-8")).get("released_by_server") is True

            # Tick 2: 唯一槽位已释放 -> 立刻成功认领并启动第 2 单！
            await kettu_worker.run_once(
                exchange=_ex_w1, call=_call_rel, root=wk_dir, repo=repo_root,
                verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
            )
            assert act_p.exists() and json.loads(act_p.read_text("utf-8"))["root"] == root2
            assert len(started_new) == 1

            # Tick 3: 原会话最终在设备上停止 -> 隔离对账发最终审计回执并删除 q_p1（零重复 start）
            orig_sess_status = "stopped"
            await kettu_worker._reconcile_quarantine_once(
                _ex_w1, _call_rel, wk_dir, repo_root, ("true",), repos={"箱庭": repo_root}, active_identity=(root2, "other"),
            )
            assert not q_p1.exists(), "已释放原会话收敛终态后必须清理隔离记录"
            assert len(started_new) == 1

        # ---- R12-01(b): 活跃阶段收历史 superseded request & pruned watch 严格按 (root, request, key_id) 鉴权 ----
        await _clean_db(pool, sealer)
        _ta, root_s, _qs, _es = await _seed_delivery("R12-01 活跃阶段换代与清理归属")
        c_s1 = await workshop_kettu.exchange(server.state, worker_1, {"op": "claim"})
        req_s1 = str(c_s1["job"]["request"])
        # 模拟阶段已推进至 review（新 request=req_s2），但 watch 依然活跃！
        req_s2 = str(uuid.uuid4())
        async with pool.acquire() as c:
            wmap = await workshop_state._load_nijika_watches(c)
            d_s = wmap[f"{workshop_kettu.ENV_ID}:{root_s}"]["review_policy"]["delivery"]
            d_s["phase"] = "review"
            d_s["request"] = req_s2
            d_s["claimed_at"] = ""
            d_s["key_id"] = ""
            await workshop_state._save_nijika_watches(c, wmap)
        # 错误认领者上报旧 req_s1 -> 必须拒绝！
        rep_wrong_who = await workshop_kettu.exchange(
            server.state, worker_other,
            {"op": "report", "root": root_s, "request": req_s1, "session": "s-old", "status": "running", "detail": {}},
        )
        assert rep_wrong_who.get("ok") is False
        # 原认领者 worker_1 上报旧 req_s1 -> 审计释放、不改变当前 review/req_s2！
        rep_sup = await workshop_kettu.exchange(
            server.state, worker_1,
            {"op": "report", "root": root_s, "request": req_s1, "session": "s-old", "status": "running", "detail": {}},
        )
        assert rep_sup.get("ok") is True and rep_sup.get("release_active") is True and rep_sup.get("reason") == "superseded_request"
        async with pool.acquire() as c:
            wmap = await workshop_state._load_nijika_watches(c)
            d_chk = wmap[f"{workshop_kettu.ENV_ID}:{root_s}"]["review_policy"]["delivery"]
            assert d_chk["phase"] == "review" and d_chk["request"] == req_s2
            assert any(x["request"] == req_s1 and x["reason"] == "superseded_request" for x in d_chk.get("late_receipts") or [])
            # 清理 watch 且将执行器标为 stopped -> 校验 pruned watch 必须精确匹配 (root, request, key_id)！
            wmap.pop(f"{workshop_kettu.ENV_ID}:{root_s}", None)
            await workshop_state._save_nijika_watches(c, wmap)
            await c.execute("UPDATE task_executions SET execution_status = 'stopped' WHERE launch_request_id = $1", root_s)

        # 错误 key_id 或错误 request -> 全部拒绝！
        assert (await workshop_kettu.exchange(
            server.state, worker_other,
            {"op": "report", "root": root_s, "request": req_s1, "session": "", "status": "failed", "detail": {"hint": "start_unconfirmed"}},
        )).get("ok") is False
        assert (await workshop_kettu.exchange(
            server.state, worker_1,
            {"op": "report", "root": root_s, "request": str(uuid.uuid4()), "session": "", "status": "failed", "detail": {"hint": "start_unconfirmed"}},
        )).get("ok") is False
        # 精确 (root_s, req_s1, wk-r12-1) -> 通过核验释放！
        rep_pruned_ok = await workshop_kettu.exchange(
            server.state, worker_1,
            {"op": "report", "root": root_s, "request": req_s1, "session": "", "status": "failed", "detail": {"hint": "start_unconfirmed"}},
        )
        assert rep_pruned_ok.get("ok") is True and rep_pruned_ok.get("release_active") is True and rep_pruned_ok.get("reason") == "watch_pruned_terminal"

        # ---- R12-06b: 隔离迟到会话经真实 workshop_kettu.exchange -> 真实 workshop_delivery.consume() 推进 develop -> review！ ----
        await _clean_db(pool, sealer)
        wk_real = tmp_path / "wk-r12-real-consume"
        _tr, root_r, _qr, _er = await _seed_delivery("R12-06 真实消费推进测试")
        c_real = await workshop_kettu.exchange(server.state, worker_1, {"op": "claim"})
        req_r = str(c_real["job"]["request"])
        ws_r, base_r, _ = kettu_worker._prepare_workspace(wk_real, repo_root, c_real["job"])
        (ws_r / "real_deliver.py").write_text("VALUE = 42\n", encoding="utf-8")
        _git(ws_r, "add", "real_deliver.py")
        _git(ws_r, "commit", "-m", "real quarantine deliverable")
        head_r = _git(ws_r, "rev-parse", "HEAD")

        act_r = wk_real / "active.json"
        act_r.write_text(json.dumps({
            "root": root_r, "request": req_r, "phase": "develop", "session": None,
            "base": base_r, "head": None, "project": "箱庭",
        }), encoding="utf-8")

        late_ready = False
        sid_r = "sess-r1206-real"
        start_calls_r = 0

        async def _ex_real(body: dict[str, Any]) -> dict[str, Any]:
            return await workshop_kettu.exchange(server.state, worker_1, body)

        async def _call_real(name: str, args: dict[str, Any]) -> dict[str, Any]:
            nonlocal start_calls_r
            if name == "start_session":
                start_calls_r += 1
                raise AssertionError("隔离对账绝不能重调 start_session!")
            if name == "list_sessions":
                if not late_ready:
                    return {"sessions": []}
                return {
                    "sessions": [{
                        "id": sid_r, "agent": "antigravity", "started_by_you": True,
                        "project": str(ws_r), "title": workshop_delivery.session_title(req_r, "develop"),
                        "status": "ready", "model": exp_dev, "archived": False,
                    }]
                }
            if name == "get_session":
                return {
                    "id": sid_r, "agent": "antigravity", "started_by_you": True,
                    "project": str(ws_r), "title": workshop_delivery.session_title(req_r, "develop"),
                    "status": "ready", "model": exp_dev, "archived": False,
                    "last_reply": json.dumps({
                        "result": "ready",
                        "base": base_r,
                        "head": head_r,
                        "evidence": "added real_deliver.py and verified clean git commit",
                    }),
                }
            if name == "get_history":
                return {"turns": []}
            return {}

        for _ in range(kettu_worker._MAX_UNCONFIRMED_ATTEMPTS):
            await kettu_worker.run_once(
                exchange=_ex_real, call=_call_real, root=wk_real, repo=repo_root,
                verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
            )
        q_r = wk_real / "quarantine" / f"{root_r}_{req_r}.json"
        assert not act_r.exists() and q_r.exists()

        # 原会话迟到出现并产出合宪回执 -> 经真实 exchange + 真实 workshop_delivery.consume() 推进到 review 阶段！
        late_ready = True
        await kettu_worker.run_once(
            exchange=_ex_real, call=_call_real, root=wk_real, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
        assert start_calls_r == 0
        assert not q_r.exists()
        async with pool.acquire() as c:
            w_after = (await workshop_state._load_nijika_watches(c))[f"{workshop_kettu.ENV_ID}:{root_r}"]
            d_after = workshop_delivery.state(w_after)
            assert d_after["phase"] == "review", f"真实 consume() 必须推进到 review 而不是 blocked! got={d_after}"
            assert d_after["head"] == head_r and d_after["base"] == base_r
        await _clean_db(pool, sealer)


async def test_r12_02_08_fail_closed_approval_guard_257_and_cross_task_status_isolation(settings, monkeypatch):
    """R12-02 (P0-02 全场景 fail-closed 审批守卫 + 257 迁移 + 零 item_id=0 生成) + R12-08 (P2-01 跨任务查询防串单)."""
    mig_257_sql = (ROOT / "hakoniwa" / "migrations" / "257_phase_b_r12_hardening.sql").read_text("utf-8")

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ==================== R12-02: 运行期 fail-closed 五大场景 ====================
        async with pool.acquire() as c:
            async def _mk_thread(title: str, *, resume_pending: bool = True) -> tuple[int, dict[str, int]]:
                tid = int(await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                    "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, $2, 'accept') RETURNING id",
                    sealer.seal(title), resume_pending,
                ))
                ch = await _insert_turn(c, tid=tid, client_nonce=f"r1202-{uuid.uuid4().hex[:8]}")
                return tid, ch

            # 1) approval_item_id = 0（无卡）
            tid_zero, ch_zero = await _mk_thread("R12-02 item_id=0")
            rid_zero = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES (0, $1, $2, $3, 'accept', $4, $5, 'pending') RETURNING id",
                tid_zero, ch_zero["generation"], ch_zero["asst_id"], sealer.seal("零卡"), f"approve_resume:0:{tid_zero}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_zero, rid_zero)

            # 2) approval_item_id = 88888（审批卡不存在）
            tid_miss, ch_miss = await _mk_thread("R12-02 缺卡")
            rid_miss = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES (88888, $1, $2, $3, 'accept', $4, $5, 'pending') RETURNING id",
                tid_miss, ch_miss["generation"], ch_miss["asst_id"], sealer.seal("缺卡"), f"approve_resume:88888:{tid_miss}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_miss, rid_miss)

            # 3) 跨线程错绑（绑定到另一个已完成线程的 accepted 审批卡！）
            tid_other, ch_other = await _mk_thread("R12-02 别线程来源", resume_pending=False)
            await c.execute("UPDATE chat_threads SET task_status = 'done', task_resume_decision = '' WHERE id = $1", tid_other)
            bi_other = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1202-other', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_other["run_id"], sealer.seal("别线程批准卡"),
            ))
            tid_xbind, ch_xbind = await _mk_thread("R12-02 跨线程错绑")
            rid_xbind = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, $3, $4, 'accept', $5, $6, 'pending') RETURNING id",
                bi_other, tid_xbind, ch_xbind["generation"], ch_xbind["asst_id"], sealer.seal("错绑"), f"approve_resume:{bi_other}:{tid_xbind}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_xbind, rid_xbind)

            # 4) 同线程同轮次明确拒绝卡
            tid_rej, ch_rej = await _mk_thread("R12-02 明确拒绝卡")
            bi_rej = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1202-rej', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'rejected', 'reject', now()) RETURNING id",
                ch_rej["run_id"], sealer.seal("拒绝卡"),
            ))
            rid_rej = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, $3, $4, 'accept', $5, $6, 'pending') RETURNING id",
                bi_rej, tid_rej, ch_rej["generation"], ch_rej["asst_id"], sealer.seal("拒绝卡"), f"approve_resume:{bi_rej}:{tid_rej}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_rej, rid_rej)

            # 5) 历史纯 pending 线程（无 butler_items 佐证）-> reconcile Step 1b 绝不再插 approval_item_id=0！
            tid_legacy_unproven, _ = await _mk_thread("R12-02 无证据历史pending", resume_pending=True)

            # 6) 唯一合法正例：同线程同轮次真实 accepted 审批卡！
            tid_good, ch_good = await _mk_thread("R12-02 唯一合法正例")
            bi_good = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1202-good', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_good["run_id"], sealer.seal("合法批准卡"),
            ))
            rid_good = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, $3, $4, 'accept', $5, $6, 'pending') RETURNING id",
                bi_good, tid_good, ch_good["generation"], ch_good["asst_id"], sealer.seal("合法批准卡"), f"approve_resume:{bi_good}:{tid_good}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_good, rid_good)

            # 直接核验 is_approval_item_decision_compatible() 对五类输入的返回值
            assert await task_reliability.is_approval_item_decision_compatible(c, 0, "accept", task_thread_id=tid_zero, origin_message_id=ch_zero["asst_id"]) is False
            assert await task_reliability.is_approval_item_decision_compatible(c, 88888, "accept", task_thread_id=tid_miss, origin_message_id=ch_miss["asst_id"]) is False
            assert await task_reliability.is_approval_item_decision_compatible(c, bi_other, "accept", task_thread_id=tid_xbind, origin_message_id=ch_xbind["asst_id"]) is False
            assert await task_reliability.is_approval_item_decision_compatible(c, bi_rej, "accept", task_thread_id=tid_rej, origin_message_id=ch_rej["asst_id"]) is False
            assert await task_reliability.is_approval_item_decision_compatible(c, bi_good, "accept", task_thread_id=tid_good, origin_message_id=ch_good["asst_id"]) is True

        launched_tids: list[int] = []

        async def _fake_start(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                launched_tids.append(int(tid))
                ch_n = await _insert_turn(lc, tid=int(tid), client_nonce=str(extra["client_nonce"]), author="system:task_handoff", asst_status="streaming")
                return SimpleNamespace(message_id=ch_n["asst_id"])

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start)
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)

        assert launched_tids == [tid_good], f"只有唯一合法正例允许启动，无卡/缺卡/错绑/拒绝均须 409 拦截! got={launched_tids}"
        async with pool.acquire() as c:
            for rid_bad in (rid_zero, rid_miss, rid_xbind, rid_rej):
                assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_bad)) == "failed_invalid"
            assert int(await c.fetchval("SELECT count(*) FROM task_approval_resumes WHERE approval_item_id = 0 AND status <> 'failed_invalid'")) == 0
            assert bool(await c.fetchval("SELECT task_resume_pending FROM chat_threads WHERE id = $1", tid_legacy_unproven)) is False

            # 验证 257 迁移自身同样对存量 item_id=0 / 缺卡 / 错绑卡隔离 failed_invalid 并保留合法正例！
            rid_mig_zero = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES (0, $1, $2, $3, 'accept', $4, $5, 'pending') RETURNING id",
                tid_other, ch_other["generation"], ch_other["asst_id"], sealer.seal("存量0"), f"approve_resume:0:{tid_other}:mig",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending = TRUE, task_resume_pending_id = $2 WHERE id = $1", tid_other, rid_mig_zero)
            await c.execute(mig_257_sql)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_mig_zero)) == "failed_invalid"
            assert bool(await c.fetchval("SELECT task_resume_pending FROM chat_threads WHERE id = $1", tid_other)) is False

        # ==================== R12-08: 跨任务 status 查询防串单 ====================
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"*"}))

        async with pool.acquire() as c:
            tid_a = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R12-08 任务A"),
            ))
            ch_a = await _insert_turn(c, tid=tid_a, client_nonce="r1208-a")
            eid_a = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_a, task_generation=1, launch_request_id="req-r1208-a",
                source_inbox_id=ch_a["inbox_id"], source_run_id=ch_a["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1208-a' WHERE id = $1", eid_a)

            tid_b = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R12-08 任务B"),
            ))
            ch_b = await _insert_turn(c, tid=tid_b, client_nonce="r1208-b")
            eid_b = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_b, task_generation=1, launch_request_id="req-r1208-b",
                source_inbox_id=ch_b["inbox_id"], source_run_id=ch_b["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_delivery", target_key="年轮",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1208-b' WHERE id = $1", eid_b)

        async def _offline_rpc(action: str, payload: dict[str, Any], **kw):
            raise RuntimeError("offline")

        monkeypatch.setattr(workshop_kettu, "rpc_call", _offline_rpc)

        # 1) 任务 A 上下文查询工坊 B -> 必须返回空 []，绝不串单返回任务 A 的失败执行器！
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": ch_a["inbox_id"], "chat_thread_id": tid_a, "run_id": ch_a["run_id"], "lane": "chat"},
        )
        res_a_on_b = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1208-b",
        )
        assert res_a_on_b["retryable_failed_executions"] == [], f"任务 A 查询工坊 B 绝不能串单: {res_a_on_b}"

        # 2) 任务 B 上下文查询工坊 B -> 精确返回任务 B 的 eid_b！
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": ch_b["inbox_id"], "chat_thread_id": tid_b, "run_id": ch_b["run_id"], "lane": "chat"},
        )
        res_b_on_b = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1208-b",
        )
        assert [x["execution_id"] for x in res_b_on_b["retryable_failed_executions"]] == [eid_b]

        # 3) Owner 直查工坊 B（无 turn_meta.task_id）-> 精确返回工坊 B 所属任务 B 的 eid_b！
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {})
        res_owner_on_b = await t3_workspace.nijika_t3_op(
            server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1208-b",
        )
        assert [x["execution_id"] for x in res_owner_on_b["retryable_failed_executions"]] == [eid_b]
        await _clean_db(pool, sealer)
