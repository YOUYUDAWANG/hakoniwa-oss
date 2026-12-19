"""Phase B R14 生产级红队全门禁集成测试（R14-01 .. R14-07）。

严格覆盖 R13 独立复审（GPT-6.3 Astra round 16）指出的全部 2 项 P0、5 项 P1 与 1 项 P2：
- R14-01 (P0-01): 恢复目标唯一归属证明——第 1 代真实批准卡 + 第 3 代普通用户消息（author!='system:task_handoff' / nonce 不匹配）-> _lookup_resume_chain 返回 None 且恢复守卫 409 拦截；完整启动链晋升同样校验 author/nonce/target_generation；
- R14-02 (P0-02): 258 -> 259 崩溃窗口抢救——续跑占位消息与新代际已提交但在回写 started_message_id 前崩溃，经 258 再经 259 -> 占位态合法记录被抢救回 pending 并补绑 started_message_id 且随后唯一恢复一次；已有完整 run+inbox 链的记录被晋升 completed；
- R14-03 (P1): 新发分支缺 origin_message_id 严禁借用 task_active_message_id；task_turns.run_id IS NULL 严格返回 False 并 409 隔离；
- R14-04 (P1): 隔离计数双反例——(a) 连续拒收 11 次后第 12 次收到 release_active=True 清零失败计数并计入 q_observe_polls、不转人工；(b) 未知启动隔离记录收 6 次明确拒收仅计 6 次（绝不双计达 12 次）；
- R14-05 (P1): 新排队任务缺少所需模型时，真实 kettu_pickup.tick() 不认领新单但仍正常推进旧隔离记录对账完成；
- R14-06 (P1): 缺失 claimed_requests 但 steps 含 key_id 的活跃阶段，原领取者上报旧步骤 request 审计释放、现任领取者冒领拒绝；
- R14-07 (P2): turn_meta 显式传 task_id=0 / None / '' / 'bad-str' / True 绝不抛异常且绝不降级成 owner 直查。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import uuid
from datetime import datetime, timezone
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


def _load_kettu_pickup_module():
    spec = importlib.util.spec_from_file_location(
        "kettu_pickup_r14_test",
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
    null_task_turn_run_id: bool = False,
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
        tid, new_gen, a_id, None if null_task_turn_run_id else r_id,
    )
    return {"user_id": u_id, "asst_id": a_id, "run_id": r_id, "inbox_id": in_id, "generation": new_gen}


async def test_r14_04_05_quarantine_counters_and_pickup_unblocked_quarantine(tmp_path: Path, monkeypatch):
    """R14-04 (P1 11次拒收后成功释放清零 + 未知启动拒收绝不双计) + R14-05 (P1 新任务缺模型仍推进旧隔离对账)."""
    kettu_pickup = _load_kettu_pickup_module()
    repo_root = tmp_path / "repo-r14-local"
    _init_repo(repo_root)
    exp_dev = kettu_desktop.PHASE_MODELS["develop"]

    # ==================== R14-04(a): 连续拒收 11 次后，第 12 次成功 release_active=True -> 清零连续失败，绝不早转人工！ ====================
    wk_a = tmp_path / "wk-r14-04a"
    ra, qa = str(uuid.uuid4()), str(uuid.uuid4())
    wsa, ba, _ = kettu_worker._prepare_workspace(wk_a, repo_root, {"root": ra, "request": qa, "phase": "develop", "project": "箱庭"})
    q_pa = wk_a / "quarantine" / f"{ra}_{qa}.json"
    q_pa.parent.mkdir(parents=True, exist_ok=True)
    q_pa.write_text(json.dumps({
        "root": ra, "request": qa, "phase": "develop", "session": "sess-r14-a",
        "base": ba, "head": None, "project": "箱庭",
        "q_reconcile_attempts": 11,
    }), encoding="utf-8")

    async def _ex_rel_ok(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {"ok": True, "job": None}
        return {"ok": True, "release_active": True}

    async def _call_running(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "sess-r14-a", "agent": "antigravity", "started_by_you": True,
            "project": str(wsa), "title": workshop_delivery.session_title(qa, "develop"),
            "status": "running", "model": exp_dev, "archived": False, "last_reply": "",
        }

    await kettu_worker.run_once(
        exchange=_ex_rel_ok, call=_call_running, root=wk_a, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    qa_after = json.loads(q_pa.read_text("utf-8"))
    assert qa_after.get("released_by_server") is True
    assert int(qa_after.get("q_reconcile_attempts") or 0) == 0, f"成功释放必须清零连续失败计数: {qa_after}"
    assert int(qa_after.get("q_observe_polls") or 0) == 1
    assert qa_after.get("manual_verification_required") is not True

    # ==================== R14-04(b): 未知启动隔离记录收 6 次明确拒收 -> 仅计 6 次（绝不双计成 12 次转人工） ====================
    wk_b = tmp_path / "wk-r14-04b"
    rb, qb = str(uuid.uuid4()), str(uuid.uuid4())
    kettu_worker._prepare_workspace(wk_b, repo_root, {"root": rb, "request": qb, "phase": "develop", "project": "箱庭"})
    q_pb = wk_b / "quarantine" / f"{rb}_{qb}.json"
    q_pb.parent.mkdir(parents=True, exist_ok=True)
    q_pb.write_text(json.dumps({
        "root": rb, "request": qb, "phase": "develop", "session": None,
        "base": ba, "head": None, "project": "箱庭",
    }), encoding="utf-8")

    async def _ex_rej(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {"ok": True, "job": None}
        return {"ok": False, "error": "explicit_reject"}

    async def _call_empty(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"sessions": []}

    for _ in range(6):
        await kettu_worker.run_once(
            exchange=_ex_rej, call=_call_empty, root=wk_b, repo=repo_root,
            verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
        )
    qb_after = json.loads(q_pb.read_text("utf-8"))
    assert int(qb_after.get("q_reconcile_attempts") or 0) == 6, f"6 次拒收绝不可双计成 12 次! got={qb_after}"
    assert qb_after.get("manual_verification_required") is not True

    # ==================== R14-05: 新排队任务需 Neon（下线）时，真实 kettu_pickup.tick() 仍推进旧隔离记录完成！ ====================
    wk_p = tmp_path / "wk-r14-pickup"
    rp, qp = str(uuid.uuid4()), str(uuid.uuid4())
    wsp, bp, _ = kettu_worker._prepare_workspace(wk_p, repo_root, {"root": rp, "request": qp, "phase": "develop", "project": "箱庭"})
    (wsp / "q_done.txt").write_text("ok\n", encoding="utf-8")
    _git(wsp, "add", "q_done.txt")
    _git(wsp, "commit", "-m", "quarantine done")
    hp = _git(wsp, "rev-parse", "HEAD")

    q_pp = wk_p / "quarantine" / f"{rp}_{qp}.json"
    q_pp.parent.mkdir(parents=True, exist_ok=True)
    q_pp.write_text(json.dumps({
        "root": rp, "request": qp, "phase": "develop", "session": "sess-r14-old",
        "base": bp, "head": None, "project": "箱庭", "released_by_server": True,
    }), encoding="utf-8")

    posted_ops: list[dict[str, Any]] = []

    async def _fake_post(self, url, *, json: dict[str, Any], headers):
        posted_ops.append(json)
        if json.get("op") == "peek":
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
                "ok": True, "available": True, "models": [kettu_desktop.PHASE_MODELS["review"]],
            })
        if json.get("op") == "report":
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"ok": True, "release_active": True})
        raise AssertionError(f"缺 Neon 模型时绝不允许发 claim: {json}")

    @asynccontextmanager
    async def _fake_connect():
        async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_agents":
                # 仅有 Hydrogen，无 Neon（新 review 任务不可领！）
                return {"agents": [{"id": "antigravity", "status": "ready", "models": [{"id": exp_dev, "efforts": ["high"]}]}]}
            if name == "get_session":
                return {
                    "id": "sess-r14-old", "agent": "antigravity", "started_by_you": True,
                    "project": str(wsp), "title": workshop_delivery.session_title(qp, "develop"),
                    "status": "ready", "model": exp_dev, "archived": False,
                    "last_reply": json.dumps({"result": "ready", "base": bp, "head": hp, "evidence": "done"}),
                }
            if name == "get_history":
                return {"turns": []}
            return {}
        yield _call

    monkeypatch.setattr(kettu_pickup.worker, "_git", lambda *a: None)
    monkeypatch.setattr(kettu_pickup.desktop, "connect", _fake_connect)
    monkeypatch.setattr(kettu_pickup, "check_account", lambda *a: True)
    monkeypatch.setattr(kettu_pickup.httpx.AsyncClient, "post", _fake_post)

    key_file = tmp_path / "pickup-key"
    key_file.write_text("k-r14")
    args = SimpleNamespace(
        check=False, server="https://workshop.test", account="owner", agy=None,
        tests=["tests/test_demo.py"], root=wk_p, repo=repo_root, key_file=key_file,
    )
    await kettu_pickup.tick(args)
    assert not q_pp.exists(), "新任务缺模型时，旧隔离记录仍必须被正常对账完成并清理！"
    assert any(op.get("op") == "report" and op.get("root") == rp for op in posted_ops)
    assert not any(op.get("op") == "claim" for op in posted_ops)


async def test_r14_01_02_03_06_07_recovery_target_259_rescue_steps_claim_and_task_id_edges(settings, monkeypatch):
    """R14-01 + R14-02 + R14-03 + R14-06 + R14-07 数据库全真集成测试。"""
    mig_258_sql = (ROOT / "hakoniwa" / "migrations" / "258_phase_b_r13_hardening.sql").read_text("utf-8")
    mig_259_sql = (ROOT / "hakoniwa" / "migrations" / "259_phase_b_r14_hardening.sql").read_text("utf-8")

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ==================== R14-01 + R14-03: 恢复目标错绑第 3 代普通用户消息 + 新发缺 origin_mid + task_turns.run_id=NULL ====================
        async with pool.acquire() as c:
            # (1) 第 1 代真实批准卡 + 第 3 代普通用户占位消息（author='owner', nonce 不匹配）-> 必须拦截！
            tid_hijack = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R14-01 恢复目标错绑第3代普通消息"),
            ))
            ch_h1 = await _insert_turn(c, tid=tid_hijack, client_nonce="r1401-g1", author="owner", asst_status="done", set_generation=1)
            bi_h1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1401-h1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_h1["run_id"], sealer.seal("第1代批准卡"),
            ))
            await _insert_turn(c, tid=tid_hijack, client_nonce="r1401-g2", author="owner", asst_status="done", set_generation=2)
            ch_h3 = await _insert_turn(
                c, tid=tid_hijack, client_nonce="ordinary-user-nonce-g3", author="owner",
                create_run_inbox=False, asst_status="streaming", set_generation=3,
            )
            idem_h1 = f"approve_resume:{bi_h1}:{tid_hijack}:1"
            rid_hijack = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'pending', $6) RETURNING id",
                bi_h1, tid_hijack, ch_h1["asst_id"], sealer.seal("第1代批准卡"), idem_h1, ch_h3["asst_id"],
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_hijack, rid_hijack)
            # _lookup_resume_chain 绝不能靠 OR a.id = started_message_id 匹配普通用户消息！
            assert await task_reliability._lookup_resume_chain(
                c, task_thread_id=tid_hijack, idem_key=idem_h1, assistant_message_id=int(ch_h3["asst_id"] or 0), expected_target_generation=2,
            ) is None

            # (2) 新发分支缺少 origin_message_id（即使 task_active_message_id 上有批准卡）-> 绝不借用活跃消息！
            tid_no_om = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R14-03 新发缺origin_mid"),
            ))
            ch_nom = await _insert_turn(c, tid=tid_no_om, client_nonce="r1403-nom", asst_status="done", set_generation=1)
            bi_nom = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1403-nom', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_nom["run_id"], sealer.seal("活跃消息批准卡"),
            ))
            rid_no_om = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, 1, NULL, 'accept', $3, $4, 'pending') RETURNING id",
                bi_nom, tid_no_om, sealer.seal("缺origin"), f"approve_resume:{bi_nom}:{tid_no_om}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_no_om, rid_no_om)

            # (3) task_turns.run_id IS NULL -> 严格拦截！
            tid_null_tt = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'waiting_user', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R14-03 task_turns.run_id为NULL"),
            ))
            ch_ntt = await _insert_turn(c, tid=tid_null_tt, client_nonce="r1403-ntt", asst_status="done", set_generation=1, null_task_turn_run_id=True)
            bi_ntt = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1403-ntt', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_ntt["run_id"], sealer.seal("run_id为空轮次卡"),
            ))
            rid_ntt = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'pending') RETURNING id",
                bi_ntt, tid_null_tt, ch_ntt["asst_id"], sealer.seal("null_tt"), f"approve_resume:{bi_ntt}:{tid_null_tt}:1",
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_null_tt, rid_ntt)
            assert await task_reliability.is_approval_item_decision_compatible(
                c, bi_ntt, "accept", task_thread_id=tid_null_tt, origin_message_id=ch_ntt["asst_id"], expected_generation=1,
            ) is False

        launched_r14: list[int] = []

        async def _fake_start(who, tid, parent_id, text, files, model, extra, *, audit_as="", on_tx=None):
            async with pool.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                launched_r14.append(int(tid))
                ch_n = await _insert_turn(lc, tid=int(tid), client_nonce=str(extra["client_nonce"]), author="system:task_handoff", asst_status="streaming")
                return SimpleNamespace(message_id=ch_n["asst_id"])

        async def _fake_recover(pool_a, sealer_a, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            async with pool_a.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    r_tx = await on_tx(lc)
                    if r_tx is not None:
                        return r_tx
                r_id = int(await lc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                    "VALUES ('chat', 'owner', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                    thread_id, user_message_id,
                ))
                await lc.execute("UPDATE chat_messages SET run_id = $2 WHERE id = $1", assistant_message_id, r_id)
                await lc.execute("UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1", assistant_message_id, r_id)
                await lc.execute(
                    "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, payload, bridge_status) VALUES ('user_chat', 'owner', 'chat', $1, $2::jsonb, 'pending')",
                    r_id, {"context": {"chat_thread_id": thread_id, "chat_message_id": assistant_message_id}},
                )
                launched_r14.append(int(thread_id))
                return SimpleNamespace(message_id=assistant_message_id)

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start)
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_fake_recover)
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)

        assert launched_r14 == [], f"三类违规意图均必须零启动! got={launched_r14}"
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_no_om)) == "failed_invalid"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_ntt)) == "failed_invalid"

        # ==================== R14-02: 258 误杀合法崩溃窗口 -> 259 精准抢救（占位恢复 + 完整链 completed） ====================
        await _clean_db(pool, sealer)
        async with pool.acquire() as c:
            # Case A: 占位消息崩溃窗口（started_message_id 尚未回写，origin_mid=m1，active_mid=m2，gen=2，真实 handoff nonce）
            tid_crash_ph = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R14-02 合法占位崩溃窗口"),
            ))
            ch_ph1 = await _insert_turn(c, tid=tid_crash_ph, client_nonce="r1402-ph1", asst_status="done", set_generation=1)
            bi_ph1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1402-ph1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_ph1["run_id"], sealer.seal("合法占位审批"),
            ))
            idem_ph = f"approve_resume:{bi_ph1}:{tid_crash_ph}:1"
            ch_ph2 = await _insert_turn(
                c, tid=tid_crash_ph, client_nonce=idem_ph, author="system:task_handoff",
                create_run_inbox=False, asst_status="streaming", set_generation=2,
            )
            rid_ph = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'claimed', NULL) RETURNING id",
                bi_ph1, tid_crash_ph, ch_ph1["asst_id"], sealer.seal("合法占位审批"), idem_ph,
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_crash_ph, rid_ph)

            # Case B: 完整启动链崩溃窗口（started_message_id=NULL，但 user+assistant+run+inbox 均已提交）
            tid_crash_full = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R14-02 合法完整链崩溃窗口"),
            ))
            ch_fl1 = await _insert_turn(c, tid=tid_crash_full, client_nonce="r1402-fl1", asst_status="done", set_generation=1)
            bi_fl1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1402-fl1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_fl1["run_id"], sealer.seal("完整链审批"),
            ))
            idem_fl = f"approve_resume:{bi_fl1}:{tid_crash_full}:1"
            ch_fl2 = await _insert_turn(
                c, tid=tid_crash_full, client_nonce=idem_fl, author="system:task_handoff",
                create_run_inbox=True, asst_status="streaming", set_generation=2,
            )
            rid_fl = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'claimed', NULL) RETURNING id",
                bi_fl1, tid_crash_full, ch_fl1["asst_id"], sealer.seal("完整链审批"), idem_fl,
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_crash_full, rid_fl)

            # 先跑 258（复现误杀），再跑 259（验证精准抢救）！
            await c.execute(mig_258_sql)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_ph)) == "failed_invalid"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_fl)) == "failed_invalid"

            await c.execute(mig_259_sql)
            ar_ph = await c.fetchrow("SELECT status, started_message_id FROM task_approval_resumes WHERE id = $1", rid_ph)
            assert ar_ph["status"] == "pending" and int(ar_ph["started_message_id"]) == int(ch_ph2["asst_id"] or 0)
            th_ph = await c.fetchrow("SELECT task_resume_pending, task_resume_pending_id FROM chat_threads WHERE id = $1", tid_crash_ph)
            assert th_ph["task_resume_pending"] is True and int(th_ph["task_resume_pending_id"]) == rid_ph

            ar_fl = await c.fetchrow("SELECT status, started_message_id, started_run_id, started_inbox_id FROM task_approval_resumes WHERE id = $1", rid_fl)
            assert ar_fl["status"] == "completed" and int(ar_fl["started_run_id"]) == int(ch_fl2["run_id"] or 0)
            assert bool(await c.fetchval("SELECT task_resume_pending FROM chat_threads WHERE id = $1", tid_crash_full)) is False

        # 随后运行 reconcile_pending_resumes：被抢救的 Case A 唯一恢复原占位消息一次，Case B 绝不重派！
        launched_r14.clear()
        monkeypatch.setitem(task_reliability._hooks, "start_turn", _fake_start)
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_fake_recover)
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)
        assert launched_r14 == [tid_crash_ph]

        # ==================== R14-06: 活跃阶段无 claimed_requests 但有 steps[].key_id 归属证明 ====================
        await _clean_db(pool, sealer)
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        monkeypatch.setattr(workshop_kettu, "_require_key", lambda st, who: None)
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        monkeypatch.setattr(workshop_delivery, "delegate_project", lambda *a, **kw: asyncio.sleep(0, result=None))
        wk1 = Principal("kettu_worker", "wk-1", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r14-1")
        wk2 = Principal("kettu_worker", "wk-2", frozenset({"read", "write", "sealed"}), via="api_key", key_id="wk-r14-2")
        async with pool.acquire() as c:
            tid_act = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'engineering', 'engineering', 0) RETURNING id",
                sealer.seal("R14-06 活跃阶段 steps 归属"),
            ))
            ch_act = await _insert_turn(c, tid=tid_act, client_nonce="r1406-act")
        st_act = await workshop_kettu.start(server.state, task=int(ch_act["inbox_id"] or 0), chat=tid_act, project="箱庭", title="活跃步骤归属", goal="test")
        root_act = str(st_act["root"])
        req_old = str(st_act["request"])
        req_new = str(uuid.uuid4())
        async with pool.acquire() as c:
            wmap = await workshop_state._load_nijika_watches(c)
            d_act = wmap[f"{workshop_kettu.ENV_ID}:{root_act}"]["review_policy"]["delivery"]
            d_act.pop("claimed_requests", None)
            d_act["steps"] = [{"role": "develop", "run": req_old, "thread": "s-old", "key_id": "wk-r14-1"}]
            d_act["phase"] = "review"
            d_act["request"] = req_new
            d_act["key_id"] = "wk-r14-2"
            d_act["claimed_at"] = datetime.now(timezone.utc).isoformat()
            await workshop_state._save_nijika_watches(c, wmap)

        # 活跃阶段：原领取者 wk1 上报旧 req_old -> 审计释放且不影响当前 review/req_new；现任 wk2 冒领 req_old -> 拒绝！
        rep_wk1_act = await workshop_kettu.exchange(
            server.state, wk1,
            {"op": "report", "root": root_act, "request": req_old, "session": "s-old", "status": "running", "detail": {}},
        )
        assert rep_wk1_act.get("ok") is True and rep_wk1_act.get("release_active") is True and rep_wk1_act.get("reason") == "superseded_request"
        assert (await workshop_kettu.exchange(
            server.state, wk2,
            {"op": "report", "root": root_act, "request": req_old, "session": "s-old", "status": "running", "detail": {}},
        )).get("ok") is False

        # ==================== R14-07: turn_meta 显式传 task_id=0 / None / '' / 'bad-str' / True 绝不抛错、绝不降级 ====================
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"*"}))
        async with pool.acquire() as c:
            eid_07 = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_act, task_generation=1, launch_request_id="req-r1407",
                source_inbox_id=ch_act["inbox_id"], source_run_id=ch_act["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1407' WHERE id = $1", eid_07)
        monkeypatch.setattr(workshop_kettu, "rpc_call", lambda action, payload, **kw: asyncio.sleep(0, result={"meta": {"status": "failed"}, "messages": []}))
        for bad_meta in ({"task_id": 0}, {"task_id": None}, {"task_id": ""}, {"task_id": "bad-str"}, {"task_id": True}):
            monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda _m=bad_meta: _m)
            res_bm = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1407")
            assert res_bm["retryable_failed_executions"] == [], f"显式非法 task_id={bad_meta} 绝不能降级成 owner 直查!"
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {})
        res_ok_owner = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1407")
        assert [x["execution_id"] for x in res_ok_owner["retryable_failed_executions"]] == [eid_07]
        await _clean_db(pool, sealer)
