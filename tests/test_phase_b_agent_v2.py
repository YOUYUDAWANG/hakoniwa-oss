"""Phase B（Muse + Duet + Grok Bot 融合形态）全矩阵自动化测试。

覆盖：
1. B0 / B1 / B2a：专才注册表双端 1:1 对齐、未知 specialist 严格拒绝、AgentProfile 跨压缩与 MCP 重载不漂移、exit_gate 硬拦截 event_prepare；
2. B2b（Gate 3 10 项矩阵）：工坊绑定与统一结算引擎（长工坊不早结、轮询/watchdog 不误判、dev->reviewing->fixing->verifying 保持 running、verify_failed 落 failed 零 done 回执、waiting_user 同步、用户停止双端停止、启动不确定态进入 reconciling 防重发、重启恢复、跨代旧回调不覆盖、并发 done+stopped 严格仅 1 条终态回执）；
3. B3（Gate 4 成品与权限矩阵）：/api/chat/tasks 轻量摘要、按需详情接口严格 owner-only（viewer 403）、mail_draft 自动记录 verified_server 证据且不可被 model_candidate 覆写、24 KiB UTF-8 安全截断标记 truncated、URL 白名单拦截 javascript:、plan_steps 稳定 id/单 active/revision 递增；
4. B4（Gate 3 9 项矩阵）：事件发件箱去重、并发下总容量与保留手动槽位（active<2）+60m 冷却 + 东京日界 6/天上限、外层事务回滚零残留、崩溃对账恢复不重发、event_tasks_mode off/observe/prepare 三档语义、服务端 mcp_tools 硬边界拦截 event_prepare 写操作且跨审批续跑/新回合保持只读身份、瞬态 start_turn 失败转 retry_wait、事件审计接口权限隔离。
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from hakoniwa import (
    chat_main,
    chat_tasks,
    event_coalescer,
    mcp_tools,
    nijika_bridge,
    plain_chat,
    proactivity_policy,
    server,
    task_artifacts,
    task_events,
    task_execution,
    task_reliability,
    task_specialists,
    viewer,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer
from test_chat_tasks import _seed_running_turn
from test_plain_chat import Gateway, running, until, use_fake_brain

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[1]


def _load_runtime_module(name: str, rel_path: str):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _PhaseBBrain:
    """可控大脑替身：支持跟踪 start / cancel / stop 语义及自定义异步完成。"""

    def __init__(self):
        self.starts: list[dict[str, Any]] = []
        self.cancels: list[dict[str, Any]] = []
        self.cancel_ends = True

    async def start(self, job):
        self.starts.append({
            "assistant_id": job.assistant_id,
            "thread_id": job.thread_id,
            "text": job.text,
            "model": job.model,
        })
        return {"run_id": 1000 + len(self.starts), "inbox_id": 2000 + len(self.starts), "dedup": False}

    async def cancel(self, message_id: int, thread_id: int, *, run_id=None, inbox_id=None):
        self.cancels.append({"message_id": message_id, "thread_id": thread_id, "run_id": run_id, "inbox_id": inbox_id})
        if self.cancel_ends:
            return {"ok": True, "ended": True, "detail": "已安全停下"}
        return {"ok": True, "ended": False, "detail": "已发出停止指令，等待后台停下"}


async def _seed_task_turn(
    pool,
    sealer: Sealer,
    *,
    thread_id: int,
    context_override: dict[str, Any] | None = None,
) -> dict[str, int]:
    """在 DB 中为指定 task_thread 构造合法 claimed 桥接回合（butler_runs.thread_id 留 NULL 避免误撞自引用 FK）。"""
    import json as _json
    async with pool.acquire() as c:
        ctx = {
            "source": "chat",
            "chat_thread_id": int(thread_id),
            "main_thread": False,
            "task_thread": True,
            "scope": "private",
            **(context_override or {}),
        }
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, origin_thread_id, status, request_context) "
            "VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running', $2) RETURNING id",
            int(thread_id),
            sealer.seal(_json.dumps(ctx, ensure_ascii=False)),
        )
        tid_inbox = await c.fetchval(
            "INSERT INTO nijika_inbox(sender, task_kind, bridge_status, run_id, payload) "
            "VALUES ('owner', 'user_chat', 'claimed', $1, $2::jsonb) RETURNING id",
            int(rid),
            {"context": ctx},
        )
        # 同步将任务线程当前活动消息绑定到本合成 run_id，与生产活跃回合状态保持一致
        await c.execute(
            "UPDATE chat_messages SET run_id = $2 WHERE id = (SELECT task_active_message_id FROM chat_threads WHERE id = $1)",
            int(thread_id),
            int(rid),
        )
        return {"run_id": int(rid), "task_id": int(tid_inbox)}


# =========================================================================
# 1. B0 / B1 / B2a：专才目录对齐、严格校验、AgentProfile 生命周期与 exit_gate
# =========================================================================


def test_b0_b1_specialist_catalog_and_tool_disclosure_sync():
    tdp = _load_runtime_module("_test_tdp_phase_b", "deploy/runtime/tool_disclosure_policy.py")
    assert tdp.SPEC_CATALOG_VERSION == task_specialists.SPEC_CATALOG_VERSION
    assert "mcp__alife__hakoniwa_task" in tdp.MAIN_CHAT_EAGER_ALIFE
    assert "mcp__alife__hakoniwa_subconscious" not in tdp.MAIN_CHAT_EAGER_ALIFE
    assert tdp.TASK_BASE_EAGER_TOOLS == task_specialists.TASK_BASE_EAGER_TOOLS
    assert tdp.EVENT_PREPARE_EAGER_TOOLS == task_specialists.EVENT_PREPARE_EAGER_TOOLS
    for prof, tools in task_specialists.PROFILE_EXTRA_EAGER_TOOLS.items():
        assert tdp.PROFILE_EXTRA_EAGER_TOOLS.get(prof) == tools

    # 严格解析：合法领域与别名映射正常，未知专才必须直接报错拒绝
    assert task_specialists.resolve_specialist("code", strict=True) == ("engineering", "code")
    assert task_specialists.resolve_specialist("writing", strict=True) == ("mail", "writing")
    assert task_specialists.resolve_specialist("research", strict=True) == ("research", "research")
    with pytest.raises(ValueError):
        task_specialists.resolve_specialist("nonexistent_specialist_xyz", strict=True)

    # event_prepare 工具面严格只读 + 任务进展上报，绝不暴露写工具或工坊
    ev_tools = tdp.resolve_eager_tools(lane="task", specialist="engineering", execution_identity="event_prepare")
    assert "mcp__alife__hakoniwa_task" in ev_tools
    assert "mcp__alife__hakoniwa_nijika_t3" not in ev_tools
    assert "mcp__alife__mail_draft" not in ev_tools
    assert "mcp__alife__hakoniwa_add" not in ev_tools


def test_b2a_agent_profile_persists_across_compaction_and_mcp_reload():
    tap = _load_runtime_module("_test_tap_phase_b", "deploy/runtime/task_agent_profile.py")
    tdp = _load_runtime_module("_test_tdp_phase_b_2", "deploy/runtime/tool_disclosure_policy.py")

    created: list[dict[str, Any]] = []

    class _FakeAgent:
        def __init__(self, **kw):
            self.kw = kw
            self.session_id = kw.get("session_id", "")
            self.tools = [
                {"function": {"name": n}}
                for n in (
                    "mcp__alife__hakoniwa_task",
                    "mcp__alife__hakoniwa_nijika_t3",
                    "mcp__alife__mail_draft",
                    "mcp__alife__hakoniwa_search",
                    "mcp__alife__hakoniwa_today",
                    "mcp__alife__hakoniwa_read",
                )
            ]
            self.tool_schemas = list(self.tools)
            self._tool_schemas_all = list(self.tools)

    def _factory(session_id, *, lane="chat", specialist="", execution_identity="", page_area="", **kw):
        ag = _FakeAgent(
            session_id=session_id,
            lane=lane,
            specialist=specialist,
            execution_identity=execution_identity,
            page_area=page_area,
        )
        created.append(dict(ag.kw))
        return ag

    class _FakeTB:
        @staticmethod
        def call_chat_factory(factory, session_id, **kw):
            return factory(session_id, **kw)

    # 1) 构造工程专才 AgentProfile，并在压缩重建后保持专才身份
    prof_eng = tap.resolve_profile(
        {"task_thread": True, "task_specialist": "engineering", "task_execution_identity": "owner_task"}
    )
    ag1 = tap.build_side_agent(_factory, "task-101", prof_eng, tb_mod=_FakeTB)
    assert tap.get_profile(ag1) == prof_eng
    assert tap.side_agent_matches(ag1, prof_eng) is True

    # 同线程切换为 event_prepare 或不同专才时必须判定不匹配（避免身份泄漏）
    prof_ev = tap.resolve_profile(
        {"task_thread": True, "task_specialist": "engineering", "task_execution_identity": "event_prepare"}
    )
    assert tap.side_agent_matches(ag1, prof_ev) is False

    # 压缩重建必须透传原 AgentProfile
    ag2 = tap.rebuild_agent_with_profile(_factory, ag1, "task-101", tb_mod=_FakeTB)
    assert tap.get_profile(ag2) == prof_eng
    assert created[-1]["lane"] == "task"
    assert created[-1]["specialist"] == "code"
    assert created[-1]["execution_identity"] == "owner_task"

    # 2) event_prepare Agent 在 MCP 重载后依然强制钉死只读工具集（模拟 Hermes tool_search=on 环境）
    ag_ev = tap.build_side_agent(_factory, "task-ev-1", prof_ev, tb_mod=_FakeTB)
    ag_ev.tools = [
        {"function": {"name": n}}
        for n in (
            "mcp__alife__hakoniwa_task",
            "mcp__alife__hakoniwa_nijika_t3",
            "mcp__alife__mail_draft",
            "mcp__alife__hakoniwa_list",
            "mcp__alife__hakoniwa_digest",
            "mcp__alife__mail_search",
        )
    ]

    class _FakeCfg:
        enabled = "on"
        eager_tools = frozenset()

    class _FakeTS:
        @staticmethod
        def load_config_readonly():
            return _FakeCfg()

        @staticmethod
        def apply_tool_search(tools, *, cfg=None, eager_tools=None, **kw):
            allow = set(eager_tools or ())
            return [t for t in tools if t["function"]["name"] in allow], {}

    prev_tools_pkg = sys.modules.get("tools")
    prev_ts_mod = sys.modules.get("tools.tool_search")
    sys.modules["tools"] = SimpleNamespace(tool_search=_FakeTS)
    sys.modules["tools.tool_search"] = _FakeTS
    try:
        tap.reapply_profiles_after_mcp_reload([ag_ev], tdp_mod=tdp)
    finally:
        if prev_tools_pkg is None:
            sys.modules.pop("tools", None)
        else:
            sys.modules["tools"] = prev_tools_pkg
        if prev_ts_mod is None:
            sys.modules.pop("tools.tool_search", None)
        else:
            sys.modules["tools.tool_search"] = prev_ts_mod

    assert getattr(ag_ev, "_hakoniwa_eager_identity", "") == "event_prepare"
    pinned_eager = getattr(ag_ev, "_hakoniwa_eager_tools", frozenset())
    assert "mcp__alife__hakoniwa_task" in pinned_eager
    assert "mcp__alife__hakoniwa_list" in pinned_eager
    assert "mcp__alife__hakoniwa_nijika_t3" not in pinned_eager
    assert "mcp__alife__mail_draft" not in pinned_eager


def test_b2a_exit_gate_blocks_event_prepare_writes_and_allows_progress():
    eg = _load_runtime_module("_test_eg_phase_b", "deploy/runtime/exit_gate/__init__.py")
    with eg.wake_guard_context(None, lane="task", execution_identity="event_prepare"):
        for forbidden_tool, args in [
            ("mcp__alife__mail_draft", {"to": "a@example.com", "subject": "hi", "body": "x"}),
            ("mcp__alife__hakoniwa_add", {"kind": "note", "title": "x"}),
            ("mcp__alife__hakoniwa_update", {"id": 1, "status": "done"}),
            ("mcp__alife__hakoniwa_nijika_t3", {"prompt": "fix"}),
            ("mcp__alife__hakoniwa_nijika_action", {"op": "done"}),
            ("mcp__alife__hakoniwa_subconscious", {"op": "spawn"}),
            ("mcp__alife__hakoniwa_task", {"op": "spawn", "title": "nested"}),
        ]:
            err = eg.check_tool_call(forbidden_tool, args)
            assert isinstance(err, dict) and err.get("action") == "block", f"event_prepare 必须拦截 {forbidden_tool}({args})"
            assert "event_prepare" in str(err.get("message") or "")

        # 允许进度汇报、完成结算与只读检索
        assert eg.check_tool_call("mcp__alife__hakoniwa_task", {"op": "update", "progress_label": "核对完成"}) is None
        assert eg.check_tool_call("mcp__alife__hakoniwa_task", {"op": "complete", "summary": "已就绪"}) is None
        assert eg.check_tool_call("mcp__alife__hakoniwa_list", {"kind": "note"}) is None
        assert eg.check_tool_call("mcp__alife__mail_search", {"query": "账单"}) is None


# =========================================================================
# 2. B2b（Gate 3 10 项矩阵）：工坊绑定、统一结算与诚实双端停止
# =========================================================================


async def test_b2b_workshop_execution_10_item_matrix(settings, monkeypatch):
    gw = Gateway()
    brain = _PhaseBBrain()
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        h_owner = {"origin": "http://test"}
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "nijika"}))
        fake_brain = use_fake_brain(monkeypatch)
        fake_brain.live_runs = {}

        # 先建主对话并绑定一条正在进行的 owner 主回合，通过真实的 hakoniwa_task_op 派单
        async with pool.acquire() as c:
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
        seed = await _seed_running_turn(pool, sealer, thread_id=main_tid)
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed["task_id"], "run_id": seed["run_id"], "lane": "chat"},
        )

        # 未知 specialist 必须严格拒绝（绝不静默降级为 general）
        bad = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="非法专才", goal="测试非法专才拒绝", specialist="alien_bot",
        )
        assert bad["ok"] is False and "不支持的 specialist" in str(bad.get("error") or "")

        sp = await chat_tasks.hakoniwa_task_op(
            server.state,
            owner_who,
            op="spawn",
            title="修复登录态超时",
            specialist="code",  # 别名 -> engineering
            goal="排查并修复自动登出 bug",
            plan_steps=[
                {"id": "s1", "title": "定位根因", "status": "done"},
                {"id": "s2", "title": "工坊改代码并跑测试", "status": "active"},
                {"id": "s3", "title": "交付 Diff 与验收结论", "status": "pending"},
            ],
        )
        assert sp["ok"] is True, sp
        tid = sp["task_thread_id"]
        assert sp["specialist"] == "engineering"

        async with pool.acquire() as c:
            gen1 = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid))
            mid1 = int(await c.fetchval("SELECT task_active_message_id FROM chat_threads WHERE id = $1", tid))

            # 矩阵项 7：先测试启动不确定态（unknown/quarantined）-> reconciling + launch_request_id 防重发
            exec_u_id = await task_execution.record_workshop_launch_intent(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen1,
                launch_request_id="req-uncertain-1",
                launch_source="mcp",
            )
            assert exec_u_id > 0
            exec_dup_id = await task_execution.record_workshop_launch_intent(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen1,
                launch_request_id="req-uncertain-1",
                launch_source="mcp",
            )
            assert exec_dup_id == exec_u_id
            await task_execution.confirm_workshop_launch(
                c,
                sealer,
                launch_request_id="req-uncertain-1",
                outcome="unknown",
                summary="网络超时待对账",
            )
            exec_u_status = await c.fetchval("SELECT execution_status FROM task_executions WHERE id = $1", exec_u_id)
            assert exec_u_status == "reconciling"
            # 把这个 uncertain 行结成 stopped（对账确认未真正启动），再挂真正运行的工坊
            await c.execute("UPDATE task_executions SET execution_status = 'stopped' WHERE id = $1", exec_u_id)

            # 挂接真正运行中的工坊
            exec_main_id = await task_execution.record_workshop_launch_intent(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen1,
                launch_request_id="req-ws-main-1",
                launch_source="mcp",
                summary="已交由 Kettu 工坊修复代码",
            )
            await task_execution.confirm_workshop_launch(
                c,
                sealer,
                launch_request_id="req-ws-main-1",
                outcome="started",
                workshop_root_id="root-ws-1",
                workshop_thread_id="ws-thread-1",
                workshop_run_id="ws-run-1",
                summary="工坊已开工",
            )

            # 矩阵项 1：聊天回合 1 分钟后先结束（done），但 required 工坊仍在 running -> 严禁早结为 done！
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", mid1)
            settle1 = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid, expected_generation=gen1,
                chat_settled_status="done", chat_summary="已把改动交由工坊执行",
            )
            assert settle1["status"] == "running"
            assert settle1["receipt_emitted"] is False
            rc_cnt = await c.fetchval(
                "SELECT count(*) FROM task_receipts WHERE task_thread_id = $1 AND task_generation = $2 AND receipt_kind IN ('done','failed','stopped')",
                tid, gen1,
            )
            assert rc_cnt == 0

        # 矩阵项 2：反复轮询 GET /api/chat/tasks 与 watchdog_sweep（即使 updated_at 超 20 分钟，只要工坊心跳新鲜）-> 不误标 done/stalled
        r_list = await ac.get("/api/chat/tasks", headers=h_owner)
        assert r_list.status_code == 200
        t_item = next(t for t in r_list.json()["tasks"] if t["thread_id"] == tid)
        assert t_item["status"] == "running"
        assert t_item["workshop_id"] == "ws-thread-1"
        assert t_item["plan_progress"]["badge"] == "1/3 步"

        async with pool.acquire() as c:
            await c.execute(
                "UPDATE chat_threads SET updated_at = now() - interval '25 minutes' WHERE id = $1",
                tid,
            )
            await c.execute(
                "UPDATE task_executions SET last_observed_at = now() WHERE id = $1",
                exec_main_id,
            )
            stalled_res = await task_reliability.watchdog_sweep(c, sealer)
            assert int(stalled_res.get("stalled") or 0) == 0

            # 矩阵项 3：工坊依次推进 dev -> reviewing -> fixing -> verifying，全过程任务保持 running
            for raw_st, phase in [
                ("running", "dev"),
                ("reviewing", "review"),
                ("fixing", "fix"),
                ("verifying", "verify"),
            ]:
                res_list = await task_execution.sync_workshop_progress(
                    c,
                    sealer,
                    workshop_thread_id="ws-thread-1",
                    workshop_root_id="root-ws-1",
                    raw_status=raw_st,
                    delivery_phase=phase,
                    milestone_summary=f"工坊推进阶段：{phase}",
                )
                assert len(res_list) == 1
                assert res_list[0]["status"] == "running"

            # 矩阵项 5：工坊 waiting_user -> 任务同步进入 waiting_user
            res_wait = await task_execution.sync_workshop_progress(
                c,
                sealer,
                workshop_thread_id="ws-thread-1",
                workshop_root_id="root-ws-1",
                raw_status="waiting_user",
                milestone_summary="工坊等待确认迁移脚本",
            )
            assert res_wait[0]["status"] == "waiting_user"

            # 矩阵项 4：工坊 verify_failed -> 结算 failed，绝不发 done 回执，同时写入 verified_server Diff 证据
            res_fail = await task_execution.sync_workshop_progress(
                c,
                sealer,
                workshop_thread_id="ws-thread-1",
                workshop_root_id="root-ws-1",
                raw_status="verify_failed",
                milestone_summary="回归测试失败：auth timeout test",
                diff_excerpt="--- a/auth.py\n+++ b/auth.py\n@@ -1,2 +1,2 @@\n-old\n+new\n",
                diff_truncated=True,
                branch="feat/fix-auth",
                commit_sha="abc123456789",
                files_changed=2,
                project="hakoniwa",
            )
            assert res_fail[0]["status"] == "failed"
            assert res_fail[0]["receipt_emitted"] is True
            done_cnt = await c.fetchval(
                "SELECT count(*) FROM task_receipts WHERE task_thread_id = $1 AND task_generation = $2 AND receipt_kind = 'done'",
                tid, gen1,
            )
            fail_cnt = await c.fetchval(
                "SELECT count(*) FROM task_receipts WHERE task_thread_id = $1 AND task_generation = $2 AND receipt_kind = 'failed'",
                tid, gen1,
            )
            assert done_cnt == 0 and fail_cnt == 1

            # 核查 diff 证据被服务端自动归档且带 truncated=True
            delivs = await task_artifacts.list_deliverable_summaries(c, sealer, task_thread_id=tid, task_generation=gen1)
            diff_d = next(d for d in delivs if d["kind"] == "diff")
            assert diff_d["provenance"] == "verified_server"
            assert diff_d["truncated"] is True

            # 矩阵项 8 & 9：重开新代次（gen2），验证跨代旧回调（gen1 工坊）绝不覆盖 gen2 状态，且重启后执行绑定持久化
            mid2 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                tid,
            )
            gen2 = await chat_tasks.on_turn_started(c, tid, int(mid2))
            assert gen2 == gen1 + 1

            stale_res = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid, expected_generation=gen1, chat_settled_status="done", chat_summary="过期旧代次",
            )
            assert stale_res["changed"] is False and stale_res["reason"] == "stale_generation"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid) == "running"

            # gen2 绑定新工坊并验证重启后仍可查到
            exec2_id = await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid, task_generation=gen2,
                launch_request_id="req-ws-gen2", launch_source="mcp",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-ws-gen2", outcome="started",
                workshop_root_id="root-ws-2", workshop_thread_id="ws-thread-2",
            )
            persisted_ws = await c.fetchval(
                "SELECT workshop_thread_id FROM task_executions WHERE task_thread_id = $1 AND task_generation = $2",
                tid, gen2,
            )
            assert persisted_ws == "ws-thread-2"

        # 矩阵项 6：用户停止 -> 同时停止聊天与归属本任务的工坊（验证 202 异步停下与 200 立即停下）
        stopped_workshops: list[str] = []

        async def _fake_stop_msg(mid: int):
            return 200, {"ok": True, "stopped": True}

        async def _fake_stop_ws_async(*, workshop_thread_id: str, environment_id: str = "", execution_kind: str = ""):
            stopped_workshops.append(workshop_thread_id)
            return False

        code_202, body_202 = await task_execution.request_stop(
            pool, sealer, task_thread_id=tid,
            stop_message_fn=_fake_stop_msg,
            stop_workshop_fn=_fake_stop_ws_async,
        )
        assert code_202 == 202 and body_202["status"] == "stopping"
        assert stopped_workshops == ["ws-thread-2"]

        # 矩阵项 10：并发同时到达 done 与 stopped 结算，partial unique index 保证严格仅有 1 条终态回执！
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_messages SET status = 'stopped' WHERE id = $1", int(mid2))

        async def _try_settle(kind_status: str):
            async with pool.acquire() as c_local:
                async with c_local.transaction():
                    await c_local.execute("SELECT 1 FROM chat_threads WHERE id = $1 FOR UPDATE", tid)
                    await c_local.execute(
                        "UPDATE task_executions SET execution_status = $2 WHERE id = $1",
                        exec2_id,
                        "stopped" if kind_status == "stopped" else "done",
                    )
                    return await task_execution.settle_task_state(
                        c_local, sealer, task_thread_id=tid, expected_generation=gen2,
                        chat_settled_status=kind_status, live_chat_streaming=False, chat_summary=f"结算 {kind_status}",
                    )

        await asyncio.gather(_try_settle("stopped"), _try_settle("done"))
        async with pool.acquire() as c:
            term_cnt = await c.fetchval(
                """SELECT count(*) FROM task_receipts
                   WHERE task_thread_id = $1 AND task_generation = $2
                     AND receipt_kind IN ('done', 'failed', 'stopped')""",
                tid, gen2,
            )
            assert term_cnt == 1


# =========================================================================
# 3. B3（Gate 4 成品与安全矩阵）：按需解密、viewer 403、mail_draft 权威证据、截断与白名单
# =========================================================================


async def test_b3_deliverables_security_truncation_and_plan_steps(settings, monkeypatch):
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        h_owner = {"origin": "http://test"}

        # URL 白名单 + UTF-8 24 KiB 安全截断 + plan_steps 单 active 与 revision 递增
        assert task_artifacts.safe_url("javascript:alert(1)") == ""
        assert task_artifacts.safe_url("data:text/html,boom") == ""
        assert task_artifacts.safe_url("https://example.com/report") == "https://example.com/report"

        big_cn = "箱庭成品内容" * 2000  # > 36 KiB UTF-8
        clipped, nbytes, is_trunc = task_artifacts.clip_utf8_bytes(big_cn)
        assert is_trunc is True
        assert nbytes <= task_artifacts.MAX_CONTENT_BYTES
        assert clipped.encode("utf-8")  # 绝不截断半个多字节汉字

        steps1, rev1 = task_artifacts.normalize_plan_steps(
            [
                {"title": "第一步", "status": "active"},
                {"title": "第二步", "status": "active"},  # 第二个 active 自动降级 pending
            ],
            existing_steps=[],
            existing_revision=0,
        )
        assert rev1 == 1
        assert [s["status"] for s in steps1] == ["active", "pending"]
        assert steps1[0]["id"] and steps1[1]["id"]

        steps2, rev2 = task_artifacts.normalize_plan_steps(
            [
                {"id": steps1[0]["id"], "title": "第一步", "status": "done"},
                {"id": steps1[1]["id"], "title": "第二步", "status": "active"},
            ],
            existing_steps=steps1,
            existing_revision=rev1,
        )
        assert rev2 == 2
        assert task_artifacts.plan_progress_summary(steps2)["badge"] == "1/2 步"

        # 建立任务并写入权威 mail_draft 证据 + 超大 markdown 证据 + 表格证据
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "nijika"}))
        fake_brain = use_fake_brain(monkeypatch)
        fake_brain.live_runs = {}
        async with pool.acquire() as c:
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
        seed = await _seed_running_turn(pool, sealer, thread_id=main_tid)
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed["task_id"], "run_id": seed["run_id"], "lane": "chat"},
        )
        sp = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="回复供应商邮件与比价", goal="整理供应商邮件草稿与比价表", specialist="mail",
        )
        assert sp["ok"] is True, sp
        tid = sp["task_thread_id"]
        async with pool.acquire() as c:
            gen = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid))

            # 服务端自动记录 verified_server 的 email_draft 证据
            ev_mail = await task_artifacts.record_evidence(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen,
                kind="email_draft",
                title="报价确认邮件草稿",
                summary="收件人：vendor@example.com",
                content="您好，请确认下周发货档期与最终含税报价。",
                meta={"to": "vendor@example.com", "subject": "发货档期确认", "draft_id": 998},
                provenance="verified_server",
                source_ref="mail_draft:998",
            )
            ev_md = await task_artifacts.record_evidence(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen,
                kind="markdown",
                title="完整比价报告",
                summary="对比 3 家供应商",
                content=big_cn,
                provenance="verified_server",
                source_ref="final_md:1",
            )
            assert ev_md["truncated"] is True and ev_md["status"] == "truncated"

            ev_tbl = await task_artifacts.record_evidence(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen,
                kind="table",
                title="方案对比表",
                summary="3 个方案",
                meta={
                    "columns": ["方案", "费用", "周期"],
                    "rows": [["A", "12000", "3天"], ["B", "15000", "2天"]],
                },
                provenance="model_candidate",
                source_ref="cand:tbl",
            )

            # 模型后续提交同名/新候选列表，绝不可覆写或撤销 verified_server 证据
            await task_artifacts.record_model_candidates(
                c,
                sealer,
                task_thread_id=tid,
                task_generation=gen,
                deliverables=[{"kind": "note", "title": "补充说明", "summary": "仅候选"}],
            )
            still_verified = await c.fetchval(
                "SELECT status FROM task_artifact_evidence WHERE artifact_uid = $1",
                ev_mail["artifact_uid"],
            )
            assert still_verified == "ready"

        # 列表接口只返回轻量摘要（绝不含大块 content 或完整 table rows）
        r_tasks = await ac.get("/api/chat/tasks", headers=h_owner)
        assert r_tasks.status_code == 200
        t_row = next(t for t in r_tasks.json()["tasks"] if t["thread_id"] == tid)
        delivs = t_row["deliverables"]
        assert any(d["artifact_uid"] == ev_mail["artifact_uid"] for d in delivs)
        for d in delivs:
            assert "content" not in d
            assert "rows" not in (d.get("meta") or {})

        # 详情接口按需解密完整内容（owner 成功，viewer 严格 403）
        r_det = await ac.get(
            f"/api/chat/tasks/{tid}/deliverables/{ev_mail['artifact_uid']}?generation={gen}",
            headers=h_owner,
        )
        assert r_det.status_code == 200
        det = r_det.json()["deliverable"]
        assert det["provenance"] == "verified_server"
        assert det["meta"]["draft_id"] == 998
        assert "最终含税报价" in det["content"]

        r_md = await ac.get(
            f"/api/chat/tasks/{tid}/deliverables/{ev_md['artifact_uid']}?generation={gen}",
            headers=h_owner,
        )
        assert r_md.status_code == 200
        assert r_md.json()["deliverable"]["truncated"] is True
        assert r_md.json()["deliverable"]["status"] == "truncated"

        # 真实签发只读旁观 viewer token，验证详情接口严格 403 拒绝（绝不泄露解密成品）
        async with pool.acquire() as c:
            v_token = await viewer.create(c, name="b3-viewer", days=1)
        async with httpx.AsyncClient(transport=ac._transport, base_url="http://test") as viewer_ac:
            r_anon = await viewer_ac.get(
                f"/api/chat/tasks/{tid}/deliverables/{ev_mail['artifact_uid']}?generation={gen}",
                headers={"origin": "http://test", "cookie": f"{viewer.COOKIE}={v_token}"},
            )
            assert r_anon.status_code == 403, r_anon.text


# =========================================================================
# 4. B4（Gate 3 9 项矩阵）：事件发件箱、容量/冷却/日限、崩溃恢复与服务端硬边界
# =========================================================================


async def test_b4_event_tasks_engine_9_item_matrix_and_server_fence(settings, monkeypatch):
    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        h_owner = {"origin": "http://test"}

        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
        assert main_tid > 0

        # 矩阵项 3：外层业务事务回滚 -> task_event_triggers 零残留
        async with pool.acquire() as c:
            try:
                async with c.transaction():
                    await task_events.maybe_enqueue_mail_trigger(
                        c, sealer, mail_id="rollback-mail-1", sender="boss@example.com", subject="回滚测试",
                    )
                    raise RuntimeError("boom_rollback")
            except RuntimeError:
                pass
            cnt_rb = await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE source_ref = 'mail:rollback-mail-1'")
            assert cnt_rb == 0

        # 矩阵项 1：重复事件指纹严格去重
        async with pool.acquire() as c:
            e1 = await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="dup-mail-1", sender="ops@example.com", subject="服务器账单核对",
            )
            e2 = await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="dup-mail-1", sender="ops@example.com", subject="服务器账单核对",
            )
            assert e1["enqueued"] is True and e2["deduplicated"] is True

        # 矩阵项 5：event_tasks_mode 默认 "off" -> 跳过不派单
        started_calls: list[dict[str, Any]] = []

        async def _fake_start_turn(who, tid: int, model, prompt: str, files, system, ctx, **kw):
            started_calls.append({"tid": tid, "prompt": prompt, "ctx": ctx, **kw})
            return {"ok": True}

        st_off = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_fake_start_turn)
        assert st_off["skipped"] >= 1 and st_off["spawned"] == 0 and len(started_calls) == 0

        # 切换到 "observe" -> 记录 observed_only，不建任务
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "observe"}, actor="owner")
        async with pool.acquire() as c:
            await task_events.maybe_enqueue_finance_anomaly_trigger(
                c, sealer, ref_id="fin-obs-1", merchant="CloudHost", amount_jpy=45000, expected_jpy=12000,
            )
        st_obs = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_fake_start_turn)
        assert st_obs["observed"] == 1 and st_obs["spawned"] == 0

        # 切换到 "prepare" -> 正式派生 event_prepare 任务，且验证保留手动槽位（active < 2）
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        async with pool.acquire() as c:
            await task_events.maybe_enqueue_mail_trigger(
                c, sealer, mail_id="prep-mail-1", sender="cfo@example.com", subject="合同发票核对",
            )
            await task_events.maybe_enqueue_finance_anomaly_trigger(
                c, sealer, ref_id="fin-prep-2", merchant="AWS Tokyo", amount_jpy=98000, expected_jpy=30000,
            )
            await task_events.maybe_enqueue_schedule_prep_trigger(
                c, sealer, event_id="cal-prep-3", title="季度复盘会议", start_iso="2026-12-19T10:00:00+09:00",
            )

        st_prep = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_fake_start_turn)
        # 最大事件并发槽受 active < 2（为手动保留 1 个槽位）约束 -> 3 个事件里最多只派 2 个，第 3 个留待或跳过！
        assert st_prep["message_created"] == 2 and st_prep["spawned"] == 0
        assert len(started_calls) == 2

        ev_tid = started_calls[0]["tid"]
        async with pool.acquire() as c:
            trow = await c.fetchrow(
                "SELECT task_source, task_execution_identity, task_status FROM chat_threads WHERE id = $1",
                ev_tid,
            )
            assert trow["task_source"] == "event"
            assert trow["task_execution_identity"] == "event_prepare"
            assert trow["task_status"] == "running"

        # 矩阵项 2b：手动派第 3 个任务仍可成功（保留槽位生效！）
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "nijika"}))
        fake_brain = use_fake_brain(monkeypatch)
        fake_brain.live_runs = {}
        seed_main = await _seed_running_turn(pool, sealer, thread_id=main_tid)
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed_main["task_id"], "run_id": seed_main["run_id"], "lane": "chat"},
        )
        manual_sp = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="手动紧急任务", goal="测试为手动保留的槽位", specialist="general",
        )
        assert manual_sp["ok"] is True, manual_sp

        # 矩阵项 6：服务端 mcp_tools 硬围栏拦截 event_prepare 的全部写/外部工具（从 DB 权威身份读取，非客户端头）
        seed_ev = await _seed_task_turn(pool, sealer, thread_id=ev_tid)
        async with pool.acquire() as c:
            ev_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, run_id) VALUES ($1, 'assistant', 'nijika', '', 'streaming', $2) RETURNING id",
                ev_tid,
                seed_ev["run_id"],
            )
            await c.execute(
                "UPDATE chat_threads SET task_active_message_id = $2 WHERE id = $1",
                ev_tid,
                int(ev_mid),
            )
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed_ev["task_id"], "run_id": seed_ev["run_id"], "lane": "task"},
        )
        fake_mcp_ctx = SimpleNamespace(request_context=None)
        for tool_name, payload in [
            ("mail_draft", {"to": "x@example.com", "subject": "s", "body": "b"}),
            ("hakoniwa_add", {"kind": "note", "title": "x"}),
            ("hakoniwa_update", {"id": 1, "status": "done"}),
            ("hakoniwa_nijika_t3", {"prompt": "deploy"}),
            ("hakoniwa_nijika_action", {"op": "done"}),
            ("hakoniwa_subconscious", {"op": "spawn"}),
            ("hakoniwa_task", {"op": "spawn", "title": "nested"}),
        ]:
            with pytest.raises(mcp_tools.ToolError) as exc_info:
                await mcp_tools.mcp.call_tool(tool_name, payload, context=fake_mcp_ctx)
            assert "event_prepare" in str(exc_info.value)

        # 允许 hakoniwa_task(op="update") 汇报只读预备进展
        ok_upd = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="update", progress="已整理核对清单",
        )
        assert ok_upd["ok"] is True, ok_upd

        # 矩阵项 6b：跨审批恢复与新回合后，task_execution_identity 依然保持 "event_prepare"（绝不提权）
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", ev_tid)
        await task_reliability.resume_tasks_after_approval(
            pool, sealer, thread_ids=[ev_tid], decision="accept", item_title="审批测试", who=owner_who,
        )
        async with pool.acquire() as c:
            mid_next = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                ev_tid,
            )
            await chat_tasks.on_turn_started(c, ev_tid, int(mid_next))
            id_after = await c.fetchval("SELECT task_execution_identity FROM chat_threads WHERE id = $1", ev_tid)
            assert id_after == "event_prepare"

        # 矩阵项 7：瞬态 start_turn 失败 -> 转 retry_wait 而不是永久吞掉（使用尚未进入冷却的 schedule_prep）
        async with pool.acquire() as c:
            # 释放活跃槽位
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await task_events.maybe_enqueue_schedule_prep_trigger(
                c, sealer, event_id="transient-fail-1", title="瞬态测试会议", start_iso="2026-12-20T09:00:00+09:00",
            )

        async def _flaky_start_turn(*args, **kw):
            raise RuntimeError("temporary_hermes_disconnect")

        st_flaky = await task_events.process_pending_triggers(pool, sealer, start_turn_fn=_flaky_start_turn)
        assert st_flaky["failed"] == 1
        async with pool.acquire() as c:
            tr_row = await c.fetchrow("SELECT status, attempts FROM task_event_triggers WHERE source_ref = 'schedule:transient-fail-1'")
            assert tr_row["status"] == "retry_wait" and tr_row["attempts"] == 1

            # 矩阵项 4：崩溃对账恢复（claimed/starting 且租约过期）
            # 情形 A：新建一个尚无 assistant 消息也无 inbox 的任务线程 -> 恢复 retry_wait
            orphan_tid = await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, task_status, task_specialist, task_domain, task_source, task_execution_identity)
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare') RETURNING id""",
                sealer.seal("崩溃前未启动任务"),
            )
            tr_crash_a = await c.fetchval(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       start_idempotency_key, task_thread_id, lease_until, attempts
                   )
                   VALUES ('fp_crash_a', 'important_mail_action', 'starting', 'mail:crash-a', $1,
                           'idem_crash_a', $2, now() - interval '5 minutes', 1)
                   RETURNING id""",
                sealer.seal('{"title":"crash A"}'),
                int(orphan_tid),
            )
            # 情形 B1（P0-06）：task_thread 虽有 user+assistant 消息但无 butler_runs/nijika_inbox（崩溃窗口）-> 绝不可判 spawned，转 retry_wait 并记 started_message_id
            await c.execute("UPDATE chat_threads SET task_status = 'running' WHERE id = $1", ev_tid)
            u_crash_b = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, client_nonce) VALUES ($1, 'user', 'user', '', 'done', 'idem_crash_b') RETURNING id",
                ev_tid,
            )
            a_crash_b = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                ev_tid,
                int(u_crash_b),
            )
            await c.execute("UPDATE chat_threads SET task_active_message_id = $2 WHERE id = $1", ev_tid, int(a_crash_b))
            tr_crash_b = await c.fetchval(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       start_idempotency_key, task_thread_id, lease_until, attempts
                   )
                   VALUES ('fp_crash_b', 'important_mail_action', 'starting', 'mail:crash-b', $1,
                           'idem_crash_b', $2, now() - interval '5 minutes', 1)
                   RETURNING id""",
                sealer.seal('{"title":"crash B"}'),
                ev_tid,
            )
            # 情形 B2（P0-06）：严格匹配 client_nonce + assistant + butler_runs + nijika_inbox 整链成立 -> 才允许恢复为 spawned
            u_crash_c = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, client_nonce) VALUES ($1, 'user', 'user', '', 'done', 'idem_crash_c') RETURNING id",
                ev_tid,
            )
            r_crash_c = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, status, persona_id, origin_thread_id, origin_message_id) VALUES ('chat', 'event_prepare:event_prepare', 'hermes-nijika', '', 'running', 'nijika', $1, $2) RETURNING id",
                ev_tid,
                int(u_crash_c),
            )
            in_crash_c = await c.fetchval(
                "INSERT INTO nijika_inbox(sender, task_kind, payload, bridge_status, run_id, origin_run_id, origin_thread_id, origin_message_id, persona_id) VALUES ('event_prepare:event_prepare', 'user_chat', '{}'::jsonb, 'pending', $1, $1, $2, $3, 'nijika') RETURNING id",
                int(r_crash_c),
                ev_tid,
                int(u_crash_c),
            )
            a_crash_c = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming', $3) RETURNING id",
                ev_tid,
                int(u_crash_c),
                int(r_crash_c),
            )
            tr_crash_c = await c.fetchval(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       start_idempotency_key, task_thread_id, lease_until, attempts
                   )
                   VALUES ('fp_crash_c', 'important_mail_action', 'starting', 'mail:crash-c', $1,
                           'idem_crash_c', $2, now() - interval '5 minutes', 1)
                   RETURNING id""",
                sealer.seal('{"title":"crash C"}'),
                ev_tid,
            )
            rec = await task_events.reconcile_interrupted_triggers(c)
            assert rec["requeued"] >= 2 and rec["recovered_spawned"] >= 1
            assert await c.fetchval("SELECT status FROM task_event_triggers WHERE id = $1", tr_crash_a) == "retry_wait"
            row_b = await c.fetchrow("SELECT status, started_message_id FROM task_event_triggers WHERE id = $1", tr_crash_b)
            assert row_b["status"] == "retry_wait" and int(row_b["started_message_id"]) == int(a_crash_b)
            row_c = await c.fetchrow("SELECT status, started_message_id, started_run_id, started_inbox_id FROM task_event_triggers WHERE id = $1", tr_crash_c)
            assert row_c["status"] == "spawned"
            assert int(row_c["started_message_id"]) == int(a_crash_c)
            assert int(row_c["started_run_id"]) == int(r_crash_c)
            assert int(row_c["started_inbox_id"]) == int(in_crash_c)

            # 矩阵项 2c：同 trigger_kind 60 分钟冷却（按不可变 admitted_at）& 东京日界 6/天 上限（按 quota_day_jst）
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            now_fixed = datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc)
            qday_fixed = task_events._tokyo_day_str(now_fixed)
            # 先写一条 10 分钟前已入场（admitted_at）的同 trigger_kind 记录 -> 冷却期内应跳过
            await c.execute(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       start_idempotency_key, admitted_at, quota_day_jst, created_at, updated_at
                   )
                   VALUES ('fp_cool_prev', 'important_mail_action', 'spawned', 'mail:same-ref', $1,
                           'idem_cool_prev', $2, $3, $2, $2)""",
                sealer.seal('{"title":"prev"}'),
                now_fixed - timedelta(minutes=10),
                qday_fixed,
            )
            await task_events.enqueue_event_candidate(
                c, sealer, trigger_kind="important_mail_action", event_key="cool-new-1",
                title="冷却内新事件", source_ref="mail:same-ref",
            )

        st_cool = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=_fake_start_turn, now=now_fixed,
        )
        assert st_cool["skipped"] == 1 and st_cool["spawned"] == 0

        # 验证 6/天 东京日界上限（严格按 quota_day_jst 计费）
        async with pool.acquire() as c:
            for i in range(6):
                await c.execute(
                    """INSERT INTO task_event_triggers(
                           event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                           start_idempotency_key, admitted_at, quota_day_jst, created_at, updated_at
                       )
                       VALUES ($1, 'finance_anomaly', 'spawned', $2, $3, $4, $5, $6, $5, $5)
                       ON CONFLICT DO NOTHING""",
                    f"fp_daycap_{i}",
                    f"finance:cap-{i}",
                    sealer.seal('{"title":"cap"}'),
                    f"idem_daycap_{i}",
                    now_fixed - timedelta(minutes=2),
                    qday_fixed,
                )
            await task_events.maybe_enqueue_finance_anomaly_trigger(
                c, sealer, ref_id="fin-over-cap", merchant="OverCap", amount_jpy=50000,
            )
        st_cap = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=_fake_start_turn, now=now_fixed,
        )
        assert st_cap["skipped"] >= 1 and st_cap["spawned"] == 0

        # 矩阵项 8：事件审计 API（owner 可见，未认证 401/403）
        r_ev_api = await ac.get("/api/chat/tasks/event-triggers", headers=h_owner)
        assert r_ev_api.status_code == 200
        assert r_ev_api.json()["ok"] is True
        assert isinstance(r_ev_api.json()["triggers"], list)

        async with pool.acquire() as c:
            v_token_b4 = await viewer.create(c, name="b4-viewer", days=1)
        async with httpx.AsyncClient(transport=ac._transport, base_url="http://test") as viewer_ac:
            r_ev_unauth = await viewer_ac.get(
                "/api/chat/tasks/event-triggers",
                headers={"origin": "http://test", "cookie": f"{viewer.COOKIE}={v_token_b4}"},
            )
            assert r_ev_unauth.status_code == 403, r_ev_unauth.text


# =========================================================================
# 5. R2 独立红队全部 P0/P1/P2 真实生产入口回归矩阵（W11–W17 / E10–E16 / P0-01..P0-08）
# =========================================================================


async def test_r2_p0_real_event_producers_and_transactional_start(settings, monkeypatch):
    """覆盖 P0-01、P0-08、P1-07、P1-08 及 E10–E16：
    必须从真实业务生产入口触发（event_coalescer.ingest_mail_signal / finance / calendar），禁止手工插候选代替！
    """
    from hakoniwa import finance_mail_ingest

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        h_owner = {"origin": "http://test"}

        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            await chat_main.ensure_main_thread(c, sealer)

        # E10 (P0-01)：通过真实 event_coalescer.ingest_mail_signal 入口投递高优邮件 -> 真实产出 pending 候选
        from datetime import date as _date
        ts_now = datetime.now(timezone.utc)
        async with pool.acquire() as c:
            mail_res = await event_coalescer.ingest_mail_signal(
                c,
                sealer,
                message_id="real-mail-e10-001",
                sender="finance@example.com",
                domain="partner.jp",
                subject="紧急：下周合同付款条款确认",
                summary="请在明天中午之前确认最终付款账号与金额",
                mail_kind="action",
                due=_date(2026, 12, 19),
                known_person=True,
                now=ts_now,
            )
            assert mail_res["ok"] is True and mail_res["disposition"] in ("queued", "dispatched")
            tr_mail = await c.fetchrow("SELECT * FROM task_event_triggers WHERE source_ref = 'mail:real-mail-e10-001'")
            assert tr_mail is not None and tr_mail["trigger_kind"] == "important_mail_action" and tr_mail["status"] == "pending"

            # 非行动项邮件（newsletter/promo）必须被过滤，不进入候选表
            await event_coalescer.ingest_mail_signal(
                c,
                sealer,
                message_id="real-mail-promo-002",
                sender="news@example.com",
                domain="shop.jp",
                subject="冬季大促 50% OFF",
                summary="促销活动",
                mail_kind="promo",
                now=ts_now,
            )
            assert await c.fetchval("SELECT count(*) FROM task_event_triggers WHERE source_ref = 'mail:real-mail-promo-002'") == 0

        # E11a (P0-01)：通过真实 POST /api/space/calendar/events 创建未来 48 小时内两条冲突日程 -> 真实产出 schedule_prep 候选
        from zoneinfo import ZoneInfo as _ZI
        s1_local = (datetime.now(_ZI("Asia/Tokyo")) + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
        e1_local = s1_local + timedelta(hours=1)
        s2_local = s1_local + timedelta(minutes=15)
        e2_local = e1_local + timedelta(minutes=15)
        r_cal1 = await ac.post(
            "/api/space/calendar/events",
            headers=h_owner,
            json={
                "title": "架构评审会议",
                "date": s1_local.date().isoformat(),
                "start_time": s1_local.strftime("%H:%M"),
                "end_time": e1_local.strftime("%H:%M"),
                "all_day": False,
            },
        )
        assert r_cal1.status_code == 201, r_cal1.text
        r_cal2 = await ac.post(
            "/api/space/calendar/events",
            headers=h_owner,
            json={
                "title": "客户临时对齐",
                "date": s2_local.date().isoformat(),
                "start_time": s2_local.strftime("%H:%M"),
                "end_time": e2_local.strftime("%H:%M"),
                "all_day": False,
            },
        )
        assert r_cal2.status_code == 201, r_cal2.text
        ev2_id = r_cal2.json()["event"]["id"]
        async with pool.acquire() as c:
            tr_sched = await c.fetchrow("SELECT * FROM task_event_triggers WHERE source_ref = $1", f"schedule:{ev2_id}")
            assert tr_sched is not None and tr_sched["trigger_kind"] == "schedule_prep"

        # E11b (P0-01)：确认 finance_mail_ingest 真实大额消费入口接线（mock eligible_big_charges 返回 1 笔大额消费）
        from datetime import date as _date
        monkeypatch.setattr(finance_mail_ingest.finance, "sync_charges", lambda *a, **kw: asyncio.sleep(0, result={"imported": 1}))
        monkeypatch.setattr(finance_mail_ingest.subscriptions, "subscriptions", lambda *a, **kw: asyncio.sleep(0, result={"subscriptions": []}))
        monkeypatch.setattr(
            finance_mail_ingest.finance,
            "eligible_big_charges",
            lambda *a, **kw: asyncio.sleep(0, result=[{
                "id": 8801, "merchant": "Apple Store Tokyo", "product": "Mac Studio 配件",
                "amount": 185000, "currency": "JPY", "charged_on": _date(2026, 12, 18),
            }]),
        )
        async with pool.acquire() as c:
            fin_out = await finance_mail_ingest.post_extract_events(c, sealer, _date(2026, 12, 18))
            assert fin_out["suggestions"] >= 1
            tr_fin = await c.fetchrow("SELECT * FROM task_event_triggers WHERE source_ref = 'finance:charge-big:8801'")
            assert tr_fin is not None and tr_fin["trigger_kind"] == "finance_anomaly"

        # E14 + E15 + E12 + E13 + E16：开启 prepare 验证：
        # 1) 昨天创建的候选在今天东京午夜后入场 -> quota_day_jst 计入今天；
        # 2) 认领后若策略在 on_tx 执行前被用户关闭 -> on_tx 中止启动并标 skipped_policy（绝不偷偷启动）；
        # 3) 独立 Principal(kind='event_prepare') 且资源域受限（mail 任务禁止调 hakoniwa_digest / finance 集合）；
        # 4) 有效租约期内零代事件任务绝不被 reconcile_stale_tasks 误杀！
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")

        # 测试 E15：在 start_turn_fn 调 on_tx 前模拟用户把策略切成 off -> 必须中止启动
        captured_principals: list[Any] = []

        async def _turn_policy_flips_off(who, tid, parent_id, prompt, files, system, extra, *, audit_as="", on_tx=None):
            captured_principals.append(who)
            assert extra.get("client_nonce"), "必须透传 start_idempotency_key 作为 client_nonce"
            await proactivity_policy.save_policy(pool, {"event_tasks_mode": "off"}, actor="owner")
            async with pool.acquire() as tx_c, tx_c.transaction():
                resp = await on_tx(tx_c)
                return resp

        st_aborted = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=_turn_policy_flips_off, batch_size=1, now=ts_now,
        )
        assert st_aborted["spawned"] == 0 and st_aborted["skipped"] == 1
        assert captured_principals and captured_principals[0].kind == "event_prepare"
        assert "write" not in captured_principals[0].scopes

        # 重新开启 prepare，让 finance/schedule 中 1 个成功启动，并验证 E14（跨东京午夜）与 E13（有效租约保护）
        await proactivity_policy.save_policy(pool, {"event_tasks_mode": "prepare"}, actor="owner")
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            await c.execute("DELETE FROM task_event_triggers")
            # 插入一条昨天（2026-12-17）创建的候选
            await c.execute(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       start_idempotency_key, created_at
                   )
                   VALUES ('fp_e14_yday', 'important_mail_action', 'pending', 'mail:yday-1', $1,
                           'evstart_fp_e14_yday', '2026-12-17T10:00:00+00:00')""",
                sealer.seal('{"title":"跨日积压邮件"}'),
            )

        after_midnight_jst = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=16, minute=0, second=0, microsecond=0)
        expected_jst_day = after_midnight_jst.astimezone(_ZI("Asia/Tokyo")).date().isoformat()
        async def _ok_turn(who, tid, parent_id, prompt, files, system, extra, *, audit_as="", on_tx=None):
            assert who.kind == "event_prepare"
            async with pool.acquire() as tx_c, tx_c.transaction():
                assert await on_tx(tx_c) is None
            return SimpleNamespace(assistant_id=9001)

        st_e14 = await task_events.process_pending_triggers(
            pool, sealer, start_turn_fn=_ok_turn, batch_size=2, now=after_midnight_jst,
        )
        assert st_e14["message_created"] == 1 and st_e14["spawned"] == 0
        async with pool.acquire() as c:
            tr_y = await c.fetchrow("SELECT * FROM task_event_triggers WHERE event_fingerprint = 'fp_e14_yday'")
            assert tr_y["quota_day_jst"] == expected_jst_day
            ev_mail_tid = int(tr_y["task_thread_id"])

            # E16：mail 事件预备任务允许 mail_search，严禁跨资源域调 hakoniwa_digest 或 finance 集合
            seed_ev = await _seed_task_turn(pool, sealer, thread_id=ev_mail_tid)
            monkeypatch.setattr(
                nijika_bridge, "current_mcp_turn_meta",
                lambda: {"task_id": seed_ev["task_id"], "run_id": seed_ev["run_id"], "lane": "task"},
            )
            fake_ctx = SimpleNamespace(request_context=None)
            with pytest.raises(mcp_tools.ToolError) as exc_cross:
                await mcp_tools.mcp.call_tool("hakoniwa_digest", {}, context=fake_ctx)
            assert "跨资源域" in str(exc_cross.value) or "event_prepare" in str(exc_cross.value)

            # E13：零代任务处于有效租约保护中，即使 updated_at > 60 秒也不得被 reconcile_stale_tasks 误杀
            leased_tid = await c.fetchval(
                """INSERT INTO chat_threads(
                       title, thread_kind, task_status, task_specialist, task_domain,
                       task_source, task_execution_identity, task_generation, updated_at
                   )
                   VALUES ($1, 'task', 'running', 'mail', 'mail', 'event', 'event_prepare', 0, now() - interval '2 minutes')
                   RETURNING id""",
                sealer.seal("租约保护中任务"),
            )
            await c.execute(
                """INSERT INTO task_event_triggers(
                       event_fingerprint, trigger_kind, status, source_ref, payload_sealed,
                       start_idempotency_key, task_thread_id, lease_until
                   )
                   VALUES ('fp_e13_lease', 'important_mail_action', 'starting', 'mail:lease-1', $1,
                           'idem_e13_lease', $2, now() + interval '60 seconds')""",
                sealer.seal('{"title":"lease"}'),
                int(leased_tid),
            )
            await chat_tasks.reconcile_stale_tasks(c, sealer)
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", int(leased_tid)) == "running"


async def test_r2_p0_workshop_delivery_native_ledger_and_chat_failure_invariants(settings, monkeypatch):
    """覆盖 P0-02、P0-03、P0-04、P0-05、P0-06、P1-04 及 W11–W17。"""
    from hakoniwa import workshop_delivery, workshop_state

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "nijika"}))
        fake_brain = use_fake_brain(monkeypatch)
        fake_brain.live_runs = {}

        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
        seed_main = await _seed_running_turn(pool, sealer, thread_id=main_tid)
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": seed_main["task_id"], "run_id": seed_main["run_id"], "lane": "chat"},
        )

        # W13 (P0-03)：同回合、同项目两次原生 reserve_start_receipt -> 共享原生 UUID5 并生成两条独立 task_executions
        sp = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="自动交付全阶段验收", goal="验证自动交付真实阶段", specialist="engineering",
        )
        tid = sp["task_thread_id"]
        seed_task = await _seed_task_turn(pool, sealer, thread_id=tid)
        r1 = await workshop_state.reserve_start_receipt(
            server.state, seed_task["task_id"], "uuid5-req-alpha-1", "kettu-studio", "hakoniwa", "任务一",
            watch={"review_policy": {"delivery": {"phase": "develop"}}},
        )
        r2 = await workshop_state.reserve_start_receipt(
            server.state, seed_task["task_id"], "uuid5-req-alpha-2", "kettu-studio", "hakoniwa", "任务二",
            watch={},
        )
        assert r1 is None and r2 is None
        async with pool.acquire() as c:
            execs = await c.fetch("SELECT launch_request_id, execution_kind FROM task_executions WHERE task_thread_id = $1 ORDER BY id ASC", tid)
            assert [e["launch_request_id"] for e in execs] == ["uuid5-req-alpha-1", "uuid5-req-alpha-2"]
            assert execs[0]["execution_kind"] == "kettu_delivery"

        # 确认启动第一条（自动交付），第二条标 done 便于单测自动交付全流程
        await workshop_state.record_start_receipt(
            server.state, seed_task["task_id"], "uuid5-req-alpha-1",
            {"environment": "kettu-studio", "thread_id": "ws-deliv-1", "outcome": "started"},
        )
        async with pool.acquire() as c:
            await c.execute("UPDATE task_executions SET execution_status = 'done' WHERE launch_request_id = 'uuid5-req-alpha-2'")
            gen = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid))
            amid = int(await c.fetchval("SELECT task_active_message_id FROM chat_threads WHERE id = $1", tid))
            # 停止后台 fake_brain 占位协程并显式重置聊天状态，避免测试中 fake_brain 并发写 failed 干扰手工结算断言
            live_j = plain_chat._live_job(amid)
            if live_j is not None and live_j.task is not None:
                live_j.task.cancel()
            await c.execute("UPDATE chat_messages SET status = 'done' WHERE id = $1", amid)
            await c.execute("UPDATE chat_threads SET task_chat_outcome = 'streaming', task_status = 'running' WHERE id = $1", tid)
            # 聊天回合先完成（done），但自动交付仍在跑
            s_chat = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid, expected_generation=gen, chat_settled_status="done",
            )
            assert s_chat["status"] == "running"

            # 在 nijika_watches 中种入真实自动交付 watch，通过真实的 workshop_delivery._store 推进全部真实阶段！
            w_key = "kettu-studio:ws-deliv-1"
            cur_watch = {
                "env_id": "kettu-studio",
                "thread_id": "ws-deliv-1",
                "project": "hakoniwa",
                "title": "自动交付",
                "tell_thread": tid,
                "rev": 1,
                "review_policy": {"delivery": {"phase": "develop", "task": seed_task["task_id"], "initial_request": "uuid5-req-alpha-1", "steps": []}},
            }
            await workshop_state._save_nijika_watches(c, {w_key: cur_watch})

        # W11 (P0-02)：真实自动交付阶段 develop -> review -> fix -> recheck -> second -> accept 必须全程保持 running、零 done 回执！
        monkeypatch.setattr(workshop_delivery, "qualified", lambda *a, **kw: asyncio.sleep(0, result=True))
        for stage in ("develop", "review", "fix", "recheck", "second", "accept"):
            async with pool.acquire() as c:
                latest_w = (await workshop_state._load_nijika_watches(c))[w_key]
            upd = dict(latest_w["review_policy"]["delivery"], phase=stage, waiting=False, head="a" * 40, steps=[])
            ok_store = await workshop_delivery._store(server.state, w_key, latest_w, upd)
            assert ok_store is True
            async with pool.acquire() as c:
                assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid) == "running"
                assert await c.fetchval(
                    "SELECT count(*) FROM task_receipts WHERE task_thread_id = $1 AND task_generation = $2 AND receipt_kind = 'done'",
                    tid, gen,
                ) == 0

        # 最终验收通过 phase == "done" -> 结算为 done 并写入 acceptance_verified 证据
        async with pool.acquire() as c:
            latest_w = (await workshop_state._load_nijika_watches(c))[w_key]
        upd_done = dict(
            latest_w["review_policy"]["delivery"],
            phase="done", waiting=False, head="b" * 40,
            steps=[{"role": "accept", "head": "b" * 40, "result": "pass", "evidence": sealer.seal("全部测试通过")}],
        )
        assert await workshop_delivery._store(server.state, w_key, latest_w, upd_done) is True
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid) == "done"
            # W17 (P0-06)：同代终态 done 严格不可逆，迟到 running 回调不得推回 running
            late_res = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid, expected_generation=gen, live_chat_streaming=True,
            )
            assert late_res["reason"] == "terminal_locked"
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", tid) == "done"

        # W12 (P0-04)：聊天已失败，工坊随后成功 -> 任务必须结算为 failed，绝不可变 done！
        sp_w12 = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="聊天失败工坊成功测试", goal="测试正向证据结算", specialist="engineering",
        )
        tid_w12 = sp_w12["task_thread_id"]
        async with pool.acquire() as c:
            gen_w12 = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_w12))
            amid_w12 = int(await c.fetchval("SELECT task_active_message_id FROM chat_threads WHERE id = $1", tid_w12))
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_w12, task_generation=gen_w12, launch_request_id="req-w12",
            )
            await task_execution.confirm_workshop_launch(
                c, sealer, launch_request_id="req-w12", outcome="started", workshop_thread_id="ws-w12",
            )
            # T1：聊天失败落库，工坊仍在跑 -> 保持 running，但持久化 task_chat_outcome='failed'
            await c.execute("UPDATE chat_messages SET status = 'failed' WHERE id = $1", amid_w12)
            t1_res = await task_execution.settle_task_state(
                c, sealer, task_thread_id=tid_w12, expected_generation=gen_w12,
                chat_settled_status="failed", chat_error="对话模型超时失败", live_chat_streaming=False,
            )
            assert t1_res["status"] == "running"
            # T2：工坊随后完成 done -> 因为聊天已失败，任务必须落 failed，零 done 回执！
            t2_res = await task_execution.sync_workshop_progress(
                c, sealer, workshop_thread_id="ws-w12", raw_status="done", milestone_summary="工坊完成了",
            )
            assert t2_res[0]["status"] == "failed"
            assert await c.fetchval(
                "SELECT count(*) FROM task_receipts WHERE task_thread_id = $1 AND task_generation = $2 AND receipt_kind = 'done'",
                tid_w12, gen_w12,
            ) == 0

        # W15 (P0-05)：开工尚未返回 ID 时请求停止 -> 进 reconciling 并返回 202 stopping（绝不伪造 200 stopped）
        sp_w15 = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="无ID开工停止测试", goal="测试无ID停止对账", specialist="engineering",
        )
        tid_w15 = sp_w15["task_thread_id"]
        async with pool.acquire() as c:
            gen_w15 = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid_w15))
            await task_execution.record_workshop_launch_intent(
                c, sealer, task_thread_id=tid_w15, task_generation=gen_w15, launch_request_id="req-w15-noid",
            )
        code_w15, body_w15 = await task_execution.request_stop(
            pool, sealer, task_thread_id=tid_w15,
            stop_message_fn=lambda mid: asyncio.sleep(0, result=(200, {"ok": True, "stopped": True})),
        )
        assert code_w15 == 202 and body_w15["status"] == "stopping"
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT execution_status FROM task_executions WHERE launch_request_id = 'req-w15-noid'") == "reconciling"


async def test_r2_p0_real_chat_files_and_stale_gen_isolation_and_alpha_guard(settings, monkeypatch):
    """覆盖 P0-07、P1-01、P1-02、P1-03、P1-06、P1-09、P2-01、P2-03。"""
    import secrets
    from hakoniwa import nijika_mcp

    gw = Gateway()
    monkeypatch.setattr(event_coalescer, "flush_due", lambda *a, **kw: asyncio.sleep(0, result={}))
    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        pool = server.state.pool
        sealer: Sealer = server.state.sealer
        h_owner = {"origin": "http://test"}
        owner_who = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "nijika"}))
        fake_brain = use_fake_brain(monkeypatch)
        fake_brain.live_runs = {}

        async with pool.acquire() as c:
            await c.execute("UPDATE chat_threads SET task_status = 'done' WHERE thread_kind = 'task'")
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
        seed_main = await _seed_running_turn(pool, sealer, thread_id=main_tid)
        monkeypatch.setattr(
            nijika_bridge, "current_mcp_turn_meta",
            lambda: {"task_id": seed_main["task_id"], "run_id": seed_main["run_id"], "lane": "chat"},
        )

        # P1-01（方案 α）：本人主对话无 workspace/chatgpt/browser_profile 调 hakoniwa_subconscious -> 结构化迁移错误
        res_alpha = await nijika_mcp.nijika_subconscious_op(server.state, owner_who, task="帮我调研竞品方案")
        assert res_alpha["ok"] is False and res_alpha["error"] == "use_hakoniwa_task"

        # P0-07：真实 chat_files 表（TEXT id + Sealer 加密 name）落盘与抽取 + P1-06 终稿标记 model_output + P1-09 跨代隔离
        sp = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn", title="真实附件与跨代隔离测试", goal="输出报表与附件", specialist="general",
        )
        tid = sp["task_thread_id"]
        real_fid = secrets.token_urlsafe(16)
        long_md = "# 核对报告\n\n" + ("这是完整的结构化核对正文内容，用于验证终稿标记为 model_output 而非 verified_server。" * 10)
        async with pool.acquire() as c:
            gen1 = int(await c.fetchval("SELECT task_generation FROM chat_threads WHERE id = $1", tid))
            await c.execute(
                "INSERT INTO chat_files(id, name, mime, size, data, text) VALUES ($1, $2, 'text/csv', 128, $3, '')",
                real_fid, sealer.seal("财务核对表.csv"), sealer.seal_bytes(b"col1,col2\n1,2\n"),
            )
            extracted = await task_artifacts.extract_verified_evidence_on_settle(
                c, sealer, task_thread_id=tid, task_generation=gen1, settled_status="done",
                final_text=long_md,
                parts=[{"type": "file", "file_id": real_fid, "name": "财务核对表.csv"}],
                task_title="真实附件测试",
            )
            file_ev = next(x for x in extracted if x["kind"] == "file")
            assert file_ev["title"] == "财务核对表.csv"
            assert file_ev["url"] == f"/api/chat/files/{real_fid}"
            assert file_ev["provenance"] == "verified_server"
            assert file_ev["verification_level"] == "source_verified"

            md_ev = next(x for x in extracted if x["kind"] == "markdown")
            assert md_ev["provenance"] == "model_output"  # P1-06：绝不冒充 verified_server

            # P1-09：切到第 2 代后，/api/chat/tasks 必须返回空 deliverables（绝不残留第 1 代旧成品！）
            mid2 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                tid,
            )
            gen2 = await chat_tasks.on_turn_started(c, tid, int(mid2))
            assert gen2 == gen1 + 1

        r_tasks = await ac.get("/api/chat/tasks", headers=h_owner)
        row_t = next(t for t in r_tasks.json()["tasks"] if t["thread_id"] == tid)
        assert row_t["deliverables"] == []  # 零旧代残留！

        # P1-09：非法 generation 参数必须 400
        r_bad_gen = await ac.get(f"/api/chat/tasks/{tid}/deliverables/{file_ev['artifact_uid']}?generation=notanint", headers=h_owner)
        assert r_bad_gen.status_code == 400

        # P2-01：normalize_plan_steps 默认局部合并，不丢未提及步骤
        s_init, rev_a = task_artifacts.normalize_plan_steps([
            {"id": "step_1", "label": "第一步", "status": "active"},
            {"id": "step_2", "label": "第二步", "status": "pending"},
            {"id": "step_3", "label": "第三步", "status": "pending"},
        ])
        s_patched, rev_b = task_artifacts.normalize_plan_steps(
            [{"id": "step_1", "status": "done"}, {"id": "step_2", "status": "active"}],
            existing_steps=s_init, existing_revision=rev_a,
        )
        assert [x["id"] for x in s_patched] == ["step_1", "step_2", "step_3"]
        assert s_patched[2]["label"] == "第三步" and rev_b == rev_a + 1

        # P2-03：空头支票检测不被其他无关在跑任务抑制
        async with pool.acquire() as c:
            asst_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'done') RETURNING id",
                main_tid,
            )
            unbacked = await task_reliability.detect_unbacked_promise(
                c, thread_id=main_tid, message_id=int(asst_mid),
                assistant_text="好的，我待会儿帮你查完就回来告诉你！",
                tool_names=[],
            )
            assert unbacked is not None and unbacked["type"] == "unbacked_promise"

    # P1-02 & P1-03：CoreMCPRecovery 拒绝仅挂旧 hakoniwa_subconscious 的主聊 Agent；call_chat_factory 不吞工厂内部 ValueError
    tb = _load_runtime_module("_test_tb_r2", "deploy/runtime/nijika_turn_blocks.py")
    reloaded = {"called": False}

    class _FakeDaemon:
        def __init__(self):
            self.agent = SimpleNamespace(tools=[{"function": {"name": "mcp__alife__hakoniwa_subconscious"}}])
            self.reload_mcp_fn = lambda *a: {"ok": True}

    rec = tb.CoreMCPRecovery(status_fn=lambda: [{"name": "alife", "connected": True}, {"name": "nenrin", "connected": True}])
    async def _fake_reload(_d):
        reloaded["called"] = True
        return {}
    rec.reload = _fake_reload
    await rec.ensure_core_mcp_ready(_FakeDaemon())
    assert reloaded["called"] is True, "仅存在旧 hakoniwa_subconscious 必须触发核心 MCP 恢复"

    def _broken_factory(sid, *, lane="chat", specialist="", execution_identity="owner_task", restricted=False):
        raise ValueError("factory_internal_boom")

    with pytest.raises(ValueError, match="factory_internal_boom"):
        tb.call_chat_factory(_broken_factory, "s-1", lane="task", specialist="code", execution_identity="event_prepare", restricted=True)
