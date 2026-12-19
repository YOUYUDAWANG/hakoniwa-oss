"""Phase B R16 生产级红队全门禁集成测试（R16-01 .. R16-07）。

严格覆盖 R15 独立复审（GPT-6.3 Astra round 18）指出的全部 3 项 P0、3 项 P1 与 1 项 P2：
- R16-01 (P0-01 真实生产归属闭环): 用户先在任务次对话发本人补充消息 u_10（author=''），随后审批续跑通过真实 agent_chat._start_nijika -> chat_bridge_runtime -> persona_runtime 发出交接消息 u_20（task_handoff=True）-> 写入 butler_runs.origin_message_id == u_20（绝非 u_10！），且 _lookup_resume_chain() 完整通过；
- R16-02 (P0-02 NULL 归属严格拒绝 + 261 审计 completed 错链): br.origin_thread_id=NULL 或 br.origin_message_id=NULL 时 _lookup_resume_chain() 返回 None，且 261 用 IS DISTINCT FROM 把活跃态及历史被 259 误晋升的 completed 错链全部隔离为 failed_invalid ('target_turn_run_conflict')；
- R16-03 (P0-03 停止终态保护): 仅有 task_status='stopped' 或仅有 task_chat_outcome='stopped' 的线程经 260/261 绝不被重新打开成 running；
- R16-04 (P1 占位停止核验代际与 run_id): _stop_verified_handoff_placeholder() 在同 nonce 但代际不匹配或 task_turns.run_id 非空时绝不标停目标消息；
- R16-05 (P1 261 补偿 exhausted 合法占位): R14 期间因第 3 次认领崩溃被标为 exhausted 的合法未启动空占位经 261 恢复为 pending 且重置 attempts=0；
- R16-06 (P1 active.json 存在时仍按账号核验控制隔离对账): kettu_pickup.tick() 在 active.json 存在但 check_account=False 时仅检查已有 active.json，绝不伴随触发隔离对账；
- R16-07 (P2 MCP 上游 _bind_bridge_meta 安全解析): 携带 bridge_task_id='²' / '9'*5000 / '--5' / 2**63 零 ValueError 异常，且显式设置 task_id=None 防降级。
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
    http_core,
    kettu_desktop,
    kettu_worker,
    mcp_tools,
    nijika_bridge,
    persona_runtime,
    plain_chat,
    proactivity_policy,
    server,
    task_reliability,
    workshop_delivery,
    workshop_kettu,
    workshop_state,
)
from hakoniwa import agent_chat
from starlette.requests import Request
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_kettu_worker import _init_repo
from test_plain_chat import Gateway, running

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[1]


def _load_kettu_pickup_module():
    spec = importlib.util.spec_from_file_location(
        "kettu_pickup_r16_test",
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
    author: str = "",
    create_run_inbox: bool = True,
    asst_status: str = "done",
    set_generation: int | None = None,
    sealer: Sealer | None = None,
    text: str = "hello",
) -> dict[str, int | None]:
    parts_val = sealer.seal(json.dumps([{"type": "text", "text": text}], ensure_ascii=False)) if sealer is not None else ""
    u_id = int(
        await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, author, client_nonce) "
            "VALUES ($1, 'user', 'user', $2, 'done', $3, $4) RETURNING id",
            tid, parts_val, author, client_nonce,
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


async def test_r16_06_07_active_account_gates_quarantine_and_mcp_bind_safe_bigint(tmp_path: Path, monkeypatch):
    """R16-06 (active.json 存在且账号校验失败时不执行隔离对账) + R16-07 (MCP _bind_bridge_meta 安全 BIGINT 解析)."""
    kettu_pickup = _load_kettu_pickup_module()
    repo_root = tmp_path / "repo-r16"
    _init_repo(repo_root)
    wk_dir = tmp_path / "wk-r16"
    exp_dev = kettu_desktop.PHASE_MODELS["develop"]

    ra, qa = str(uuid.uuid4()), str(uuid.uuid4())
    rq, qq = str(uuid.uuid4()), str(uuid.uuid4())
    wsa, ba, _ = kettu_worker._prepare_workspace(wk_dir, repo_root, {"root": ra, "request": qa, "phase": "develop", "project": "箱庭"})
    kettu_worker._prepare_workspace(wk_dir, repo_root, {"root": rq, "request": qq, "phase": "develop", "project": "箱庭"})

    (wk_dir / "active.json").write_text(json.dumps({
        "root": ra, "request": qa, "phase": "develop", "session": "sess-act-r16",
        "base": ba, "head": None, "project": "箱庭",
    }), encoding="utf-8")
    q_file = wk_dir / "quarantine" / f"{rq}_{qq}.json"
    q_file.parent.mkdir(parents=True, exist_ok=True)
    q_file.write_text(json.dumps({
        "root": rq, "request": qq, "phase": "develop", "session": None,
        "base": ba, "head": None, "project": "箱庭",
    }), encoding="utf-8")

    reported_roots: list[str] = []

    async def _fake_post(self, url, *, json: dict[str, Any], headers):
        reported_roots.append(str(json.get("root") or ""))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"ok": True})

    @asynccontextmanager
    async def _fake_connect():
        async def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "get_session":
                return {
                    "id": "sess-act-r16", "agent": "antigravity", "started_by_you": True,
                    "project": str(wsa), "title": workshop_delivery.session_title(qa, "develop"),
                    "status": "running", "model": exp_dev, "archived": False, "last_reply": "",
                }
            return {"sessions": []}
        yield _call

    monkeypatch.setattr(kettu_pickup.desktop, "connect", _fake_connect)
    monkeypatch.setattr(kettu_pickup.httpx.AsyncClient, "post", _fake_post)
    monkeypatch.setattr(kettu_pickup, "check_account", lambda *a: False)

    key_file = tmp_path / "pickup-key"
    key_file.write_text("k-r16")
    args = SimpleNamespace(
        check=False, server="https://workshop.test", account="owner", agy=None,
        tests=["tests/test_demo.py"], root=wk_dir, repo=repo_root, key_file=key_file,
    )
    await kettu_pickup.tick(args)
    assert ra in reported_roots, "已绑定 active.json 应继续受观察"
    assert rq not in reported_roots, "账号核验失败时绝不能伴随执行隔离队列对账!"

    # ==================== R16-07: MCP 上游 _bind_bridge_meta 对 '²' / 5000位数字 / '--5' / 2**63 零 ValueError ====================
    nijika_who = Principal("key", "nijika", frozenset({"nijika", "read", "write", "sealed"}))
    fake_req = Request({"type": "http", "method": "POST", "path": "/mcp", "headers": [], "state": {"principal": nijika_who}})
    for raw_bad in ("²", "9" * 5000, "--5", 2**63, "0", "-1"):
        fake_ctx = SimpleNamespace(
            request_context=SimpleNamespace(
                meta=SimpleNamespace(bridge_task_id=raw_bad, bridge_run_id=raw_bad, bridge_lane="chat", bridge_session_id="s1"),
                request=fake_req,
            )
        )
        mcp_tools._bind_bridge_meta(fake_ctx)
        meta = nijika_bridge.current_mcp_turn_meta()
        assert isinstance(meta, dict) and "task_id" in meta and meta["task_id"] is None, f"非法 bridge_task_id={raw_bad!r} 必须保留显式 task_id=None 防降级: {meta}"
        assert "run_id" not in meta
    nijika_bridge.set_mcp_turn_meta(None)


async def test_r16_01_02_03_04_05_real_handoff_attribution_null_runs_stop_guard_and_exhausted_rescue(settings, monkeypatch):
    """R16-01 + R16-02 + R16-03 + R16-04 + R16-05 数据库全真集成测试。"""
    mig_260_sql = (ROOT / "hakoniwa" / "migrations" / "260_phase_b_r15_hardening.sql").read_text("utf-8")
    mig_261_sql = (ROOT / "hakoniwa" / "migrations" / "261_phase_b_r16_hardening.sql").read_text("utf-8")

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        del ac
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        await _clean_db(pool, sealer)

        # ==================== R16-01: 真实 agent_chat._start_nijika -> persona_runtime 归属解析闭环 ====================
        async with pool.acquire() as c:
            tid_attr = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity, task_generation) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 'user', 'owner_task', 0) RETURNING id",
                sealer.seal("R16-01 真实生产归属测试"),
            ))
            # 本人先发一条普通补充消息 u_10 (author='')！
            ch_owner = await _insert_turn(
                c, tid=tid_attr, client_nonce="owner-followup-10", author="",
                create_run_inbox=True, asst_status="done", set_generation=1, sealer=sealer, text="我补充一点背景",
            )
            # 随后审批续跑产生交接消息 u_20 (author='system:task_handoff') + 占位 assistant a_20！
            idem_20 = f"approve_resume:77:{tid_attr}:1"
            ch_handoff = await _insert_turn(
                c, tid=tid_attr, client_nonce=idem_20, author="system:task_handoff",
                create_run_inbox=False, asst_status="streaming", set_generation=2, sealer=sealer, text="审批已通过，请继续执行",
            )

        captured_context: dict[str, Any] = {}

        async def _capture_brain_start(job_kind, trigger, text, *, thread_id=None, context=None, delivered=None, chat_message_id=None):
            captured_context.update(context or {})
            async with pool.acquire() as bc, bc.transaction():
                attr = await persona_runtime.resolve_attribution_for_thread(
                    bc,
                    chat_thread_id=tid_attr,
                    explicit_persona_id=(context or {}).get("persona_id"),
                    explicit_message_id=(context or {}).get("origin_message_id") if isinstance((context or {}).get("origin_message_id"), int) else None,
                )
                rid = int(await bc.fetchval(
                    "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) "
                    "VALUES ('ask', 'owner', 'hermes-nijika', '', 'running', $1, $2, $3) RETURNING id",
                    attr["persona_id"], attr["origin_thread_id"], attr["origin_message_id"],
                ))
                await bc.execute("UPDATE chat_messages SET run_id = $2 WHERE id = $1", ch_handoff["asst_id"], rid)
                await bc.execute("UPDATE task_turns SET run_id = $2 WHERE assistant_message_id = $1", ch_handoff["asst_id"], rid)
                await bc.execute(
                    "INSERT INTO nijika_inbox(task_kind, sender, job, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id, payload, bridge_status) "
                    "VALUES ('user_chat', 'owner', 'chat', $1, $1, $2, $3, 'nijika', $4::jsonb, 'pending')",
                    rid, attr["origin_thread_id"], attr["origin_message_id"], {"context": {"chat_thread_id": tid_attr}},
                )
            return rid

        fake_brain = SimpleNamespace(supports_chat_message_bind=True, start=_capture_brain_start)
        monkeypatch.setattr(http_core.state, "brain", fake_brain)
        fake_job = SimpleNamespace(
            pool=pool, sealer=sealer, thread_id=tid_attr, user_id=int(ch_handoff["user_id"] or 0),
            message_id=int(ch_handoff["asst_id"] or 0), trigger="owner",
            scopes=frozenset({"read", "write", "sealed"}), stop_requested=False,
            extra={"task_handoff": True, "chat_thread_id": tid_attr, "chat_message_id": int(ch_handoff["asst_id"] or 0)},
            presentation_question="", run_id=None,
        )
        await agent_chat._start_nijika(fake_job)
        assert captured_context.get("origin_message_id") == int(ch_handoff["user_id"] or 0), (
            f"真实交接必须显式传交接消息 u_20={ch_handoff['user_id']} 而非旧本人消息 u_10={ch_owner['user_id']}: {captured_context}"
        )
        async with pool.acquire() as c:
            chain_ok = await task_reliability._lookup_resume_chain(
                c, task_thread_id=tid_attr, idem_key=idem_20,
                assistant_message_id=int(ch_handoff["asst_id"] or 0), expected_target_generation=2,
            )
            assert chain_ok is not None and chain_ok["run_id"] == fake_job.run_id and chain_ok["inbox_id"] is not None

        # ==================== R16-02: NULL 归属严格拦截 + 261 审计 completed 错链 ====================
        await _clean_db(pool, sealer)
        async with pool.acquire() as c:
            tid_null = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                sealer.seal("R16-02 NULL 归属审计"),
            ))
            ch_n1 = await _insert_turn(c, tid=tid_null, client_nonce="r1602-g1", author="", set_generation=1)
            idem_n = f"approve_resume:1:{tid_null}:1"
            ch_n2 = await _insert_turn(c, tid=tid_null, client_nonce=idem_n, author="system:task_handoff", create_run_inbox=True, asst_status="done", set_generation=2)
            # 将 butler_runs.origin_message_id 置 NULL，且 task_approval_resumes 已被 259 误标 completed！
            await c.execute("UPDATE butler_runs SET origin_message_id = NULL WHERE id = $1", ch_n2["run_id"])
            rid_comp_bad = int(await c.fetchval(
                "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, started_message_id, started_run_id) "
                "VALUES (1, $1, 1, $2, 'accept', $3, $4, 'completed', $5, $6) RETURNING id",
                tid_null, ch_n1["asst_id"], sealer.seal("错晋升"), idem_n, ch_n2["asst_id"], ch_n2["run_id"],
            ))
            # 运行期 _lookup_resume_chain 绝不能放行 NULL origin_message_id！
            assert await task_reliability._lookup_resume_chain(
                c, task_thread_id=tid_null, idem_key=idem_n, assistant_message_id=int(ch_n2["asst_id"] or 0), expected_target_generation=2,
            ) is None
            # 261 必须用 IS DISTINCT FROM 把该历史 completed 错链隔离为 failed_invalid！
            await c.execute(mig_261_sql)
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_comp_bad)) == "failed_invalid"

        # ==================== R16-03 + R16-05: 停止终态保护（task_status=stopped / task_chat_outcome=stopped）+ 261 补偿 exhausted ====================
        await _clean_db(pool, sealer)
        async with pool.acquire() as c:
            async def _seed_stopped_case(label: str, *, t_status: str, chat_outcome: str, ar_status: str, ar_err: str, attempts: int, msg_status: str) -> tuple[int, int, int]:
                tid = int(await c.fetchval(
                    "INSERT INTO chat_threads(title, thread_kind, task_status, task_chat_outcome, task_specialist, task_domain, task_generation) "
                    "VALUES ($1, 'task', 'running', '', 'general', 'general', 0) RETURNING id",
                    sealer.seal(label),
                ))
                ch1 = await _insert_turn(c, tid=tid, client_nonce=f"g1-{uuid.uuid4().hex[:6]}", author="", asst_status="done", set_generation=1)
                bi1 = int(await c.fetchval(
                    "INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, status, user_decision, decided_at) "
                    "VALUES ($1, $2, 'suggested', 'mail_send', $3, '', '{}'::jsonb, 'accepted', 'accept', now()) RETURNING id",
                    ch1["run_id"], f"k-{uuid.uuid4().hex[:6]}", sealer.seal(label),
                ))
                idem = f"approve_resume:{bi1}:{tid}:1"
                ch2 = await _insert_turn(c, tid=tid, client_nonce=idem, author="system:task_handoff", create_run_inbox=False, asst_status=msg_status, set_generation=2)
                rid = int(await c.fetchval(
                    "INSERT INTO task_approval_resumes(approval_item_id, task_thread_id, origin_generation, origin_message_id, decision, item_title_sealed, resume_idempotency_key, status, last_error, attempts, started_message_id) "
                    "VALUES ($1, $2, 1, $3, 'accept', $4, $5, $6, $7, $8, $9) RETURNING id",
                    bi1, tid, ch1["asst_id"], sealer.seal(label), idem, ar_status, ar_err, attempts, ch2["asst_id"],
                ))
                await c.execute(
                    "UPDATE chat_threads SET task_status = $2, task_chat_outcome = $3, task_resume_pending = FALSE, task_resume_pending_id = NULL WHERE id = $1",
                    tid, t_status, chat_outcome,
                )
                return tid, rid, int(ch2["asst_id"] or 0)

            tid_st1, rid_st1, _ = await _seed_stopped_case(
                "仅task_status=stopped", t_status="stopped", chat_outcome="",
                ar_status="failed_invalid", ar_err="approval_origin_generation_mismatch", attempts=1, msg_status="stopped",
            )
            tid_st2, rid_st2, _ = await _seed_stopped_case(
                "仅task_chat_outcome=stopped", t_status="waiting_user", chat_outcome="stopped",
                ar_status="failed_invalid", ar_err="approval_origin_generation_mismatch", attempts=1, msg_status="stopped",
            )
            tid_exh, rid_exh, mid_exh = await _seed_stopped_case(
                "R14第3次崩溃exhausted", t_status="running", chat_outcome="",
                ar_status="exhausted", ar_err="max_attempts_reached", attempts=3, msg_status="streaming",
            )

            await c.execute(mig_260_sql)
            await c.execute(mig_261_sql)
            # 停止终态绝不复活！
            assert str(await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid_st1)) == "stopped"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_st1)) == "failed_invalid"
            assert str(await c.fetchval("SELECT status FROM task_approval_resumes WHERE id = $1", rid_st2)) == "failed_invalid"
            # exhausted 合法占位被 261 精准恢复为 pending 且 attempts=0！
            ar_exh = await c.fetchrow("SELECT status, attempts, started_message_id FROM task_approval_resumes WHERE id = $1", rid_exh)
            assert ar_exh["status"] == "pending" and int(ar_exh["attempts"]) == 0 and int(ar_exh["started_message_id"]) == mid_exh

            # ==================== R16-04: _stop_verified_handoff_placeholder 校验目标代际与 task_turns.run_id IS NULL ====================
            # 冲突 1：同 nonce 但目标代际为 3（非预期 2）-> 绝不标停！
            tid_sp = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_generation) "
                "VALUES ($1, 'task', 'running', 'general', 'general', 0) RETURNING id",
                sealer.seal("R16-04 占位停止代际与run守卫"),
            ))
            ch_sp = await _insert_turn(c, tid=tid_sp, client_nonce="same-nonce", author="system:task_handoff", create_run_inbox=False, asst_status="streaming", set_generation=3)
            await task_reliability._stop_verified_handoff_placeholder(
                c, task_thread_id=tid_sp, assistant_message_id=int(ch_sp["asst_id"] or 0), idem_key="same-nonce", expected_target_generation=2,
            )
            assert str(await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_sp["asst_id"])) == "streaming"

            # 冲突 2：代际匹配 3，但 task_turns.run_id 非空 -> 绝不标停！
            await c.execute("UPDATE task_turns SET run_id = 9999 WHERE assistant_message_id = $1", ch_sp["asst_id"])
            await task_reliability._stop_verified_handoff_placeholder(
                c, task_thread_id=tid_sp, assistant_message_id=int(ch_sp["asst_id"] or 0), idem_key="same-nonce", expected_target_generation=3,
            )
            assert str(await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_sp["asst_id"])) == "streaming"

            # 正例：代际匹配 3 且 task_turns.run_id IS NULL -> 正确标停！
            await c.execute("UPDATE task_turns SET run_id = NULL WHERE assistant_message_id = $1", ch_sp["asst_id"])
            await task_reliability._stop_verified_handoff_placeholder(
                c, task_thread_id=tid_sp, assistant_message_id=int(ch_sp["asst_id"] or 0), idem_key="same-nonce", expected_target_generation=3,
            )
            assert str(await c.fetchval("SELECT status FROM chat_messages WHERE id = $1", ch_sp["asst_id"])) == "stopped"
        await _clean_db(pool, sealer)
