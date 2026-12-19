"""Phase B R15 生产级红队全门禁集成测试（R15-01 .. R15-06）。

严格覆盖 R14 独立复审（GPT-6.3 Astra round 17）指出的全部 2 项 P0、4 项 P1 与 1 项 P2：
- R15-01 (P0-01 + P1 attempts): 分开升级路径 `258 -> 启动清理把空占位标 stopped -> 259 -> 260`（含第 3 次认领崩溃 attempts=3）-> 无用户停止意图时 260 精准恢复占位为 streaming、意图为 pending 且重置 attempts=0，随后唯一恢复不早 exhausted；存在用户停止意图对照线程绝不复活；
- R15-02 (P0-02): 目标轮次 run 归属冲突——(a) `a.run_id=NULL` 但 `tt.run_id=102`；(b) `a.run_id` 指向他线程 run 但 `tt.run_id=102` -> `_lookup_resume_chain` 均返回 None、运行期绝不恢复/晋升、260 Step 3 隔离为 `target_turn_run_conflict`；
- R15-03 (P1 禁误停未核实消息): `message_created` 的 `started_message_id` 错指普通用户流式消息 -> 取消换代时绝不把该普通消息误标 stopped；
- R15-04 (P1 隔离普通 running 成功清零): 隔离记录连续拒收 11 次后收到普通 `ok=True` `running` 回应 -> `q_reconcile_attempts` 清零，再拒收 1 次仅计 1（不提前转人工）；
- R15-05 (P1 pickup 模型超时仍推进旧隔离 + 账号失败严格分离): `list_agents` 超时时 `kettu_pickup.tick()` 仍推进旧隔离完成；账号核验失败时严格抛错不混入缺模型分支；
- R15-06 (P2 BIGINT/Unicode 边界): `task_id="²"`、`"9"*5000`、`2**63`、`-5` 零异常且返回 `[]`。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import uuid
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
    plain_chat,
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
        "kettu_pickup_r15_test",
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


async def test_r15_04_05_normal_running_reset_and_pickup_timeout_vs_account_fail(tmp_path: Path, monkeypatch):
    """R15-04 (P1 普通 running 回应清零失败计数) + R15-05 (P1 模型超时仍推进旧隔离 + 账号失败严格分离)."""
    kettu_pickup = _load_kettu_pickup_module()
    repo_root = tmp_path / "repo-r15"
    _init_repo(repo_root)
    exp_dev = kettu_desktop.PHASE_MODELS["develop"]

    # ==================== R15-04: 连续拒收 11 次后普通 ok=True running 清零，再拒收 1 次仅计 1 ====================
    wk_4 = tmp_path / "wk-r15-04"
    r4, q4 = str(uuid.uuid4()), str(uuid.uuid4())
    ws4, b4, _ = kettu_worker._prepare_workspace(wk_4, repo_root, {"root": r4, "request": q4, "phase": "develop", "project": "箱庭"})
    q_p4 = wk_4 / "quarantine" / f"{r4}_{q4}.json"
    q_p4.parent.mkdir(parents=True, exist_ok=True)
    q_p4.write_text(json.dumps({
        "root": r4, "request": q4, "phase": "develop", "session": "sess-r15-4",
        "base": b4, "head": None, "project": "箱庭",
        "q_reconcile_attempts": 11,
    }), encoding="utf-8")

    reply_mode = "ok"

    async def _ex_4(body: dict[str, Any]) -> dict[str, Any]:
        if body.get("op") == "claim":
            return {"ok": True, "job": None}
        if reply_mode == "ok":
            return {"ok": True}
        return {"ok": False, "error": "later_reject"}

    async def _call_4(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "sess-r15-4", "agent": "antigravity", "started_by_you": True,
            "project": str(ws4), "title": workshop_delivery.session_title(q4, "develop"),
            "status": "running", "model": exp_dev, "archived": False, "last_reply": "",
        }

    # Tick 1: 普通 ok=True running -> 必须清零 q_reconcile_attempts！
    await kettu_worker.run_once(
        exchange=_ex_4, call=_call_4, root=wk_4, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    d1 = json.loads(q_p4.read_text("utf-8"))
    assert int(d1.get("q_reconcile_attempts") or 0) == 0 and d1.get("manual_verification_required") is not True

    # Tick 2: 再遇一次拒收 -> 仅计 1，绝不立刻转人工！
    reply_mode = "reject"
    await kettu_worker.run_once(
        exchange=_ex_4, call=_call_4, root=wk_4, repo=repo_root,
        verify=("true",), verify_blue=lambda: asyncio.sleep(0, result=True), repos={"箱庭": repo_root},
    )
    d2 = json.loads(q_p4.read_text("utf-8"))
    assert int(d2.get("q_reconcile_attempts") or 0) == 1 and d2.get("manual_verification_required") is not True

    # ==================== R15-05: list_agents 超时仍推进旧隔离 + 账号校验失败严格抛错分离 ====================
    wk_5 = tmp_path / "wk-r15-05"
    r5, q5 = str(uuid.uuid4()), str(uuid.uuid4())
    ws5, b5, _ = kettu_worker._prepare_workspace(wk_5, repo_root, {"root": r5, "request": q5, "phase": "develop", "project": "箱庭"})
    (ws5 / "r15.txt").write_text("ok\n", encoding="utf-8")
    _git(ws5, "add", "r15.txt")
    _git(ws5, "commit", "-m", "r15 done")
    h5 = _git(ws5, "rev-parse", "HEAD")

    q_p5 = wk_5 / "quarantine" / f"{r5}_{q5}.json"
    q_p5.parent.mkdir(parents=True, exist_ok=True)
    q_p5.write_text(json.dumps({
        "root": r5, "request": q5, "phase": "develop", "session": "sess-r15-old",
        "base": b5, "head": None, "project": "箱庭", "released_by_server": True,
    }), encoding="utf-8")

    async def _fake_post(self, url, *, json: dict[str, Any], headers):
        if json.get("op") == "peek":
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"ok": True, "available": True, "models": [exp_dev]})
        if json.get("op") == "report":
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"ok": True, "release_active": True})
        raise AssertionError(f"模型超时或账号失败绝不允许发 claim: {json}")

    @asynccontextmanager
    async def _fake_connect_timeout():
        async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "list_agents":
                raise TimeoutError("list_agents timed out")
            if name == "get_session":
                return {
                    "id": "sess-r15-old", "agent": "antigravity", "started_by_you": True,
                    "project": str(ws5), "title": workshop_delivery.session_title(q5, "develop"),
                    "status": "ready", "model": exp_dev, "archived": False,
                    "last_reply": json.dumps({"result": "ready", "base": b5, "head": h5, "evidence": "done"}),
                }
            return {"turns": []}
        yield _call

    monkeypatch.setattr(kettu_pickup.worker, "_git", lambda *a: None)
    monkeypatch.setattr(kettu_pickup.desktop, "connect", _fake_connect_timeout)
    monkeypatch.setattr(kettu_pickup.httpx.AsyncClient, "post", _fake_post)

    key_file = tmp_path / "pickup-key"
    key_file.write_text("k-r15")
    args = SimpleNamespace(
        check=False, server="https://workshop.test", account="owner", agy=None,
        tests=["tests/test_demo.py"], root=wk_5, repo=repo_root, key_file=key_file,
    )

    # (a) 账号核验失败 -> 严格抛错（不混入缺模型分支）
    monkeypatch.setattr(kettu_pickup, "check_account", lambda *a: False)
    with pytest.raises(RuntimeError, match="无法核实本机账号"):
        await kettu_pickup.tick(args)
    assert q_p5.exists()

    # (b) 账号通过 + list_agents 超时 -> 不发 claim，但仍正常推进旧隔离对账完成！
    monkeypatch.setattr(kettu_pickup, "check_account", lambda *a: True)
    await kettu_pickup.tick(args)
    assert not q_p5.exists(), "list_agents 超时绝不能阻断旧隔离记录对账！"


async def test_r15_01_02_03_06_separate_upgrade_rescue_run_conflict_no_wrong_stop_and_bigint_task_id(settings, monkeypatch):
    """R15-01 + R15-02 + R15-03 + R15-06 数据库全真集成测试。"""
    mig_258_sql = (ROOT / "hakoniwa" / "migrations" / "258_phase_b_r13_hardening.sql").read_text("utf-8")
    mig_259_sql = (ROOT / "hakoniwa" / "migrations" / "259_phase_b_r14_hardening.sql").read_text("utf-8")
    mig_260_sql = (ROOT / "hakoniwa" / "migrations" / "260_phase_b_r15_hardening.sql").read_text("utf-8")

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ==================== R15-01: 分开升级 258 -> 真实启动清理 -> 259 -> 260（含第 3 次认领崩溃 attempts=3） ====================
        async with pool.acquire() as c:
            # (1) 合法占位崩溃（attempts=3，无用户停止意图）
            tid_sep = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R15-01 分开升级合法占位"),
            ))
            ch_s1 = await _insert_turn(c, tid=tid_sep, client_nonce="r1501-s1", asst_status="done", set_generation=1)
            bi_s1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1501-s1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_s1["run_id"], sealer.seal("分开升级审批"),
            ))
            idem_s = f"approve_resume:{bi_s1}:{tid_sep}:1"
            ch_s2 = await _insert_turn(
                c, tid=tid_sep, client_nonce=idem_s, author="system:task_handoff",
                create_run_inbox=False, asst_status="streaming", set_generation=2,
            )
            rid_sep = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, attempts, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'claimed', 3, NULL) RETURNING id",
                bi_s1, tid_sep, ch_s1["asst_id"], sealer.seal("分开升级审批"), idem_s,
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_sep, rid_sep)

            # (2) 对照：有明确用户停止意图（task_stop_requested_at IS NOT NULL）-> 260 绝不复活！
            tid_ustop = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision, task_stop_requested_at) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept', now()) RETURNING id",
                sealer.seal("R15-01 用户已停对照"),
            ))
            ch_u1 = await _insert_turn(c, tid=tid_ustop, client_nonce="r1501-u1", asst_status="done", set_generation=1)
            bi_u1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1501-u1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_u1["run_id"], sealer.seal("已停审批"),
            ))
            idem_u = f"approve_resume:{bi_u1}:{tid_ustop}:1"
            await _insert_turn(
                c, tid=tid_ustop, client_nonce=idem_u, author="system:task_handoff",
                create_run_inbox=False, asst_status="streaming", set_generation=2,
            )
            rid_ustop = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, attempts, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'claimed', 1, NULL) RETURNING id",
                bi_u1, tid_ustop, ch_u1["asst_id"], sealer.seal("已停审批"), idem_u,
            ))
            await c.execute("UPDATE chat_threads SET task_resume_pending_id = $2 WHERE id = $1", tid_ustop, rid_ustop)

            # 1) 执行 258（误隔离）
            await c.execute(mig_258_sql)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_sep)) == "failed_invalid"

        # 2) 运行真实 R13 进程重启启动清理 plain_chat.startup() -> 把未豁免空占位消息标 stopped！
        await plain_chat.startup(pool)
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_s2["asst_id"])) == "stopped"
            # 3) 随后升级执行 259 -> 260
            await c.execute(mig_259_sql)
            await c.execute(mig_260_sql)
            # 验证 (1) 被精准恢复且 attempts 重置为 0，(2) 用户已停对照保持 failed_invalid 绝不复活！
            assert str(await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_s2["asst_id"])) == "streaming"
            ar_s = await c.fetchrow("SELECT status, attempts, started_message_id FROM task_approval_resumes WHERE id = $1", rid_sep)
            assert ar_s["status"] == "pending" and int(ar_s["attempts"]) == 0 and int(ar_s["started_message_id"]) == int(ch_s2["asst_id"] or 0)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_ustop)) == "failed_invalid"

        # 验证恢复后能正常唯一续跑一次（绝不立刻 exhausted！）
        recovered_tids: list[int] = []

        async def _ok_recover(pool_a, sealer_a, *, who, thread_id, user_message_id, assistant_message_id, extra, on_tx=None):
            async with pool_a.acquire() as lc, lc.transaction():
                if on_tx is not None:
                    g = await on_tx(lc)
                    if g is not None:
                        return g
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
                recovered_tids.append(int(thread_id))
                return SimpleNamespace(message_id=assistant_message_id)

        orig_st = task_reliability._hooks.get("start_turn")
        monkeypatch.setitem(task_reliability._hooks, "start_turn", lambda *a, **kw: asyncio.sleep(0, result=None))
        try:
            await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0, recover_launch_fn=_ok_recover)
        finally:
            monkeypatch.setitem(task_reliability._hooks, "start_turn", orig_st)
        assert recovered_tids == [tid_sep]

        # ==================== R15-02 + R15-03: 目标轮次 run 冲突拦截 + message_created 取消绝不误停普通消息 ====================
        await _clean_db(pool, sealer)
        async with pool.acquire() as c:
            # 另一线程的合法 run（用于构造跨线程 run 冲突）
            tid_alien = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'done', 'general', 'general', 0) RETURNING id",
                sealer.seal("R15-02 他线程"),
            ))
            ch_alien = await _insert_turn(c, tid=tid_alien, client_nonce="r1502-alien")

            # 冲突 A: a.run_id=NULL 但 task_turns.run_id=ch_alien.run_id -> 绝不允许恢复！
            tid_ca = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R15-02 冲突A"),
            ))
            ch_ca1 = await _insert_turn(c, tid=tid_ca, client_nonce="r1502-ca1", asst_status="done", set_generation=1)
            bi_ca1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1502-ca1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_ca1["run_id"], sealer.seal("A卡"),
            ))
            idem_ca = f"approve_resume:{bi_ca1}:{tid_ca}:1"
            ch_ca2 = await _insert_turn(c, tid=tid_ca, client_nonce=idem_ca, author="system:task_handoff", create_run_inbox=False, asst_status="streaming", set_generation=2)
            await c.execute("UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1", ch_ca2["asst_id"], ch_alien["run_id"])
            rid_ca = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'pending', $6) RETURNING id",
                bi_ca1, tid_ca, ch_ca1["asst_id"], sealer.seal("A卡"), idem_ca, ch_ca2["asst_id"],
            ))
            assert await task_reliability._lookup_resume_chain(
                c, task_thread_id=tid_ca, idem_key=idem_ca, assistant_message_id=int(ch_ca2["asst_id"] or 0), expected_target_generation=2,
            ) is None

            # 冲突 B: a.run_id=ch_alien.run_id（他线程 run）但 task_turns.run_id=ch_ca1.run_id -> 绝不认定完整启动链！
            tid_cb = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation, task_resume_pending, task_resume_decision) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0, TRUE, 'accept') RETURNING id",
                sealer.seal("R15-02 冲突B"),
            ))
            ch_cb1 = await _insert_turn(c, tid=tid_cb, client_nonce="r1502-cb1", asst_status="done", set_generation=1)
            bi_cb1 = int(await c.fetchval(
                "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                "VALUES ($1, 'k-r1502-cb1', 'suggested', 'mail_send', $2, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                ch_cb1["run_id"], sealer.seal("B卡"),
            ))
            idem_cb = f"approve_resume:{bi_cb1}:{tid_cb}:1"
            ch_cb2 = await _insert_turn(c, tid=tid_cb, client_nonce=idem_cb, author="system:task_handoff", create_run_inbox=False, asst_status="streaming", set_generation=2)
            await c.execute("UPDATE chat_messages SET run_id = $2 WHERE id = $1", ch_cb2["asst_id"], ch_alien["run_id"])
            await c.execute("UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1", ch_cb2["asst_id"], ch_cb1["run_id"])
            rid_cb = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES ($1, $2, 1, $3, 'accept', $4, $5, 'pending', $6) RETURNING id",
                bi_cb1, tid_cb, ch_cb1["asst_id"], sealer.seal("B卡"), idem_cb, ch_cb2["asst_id"],
            ))
            assert await task_reliability._lookup_resume_chain(
                c, task_thread_id=tid_cb, idem_key=idem_cb, assistant_message_id=int(ch_cb2["asst_id"] or 0), expected_target_generation=2,
            ) is None

            # 260 Step 3 直接隔离两类 run 冲突！
            await c.execute(mig_260_sql)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_ca)) == "failed_invalid"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_cb)) == "failed_invalid"

            # R15-03: message_created 的 started_message_id 错指普通用户流式消息 -> 取消时绝不能误停普通消息！
            tid_mc = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                sealer.seal("R15-03 禁误停普通消息"),
            ))
            ch_ord = await _insert_turn(c, tid=tid_mc, client_nonce="ord-user-msg", author="owner", create_run_inbox=False, asst_status="streaming", set_generation=1)
            await _insert_turn(c, tid=tid_mc, client_nonce="newer-turn", author="owner", create_run_inbox=True, asst_status="done", set_generation=2)
            rid_mc = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id) "
                "VALUES (1, $1, 1, $2, 'accept', $3, $4, 'message_created', $5) RETURNING id",
                tid_mc, ch_ord["asst_id"], sealer.seal("错指"), f"approve_resume:1:{tid_mc}:1", ch_ord["asst_id"],
            ))
        await task_reliability.reconcile_pending_resumes(pool, sealer, min_age_seconds=0)
        async with pool.acquire() as c:
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_mc)) == "cancelled"
            assert str(await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_ord["asst_id"])) == "streaming", "绝不能误停未核实的普通用户流式消息!"

        # ==================== R15-06: task_id Unicode 上标 "²"、5000 位数字串、超出 BIGINT 整数零异常且返回 [] ====================
        monkeypatch.setattr(server.state.settings, "workshop_kettu_enabled", True, raising=False)
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"*"}))
        async with pool.acquire() as c:
            eid_bg = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_alien, task_generation=1, launch_request_id="req-r1506",
                source_inbox_id=ch_alien["inbox_id"], source_run_id=ch_alien["run_id"],
                environment_id="kettu-studio", execution_kind="kettu_direct", target_key="箱庭",
            )
            await c.execute("UPDATE task_executions SET execution_status = 'failed', workshop_thread_id = 'ws-r1506' WHERE id = $1", eid_bg)
        monkeypatch.setattr(workshop_kettu, "rpc_call", lambda action, payload, **kw: asyncio.sleep(0, result={"meta": {"status": "failed"}, "messages": []}))
        for crazy_tid in ("²", "9" * 5000, 2**63, -5, "9223372036854775808"):
            monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda _v=crazy_tid: {"task_id": _v})
            res_c = await t3_workspace.nijika_t3_op(server.state, owner_who, op="status", environment="kettu-studio", thread_id="kettu-studio:ws-r1506")
            assert res_c["retryable_failed_executions"] == []
        await _clean_db(pool, sealer)
